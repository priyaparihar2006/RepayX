"""Customer Identity Resolution and Channel Opt-Out Registry for RepayX Omnichannel."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from services.omnichannel_adapters import clean_email, clean_phone
from services.omnichannel_models import CustomerProfileDTO, utc_now_iso

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]

# Seeded demonstration sample accounts matching omnichannel_service initial seed rows.
# Production accounts resolve from automation.sqlite3 (authoritative ledger) or users_loan_emi_data.json.
SEEDED_DEMO_LEDGER: dict[str, dict[str, Any]] = {
    "CUS001": {
        "name": "Rahul Sharma",
        "phone": "+919820154321",
        "email": "rahul.sharma@example.com",
        "loan_id": "LN1001",
        "total_loan_amount": 75000.0,
        "emi_paid_amount": 25000.0,
        "emi_left_to_repay": 50000.0,
        "monthly_emi": 8500.0,
        "installment_amount": 8500.0,
        "overdue_balance": 50000.0,
        "days_past_due": 15,
        "risk_tier": "High Risk",
        "payment_link": "https://pay.repayx.ai/inv/CUS001",
    },
    "CUS002": {
        "name": "Ananya Verma",
        "phone": "+919876543210",
        "email": "ananya.verma@example.com",
        "loan_id": "LN1002",
        "total_loan_amount": 100000.0,
        "emi_paid_amount": 50000.0,
        "emi_left_to_repay": 50000.0,
        "monthly_emi": 12500.0,
        "installment_amount": 12500.0,
        "overdue_balance": 50000.0,
        "days_past_due": 12,
        "risk_tier": "Medium Risk",
        "payment_link": "https://pay.repayx.ai/inv/CUS002",
    },
    "CUS003": {
        "name": "Vikram Singh",
        "phone": "+919717012345",
        "email": "vikram.singh@example.com",
        "loan_id": "LN1003",
        "total_loan_amount": 60000.0,
        "emi_paid_amount": 36000.0,
        "emi_left_to_repay": 24000.0,
        "monthly_emi": 6000.0,
        "installment_amount": 6000.0,
        "overdue_balance": 24000.0,
        "days_past_due": 8,
        "risk_tier": "Medium Risk",
        "payment_link": "https://pay.repayx.ai/inv/CUS003",
    },
}


def build_verified_upi_uri(vpa: str, amount: float, loan_id: str, payee_name: str = "RepayX") -> str:
    """Build a canonical UPI intent URI from the single verified payable amount."""
    clean_vpa = (vpa or "").strip()
    if not clean_vpa or amount <= 0:
        return ""
    return (
        f"upi://pay?pa={quote(clean_vpa, safe='@._-')}"
        f"&pn={quote(payee_name)}"
        f"&am={amount:.2f}"
        f"&cu=INR"
        f"&tn={quote(f'Loan {loan_id}')}"
    )


class CustomerIdentityService:
    """Resolves borrowers across channels, loads single verified payable state, and enforces opt-outs."""

    def __init__(
        self,
        db_path: Path,
        automation_db_path: Path | None = None,
        loan_emi_json: Path | None = None,
        upi_vpa: str | None = None,
        payment_link_base_url: str | None = None,
    ):
        self.db_path = db_path
        self.automation_db_path = (
            automation_db_path
            if automation_db_path is not None
            else (ROOT / "backend/data/automation.sqlite3")
        )
        self.loan_emi_json = loan_emi_json if loan_emi_json is not None else (ROOT / "backend/data/users_loan_emi_data.json")
        self.upi_vpa = upi_vpa if upi_vpa is not None else os.getenv("REPAYX_UPI_VPA", "").strip()
        self.payment_link_base_url = (
            payment_link_base_url
            if payment_link_base_url is not None
            else os.getenv("PAYMENT_LINK_BASE_URL", "https://repay-x.vercel.app/pay").strip().rstrip("/")
        )

    def normalize_identifier(self, channel: str, identifier: str) -> str:
        """Normalizes identifier according to channel type."""
        if channel.lower() == "email":
            return clean_email(identifier)
        return clean_phone(identifier)

    def is_opted_out(self, channel: str, identifier: str) -> bool:
        """Checks if the identifier has opted out of communications on the given channel."""
        norm_id = self.normalize_identifier(channel, identifier)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            row = cursor.execute(
                "SELECT id FROM channel_opt_outs WHERE LOWER(channel) = LOWER(?) AND identifier = ?",
                (channel, norm_id),
            ).fetchone()
            return row is not None

    def register_opt_out(self, customer_id: str | None, channel: str, identifier: str, reason: str = "USER_REQUEST_STOP") -> bool:
        """Registers a customer's channel opt-out."""
        norm_id = self.normalize_identifier(channel, identifier)
        now_ts = utc_now_iso()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO channel_opt_outs (customer_id, channel, identifier, opted_out_at, reason)
                VALUES (?, ?, ?, ?, ?)
                """,
                (customer_id, channel, norm_id, now_ts, reason),
            )
            conn.commit()
        logger.info("Opt-out recorded for %s on channel %s (Reason: %s)", norm_id, channel, reason)
        return True

    def remove_opt_out(self, channel: str, identifier: str) -> bool:
        """Removes opt-out when customer resubscribes (e.g. sends START)."""
        norm_id = self.normalize_identifier(channel, identifier)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "DELETE FROM channel_opt_outs WHERE LOWER(channel) = LOWER(?) AND identifier = ?",
                (channel, norm_id),
            )
            conn.commit()
        logger.info("Opt-out removed for %s on channel %s", norm_id, channel)
        return True

    def record_channel_identity(self, customer_id: str, channel: str, identifier: str, is_primary: bool = True) -> None:
        """Links a channel identifier to a customer profile."""
        norm_id = self.normalize_identifier(channel, identifier)
        now_ts = utc_now_iso()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO customer_channel_identities (customer_id, channel, identifier, verified, is_primary, created_at)
                VALUES (?, ?, ?, 1, ?, ?)
                """,
                (customer_id, channel, norm_id, 1 if is_primary else 0, now_ts),
            )
            conn.commit()

    def get_identities_for_customer(self, customer_id: str) -> list[dict[str, Any]]:
        """Retrieves all channel identities linked to a customer."""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT channel, identifier, verified, is_primary FROM customer_channel_identities WHERE customer_id = ?",
                (str(customer_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def resolve_customer(
        self,
        channel: str,
        identifier: str,
        now: datetime | None = None,
    ) -> CustomerProfileDTO:
        """Identifies borrower by phone or email from verified authoritative ledger first."""
        norm_id = self.normalize_identifier(channel, identifier)
        is_email = channel.lower() == "email"
        ref_now = now or datetime.now(timezone.utc)

        # 1. Authoritative automation database (customers, emis, payment_commitments, razorpay_payment_links)
        auth_dto = self._lookup_in_automation_db(norm_id=norm_id, is_email=is_email, now=ref_now)
        if auth_dto is not None:
            return auth_dto

        # 2. Existing omnichannel identity / conversation link -> check automation DB / JSON / seeded demo ledger
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT customer_id FROM customer_channel_identities WHERE identifier = ?",
                (norm_id,),
            ).fetchone()
            if row:
                cid = row["customer_id"]
                profile = self._lookup_in_datasets(customer_id=cid, now=ref_now)
                if profile:
                    return profile

            if is_email:
                row_c = conn.execute(
                    "SELECT customer_id FROM conversations WHERE LOWER(customer_email) = LOWER(?)",
                    (norm_id,),
                ).fetchone()
            else:
                tail = norm_id[-10:] if len(norm_id) >= 10 else norm_id
                row_c = conn.execute(
                    "SELECT customer_id FROM conversations WHERE customer_phone = ? OR (LENGTH(?) >= 7 AND customer_phone LIKE ?)",
                    (norm_id, tail, f"%{tail}"),
                ).fetchone()
            if row_c:
                profile = self._lookup_in_datasets(customer_id=row_c["customer_id"], now=ref_now)
                if profile:
                    return profile

        # 3. Match in users_loan_emi_data.json
        if self.loan_emi_json.exists():
            try:
                records = json.loads(self.loan_emi_json.read_text(encoding="utf-8"))
                for r in records:
                    r_phone = clean_phone(str(r.get("phone", "")))
                    r_email = clean_email(
                        str(r.get("email") or f"{r.get('customer_name', '').lower().replace(' ', '')}@example.com")
                    )
                    if is_email:
                        if r_email and r_email == norm_id:
                            return self._dto_from_record(r, email=r_email)
                    else:
                        if r_phone and (
                            r_phone == norm_id
                            or (len(norm_id) >= 10 and r_phone.endswith(norm_id[-10:]))
                            or (len(r_phone) >= 10 and norm_id.endswith(r_phone[-10:]))
                        ):
                            return self._dto_from_record(r, email=r_email)
            except Exception as exc:
                logger.debug("Error checking JSON dataset: %s", exc)

        # 4. Seeded demo accounts fallback (when calling without prior conversation row)
        for cid, s in SEEDED_DEMO_LEDGER.items():
            if is_email and clean_email(s["email"]) == norm_id:
                return self._dto_from_seeded(cid, s)
            if not is_email and clean_phone(s["phone"]) == norm_id:
                return self._dto_from_seeded(cid, s)

        # 5. Unverified unknown sender — NEVER invent loan amounts or payment links
        short_id = norm_id[-4:] if len(norm_id) >= 4 else "001"
        return CustomerProfileDTO(
            customer_id=f"UNKNOWN_{short_id}",
            name=f"Borrower ({norm_id})",
            phone=norm_id if not is_email else "",
            email=norm_id if is_email else None,
            loan_id=f"UNVERIFIED_{short_id}",
            total_loan_amount=0.0,
            emi_paid_amount=0.0,
            emi_left_to_repay=0.0,
            monthly_emi=0.0,
            installment_amount=0.0,
            overdue_balance=0.0,
            days_past_due=0,
            risk_tier="Unknown",
            payment_link="",
            upi_uri="",
            payment_verified=False,
            payment_data_inconsistent=False,
            already_paid=False,
            repayment_options_verified=False,
            timezone="Asia/Kolkata",
            missed_commitments_count=0,
            data_source="unverified_unknown",
        )

    def _lookup_in_automation_db(
        self,
        *,
        norm_id: str | None = None,
        is_email: bool = False,
        customer_id: str | None = None,
        now: datetime | None = None,
    ) -> CustomerProfileDTO | None:
        if not self.automation_db_path or not self.automation_db_path.exists():
            return None
        try:
            with sqlite3.connect(self.automation_db_path) as conn:
                conn.row_factory = sqlite3.Row
                cols = {r[1] for r in conn.execute("PRAGMA table_info(customers)").fetchall()}
                if not cols:
                    return None
                if customer_id:
                    cust = conn.execute("SELECT * FROM customers WHERE customer_id = ?", (str(customer_id),)).fetchone()
                elif norm_id:
                    if is_email:
                        cust = conn.execute("SELECT * FROM customers WHERE LOWER(email) = LOWER(?)", (norm_id,)).fetchone()
                    else:
                        tail = norm_id[-10:] if len(norm_id) >= 10 else norm_id
                        cust = conn.execute(
                            "SELECT * FROM customers WHERE phone = ? OR (LENGTH(?) >= 7 AND phone LIKE ?)",
                            (norm_id, tail, f"%{tail}"),
                        ).fetchone()
                else:
                    cust = None

                if not cust:
                    return None

                cid = str(cust["customer_id"])
                tz_name = str(cust["timezone"] or "Asia/Kolkata")
                try:
                    today_date = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(tz_name)).date()
                except Exception:
                    tz_name = "Asia/Kolkata"
                    today_date = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(tz_name)).date()
                today_iso = today_date.isoformat()

                emis = conn.execute(
                    "SELECT * FROM emis WHERE customer_id = ? ORDER BY due_date ASC, id ASC",
                    (cid,),
                ).fetchall()
                if not emis:
                    return None

                # Pick active loan (earliest overdue/open loan, else latest paid loan)
                open_emis = [e for e in emis if e["payment_status"] in ("overdue", "partially_paid", "pending")]
                target_loan_id = str(open_emis[0]["loan_id"]) if open_emis else str(emis[0]["loan_id"])
                loan_emis = [e for e in emis if str(e["loan_id"]) == target_loan_id]

                total_sanctioned = Decimal("0")
                total_paid = Decimal("0")
                total_remaining = Decimal("0")
                overdue_remaining = Decimal("0")
                installment_remaining = Decimal("0")
                first_open_emi: sqlite3.Row | None = None
                inconsistent = False
                max_dpd = 0

                for e in loan_emis:
                    try:
                        amt = Decimal(str(e["emi_amount"]))
                        paid = Decimal(str(e["amount_paid"]))
                    except (InvalidOperation, TypeError):
                        inconsistent = True
                        continue
                    if amt <= 0 or paid < 0:
                        inconsistent = True
                    rem = max(Decimal("0"), amt - paid)
                    total_sanctioned += max(Decimal("0"), amt)
                    total_paid += max(Decimal("0"), paid)
                    if e["payment_status"] in ("overdue", "partially_paid", "pending"):
                        if e["payment_status"] == "paid" or rem <= 0:
                            inconsistent = True
                        if first_open_emi is None:
                            first_open_emi = e
                            installment_remaining = rem
                        total_remaining += rem
                        if e["payment_status"] in ("overdue", "partially_paid") or str(e["due_date"]) < today_iso:
                            overdue_remaining += rem
                        try:
                            due_d = datetime.fromisoformat(str(e["due_date"])).date()
                            dpd = max(0, (today_date - due_d).days)
                            if dpd > max_dpd:
                                max_dpd = dpd
                        except Exception:
                            pass

                already_paid = (first_open_emi is None) or (total_remaining <= 0 and not inconsistent)
                payable_dec = overdue_remaining if overdue_remaining > 0 else installment_remaining
                payable_float = round(float(payable_dec), 2)
                installment_float = round(float(installment_remaining), 2)
                overdue_float = round(float(overdue_remaining if overdue_remaining > 0 else installment_remaining), 2)

                # Reconcile missed commitments: count distinct commitments whose promised_date passed without payment
                missed_count = 0
                if not already_paid:
                    has_commits = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='payment_commitments'"
                    ).fetchone()
                    if has_commits:
                        rows_mc = conn.execute(
                            """
                            SELECT DISTINCT promised_date, id
                            FROM payment_commitments
                            WHERE customer_id = ?
                              AND promised_date IS NOT NULL
                              AND (status = 'broken' OR (status = 'open' AND promised_date < ?))
                            """,
                            (cid, today_iso),
                        ).fetchall()
                        # Distinct promised dates (or distinct commitments) that passed unpaid
                        missed_count = len({(r["promised_date"] or str(r["id"])) for r in rows_mc})

                # Resolve single verified payment link / UPI URI
                pay_link = ""
                upi_uri = ""
                payment_verified = False

                if not already_paid and not inconsistent and payable_float > 0:
                    # Check cached active Razorpay payment links for consistency
                    has_rzp = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='razorpay_payment_links'"
                    ).fetchone()
                    if has_rzp:
                        rzp_row = conn.execute(
                            """
                            SELECT short_url, amount, status
                            FROM razorpay_payment_links
                            WHERE customer_id = ? AND loan_id = ? AND status IN ('created', 'pending')
                            ORDER BY created_at DESC LIMIT 1
                            """,
                            (cid, target_loan_id),
                        ).fetchone()
                        if rzp_row:
                            if abs(float(rzp_row["amount"]) - payable_float) >= 0.01:
                                inconsistent = True
                            else:
                                pay_link = str(rzp_row["short_url"] or "")

                    # If no gateway link yet and not inconsistent, use verified configured PAYMENT_LINK_BASE_URL (if non-empty)
                    if not pay_link and not inconsistent and self.payment_link_base_url:
                        pay_link = f"{self.payment_link_base_url.rstrip('/')}/{quote(target_loan_id)}"

                    # Check UPI destination
                    vpa = str(cust["upi_vpa"]) if "upi_vpa" in cust.keys() and cust["upi_vpa"] else self.upi_vpa
                    if not inconsistent and vpa:
                        upi_uri = build_verified_upi_uri(vpa, payable_float, target_loan_id)

                    # Payment details are only verified if we have at least one verified destination & consistent positive amount
                    if not inconsistent and (pay_link or upi_uri):
                        payment_verified = True
                    else:
                        pay_link = ""
                        upi_uri = ""
                        payment_verified = False

                # Claim pending or hold flags
                claim_pending = any(bool(e["payment_claim_pending"]) for e in loan_emis if "payment_claim_pending" in e.keys())
                on_hold = bool(cust["reminders_on_hold"]) if "reminders_on_hold" in cust.keys() else False
                hold_reason = str(cust["hold_reason"]) if "hold_reason" in cust.keys() and cust["hold_reason"] else None
                if claim_pending and not hold_reason:
                    hold_reason = "payment_claim_pending"

                repay_opts_verified = bool(cust["repayment_options_verified"]) if "repayment_options_verified" in cust.keys() else False

                return CustomerProfileDTO(
                    customer_id=cid,
                    name=str(cust["name"] or "Valued Borrower"),
                    phone=clean_phone(str(cust["phone"] or "")),
                    email=clean_email(str(cust["email"])) if cust["email"] else None,
                    loan_id=target_loan_id,
                    total_loan_amount=round(float(total_sanctioned), 2),
                    emi_paid_amount=round(float(total_paid), 2),
                    emi_left_to_repay=payable_float,
                    monthly_emi=installment_float,
                    installment_amount=installment_float,
                    overdue_balance=overdue_float,
                    days_past_due=max_dpd,
                    risk_tier=str(first_open_emi["risk_tier"] or "Medium Risk") if first_open_emi and "risk_tier" in first_open_emi.keys() else "Medium Risk",
                    payment_link=pay_link,
                    upi_uri=upi_uri,
                    payment_verified=payment_verified,
                    payment_data_inconsistent=inconsistent,
                    already_paid=already_paid,
                    repayment_options_verified=repay_opts_verified,
                    timezone=tz_name,
                    missed_commitments_count=missed_count,
                    reminders_on_hold=on_hold or claim_pending,
                    hold_reason=hold_reason,
                    emi_id=int(first_open_emi["id"]) if first_open_emi else None,
                    data_source="automation_db",
                )
        except Exception as exc:
            logger.debug("Error looking up customer in automation DB: %s", exc)
            return None

    def _lookup_in_datasets(self, customer_id: str, now: datetime | None = None) -> CustomerProfileDTO | None:
        auth_dto = self._lookup_in_automation_db(customer_id=customer_id, now=now)
        if auth_dto is not None:
            return auth_dto

        if self.loan_emi_json.exists():
            try:
                records = json.loads(self.loan_emi_json.read_text(encoding="utf-8"))
                for r in records:
                    if str(r.get("customer_id")) == str(customer_id):
                        email = str(r.get("email") or f"{r.get('customer_name', '').lower().replace(' ', '')}@example.com")
                        return self._dto_from_record(r, email=email)
            except Exception:
                pass

        if str(customer_id) in SEEDED_DEMO_LEDGER:
            return self._dto_from_seeded(str(customer_id), SEEDED_DEMO_LEDGER[str(customer_id)])

        # Unknown / unverified conversation without authoritative ledger
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT * FROM conversations WHERE customer_id = ?",
                    (str(customer_id),),
                ).fetchone()
                if row:
                    return CustomerProfileDTO(
                        customer_id=str(row["customer_id"]),
                        name=row["customer_name"],
                        phone=row["customer_phone"] or "",
                        email=row["customer_email"],
                        loan_id=row["loan_id"],
                        total_loan_amount=0.0,
                        emi_paid_amount=0.0,
                        emi_left_to_repay=0.0,
                        monthly_emi=0.0,
                        installment_amount=0.0,
                        overdue_balance=0.0,
                        days_past_due=0,
                        risk_tier="Unknown",
                        payment_link="",
                        upi_uri="",
                        payment_verified=False,
                        payment_data_inconsistent=False,
                        data_source="unverified_conversation",
                    )
        except Exception:
            pass

        return None

    def _dto_from_seeded(self, cid: str, s: dict[str, Any]) -> CustomerProfileDTO:
        amt = float(s["emi_left_to_repay"])
        upi = build_verified_upi_uri(self.upi_vpa, amt, s["loan_id"]) if self.upi_vpa else ""
        return CustomerProfileDTO(
            customer_id=cid,
            name=s["name"],
            phone=s["phone"],
            email=s["email"],
            loan_id=s["loan_id"],
            total_loan_amount=float(s["total_loan_amount"]),
            emi_paid_amount=float(s["emi_paid_amount"]),
            emi_left_to_repay=amt,
            monthly_emi=float(s["monthly_emi"]),
            installment_amount=float(s["installment_amount"]),
            overdue_balance=float(s["overdue_balance"]),
            days_past_due=int(s["days_past_due"]),
            risk_tier=s["risk_tier"],
            payment_link=s["payment_link"],
            upi_uri=upi,
            payment_verified=True,
            data_source="seeded_demo",
        )

    def _dto_from_record(self, r: dict[str, Any], email: str | None = None) -> CustomerProfileDTO:
        cid = str(r.get("customer_id") or "")
        cname = r.get("customer_name") or "Valued Borrower"
        phone_val = clean_phone(str(r.get("phone", "")))
        loan_id = str(r.get("loan_id") or f"LN_{cid}")
        status_str = str(r.get("status") or "").strip().lower()

        raw_unpaid = r.get("emi_left_to_repay")
        try:
            unpaid = round(float(raw_unpaid), 2) if raw_unpaid is not None else 0.0
        except (TypeError, ValueError):
            unpaid = 0.0

        already_paid = status_str == "fully paid" or unpaid <= 0.0
        pay_link = str(r.get("payment_link") or "").strip() if not already_paid else ""
        upi_uri = build_verified_upi_uri(self.upi_vpa, unpaid, loan_id) if (not already_paid and unpaid > 0 and self.upi_vpa) else ""
        payment_verified = (not already_paid) and unpaid > 0 and bool(pay_link or upi_uri)

        return CustomerProfileDTO(
            customer_id=cid,
            name=cname,
            phone=phone_val,
            email=email or f"customer_{cid}@repayx.sample",
            loan_id=loan_id,
            total_loan_amount=float(r.get("total_loan_amount") or 0.0),
            emi_paid_amount=float(r.get("emi_paid_amount") or 0.0),
            emi_left_to_repay=unpaid,
            monthly_emi=float(r.get("monthly_emi") or 0.0),
            installment_amount=float(r.get("monthly_emi") or unpaid),
            overdue_balance=unpaid,
            days_past_due=int(r.get("days_past_due") or 0),
            risk_tier=r.get("risk_tier") or "High Risk",
            risk_score=float(r.get("risk_score") or 80.0),
            payment_link=pay_link if payment_verified else "",
            upi_uri=upi_uri,
            payment_verified=payment_verified,
            already_paid=already_paid,
            repayment_options_verified=bool(r.get("repayment_options_verified", False)),
            timezone=str(r.get("timezone") or "Asia/Kolkata"),
            data_source="users_loan_emi_json",
        )
