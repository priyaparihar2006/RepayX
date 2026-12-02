"""Business scoped receivables API. Uses the existing automation SQLite database and API-key roles."""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from automation.auth import Principal, require
from automation.audit import audit
from api.errors import APIError

router = APIRouter(prefix="/api/receivables", tags=["business receivables"])

def _db(request: Request):
    return request.app.state.automation.db

def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")

def _money(value) -> int:
    try:
        amount = Decimal(str(value).strip())
        if not amount.is_finite() or amount < 0 or amount.as_tuple().exponent < -2:
            raise ValueError
        return int(amount * 100)
    except (InvalidOperation, ValueError, AttributeError):
        raise ValueError("Amount must be a non-negative INR value with at most two decimals.")

def _rows(conn, business_id: str):
    base = conn.execute("""SELECT i.*, c.name customer_name,c.phone customer_phone,c.email customer_email,
       COALESCE((SELECT SUM(p.amount_paise) FROM receivable_payments p WHERE p.invoice_id=i.id AND p.business_id=i.business_id),0) paid_paise
       FROM receivable_invoices i JOIN receivable_customers c ON c.id=i.customer_id
       WHERE i.business_id=? ORDER BY i.due_date,i.reference""", (business_id,)).fetchall()
    today = date.today()
    result=[]
    for row in base:
        paid=min(row["paid_paise"],row["original_paise"]); outstanding=row["original_paise"]-paid
        due=date.fromisoformat(row["due_date"])
        result.append({"id":row["id"],"customer_id":row["customer_id"],"customer_name":row["customer_name"],"customer_phone":row["customer_phone"],"customer_email":row["customer_email"],"reference":row["reference"],"source_type":row["source_type"],"invoice_date":row["invoice_date"],"due_date":row["due_date"],"original_paise":row["original_paise"],"paid_paise":paid,"outstanding_paise":outstanding,"amount":f"{row['original_paise']/100:.2f}","paid":f"{paid/100:.2f}","outstanding":f"{outstanding/100:.2f}","notes":row["notes"],"payment_status":"Paid" if outstanding==0 else "Partially Paid" if paid else "Unpaid","is_overdue":outstanding>0 and due<today,"days_overdue":max(0,(today-due).days) if outstanding>0 else 0})
    return result

class ImportRow(BaseModel):
    row_number: int = Field(ge=1)
    customer_name: str = Field(min_length=1,max_length=200)
    customer_phone: str | None = None
    customer_email: str | None = None
    invoice_number: str = Field(min_length=1,max_length=120)
    invoice_date: str | None = None
    due_date: str
    invoice_amount: str
    amount_paid: str = "0"
    notes: str = ""

class ImportRequest(BaseModel):
    filename: str = "receivables.csv"
    rows: list[ImportRow]

class PaymentRequest(BaseModel):
    amount: str
    payment_date: str
    reference: str | None = None

class ReminderRequest(BaseModel):
    channel: str = "preview"
    language: str = "english"

class ReplyRequest(BaseModel):
    message: str

@router.get("")
def list_receivables(request: Request, principal: Principal = require("viewer")):
    db=_db(request)
    with db.read() as conn:
        rows=_rows(conn,principal.name)
        today=date.today().isoformat()
        followups=sum(1 for row in rows if row['outstanding_paise']>0 and row['due_date']<=today)
        return {"mode":"persisted","business_id":principal.name,"currency":"INR","invoices":rows,"summary":{"total_outstanding_paise":sum(x['outstanding_paise'] for x in rows),"overdue_paise":sum(x['outstanding_paise'] for x in rows if x['is_overdue']),"due_today_paise":sum(x['outstanding_paise'] for x in rows if x['due_date']==today),"followups_due":followups}}

