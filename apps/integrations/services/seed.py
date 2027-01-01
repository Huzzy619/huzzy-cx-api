"""Seed the local Mockoon OpenAPI source for an organisation.

This stays at the top of ``services`` rather than in ``sources/``: migration
``integrations.0003_s04_seed_demo_source`` imports it by this path, and applied
migrations are never edited.
"""

from pathlib import Path

from django.conf import settings
from django.db import transaction

from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.integrations.services.sources.discovery import discover_openapi, sync_catalog
from apps.integrations.services.telemetry import emit
from apps.integrations.services.tools.transports import parse_document

_DEMO_NAME = "Core banking"
_DEMO_TOOL = "getTransaction"


def demo_base_url() -> str:
    configured = (getattr(settings, "ENTERPRISE_MOCK_BASE_URL", "") or "").rstrip("/")
    if configured.startswith("http://mockoon:3001"):
        return configured
    if getattr(settings, "USE_ENTERPRISE_MOCK", False):
        return "http://mockoon:3001"

    return configured


def load_demo_spec() -> dict:
    path = Path(settings.BASE_DIR) / "mocks" / "openapi" / "core-banking.openapi.yaml"
    return parse_document(path.read_text(encoding="utf-8"))


def seed_demo_openapi_source(organisation):
    """Propose the banking catalog and enable the demo transaction lookup."""

    base_url = demo_base_url()
    if not base_url:
        return None

    spec = load_demo_spec()

    with transaction.atomic():
        source, _created = IntegrationSource.objects.get_or_create(
            organisation=organisation,
            name=_DEMO_NAME,
            defaults={
                "source_type": IntegrationSource.SourceType.OPENAPI,
                "base_url": base_url,
                "spec": spec,
                "auth_type": IntegrationSource.AuthType.NONE,
                "status": IntegrationSource.Status.CONNECTED,
            },
        )

        if source.base_url != base_url or source.spec != spec:
            source.base_url = base_url
            source.spec = spec
            source.status = IntegrationSource.Status.CONNECTED
            source.save(update_fields=["base_url", "spec", "status", "updated_at"])

        if not source.tools.filter(name=_DEMO_TOOL).exists():
            sync_catalog(source, discover_openapi(spec))

        tool = source.tools.filter(name=_DEMO_TOOL).first()
        if tool is None:
            return source

        if tool.status != ToolDefinition.Status.ENABLED:
            tool.status = ToolDefinition.Status.ENABLED
            tool.requires_idv = True
            tool.action_tier = ToolDefinition.ActionTier.READ
            tool.save(
                update_fields=[
                    "status",
                    "requires_idv",
                    "action_tier",
                    "updated_at",
                ]
            )

            emit(
                organisation=organisation,
                aggregate_type="tool_definition",
                aggregate_id=tool.id,
                event_type="tool.enabled",
                payload={
                    "tool_id": str(tool.id),
                    "source_id": str(source.id),
                    "name": tool.name,
                },
            )

    return source
