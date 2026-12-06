from django.contrib import admin

from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    BaseAdmin,
    ReadOnlyAdminMixin,
    dropdown,
    number_range,
    related_dropdown,
    status_badge,
)
from apps.routing.models import RingAttempt, RoutingAttempt


@admin.register(RoutingAttempt)
class RoutingAttemptAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "interaction",
        "organisation",
        "queue",
        "selected_agent",
        "outcome_label",
        "evaluation_latency_ms",
        "created_at",
    )
    list_filter = (
        dropdown("outcome"),
        related_dropdown("queue"),
        ORG_FILTER,
        number_range("evaluation_latency_ms"),
        CREATED_FILTER,
    )
    list_select_related = ("organisation", "queue", "selected_agent__membership__user")
    search_fields = ("interaction__id", "correlation_id")

    outcome_label = status_badge("outcome", "Outcome")


@admin.register(RingAttempt)
class RingAttemptAdmin(ReadOnlyAdminMixin, BaseAdmin):
    """Phones rung for voice offers (M08): delivery and outcome per device."""

    list_display = (
        "assignment",
        "organisation",
        "platform",
        "transport",
        "app_version",
        "outcome_label",
        "latency_ms",
        "sent_at",
    )
    list_filter = (
        dropdown("outcome"),
        dropdown("platform"),
        dropdown("transport"),
        ORG_FILTER,
        CREATED_FILTER,
    )
    list_select_related = ("organisation", "assignment")
    search_fields = ("assignment__id", "device_session__id")

    outcome_label = status_badge("outcome", "Outcome")
