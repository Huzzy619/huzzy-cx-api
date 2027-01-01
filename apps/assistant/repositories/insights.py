"""Daily insights rows (AK10): settings, digests, cards and feedback."""

from datetime import date, datetime, timedelta

from django.db.models import Count, F, Q
from django.utils import timezone

from apps.assistant.models import (
    DailyInsight,
    InsightConfig,
    InsightFeedback,
    InsightItem,
)
from apps.common.base_repository import BaseRepository
from apps.common.db import atomic_core
from apps.identity.models import OrganisationMembership
from apps.notifications.models import NotificationPreference

# Digests are kept this long (ASK-INS-03).
KEEP_DAYS = 90
# A run that has said "running" this long has died; another may take over.
STALE_RUN = timedelta(minutes=30)


class InsightConfigRepository(BaseRepository[InsightConfig]):
    model = InsightConfig

    async def for_organisation(self, organisation_id) -> InsightConfig:
        """The organisation's settings, created with the defaults if none."""

        config, _ = await self.model.objects.aget_or_create(
            organisation_id=organisation_id
        )
        return config

    async def enabled(self) -> list[InsightConfig]:
        rows = self.model.objects.filter(enabled=True).select_related("organisation")
        return [row async for row in rows]

    async def count_preview(self, config: InsightConfig, today: date) -> int:
        """Count one preview for today and return how many were used."""

        if config.previews_on != today:
            config.previews_on = today
            config.previews_used = 0

        config.previews_used += 1
        await config.asave(update_fields=["previews_on", "previews_used", "updated_at"])

        return config.previews_used


class DailyInsightRepository(BaseRepository[DailyInsight]):
    model = DailyInsight

    async def claim(
        self,
        *,
        organisation_id,
        day: date,
        preview: bool,
        frm: datetime,
        to: datetime,
        force: bool,
    ) -> DailyInsight | None:
        """The digest to build, marked running; None when it is already
        built (or being built) and ``force`` is off, so re-runs are no-ops."""

        return await _claim(organisation_id, day, preview, frm, to, force)

    async def one(self, *, organisation_id, day: date, preview: bool = False):
        return await self.model.objects.filter(
            organisation_id=organisation_id, date=day, preview=preview
        ).afirst()

    async def latest(self, *, organisation_id, preview: bool = False):
        return (
            await self.model.objects.filter(
                organisation_id=organisation_id, preview=preview
            )
            .order_by("-date")
            .afirst()
        )

    async def recent_credits(self, *, organisation_id, days: int = 7) -> list[int]:
        rows = (
            self.model.objects.filter(organisation_id=organisation_id)
            .order_by("-date")
            .values_list("run_cost_credits", flat=True)
        )
        return [row async for row in rows[:days]]

    async def last_ready(self, *, organisation_id) -> DailyInsight | None:
        return (
            await self.model.objects.filter(
                organisation_id=organisation_id,
                preview=False,
                status=DailyInsight.Status.READY,
            )
            .order_by("-date")
            .afirst()
        )

    async def fingerprints(self, *, organisation_id, day: date) -> set[str]:
        """The findings in the delivered digest of ``day``."""

        rows = InsightItem.objects.filter(
            insight__organisation_id=organisation_id,
            insight__date=day,
            insight__preview=False,
        ).values_list("fingerprint", flat=True)
        return {row async for row in rows}

    async def items(self, digest: DailyInsight) -> list[InsightItem]:
        return [row async for row in InsightItem.objects.filter(insight=digest)]

    async def finish(self, digest: DailyInsight, **fields) -> None:
        for name, value in fields.items():
            setattr(digest, name, value)
        await digest.asave(update_fields=[*fields, "updated_at"])

    async def save_items(
        self, digest: DailyInsight, items: list[InsightItem], **fields
    ) -> None:
        await _save_items(digest, items, fields)

    async def prune(self, *, organisation_id, today: date) -> int:
        deleted, _ = await self.model.objects.filter(
            organisation_id=organisation_id,
            date__lt=today - timedelta(days=KEEP_DAYS),
        ).adelete()
        return deleted

    async def item_for(self, *, organisation_id, item_id) -> InsightItem | None:
        return (
            await InsightItem.objects.filter(
                id=item_id, insight__organisation_id=organisation_id
            )
            .select_related("insight")
            .afirst()
        )

    async def recipients(self, *, organisation_id, roles: list[str]):
        """Active members with one of ``roles``: (user, role) pairs."""

        rows = OrganisationMembership.objects.filter(
            organisation_id=organisation_id,
            role__in=roles,
            status=OrganisationMembership.Status.ACTIVE,
        ).select_related("user")
        return [(row.user, row.role) async for row in rows]

    async def email_muted(self, *, organisation_id, user_id) -> bool:
        return await NotificationPreference.objects.filter(
            organisation_id=organisation_id, user_id=user_id, email_opt_out=True
        ).aexists()


