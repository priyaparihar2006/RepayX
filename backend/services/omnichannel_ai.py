"""RepayX Omnichannel AI Engine: Structured NLU, Multilingual Support, Sentiment, History & Guardrails."""

from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, ValidationError

from automation.intents import resolve_promise_date
from services.omnichannel_models import (
    AIAnalysisResult,
    AIIntentType,
    ChannelType,
    CustomerProfileDTO,
    LanguageType,
    SentimentType,
)

logger = logging.getLogger(__name__)

# Default threshold for distinct missed commitments before switching to a firm-but-respectful tone.
# Configurable via MISSED_COMMITMENT_FIRM_THRESHOLD env var or ReminderPolicy.missed_commitment_firm_threshold.
DEFAULT_MISSED_COMMITMENT_FIRM_THRESHOLD = 2
LOW_CONFIDENCE_THRESHOLD = 0.65


class StructuredNLUOutput(BaseModel):
    """Schema for structured NLU predictions (from LLM or deterministic fallback)."""

    intent: AIIntentType
    sentiment: SentimentType = "neutral"
    confidence: float = Field(ge=0.0, le=1.0)
    language: LanguageType = "en"
    proposed_date_text: str | None = None
    proposed_date_iso: str | None = None
    hardship_present: bool = False
    already_paid: bool = False
    disputed_balance: bool = False
    wrong_recipient: bool = False
    qr_requested: bool = False
    reason: str = ""


