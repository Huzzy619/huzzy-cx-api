"""Webhook provider resolution (real Svix, or a test double)."""

from __future__ import annotations

from apps.developer.ports import WebhookDispatcher

_override: WebhookDispatcher | None = None


def set_webhook_provider(provider: WebhookDispatcher | None) -> None:
    """Install a provider (tests) or clear the override with ``None``."""

    global _override
    _override = provider


def get_webhook_provider() -> WebhookDispatcher:
    if _override is not None:
        return _override
    from apps.developer.providers.svix import SvixProvider

    return SvixProvider()


def webhooks_configured() -> bool:
    from django.conf import settings

    return _override is not None or bool(settings.SVIX_AUTH_TOKEN)
