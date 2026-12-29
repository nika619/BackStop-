import re
import unicodedata
from datetime import datetime, timezone

from backstop.models import Action, Case, PaymentEvent


_IDENTIFIERS = (
    (re.compile(r"\S+@\S+"), "[email or UPI ID]"),
    (re.compile(r"\b[A-Z]{5}\s?\d{4}\s?[A-Z]\b", re.IGNORECASE), "[PAN]"),
    # 8+ digits, separators allowed: phone, card, Aadhaar and account numbers
    (re.compile(r"\+?\d(?:[\s().\-/_]*\d){7,}"), "[number]"),
)


def mask_identifiers(text: str) -> str:
    """
    Mask emails, UPI IDs, PANs and long numbers in free text before it reaches the model.
    shortcut: patterns cannot catch names, addresses or spelled-out digits; stop sending
    free text (or add entity recognition) if that is required.
    """
    text = unicodedata.normalize("NFKC", text)  # full-width digits and @ become plain ones
    for pattern, label in _IDENTIFIERS:
        text = pattern.sub(label, text)
    return text


def get_amount_band(amount_paise: int) -> str:
    """Discretize exact rupee amounts into bands for privacy preservation."""
    amount_inr = amount_paise / 100.0
    if amount_inr < 500:
        return "< ₹500"
    elif amount_inr <= 1000:
        return "₹500–₹1,000"
    elif amount_inr <= 5000:
        return "₹1,000–₹5,000"
    elif amount_inr <= 15000:
        return "₹5,000–₹15,000"
    else:
        return "> ₹15,000"


def hours_since(failed_at: datetime | str | None) -> float:
    """Calculate elapsed hours since failure."""
    if not failed_at:
        return 0.0
    if isinstance(failed_at, str):
        failed_dt = datetime.fromisoformat(failed_at)
    else:
        failed_dt = failed_at
    if failed_dt.tzinfo is None:
        failed_dt = failed_dt.replace(tzinfo=timezone.utc)
    now_utc = datetime.now(timezone.utc)
    diff = (now_utc - failed_dt).total_seconds() / 3600.0
    return max(0.0, round(diff, 1))


def redact(case: Case, event: PaymentEvent, permitted: frozenset[Action]) -> dict:
    """
    DPDP Act 2023 compliant data minimisation.
    The model receives structured behavioral signals, permitted actions and, if there is one,
    the customer note with identifiers masked (see mask_identifiers for what that misses).
    """
    sanitized_notes = ""
    if case.notes:
        # Mask before cutting, so a number split at the limit cannot slip through. Angle brackets
        # go too, so a note cannot close the <untrusted> tag early.
        note = mask_identifiers(case.notes).replace("<", "(").replace(">", ")")
        sanitized_notes = f"<untrusted>{note[:200]}</untrusted>"

    return {
        "case_id": case.id,
        "cause": case.root_cause.value,
        "cause_confidence": round(case.cause_confidence, 2),
        "amount_band": get_amount_band(event.amount_paise),
        "payment_method": event.method,
        "hours_since_failure": hours_since(event.failed_at),
        "attempt_number": case.attempt_no,
        "contacts_already_sent": case.contacts_sent,
        "is_recurring_mandate": event.is_recurring,
        "mandate_category": event.mandate_category or "none",
        "permitted_actions": sorted([a.value for a in permitted]),
        "customer_input": sanitized_notes if sanitized_notes else "none",
    }