class OmnichannelAIEngine:
    """Evaluates borrower messages across channels with verified ledger grounding and fair-recovery rules."""

    OPT_OUT_PATTERNS = re.compile(
        r"^\s*(?:stop|stop\s*all|unsubscribe|opt[\s-]?out|cease)\s*[.!]*\s*$"
        r"|\b(?:unsubscribe|opt\s*out|dont\s*message|do\s*not\s*(?:message|contact|text|call)|band\s*karo)\b",
        re.I,
    )
    DISPUTE_EXPLICIT_PATTERNS = re.compile(
        r"\b(?:harass(?:ment|ing)?|police|legal\s*action|ombudsman|complaint|dispute|disputed|fraud|scam|"
        r"galat\s*(?:bill|amount|balance)|extra\s*(?:charge|fee|penalty)|charges?\s*kyu|penalty\s*kyu)\b",
        re.I,
    )
    WRONG_RECIPIENT_PATTERNS = re.compile(
        r"\b(?:wrong\s*(?:person|number|recipient)|not\s*my\s*loan|never\s*(?:took|taken)|"
        r"galat\s*(?:number|aadmi|vyakti)|mera\s*loan\s*(?:nahi|nhi)|maine\s*loan\s*(?:nahi|nhi)\s*liya)\b|"
        r"गलत\s*(?:नंबर|व्यक्ति)",
        re.I,
    )
    ALREADY_PAID_PATTERNS = re.compile(
        r"\b(?:already\s*paid|have\s*paid|i\s*paid|paid\s*(?:it|already|yesterday|today|this\s*morning)|"
        r"payment\s*(?:is\s*)?(?:done|made|completed|successful)|made\s*the\s*payment|"
        r"maine\s*(?:payment|pay)\s*(?:kar|kr)\s*(?:di|diya)|payment\s*(?:kar|kr)\s*(?:di|diya)\s*(?:hai)?|"
        r"payment\s*ho\s*(?:gaya|gya)|bhar\s*diya|jama\s*kar\s*diya|transfer\s*kar\s*diya|bhej\s*diya)\b|"
        r"^\s*paid\s*[.!]*\s*$|भुगतान\s*कर\s*दिया|पेमेंट\s*कर\s*दिया",
        re.I,
    )
    HARDSHIP_PATTERNS = re.compile(
        r"\b(?:lost\s*(?:my\s*)?job|job\s*loss|unemployed|medical(?:\s*emergency)?|hospital(?:ized)?|"
        r"cannot\s*afford|can'?t\s*afford|no\s*money|broke|bankrupt|accident|critical\s*illness|"
        r"salary\s*(?:not|delayed|late)|financial\s*(?:problem|difficulty|crisis|hardship)|"
        r"mere\s*pa+s+\s*(?:abhi\s*)?(?:paise\s*|kuch\s*|koi\s*)?(?:na?hi+|nhi)(?:\s*(?:hai|h|hain))?|"
        r"(?:paise|paisa|rupay|money)\s*(?:na?hi+|nhi)\s*(?:hai|h|hain)|"
        r"kuch\s*(?:na?hi+|nhi)\s*(?:hai|h|hain)|paise\s*ki\s*(?:dikkat|kami|pareshani)|"
        r"abhi\s*possible\s*(?:na?hi+|nhi)|mushkil\s*hai)\b|"
        r"पैसे\s*नहीं|मेरे\s*पास\s*(?:कुछ\s*)?नहीं|नौकरी\s*छूट|अस्पताल",
        re.I,
    )
    MORE_TIME_PATTERNS = re.compile(
        r"\b(?:need\s*(?:some\s*)?more\s*time|more\s*time|extension|extend|postpone|grace\s*period|thoda\s*(?:time|samay))\b",
        re.I,
    )
    PROMISE_PATTERNS = re.compile(
        r"\b(?:will\s*pay|i'?ll\s*pay|going\s*to\s*pay|can\s*pay|shall\s*pay|promise\s*to\s*pay|"
        r"pay\s*(?:by|on|before|tomorrow|today|next|this|through)|"
        r"(?:kal|parso|aaj|\d{1,2}(?:st|nd|rd|th)?\s*(?:ko|tak)?)\s*(?:pay|payment|de\s*dunga|de\s*doonga|kar\s*dunga|kr\s*dunga|bhar\s*dunga|kar\s*denge)|"
        r"de\s*dunga|de\s*doonga|kar\s*dunga|kr\s*dunga|bhar\s*dunga|kar\s*denge|salary\s*(?:on|coming))\b|"
        r"दे\s*दूंगा|कर\s*दूंगा|भुगतान\s*कर\s*दूंगा",
        re.I,
    )
    BALANCE_PATTERNS = re.compile(
        r"\b(?:balance|how\s*much|left|remaining|pending\s*emi|outstanding|total\s*due|emi\s*due|due\s*amount|"
        r"kitna|kitne|baki\s*hai|statement)\b|बकाया|कितना",
        re.I,
    )
    LINK_PATTERNS = re.compile(
        r"\b(?:payment\s*link|link|pay\s*now|how\s*to\s*pay|where\s*to\s*pay|upi|qr(?:\s*code)?|bharat\s*qr|scanner|netbanking|payment\s*details)\b",
        re.I,
    )
    QR_REQUEST_PATTERNS = re.compile(
        r"\b(?:qr|qr\s*code|bharat\s*qr|scanner|scan\s*(?:and|to)\s*pay)\b",
        re.I,
    )
    CONCESSION_PATTERNS = re.compile(
        r"\b(?:discount|waiver|concession|settlement|ots|one[\s-]time|reduce|relie[fv])\b",
        re.I,
    )
    ACKNOWLEDGMENT_PATTERNS = re.compile(
        r"^\s*(?:ok(?:ay)?|k|kk|thanks?(?:\s*you)?|ty|got\s*it|noted|sure|alright|fine|"
        r"theek\s*hai|thik\s*hai|ok\s*ji|ji|haan(?:\s*ji)?|ha|accha|achha|samajh\s*gaya|dhanyavaad|shukriya|👍+|👌+)\s*[.!]*\s*$",
        re.I,
    )
    GREETING_PATTERNS = re.compile(
        r"\b(?:hello|hi|hey|good\s*morning|good\s*afternoon|good\s*evening|greetings|namaste|namaskar)\b|नमस्ते",
        re.I,
    )
    HINGLISH_MARKERS = re.compile(
        r"\b(?:mere|paas|pas|nahi|nhi|kuch|paise|paisa|rupay|kar|kr|dunga|doonga|denge|karunga|"
        r"bhara|bhar|bhej|chuka|galat|kitna|kitne|kab|tarikh|tareekh|aaj|kal|parso|pichhli|"
        r"tay|theek|thik|haan|ji|dhanyavaad|shukriya|kripya|bata|samajh|abhi|baad|mushkil|"
        r"pareshani|madad|kaunsi|paayenge|diya|gaya|gya|hoga|hogi|hai|hain|ko|tak|kyu)\b",
        re.I,
    )
    HOSTILE_MARKERS = re.compile(
        r"\b(?:fraud|scam|police|ombudsman|harass\w*|idiot|shut\s*up|bakwas|band\s*karo|case\s*kar)\b",
        re.I,
    )

    def __init__(
        self,
        classifier_fn: Callable[[str, list[dict[str, Any]] | None, str, str], dict[str, Any] | StructuredNLUOutput] | None = None,
        firm_threshold: int | None = None,
    ):
        self.classifier_fn = classifier_fn
        env_thresh = os.getenv("MISSED_COMMITMENT_FIRM_THRESHOLD", "").strip()
        if firm_threshold is not None:
            self.firm_threshold = max(1, int(firm_threshold))
        elif env_thresh.isdigit():
            self.firm_threshold = max(1, int(env_thresh))
        else:
            self.firm_threshold = DEFAULT_MISSED_COMMITMENT_FIRM_THRESHOLD

    def detect_language(self, text: str) -> LanguageType:
        if re.search(r"[\u0900-\u097F]", text):
            return "hi"
        if self.HINGLISH_MARKERS.search(text):
            return "hinglish"
        return "en"

    def detect_sentiment(self, text: str, customer: CustomerProfileDTO, has_hardship: bool) -> SentimentType:
        if self.HOSTILE_MARKERS.search(text):
            return "hostile"
        if has_hardship or self.HARDSHIP_PATTERNS.search(text):
            return "distressed"
        if self.DISPUTE_EXPLICIT_PATTERNS.search(text) or self.WRONG_RECIPIENT_PATTERNS.search(text) or self.ALREADY_PAID_PATTERNS.search(text):
            return "frustrated"
        if customer.missed_commitments_count >= self.firm_threshold:
            return "urgent"
        if self.ACKNOWLEDGMENT_PATTERNS.search(text) or self.PROMISE_PATTERNS.search(text):
            return "cooperative"
        return "neutral"

    def _deterministic_classify(self, text: str, customer: CustomerProfileDTO) -> StructuredNLUOutput:
        query = text.strip()
        lang = self.detect_language(query)
        has_hardship = bool(self.HARDSHIP_PATTERNS.search(query))
        qr_req = bool(self.QR_REQUEST_PATTERNS.search(query))
        sentiment = self.detect_sentiment(query, customer, has_hardship)

        if not query or len(query) <= 1 and not query.isalnum():
            return StructuredNLUOutput(
                intent="UNCLEAR",
                sentiment="neutral",
                confidence=0.35,
                language=lang,
                qr_requested=False,
                reason="Empty or non-verbal message requires clarification",
            )

        # Priority 1: Opt-out
        if self.OPT_OUT_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="OPT_OUT",
                sentiment=sentiment,
                confidence=0.99,
                language=lang,
                reason="Borrower explicitly requested communication opt-out",
            )

        # Priority 2: Explicit disputes / harassment / wrong recipient / already paid
        if self.DISPUTE_EXPLICIT_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="DISPUTE_OR_COMPLAINT",
                sentiment=sentiment,
                confidence=0.96,
                language=lang,
                disputed_balance=True,
                wrong_recipient=bool(self.WRONG_RECIPIENT_PATTERNS.search(query)),
                already_paid=bool(self.ALREADY_PAID_PATTERNS.search(query)),
                hardship_present=has_hardship,
                reason="Borrower disputed account, charges, or reported complaint",
            )

        if self.WRONG_RECIPIENT_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="WRONG_RECIPIENT",
                sentiment=sentiment,
                confidence=0.95,
                language=lang,
                wrong_recipient=True,
                reason="Sender indicated wrong recipient / does not own loan",
            )

        if self.ALREADY_PAID_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="ALREADY_PAID",
                sentiment=sentiment,
                confidence=0.95,
                language=lang,
                already_paid=True,
                reason="Customer claims payment was already completed",
            )

        # Priority 3: Financial hardship
        if has_hardship:
            return StructuredNLUOutput(
                intent="FINANCIAL_HARDSHIP",
                sentiment="distressed",
                confidence=0.95,
                language=lang,
                hardship_present=True,
                reason="Borrower expressed financial hardship or inability to pay currently",
            )

        # Priority 4: Simple acknowledgment ("Ok", "Theek hai", "Thanks")
        if self.ACKNOWLEDGMENT_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="ACKNOWLEDGMENT",
                sentiment="urgent" if customer.missed_commitments_count >= self.firm_threshold else "cooperative",
                confidence=0.96,
                language=lang,
                reason="Short acknowledgment from borrower",
            )

        # Priority 5: Promise to pay / commitment
        if self.PROMISE_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="PAYMENT_PROMISE",
                sentiment=sentiment,
                confidence=0.93,
                language=lang,
                proposed_date_text=query,
                reason="Customer indicated a payment commitment date",
            )

        # Priority 6: Concession / extension request
        if self.CONCESSION_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="DISCOUNT_CONCESSION",
                sentiment=sentiment,
                confidence=0.90,
                language=lang,
                reason="Customer asked for settlement or fee concession",
            )

        if self.MORE_TIME_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="PAYMENT_DELAY",
                sentiment=sentiment,
                confidence=0.88,
                language=lang,
                reason="Customer requested more time or extension",
            )

        # Priority 7: Balance inquiry
        if self.BALANCE_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="BALANCE_INQUIRY",
                sentiment=sentiment,
                confidence=0.94,
                language=lang,
                qr_requested=qr_req,
                reason="Customer inquired about loan balance or due amount",
            )

        # Priority 8: Payment link / QR request
        if self.LINK_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="PAYMENT_LINK",
                sentiment=sentiment,
                confidence=0.94,
                language=lang,
                qr_requested=qr_req,
                reason="Customer requested payment instructions, link, or QR",
            )

        # Priority 9: Greeting
        if self.GREETING_PATTERNS.search(query):
            return StructuredNLUOutput(
                intent="GREETING",
                sentiment=sentiment,
                confidence=0.90,
                language=lang,
                reason="General greeting from borrower",
            )

        # Priority 10: Ambiguous / low-confidence query -> ask short clarifying question
        return StructuredNLUOutput(
            intent="UNCLEAR",
            sentiment=sentiment,
            confidence=0.45,
            language=lang,
            reason="Message intent is unclear or ambiguous",
        )

    def _run_structured_classifier(
        self,
        text: str,
        customer: CustomerProfileDTO,
        conversation_history: list[dict[str, Any]] | None,
        msg_ts_iso: str,
    ) -> tuple[StructuredNLUOutput | None, bool]:
        """Run optional LLM/custom classifier and validate strictly; returns (output, failed)."""
        if self.classifier_fn is None:
            return self._deterministic_classify(text, customer), False
        try:
            raw = self.classifier_fn(text, conversation_history, customer.timezone or "Asia/Kolkata", msg_ts_iso)
            if isinstance(raw, StructuredNLUOutput):
                return raw, False
            if isinstance(raw, dict):
                return StructuredNLUOutput.model_validate(raw), False
            return None, True
        except (ValidationError, Exception) as exc:
            logger.warning("Structured AI classifier failed (%s); using neutral fallback.", exc)
            return None, True

    def analyze(
        self,
        customer: CustomerProfileDTO,
        channel: ChannelType,
        text: str,
        conversation_history: list[dict[str, Any]] | None = None,
        message_timestamp: datetime | str | None = None,
        firm_threshold: int | None = None,
    ) -> AIAnalysisResult:
        query = (text or "").strip()
        threshold = max(1, int(firm_threshold)) if firm_threshold is not None else self.firm_threshold

        # Resolve message timestamp in customer's account timezone
        tz_name = customer.timezone or "Asia/Kolkata"
        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = ZoneInfo("Asia/Kolkata")
        if isinstance(message_timestamp, datetime):
            ref_dt = message_timestamp if message_timestamp.tzinfo else message_timestamp.replace(tzinfo=timezone.utc)
        elif isinstance(message_timestamp, str) and message_timestamp.strip():
            try:
                parsed_dt = datetime.fromisoformat(message_timestamp.replace("Z", "+00:00"))
                ref_dt = parsed_dt if parsed_dt.tzinfo else parsed_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                ref_dt = datetime.now(timezone.utc)
        else:
            ref_dt = datetime.now(timezone.utc)
        today_local = ref_dt.astimezone(tz).date()

        nlu, classifier_failed = self._run_structured_classifier(
            query, customer, conversation_history, ref_dt.isoformat()
        )
        if classifier_failed or nlu is None:
            lang = self.detect_language(query)
            return AIAnalysisResult(
                detected_intent="UNCLEAR",
                confidence=0.0,
                reason="Classifier failed; neutral clarifying fallback applied",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Ask one neutral clarifying question",
                suggested_reply=self._format_unclear_reply(customer, channel, lang),
                sentiment="neutral",
                language=lang,
                suppress_payment_demands=True,
            )

        lang = nlu.language
        intent = nlu.intent
        sentiment = nlu.sentiment
        is_firm = customer.missed_commitments_count >= threshold

        # Application-level safety overrides for disputes, wrong recipient, paid claims, opt-out
        if intent == "OPT_OUT":
            return AIAnalysisResult(
                detected_intent="OPT_OUT",
                confidence=nlu.confidence,
                reason=nlu.reason or "Borrower requested opt-out",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Halt automated messaging on channel; record opt-out",
                suggested_reply=self._format_opt_out_reply(customer, channel, lang),
                is_opt_out=True,
                sentiment=sentiment,
                language=lang,
                suppress_payment_demands=True,
            )

        if intent == "DISPUTE_OR_COMPLAINT" or nlu.disputed_balance:
            return AIAnalysisResult(
                detected_intent="DISPUTE_OR_COMPLAINT",
                confidence=nlu.confidence,
                reason=nlu.reason or "Borrower disputed loan or balance",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Suppress payment demands and route to dispute review",
                suggested_reply=self._format_dispute_reply(customer, channel, lang),
                trigger_human_handoff=True,
                handoff_reason="dispute_investigation",
                sentiment=sentiment,
                language=lang,
                suppress_payment_demands=True,
                needs_verification_review=True,
                review_reason="dispute",
            )

        if intent == "WRONG_RECIPIENT" or nlu.wrong_recipient:
            return AIAnalysisResult(
                detected_intent="WRONG_RECIPIENT",
                confidence=nlu.confidence,
                reason=nlu.reason or "Wrong recipient reported",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Suppress payment demands and verify phone ownership",
                suggested_reply=self._format_wrong_recipient_reply(customer, channel, lang),
                trigger_human_handoff=True,
                handoff_reason="wrong_recipient_verification",
                sentiment=sentiment,
                language=lang,
                suppress_payment_demands=True,
                needs_verification_review=True,
                review_reason="wrong_recipient",
            )

        if intent == "ALREADY_PAID" or nlu.already_paid:
            return AIAnalysisResult(
                detected_intent="ALREADY_PAID",
                confidence=nlu.confidence,
                reason=nlu.reason or "Customer reported payment already completed",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Suppress payment demands and verify payment ledger/UTR",
                suggested_reply=self._format_already_paid_reply(customer, channel, lang),
                trigger_human_handoff=True,
                handoff_reason="payment_verification",
                sentiment=sentiment,
                language=lang,
                suppress_payment_demands=True,
                needs_verification_review=True,
                review_reason="verify_payment",
            )

        # Account already under unresolved hold / payment verification -> suppress new demands
        if customer.reminders_on_hold and intent not in ("BALANCE_INQUIRY",):
            return AIAnalysisResult(
                detected_intent=intent,
                confidence=nlu.confidence,
                reason=f"Account under hold ({customer.hold_reason or 'verification'}); demands suppressed",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Hold automated demands while account is under review",
                suggested_reply=self._format_on_hold_reply(customer, channel, lang),
                trigger_human_handoff=True,
                handoff_reason=customer.hold_reason or "account_on_hold",
                sentiment=sentiment,
                language=lang,
                suppress_payment_demands=True,
            )

        # Already fully paid in verified ledger
        if customer.already_paid and intent not in ("ACKNOWLEDGMENT", "GREETING"):
            return AIAnalysisResult(
                detected_intent="ALREADY_PAID",
                confidence=0.98,
                reason="Verified ledger shows no overdue balance",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Confirm no pending overdue amount on verified record",
                suggested_reply=self._format_ledger_paid_reply(customer, channel, lang),
                sentiment="cooperative",
                language=lang,
                suppress_payment_demands=True,
            )

        # Low confidence -> clarify cleanly without demands
        if nlu.confidence < LOW_CONFIDENCE_THRESHOLD or intent == "UNCLEAR":
            if is_firm and not nlu.hardship_present:
                return AIAnalysisResult(
                    detected_intent="UNCLEAR",
                    confidence=nlu.confidence,
                    reason="Unclear message with verified repeated missed commitments; requesting firm concrete date",
                    payment_promise=False,
                    promised_timeline=None,
                    recommended_action="Request specific realistic payment date firmly and respectfully",
                    suggested_reply=self._format_repeated_missed_reply(customer, channel, lang),
                    sentiment="urgent",
                    language=lang,
                )
            return AIAnalysisResult(
                detected_intent="UNCLEAR",
                confidence=nlu.confidence,
                reason="Low classification confidence or unclear intent",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Ask one short clarifying question",
                suggested_reply=self._format_unclear_reply(customer, channel, lang),
                sentiment=sentiment,
                language=lang,
                suppress_payment_demands=True,
            )

        # Financial hardship (with or without repeated missed commitments)
        if intent == "FINANCIAL_HARDSHIP" or nlu.hardship_present:
            return AIAnalysisResult(
                detected_intent="FINANCIAL_HARDSHIP",
                confidence=nlu.confidence,
                reason=(
                    "Borrower reported financial hardship alongside prior missed commitments; routed to counselor"
                    if is_firm
                    else "Borrower indicated financial hardship"
                ),
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Empathetic acknowledgment, ask realistic date, route to support/hardship workflow",
                suggested_reply=self._format_hardship_reply(customer, channel, lang, repeated_missed=is_firm),
                trigger_human_handoff=True,
                handoff_reason="financial_hardship",
                sentiment="distressed",
                language=lang,
                suppress_payment_demands=True,
            )

        # Simple acknowledgment ("Ok")
        if intent == "ACKNOWLEDGMENT":
            if is_firm:
                return AIAnalysisResult(
                    detected_intent="ACKNOWLEDGMENT",
                    confidence=nlu.confidence,
                    reason="Polite acknowledgment but account has repeated missed commitments",
                    payment_promise=False,
                    promised_timeline=None,
                    recommended_action="Firmly ask for a specific realistic payment date",
                    suggested_reply=self._format_repeated_missed_reply(customer, channel, lang),
                    sentiment="urgent",
                    language=lang,
                )
            return AIAnalysisResult(
                detected_intent="ACKNOWLEDGMENT",
                confidence=nlu.confidence,
                reason="Short acknowledgment from borrower",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Send brief polite acknowledgment",
                suggested_reply=self._format_ack_reply(channel, lang),
                sentiment="cooperative",
                language=lang,
                suppress_payment_demands=True,
            )

        # Payment promise ("I will pay on 5th December")
        if intent == "PAYMENT_PROMISE":
            resolved_date: date | None = None
            date_status = "ambiguous"
            if nlu.proposed_date_iso:
                try:
                    cand = date.fromisoformat(nlu.proposed_date_iso)
                    if cand >= today_local:
                        resolved_date, date_status = cand, "exact"
                    else:
                        resolved_date, date_status = cand, "past"
                except ValueError:
                    resolved_date, date_status = None, "ambiguous"
            else:
                date_src = nlu.proposed_date_text or query
                resolved_date, date_status = resolve_promise_date(date_src, today_local)

            if resolved_date is not None and date_status == "exact":
                timeline_str = resolved_date.strftime("%d %b %Y")
                return AIAnalysisResult(
                    detected_intent="PAYMENT_PROMISE",
                    confidence=nlu.confidence,
                    reason=f"Resolved unambiguous future commitment date {resolved_date.isoformat()} ({tz.key})",
                    payment_promise=True,
                    promised_timeline=timeline_str,
                    promised_date_iso=resolved_date.isoformat(),
                    commitment_action="save",
                    recommended_action=f"Save commitment for {resolved_date.isoformat()} and pause reminders until then",
                    suggested_reply=self._format_promise_reply(
                        customer, channel, timeline_str, lang, is_firm=is_firm
                    ),
                    sentiment="urgent" if is_firm else "cooperative",
                    language=lang,
                    qr_requested=nlu.qr_requested,
                )

            # Ambiguous or past date -> clarify cleanly without saving commitment
            action = "clarify_past" if date_status == "past" else "clarify_ambiguous"
            return AIAnalysisResult(
                detected_intent="PAYMENT_PROMISE",
                confidence=nlu.confidence,
                reason=f"Promised date was {date_status}; asking customer to clarify upcoming date",
                payment_promise=False,
                promised_timeline=None,
                commitment_action=action,
                recommended_action="Clarify exact future payment date before saving commitment",
                suggested_reply=self._format_promise_clarify_reply(customer, channel, lang, is_past=(date_status == "past")),
                sentiment=sentiment,
                language=lang,
                suppress_payment_demands=True,
            )

        # Repeated missed commitments requesting more time / concession / greeting / general
        if intent == "PAYMENT_DELAY":
            if is_firm:
                return AIAnalysisResult(
                    detected_intent="PAYMENT_DELAY",
                    confidence=nlu.confidence,
                    reason="More time requested with prior missed commitments",
                    payment_promise=False,
                    promised_timeline=None,
                    recommended_action="Firmly request a specific realistic next date",
                    suggested_reply=self._format_repeated_missed_reply(customer, channel, lang),
                    sentiment="urgent",
                    language=lang,
                )
            return AIAnalysisResult(
                detected_intent="PAYMENT_DELAY",
                confidence=nlu.confidence,
                reason="Customer asked for more time",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Ask for a specific upcoming payment date",
                suggested_reply=self._format_promise_clarify_reply(customer, channel, lang, is_past=False),
                sentiment=sentiment,
                language=lang,
            )

        # Verification guard before sharing payment amounts, links, or QR
        if intent in ("BALANCE_INQUIRY", "PAYMENT_LINK", "DISCOUNT_CONCESSION", "GREETING"):
            if customer.payment_data_inconsistent or not customer.payment_verified:
                return AIAnalysisResult(
                    detected_intent=intent,
                    confidence=nlu.confidence,
                    reason="Payable amount or destination could not be verified; payment instructions omitted",
                    payment_promise=False,
                    promised_timeline=None,
                    recommended_action="Omit payment link/QR and route to payment-data verification workflow",
                    suggested_reply=self._format_unverified_payment_reply(customer, channel, lang),
                    trigger_human_handoff=True,
                    handoff_reason="payment_data_verification",
                    sentiment=sentiment,
                    language=lang,
                    suppress_payment_demands=True,
                    needs_verification_review=True,
                    review_reason="unverified_or_inconsistent_payable_data",
                )

        if intent == "BALANCE_INQUIRY":
            return AIAnalysisResult(
                detected_intent="BALANCE_INQUIRY",
                confidence=nlu.confidence,
                reason="Verified balance inquiry",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Share verified balance breakdown and verified payment option",
                suggested_reply=self._format_balance_reply(customer, channel, lang, is_firm=is_firm),
                sentiment="urgent" if is_firm else sentiment,
                language=lang,
                qr_requested=nlu.qr_requested,
            )

        if intent == "PAYMENT_LINK":
            return AIAnalysisResult(
                detected_intent="PAYMENT_LINK",
                confidence=nlu.confidence,
                reason="Customer requested verified payment link or QR",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Provide single verified payment link or single QR media message if requested",
                suggested_reply=self._format_link_reply(customer, channel, lang, qr_requested=nlu.qr_requested, is_firm=is_firm),
                sentiment="urgent" if is_firm else sentiment,
                language=lang,
                qr_requested=nlu.qr_requested,
            )

        if intent == "DISCOUNT_CONCESSION":
            return AIAnalysisResult(
                detected_intent="DISCOUNT_CONCESSION",
                confidence=nlu.confidence,
                reason="Customer inquired about settlement or waiver",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Share only verified options or route to collections counselor",
                suggested_reply=self._format_concession_reply(customer, channel, lang),
                trigger_human_handoff=not customer.repayment_options_verified,
                handoff_reason="settlement_review" if not customer.repayment_options_verified else None,
                sentiment=sentiment,
                language=lang,
            )

        # GREETING
        if is_firm:
            return AIAnalysisResult(
                detected_intent="GREETING",
                confidence=nlu.confidence,
                reason="Greeting on account with verified missed commitments",
                payment_promise=False,
                promised_timeline=None,
                recommended_action="Acknowledge greeting and firmly request next concrete payment date",
                suggested_reply=self._format_repeated_missed_reply(customer, channel, lang),
                sentiment="urgent",
                language=lang,
            )

        return AIAnalysisResult(
            detected_intent="GREETING",
            confidence=nlu.confidence,
            reason="General greeting from borrower",
            payment_promise=False,
            promised_timeline=None,
            recommended_action="Greet customer politely and present verified loan status",
            suggested_reply=self._format_greeting_reply(customer, channel, lang),
            sentiment="cooperative",
            language=lang,
        )

    # ---------------- Approved, Guardrail-Compliant Response Templates ----------------

    def _balance_breakdown_lines(self, c: CustomerProfileDTO) -> list[str]:
        """Distinguish installment amount vs overdue balance clearly when they differ."""
        lines = [
            f"• *Total Loan Sanctioned:* ₹{c.total_loan_amount:,.2f}",
            f"• *Total Paid to Date:* ₹{c.emi_paid_amount:,.2f}",
        ]
        inst = c.installment_amount or c.monthly_emi
        over = c.overdue_balance or c.emi_left_to_repay
        if inst > 0 and abs(inst - over) >= 0.01:
            lines.append(f"• *Current Installment Amount:* ₹{inst:,.2f}")
            lines.append(f"• *Remaining Overdue Balance:* ₹{over:,.2f}")
        else:
            lines.append(f"• *Remaining Overdue Balance:* ₹{over:,.2f}")
        if c.days_past_due > 0:
            lines.append(f"• *Status:* {c.days_past_due} days past due")
        return lines

    def _format_ack_reply(self, channel: ChannelType, lang: LanguageType) -> str:
        if lang == "hi":
            return "पुष्टि करने के लिए धन्यवाद। अगर आपको कोई सहायता चाहिए तो कृपया बताएं।"
        if lang == "hinglish":
            return "Confirm karne ke liye dhanyavaad. Agar aapko koi madad chahiye toh batayein."
        return "Thanks for confirming. Let us know if you need any help."

    def _format_repeated_missed_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        amt_note = f" (₹{c.emi_left_to_repay:,.2f})" if c.payment_verified and c.emi_left_to_repay > 0 else ""
        if lang == "hi":
            return (
                f"पिछली तय की गई तारीखों पर आपका भुगतान प्राप्त नहीं हुआ है{amt_note}। "
                f"कृपया आज बताएं कि आप किस निश्चित तारीख तक भुगतान कर पाएंगे।"
            )
        if lang == "hinglish":
            return (
                f"Pichhli tay ki gayi dates par payment receive nahi hui{amt_note}. "
                f"Kripya aaj bata dein ki aap kis tareekh tak payment kar paayenge."
            )
        return (
            f"Payment was not received on the previously agreed dates for Loan #{c.loan_id}{amt_note}. "
            f"Please confirm today by which specific date you will complete the payment."
        )

    def _format_hardship_reply(
        self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType, repeated_missed: bool = False
    ) -> str:
        if lang == "hi":
            base = "हम आपकी परिस्थिति समझ सकते हैं। क्या आप बता सकते हैं कि भुगतान के लिए कौन सी तारीख व्यावहारिक होगी?"
            if repeated_missed:
                base += " पिछली तारीखें निकल चुकी हैं, इसलिए हमने आपकी सहायता टीम को भी सूचित किया है।"
            if c.repayment_options_verified:
                base += " हमारे प्रतिनिधि आपके खाते के लिए उपलब्ध पुनर्भुगतान विकल्प साझा करेंगे।"
            return base

        if lang == "hinglish":
            base = "Samajh sakte hain. Aap bata sakte hain ki payment ke liye kaunsi date realistic hogi?"
            if repeated_missed:
                base += " Pichhli dates miss hone ke baad hum aapka case support team ke saath review kar rahe hain."
            if c.repayment_options_verified:
                base += " Hamari team aapke account ke liye available repayment options bhi share karegi."
            return base

        # English
        if channel == "SMS":
            msg = f"RepayX: We understand your difficulty, {c.name}. Could you share a realistic date for your next payment on Loan #{c.loan_id}?"
            if c.repayment_options_verified:
                msg += " A counselor will share available options."
            return msg
        msg = (
            f"Dear {c.name}, we understand you are facing financial difficulty regarding Loan #{c.loan_id}. "
            "Could you let us know what next payment date would be realistic for you?\n\n"
            "I have also shared this with our support team so a representative can assist you."
        )
        if c.repayment_options_verified:
            msg += " They will review verified repayment options available for your account."
        return msg

    def _format_promise_reply(
        self,
        c: CustomerProfileDTO,
        channel: ChannelType,
        timeline: str,
        lang: LanguageType,
        is_firm: bool = False,
        reminders_paused: bool = False,
    ) -> str:
        amt_str = f"₹{c.emi_left_to_repay:,.2f}" if c.payment_verified and c.emi_left_to_repay > 0 else "your due amount"
        link_line = f"\n\nVerified payment link: {c.payment_link}" if (c.payment_verified and c.payment_link) else ""

        if lang == "hi":
            prefix = "पिछली तय तारीखें चूकने के बाद, कृपया इस बार समय पर भुगतान सुनिश्चित करें। " if is_firm else ""
            pause_txt = " और तब तक स्वचालित रिमाइंडर रोक दिए हैं" if reminders_paused else ""
            return (
                f"धन्यवाद {c.name}। {prefix}हमने लोन #{c.loan_id} ({amt_str}) के लिए {timeline} तक "
                f"भुगतान का आपका वादा दर्ज कर लिया है{pause_txt}।{link_line}"
            )
        if lang == "hinglish":
            prefix = "Pichhli tay dates par payment nahi hui thi, isliye kripya is date ka dhyan rakhein. " if is_firm else ""
            pause_txt = " aur tab tak automated reminders pause kar diye hain" if reminders_paused else ""
            return (
                f"Dhanyavaad {c.name}. {prefix}Humne Loan #{c.loan_id} ({amt_str}) ke liye {timeline} ka payment promise "
                f"note kar liya hai{pause_txt}.{link_line}"
            )
        if channel == "SMS":
            pause_txt = " Reminders paused until then." if reminders_paused else ""
            s = f"RepayX: Hi {c.name}, noted your commitment to pay ({timeline}) for Loan #{c.loan_id} ({amt_str}).{pause_txt}"
            if c.payment_verified and c.payment_link:
                s += f" Link: {c.payment_link}"
            return s
        prefix = "Note that previous agreed dates were missed, so please make sure this date is honored. " if is_firm else ""
        pause_txt = " and paused automated payment reminders until then" if reminders_paused else ""
        return (
            f"Thank you, {c.name}. {prefix}We have recorded your payment commitment for *{timeline}* "
            f"on Loan *#{c.loan_id}* ({amt_str}){pause_txt}.{link_line}"
        )

    def _format_promise_clarify_reply(
        self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType, is_past: bool
    ) -> str:
        if lang == "hi":
            if is_past:
                return "यह तारीख बीत चुकी है। कृपया बताएं कि आप आने वाली किस तारीख को भुगतान कर पाएंगे?"
            return "कृपया भुगतान की सटीक तारीख बताएं ताकि हम आपका वादा दर्ज कर सकें।"
        if lang == "hinglish":
            if is_past:
                return "Yeh date nikal chuki hai. Kripya bata dein ki aap aane wali kis date ko payment kar paayenge?"
            return "Kripya payment ke liye exact date (tareekh) bata dein taaki hum note kar sakein."
        if is_past:
            return f"That date appears to be in the past. Could you please confirm the exact upcoming date when you expect to pay for Loan #{c.loan_id}?"
        return f"Thank you, {c.name}. Could you please share the exact upcoming date when you plan to complete the payment for Loan #{c.loan_id}?"

    def _format_balance_reply(
        self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType, is_firm: bool = False
    ) -> str:
        inst = c.installment_amount or c.monthly_emi
        over = c.overdue_balance or c.emi_left_to_repay
        if channel == "SMS":
            inst_txt = f" Installment: Rs.{inst:,.2f}." if inst > 0 and abs(inst - over) >= 0.01 else ""
            return (
                f"RepayX: Hi {c.name}, Loan #{c.loan_id} Overdue Balance: Rs.{over:,.2f}.{inst_txt} "
                f"Pay: {c.payment_link}"
            )
        if channel == "WhatsApp":
            breakdown = "\n".join(self._balance_breakdown_lines(c))
            firm_hdr = (
                f"Hello *{c.name}*. Payment was not received on earlier agreed dates. "
                f"Here is your verified summary for Loan *#{c.loan_id}*:\n\n"
                if is_firm
                else f"Hello *{c.name}*, here is your verified RepayX Loan summary for Account *#{c.loan_id}*:\n\n"
            )
            pay_line = f"\n\nPay securely here: {c.payment_link}" if c.payment_link else ""
            return f"{firm_hdr}{breakdown}{pay_line}"
        # Email
        inst_line = f"  - Current Installment Amount: ₹{inst:,.2f}\n" if inst > 0 and abs(inst - over) >= 0.01 else ""
        return (
            f"Dear {c.name},\n\n"
            f"Thank you for contacting RepayX Loan Support. Below is the verified summary for Loan Account #{c.loan_id}:\n\n"
            f"  - Total Loan Amount: ₹{c.total_loan_amount:,.2f}\n"
            f"  - Total Repaid to Date: ₹{c.emi_paid_amount:,.2f}\n"
            f"{inst_line}"
            f"  - Remaining Overdue Balance: ₹{over:,.2f}\n"
            f"  - Overdue Aging: {c.days_past_due} days past due\n\n"
            f"Pay securely via our verified link: {c.payment_link}\n\n"
            f"Sincerely,\nRepayX Support Team"
        )

    def _format_link_reply(
        self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType, qr_requested: bool = False, is_firm: bool = False
    ) -> str:
        inst = c.installment_amount or c.monthly_emi
        over = c.overdue_balance or c.emi_left_to_repay
        amount_label = (
            f"Overdue Balance: *₹{over:,.2f}* (Installment: ₹{inst:,.2f})"
            if inst > 0 and abs(inst - over) >= 0.01
            else f"Overdue Balance: *₹{over:,.2f}*"
        )
        if channel == "SMS":
            return f"RepayX: Hi {c.name}, pay Rs.{over:,.2f} for Loan #{c.loan_id} via verified link: {c.payment_link}"
        if channel == "WhatsApp":
            if qr_requested and c.upi_uri:
                return (
                    f"Hello *{c.name}*, scan this verified UPI QR for Loan *#{c.loan_id}*.\n"
                    f"{amount_label}\n"
                    f"UPI Link: {c.upi_uri}"
                )
            firm_note = "Pichhli dates miss hone ke baad, kripya jald payment complete karein.\n" if (is_firm and lang != "en") else ""
            return (
                f"Hello *{c.name}*, {firm_note}your verified payment link for Loan *#{c.loan_id}* is:\n\n"
                f"{c.payment_link}\n\n"
                f"{amount_label}"
            )
        return (
            f"Dear {c.name},\n\n"
            f"Here is your verified RepayX payment link for Loan Account #{c.loan_id}:\n\n"
            f"{c.payment_link}\n\n"
            f"Remaining Overdue Balance: ₹{over:,.2f}\n\n"
            f"Warm regards,\nRepayX Support"
        )

    def _format_concession_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        if c.repayment_options_verified:
            if channel == "SMS":
                return f"RepayX: Hi {c.name}, verified repayment options are available on Loan #{c.loan_id}. Balance: Rs.{c.emi_left_to_repay:,.2f}. Link: {c.payment_link}"
            return (
                f"Hello {c.name}, we have noted your request regarding Loan #{c.loan_id} "
                f"(Overdue Balance: ₹{c.emi_left_to_repay:,.2f}). A representative will share your verified repayment options, "
                f"or you may clear the balance here: {c.payment_link}"
            )
        if lang == "hinglish":
            return (
                f"Dhanyavaad {c.name}. Loan #{c.loan_id} par kisi bhi relaxation ya restructuring ke liye "
                "humne aapka request support team ko bhej diya hai. Team check karke aapse connect karegi."
            )
        return (
            f"Thank you, {c.name}. Any fee waiver or settlement request for Loan #{c.loan_id} requires account review. "
            "We have shared your request with our support team, who will follow up with you."
        )

    def _format_dispute_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        if lang == "hi":
            return (
                f"नमस्ते {c.name}, हमने लोन #{c.loan_id} पर आपकी शिकायत/विवाद दर्ज कर लिया है। "
                "सत्यापन पूरा होने तक स्वचालित भुगतान रिमाइंडर रोक दिए गए हैं। हमारी सपोर्ट टीम आपसे संपर्क करेगी।"
            )
        if lang == "hinglish":
            return (
                f"Dhanyavaad {c.name}, humne Loan #{c.loan_id} par aapka dispute note kar liya hai. "
                "Verification complete hone tak automated reminders aur payment demands rok diye gaye hain. Hamari team review karke connect karegi."
            )
        if channel == "SMS":
            return f"RepayX: We logged your dispute for Loan #{c.loan_id}. Automated payment reminders are paused during verification."
        return (
            f"Dear {c.name}, we have logged your concern for Loan Account #{c.loan_id} (Ref: DISP-{c.loan_id}). "
            "Automated payment reminders and payment requests are paused while our support team reviews your records."
        )

    def _format_already_paid_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        if lang == "hi":
            return (
                f"जानकारी देने के लिए धन्यवाद। हमने लोन #{c.loan_id} पर आपका भुगतान सत्यापन के लिए दर्ज कर लिया है "
                "और जांच पूरी होने तक स्वचालित रिमाइंडर रोक दिए हैं। यदि आपके पास UTR/लेन-देन संदर्भ है तो कृपया साझा करें।"
            )
        if lang == "hinglish":
            return (
                f"Batane ke liye dhanyavaad. Humne Loan #{c.loan_id} ke liye payment verification team ko flag kar diya hai "
                "aur verify hone tak automated payment demands rok diye hain. Agar transaction ID ya UTR ho toh share kar dein."
            )
        return (
            f"Thank you for letting us know, {c.name}. We have flagged Loan #{c.loan_id} for payment verification "
            "and paused automated payment reminders while our team checks the records. If handy, please reply with the transaction reference."
        )

    def _format_wrong_recipient_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        if lang == "hi":
            return (
                "क्षमा करें। हमने इस नंबर को सत्यापन के लिए चिह्नित कर दिया है और जांच पूरी होने तक सभी स्वचालित भुगतान संदेश रोक दिए हैं।"
            )
        if lang == "hinglish":
            return (
                "Maafi chahte hain. Humne is number ko verification ke liye flag kar diya hai aur jab tak check complete nahi hota, "
                "saare automated payment messages rok diye gaye hain."
            )
        return (
            "Apologies for the inconvenience. We have flagged this contact for verification and paused all automated payment messages while our support team reviews the number."
        )

    def _format_on_hold_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        if lang == "hinglish":
            return "Aapka account abhi verification review par hai. Is dauran koi automated payment reminder nahi bheja jayega; hamari team jald update karegi."
        if lang == "hi":
            return "आपका खाता अभी सत्यापन समीक्षा में है। इस दौरान कोई स्वचालित भुगतान मांग नहीं भेजी जाएगी।"
        return f"Your Loan #{c.loan_id} is currently under verification review. Automated payment requests remain paused until our team resolves it."

    def _format_ledger_paid_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        if lang == "hinglish":
            return f"Namaste {c.name}, hamare records ke mutabik Loan #{c.loan_id} par abhi koi pending overdue balance nahi hai."
        return f"Hello {c.name}, our verified records show no pending overdue balance on Loan #{c.loan_id}. Let us know if you need anything else."

    def _format_unverified_payment_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        if lang == "hinglish":
            return (
                f"Dhanyavaad {c.name}. Abhi hum is account ki payable details verify kar rahe hain. "
                "Hamari team record check karke aapko sahi jaankari share karegi."
            )
        if lang == "hi":
            return "धन्यवाद। अभी हम आपके खाते के भुगतान विवरण की जांच कर रहे हैं। हमारी टीम सत्यापन के बाद सही विवरण साझा करेगी।"
        return (
            f"Thank you for your message, {c.name}. We are currently verifying the payable details for this account "
            "and have routed this to our team so they can follow up with confirmed information."
        )

    def _format_opt_out_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        if lang == "hinglish":
            return f"Aapko {channel} alerts se unsubscribe kar diya gaya hai. Dubara chalu karne ke liye START likhein."
        if channel == "SMS":
            return f"RepayX: You have been unsubscribed from SMS alerts for Loan #{c.loan_id}. Reply START to resume."
        if channel == "WhatsApp":
            return (
                "You have been unsubscribed from RepayX WhatsApp alerts. "
                "We will not send automated WhatsApp notifications to this number. Reply START anytime to resume."
            )
        return (
            f"Dear {c.name},\n\nYou have been unsubscribed from RepayX email alerts regarding Loan #{c.loan_id}.\n\nRepayX Privacy Desk"
        )

    def _format_greeting_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        if lang == "hinglish":
            return (
                f"Namaste {c.name}! RepayX Support mein aapka swagat hai. "
                f"Aapke Loan #{c.loan_id} par ₹{c.emi_left_to_repay:,.2f} balance hai. Batayein main aapki kya madad kar sakta hoon?"
            )
        if channel == "SMS":
            return f"RepayX: Hi {c.name}, your Loan #{c.loan_id} balance is Rs.{c.emi_left_to_repay:,.2f}. Pay: {c.payment_link}. Reply for help."
        if channel == "WhatsApp":
            return (
                f"Hello *{c.name}*! I am your RepayX Assistant. "
                f"Your Loan Account *#{c.loan_id}* has a verified overdue balance of *₹{c.emi_left_to_repay:,.2f}*.\n\n"
                f"How can I help you today? Verified link: {c.payment_link}"
            )
        return (
            f"Dear {c.name},\n\nThank you for reaching out to RepayX. Your Loan Account #{c.loan_id} "
            f"has an overdue balance of ₹{c.emi_left_to_repay:,.2f}.\n\n"
            f"You can view details or pay securely here: {c.payment_link}\n\nBest regards,\nRepayX Support"
        )

    def _format_unclear_reply(self, c: CustomerProfileDTO, channel: ChannelType, lang: LanguageType) -> str:
        if lang == "hi":
            return "आपके संदेश के लिए धन्यवाद। कृपया स्पष्ट करें कि क्या आप भुगतान की तारीख, बकाया राशि, या सहायता के बारे में पूछ रहे हैं?"
        if lang == "hinglish":
            return "Aapke message ke liye dhanyavaad. Kripya clear kar dein ki aap payment date, balance, ya support ke baare mein pooch rahe hain?"
        return "Thanks for your message. Could you please clarify if you are sharing a payment update, asking for your balance, or need support?"
