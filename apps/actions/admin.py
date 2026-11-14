from django.contrib import admin

from apps.actions.models import (
    ActionRequest,
    ApprovalDecision,
    ExecutionAttempt,
    HighRiskActionDefinition,
)
from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    ReadOnlyAdminMixin,
    ReadOnlyInlineMixin,
    dropdown,
    number_range,
    status_badge,
)


@admin.register(HighRiskActionDefinition)
class HighRiskActionDefinitionAdmin(BaseAdmin):
    list_display = (
        "code",
        "organisation",
        "maximum_amount",
        "currency",
        "policy_version",
        "allow_ai_initiation",
        "is_active",
    )
    list_filter = (
        "is_active",
        "allow_ai_initiation",
        "requires_verified_customer",
        ORG_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("code", "organisation__slug")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation",)


class ApprovalDecisionInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = ApprovalDecision
    fields = ("approver", "role", "decision", "decided_at")
    readonly_fields = fields
    show_change_link = False
    tab = True


class ExecutionAttemptInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = ExecutionAttempt
    fields = ("index", "outcome", "http_status", "reconcile_result", "created_at")
    readonly_fields = fields
    show_change_link = False
    tab = True


@admin.register(ActionRequest)
class ActionRequestAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "definition",
        "organisation",
        "amount",
        "currency",
        "initiated_by",
        "status_label",
        "created_at",
    )
    list_filter = (
        dropdown("status"),
        dropdown("initiated_by"),
        ORG_FILTER,
        number_range("amount"),
        CREATED_FILTER,
    )
    list_select_related = ("organisation", "definition")
    search_fields = ("definition__code", "correlation_id", "interaction__id")
    inlines = (ApprovalDecisionInline, ExecutionAttemptInline)

    status_label = status_badge("status")
