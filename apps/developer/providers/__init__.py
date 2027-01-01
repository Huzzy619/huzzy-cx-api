"""Webhook provider resolution: the one ``WEBHOOK_PROVIDER`` names, or a test double.

A new provider implements ``WebhookDispatcher`` (apps/developer/ports.py) and is
added to ``_PROVIDERS`` with the setting that says it has credentials.
"""

from django.conf import settings
from django.utils.module_loading import import_string

from apps.developer.ports import WebhookDispatcher

# name -> (dispatcher class path, setting that must be non-empty to send)
_PROVIDERS: dict[str, tuple[str, str]] = {
    "svix": ("apps.developer.providers.svix.SvixProvider", "SVIX_AUTH_TOKEN"),
}

_override: WebhookDispatcher | None = None


def set_webhook_provider(provider: WebhookDispatcher | None) -> None:
    """Install a provider (tests) or clear the override with ``None``."""

    global _override
    _override = provider


def _selected() -> tuple[str, str]:
    name = settings.WEBHOOK_PROVIDER.strip().lower()
    try:
        return _PROVIDERS[name]
    except KeyError as exc:
        raise ValueError(f"Unknown webhook provider: {name}") from exc


def get_webhook_provider() -> WebhookDispatcher:
    if _override is not None:
        return _override

    class_path, _ = _selected()
    return import_string(class_path)()


def webhooks_configured() -> bool:
    if _override is not None:
        return True

    _, credential_setting = _selected()
    return bool(getattr(settings, credential_setting, ""))
