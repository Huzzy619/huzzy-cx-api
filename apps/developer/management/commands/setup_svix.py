"""Provision Svix for this environment: sync the public event catalog.

Requires ``SVIX_AUTH_TOKEN`` in the environment (from
https://dashboard.svix.com/api-access). The Svix MCP debug server cannot
create API keys or upsert environment-level event types.

After this succeeds, wire operational webhooks in the Svix dashboard to
``POST /api/v1/internal/svix/operational`` and set
``SVIX_OPERATIONAL_WEBHOOK_SECRET`` to the endpoint signing secret.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.developer.ports import SvixNotConfiguredError
from apps.developer.services.event_types import sync_public_event_types


class Command(BaseCommand):
    help = "Sync PUBLIC_EVENT_TYPES into the configured Svix environment."

    def handle(self, *args, **options):
        if not settings.SVIX_AUTH_TOKEN:
            raise CommandError(
                "SVIX_AUTH_TOKEN is empty. Create an API key at "
                "https://dashboard.svix.com/api-access and set it in .env, "
                "then re-run: python manage.py setup_svix"
            )

        try:
            synced = sync_public_event_types()
        except SvixNotConfiguredError as exc:
            raise CommandError(str(exc)) from exc
        except Exception as exc:  # pragma: no cover - network/API failures
            raise CommandError(f"Svix catalog sync failed: {exc}") from exc

        self.stdout.write(self.style.SUCCESS(f"Synced {len(synced)} event types:"))

        for name in synced:
            self.stdout.write(f"  - {name}")

        self.stdout.write(
            "Next: point Svix operational webhooks at "
            "/api/v1/internal/svix/operational and set "
            "SVIX_OPERATIONAL_WEBHOOK_SECRET."
        )