@atomic_core
def _claim(organisation_id, day, preview, frm, to, force) -> DailyInsight | None:
    digest, created = DailyInsight.objects.select_for_update().get_or_create(
        organisation_id=organisation_id,
        date=day,
        preview=preview,
        defaults={"window_from": frm, "window_to": to},
    )

    now = timezone.now()

    if not created and not force:
        if digest.status in (DailyInsight.Status.READY, DailyInsight.Status.SKIPPED):
            return None

        running = digest.status == DailyInsight.Status.RUNNING
        if running and now - digest.updated_at < STALE_RUN:
            return None

    digest.status = DailyInsight.Status.RUNNING
    digest.window_from, digest.window_to = frm, to
    digest.error = ""
    digest.save(
        update_fields=["status", "window_from", "window_to", "error", "updated_at"]
    )

    return digest


@atomic_core
def _save_items(digest: DailyInsight, items: list[InsightItem], fields: dict) -> None:
    InsightItem.objects.filter(insight=digest).delete()

    for item in items:
        item.insight = digest

    InsightItem.objects.bulk_create(items)

    for name, value in fields.items():
        setattr(digest, name, value)

    digest.save(update_fields=[*fields, "updated_at"])


class InsightFeedbackRepository(BaseRepository[InsightFeedback]):
    model = InsightFeedback

    async def record(self, *, item: InsightItem, user_id, useful: bool, reason: str):
        await _record_feedback(item.id, user_id, useful, reason)

    async def mine(self, *, user_id, item_ids: list) -> dict[str, bool]:
        rows = InsightFeedback.objects.filter(
            user_id=user_id, item_id__in=item_ids
        ).values_list("item_id", "useful")
        return {str(item_id): useful async for item_id, useful in rows}

    async def rates(self, *, organisation_id, since: datetime) -> dict[str, dict]:
        """Per detector: cards shown, 👍 and 👎 since ``since``."""

        rows = (
            InsightItem.objects.filter(
                insight__organisation_id=organisation_id,
                insight__preview=False,
                created_at__gte=since,
            )
            .values("kind")
            .annotate(
                shown=Count("id", distinct=True),
                useful=Count("feedback", filter=Q(feedback__useful=True)),
                not_useful=Count("feedback", filter=Q(feedback__useful=False)),
            )
        )
        return {row["kind"]: row async for row in rows}


@atomic_core
def _record_feedback(item_id, user_id, useful: bool, reason: str) -> None:
    previous = (
        InsightFeedback.objects.select_for_update()
        .filter(item_id=item_id, user_id=user_id)
        .first()
    )
    if previous is not None:
        if previous.useful == useful and previous.reason == reason:
            return

        _count(item_id, previous.useful, -1)
        previous.useful, previous.reason = useful, reason
        previous.save(update_fields=["useful", "reason", "updated_at"])
    else:
        InsightFeedback.objects.create(
            item_id=item_id, user_id=user_id, useful=useful, reason=reason
        )

    _count(item_id, useful, 1)


def _count(item_id, useful: bool, by: int) -> None:
    field = "useful_count" if useful else "not_useful_count"
    InsightItem.objects.filter(id=item_id).update(**{field: F(field) + by})


insight_config_repository = InsightConfigRepository()
daily_insight_repository = DailyInsightRepository()
insight_feedback_repository = InsightFeedbackRepository()
