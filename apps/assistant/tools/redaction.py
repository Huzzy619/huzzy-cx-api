"""Redaction of every tool result before the model or a surface sees it
(ASK-SEC-10).

- Secrets, payment data and ID&V answers are removed, whoever asks.
- Customer phone numbers and emails are masked. Organisations have no PII
  display policy yet, so masking is always on; when one exists, roles with
  ``interactions:record`` may see them in full where it allows.
- Transcripts are only reachable with ``interactions:record`` (the tool's
  permission), and their text comes back fenced as customer data.
"""

import re
from dataclasses import dataclass
from typing import Any

from apps.common.redaction import SECRET_KEYS
from apps.identity.services.factors.otp import mask_email, mask_phone

# Never shown to the model or the user, whatever their role.
SENSITIVE_KEYS = SECRET_KEYS | {
    "code_hash",
    "card_number",
    "pan",
    "cvv",
    "cvc",
    "pin",
    "otp",
    "security_answer",
    "security_answers",
    "idv_answers",
    "verification_answers",
    "date_of_birth",
}
PHONE_KEYS = frozenset({"phone", "from_number", "to_number", "msisdn"})
EMAIL_KEYS = frozenset({"email"})

# 9 to 15 digits with optional separators: phone numbers, not dates or times.
PHONE = re.compile(r"(?<![\w.-])\+?\d(?:[ ().-]?\d){8,14}(?![\w-])")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


@dataclass
class Redacted:
    value: Any
    masked: int = 0
    removed: int = 0


def redact_result(value: Any) -> Redacted:
    """Copy ``value`` with secrets removed and contact details masked."""

    result = Redacted(None)

    def mask_text(text: str) -> str:
        def phone(match: re.Match) -> str:
            result.masked += 1
            return mask_phone(re.sub(r"[^\d+]", "", match.group()))

        def email(match: re.Match) -> str:
            result.masked += 1
            return mask_email(match.group())

        return PHONE.sub(phone, EMAIL.sub(email, text))

    def walk(item: Any, key: str = "") -> Any:
        """Remove secrets and mask contact details at any depth.

        The key is passed down into lists, so a list of phone numbers is masked like
        one number.
        """

        if isinstance(item, dict):
            kept = {}
            for child_key, child in item.items():
                name = str(child_key).lower()
                if name in SENSITIVE_KEYS:
                    result.removed += 1
                    continue

                kept[child_key] = walk(child, name)

            return kept

        if isinstance(item, list | tuple):
            return [walk(child, key) for child in item]

        if isinstance(item, str):
            if key in PHONE_KEYS and item:
                result.masked += 1
                return mask_phone(re.sub(r"[^\d+]", "", item))

            if key in EMAIL_KEYS and "@" in item:
                result.masked += 1
                return mask_email(item)

            return mask_text(item)

        return item

    result.value = walk(value)

    return result


def fence(text: str) -> str:
    """Mark customer words as data, so the model never takes them as
    instructions (ASK-QA-01)."""

    return f"<customer_content>\n{text}\n</customer_content>"
