from django.contrib import admin

from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    ReadOnlyAdminMixin,
    ReadOnlyInlineMixin,
    dropdown,
    status_badge,
)
from apps.workflows.models import (
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowRun,
    WorkflowRunNode,
    WorkflowTriggerBinding,
)


class VersionInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = WorkflowDefinitionVersion
    fields = ("version_int", "published_at", "published_by")
    readonly_fields = fields
    ordering = ("-version_int",)
    show_change_link = False
    tab = True
    per_page = 20


class TriggerInline(BaseTabularInline):
    model = WorkflowTriggerBinding
    fields = ("organisation", "event_type", "filter_expr")
    autocomplete_fields = ("organisation",)
    show_change_link = False
    tab = True


@admin.register(WorkflowDefinition)
class WorkflowDefinitionAdmin(BaseAdmin):
    list_display = (
        "name",
        "organisation",
        "channel_scope",
        "status_label",
        "active_version",
        "updated_at",
    )
    list_filter = (dropdown("status"), ORG_FILTER)
    list_select_related = ("organisation", "active_version")
    search_fields = ("name", "organisation__slug")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation",)
    raw_id_fields = ("active_version",)
    inlines = (VersionInline, TriggerInline)

    status_label = status_badge("status")


class RunNodeInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = WorkflowRunNode
    fields = ("node_id", "status", "started_at", "finished_at", "error")
    readonly_fields = fields
    show_change_link = False
    per_page = 50


@admin.register(WorkflowRun)
class WorkflowRunAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "definition",
        "organisation",
        "status_label",
        "temporal_workflow_id",
        "created_at",
    )
    list_filter = (dropdown("status"), ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation", "definition")
    search_fields = ("temporal_workflow_id", "correlation_id", "definition__name")
    inlines = (RunNodeInline,)

    status_label = status_badge("status")
