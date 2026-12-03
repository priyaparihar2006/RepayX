"""Rule-based intent detection for customer replies (English and common Hinglish).

Deliberately deterministic: the result drives record changes (suppression, holds,
verification flags), so it must be predictable and auditable. Order matters:
opt-out and disputes win over everything else.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

OPT_OUT = re.compile(
    r"^\s*(stop|stop all|unsubscribe|opt[\s-]?out|cancel|end|quit)\s*[.!]*\s*$"
    r"|\b(do not|don'?t|dont)\s+(message|contact|text|email|call)\b|\bunsubscribe\b",
    re.I,
)
DISPUTE = re.compile(
    r"\b(wrong (person|number|recipient)|not my loan|never (took|taken)|fraud|scam|harass\w*|complaint|dispute|"
    r"police|ombudsman|galat (number|vyakti|aadmi)|mera loan nahi|mera loan nhi)\b", re.I)
PAID_CLAIM = re.compile(
    r"\b(already paid|have paid|i paid|paid it|paid already|payment (is )?(done|made|completed|successful)|"
    r"made the payment|paid (yesterday|today|this morning)|kar diya|kr diya|kar di|kr di|bhar diya|"
    r"maine payment kar di|maine pay kar diya|payment ho gaya|payment ho gya|ho gaya payment|jama kar diya|transfer kar diya|bhej diya)\b|"
    r"^\s*paid\s*[.!]*\s*$|भुगतान कर दिया|पेमेंट कर दिया", re.I)

HUMAN_AGENT = re.compile(
    r"\b(speak to (a )?(person|human)|talk to (a )?(person|human)|human agent|customer care|executive|agent se baat|insan se baat|call me)\b", re.I)

DUE_DATE = re.compile(
    r"\b(due date|due on|kab tak|last date|tarikh|tareekh|when (is it )?due)\b", re.I)

FEE_DISPUTE = re.compile(
    r"\b(late fee|penalty|extra charges?|charges? kyu|penalty kyu)\b", re.I)
HARDSHIP = re.compile(
    r"\b(lost (my )?job|job loss|unemployed|medical|hospital\w*|can'?t afford|cannot afford|no money|"
    r"broke|bankrupt|salary (not|delayed|late)|financial (problem|difficulty|crisis|hardship)|accident|illness|"
    r"mere pa?s+ (?:abhi )?(?:paise |kuch |koi )?(?:na?hi+|nhi) (?:hai|h|hain)?|"
    r"(?:paise|paisa|rupay|money)\s*(?:na?hi+|nhi)\s*(?:hai|h|hain)|kuch\s*na?hi+\s*hai)\b|"
    r"पैसे नहीं|नौकरी छूट|अस्पताल", re.I)
MORE_TIME = re.compile(
    r"\b(need (some )?more time|more time|extension|extend|postpone|grace period|some time|thoda samay|thoda time)\b", re.I)
PROMISE = re.compile(
    r"\b(will pay|i'?ll pay|going to pay|can pay|pay (by|on|before|tomorrow|today|next|this)|"
    r"(kal|parso|aaj|\d{1,2}\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*) (?:ko |tak )?(?:pay|payment|de dunga|de doonga|kar dunga|kr dunga|bhar dunga|kar denge)|"
    r"de dunga|de doonga|kar dunga|kr dunga|bhar dunga|kar denge|दे दूंगा|कर दूंगा)\b", re.I)
PAYMENT_DETAILS = re.compile(
    r"\b(payment details|how (can|do|to) (i )?pay|how to pay|where (can i|to) pay|account (number|details)|"
    r"bank details|upi|payment link|link|send (me )?(the )?details|share (the )?details|ifsc)\b", re.I)
BALANCE = re.compile(r"\b(how much|balance|outstanding|amount due|due amount|kitna|kitne|total due)\b", re.I)

WEEKDAYS = {name: i for i, name in enumerate(
    ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"])}
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def classify(text: str) -> str:
    t = text.strip()
    if OPT_OUT.search(t):
        return "OPT_OUT"
    if HUMAN_AGENT.search(t):
        return "HUMAN_AGENT"
    if DISPUTE.search(t) or FEE_DISPUTE.search(t):
        return "DISPUTE"
    if PAID_CLAIM.search(t):
        return "PAID_CLAIM"
    if HARDSHIP.search(t):
        return "HARDSHIP"
    if PROMISE.search(t):
        return "PROMISE_TO_PAY"
    if MORE_TIME.search(t):
        return "MORE_TIME"
    if DUE_DATE.search(t):
        return "DUE_DATE"
    if PAYMENT_DETAILS.search(t):
        return "PAYMENT_DETAILS"
    if BALANCE.search(t):
        return "BALANCE"
    return "OTHER"


def _next_month_day(today: date, day: int) -> date | None:
    for month_offset in (0, 1):
        y, m = today.year, today.month + month_offset
        if m > 12:
            y, m = y + 1, 1
        try:
            candidate = date(y, m, day)
        except ValueError:
            continue
        if candidate >= today:
            return candidate
    return None


FULL_MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}


def resolve_promise_date(text: str, today: date) -> tuple[date | None, str]:
    """Resolve a proposed payment date relative to `today` (in account timezone).
    Returns `(resolved_date, status)` where `status` is one of:
    'exact' (unambiguous today/future date), 'past', 'ambiguous'.
    """
    t = text.lower().strip()
    if not t:
        return None, "ambiguous"

    # Ambiguity markers (e.g., "5th or 6th", "between 5 and 8", "sometime next week", "maybe")
    if re.search(
        r"\b(\d{1,2}(?:st|nd|rd|th)?\s+(?:or|ya|to|-)\s+\d{1,2}(?:st|nd|rd|th)?|"
        r"between\b.*\band\b|sometime|around|maybe|approx|pata\s*nahi|not\s*sure)\b",
        t,
    ):
        return None, "ambiguous"

    if re.search(r"\byesterday\b|\blast\s+(week|month)\b|\bpehle\b", t):
        return None, "past"

    if re.search(r"\bday after tomorrow\b|\bparso\b", t):
        return today + timedelta(days=2), "exact"
    if re.search(r"\btomorrow\b|\bkal\b", t):
        return today + timedelta(days=1), "exact"
    if re.search(r"\btoday\b|\baaj\b", t):
        return today, "exact"

    # ISO YYYY-MM-DD
    m = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", t)
    if m:
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return (d, "exact") if d >= today else (d, "past")
        except ValueError:
            return None, "ambiguous"

    # DD/MM[/YYYY] or DD-MM[-YYYY]
    m = re.search(r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b", t)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        has_year = bool(m.group(3))
        year = int(m.group(3)) if has_year else today.year
        if year < 100:
            year += 2000
        try:
            d = date(year, month, day)
        except ValueError:
            return None, "ambiguous"
        if has_year:
            return (d, "exact") if d >= today else (d, "past")
        if d >= today:
            return d, "exact"
        if (today - d).days <= 45:
            return d, "past"
        try:
            return date(today.year + 1, month, day), "exact"
        except ValueError:
            return None, "ambiguous"

    # DD Month [YYYY] (e.g., "5th December", "5 December 2026")
    month_pat = "|".join(sorted(FULL_MONTHS.keys(), key=len, reverse=True))
    m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({month_pat})(?:\s+(20\d{{2}}))?\b", t)
    if not m:
        # Also "December 5" / "December 5, 2026"
        m2 = re.search(rf"\b({month_pat})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(20\d{{2}}))?\b", t)
        if m2:
            day_s, mon_s, yr_s = m2.group(2), m2.group(1), m2.group(3)
        else:
            day_s = mon_s = yr_s = None
    else:
        day_s, mon_s, yr_s = m.group(1), m.group(2), m.group(3)

    if day_s and mon_s:
        day = int(day_s)
        month = FULL_MONTHS[mon_s]
        has_year = bool(yr_s)
        year = int(yr_s) if has_year else today.year
        try:
            d = date(year, month, day)
        except ValueError:
            return None, "ambiguous"
        if has_year:
            return (d, "exact") if d >= today else (d, "past")
        if d >= today:
            return d, "exact"
        # Recent past date (e.g., Dec 1 when today is Dec 3, or Nov 20 when Dec 3) -> clarify past date
        if (today - d).days <= 45:
            return d, "past"
        # Farther earlier in year (e.g., today Dec 20 and customer says "5th January") -> next year
        try:
            return date(today.year + 1, month, day), "exact"
        except ValueError:
            return None, "ambiguous"

    # Weekday names ("Monday", "next Friday")
    for name, idx in WEEKDAYS.items():
        if re.search(rf"\b{name}\b", t):
            ahead = (idx - today.weekday()) % 7 or 7
            return today + timedelta(days=ahead), "exact"

    # "on 5th", "by 25th", "25 tarikh"
    m = re.search(r"\b(?:on|by|before|on\s+the)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\b|\b(\d{1,2})(?:st|nd|rd|th)?\s*(?:ko|tak|tarikh|tareekh)\b", t)
    if m:
        day = int(m.group(1) or m.group(2))
        cand = _next_month_day(today, day)
        return (cand, "exact") if cand else (None, "ambiguous")

    # Vague timeframe expressions without exact date
    return None, "ambiguous"


def extract_promise_date(text: str, today: date) -> date | None:
    resolved, status = resolve_promise_date(text, today)
    return resolved if status == "exact" else None
