"""Helpers shared by listener actions."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_datetime

ROLE_LABELS = {
    "owner": "Organisation Owner",
    "admin": "Administrator",
    "supervisor": "Supervisor",
    "agent": "Agent",
    "qa": "Quality Reviewer",
    "finance": "Finance Approver",
}

MFA_METHOD_LABELS = {
    "totp": "Authenticator app",
    "email": "Email code",
    "sms": "SMS code",
    "passkey": "Passkey",
}


def payload_of(envelope: dict) -> dict[str, Any]:
    raw = envelope.get("payload")
    return raw if isinstance(raw, dict) else {}


def first_name(full_name: str | None) -> str:
    return (full_name or "").strip().split(" ")[0] or "there"


def format_when(value: Any = None) -> str:
    moment: datetime | None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value:
        moment = parse_datetime(value)
    else:
        moment = None
    moment = timezone.localtime(moment or timezone.now())
    return moment.strftime("%d %b %Y, %H:%M %Z").lstrip("0")


def format_date(value: Any) -> str:
    if isinstance(value, str):
        parsed = parse_datetime(value)
        if parsed is None:
            return value
        value = parsed
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        return value.strftime("%d %b %Y").lstrip("0")
    if isinstance(value, date):
        return value.strftime("%d %b %Y").lstrip("0")
    return ""


def format_money(amount_cents: Any, currency: str | None) -> str:
    try:
        amount = int(amount_cents or 0) / 100
    except TypeError, ValueError:
        amount = 0
    return f"{(currency or 'NGN').upper()} {amount:,.2f}"


def format_number(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except TypeError, ValueError:
        return str(value or "")


def method_label(kind: str | None) -> str:
    return MFA_METHOD_LABELS.get(kind or "", "Two-factor method")
