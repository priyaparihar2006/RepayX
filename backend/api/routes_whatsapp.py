from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from services.customer_service import CustomerService
from services.nlp_document_parser import NLPDocumentParser
from services.whatsapp_service import WhatsAppService

router = APIRouter(prefix="/api/whatsapp", tags=["whatsapp"])


def service(request: Request) -> WhatsAppService:
    return request.app.state.whatsapp

import hmac
from uuid import UUID
from typing import Annotated
from fastapi import Header
from pydantic import field_validator
from api.errors import APIError

def operator(request: Request, authorization: str | None = Header(default=None)) -> WhatsAppService:
    messaging = service(request)
    messaging.authorize(authorization)
    return messaging

class SendMetaMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    recipient: str = Field(pattern=r"^\+[1-9]\d{7,14}$")
    template: str = Field(pattern=r"^[a-z0-9_]{1,512}$")
    language: str = Field(pattern=r"^[a-z]{2,3}(?:_[A-Z]{2})?$")
    parameters: list[Annotated[str, Field(min_length=1, max_length=1024)]] = Field(default_factory=list, max_length=20)
    preview: str = Field(min_length=1, max_length=20000)
    confirm_send: Literal[True]

    @field_validator("parameters")
    @classmethod
    def not_blank(cls, values):
        if any(not v.strip() for v in values):
            raise ValueError("Template parameters must not be blank.")
        return values



def get_customer_service(request: Request) -> CustomerService | None:
    return request.app.state.resources.customers


class PairRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    phone_number: str = Field(default="+918650629360")
    user_name: str = Field(default="RepayX Collections Hub")
    device: str = Field(default="WhatsApp Web (Chrome / Windows)")


class PairCodeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    phone: str = Field(default="+918650629360")


class SendSingleMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    recipient: str = Field(min_length=8, max_length=20)
    message: str = Field(min_length=1, max_length=2000)
    customer_id: int | str | None = None
    customer_name: str | None = None
    template_name: str = "custom"
    request_id: str | None = None
    send_voice: bool = True
    audio_path: str | None = None

class VoiceTestRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    phone: str = Field(min_length=8, max_length=20)
    customer_name: str | None = "Priya"
    loan_id: str | None = "LN-2026-7891"
    unpaid_amount: float | None = 6500.0
    language: str | None = "hinglish"
    custom_script: str | None = None


class AutoDispatchRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    target_tier: Literal["all", "high", "medium", "unpaid_only"] = "high"
    tier: str | None = None
    template_id: str = "urgent_settlement"
    custom_body: str | None = None
    customer_ids: list[int] | None = None
    limit: int = Field(default=50, ge=1, le=500)


class IncomingMessageWebhook(BaseModel):
    model_config = ConfigDict(extra="ignore")
    phone: str = ""
    message: str = ""
    message_id: str | None = None
    id: str | None = None
    jid: str | None = None
    account_phone: str | None = None
    account_jid: str | None = None
    to: str | None = None
    timestamp: str | None = None
    from_me: bool = False
    event_type: str = "message"
    statuses: list[dict[str, Any]] | None = None


@router.get("/status")
def status(messaging: WhatsAppService = Depends(service)):
    return {"success": True, **messaging.configuration()}


@router.post("/qr/generate")
def generate_qr(messaging: WhatsAppService = Depends(service)):
    result = messaging.generate_qr()
    return {"success": True, **result}



@router.post("/qr/pair")
def qr_pair():
    raise APIError(410, "pairing_disabled", "Simulated pairing is disabled. Scan the real QR code from WhatsApp Web.")


@router.post("/auto-dispatch")
def auto_dispatch_legacy():
    raise APIError(410, "demo_directory_only", "The portfolio directory contains generated phone numbers. Use the named demo recipients instead.")

@router.post("/pair-code")
def pair_code(body: PairCodeRequest, messaging: WhatsAppService = Depends(service)):
    result = messaging.pair_by_code(phone=body.phone)
    return {"success": True, **result}


@router.post("/disconnect")
def disconnect(messaging: WhatsAppService = Depends(service)):
    result = messaging.disconnect()
    return {"success": True, **result}


@router.post("/reconnect")
def reconnect(messaging: WhatsAppService = Depends(service)):
    result = messaging.reconnect()
    return {"success": True, **result}


@router.get("/templates")
def templates(messaging: WhatsAppService = Depends(operator)):
    return {"success": True, "templates": messaging.templates()}


