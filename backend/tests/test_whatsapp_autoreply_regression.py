"""Focused regression tests for RepayX WhatsApp auto-reply deduplication, outbox safety,
adaptive NLU/history behavior, and single verified payment source.

All tests run completely offline with mocked WhatsApp providers — never sending live messages.
"""

from __future__ import annotations

import sqlite3
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from api.main import create_app  # noqa: E402
from config import Settings  # noqa: E402
from automation.config import AutomationConfig  # noqa: E402
from automation.db import Database  # noqa: E402
from automation.policy_settings import ReminderPolicy  # noqa: E402
from automation.scheduler import reconcile_customer  # noqa: E402
from automation.service import AutomationService  # noqa: E402
from services.omnichannel_adapters import BaseChannelAdapter  # noqa: E402
from services.omnichannel_models import ChannelSendResult, ChannelType, InboundMessageDTO  # noqa: E402
from services.omnichannel_service import OmnichannelService  # noqa: E402


class MockWhatsAppProvider(BaseChannelAdapter):
    """In-memory mocked WhatsApp provider tracking every outbound call and supporting reconciliation."""

    def __init__(self) -> None:
        self.sent_calls: list[dict[str, Any]] = []
        self.reconcile_calls: list[str] = []
        self.mode: str = "ok"  # ok | timeout | fail
        self.reconcile_outcome: str = "not_found"  # sent | not_found | indeterminate
        self.accepted_on_timeout_id: str = "wamid.TIMEOUT_ACCEPTED"

    @property
    def channel_type(self) -> ChannelType:
        return "WhatsApp"

    def normalize_recipient(self, recipient: str) -> str:
        digits = "".join(ch for ch in recipient if ch.isdigit())
        if len(digits) == 10:
            return f"+91{digits}"
        return f"+{digits}" if digits else ""

    def send_message(
        self,
        recipient: str,
        content: str,
        subject: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ChannelSendResult:
        norm = self.normalize_recipient(recipient)
        meta = dict(metadata or {})
        self.sent_calls.append({"recipient": norm, "content": content, "metadata": meta})
        if self.mode == "timeout":
            return ChannelSendResult(
                success=False,
                channel="WhatsApp",
                recipient=norm,
                provider_message_id="",
                status="uncertain",
                error="Simulated provider timeout",
            )
        if self.mode == "fail":
            return ChannelSendResult(
                success=False,
                channel="WhatsApp",
                recipient=norm,
                provider_message_id="",
                status="failed",
                error="Simulated provider failure",
            )
        pid = f"wamid.OUT_{len(self.sent_calls)}_{uuid.uuid4().hex[:6]}"
        return ChannelSendResult(
            success=True,
            channel="WhatsApp",
            recipient=norm,
            provider_message_id=pid,
            status="delivered",
            character_count=len(content),
            segments=1,
            raw_response={"id": pid, "qr_sent": bool(meta.get("send_qr"))},
        )

    def reconcile_send(
        self,
        idempotency_key: str,
        recipient: str,
        metadata: dict[str, Any] | None = None,
    ) -> ChannelSendResult | None:
        self.reconcile_calls.append(idempotency_key)
        norm = self.normalize_recipient(recipient)
        if self.reconcile_outcome == "sent":
            return ChannelSendResult(
                success=True,
                channel="WhatsApp",
                recipient=norm,
                provider_message_id=self.accepted_on_timeout_id,
                status="sent",
            )
        if self.reconcile_outcome == "indeterminate":
            return None
        return ChannelSendResult(
            success=False,
            channel="WhatsApp",
            recipient=norm,
            provider_message_id="",
            status="failed",
            error="not_found_on_provider",
        )

    def parse_inbound_webhook(
        self,
        payload: dict[str, Any] | str,
        headers: dict[str, str] | None = None,
    ) -> InboundMessageDTO:
        data = payload if isinstance(payload, dict) else {}
        return InboundMessageDTO(
            channel="WhatsApp",
            sender=self.normalize_recipient(str(data.get("phone") or "")),
            recipient=str(data.get("account_phone") or "+918650629360"),
            content=str(data.get("message") or ""),
            provider_message_id=data.get("message_id"),
        )


def _seed_automation_account(
    auto_db_path: Path,
    *,
    customer_id: str = "CUST_REG_1",
    name: str = "Rohan Mehta",
    phone: str = "+919811223344",
    loan_id: str = "LN-REG-101",
    emis: list[dict[str, Any]] | None = None,
    timezone_name: str = "Asia/Kolkata",
    repayment_options_verified: bool = False,
    reminders_on_hold: int = 0,
    hold_reason: str | None = None,
    missed_commitments: list[str] | None = None,
    razorpay_link: dict[str, Any] | None = None,
) -> Database:
    db = Database(auto_db_path)
    now_s = datetime(2026, 12, 3, 4, 30, tzinfo=timezone.utc).isoformat()
    with db.write() as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(customers)").fetchall()}
        if "repayment_options_verified" not in cols:
            conn.execute("ALTER TABLE customers ADD COLUMN repayment_options_verified INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            """
            INSERT INTO customers (
                customer_id, name, phone, email, timezone, whatsapp_enabled, sms_enabled,
                email_enabled, reminders_on_hold, hold_reason, repayment_options_verified,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 1, 1, 1, ?, ?, ?, ?, ?)
            """,
            (
                customer_id,
                name,
                phone,
                f"{customer_id.lower()}@example.com",
                timezone_name,
                reminders_on_hold,
                hold_reason,
                1 if repayment_options_verified else 0,
                now_s,
                now_s,
            ),
        )
        emi_rows = emis or [
            {
                "installment_key": "EMI-1",
                "due_date": "2026-11-20",
                "emi_amount": "8500.00",
                "amount_paid": "0",
                "payment_status": "overdue",
            }
        ]
        first_emi_id = None
        for idx, er in enumerate(emi_rows):
            cur = conn.execute(
                """
                INSERT INTO emis (
                    customer_id, loan_id, installment_key, due_date, emi_amount, amount_paid,
                    payment_status, payment_status_source, payment_status_updated_at, row_hash,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'test_seed', ?, ?, ?, ?)
                """,
                (
                    customer_id,
                    loan_id,
                    er["installment_key"],
                    er["due_date"],
                    er["emi_amount"],
                    er.get("amount_paid", "0"),
                    er.get("payment_status", "overdue"),
                    now_s,
                    f"hash_{customer_id}_{loan_id}_{idx}",
                    now_s,
                    now_s,
                ),
            )
            if first_emi_id is None:
                first_emi_id = cur.lastrowid

        for idx, pdate in enumerate(missed_commitments or []):
            conn.execute(
                """
                INSERT INTO payment_commitments (
                    customer_id, emi_id, promised_date, raw_text, status, created_at
                ) VALUES (?, ?, ?, ?, 'broken', ?)
                """,
                (customer_id, first_emi_id, pdate, f"Will pay on {pdate}", now_s),
            )

        if razorpay_link:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS razorpay_payment_links (
                    id TEXT PRIMARY KEY,
                    payment_link_id TEXT UNIQUE NOT NULL,
                    short_url TEXT NOT NULL,
                    customer_id TEXT NOT NULL,
                    loan_id TEXT NOT NULL,
                    amount REAL NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                INSERT INTO razorpay_payment_links (
                    id, payment_link_id, short_url, customer_id, loan_id, amount, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'created', ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    f"plink_{uuid.uuid4().hex[:10]}",
                    razorpay_link["short_url"],
                    customer_id,
                    loan_id,
                    razorpay_link["amount"],
                    now_s,
                    now_s,
                ),
            )
    return db


def _build_env(tmp_path: Path, **seed_kwargs):
    auto_db = tmp_path / "automation.sqlite3"
    wa_db = tmp_path / "whatsapp.sqlite3"
    db = _seed_automation_account(auto_db, **seed_kwargs)
    mock_wa = MockWhatsAppProvider()
    omni = OmnichannelService(
        db_path=wa_db,
        automation_db_path=auto_db,
        loan_emi_json=tmp_path / "missing_json.json",
        upi_vpa="repayx.verified@icici",
        payment_link_base_url="https://pay.verified.repayx/pay",
        strict_provider=True,
    )
    omni.adapters["WhatsApp"] = mock_wa
    return db, auto_db, wa_db, omni, mock_wa


def _make_webhook_client(tmp_path: Path, omni: OmnichannelService) -> TestClient:
    cfg = AutomationConfig(db_path=tmp_path / "automation.sqlite3", mode="sandbox", embedded_worker=False)
    auto_svc = AutomationService(config=cfg)
    app = create_app(Settings(cors_allowed_origins=["http://localhost:3000"]), automation=auto_svc)
    app.state.omnichannel = omni
    return TestClient(app)


# ---------------- 1. Single Reply, Deduplication, Concurrency & Outbox Reconciliation ----------------


def test_duplicate_webhook_delivery_and_status_events(tmp_path: Path):
    _, auto_db, _, omni, mock_wa = _build_env(tmp_path)
    client = _make_webhook_client(tmp_path, omni)

    payload = {
        "phone": "+919811223344",
        "message": "I will pay on 5th December",
        "message_id": "wamid.HBgM919811223344_001",
        "account_phone": "+918650629360",
        "timestamp": "2026-12-03T10:00:00+05:30",
        "from_me": False,
        "event_type": "message",
    }
    r1 = client.post("/api/whatsapp/webhook/incoming", json=payload)
    r2 = client.post("/api/whatsapp/webhook/incoming", json=payload)

    assert r1.status_code == 200 and r1.json()["duplicate"] is False
    assert r1.json()["dispatched_by_backend"] is True
    assert r2.status_code == 200 and r2.json()["duplicate"] is True
    assert r2.json()["auto_reply"] is False
    assert len(mock_wa.sent_calls) == 1
    assert mock_wa.sent_calls[0]["metadata"].get("send_qr") is False

    # Exactly 1 commitment saved
    with sqlite3.connect(auto_db) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM payment_commitments").fetchone()[0]
    assert cnt == 1

    # Outbound / delivery-status event and fromMe event must NEVER generate replies
    out_id = mock_wa.sent_calls[0]["metadata"]["idempotency_key"]
    status_res = client.post(
        "/api/whatsapp/webhook/incoming",
        json={"event_type": "status", "statuses": [{"id": mock_wa.sent_calls[0]["metadata"].get("id", ""), "status": "delivered"}]},
    )
    from_me_res = client.post(
        "/api/whatsapp/webhook/incoming",
        json={**payload, "message_id": "wamid.FROM_ME_1", "from_me": True},
    )
    assert status_res.json()["ignored"] is True
    assert from_me_res.json()["ignored"] is True
    assert len(mock_wa.sent_calls) == 1
    assert out_id is not None


def test_concurrent_workers_and_identical_text_distinct_ids(tmp_path: Path):
    _, auto_db, wa_db, omni, mock_wa = _build_env(tmp_path)

    # 8 concurrent threads racing on the exact same inbound message_id
    def _worker(_i: int):
        return omni.handle_inbound_message(
            channel="WhatsApp",
            sender="+919811223344",
            content="I will pay on 5th December",
            recipient="+918650629360",
            provider_message_id="wamid.CONCURRENT_RACE",
            message_timestamp="2026-12-03T10:00:00+05:30",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(8)))

    non_dups = [r for r in results if not r.get("duplicate")]
    dups = [r for r in results if r.get("duplicate")]
    assert len(non_dups) == 1
    assert len(dups) == 7
    assert len(mock_wa.sent_calls) == 1

    with sqlite3.connect(auto_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM payment_commitments").fetchone()[0] == 1

    # Two distinct inbound IDs with IDENTICAL text ("Ok") must BOTH receive 1 reply each
    a1 = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Ok",
        recipient="+918650629360",
        provider_message_id="wamid.OK_DISTINCT_1",
    )
    a2 = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Ok",
        recipient="+918650629360",
        provider_message_id="wamid.OK_DISTINCT_2",
    )
    assert a1["duplicate"] is False and a1["ai_replied"] is True
    assert a2["duplicate"] is False and a2["ai_replied"] is True
    assert len(mock_wa.sent_calls) == 3  # 1 promise + 2 distinct "Ok"

    # Account scoping: same provider_message_id on a different receiving business phone is NOT collided
    b1 = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Ok",
        recipient="+919800000001",
        provider_message_id="wamid.OK_DISTINCT_1",
    )
    assert b1["duplicate"] is False and b1["ai_replied"] is True
    assert len(mock_wa.sent_calls) == 4


def test_uncertain_timeout_reconciles_before_resending(tmp_path: Path):
    _, auto_db, wa_db, omni, mock_wa = _build_env(tmp_path)

    # Case A: Timeout on send, then provider confirms message WAS accepted -> 0 resends!
    mock_wa.mode = "timeout"
    res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Ok",
        recipient="+918650629360",
        provider_message_id="wamid.TIMEOUT_1",
    )
    assert res["outbox_status"] == "uncertain"
    assert res["ai_replied"] is False
    assert len(mock_wa.sent_calls) == 1

    mock_wa.reconcile_outcome = "sent"
    mock_wa.mode = "ok"
    rec = omni.reconcile_or_retry_outbox(res["outbox_key"])
    assert rec["action"] == "reconciled_as_sent"
    assert len(mock_wa.sent_calls) == 1  # No duplicate send!

    # Second call stays idempotent
    rec_again = omni.reconcile_or_retry_outbox(res["outbox_key"])
    assert rec_again["action"] == "already_sent"
    assert len(mock_wa.sent_calls) == 1

    # Case B: Timeout + indeterminate reconciliation -> flagged for review, NO blind resend!
    mock_wa.mode = "timeout"
    res2 = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Ok",
        recipient="+918650629360",
        provider_message_id="wamid.TIMEOUT_2",
    )
    assert len(mock_wa.sent_calls) == 2
    mock_wa.reconcile_outcome = "indeterminate"
    rec2 = omni.reconcile_or_retry_outbox(res2["outbox_key"])
    assert rec2["action"] == "flagged_for_review"
    assert len(mock_wa.sent_calls) == 2  # Never sent a duplicate!

    with sqlite3.connect(auto_db) as conn:
        task = conn.execute("SELECT kind FROM followup_tasks WHERE kind = 'manual_send_review'").fetchone()
    assert task is not None

    # Case C: Timeout + provider confirms NOT sent -> retries cleanly ONCE
    mock_wa.mode = "timeout"
    res3 = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Ok",
        recipient="+918650629360",
        provider_message_id="wamid.TIMEOUT_3",
    )
    mock_wa.mode = "ok"
    mock_wa.reconcile_outcome = "not_found"
    rec3 = omni.reconcile_or_retry_outbox(res3["outbox_key"])
    assert rec3["action"] == "retried_and_sent"
    assert len(mock_wa.sent_calls) == 4


# ---------------- 2. Screenshot Scenarios, Timezone Date Resolution & Reminder Pausing ----------------


def test_screenshot_ok_promise_pauses_reminders_and_no_extra_qr(tmp_path: Path):
    db, auto_db, _, omni, mock_wa = _build_env(tmp_path)

    # Reconcile an open pending reminder job for CUST_REG_1 BEFORE the promise
    now = datetime(2026, 12, 3, 4, 30, tzinfo=timezone.utc)
    policy = ReminderPolicy()
    with db.write() as conn:
        reconcile_customer(conn, "CUST_REG_1", policy, now, "test")
        open_jobs_before = conn.execute("SELECT COUNT(*) FROM reminder_jobs WHERE status IN ('pending','retry')").fetchone()[0]
    assert open_jobs_before >= 1

    # 1) "Ok" -> brief polite ack, no extra QR, no credit score threats
    ok_res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Ok",
        provider_message_id="wamid.SCR_OK",
    )
    assert ok_res["intent"] == "ACKNOWLEDGMENT"
    assert ok_res["qr_sent"] is False
    assert "Thanks for confirming" in ok_res["reply_text"]
    assert "credit score" not in ok_res["reply_text"].lower()

    # 2) "I will pay on 5th December" -> unambiguous future date (2026-12-05), 1 commitment saved, reminders PAUSED
    prom_res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="I will pay on 5th December",
        provider_message_id="wamid.SCR_PROMISE",
        message_timestamp="2026-12-03T10:00:00+05:30",
    )
    assert prom_res["intent"] == "PAYMENT_PROMISE"
    assert prom_res["promised_date"] == "2026-12-05"
    assert prom_res["qr_sent"] is False
    assert "paused automated payment reminders" in prom_res["reply_text"].lower()

    with sqlite3.connect(auto_db) as conn:
        open_jobs_after = conn.execute("SELECT COUNT(*) FROM reminder_jobs WHERE status IN ('pending','retry')").fetchone()[0]
        commit_row = conn.execute("SELECT promised_date, status FROM payment_commitments").fetchone()
    assert open_jobs_after == 0
    assert tuple(commit_row) == ("2026-12-05", "open")

    # 3) Ambiguous or past date -> asks clarification, saves NO commitment, does NOT claim reminders paused
    past_res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="I will pay on 1st December 2026",
        provider_message_id="wamid.SCR_PAST",
        message_timestamp="2026-12-03T10:00:00+05:30",
    )
    assert past_res["promised_date"] is None
    assert "paused" not in past_res["reply_text"].lower()
    assert "upcoming" in past_res["reply_text"].lower() or "past" in past_res["reply_text"].lower()

    ambig_res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="I will pay on 5th or 6th December",
        provider_message_id="wamid.SCR_AMBIG",
        message_timestamp="2026-12-03T10:00:00+05:30",
    )
    assert ambig_res["promised_date"] is None
    with sqlite3.connect(auto_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM payment_commitments").fetchone()[0] == 1  # Only 2026-12-05 saved


def test_screenshot_hardship_hinglish_and_verified_options_gate(tmp_path: Path):
    # Case 1: repayment_options_verified = False -> empathetic Hinglish, NO invented restructuring promises
    _, auto_db, _, omni, mock_wa = _build_env(tmp_path, repayment_options_verified=False)
    res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Mere pas nhi hai kuch",
        provider_message_id="wamid.HARD_1",
    )
    assert res["intent"] == "FINANCIAL_HARDSHIP"
    assert res["language"] == "hinglish"
    assert res["human_handoff"] is True
    assert "Samajh sakte hain" in res["reply_text"]
    assert "options" not in res["reply_text"].lower()
    assert res["qr_sent"] is False
    assert "pay.verified.repayx" not in res["reply_text"]

    # Case 2: repayment_options_verified = True -> mentions verified options
    tmp2 = tmp_path / "opt_verified"
    tmp2.mkdir()
    _, _, _, omni2, _ = _build_env(tmp2, repayment_options_verified=True)
    res2 = omni2.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Mere pas nhi hai kuch",
        provider_message_id="wamid.HARD_2",
    )
    assert "repayment options" in res2["reply_text"].lower()


# ---------------- 3. Repeated Missed Commitments, Already Paid, Disputed, Unclear & Classifier Failure ----------------


def test_repeated_missed_commitments_firm_even_when_polite_and_hardship_combo(tmp_path: Path):
    # Default threshold = 2 verified missed commitments
    _, _, _, omni, _ = _build_env(
        tmp_path,
        missed_commitments=["2026-11-10", "2026-11-25"],
    )
    polite_ok = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Ok",
        provider_message_id="wamid.FIRM_OK",
    )
    assert polite_ok["sentiment"] == "urgent"
    assert "previously agreed dates" in polite_ok["reply_text"].lower()
    assert "specific date" in polite_ok["reply_text"].lower()
    assert "credit score" not in polite_ok["reply_text"].lower()

    # Configurable higher threshold (e.g. threshold=3) stays gentle at 2 misses
    omni.ai_engine.firm_threshold = 3
    gentle_ok = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Ok",
        provider_message_id="wamid.GENTLE_OK",
    )
    assert "Thanks for confirming" in gentle_ok["reply_text"]

    # Reset threshold=2 and verify Hardship + Repeated Missed Commitments acknowledges hardship & routes to support
    omni.ai_engine.firm_threshold = 2
    hard_combo = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Mere pas nhi hai kuch",
        provider_message_id="wamid.FIRM_HARD",
    )
    assert hard_combo["intent"] == "FINANCIAL_HARDSHIP"
    assert hard_combo["human_handoff"] is True
    assert "Samajh sakte hain" in hard_combo["reply_text"]
    assert "support team" in hard_combo["reply_text"].lower()


def test_already_paid_disputed_wrong_recipient_suppress_payment_demands(tmp_path: Path):
    _, auto_db, _, omni, mock_wa = _build_env(tmp_path)

    paid_res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Maine payment kar diya hai",
        provider_message_id="wamid.PAID_1",
    )
    assert paid_res["intent"] == "ALREADY_PAID"
    assert paid_res["human_handoff"] is True
    assert "pay.verified.repayx" not in paid_res["reply_text"]

    # Subsequent inquiry while verification hold is active ALSO suppresses payment links
    follow_res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Send payment link",
        provider_message_id="wamid.PAID_FOLLOW",
    )
    assert "pay.verified.repayx" not in follow_res["reply_text"]

    # Wrong recipient on separate account
    t2 = tmp_path / "wrong_rec"
    t2.mkdir()
    _, adb2, _, omni2, _ = _build_env(t2, customer_id="CUST_WR", phone="+919811223355")
    wr_res = omni2.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223355",
        content="Galat number hai, mera loan nahi hai",
        provider_message_id="wamid.WR_1",
    )
    assert wr_res["intent"] == "WRONG_RECIPIENT"
    assert wr_res["human_handoff"] is True
    assert "pay.verified.repayx" not in wr_res["reply_text"]
    with sqlite3.connect(adb2) as conn:
        assert conn.execute("SELECT reminders_on_hold, hold_reason FROM customers").fetchone() == (1, "wrong_recipient")


def test_classifier_failure_and_low_confidence_fallback(tmp_path: Path):
    _, _, _, omni, _ = _build_env(tmp_path)

    def _boom(*_args):
        raise RuntimeError("Upstream LLM timeout")

    omni.ai_engine.classifier_fn = _boom
    fail_res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="I will pay soon",
        provider_message_id="wamid.FAIL_1",
    )
    assert fail_res["intent"] == "UNCLEAR"
    assert "clarify" in fail_res["reply_text"].lower()
    assert "pay.verified.repayx" not in fail_res["reply_text"]


# ---------------- 4. Single Verified Payment Source & Inconsistent / Unverified Data ----------------


def test_verified_single_source_distinguishes_installment_vs_overdue_and_single_qr_only_when_requested(tmp_path: Path):
    _, _, _, omni, mock_wa = _build_env(
        tmp_path,
        emis=[
            {"installment_key": "EMI-1", "due_date": "2026-11-05", "emi_amount": "8500.00", "payment_status": "overdue"},
            {"installment_key": "EMI-2", "due_date": "2026-11-25", "emi_amount": "8500.00", "payment_status": "overdue"},
        ],
    )
    # Ask balance -> clearly distinguishes installment (8,500) and overdue balance (17,000), single text msg, NO QR
    bal = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="What is my balance?",
        provider_message_id="wamid.VER_BAL",
    )
    assert "8,500.00" in bal["reply_text"]
    assert "17,000.00" in bal["reply_text"]
    assert "Installment Amount" in bal["reply_text"]
    assert "Overdue Balance" in bal["reply_text"]
    assert bal["qr_sent"] is False
    assert len(mock_wa.sent_calls) == 1

    # Explicitly ask for QR -> sends ONE single media+caption call with EXACT verified amount (17000.00, NEVER 14200!)
    qr_res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Please send QR code to pay",
        provider_message_id="wamid.VER_QR",
    )
    assert qr_res["qr_sent"] is True
    assert len(mock_wa.sent_calls) == 2
    last_meta = mock_wa.sent_calls[-1]["metadata"]
    assert last_meta["send_qr"] is True
    assert "am=17000.00" in last_meta["upi_uri"]
    assert "14200" not in last_meta["upi_uri"]


def test_inconsistent_payment_data_omits_payment_instructions_and_routes_to_review(tmp_path: Path):
    # Gateway payment link has stale/conflicting amount (14200) vs verified EMI overdue balance (8500)
    _, auto_db, _, omni, mock_wa = _build_env(
        tmp_path,
        emis=[{"installment_key": "EMI-1", "due_date": "2026-11-20", "emi_amount": "8500.00", "payment_status": "overdue"}],
        razorpay_link={"short_url": "https://rzp.io/i/stale14200", "amount": 14200.0},
    )
    res = omni.handle_inbound_message(
        channel="WhatsApp",
        sender="+919811223344",
        content="Send payment link and QR",
        provider_message_id="wamid.INCONSISTENT_1",
    )
    assert res["customer"]["payment_verified"] is False
    assert res["human_handoff"] is True
    assert res["handoff_reason"] == "payment_data_verification"
    assert res["qr_sent"] is False
    assert "stale14200" not in res["reply_text"]
    assert "upi://" not in res["reply_text"]
    assert "14,200" not in res["reply_text"]
    with sqlite3.connect(auto_db) as conn:
        t = conn.execute("SELECT kind FROM followup_tasks WHERE kind = 'manual_payment_verification'").fetchone()
    assert t is not None
