from typing import Any, cast

from django.contrib import admin, messages
from django.shortcuts import get_object_or_404
from unfold.decorators import action

from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    ReadOnlyAdminMixin,
    action_redirect,
    admin_change_url,
    confirm_dialog,
    dropdown,
    number_range,
    status_badge,
)
from apps.integrations.models import (
    IntegrationSource,
    SupportCase,
    ToolDefinition,
    ToolInvocation,
)

TIER_LABELS = {"read": "info", "write": "warning", "high_risk": "danger"}


@admin.register(SupportCase)
class SupportCaseAdmin(BaseAdmin):
    list_display = (
        "reference",
        "subject",
        "organisation",
        "status_label",
        "delivery_label",
        "created_via",
        "created_at",
    )
    list_filter = (
        dropdown("status"),
        dropdown("delivery_status"),
        dropdown("created_via"),
        ORG_FILTER,
        CREATED_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("reference", "subject", "external_reference")
    readonly_fields = TIMESTAMPS
    raw_id_fields = (
        "organisation",
        "customer",
        "interaction",
        "ticket_type",
        "raised_by",
    )

    status_label = status_badge("status")
    delivery_label = status_badge("delivery_status")


class ToolDefinitionInline(BaseTabularInline):
    model = ToolDefinition
    fields = (
        "name",
        "action_tier",
        "status",
        "requires_idv",
        "http_method",
        "http_path",
    )
    readonly_fields = ("name", "http_method", "http_path")
    tab = True
    per_page = 20


@admin.register(IntegrationSource)
class IntegrationSourceAdmin(BaseAdmin):
    list_display = (
        "name",
        "organisation",
        "source_type",
        "status_label",
        "auth_type",
        "last_checked_at",
    )
    list_filter = (
        dropdown("status"),
        dropdown("source_type"),
        dropdown("auth_type"),
        ORG_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("name", "base_url", "mcp_server_url", "organisation__slug")
    readonly_fields = (*TIMESTAMPS, "last_checked_at", "last_error_class", "spec")
    autocomplete_fields = ("organisation",)
    exclude = ("vault_secret_ref",)
    inlines = (ToolDefinitionInline,)
    actions_row = ("rediscover_tools",)
    actions_detail = ("rediscover_tools",)

    status_label = status_badge("status")

    @action(
        description="Rediscover tools",
        icon="sync",
        url_path="rediscover",
        permissions=["superuser_ops"],
        dialog=cast(
            Any,
            confirm_dialog(
                "Rediscover tools",
                "Re-reads the OpenAPI spec or MCP server and refreshes proposed tools.",
                "Rediscover",
            ),
        ),
    )
    def rediscover_tools(self, request, form, object_id):
        from apps.common.staff_ops_audit import record_staff_ops_action
        from backoffice.control_room.integrations_ops.services import rediscover

        source = get_object_or_404(IntegrationSource, pk=object_id)

        try:
            count = rediscover(source)
        except Exception as exc:  # noqa: BLE001
            self.message_user(request, f"Rediscover failed: {exc}", messages.ERROR)
        else:
            record_staff_ops_action(
                request=request,
                action="integrations.source.rediscover",
                resource_type="integration_source",
                resource_id=str(source.id),
                organisation=source.organisation,
                metadata={"tool_count": count, "via": "admin"},
            )
            self.message_user(
                request,
                f"Rediscovered {count} tool(s) for {source.name}.",
                messages.SUCCESS,
            )

        return action_redirect(request, admin_change_url(source))


@admin.register(ToolDefinition)
class ToolDefinitionAdmin(BaseAdmin):
    list_display = (
        "name",
        "organisation",
        "source",
        "tier_label",
        "status_label",
        "requires_idv",
        "proposed_by",
    )
    list_filter = (
        dropdown("status"),
        dropdown("action_tier"),
        dropdown("proposed_by"),
        "requires_idv",
        ORG_FILTER,
    )
    list_select_related = ("organisation", "source")
    search_fields = ("name", "description", "mcp_tool_name", "http_path")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation", "source")
    fieldsets = (
        (
            "Tool",
            {
                "classes": ["tab"],
                "fields": (
                    "organisation",
                    "source",
                    "name",
                    "description",
                    "speech_hint",
                    "status",
                    "action_tier",
                    "requires_idv",
                    "proposed_by",
                ),
            },
        ),
        (
            "Transport",
            {
                "classes": ["tab"],
                "fields": ("http_method", "http_path", "mcp_tool_name"),
            },
        ),
        (
            "Schemas",
            {"classes": ["tab"], "fields": ("input_schema", "output_schema")},
        ),
        ("System", {"classes": ["tab"], "fields": TIMESTAMPS}),
    )

    status_label = status_badge("status")
    tier_label = status_badge("action_tier", "Tier", labels=TIER_LABELS)


@admin.register(ToolInvocation)
class ToolInvocationAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "tool_name",
        "organisation",
        "status_label",
        "latency_ms",
        "http_status_code",
        "error_code",
        "created_at",
    )
    list_filter = (
        dropdown("status"),
        ORG_FILTER,
        number_range("latency_ms"),
        CREATED_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("tool_name", "idempotency_key", "error_code")
    readonly_fields = TIMESTAMPS

    status_label = status_badge("status")
