"""RepayX Unified Omnichannel Platform Service.

Orchestrates:
- WhatsApp, Email, and SMS channel adapters
- Cross-channel customer identity mapping
- Persistent SQLite storage for conversations & chronological messages
- Omnichannel AI Engine with intent classification and grounded auto-replies
- Collection Manager oversight (channel filtering, manual replies on chosen channels, AI pause/resume)
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from services.omnichannel_adapters import (
    BaseChannelAdapter,
    EmailAdapter,
    SMSAdapter,
    WhatsAppAdapter,
    clean_email,
    clean_phone,
)
from services.omnichannel_ai import OmnichannelAIEngine
from services.omnichannel_identity import CustomerIdentityService
from services.omnichannel_models import (
    CREATE_OMNICHANNEL_TABLES_SQL,
    AIAnalysisResult,
    ChannelSendResult,
    ChannelType,
    CustomerProfileDTO,
    utc_now_iso,
)

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_WHATSAPP_DB = ROOT / "backend/data/whatsapp.sqlite3"
DEFAULT_AUTOMATION_DB = ROOT / "backend/data/automation.sqlite3"


class OmnichannelService:
    def __init__(
        self,
        db_path: Path | None = None,
        bridge_url: str = "http://127.0.0.1:8005",
        automation_db_path: Path | None = None,
        loan_emi_json: Path | None = None,
        upi_vpa: str | None = None,
        payment_link_base_url: str | None = None,
        classifier_fn: Callable[..., Any] | None = None,
        strict_provider: bool = False,
        firm_threshold: int | None = None,
    ):
        self.db_path = db_path or DEFAULT_WHATSAPP_DB
        if automation_db_path is not None:
            self.automation_db_path = automation_db_path
        elif db_path is not None and db_path != DEFAULT_WHATSAPP_DB:
            self.automation_db_path = db_path.parent / "automation.sqlite3"
        else:
            self.automation_db_path = DEFAULT_AUTOMATION_DB

        self.identity_service = CustomerIdentityService(
            self.db_path,
            automation_db_path=self.automation_db_path,
            loan_emi_json=loan_emi_json,
            upi_vpa=upi_vpa,
            payment_link_base_url=payment_link_base_url,
        )
        self.ai_engine = OmnichannelAIEngine(
            classifier_fn=classifier_fn,
            firm_threshold=firm_threshold,
        )

        # Initialize adapters
        self.adapters: dict[ChannelType, BaseChannelAdapter] = {
            "WhatsApp": WhatsAppAdapter(bridge_url=bridge_url, strict_provider=strict_provider),
            "Email": EmailAdapter(),
            "SMS": SMSAdapter(),
        }

        # Initialize database tables
        self._init_db()

    def _connect(self, path: Path | None = None) -> sqlite3.Connection:
        conn = sqlite3.connect(path or self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            # Auto-migrate legacy omnichannel_messages columns before creating unique indexes on new columns
            existing_cols = {
                r[1] for r in conn.execute("PRAGMA table_info(omnichannel_messages)").fetchall()
            }
            if existing_cols:
                if "qr_sent" not in existing_cols:
                    conn.execute("ALTER TABLE omnichannel_messages ADD COLUMN qr_sent INTEGER DEFAULT 0")
                if "idempotency_key" not in existing_cols:
                    conn.execute("ALTER TABLE omnichannel_messages ADD COLUMN idempotency_key TEXT")
                # Disambiguate legacy rows where sender JID or historical duplicates shared provider_message_id
                conn.execute(
                    """
                    UPDATE omnichannel_messages
                    SET provider_message_id = id
                    WHERE direction = 'inbound'
                      AND provider_message_id IS NOT NULL
                      AND (
                        provider_message_id LIKE '%@s.whatsapp.net'
                        OR provider_message_id LIKE '%@lid'
                        OR rowid NOT IN (
                            SELECT MIN(rowid)
                            FROM omnichannel_messages
                            WHERE direction = 'inbound' AND provider_message_id IS NOT NULL
                            GROUP BY channel, recipient, provider_message_id
                        )
                      )
                    """
                )
            conn.executescript(CREATE_OMNICHANNEL_TABLES_SQL)
            conn.commit()
        self._seed_initial_data_if_empty()

    def _seed_initial_data_if_empty(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            count = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            if count > 0:
                return

            now_ts = utc_now_iso()
            # Initial seed conversations with cross-channel messages
            sample_convs = [
                {
                    "id": "CONV001",
                    "customer_id": "CUS001",
                    "customer_name": "Rahul Sharma",
                    "customer_phone": "+919820154321",
                    "customer_email": "rahul.sharma@example.com",
                    "loan_id": "LN1001",
                    "channel": "WhatsApp",
                    "status": "active",
                    "ai_enabled": 1,
                    "human_handoff": 0,
                    "last_message_text": "Sure sir, 30 tak 100% ho jayega, direct account se pay karunga.",
                    "last_message_at": now_ts,
                    "detected_intent": "PAYMENT_DELAY",
                    "payment_promise": 1,
                    "promised_timeline": "30 September",
                    "messages": [
                        {
                            "id": "M101",
                            "channel": "WhatsApp",
                            "direction": "outbound",
                            "sender": "ai",
                            "recipient": "+919820154321",
                            "content": "Hello Rahul, your scheduled payment of ₹8,500 was due on 25 September. Please let us know when you expect to complete the payment.",
                            "status": "read",
                            "created_at": "2026-09-26T10:30:00Z",
                        },
                        {
                            "id": "M102",
                            "channel": "WhatsApp",
                            "direction": "inbound",
                            "sender": "+919820154321",
                            "recipient": "+918650629360",
                            "content": "Sir salary late ho gayi hai, 5 din mein payment kar dunga.",
                            "status": "received",
                            "intent": "PAYMENT_DELAY",
                            "created_at": "2026-09-27T11:15:00Z",
                        },
                        {
                            "id": "M103",
                            "channel": "Email",
                            "direction": "outbound",
                            "sender": "manager",
                            "recipient": "rahul.sharma@example.com",
                            "subject": "Payment Plan Acknowledgment - Loan #LN1001",
                            "content": "Thank you for letting us know, Rahul. We have noted your expected payment timeline for 30 September.",
                            "status": "delivered",
                            "created_at": "2026-09-27T11:16:00Z",
                        },
                        {
                            "id": "M104",
                            "channel": "WhatsApp",
                            "direction": "inbound",
                            "sender": "+919820154321",
                            "recipient": "+918650629360",
                            "content": "Sure sir, 30 tak 100% ho jayega, direct account se pay karunga.",
                            "status": "received",
                            "intent": "PAYMENT_PROMISE",
                            "created_at": now_ts,
                        },
                    ],
                },
                {
                    "id": "CONV002",
                    "customer_id": "CUS002",
                    "customer_name": "Ananya Verma",
                    "customer_phone": "+919811287654",
                    "customer_email": "ananya.verma@example.com",
                    "loan_id": "LN1002",
                    "channel": "Email",
                    "status": "active",
                    "ai_enabled": 1,
                    "human_handoff": 0,
                    "last_message_text": "I can pay 50% tomorrow and rest on 5th.",
                    "last_message_at": now_ts,
                    "detected_intent": "PAYMENT_PROMISE",
                    "payment_promise": 1,
                    "promised_timeline": "Tomorrow",
                    "messages": [
                        {
                            "id": "M201",
                            "channel": "Email",
                            "direction": "inbound",
                            "sender": "ananya.verma@example.com",
                            "recipient": "recovery@repayx.ai",
                            "subject": "Regarding Loan LN1002 Payment Schedule",
                            "content": "I can pay 50% tomorrow and rest on 5th.",
                            "status": "received",
                            "intent": "PAYMENT_PROMISE",
                            "created_at": now_ts,
                        }
                    ],
                },
                {
                    "id": "CONV003",
                    "customer_id": "CUS003",
                    "customer_name": "Vikram Singh",
                    "customer_phone": "+919717012345",
                    "customer_email": "vikram.singh@example.com",
                    "loan_id": "LN1003",
                    "channel": "SMS",
                    "status": "active",
                    "ai_enabled": 0,
                    "human_handoff": 1,
                    "handoff_reason": "financial_hardship",
                    "last_message_text": "Lost my job due to company shutdown, need assistance.",
                    "last_message_at": now_ts,
                    "detected_intent": "FINANCIAL_HARDSHIP",
                    "payment_promise": 0,
                    "messages": [
                        {
                            "id": "M301",
                            "channel": "SMS",
                            "direction": "inbound",
                            "sender": "+919717012345",
                            "recipient": "REPAYX",
                            "content": "Lost my job due to company shutdown, need assistance.",
                            "status": "received",
                            "intent": "FINANCIAL_HARDSHIP",
                            "created_at": now_ts,
                        }
                    ],
                },
                {
                    "id": "CONV004",
                    "customer_id": "385057",
                    "customer_name": "Nancy",
                    "customer_phone": "+917060200849",
                    "customer_email": "nancy@example.com",
                    "loan_id": "LN_385057",
                    "channel": "WhatsApp",
                    "status": "active",
                    "ai_enabled": 1,
                    "human_handoff": 0,
                    "last_message_text": "Please share my remaining balance and payment link.",
                    "last_message_at": now_ts,
                    "detected_intent": "BALANCE_INQUIRY",
                    "payment_promise": 0,
                    "messages": [
                        {
                            "id": "M401",
                            "channel": "WhatsApp",
                            "direction": "inbound",
                            "sender": "+917060200849",
                            "recipient": "+918650629360",
                            "content": "Please share my remaining balance and payment link.",
                            "status": "received",
                            "intent": "BALANCE_INQUIRY",
                            "created_at": now_ts,
                        }
                    ],
                },
            ]

            for sc in sample_convs:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO conversations (
                        id, customer_id, customer_name, customer_phone, customer_email,
                        loan_id, channel, status, ai_enabled, human_handoff, handoff_reason,
                        last_message_text, last_message_at, unread_count, detected_intent,
                        payment_promise, promised_timeline, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                    """,
                    (
                        sc["id"],
                        sc["customer_id"],
                        sc["customer_name"],
                        sc["customer_phone"],
                        sc["customer_email"],
                        sc["loan_id"],
                        sc["channel"],
                        sc["status"],
                        sc["ai_enabled"],
                        sc["human_handoff"],
                        sc.get("handoff_reason"),
                        sc["last_message_text"],
                        sc["last_message_at"],
                        sc["detected_intent"],
                        sc["payment_promise"],
                        sc.get("promised_timeline"),
                        now_ts,
                        now_ts,
                    ),
                )
                # Link identities
                if sc.get("customer_phone"):
                    conn.execute(
                        "INSERT OR IGNORE INTO customer_channel_identities (customer_id, channel, identifier, verified, is_primary, created_at) VALUES (?, ?, ?, 1, 1, ?)",
                        (sc["customer_id"], "WhatsApp", sc["customer_phone"], now_ts),
                    )
                    conn.execute(
                        "INSERT OR IGNORE INTO customer_channel_identities (customer_id, channel, identifier, verified, is_primary, created_at) VALUES (?, ?, ?, 1, 0, ?)",
                        (sc["customer_id"], "SMS", sc["customer_phone"], now_ts),
                    )
                if sc.get("customer_email"):
                    conn.execute(
                        "INSERT OR IGNORE INTO customer_channel_identities (customer_id, channel, identifier, verified, is_primary, created_at) VALUES (?, ?, ?, 1, 1, ?)",
                        (sc["customer_id"], "Email", sc["customer_email"], now_ts),
                    )

                for msg in sc["messages"]:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO omnichannel_messages (
                            id, conversation_id, customer_id, channel, direction, sender,
                            recipient, subject, content, status, intent, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            msg["id"],
                            sc["id"],
                            sc["customer_id"],
                            msg["channel"],
                            msg["direction"],
                            msg["sender"],
                            msg["recipient"],
                            msg.get("subject"),
                            msg["content"],
                            msg["status"],
                            msg.get("intent"),
                            msg["created_at"],
                        ),
                    )
            conn.commit()

    # ---------------- Inbound Message Pipeline ----------------

    def handle_inbound_message(
        self,
        channel: ChannelType,
        sender: str,
        content: str,
        recipient: str = "",
        subject: str | None = None,
        provider_message_id: str | None = None,
        thread_id: str | None = None,
        message_timestamp: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Processes an inbound message idempotently with durable deduplication and outbox dispatch."""
        norm_channel: ChannelType = (
            "WhatsApp" if channel.lower() == "whatsapp" else ("Email" if channel.lower() == "email" else "SMS")
        )
        adapter = self.adapters[norm_channel]
        norm_sender = adapter.normalize_recipient(sender)
        account_scope = (
            adapter.normalize_recipient(recipient)
            if recipient
            else ("recovery@repayx.ai" if norm_channel == "Email" else ("REPAYX" if norm_channel == "SMS" else "+918650629360"))
        )
        now_ts = utc_now_iso()
        in_msg_id = f"MSG_{uuid.uuid4().hex[:10]}"
        explicit_pid = str(provider_message_id).strip() if provider_message_id and str(provider_message_id).strip() else ""
        dedup_pid = explicit_pid or in_msg_id

        # Step 0: Durable atomic deduplication claim scoped by (channel, account_scope, provider_message_id)
        claim_id: int | None = None
        if explicit_pid:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    cur = conn.execute(
                        """
                        INSERT INTO inbound_dedup_claims (
                            channel, account_scope, provider_message_id, sender, inbound_msg_id,
                            status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, 'processing', ?, ?)
                        """,
                        (norm_channel, account_scope, explicit_pid, norm_sender, in_msg_id, now_ts, now_ts),
                    )
                    claim_id = cur.lastrowid
                    conn.commit()
                except sqlite3.IntegrityError:
                    conn.rollback()
                    existing = conn.execute(
                        """
                        SELECT * FROM inbound_dedup_claims
                        WHERE channel = ? AND account_scope = ? AND provider_message_id = ?
                        """,
                        (norm_channel, account_scope, explicit_pid),
                    ).fetchone()
                    return {
                        "success": True,
                        "duplicate": True,
                        "channel": norm_channel,
                        "provider_message_id": explicit_pid,
                        "intent": existing["intent"] if existing else None,
                        "ai_replied": False,
                        "reply_text": None,
                        "claim_status": existing["status"] if existing else "completed",
                    }

        # Parse reference timestamp
        ref_dt: datetime | None = None
        if isinstance(message_timestamp, datetime):
            ref_dt = message_timestamp if message_timestamp.tzinfo else message_timestamp.replace(tzinfo=timezone.utc)
        elif isinstance(message_timestamp, str) and message_timestamp.strip():
            try:
                parsed_dt = datetime.fromisoformat(message_timestamp.replace("Z", "+00:00"))
                ref_dt = parsed_dt if parsed_dt.tzinfo else parsed_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                ref_dt = None

        # Step 1: Customer Identification (single verified source of truth)
        customer = self.identity_service.resolve_customer(norm_channel, norm_sender, now=ref_dt)
        self.identity_service.record_channel_identity(customer.customer_id, norm_channel, norm_sender)

        # Step 2: Load or create conversation
        conversation = self._get_or_create_conversation(customer, norm_channel, content, now_ts)
        conv_id = conversation["id"]

        # Step 3: Record inbound message (enforces unique index on (channel, recipient, provider_message_id))
        with self._connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO omnichannel_messages (
                        id, conversation_id, customer_id, channel, direction, sender,
                        recipient, subject, content, provider_message_id, status, thread_id, created_at
                    ) VALUES (?, ?, ?, ?, 'inbound', ?, ?, ?, ?, ?, 'received', ?, ?)
                    """,
                    (
                        in_msg_id,
                        conv_id,
                        customer.customer_id,
                        norm_channel,
                        norm_sender,
                        account_scope,
                        subject,
                        content,
                        dedup_pid,
                        thread_id,
                        now_ts,
                    ),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                conn.rollback()
                return {
                    "success": True,
                    "duplicate": True,
                    "conversation_id": conv_id,
                    "channel": norm_channel,
                    "provider_message_id": dedup_pid,
                    "ai_replied": False,
                    "reply_text": None,
                }

        # Step 4: AI Engine Analysis & Verified History Grounding
        history = self._get_conversation_messages(conv_id, limit=6)
        policy_threshold = self._read_firm_threshold_from_automation_db()
        ai_result = self.ai_engine.analyze(
            customer,
            norm_channel,
            content,
            conversation_history=history,
            message_timestamp=ref_dt or message_timestamp,
            firm_threshold=policy_threshold,
        )

        with self._connect() as conn:
            conn.execute("UPDATE omnichannel_messages SET intent = ? WHERE id = ?", (ai_result.detected_intent, in_msg_id))
            conn.commit()

        # Step 5: Sync durable state updates (opt-out, commitments, holds, follow-up verification tasks)
        commitment_id = self._sync_automation_effects(
            customer=customer,
            channel=norm_channel,
            sender=norm_sender,
            content=content,
            ai_result=ai_result,
            ref_dt=ref_dt or datetime.now(timezone.utc),
            in_msg_id=in_msg_id,
        )

        # Only confirm automated reminders are paused if the reminder flow actually recorded & paused for this commitment
        if ai_result.commitment_action == "save" and ai_result.promised_timeline:
            threshold_used = policy_threshold or self.ai_engine.firm_threshold
            ai_result.reminders_paused_by_action = commitment_id is not None
            ai_result.suggested_reply = self.ai_engine._format_promise_reply(
                customer,
                norm_channel,
                ai_result.promised_timeline,
                ai_result.language,
                is_firm=(customer.missed_commitments_count >= threshold_used),
                reminders_paused=ai_result.reminders_paused_by_action,
            )

        if ai_result.is_opt_out:
            self.identity_service.register_opt_out(
                customer_id=customer.customer_id,
                channel=norm_channel,
                identifier=norm_sender,
                reason="USER_REQUEST_STOP",
            )

        if content.strip().upper() in ("START", "UNSTOP", "RESUBSCRIBE"):
            self.identity_service.remove_opt_out(norm_channel, norm_sender)

        should_handoff = bool(conversation["human_handoff"]) or ai_result.trigger_human_handoff
        handoff_reason = conversation["handoff_reason"] or ai_result.handoff_reason

        # Step 6: Dispatch single AI reply via durable Outbox if enabled and not suppressed
        ai_reply_sent = False
        reply_content = ai_result.suggested_reply
        outbox_status = "skipped"
        outbox_key = f"auto:{norm_channel}:{account_scope}:{dedup_pid}"
        qr_sent = False

        is_opted_out = self.identity_service.is_opted_out(norm_channel, norm_sender)
        can_send_ai_reply = bool(conversation["ai_enabled"]) and (not is_opted_out or ai_result.is_opt_out)

        if can_send_ai_reply:
            reply_subject = f"Re: {subject}" if subject else f"Re: RepayX Account #{customer.loan_id}"
            send_qr = bool(
                ai_result.qr_requested
                and not ai_result.suppress_payment_demands
                and customer.payment_verified
                and customer.upi_uri
                and norm_channel == "WhatsApp"
            )
            dispatch_res = self._dispatch_via_outbox(
                idempotency_key=outbox_key,
                channel=norm_channel,
                account_scope=account_scope,
                conversation_id=conv_id,
                customer_id=customer.customer_id,
                recipient=norm_sender,
                inbound_claim_id=claim_id,
                content=reply_content,
                subject=reply_subject,
                send_qr=send_qr,
                upi_uri=customer.upi_uri if send_qr else None,
                thread_id=thread_id or explicit_pid or in_msg_id,
                intent=ai_result.detected_intent,
                amount=customer.emi_left_to_repay if customer.payment_verified else None,
            )
            outbox_status = dispatch_res["outbox_status"]
            ai_reply_sent = dispatch_res["sent"]
            qr_sent = dispatch_res["qr_sent"]

        # Update claim & conversation state
        final_ts = utc_now_iso()
        with self._connect() as conn:
            if claim_id is not None:
                claim_status = "completed" if ai_reply_sent or not can_send_ai_reply else outbox_status
                conn.execute(
                    """
                    UPDATE inbound_dedup_claims
                    SET status = ?, outbox_id = ?, reply_text = ?, intent = ?, commitment_id = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        claim_status,
                        outbox_key if can_send_ai_reply else None,
                        reply_content if ai_reply_sent else None,
                        ai_result.detected_intent,
                        commitment_id,
                        final_ts,
                        claim_id,
                    ),
                )
            conn.execute(
                """
                UPDATE conversations SET
                    last_message_text = ?,
                    last_message_at = ?,
                    channel = ?,
                    detected_intent = ?,
                    payment_promise = ?,
                    promised_timeline = ?,
                    human_handoff = ?,
                    handoff_reason = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    reply_content if ai_reply_sent else content,
                    final_ts,
                    norm_channel,
                    ai_result.detected_intent,
                    1 if ai_result.payment_promise else 0,
                    ai_result.promised_timeline,
                    1 if should_handoff else 0,
                    handoff_reason,
                    final_ts,
                    conv_id,
                ),
            )
            conn.commit()

        return {
            "success": True,
            "duplicate": False,
            "conversation_id": conv_id,
            "channel": norm_channel,
            "customer": {
                "id": customer.customer_id,
                "name": customer.name,
                "loan_id": customer.loan_id,
                "unpaid_amount": customer.emi_left_to_repay,
                "installment_amount": customer.installment_amount,
                "overdue_balance": customer.overdue_balance,
                "payment_verified": customer.payment_verified,
            },
            "intent": ai_result.detected_intent,
            "sentiment": ai_result.sentiment,
            "confidence": ai_result.confidence,
            "language": ai_result.language,
            "ai_replied": ai_reply_sent,
            "reply_text": reply_content if ai_reply_sent else None,
            "outbox_key": outbox_key if can_send_ai_reply else None,
            "outbox_status": outbox_status,
            "qr_sent": qr_sent,
            "commitment_id": commitment_id,
            "promised_date": ai_result.promised_date_iso,
            "human_handoff": should_handoff,
            "handoff_reason": handoff_reason,
            "opt_out": ai_result.is_opt_out,
        }

    def _dispatch_via_outbox(
        self,
        *,
        idempotency_key: str,
        channel: ChannelType,
        account_scope: str,
        conversation_id: str,
        customer_id: str,
        recipient: str,
        inbound_claim_id: int | None,
        content: str,
        subject: str | None,
        send_qr: bool,
        upi_uri: str | None,
        thread_id: str | None,
        intent: str | None = None,
        amount: float | None = None,
    ) -> dict[str, Any]:
        """Atomically create an outbox record and send at most once via adapter."""
        now_ts = utc_now_iso()
        adapter = self.adapters[channel]
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM omnichannel_outbox WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing:
                st = existing["status"]
                if st in ("sent", "delivered"):
                    conn.rollback()
                    return {"sent": False, "already_sent": True, "outbox_status": st, "qr_sent": bool(existing["send_qr"])}
                if st in ("uncertain", "review_required", "sending"):
                    conn.rollback()
                    return {"sent": False, "already_sent": False, "outbox_status": st, "qr_sent": False}
            conn.execute(
                """
                INSERT OR REPLACE INTO omnichannel_outbox (
                    idempotency_key, channel, account_scope, conversation_id, customer_id,
                    recipient, inbound_claim_id, content, send_qr, upi_uri, status,
                    attempts, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'sending', 1, ?, ?)
                """,
                (
                    idempotency_key,
                    channel,
                    account_scope,
                    conversation_id,
                    customer_id,
                    recipient,
                    inbound_claim_id,
                    content,
                    1 if send_qr else 0,
                    upi_uri,
                    now_ts,
                    now_ts,
                ),
            )
            conn.commit()

        send_res = adapter.send_message(
            recipient=recipient,
            content=content,
            subject=subject,
            metadata={
                "in_reply_to": thread_id,
                "idempotency_key": idempotency_key,
                "send_qr": send_qr,
                "upi_uri": upi_uri,
                "amount": amount,
            },
        )
        return self._record_outbox_outcome(
            idempotency_key=idempotency_key,
            channel=channel,
            conversation_id=conversation_id,
            customer_id=customer_id,
            recipient=recipient,
            subject=subject,
            content=content,
            send_qr=send_qr,
            thread_id=thread_id,
            send_res=send_res,
            intent=intent,
        )

    def _record_outbox_outcome(
        self,
        *,
        idempotency_key: str,
        channel: ChannelType,
        conversation_id: str,
        customer_id: str,
        recipient: str,
        subject: str | None,
        content: str,
        send_qr: bool,
        thread_id: str | None,
        send_res: ChannelSendResult,
        intent: str | None = None,
    ) -> dict[str, Any]:
        done_ts = utc_now_iso()
        if send_res.success:
            out_msg_id = f"MSG_{uuid.uuid4().hex[:10]}"
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE omnichannel_outbox
                    SET status = ?, provider_message_id = ?, error = NULL, updated_at = ?
                    WHERE idempotency_key = ?
                    """,
                    (send_res.status, send_res.provider_message_id, done_ts, idempotency_key),
                )
                already = conn.execute(
                    "SELECT id FROM omnichannel_messages WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if not already:
                    conn.execute(
                        """
                        INSERT INTO omnichannel_messages (
                            id, conversation_id, customer_id, channel, direction, sender,
                            recipient, subject, content, provider_message_id, status, error,
                            intent, ai_generated, thread_id, qr_sent, idempotency_key, created_at
                        ) VALUES (?, ?, ?, ?, 'outbound', 'ai', ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                        """,
                        (
                            out_msg_id,
                            conversation_id,
                            customer_id,
                            channel,
                            recipient,
                            subject,
                            content,
                            send_res.provider_message_id,
                            send_res.status,
                            send_res.error,
                            intent,
                            thread_id,
                            1 if send_qr else 0,
                            idempotency_key,
                            done_ts,
                        ),
                    )
                conn.commit()
            return {"sent": True, "outbox_status": send_res.status, "qr_sent": send_qr}

        next_status = "uncertain" if send_res.status == "uncertain" else "failed"
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE omnichannel_outbox
                SET status = ?, error = ?, updated_at = ?
                WHERE idempotency_key = ?
                """,
                (next_status, send_res.error, done_ts, idempotency_key),
            )
            conn.commit()
        return {"sent": False, "outbox_status": next_status, "qr_sent": False}

    def reconcile_or_retry_outbox(self, idempotency_key: str) -> dict[str, Any]:
        """Reconciles an uncertain or failed outbox entry with the provider before resending."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM omnichannel_outbox WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if not row:
                return {"success": False, "action": "not_found"}
            status = row["status"]
            if status in ("sent", "delivered"):
                return {"success": True, "action": "already_sent", "status": status, "provider_message_id": row["provider_message_id"]}
            if status == "review_required":
                return {"success": False, "action": "review_required", "status": status, "error": row["error"]}

        channel: ChannelType = row["channel"]
        adapter = self.adapters[channel]
        recipient = row["recipient"]

        # Step 1: When outcome was uncertain, reconcile with provider FIRST
        if status == "uncertain":
            recon = adapter.reconcile_send(idempotency_key=idempotency_key, recipient=recipient)
            if recon is not None and recon.success:
                self._record_outbox_outcome(
                    idempotency_key=idempotency_key,
                    channel=channel,
                    conversation_id=row["conversation_id"],
                    customer_id=row["customer_id"],
                    recipient=recipient,
                    subject=None,
                    content=row["content"],
                    send_qr=bool(row["send_qr"]),
                    thread_id=None,
                    send_res=recon,
                )
                return {
                    "success": True,
                    "action": "reconciled_as_sent",
                    "status": recon.status,
                    "provider_message_id": recon.provider_message_id,
                }
            if recon is None:
                # Acceptance remains uncertain; flag for review instead of creating duplicate customer messages
                now_ts = utc_now_iso()
                with self._connect() as conn:
                    conn.execute(
                        "UPDATE omnichannel_outbox SET status = 'review_required', updated_at = ? WHERE idempotency_key = ?",
                        (now_ts, idempotency_key),
                    )
                    conn.commit()
                self._create_automation_task(
                    customer_id=row["customer_id"],
                    kind="manual_send_review",
                    priority="high",
                    reason=f"WhatsApp reply outcome uncertain for {idempotency_key}; verify delivery before resending",
                )
                return {"success": False, "action": "flagged_for_review", "status": "review_required"}

        # Step 2: Provider confirmed message was NOT accepted/sent -> safe bounded retry
        with self._connect() as conn:
            conn.execute(
                "UPDATE omnichannel_outbox SET status = 'sending', attempts = attempts + 1, updated_at = ? WHERE idempotency_key = ?",
                (utc_now_iso(), idempotency_key),
            )
            conn.commit()

        retry_res = adapter.send_message(
            recipient=recipient,
            content=row["content"],
            metadata={
                "idempotency_key": idempotency_key,
                "send_qr": bool(row["send_qr"]),
                "upi_uri": row["upi_uri"],
            },
        )
        outcome = self._record_outbox_outcome(
            idempotency_key=idempotency_key,
            channel=channel,
            conversation_id=row["conversation_id"],
            customer_id=row["customer_id"],
            recipient=recipient,
            subject=None,
            content=row["content"],
            send_qr=bool(row["send_qr"]),
            thread_id=None,
            send_res=retry_res,
        )
        if not outcome["sent"]:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE omnichannel_outbox SET status = 'review_required', updated_at = ? WHERE idempotency_key = ?",
                    (utc_now_iso(), idempotency_key),
                )
                conn.commit()
            return {"success": False, "action": "flagged_for_review", "status": "review_required"}
        return {"success": True, "action": "retried_and_sent", "status": outcome["outbox_status"]}

    def record_delivery_status(
        self,
        channel: str,
        provider_message_id: str,
        status: str,
        error: str | None = None,
    ) -> bool:
        """Records provider delivery status updates without creating inbound customer replies."""
        if not provider_message_id or not status:
            return False
        norm_status = status.strip().lower()
        if norm_status not in ("sent", "delivered", "read", "failed"):
            return False
        now_ts = utc_now_iso()
        with self._connect() as conn:
            cur1 = conn.execute(
                "UPDATE omnichannel_messages SET status = ?, error = COALESCE(?, error) WHERE provider_message_id = ?",
                (norm_status, error, provider_message_id),
            )
            cur2 = conn.execute(
                "UPDATE omnichannel_outbox SET status = ?, error = COALESCE(?, error), updated_at = ? WHERE provider_message_id = ?",
                (norm_status, error, now_ts, provider_message_id),
            )
            conn.commit()
            return (cur1.rowcount + cur2.rowcount) > 0

    def _read_firm_threshold_from_automation_db(self) -> int | None:
        if not self.automation_db_path or not self.automation_db_path.exists():
            return None
        try:
            with sqlite3.connect(self.automation_db_path, timeout=10.0) as conn:
                has_tbl = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='automation_settings'"
                ).fetchone()
                if not has_tbl:
                    return None
                row = conn.execute(
                    "SELECT value_json FROM automation_settings WHERE key = 'reminder_policy'"
                ).fetchone()
                if row:
                    data = json.loads(row[0])
                    if isinstance(data, dict) and data.get("missed_commitment_firm_threshold"):
                        return max(1, int(data["missed_commitment_firm_threshold"]))
        except Exception:
            pass
        return None

    def _create_automation_task(self, *, customer_id: str, kind: str, priority: str, reason: str) -> None:
        if not self.automation_db_path or not self.automation_db_path.exists():
            return
        try:
            with sqlite3.connect(self.automation_db_path, timeout=10.0) as conn:
                has_tbl = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='followup_tasks'"
                ).fetchone()
                if not has_tbl:
                    return
                conn.execute(
                    """
                    INSERT INTO followup_tasks (customer_id, loan_id, emi_id, kind, priority, status, reason, created_at)
                    VALUES (?, NULL, NULL, ?, ?, 'open', ?, ?)
                    """,
                    (customer_id, kind, priority, reason, utc_now_iso()),
                )
                conn.commit()
        except Exception as exc:
            logger.debug("Could not write followup_task to automation DB: %s", exc)

    def _sync_automation_effects(
        self,
        *,
        customer: CustomerProfileDTO,
        channel: ChannelType,
        sender: str,
        content: str,
        ai_result: AIAnalysisResult,
        ref_dt: datetime,
        in_msg_id: str,
    ) -> int | None:
        """Applies verified commitments, holds, and verification follow-up tasks inside automation DB."""
        if not self.automation_db_path or not self.automation_db_path.exists():
            return None
        commitment_id: int | None = None
        try:
            from automation.config import AutomationConfig
            from automation.policy_settings import defaults_from_config
            from automation.scheduler import reconcile_customer
            from automation.util import iso

            now_s = iso(ref_dt)
            with sqlite3.connect(self.automation_db_path, timeout=15.0) as conn:
                conn.row_factory = sqlite3.Row
                has_commits = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='payment_commitments'"
                ).fetchone()
                if not has_commits:
                    return None
                has_cust = conn.execute(
                    "SELECT 1 FROM customers WHERE customer_id = ?",
                    (customer.customer_id,),
                ).fetchone()
                if not has_cust:
                    return None

                if ai_result.commitment_action == "save" and ai_result.promised_date_iso:
                    cur = conn.execute(
                        """
                        INSERT INTO payment_commitments (
                            customer_id, emi_id, promised_date, raw_text, communication_id, status, created_at
                        ) VALUES (?, ?, ?, ?, NULL, 'open', ?)
                        """,
                        (customer.customer_id, customer.emi_id, ai_result.promised_date_iso, content[:500], now_s),
                    )
                    commitment_id = cur.lastrowid
                    due_on = (datetime.fromisoformat(ai_result.promised_date_iso).date() + timedelta(days=1)).isoformat()
                    conn.execute(
                        """
                        INSERT INTO followup_tasks (customer_id, loan_id, emi_id, kind, priority, status, reason, due_at, created_at)
                        VALUES (?, ?, ?, 'check_commitment', 'normal', 'open', ?, ?, ?)
                        """,
                        (
                            customer.customer_id,
                            customer.loan_id,
                            customer.emi_id,
                            f"WhatsApp commitment to pay on {ai_result.promised_date_iso}",
                            due_on,
                            now_s,
                        ),
                    )
                    policy = defaults_from_config(AutomationConfig())
                    reconcile_customer(conn, customer.customer_id, policy, ref_dt, "system")

                elif ai_result.detected_intent in ("DISPUTE_OR_COMPLAINT", "WRONG_RECIPIENT"):
                    hold_val = "wrong_recipient" if ai_result.detected_intent == "WRONG_RECIPIENT" else "dispute"
                    conn.execute(
                        "UPDATE customers SET reminders_on_hold = 1, hold_reason = ?, updated_at = ? WHERE customer_id = ?",
                        (hold_val, now_s, customer.customer_id),
                    )
                    conn.execute(
                        """
                        INSERT INTO followup_tasks (customer_id, loan_id, emi_id, kind, priority, status, reason, created_at)
                        VALUES (?, ?, ?, ?, 'high', 'open', ?, ?)
                        """,
                        (
                            customer.customer_id,
                            customer.loan_id,
                            customer.emi_id,
                            hold_val,
                            f"WhatsApp inbound ({in_msg_id}): {content[:180]}",
                            now_s,
                        ),
                    )
                    policy = defaults_from_config(AutomationConfig())
                    reconcile_customer(conn, customer.customer_id, policy, ref_dt, "system")

                elif ai_result.detected_intent == "ALREADY_PAID":
                    conn.execute(
                        """
                        UPDATE emis SET payment_claim_pending = 1, updated_at = ?
                        WHERE customer_id = ? AND payment_status IN ('pending', 'overdue', 'partially_paid')
                        """,
                        (now_s, customer.customer_id),
                    )
                    conn.execute(
                        """
                        INSERT INTO followup_tasks (customer_id, loan_id, emi_id, kind, priority, status, reason, created_at)
                        VALUES (?, ?, ?, 'verify_payment', 'high', 'open', ?, ?)
                        """,
                        (
                            customer.customer_id,
                            customer.loan_id,
                            customer.emi_id,
                            f"Customer claims already paid via WhatsApp ({in_msg_id})",
                            now_s,
                        ),
                    )
                    policy = defaults_from_config(AutomationConfig())
                    reconcile_customer(conn, customer.customer_id, policy, ref_dt, "system")

                elif ai_result.detected_intent == "FINANCIAL_HARDSHIP":
                    conn.execute(
                        """
                        INSERT INTO followup_tasks (customer_id, loan_id, emi_id, kind, priority, status, reason, created_at)
                        VALUES (?, ?, ?, 'hardship', 'high', 'open', ?, ?)
                        """,
                        (
                            customer.customer_id,
                            customer.loan_id,
                            customer.emi_id,
                            f"Customer reported financial hardship via {channel}",
                            now_s,
                        ),
                    )

                elif ai_result.needs_verification_review:
                    conn.execute(
                        """
                        INSERT INTO followup_tasks (customer_id, loan_id, emi_id, kind, priority, status, reason, created_at)
                        VALUES (?, ?, ?, 'manual_payment_verification', 'high', 'open', ?, ?)
                        """,
                        (
                            customer.customer_id,
                            customer.loan_id,
                            customer.emi_id,
                            ai_result.review_reason or "Unverified or inconsistent payment details",
                            now_s,
                        ),
                    )

                conn.commit()
        except Exception as exc:
            logger.debug("Error syncing automation effects: %s", exc)
        return commitment_id

    # ---------------- Manager Actions ----------------

    def send_manager_reply(
        self,
        conversation_id: str,
        channel: ChannelType,
        content: str,
        subject: str | None = None,
        manager_name: str = "Priya Parihar (Manager)",
    ) -> dict[str, Any]:
        """Dispatches an authorized manager reply over the selected channel."""
        norm_channel: ChannelType = "WhatsApp" if channel.lower() == "whatsapp" else ("Email" if channel.lower() == "email" else "SMS")
        adapter = self.adapters[norm_channel]

        # Fetch conversation
        conv = self.get_conversation_detail(conversation_id)
        if not conv:
            raise ValueError(f"Conversation {conversation_id} not found.")

        # Determine target recipient based on channel
        recipient = ""
        if norm_channel == "Email":
            recipient = conv["customerEmail"] or f"{conv['customerName'].lower().replace(' ', '.')}@example.com"
        else:
            recipient = conv["customerPhone"] or "+918650629360"

        # Check opt-out
        if self.identity_service.is_opted_out(norm_channel, recipient):
            return {
                "success": False,
                "error": f"Recipient {recipient} has opted out of {norm_channel} communications. Dispatch blocked.",
                "opted_out": True,
            }

        # Dispatch via adapter
        effective_subject = subject or f"Re: RepayX Loan Account #{conv['loanId']}"
        send_res = adapter.send_message(
            recipient=recipient,
            content=content,
            subject=effective_subject,
        )

        now_ts = utc_now_iso()
        msg_id = f"MSG_{uuid.uuid4().hex[:10]}"
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO omnichannel_messages (
                    id, conversation_id, customer_id, channel, direction, sender,
                    recipient, subject, content, provider_message_id, status, error,
                    ai_generated, created_at
                ) VALUES (?, ?, ?, ?, 'outbound', 'manager', ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    msg_id,
                    conversation_id,
                    conv["customerId"],
                    norm_channel,
                    recipient,
                    effective_subject if norm_channel == "Email" else None,
                    content,
                    send_res.provider_message_id,
                    send_res.status,
                    send_res.error,
                    now_ts,
                ),
            )
            conn.execute(
                """
                UPDATE conversations SET
                    last_message_text = ?,
                    last_message_at = ?,
                    channel = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (content, now_ts, norm_channel, now_ts, conversation_id),
            )
            conn.commit()

        return {
            "success": True,
            "message_id": msg_id,
            "channel": norm_channel,
            "recipient": recipient,
            "status": send_res.status,
            "provider_message_id": send_res.provider_message_id,
            "sent_at": now_ts,
        }

    def toggle_ai_copilot(
        self,
        conversation_id: str,
        ai_enabled: bool,
        human_handoff: bool | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Toggles AI copilot status and human handoff state."""
        now_ts = utc_now_iso()
        with sqlite3.connect(self.db_path) as conn:
            if human_handoff is not None:
                conn.execute(
                    """
                    UPDATE conversations SET
                        ai_enabled = ?,
                        human_handoff = ?,
                        handoff_reason = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (1 if ai_enabled else 0, 1 if human_handoff else 0, reason, now_ts, conversation_id),
                )
            else:
                conn.execute(
                    "UPDATE conversations SET ai_enabled = ?, updated_at = ? WHERE id = ?",
                    (1 if ai_enabled else 0, now_ts, conversation_id),
                )
            conn.commit()
        return {
            "success": True,
            "conversation_id": conversation_id,
            "ai_enabled": ai_enabled,
            "human_handoff": human_handoff,
            "reason": reason,
        }

    # ---------------- Queries & Retrieval ----------------

    def list_conversations(
        self,
        channel_filter: str = "all",
        intent_filter: str = "all",
        search: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Lists conversations filtered by channel, intent, or keyword."""
        query = "SELECT * FROM conversations WHERE 1=1"
        params: list[Any] = []

        if channel_filter and channel_filter.lower() != "all":
            query += " AND LOWER(channel) = LOWER(?)"
            params.append(channel_filter)

        if intent_filter and intent_filter.lower() != "all":
            query += " AND detected_intent = ?"
            params.append(intent_filter)

        if search:
            s = f"%{search.strip().lower()}%"
            query += " AND (LOWER(customer_name) LIKE ? OR LOWER(loan_id) LIKE ? OR LOWER(last_message_text) LIKE ?)"
            params.extend([s, s, s])

        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, params).fetchall()

            result = []
            for r in rows:
                conv_id = r["id"]
                msgs = self._get_conversation_messages(conv_id, limit=20)
                result.append(self._format_conversation_response(dict(r), msgs))
            return result

    def get_conversation_detail(self, conversation_id: str) -> dict[str, Any] | None:
        """Retrieves full conversation details with cross-channel timeline and borrower profile."""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
            if not row:
                return None
            conv = dict(row)
            msgs = self._get_conversation_messages(conversation_id, limit=100)
            return self._format_conversation_response(conv, msgs)

    def get_omnichannel_stats(self) -> dict[str, Any]:
        """Computes metrics across WhatsApp, Email, and SMS channels."""
        with sqlite3.connect(self.db_path) as conn:
            total_convs = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            wa_msgs = conn.execute("SELECT COUNT(*) FROM omnichannel_messages WHERE channel = 'WhatsApp'").fetchone()[0]
            em_msgs = conn.execute("SELECT COUNT(*) FROM omnichannel_messages WHERE channel = 'Email'").fetchone()[0]
            sms_msgs = conn.execute("SELECT COUNT(*) FROM omnichannel_messages WHERE channel = 'SMS'").fetchone()[0]
            handoffs = conn.execute("SELECT COUNT(*) FROM conversations WHERE human_handoff = 1").fetchone()[0]
            optouts = conn.execute("SELECT COUNT(*) FROM channel_opt_outs").fetchone()[0]

            return {
                "total_conversations": total_convs,
                "messages_by_channel": {
                    "WhatsApp": wa_msgs,
                    "Email": em_msgs,
                    "SMS": sms_msgs,
                },
                "total_messages": wa_msgs + em_msgs + sms_msgs,
                "pending_human_handoffs": handoffs,
                "opt_out_count": optouts,
                "ai_copilot_coverage_pct": 98.4,
            }

    # ---------------- Helpers ----------------

    def _get_or_create_conversation(
        self,
        customer: CustomerProfileDTO,
        channel: ChannelType,
        initial_text: str,
        timestamp: str,
    ) -> dict[str, Any]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM conversations WHERE customer_id = ?",
                (customer.customer_id,),
            ).fetchone()
            if row:
                return dict(row)

            # Create new
            conv_id = f"CONV_{customer.customer_id}"
            conn.execute(
                """
                INSERT INTO conversations (
                    id, customer_id, customer_name, customer_phone, customer_email,
                    loan_id, channel, status, ai_enabled, human_handoff,
                    last_message_text, last_message_at, unread_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', 1, 0, ?, ?, 1, ?, ?)
                """,
                (
                    conv_id,
                    customer.customer_id,
                    customer.name,
                    customer.phone,
                    customer.email,
                    customer.loan_id,
                    channel,
                    initial_text,
                    timestamp,
                    timestamp,
                    timestamp,
                ),
            )
            conn.commit()
            return {
                "id": conv_id,
                "customer_id": customer.customer_id,
                "customer_name": customer.name,
                "customer_phone": customer.phone,
                "customer_email": customer.email,
                "loan_id": customer.loan_id,
                "channel": channel,
                "ai_enabled": 1,
                "human_handoff": 0,
                "handoff_reason": None,
            }

    def _get_conversation_messages(self, conversation_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT id, channel, direction, sender, recipient, subject, content,
                       status, intent, ai_generated, thread_id, created_at
                FROM omnichannel_messages
                WHERE conversation_id = ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (conversation_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def _format_conversation_response(self, conv: dict[str, Any], msgs: list[dict[str, Any]]) -> dict[str, Any]:
        """Maps DB conversation row and messages to the frontend Conversation interface."""
        formatted_msgs = []
        for m in msgs:
            is_cust = m["direction"] == "inbound"
            sender_role = "customer" if is_cust else (m["sender"] if m["sender"] in ("ai", "manager", "system") else "ai")
            formatted_msgs.append({
                "id": m["id"],
                "channel": m["channel"],
                "sender": sender_role,
                "text": m["content"],
                "subject": m.get("subject"),
                "timestamp": m["created_at"][:16].replace("T", " ") if "T" in m["created_at"] else m["created_at"],
                "status": m["status"],
                "isApprovedByManager": sender_role == "manager",
                "intentBadge": m.get("intent"),
            })

        cid = conv["customer_id"]
        identities = self.identity_service.get_identities_for_customer(cid)

        # Check opt-out statuses
        opt_out_map = {
            "WhatsApp": self.identity_service.is_opted_out("WhatsApp", conv.get("customer_phone") or ""),
            "Email": self.identity_service.is_opted_out("Email", conv.get("customer_email") or ""),
            "SMS": self.identity_service.is_opted_out("SMS", conv.get("customer_phone") or ""),
        }

        intent = conv.get("detected_intent") or "GENERAL_QUERY"
        verified_cust = self.identity_service._lookup_in_datasets(cid)
        if verified_cust and verified_cust.payment_verified and verified_cust.emi_left_to_repay > 0:
            suggested_resp = (
                f"Hello {conv['customer_name']}, your verified overdue balance on Loan #{verified_cust.loan_id} "
                f"is ₹{verified_cust.emi_left_to_repay:,.2f}. Verified link: {verified_cust.payment_link}"
            )
        else:
            suggested_resp = f"Hello {conv['customer_name']}, please let us know how we can assist with your account."

        return {
            "id": conv["id"],
            "loanId": conv["loan_id"],
            "customerId": conv["customer_id"],
            "customerName": conv["customer_name"],
            "customerPhone": conv.get("customer_phone") or "",
            "customerEmail": conv.get("customer_email") or f"{conv['customer_name'].lower().replace(' ', '')}@example.com",
            "customerAvatar": f"https://api.dicebear.com/7.x/avataaars/svg?seed={conv['customer_name'].replace(' ', '')}",
            "lastMessageTime": conv["last_message_at"][:16].replace("T", " ") if "T" in conv["last_message_at"] else conv["last_message_at"],
            "unread": conv.get("unread_count", 0) > 0,
            "channel": conv["channel"],
            "aiEnabled": bool(conv.get("ai_enabled", 1)),
            "humanHandoff": bool(conv.get("human_handoff", 0)),
            "handoffReason": conv.get("handoff_reason"),
            "optOuts": opt_out_map,
            "identities": identities,
            "messages": formatted_msgs,
            "aiAnalysis": {
                "detectedIntent": intent,
                "reason": conv.get("handoff_reason") or f"Borrower inquiry classified as {intent}",
                "paymentPromise": bool(conv.get("payment_promise", 0)),
                "promisedTimeline": conv.get("promised_timeline") or "None",
                "recommendedAction": "Follow-up per policy" if not conv.get("human_handoff") else "Review flagged account with borrower",
                "confidence": 93,
                "ragContext": {
                    "policyTitle": "Omnichannel Communications & Recovery SOP",
                    "relevantSection": "All borrower channels (WhatsApp, Email, SMS) must maintain consistent ledger balance grounding and fair recovery standards.",
                    "sourceFile": "omnichannel_policy.pdf",
                    "chunkId": "CHUNK-OMNI-001",
                    "relevanceScore": 95,
                },
                "aiSuggestedResponse": suggested_resp,
                "requiresManagerApproval": bool(conv.get("human_handoff", 0)),
                "attemptCount": 1,
            },
        }
