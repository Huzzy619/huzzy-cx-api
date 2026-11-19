"""Sync the public webhook catalog into the Svix environment."""

from apps.developer.catalog import PUBLIC_EVENT_TYPES
from apps.developer.providers import get_webhook_provider


def sync_public_event_types(*, provider=None) -> list[str]:
    """Upsert every public event type. Returns the names that were synced."""

    client = provider if provider is not None else get_webhook_provider()
    return client.ensure_event_types(PUBLIC_EVENT_TYPES)