@router.post("/import")
def import_rows(body: ImportRequest, request: Request, principal: Principal = require("operator")):
    db=_db(request); imported=unchanged=0; rejected=[]; now=_now()
    with db.write() as conn:
        for item in body.rows:
            try:
                name=item.customer_name.strip(); ref=item.invoice_number.strip(); phone=re.sub(r"\s+","",item.customer_phone or "") or None; email=(item.customer_email or "").strip().lower() or None
                if not name or not ref: raise ValueError("Customer name and invoice number are required.")
                due=date.fromisoformat(item.due_date); inv_date=date.fromisoformat(item.invoice_date) if item.invoice_date else None
                total=_money(item.invoice_amount); opening=_money(item.amount_paid or "0")
                if total <= 0: raise ValueError("Invoice amount must be greater than zero.")
                if opening>total: raise ValueError("Opening amount paid cannot exceed invoice amount.")
                existing=conn.execute("SELECT * FROM receivable_invoices WHERE business_id=? AND reference=?",(principal.name,ref)).fetchone()
                if existing:
                    old_customer=conn.execute("SELECT name,phone,email FROM receivable_customers WHERE id=?",(existing['customer_id'],)).fetchone()
                    opening_existing=conn.execute("SELECT COALESCE(SUM(amount_paise),0) FROM receivable_payments WHERE invoice_id=? AND kind='opening'",(existing['id'],)).fetchone()[0]
                    same=(existing['due_date']==due.isoformat() and existing['original_paise']==total and existing['invoice_date']==(inv_date.isoformat() if inv_date else None) and existing['notes']==item.notes and old_customer['name'].casefold()==name.casefold() and (phone is None or old_customer['phone']==phone) and (email is None or old_customer['email']==email) and opening_existing==opening)
                    if same: unchanged+=1
                    else: rejected.append({"row_number":item.row_number,"reason":"Invoice reference already exists with different details. Review it before applying updates."})
                    continue
                matches=[]
                if phone: matches += conn.execute("SELECT id FROM receivable_customers WHERE business_id=? AND phone=?",(principal.name,phone)).fetchall()
                if email: matches += conn.execute("SELECT id FROM receivable_customers WHERE business_id=? AND email=?",(principal.name,email)).fetchall()
                ids={r['id'] for r in matches}
                if len(ids)>1: raise ValueError("Phone and email match different customers; review the customer match.")
                if ids: customer_id=next(iter(ids))
                else:
                    cur=conn.execute("INSERT INTO receivable_customers(business_id,name,phone,email,created_at) VALUES(?,?,?,?,?)",(principal.name,name,phone,email,now)); customer_id=cur.lastrowid
                cur=conn.execute("INSERT INTO receivable_invoices(business_id,customer_id,reference,source_type,invoice_date,due_date,original_paise,notes,created_at) VALUES(?,?,?,'invoice',?,?,?,?,?)",(principal.name,customer_id,ref,inv_date.isoformat() if inv_date else None,due.isoformat(),total,item.notes,now)); invoice_id=cur.lastrowid
                if opening: conn.execute("INSERT INTO receivable_payments(business_id,invoice_id,amount_paise,payment_date,reference,kind,created_at) VALUES(?,?,?,?,?,'opening',?)",(principal.name,invoice_id,opening,inv_date.isoformat() if inv_date else due.isoformat(),"CSV opening amount",now))
                audit(conn, principal.name, "receivable.imported", "invoice", invoice_id, {"reference": ref, "amount_paise": total, "opening_paid_paise": opening})
                imported+=1
            except (ValueError,InvalidOperation) as exc: rejected.append({"row_number":item.row_number,"reason":str(exc)})
        audit(conn, principal.name, "receivable.import_completed", "import", body.filename, {"imported": imported, "unchanged": unchanged, "rejected": len(rejected)})
    return {"imported":imported,"unchanged":unchanged,"rejected":rejected}

@router.get("/{invoice_id}/history")
def invoice_history(invoice_id:int, request:Request, principal:Principal=require("viewer")):
    with _db(request).read() as conn:
        invoice=conn.execute("SELECT id FROM receivable_invoices WHERE id=? AND business_id=?",(invoice_id,principal.name)).fetchone()
        if not invoice: raise APIError(404,"not_found","Invoice not found.")
        payments=[dict(r) for r in conn.execute("SELECT amount_paise,payment_date,reference,kind,created_at FROM receivable_payments WHERE invoice_id=? AND business_id=? ORDER BY id",(invoice_id,principal.name))]
        followups=[dict(r) for r in conn.execute("SELECT channel,body,status,intent,promise_date,created_at FROM receivable_followups WHERE invoice_id=? AND business_id=? ORDER BY id DESC",(invoice_id,principal.name))]
        return {"payments":payments,"followups":followups}

