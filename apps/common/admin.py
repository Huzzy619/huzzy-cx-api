from typing import Any, cast

from django.contrib import admin, messages
from django.shortcuts import get_object_or_404
from unfold.decorators import action

from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    BaseAdmin,
    ReadOnlyAdminMixin,
    action_redirect,
    admin_change_url,
    confirm_dialog,
    dropdown,
    number_range,
    status_badge,
)
from apps.common.models import ProviderLog
from apps.common.outbox import OutboxEvent


@admin.register(ProviderLog)
class ProviderLogAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = ("id", "provider_label", "kind", "resolved", "created_at")
    list_filter = (dropdown("provider"), "resolved", CREATED_FILTER)
    search_fields = ("id", "kind", "exception")
    readonly_fields = ("id", "created_at", "updated_at", "data")
    actions = ("mark_resolved",)
    actions_row = ("retry_provider_log",)
    actions_detail = ("retry_provider_log",)

    provider_label = status_badge(
        "provider", labels={"paystack": "info", "lago": "primary"}
    )

    def has_mark_resolved_permission(self, request, obj=None):
        return self.has_superuser_ops_permission(request)

    @action(
        description="Retry webhook",
        icon="replay",
        url_path="retry",
        permissions=["superuser_ops"],
        dialog=cast(
            Any,
            confirm_dialog(
                "Retry provider webhook",
                "Re-queues processing of this webhook payload on Celery.",
                "Retry",
            ),
        ),
    )
    def retry_provider_log(self, request, form, object_id):
        from apps.common.staff_ops_audit import record_staff_ops_action
        from backoffice.control_room.billing_ops import services

        log = get_object_or_404(ProviderLog, pk=object_id)

        try:
            task_id = services.enqueue_provider_log_retry(log)
        except Exception as exc:  # noqa: BLE001
            self.message_user(request, f"Retry failed: {exc}", messages.ERROR)
        else:
            record_staff_ops_action(
                request=request,
                action="billing.provider_log.retry",
                resource_type="provider_log",
                resource_id=str(log.id),
                organisation=services.organisation_for_provider_log(log),
                metadata={"provider": log.provider, "task_id": task_id, "via": "admin"},
            )
            self.message_user(
                request,
                f"Queued {log.provider} retry (task {task_id}).",
                messages.SUCCESS,
            )

        return action_redirect(request, admin_change_url(log))

    @admin.action(
        description="Mark selected logs resolved", permissions=["mark_resolved"]
    )
    def mark_resolved(self, request, queryset):
        count = queryset.filter(resolved=False).update(resolved=True)
        self.message_user(request, f"Marked {count} log(s) resolved.", messages.SUCCESS)


@admin.register(OutboxEvent)
class OutboxEventAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "event_type",
        "organisation",
        "status_label",
        "attempts",
        "next_retry_at",
        "created_at",
        "published_at",
    )
    list_filter = (
        dropdown("status"),
        ORG_FILTER,
        number_range("attempts"),
        CREATED_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = (
        "event_type",
        "aggregate_id",
        "organisation__slug",
        "correlation_id",
    )
    readonly_fields = ("id", "created_at", "payload")
    fieldsets = (
        (
            "Event",
            {
                "classes": ["tab"],
                "fields": (
                    "id",
                    "organisation",
                    "event_type",
                    "schema_version",
                    "aggregate_type",
                    "aggregate_id",
                    "occurred_at",
                ),
            },
        ),
        (
            "Delivery",
            {
                "classes": ["tab"],
                "fields": (
                    "status",
                    "attempts",
                    "next_retry_at",
                    "last_error",
                    "created_at",
                    "published_at",
                ),
            },
        ),
        (
            "Payload",
            {
                "classes": ["tab"],
                "fields": ("payload", "correlation_id", "causation_id"),
            },
        ),
    )
    actions = ("requeue_selected",)
    actions_row = ("requeue_event",)
    actions_detail = ("requeue_event",)

    status_label = status_badge("status")

    def has_requeue_selected_permission(self, request, obj=None):
        return self.has_superuser_ops_permission(request)

    def _requeue(self, request, event_ids) -> int:
        from apps.common.staff_ops_audit import record_staff_ops_action
        from backoffice.control_room.platform_health.services import (
            requeue_outbox_events,
        )

        ids = [str(pk) for pk in event_ids]
        count = requeue_outbox_events(ids)
        record_staff_ops_action(
            request=request,
            action="platform.outbox.requeue",
            resource_type="outbox_event",
            resource_id=ids[0] if len(ids) == 1 else "",
            organisation=None,
            metadata={"count": count, "ids": ids[:50], "via": "admin"},
        )

        return count

    @action(
        description="Requeue event",
        icon="redo",
        url_path="requeue",
        permissions=["superuser_ops"],
        dialog=cast(
            Any,
            confirm_dialog(
                "Requeue outbox event",
                "Returns this FAILED or DEAD event to PENDING for the next publisher pass.",  # noqa
                "Requeue",
            ),
        ),
    )
    def requeue_event(self, request, form, object_id):
        event = get_object_or_404(OutboxEvent, pk=object_id)
        count = self._requeue(request, [event.pk])
        if count:
            self.message_user(request, "Event returned to PENDING.", messages.SUCCESS)
        else:
            self.message_user(
                request, "Only FAILED or DEAD events can be requeued.", messages.WARNING
            )

        return action_redirect(request, admin_change_url(event))

    @admin.action(
        description="Requeue selected FAILED/DEAD events",
        permissions=["requeue_selected"],
    )
    def requeue_selected(self, request, queryset):
        count = self._requeue(request, queryset.values_list("pk", flat=True))
        self.message_user(request, f"Requeued {count} event(s).", messages.SUCCESS)
