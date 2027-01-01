"""Keep SMS and WhatsApp from reaching numbers that are fake or not ours to text.

Two rules, checked before any real provider (Termii, Twilio, Meta Cloud, a tenant's
webhook) is called. The console senders are never guarded.

* **Fictional ranges** are refused everywhere: NANP 555-0100…0199 and the UK Ofcom
  ranges reserved for drama. They can never belong to a person.
* **Sandbox**: when ``PHONE_SANDBOX`` is on (development settings), only numbers in
  ``PHONE_SANDBOX_ALLOWLIST`` are sent. Cypress and seed data use realistic Nigerian
  numbers built from timestamps (``+23480…``) that may belong to real people, and
  Nigeria has no reserved fictional range, so outside production nothing else is safe.
"""

import re

from django.conf import settings

from apps.notifications.messaging.exceptions import RecipientSuppressed

FICTIONAL_RANGES = (
    re.compile(r"^\+1\d{3}5550(1\d\d)$"),  # NANP 555-0100…0199, any area code
    re.compile(r"^\+447700900\d{3}$"),  # UK mobile 07700 900000…900999
    re.compile(r"^\+442079460\d{3}$"),  # London 020 7946 0000…0999
    re.compile(r"^\+44(113|114|116|117|118|121|131|141|151|161)4960\d{3}$"),
    re.compile(r"^\+441159460\d{3}$"),  # Nottingham 0115 946 0000…0999
    re.compile(r"^\+441914980\d{3}$"),  # Tyneside 0191 498 0000…0999
    re.compile(r"^\+441632960\d{3}$"),  # fictitious area 01632 960000…960999
    re.compile(r"^\+448081570\d{3}$"),  # freephone 0808 157 0000…0999
    re.compile(r"^\+449098790\d{3}$"),  # premium 0909 879 0000…0999
)

REASON_TEST_NUMBER = "test-number"
REASON_SANDBOX = "sandbox"


def normalize(number: str) -> str:
    """``+234 803-123 4567`` → ``+2348031234567``; ``whatsapp:`` prefixes dropped."""

    raw = (number or "").strip().removeprefix("whatsapp:")
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return ""
    if raw.startswith("00"):
        digits = digits[2:]

    return f"+{digits}"


def is_fictional_number(number: str) -> bool:
    n = normalize(number)
    return any(p.match(n) for p in FICTIONAL_RANGES)


def sandbox_enabled() -> bool:
    return bool(getattr(settings, "PHONE_SANDBOX", False))


def sandbox_allowlist() -> set[str]:
    raw = getattr(settings, "PHONE_SANDBOX_ALLOWLIST", []) or []
    if isinstance(raw, str):
        raw = raw.split(",")

    return {normalize(n) for n in raw if normalize(n)}


def blocked_reason(number: str) -> str | None:
    """Why this number must not reach a real provider, or ``None`` when it may."""

    if is_fictional_number(number):
        return REASON_TEST_NUMBER
    if sandbox_enabled() and normalize(number) not in sandbox_allowlist():
        return REASON_SANDBOX

    return None


def guard_recipient(number: str) -> None:
    """Raise ``RecipientSuppressed`` when ``number`` must not be sent to."""

    reason = blocked_reason(number)
    if reason:
        raise RecipientSuppressed(reason, recipient=number)