@router.post("/{invoice_id}/payments")
def record_payment(invoice_id:int, body:PaymentRequest, request:Request, principal:Principal=require("operator")):
    try: amount=_money(body.amount); paid_date=date.fromisoformat(body.payment_date)
    except (ValueError,InvalidOperation) as exc: raise APIError(422,"invalid_payment",str(exc))
    if amount<=0: raise APIError(422,"invalid_payment","Payment must be greater than zero.")
    db=_db(request)
    with db.write() as conn:
        invoice=conn.execute("SELECT original_paise FROM receivable_invoices WHERE id=? AND business_id=?",(invoice_id,principal.name)).fetchone()
        if not invoice: raise APIError(404,"not_found","Invoice not found.")
        paid=conn.execute("SELECT COALESCE(SUM(amount_paise),0) FROM receivable_payments WHERE invoice_id=? AND business_id=?",(invoice_id,principal.name)).fetchone()[0]
        if amount>invoice['original_paise']-paid: raise APIError(422,"overpayment","Payment exceeds outstanding balance.")
        conn.execute("INSERT INTO receivable_payments(business_id,invoice_id,amount_paise,payment_date,reference,kind,created_at) VALUES(?,?,?,?,?,'payment',?)",(principal.name,invoice_id,amount,paid_date.isoformat(),body.reference, _now()))
        audit(conn, principal.name, "receivable.payment_recorded", "invoice", invoice_id, {"amount_paise": amount, "payment_date": paid_date.isoformat()})
    return {"success":True,"invoice_id":invoice_id}

@router.post("/{invoice_id}/reminder")
def create_reminder(invoice_id:int, body:ReminderRequest, request:Request, principal:Principal=require("operator")):
    db=_db(request)
    with db.write() as conn:
        invoice=next((x for x in _rows(conn,principal.name) if x['id']==invoice_id),None)
        if not invoice: raise APIError(404,"not_found","Invoice not found.")
        if invoice['outstanding_paise']<=0: raise APIError(409,"settled_invoice","Paid invoices are excluded from reminders.")
        message=f"Hello {invoice['customer_name']}, a polite reminder that invoice {invoice['reference']} has ₹{invoice['outstanding']} outstanding and was due on {invoice['due_date']}. Please reply if you have already paid or would like us to resend the invoice."
        channel=body.channel if body.channel in ('whatsapp','sms','email') else 'preview'
        enabled=bool(invoice['customer_phone']) if channel in ('whatsapp','sms') else bool(invoice['customer_email']) if channel=='email' else False
        status='draft' if enabled or channel=='preview' else 'unavailable'
        conn.execute("INSERT INTO receivable_followups(business_id,invoice_id,channel,body,status,created_at) VALUES(?,?,?,?,?,?)",(principal.name,invoice_id,channel,message,status,_now()))
        audit(conn, principal.name, "receivable.reminder_drafted", "invoice", invoice_id, {"channel": channel, "status": status})
        return {"message":message,"status":status,"channel":channel,"provider_available":False,"detail":"Preview and copy only; outbound business receivables messaging is not connected."}

@router.post("/{invoice_id}/reply")
def classify_reply(invoice_id:int,body:ReplyRequest,request:Request,principal:Principal=require("operator")):
    text=body.message.casefold()
    patterns=(("promise",r"\b(pay|paid|paying)\b.*\b(friday|monday|tuesday|wednesday|thursday|tomorrow|\d{4}-\d{2}-\d{2})\b"),("payment_claim",r"\b(already paid|have paid|payment done)\b"),("send_invoice",r"\b(send|resend|share)\b.*\binvoice\b"),("dispute",r"\b(wrong|incorrect|dispute|not correct)\b.*\b(amount|bill|invoice)\b"))
    import re as regex
    intent=next((label for label,pattern in patterns if regex.search(pattern,text)),"review")
    status="review" if intent in ("payment_claim","dispute","review") else "draft"
    db=_db(request)
    with db.write() as conn:
        if not conn.execute("SELECT id FROM receivable_invoices WHERE id=? AND business_id=?",(invoice_id,principal.name)).fetchone(): raise APIError(404,"not_found","Invoice not found.")
        promise_date=None
        if intent=="promise":
            match=regex.search(r"\b(20\d{2}-\d{2}-\d{2})\b",text)
            if match: promise_date=match.group(1)
            else: intent="promise_needs_date"; status="review"
        conn.execute("INSERT INTO receivable_followups(business_id,invoice_id,channel,body,status,intent,promise_date,created_at) VALUES(?,?,'inbound',?,?,?,?,?)",(principal.name,invoice_id,body.message,status,intent,promise_date,_now()))
        audit(conn, principal.name, "receivable.reply_classified", "invoice", invoice_id, {"intent": intent, "status": status, "promise_date": promise_date})
    return {"intent":intent,"status":status,"promise_date":promise_date,"message":"A confirmed ISO promise date is needed before a promise is recorded." if intent=="promise_needs_date" else None}
