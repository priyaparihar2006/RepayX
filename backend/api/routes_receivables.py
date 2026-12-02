"""Business scoped receivables API. Uses the existing automation SQLite database and API-key roles."""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from automation.auth import Principal, require
from automation.audit import audit
from automation.providers import OutboundMessage
from api.errors import APIError

router = APIRouter(prefix="/api/receivables", tags=["business receivables"])

VALID_CHANNELS = ("email", "whatsapp", "sms")


def _db(request: Request):
    return request.app.state.automation.db


def _service(request: Request):
    return request.app.state.automation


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
    result = []
    for row in base:
        paid = min(row["paid_paise"], row["original_paise"])
        outstanding = row["original_paise"] - paid
        due = date.fromisoformat(row["due_date"])
        result.append({
            "id": row["id"],
            "customer_id": row["customer_id"],
            "customer_name": row["customer_name"],
            "customer_phone": row["customer_phone"],
            "customer_email": row["customer_email"],
            "reference": row["reference"],
            "source_type": row["source_type"],
            "invoice_date": row["invoice_date"],
            "due_date": row["due_date"],
            "original_paise": row["original_paise"],
            "paid_paise": paid,
            "outstanding_paise": outstanding,
            "amount": f"{row['original_paise']/100:.2f}",
            "paid": f"{paid/100:.2f}",
            "outstanding": f"{outstanding/100:.2f}",
            "notes": row["notes"],
            "payment_status": "Paid" if outstanding == 0 else "Partially Paid" if paid else "Unpaid",
            "is_overdue": outstanding > 0 and due < today,
            "days_overdue": max(0, (today - due).days) if outstanding > 0 else 0,
        })
    return result


def _build_reminder_message(invoice: dict, language: str = "english") -> str:
    lang = (language or "english").strip().lower()
    if lang == "hinglish":
        return (
            f"Namaste {invoice['customer_name']} ji, invoice {invoice['reference']} ke liye "
            f"₹{invoice['outstanding']} pending hai (due date: {invoice['due_date']}). "
            f"Kripya payment clear karein ya invoice resend chahiye toh reply karein."
        )
    if lang == "hindi":
        return (
            f"नमस्ते {invoice['customer_name']} जी, चालान {invoice['reference']} के लिए "
            f"₹{invoice['outstanding']} बकाया है (देय तिथि: {invoice['due_date']})। "
            f"कृपया शीघ्र भुगतान करें या चालान पुनः भेजने के लिए उत्तर दें।"
        )
    return (
        f"Hello {invoice['customer_name']}, a polite reminder that invoice {invoice['reference']} "
        f"has ₹{invoice['outstanding']} outstanding and was due on {invoice['due_date']}. "
        f"Please reply if you have already paid or would like us to resend the invoice."
    )