@router.get("/loan-emi-data")
def loan_emi_data(
    risk_tier: Literal["all", "high", "medium", "unpaid_only"] = "all",
    search: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    messaging: WhatsAppService = Depends(service),
):
    result = messaging.get_loan_emi_data(search=search, risk_tier=risk_tier, page=page, page_size=page_size)
    return {"success": True, **result}


@router.get("/defaulters")
def defaulters(
    risk_tier: Literal["all", "high", "medium", "unpaid_only"] = "all",
    search: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    messaging: WhatsAppService = Depends(service),
    customers: CustomerService | None = Depends(get_customer_service),
):
    result = messaging.get_defaulters(
        customer_service=customers,
        risk_tier=risk_tier,
        search=search,
        page=page,
        page_size=page_size,
    )
    return {"success": True, **result}


@router.post("/send")
def send_message(body: SendSingleMessage, messaging: WhatsAppService = Depends(service)):
    result = messaging.send(
        recipient=body.recipient,
        message_text=body.message,
        customer_id=body.customer_id,
        customer_name=body.customer_name,
        template_name=body.template_name,
        request_id=body.request_id,
        audio_path=body.audio_path,
        send_voice=body.send_voice,
    )
    return {"success": True, **result}

@router.post("/voice/test-send")
def test_send_voice(body: VoiceTestRequest, messaging: WhatsAppService = Depends(service)):
    """Generate girl voice note and send alongside text message to recipient."""
    from automation.voice_service import VoiceService, generate_conversational_voice_script
    from automation.config import get_automation_config
    cfg = get_automation_config()
    vs = VoiceService(cfg)
    script = body.custom_script or generate_conversational_voice_script(
        customer_name=body.customer_name,
        loan_id=body.loan_id,
        unpaid_amount=body.unpaid_amount,
        days_past_due=5,
        language=body.language or "hinglish",
    )
    a_path, dur, a_fn = vs.synthesize(script, voice_id="shimmer", language=body.language or "hinglish")
    if not a_path.is_file():
        raise APIError(500, "voice_generation_failed", "Could not synthesize girl voice audio.")
    res = messaging.send(
        recipient=body.phone,
        message_text=f"🚨 *RepayX Recovery Notice* 🚨\n\nDear *{body.customer_name or 'Priya'}*, your loan account *#{body.loan_id or 'LN-2026-7891'}* has an unpaid balance of *₹{body.unpaid_amount or 6500:,.2f}* (5 days past due).\n\nPlease clear your pending payment using your secure RepayX portal:\n👉 https://repay-x.vercel.app/pay/{body.loan_id or 'LN-2026-7891'}\n\n🎙️ *Voice Note from Recovery Officer attached below.* Reply to this chat for assistance.",
        customer_name=body.customer_name,
        loan_id=body.loan_id,
        unpaid_amount=body.unpaid_amount,
        days_past_due=5,
        audio_path=str(a_path.resolve()),
        send_voice=True,
    )
    return {
        "success": True,
        "script_spoken": script,
        "duration_seconds": dur,
        "audio_url": f"/api/media/voice/{a_fn}",
        "whatsapp_result": res,
    }


@router.post("/auto-dispatch")
def auto_dispatch(
    body: AutoDispatchRequest,
    messaging: WhatsAppService = Depends(service),
):
    tier = body.tier or body.target_tier or "high"
    if tier not in ["all", "high", "medium", "unpaid_only"]:
        tier = "high"
    result = messaging.ai_auto_outreach(target_tier=tier, limit=body.limit)
    return {"success": True, **result}


@router.post("/ai-auto-outreach")
def ai_auto_outreach(
    body: AutoDispatchRequest,
    messaging: WhatsAppService = Depends(service),
):
    tier = body.tier or body.target_tier or "high"
    if tier not in ["all", "high", "medium", "unpaid_only"]:
        tier = "high"
    result = messaging.ai_auto_outreach(target_tier=tier, limit=body.limit)
    return {"success": True, **result}


def _get_omnichannel(request: Request):
    omni = getattr(request.app.state, "omnichannel", None)
    if omni is None:
        from services.omnichannel_service import OmnichannelService
        omni = OmnichannelService()
        request.app.state.omnichannel = omni
    return omni


