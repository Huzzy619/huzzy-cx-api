"""Database access for recorded AI use and its cost."""

from datetime import datetime
from typing import TYPE_CHECKING, Any

from django.db.models import Count, Q, Sum

from apps.ai_core.models import AiUsage
from apps.common.base_repository import BaseRepository

if TYPE_CHECKING:
    # Only the type stubs have this class.
    from django.db.models.query import ValuesQuerySet


class AiUsageRepository(BaseRepository):
    model = AiUsage

    async def add_all(self, rows: list[AiUsage]) -> None:
        await AiUsage.objects.abulk_create(rows)

    def totals(self, *, since: datetime) -> ValuesQuerySet[AiUsage, dict[str, Any]]:
        """Tokens and cost of each job on each model, dearest first."""

        return (
            AiUsage.objects.filter(created_at__gte=since)
            .values("job", "model")
            .annotate(
                runs=Count("id"),
                input=Sum("input_tokens"),
                cached=Sum("cached_tokens"),
                output=Sum("output_tokens"),
                cost=Sum("cost_usd"),
                unpriced=Count("id", filter=Q(cost_usd=None)),
            )
            .order_by("-cost", "job")
        )


ai_usage_repository = AiUsageRepository()