def _ensure_automation_table(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS receivable_automation_settings (
            business_id TEXT PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 0,
            channels_json TEXT NOT NULL DEFAULT '["email","whatsapp"]',
            pre_due_days INTEGER NOT NULL DEFAULT 2,
            on_due_date INTEGER NOT NULL DEFAULT 1,
            overdue_repeat_days INTEGER NOT NULL DEFAULT 3,
            send_time TEXT NOT NULL DEFAULT '10:00',
            language TEXT NOT NULL DEFAULT 'english',
            last_run_at TEXT,
            updated_at TEXT NOT NULL
        )"""
    )


def _get_automation_settings(conn, business_id: str) -> dict:
    _ensure_automation_table(conn)
    row = conn.execute(
        "SELECT * FROM receivable_automation_settings WHERE business_id=?",
        (business_id,),
    ).fetchone()
    if not row:
        return {
            "business_id": business_id,
            "enabled": False,
            "channels": ["email", "whatsapp"],
            "pre_due_days": 2,
            "on_due_date": True,
            "overdue_repeat_days": 3,
            "send_time": "10:00",
            "language": "english",
            "last_run_at": None,
            "updated_at": None,
        }
    try:
        channels = [c for c in json.loads(row["channels_json"]) if c in VALID_CHANNELS]
    except (ValueError, TypeError):
        channels = ["email"]
    return {
        "business_id": row["business_id"],
        "enabled": bool(row["enabled"]),
        "channels": channels or ["email"],
        "pre_due_days": row["pre_due_days"],
        "on_due_date": bool(row["on_due_date"]),
        "overdue_repeat_days": row["overdue_repeat_days"],
        "send_time": row["send_time"],
        "language": row["language"],
        "last_run_at": row["last_run_at"],
        "updated_at": row["updated_at"],
    }


def _dispatch_invoice_reminder(
    conn,
    service,
    business_id: str,
    invoice: dict,
    channels: list[str],
    custom_message: str | None = None,
    language: str = "english",
) -> dict:
    """Send a reminder across the requested channels and log outcomes in receivable_followups."""
    message = (custom_message or "").strip() or _build_reminder_message(invoice, language)
    subject = f"Payment Reminder: Invoice {invoice['reference']} (₹{invoice['outstanding']})"
    results = []
    sent_count = skipped_count = failed_count = 0
    now_str = _now()

    for ch in channels:
        if ch not in VALID_CHANNELS:
            continue
        recipient = invoice["customer_email"] if ch == "email" else invoice["customer_phone"]
        if not recipient:
            status = "unavailable"
            detail = f"Missing customer {'email' if ch == 'email' else 'phone number'}."
            skipped_count += 1
            conn.execute(
                "INSERT INTO receivable_followups(business_id,invoice_id,channel,body,status,created_at) VALUES(?,?,?,?,?,?)",
                (business_id, invoice["id"], ch, message, status, now_str),
            )
            results.append({"invoice_id": invoice["id"], "reference": invoice["reference"], "channel": ch, "status": status, "detail": detail})
            continue

        provider = service.providers.get(ch)
        problem = provider.configuration_problem() if provider else f"No {ch} provider configured."
        if problem:
            status = "unavailable"
            detail = problem
            skipped_count += 1
            conn.execute(
                "INSERT INTO receivable_followups(business_id,invoice_id,channel,body,status,created_at) VALUES(?,?,?,?,?,?)",
                (business_id, invoice["id"], ch, message, status, now_str),
            )
            results.append({"invoice_id": invoice["id"], "reference": invoice["reference"], "channel": ch, "status": status, "detail": detail})
            continue

        msg = OutboundMessage(
            channel=ch,
            recipient=recipient,
            text=message,
            subject=subject if ch == "email" else None,
            idempotency_key=f"receivable:{business_id}:{invoice['id']}:{ch}:{uuid.uuid4().hex[:12]}",
        )
        res = provider.send(msg)
        if res.accepted:
            status = "simulated" if getattr(provider, "name", "") == "sandbox" else "sent"
            detail = f"{ch.title()} reminder {'simulated' if status == 'simulated' else 'sent'} to {recipient}."
            sent_count += 1
        else:
            status = "failed"
            detail = res.error_message or f"{ch.title()} provider rejected message."
            failed_count += 1

        conn.execute(
            "INSERT INTO receivable_followups(business_id,invoice_id,channel,body,status,created_at) VALUES(?,?,?,?,?,?)",
            (business_id, invoice["id"], ch, message, status, now_str),
        )
        results.append({
            "invoice_id": invoice["id"],
            "reference": invoice["reference"],
            "channel": ch,
            "recipient": recipient,
            "status": status,
            "provider_message_id": res.provider_message_id,
            "detail": detail,
        })

    audit(
        conn,
        business_id,
        "receivable.reminder_sent",
        "invoice",
        invoice["id"],
        {"channels": channels, "sent_count": sent_count, "skipped_count": skipped_count, "failed_count": failed_count},
    )
    return {
        "message": message,
        "sent_count": sent_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "results": results,
    }


class ImportRow(BaseModel):
    row_number: int = Field(ge=1)
    customer_name: str = Field(min_length=1, max_length=200)
    customer_phone: str | None = None
    customer_email: str | None = None
    invoice_number: str = Field(min_length=1, max_length=120)
    invoice_date: str | None = None
    due_date: str
    invoice_amount: str
    amount_paid: str = "0"
    notes: str = ""


class ImportRequest(BaseModel):
    filename: str = "receivables.csv"
    rows: list[ImportRow]


class UpdateInvoiceRequest(BaseModel):
    customer_name: str | None = Field(default=None, min_length=1, max_length=200)
    customer_phone: str | None = None
    customer_email: str | None = None
    invoice_date: str | None = None
    due_date: str | None = None
    invoice_amount: str | None = None
    notes: str | None = None


class PaymentRequest(BaseModel):
    amount: str
    payment_date: str
    reference: str | None = None


class ReminderRequest(BaseModel):
    channel: str = "preview"
    language: str = "english"


class SendReceivableRequest(BaseModel):
    channel: Literal["email", "whatsapp", "sms", "all"] = "email"
    message: str | None = None
    language: str = "english"


class SendAllReceivablesRequest(BaseModel):
    channel: Literal["email", "whatsapp", "sms", "all"] = "email"
    scope: Literal["all_unpaid", "overdue", "due_today_and_overdue"] = "all_unpaid"
    invoice_ids: list[int] | None = None
    language: str = "english"


class AutomationSettingsRequest(BaseModel):
    enabled: bool = True
    channels: list[Literal["email", "whatsapp", "sms"]] = Field(default_factory=lambda: ["email", "whatsapp"])
    pre_due_days: int = Field(default=2, ge=0, le=30)
    on_due_date: bool = True
    overdue_repeat_days: int = Field(default=3, ge=1, le=30)
    send_time: str = Field(default="10:00", pattern=r"^\d{2}:\d{2}$")
    language: Literal["english", "hindi", "hinglish"] = "english"


class ReplyRequest(BaseModel):
    message: str


@router.get("")
def list_receivables(request: Request, principal: Principal = require("viewer")):
    db = _db(request)
    with db.read() as conn:
        rows = _rows(conn, principal.name)
        today = date.today().isoformat()
        followups = sum(1 for row in rows if row["outstanding_paise"] > 0 and row["due_date"] <= today)
        return {
            "mode": "persisted",
            "business_id": principal.name,
            "currency": "INR",
            "invoices": rows,
            "summary": {
                "total_outstanding_paise": sum(x["outstanding_paise"] for x in rows),
                "overdue_paise": sum(x["outstanding_paise"] for x in rows if x["is_overdue"]),
                "due_today_paise": sum(x["outstanding_paise"] for x in rows if x["due_date"] == today),
                "followups_due": followups,
            },
        }


@router.post("/import")
def import_rows(body: ImportRequest, request: Request, principal: Principal = require("operator")):
    db = _db(request)
    imported = unchanged = 0
    rejected = []
    now = _now()
    with db.write() as conn:
        for item in body.rows:
            try:
                name = item.customer_name.strip()
                ref = item.invoice_number.strip()
                phone = re.sub(r"\s+", "", item.customer_phone or "") or None
                email = (item.customer_email or "").strip().lower() or None
                if not name or not ref:
                    raise ValueError("Customer name and invoice number are required.")
                due = date.fromisoformat(item.due_date)
                inv_date = date.fromisoformat(item.invoice_date) if item.invoice_date else None
                total = _money(item.invoice_amount)
                opening = _money(item.amount_paid or "0")
                if total <= 0:
                    raise ValueError("Invoice amount must be greater than zero.")
                if opening > total:
                    raise ValueError("Opening amount paid cannot exceed invoice amount.")
                existing = conn.execute(
                    "SELECT * FROM receivable_invoices WHERE business_id=? AND reference=?",
                    (principal.name, ref),
                ).fetchone()
                if existing:
                    old_customer = conn.execute(
                        "SELECT name,phone,email FROM receivable_customers WHERE id=?",
                        (existing["customer_id"],),
                    ).fetchone()
                    opening_existing = conn.execute(
                        "SELECT COALESCE(SUM(amount_paise),0) FROM receivable_payments WHERE invoice_id=? AND kind='opening'",
                        (existing["id"],),
                    ).fetchone()[0]
                    same = (
                        existing["due_date"] == due.isoformat()
                        and existing["original_paise"] == total
                        and existing["invoice_date"] == (inv_date.isoformat() if inv_date else None)
                        and existing["notes"] == item.notes
                        and old_customer["name"].casefold() == name.casefold()
                        and (phone is None or old_customer["phone"] == phone)
                        and (email is None or old_customer["email"] == email)
                        and opening_existing == opening
                    )
                    if same:
                        unchanged += 1
                    else:
                        rejected.append({
                            "row_number": item.row_number,
                            "reason": "Invoice reference already exists with different details. Review it before applying updates.",
                        })
                    continue
                matches = []
                if phone:
                    matches += conn.execute(
                        "SELECT id FROM receivable_customers WHERE business_id=? AND phone=?",
                        (principal.name, phone),
                    ).fetchall()
                if email:
                    matches += conn.execute(
                        "SELECT id FROM receivable_customers WHERE business_id=? AND email=?",
                        (principal.name, email),
                    ).fetchall()
                ids = {r["id"] for r in matches}
                if len(ids) > 1:
                    raise ValueError("Phone and email match different customers; review the customer match.")
                if ids:
                    customer_id = next(iter(ids))
                else:
                    cur = conn.execute(
                        "INSERT INTO receivable_customers(business_id,name,phone,email,created_at) VALUES(?,?,?,?,?)",
                        (principal.name, name, phone, email, now),
                    )
                    customer_id = cur.lastrowid
                cur = conn.execute(
                    "INSERT INTO receivable_invoices(business_id,customer_id,reference,source_type,invoice_date,due_date,original_paise,notes,created_at) VALUES(?,?,?,'invoice',?,?,?,?,?)",
                    (principal.name, customer_id, ref, inv_date.isoformat() if inv_date else None, due.isoformat(), total, item.notes, now),
                )
                invoice_id = cur.lastrowid
                if opening:
                    conn.execute(
                        "INSERT INTO receivable_payments(business_id,invoice_id,amount_paise,payment_date,reference,kind,created_at) VALUES(?,?,?,?,?,'opening',?)",
                        (principal.name, invoice_id, opening, inv_date.isoformat() if inv_date else due.isoformat(), "CSV opening amount", now),
                    )
                audit(
                    conn,
                    principal.name,
                    "receivable.imported",
                    "invoice",
                    invoice_id,
                    {"reference": ref, "amount_paise": total, "opening_paid_paise": opening},
                )
                imported += 1
            except (ValueError, InvalidOperation) as exc:
                rejected.append({"row_number": item.row_number, "reason": str(exc)})
        audit(
            conn,
            principal.name,
            "receivable.import_completed",
            "import",
            body.filename,
            {"imported": imported, "unchanged": unchanged, "rejected": len(rejected)},
        )
    return {"imported": imported, "unchanged": unchanged, "rejected": rejected}


@router.get("/automation")
def get_automation_settings(request: Request, principal: Principal = require("viewer")):
    with _db(request).write() as conn:
        return {"settings": _get_automation_settings(conn, principal.name)}


@router.put("/automation")
def update_automation_settings(body: AutomationSettingsRequest, request: Request, principal: Principal = require("operator")):
    channels = list(dict.fromkeys(body.channels)) or ["email"]
    now_str = _now()
    with _db(request).write() as conn:
        _ensure_automation_table(conn)
        conn.execute(
            """INSERT INTO receivable_automation_settings
               (business_id, enabled, channels_json, pre_due_days, on_due_date, overdue_repeat_days, send_time, language, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(business_id) DO UPDATE SET
                   enabled=excluded.enabled,
                   channels_json=excluded.channels_json,
                   pre_due_days=excluded.pre_due_days,
                   on_due_date=excluded.on_due_date,
                   overdue_repeat_days=excluded.overdue_repeat_days,
                   send_time=excluded.send_time,
                   language=excluded.language,
                   updated_at=excluded.updated_at""",
            (
                principal.name,
                int(body.enabled),
                json.dumps(channels),
                body.pre_due_days,
                int(body.on_due_date),
                body.overdue_repeat_days,
                body.send_time,
                body.language,
                now_str,
            ),
        )
        audit(conn, principal.name, "receivable.automation_updated", "automation", principal.name, {"enabled": body.enabled, "channels": channels})
        return {"success": True, "settings": _get_automation_settings(conn, principal.name)}


@router.post("/automation/run")
def run_automation_now(request: Request, principal: Principal = require("operator")):
    service = _service(request)
    today = date.today()
    today_iso = today.isoformat()
    now_str = _now()
    with service.db.write() as conn:
        settings = _get_automation_settings(conn, principal.name)
        if not settings["enabled"]:
            raise APIError(409, "automation_disabled", "Enable receivables automation before running automated reminders.")
        invoices = _rows(conn, principal.name)
        channels = settings["channels"]
        processed = sent_count = skipped_count = failed_count = 0
        results = []

        for inv in invoices:
            if inv["outstanding_paise"] <= 0:
                continue
            due = date.fromisoformat(inv["due_date"])
            days_until_due = (due - today).days
            days_overdue = inv["days_overdue"]
            matches_rule = (
                (settings["pre_due_days"] > 0 and days_until_due == settings["pre_due_days"])
                or (settings["on_due_date"] and days_until_due == 0)
                or (days_overdue > 0 and (days_overdue == 1 or days_overdue % settings["overdue_repeat_days"] == 0))
                or days_overdue > 0
            )
            if not matches_rule:
                continue

            already_today = conn.execute(
                """SELECT 1 FROM receivable_followups
                   WHERE business_id=? AND invoice_id=? AND status IN ('sent','simulated') AND substr(created_at,1,10)=? LIMIT 1""",
                (principal.name, inv["id"], today_iso),
            ).fetchone()
            if already_today:
                skipped_count += 1
                continue

            processed += 1
            res = _dispatch_invoice_reminder(conn, service, principal.name, inv, channels, language=settings["language"])
            sent_count += res["sent_count"]
            skipped_count += res["skipped_count"]
            failed_count += res["failed_count"]
            results.extend(res["results"])

        conn.execute(
            "UPDATE receivable_automation_settings SET last_run_at=?, updated_at=? WHERE business_id=?",
            (now_str, now_str, principal.name),
        )
        audit(conn, principal.name, "receivable.automation_ran", "automation", principal.name, {"processed": processed, "sent_count": sent_count})
        return {
            "success": True,
            "processed": processed,
            "sent_count": sent_count,
            "skipped_count": skipped_count,
            "failed_count": failed_count,
            "results": results,
            "settings": _get_automation_settings(conn, principal.name),
        }


@router.post("/send-all")
def send_all_reminders(body: SendAllReceivablesRequest, request: Request, principal: Principal = require("operator")):
    service = _service(request)
    today = date.today().isoformat()
    channels = list(VALID_CHANNELS) if body.channel == "all" else [body.channel]
    with service.db.write() as conn:
        invoices = _rows(conn, principal.name)
        targets = []
        id_filter = set(body.invoice_ids) if body.invoice_ids else None
        for inv in invoices:
            if inv["outstanding_paise"] <= 0:
                continue
            if id_filter is not None and inv["id"] not in id_filter:
                continue
            if body.scope == "overdue" and not inv["is_overdue"]:
                continue
            if body.scope == "due_today_and_overdue" and not (inv["is_overdue"] or inv["due_date"] == today):
                continue
            targets.append(inv)

        if not targets:
            raise APIError(409, "no_matching_invoices", "No unpaid invoices match this send scope.")

        sent_count = skipped_count = failed_count = 0
        results = []
        for inv in targets:
            res = _dispatch_invoice_reminder(conn, service, principal.name, inv, channels, language=body.language)
            sent_count += res["sent_count"]
            skipped_count += res["skipped_count"]
            failed_count += res["failed_count"]
            results.extend(res["results"])

        return {
            "success": True,
            "processed": len(targets),
            "sent_count": sent_count,
            "skipped_count": skipped_count,
            "failed_count": failed_count,
            "results": results,
        }


@router.patch("/{invoice_id}")
def update_invoice(invoice_id: int, body: UpdateInvoiceRequest, request: Request, principal: Principal = require("operator")):
    with _db(request).write() as conn:
        inv_row = conn.execute(
            "SELECT * FROM receivable_invoices WHERE id=? AND business_id=?",
            (invoice_id, principal.name),
        ).fetchone()
        if not inv_row:
            raise APIError(404, "not_found", "Invoice not found.")
        cust_row = conn.execute(
            "SELECT * FROM receivable_customers WHERE id=? AND business_id=?",
            (inv_row["customer_id"], principal.name),
        ).fetchone()
        if not cust_row:
            raise APIError(404, "not_found", "Customer not found.")

        paid = conn.execute(
            "SELECT COALESCE(SUM(amount_paise),0) FROM receivable_payments WHERE invoice_id=? AND business_id=?",
            (invoice_id, principal.name),
        ).fetchone()[0]

        try:
            new_name = body.customer_name.strip() if body.customer_name is not None else cust_row["name"]
            if not new_name:
                raise ValueError("Customer name is required.")
            new_phone = re.sub(r"\s+", "", body.customer_phone or "") or None if body.customer_phone is not None else cust_row["phone"]
            new_email = (body.customer_email or "").strip().lower() or None if body.customer_email is not None else cust_row["email"]
            new_due = date.fromisoformat(body.due_date).isoformat() if body.due_date is not None else inv_row["due_date"]
            if body.invoice_date is not None:
                new_inv_date = date.fromisoformat(body.invoice_date).isoformat() if body.invoice_date.strip() else None
            else:
                new_inv_date = inv_row["invoice_date"]
            new_total = _money(body.invoice_amount) if body.invoice_amount is not None else inv_row["original_paise"]
            if new_total <= 0:
                raise ValueError("Invoice amount must be greater than zero.")
            if new_total < paid:
                raise ValueError("Invoice amount cannot be less than amount already paid.")
            new_notes = body.notes if body.notes is not None else inv_row["notes"]
        except (ValueError, InvalidOperation) as exc:
            raise APIError(422, "invalid_invoice_update", str(exc))

        conn.execute(
            "UPDATE receivable_customers SET name=?, phone=?, email=? WHERE id=? AND business_id=?",
            (new_name, new_phone, new_email, inv_row["customer_id"], principal.name),
        )
        conn.execute(
            "UPDATE receivable_invoices SET invoice_date=?, due_date=?, original_paise=?, notes=? WHERE id=? AND business_id=?",
            (new_inv_date, new_due, new_total, new_notes, invoice_id, principal.name),
        )
        audit(conn, principal.name, "receivable.updated", "invoice", invoice_id, {"due_date": new_due, "original_paise": new_total})
        updated = next(x for x in _rows(conn, principal.name) if x["id"] == invoice_id)
        return {"success": True, "invoice": updated}


@router.get("/{invoice_id}/history")
def invoice_history(invoice_id: int, request: Request, principal: Principal = require("viewer")):
    with _db(request).read() as conn:
        invoice = conn.execute(
            "SELECT id FROM receivable_invoices WHERE id=? AND business_id=?",
            (invoice_id, principal.name),
        ).fetchone()
        if not invoice:
            raise APIError(404, "not_found", "Invoice not found.")
        payments = [
            dict(r)
            for r in conn.execute(
                "SELECT amount_paise,payment_date,reference,kind,created_at FROM receivable_payments WHERE invoice_id=? AND business_id=? ORDER BY id",
                (invoice_id, principal.name),
            )
        ]
        followups = [
            dict(r)
            for r in conn.execute(
                "SELECT channel,body,status,intent,promise_date,created_at FROM receivable_followups WHERE invoice_id=? AND business_id=? ORDER BY id DESC",
                (invoice_id, principal.name),
            )
        ]
        return {"payments": payments, "followups": followups}


@router.post("/{invoice_id}/payments")
def record_payment(invoice_id: int, body: PaymentRequest, request: Request, principal: Principal = require("operator")):
    try:
        amount = _money(body.amount)
        paid_date = date.fromisoformat(body.payment_date)
    except (ValueError, InvalidOperation) as exc:
        raise APIError(422, "invalid_payment", str(exc))
    if amount <= 0:
        raise APIError(422, "invalid_payment", "Payment must be greater than zero.")
    db = _db(request)
    with db.write() as conn:
        invoice = conn.execute(
            "SELECT original_paise FROM receivable_invoices WHERE id=? AND business_id=?",
            (invoice_id, principal.name),
        ).fetchone()
        if not invoice:
            raise APIError(404, "not_found", "Invoice not found.")
        paid = conn.execute(
            "SELECT COALESCE(SUM(amount_paise),0) FROM receivable_payments WHERE invoice_id=? AND business_id=?",
            (invoice_id, principal.name),
        ).fetchone()[0]
        if amount > invoice["original_paise"] - paid:
            raise APIError(422, "overpayment", "Payment exceeds outstanding balance.")
        conn.execute(
            "INSERT INTO receivable_payments(business_id,invoice_id,amount_paise,payment_date,reference,kind,created_at) VALUES(?,?,?,?,?,'payment',?)",
            (principal.name, invoice_id, amount, paid_date.isoformat(), body.reference, _now()),
        )
        audit(
            conn,
            principal.name,
            "receivable.payment_recorded",
            "invoice",
            invoice_id,
            {"amount_paise": amount, "payment_date": paid_date.isoformat()},
        )
    return {"success": True, "invoice_id": invoice_id}


@router.post("/{invoice_id}/reminder")
def create_reminder(invoice_id: int, body: ReminderRequest, request: Request, principal: Principal = require("operator")):
    db = _db(request)
    with db.write() as conn:
        invoice = next((x for x in _rows(conn, principal.name) if x["id"] == invoice_id), None)
        if not invoice:
            raise APIError(404, "not_found", "Invoice not found.")
        if invoice["outstanding_paise"] <= 0:
            raise APIError(409, "settled_invoice", "Paid invoices are excluded from reminders.")
        message = _build_reminder_message(invoice, body.language)
        channel = body.channel if body.channel in VALID_CHANNELS else "preview"
        enabled = bool(invoice["customer_phone"]) if channel in ("whatsapp", "sms") else bool(invoice["customer_email"]) if channel == "email" else False
        status = "draft" if enabled or channel == "preview" else "unavailable"
        conn.execute(
            "INSERT INTO receivable_followups(business_id,invoice_id,channel,body,status,created_at) VALUES(?,?,?,?,?,?)",
            (principal.name, invoice_id, channel, message, status, _now()),
        )
        audit(conn, principal.name, "receivable.reminder_drafted", "invoice", invoice_id, {"channel": channel, "status": status})
        return {
            "message": message,
            "status": status,
            "channel": channel,
            "provider_available": False,
            "detail": "Preview and copy only; use Send to dispatch via configured channels.",
        }


@router.post("/{invoice_id}/send")
def send_invoice_reminder(invoice_id: int, body: SendReceivableRequest, request: Request, principal: Principal = require("operator")):
    service = _service(request)
    channels = list(VALID_CHANNELS) if body.channel == "all" else [body.channel]
    with service.db.write() as conn:
        invoice = next((x for x in _rows(conn, principal.name) if x["id"] == invoice_id), None)
        if not invoice:
            raise APIError(404, "not_found", "Invoice not found.")
        if invoice["outstanding_paise"] <= 0:
            raise APIError(409, "settled_invoice", "Paid invoices are excluded from reminders.")
        res = _dispatch_invoice_reminder(conn, service, principal.name, invoice, channels, custom_message=body.message, language=body.language)
        return {"success": True, **res}


@router.post("/{invoice_id}/reply")
def classify_reply(invoice_id: int, body: ReplyRequest, request: Request, principal: Principal = require("operator")):
    text = body.message.casefold()
    patterns = (
        ("promise", r"\b(pay|paid|paying)\b.*\b(friday|monday|tuesday|wednesday|thursday|tomorrow|\d{4}-\d{2}-\d{2})\b"),
        ("payment_claim", r"\b(already paid|have paid|payment done)\b"),
        ("send_invoice", r"\b(send|resend|share)\b.*\binvoice\b"),
        ("dispute", r"\b(wrong|incorrect|dispute|not correct)\b.*\b(amount|bill|invoice)\b"),
    )
    intent = next((label for label, pattern in patterns if re.search(pattern, text)), "review")
    status = "review" if intent in ("payment_claim", "dispute", "review") else "draft"
    db = _db(request)
    with db.write() as conn:
        if not conn.execute(
            "SELECT id FROM receivable_invoices WHERE id=? AND business_id=?",
            (invoice_id, principal.name),
        ).fetchone():
            raise APIError(404, "not_found", "Invoice not found.")
        promise_date = None
        if intent == "promise":
            match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
            if match:
                promise_date = match.group(1)
            else:
                intent = "promise_needs_date"
                status = "review"
        conn.execute(
            "INSERT INTO receivable_followups(business_id,invoice_id,channel,body,status,intent,promise_date,created_at) VALUES(?,?,'inbound',?,?,?,?,?)",
            (principal.name, invoice_id, body.message, status, intent, promise_date, _now()),
        )
        audit(
            conn,
            principal.name,
            "receivable.reply_classified",
            "invoice",
            invoice_id,
            {"intent": intent, "status": status, "promise_date": promise_date},
        )
    return {
        "intent": intent,
        "status": status,
        "promise_date": promise_date,
        "message": "A confirmed ISO promise date is needed before a promise is recorded." if intent == "promise_needs_date" else None,
    }