def _dispatch_whatsapp_inbound(body: IncomingMessageWebhook, request: Request) -> dict[str, Any]:
    """Process an inbound WhatsApp message via the deduplicated omnichannel pipeline."""
    event_kind = (body.event_type or "message").strip().lower()
    if body.from_me or event_kind != "message" or body.statuses:
        omni = _get_omnichannel(request)
        if body.statuses:
            for st in body.statuses:
                omni.record_delivery_status(
                    channel="WhatsApp",
                    provider_message_id=str(st.get("id") or st.get("provider_message_id") or ""),
                    status=str(st.get("status") or ""),
                    error=st.get("error"),
                )
        return {
            "success": True,
            "ignored": True,
            "reason": "non_customer_event",
            "auto_reply": False,
            "dispatched_by_backend": True,
        }

    if not body.phone.strip() or not body.message.strip():
        return {
            "success": True,
            "ignored": True,
            "reason": "empty_message",
            "auto_reply": False,
            "dispatched_by_backend": True,
        }

    omni = _get_omnichannel(request)
    msg_id = body.message_id or body.id
    recipient = body.account_phone or body.to or ""
    omni_res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender=body.phone,
        content=body.message,
        recipient=recipient,
        provider_message_id=msg_id,
        message_timestamp=body.timestamp,
    )
    return {
        "success": True,
        "dispatched_by_backend": True,
        "duplicate": bool(omni_res.get("duplicate")),
        "auto_reply": bool(omni_res.get("ai_replied")),
        "reply": omni_res.get("reply_text"),
        "reply_text": omni_res.get("reply_text"),
        "intent": omni_res.get("intent"),
        "sentiment": omni_res.get("sentiment"),
        "confidence": omni_res.get("confidence"),
        "language": omni_res.get("language"),
        "human_handoff": omni_res.get("human_handoff"),
        "handoff_reason": omni_res.get("handoff_reason"),
        "borrower": omni_res.get("customer"),
        "outbox_status": omni_res.get("outbox_status"),
        "qr_sent": bool(omni_res.get("qr_sent")),
    }


@router.post("/webhook/incoming")
def incoming_webhook(body: IncomingMessageWebhook, request: Request):
    return _dispatch_whatsapp_inbound(body, request)


@router.post("/ai-chat-reply")
def ai_chat_reply(body: IncomingMessageWebhook, request: Request):
    return _dispatch_whatsapp_inbound(body, request)


@router.get("/download/json")
def download_json(messaging: WhatsAppService = Depends(service)):
    file_path = messaging.settings.loan_emi_json
    if not file_path.exists():
        return Response(status_code=404, content="File not found")
    return FileResponse(
        path=str(file_path),
        filename="users_loan_emi_data.json",
        media_type="application/json",
    )


@router.get("/download/csv")
def download_csv(messaging: WhatsAppService = Depends(service)):
    file_path = messaging.settings.loan_emi_csv
    if not file_path.exists():
        return Response(status_code=404, content="File not found")
    return FileResponse(
        path=str(file_path),
        filename="users_loan_emi_data.csv",
        media_type="text/csv",
    )


@router.get("/download/env")
def download_env(messaging: WhatsAppService = Depends(service)):
    file_path = messaging.settings.loan_emi_env
    if not file_path.exists():
        return Response(status_code=404, content="File not found")
    return FileResponse(
        path=str(file_path),
        filename="repayx_whatsapp_config.env",
        media_type="text/plain",
    )


@router.get("/messages")
def messages(messaging: WhatsAppService = Depends(operator)):
    return {"success": True, **messaging.history()}


@router.get("/contacts")
def contacts(messaging: WhatsAppService = Depends(operator)):
    return {"success": True, "contacts": messaging.contacts()}


class DispatchExtractedRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    records: list[dict[str, Any]]


@router.post("/upload-defaulters-file")
async def upload_defaulters_file(
    file: UploadFile = File(...),
    auto_send: bool = Query(default=False),
    messaging: WhatsAppService = Depends(service),
):
    content_bytes = await file.read()
    filename = file.filename or "uploaded_file"
    records = NLPDocumentParser.parse_file(filename, content_bytes)

    dispatched_results = []
    if auto_send and records:
        for r in records:
            res = messaging.send(
                recipient=r.get("phone", "+918650629360"),
                message_text=r.get("generated_message", ""),
                customer_id=r.get("customer_id") if isinstance(r.get("customer_id"), int) else None,
                customer_name=r.get("customer_name"),
                template_name="nlp_file_extracted_due_notice",
            )
            dispatched_results.append({**res, "customer_name": r.get("customer_name")})

    return {
        "success": True,
        "filename": filename,
        "extracted_count": len(records),
        "records": records,
        "auto_sent": auto_send,
        "dispatched_count": len(dispatched_results),
        "dispatched_results": dispatched_results,
    }


