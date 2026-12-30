from django.contrib import admin

from apps.ai_core.models import AiUsage
from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    BaseAdmin,
    ReadOnlyAdminMixin,
    dropdown,
)


@admin.register(AiUsage)
class AiUsageAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "created_at",
        "job",
        "model",
        "organisation",
        "input_tokens",
        "cached_tokens",
        "output_tokens",
        "cost_usd",
    )
    list_filter = (dropdown("job"), dropdown("model"), ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation",)
