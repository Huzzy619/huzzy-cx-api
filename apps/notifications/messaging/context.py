"""Context shared by every rendered message."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.utils import timezone


def frontend_url(path: str = "") -> str:
    base = str(getattr(settings, "FRONTEND_URL", "") or "").rstrip("/")
    if not path:
        return base
    return f"{base}/{path.lstrip('/')}"


def brand_context() -> dict[str, Any]:
    logo = str(getattr(settings, "BRAND_LOGO_URL", "") or "")
    return {
        "brand_name": "Kora CX",
        "frontend_url": frontend_url(),
        "logo_url": logo or frontend_url("kora-mark.png"),
        "privacy_url": frontend_url("legal/privacy"),
        "terms_url": frontend_url("legal/terms"),
        "security_url": frontend_url("app/settings/security"),
        "year": timezone.now().year,
    }


def with_brand(data: dict[str, Any] | None) -> dict[str, Any]:
    context = brand_context()
    context.update(data or {})
    return context