@router.post("/dispatch-extracted")
def dispatch_extracted(
    body: DispatchExtractedRequest,
    messaging: WhatsAppService = Depends(service),
):
    dispatched = []
    for r in body.records:
        recipient = r.get("phone") or r.get("phone_number") or "+918650629360"
        msg = r.get("generated_message") or r.get("message_text") or (
            f"Dear {r.get('customer_name', 'Customer')}, your loan #{r.get('customer_id', '')} "
            f"has an overdue EMI balance of ₹{r.get('emi_left_to_repay', r.get('unpaid_amount', 0)):,.2f}. "
            f"Last date to pay: {r.get('last_date_to_pay', 'Immediate')}. Pay here: {r.get('payment_link', '')}"
        )
        res = messaging.send(
            recipient=recipient,
            message_text=msg,
            customer_id=r.get("customer_id") if isinstance(r.get("customer_id"), int) else None,
            customer_name=r.get("customer_name"),
            template_name="nlp_file_extracted_due_notice",
        )
        dispatched.append({**res, "customer_name": r.get("customer_name")})

    return {
        "success": True,
        "dispatched_count": len(dispatched),
        "dispatched": dispatched,
    }


# ============================================================================
# CSV-BASED INDIVIDUAL PER-CUSTOMER SCHEDULING ENDPOINTS
# ============================================================================

class ConfirmScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    records: list[dict[str, Any]]
    campaign_id: str = Field(default="default")


class UpdateScheduleTimeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schedule_id: str
    scheduled_message_time: str | None = None
    target_date: str | None = None
    timezone: str | None = None


class UpdateScheduleRecordRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schedule_id: str
    customer_name: str | None = None
    phone_number: str | None = None
    email: str | None = None
    loan_id: str | None = None
    unpaid_amount: float | None = None
    due_date: str | None = None
    days_past_due: int | None = None
    payment_status: str | None = None
    risk_category: str | None = None
    scheduled_message_time: str | None = None
    timezone: str | None = None
    payment_link: str | None = None


class UpdateLoanEmiRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    customer_id: Any
    customer_name: str | None = None
    phone: str | None = None
    total_loan_amount: float | None = None
    emi_paid_amount: float | None = None
    emi_left_to_repay: float | None = None
    monthly_emi: float | None = None
    days_past_due: int | None = None
    risk_tier: str | None = None
    payment_link: str | None = None
    payment_status: str | None = None


@router.post("/scheduled/preview-csv")
async def scheduled_preview_csv(
    file: UploadFile = File(...),
    target_date: str | None = Query(default=None),
    campaign_id: str = Query(default="default"),
    messaging: WhatsAppService = Depends(service),
):
    """Parses uploaded CSV, normalizes empty fields to null, and validates individual schedules."""
    content_bytes = await file.read()
    filename = file.filename or "uploaded_customers.csv"

    preview = messaging.scheduler.parse_csv_content(
        content_text_or_bytes=content_bytes,
        target_date_str=target_date,
        campaign_id=campaign_id,
    )

    return {
        **preview,
        "filename": filename,
    }


@router.post("/scheduled/confirm-schedule")
def scheduled_confirm_schedule(
    body: ConfirmScheduleRequest,
    messaging: WhatsAppService = Depends(service),
):
    """Persists confirmed customer schedules to SQLite and auto-dispatches due messages."""
    res = messaging.scheduler.save_confirmed_schedules(
        records=body.records,
        campaign_id=body.campaign_id,
    )
    try:
        # Trigger immediate dispatch for newly scheduled messages
        messaging.scheduler.process_due_jobs(messaging)
    except Exception:
        pass
    return res


@router.get("/scheduled/list")
def scheduled_list(
    campaign_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    messaging: WhatsAppService = Depends(service),
):
    """Retrieves paginated schedules and current scheduling statistics."""
    return messaging.scheduler.get_schedules(
        campaign_id=campaign_id,
        status=status,
        page=page,
        page_size=page_size,
    )


@router.put("/scheduled/update-time")
def scheduled_update_time(
    body: UpdateScheduleTimeRequest,
    messaging: WhatsAppService = Depends(service),
):
    """Updates the scheduled message time for an individual customer."""
    try:
        res = messaging.scheduler.update_schedule_time(
            schedule_id=body.schedule_id,
            scheduled_message_time=body.scheduled_message_time,
            target_date_str=body.target_date,
            timezone_str=body.timezone,
        )
        return res
    except ValueError as exc:
        return Response(status_code=400, content=str(exc))


@router.put("/scheduled/update-record")
def scheduled_update_record(
    body: UpdateScheduleRecordRequest,
    messaging: WhatsAppService = Depends(service),
):
    """Updates arbitrary fields for a single customer scheduled message."""
    try:
        data = body.model_dump(exclude_unset=True)
        schedule_id = data.pop("schedule_id")
        res = messaging.scheduler.update_schedule_record(schedule_id, data)
        return res
    except ValueError as exc:
        return Response(status_code=400, content=str(exc))


@router.put("/loan-emi-data/update")
def update_loan_emi_data(
    body: UpdateLoanEmiRequest,
    messaging: WhatsAppService = Depends(service),
):
    """Updates an individual borrower record in the loan EMI dataset."""
    try:
        data = body.model_dump(exclude_unset=True)
        customer_id = data.pop("customer_id")
        res = messaging.update_loan_emi_record(customer_id, data)
        return res
    except ValueError as exc:
        return Response(status_code=400, content=str(exc))


@router.post("/scheduled/process-due")
def scheduled_process_due(
    messaging: WhatsAppService = Depends(service),
):
    """Manually triggers evaluation and execution of due scheduled messages."""
    return messaging.scheduler.process_due_jobs(messaging)


class DispatchSingleScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schedule_id: str


@router.post("/scheduled/dispatch-now")
def scheduled_dispatch_now(
    body: DispatchSingleScheduleRequest,
    messaging: WhatsAppService = Depends(service),
):
    """Immediately dispatches and delivers an individual scheduled message."""
    try:
        res = messaging.scheduler.dispatch_single_now(body.schedule_id, messaging)
        return {"success": True, **res}
    except APIError:
        raise
    except Exception as exc:
        raise APIError(400, "dispatch_failed", str(exc))


@router.post("/scheduled/mark-delivered")
def scheduled_mark_delivered(
    body: DispatchSingleScheduleRequest,
    messaging: WhatsAppService = Depends(service),
):
    """Marks a scheduled message as delivered."""
    res = messaging.scheduler.mark_delivered(body.schedule_id)
    return {"success": True, **res}


@router.get("/scheduled/download-validation-report")
def scheduled_download_validation_report(
    campaign_id: str | None = Query(default=None),
    format: str = Query(default="csv"),
    messaging: WhatsAppService = Depends(service),
):
    """Downloads the validation report of imported schedules in CSV or JSON format."""
    schedules_data = messaging.scheduler.get_schedules(campaign_id=campaign_id, page=1, page_size=1000)
    items = schedules_data.get("schedules", [])

    if format.lower() == "json":
        report_bytes = json.dumps(items, indent=2).encode("utf-8")
        return Response(
            content=report_bytes,
            media_type="application/json",
            headers={"Content-Disposition": f"attachment; filename=repayx_validation_report_{campaign_id or 'all'}.json"},
        )

    # CSV report
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Customer ID", "Customer Name", "Phone Number", "Loan ID", "Unpaid Amount",
        "Due Date", "Days Past Due", "Payment Status", "Probability of Default",
        "Risk Category", "Scheduled Time", "Timezone", "Scheduled At", "Status",
        "Attempt Count", "Last Error",
    ])
    for it in items:
        writer.writerow([
            it.get("customer_id"),
            it.get("customer_name"),
            it.get("phone_number"),
            it.get("loan_id"),
            it.get("unpaid_amount"),
            it.get("due_date"),
            it.get("days_past_due"),
            it.get("payment_status"),
            it.get("probability_of_default"),
            it.get("risk_category"),
            it.get("scheduled_message_time") or "",
            it.get("timezone"),
            it.get("scheduled_message_at") or "",
            it.get("status"),
            it.get("attempt_count"),
            it.get("last_error") or "",
        ])

    csv_data = output.getvalue().encode("utf-8-sig")
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=repayx_validation_report_{campaign_id or 'all'}.csv"},
    )



@router.post("/messages")
def send_meta(body: SendMetaMessage, messaging: WhatsAppService = Depends(operator)):
    result = messaging.send_meta_cloud(str(body.request_id), body.recipient, body.template, body.language, body.parameters, body.preview)
    return {"success": True, **result}

@router.get("/webhook", response_class=PlainTextResponse)
def verify(request: Request, messaging: WhatsAppService = Depends(service)):
    params = request.query_params
    token = messaging.settings.verify_token
    if not token or params.get("hub.mode") != "subscribe" or not hmac.compare_digest(params.get("hub.verify_token", "").encode(), token.encode()):
        raise APIError(403, "verification_failed", "Webhook verification failed.")
    return params.get("hub.challenge", "")

@router.post("/webhook")
async def webhook(request: Request, messaging: WhatsAppService = Depends(service)):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > 1024 * 1024:
            raise APIError(413, "payload_too_large", "Webhook payload exceeds the size limit.")
    messaging.webhook(bytes(data), request.headers.get("x-hub-signature-256", ""))
    return {"success": True}
