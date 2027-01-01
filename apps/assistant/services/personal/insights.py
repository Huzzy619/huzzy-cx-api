"""Daily insights for people (AK10): the settings, a day's digest as one
viewer sees it, previews, feedback and retries."""

from datetime import date, time
from statistics import mean
from typing import Any

from django.utils import timezone

from apps.assistant.insights import delivery, dispatch, pipeline
from apps.assistant.insights.candidate import KINDS
from apps.assistant.models import DailyInsight, InsightConfig
from apps.assistant.repositories.insights import (
    daily_insight_repository,
    insight_config_repository,
    insight_feedback_repository,
)
from apps.audit.models import AuditEvent, arecord_audit_event
from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.permissions import Permission
from apps.common.security import SecurityContext
from apps.organisations.models import Organisation
from apps.organisations.repositories.organisation import organisation_repository

# "Generate a preview now", per organisation per day (ASK-INS-37).
PREVIEWS_PER_DAY = 3


def _time(value: time) -> str:
    return f"{value:%H:%M}"


async def config_view(config: InsightConfig) -> dict[str, Any]:
    """The daily insight settings with previews left, usual cost and learned notes.

    The preview count belongs to one day, so a count from an earlier day is zero.
    """

    organisation = await organisation_repository.aget(id=config.organisation_id)
    today = timezone.now().date()
    used = config.previews_used if config.previews_on == today else 0
    credits = await daily_insight_repository.recent_credits(
        organisation_id=config.organisation_id
    )

    notes = [
        {
            "kind": kind,
            "label": KINDS[kind]["label"],
            "steps": int(entry.get("steps", 0)),
            "note": entry.get("note", ""),
            "changed_on": entry.get("changed_on"),
        }
        for kind, entry in (config.adjustments or {}).items()
        if kind in KINDS and entry.get("steps")
    ]

    return {
        "enabled": config.enabled,
        "run_at_local": _time(config.run_at_local),
        "timezone": config.timezone,
        "organisation_timezone": organisation.default_timezone,
        "days": config.days,
        "focus": list(config.focus or []),
        "channels": list(config.channels or []),
        "queue_ids": [str(q) for q in config.queue_ids or []],
        "sensitivity": config.sensitivity,
        "max_items": config.max_items,
        "audience_roles": delivery.audience(config),
        "delivery": {
            channel: delivery.channel_roles(config, channel)
            for channel in ("inbox", "email", "push")
        },
        "kinds": [{"key": key, "label": kind["label"]} for key, kind in KINDS.items()],
        "notes": notes,
        "previews_left": max(PREVIEWS_PER_DAY - used, 0),
        "credits_per_day": round(mean(credits)) if credits else 0,
    }


class GetInsightConfigService(BaseService):
    def __init__(self, *, principal: SecurityContext) -> None:
        self.principal = principal

    async def process(self) -> dict[str, Any]:
        config = await insight_config_repository.for_organisation(
            self.principal.organisation_id
        )
        return await config_view(config)


class UpdateInsightConfigService(BaseService):
    """Save the settings and audit the change (ASK-INS-38)."""

    def __init__(self, *, principal: SecurityContext, values: dict[str, Any]):
        self.principal = principal
        self.values = values

    async def process(self) -> dict[str, Any]:
        """Save the daily insight settings and audit only what changed.

        The settings are read before and after in their public shape and compared.
        Computed values such as previews left are ignored.
        """

        values = self.values
        _check_zone(values.get("timezone") or "")
        config = await insight_config_repository.for_organisation(
            self.principal.organisation_id
        )
        before = await config_view(config)
        hours, minutes = values["run_at_local"].split(":")
        config.enabled = values["enabled"]
        config.run_at_local = time(int(hours), int(minutes))
        config.timezone = values.get("timezone") or ""
        config.days = values["days"]
        config.focus = list(values.get("focus") or [])
        config.channels = list(values.get("channels") or [])
        config.queue_ids = [str(q) for q in values.get("queue_ids") or []]
        config.sensitivity = values["sensitivity"]
        config.max_items = values["max_items"]
        config.audience_roles = list(values.get("audience_roles") or [])
        config.delivery = dict(values["delivery"])
        config.updated_by_id = self.principal.user_id
        await config.asave()
        after = await config_view(config)
        changed = {
            key: after[key]
            for key in after
            if key not in ("notes", "previews_left", "credits_per_day")
            and before.get(key) != after[key]
        }

        await arecord_audit_event(
            organisation=Organisation(pk=config.organisation_id),
            actor_type=AuditEvent.ActorType.USER,
            actor_id=str(self.principal.user_id),
            action="assistant.insights.config_updated",
            resource_type="insight_config",
            resource_id=str(config.id),
            metadata={"changed": changed},
        )

        return after


def _check_zone(zone: str) -> None:
    if not zone:
        return

    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValidationError("Unknown time zone.") from error


async def digest_view(
    principal: SecurityContext,
    digest: DailyInsight | None,
    config: InsightConfig,
    day: date | None,
) -> dict[str, Any]:
    """The digest as this viewer may see it: only cards their permissions
    allow, and a headline built from those cards (ASK-DI-20)."""

    can_configure = principal.has_permission(Permission.INSIGHTS_CONFIGURE)
    last = await daily_insight_repository.last_ready(
        organisation_id=principal.organisation_id
    )
    base: dict[str, Any] = {
        "can_configure": can_configure,
        "run_at_local": _time(config.run_at_local),
        "last_ready_date": last.date.isoformat() if last else None,
        "date": day.isoformat() if day else None,
    }

    if digest is None:
        state = "none" if config.enabled else "off"
        return base | {"state": state}

    items = await daily_insight_repository.items(digest)
    mine = delivery.visible(items, principal.scopes)
    votes = await insight_feedback_repository.mine(
        user_id=principal.user_id, item_ids=[item.id for item in mine]
    )

    return base | {
        "state": digest.status,
        "date": digest.date.isoformat(),
        "preview": digest.preview,
        "window_from": digest.window_from,
        "window_to": digest.window_to,
        "headline": pipeline.headline(digest.date, mine)
        if digest.status == DailyInsight.Status.READY
        else "",
        "explained": digest.explained,
        "generated_at": digest.generated_at,
        "items": [
            {
                "id": str(item.id),
                "rank": item.rank,
                "kind": item.kind,
                "severity": item.severity,
                "positive": item.positive,
                "headline": item.headline,
                "summary": item.summary,
                "drivers": item.drivers,
                "actions": item.actions,
                "figures": item.figures,
                "my_feedback": votes.get(str(item.id)),
            }
            for item in mine
        ],
    }


class DailyDigestService(BaseService):
    """A day's digest (default: the latest), for the Reports band."""

    def __init__(self, *, principal: SecurityContext, day: date | None) -> None:
        self.principal = principal
        self.day = day

    async def process(self) -> dict[str, Any]:
        organisation_id = self.principal.organisation_id
        config = await insight_config_repository.for_organisation(organisation_id)

        if self.day:
            digest = await daily_insight_repository.one(
                organisation_id=organisation_id, day=self.day
            )
        else:
            digest = await daily_insight_repository.latest(
                organisation_id=organisation_id
            )

        if digest is None and not self.day and config.enabled:
            organisation = await organisation_repository.aget(id=organisation_id)
            self.day = pipeline.covered_day(config, organisation)

        return await digest_view(self.principal, digest, config, self.day)


class PreviewInsightsService(BaseService):
    """Build yesterday's digest now, without sending it (ASK-INS-37)."""

    def __init__(self, *, principal: SecurityContext) -> None:
        self.principal = principal

    async def process(self) -> dict[str, Any]:
        organisation_id = self.principal.organisation_id
        config = await insight_config_repository.for_organisation(organisation_id)
        today = timezone.now().date()
        used = config.previews_used if config.previews_on == today else 0
        if used >= PREVIEWS_PER_DAY:
            raise ValidationError(
                f"You can preview {PREVIEWS_PER_DAY} times a day. Try again tomorrow."
            )

        await insight_config_repository.count_preview(config, today)
        organisation = await organisation_repository.aget(id=organisation_id)
        day = pipeline.covered_day(config, organisation)
        await pipeline.build_digest(organisation_id, day, preview=True, force=True)
        digest = await daily_insight_repository.one(
            organisation_id=organisation_id, day=day, preview=True
        )

        return await digest_view(self.principal, digest, config, day)


class RetryInsightsService(BaseService):
    """Build a failed (or missing) day again, and send it (ASK-DI-01)."""

    def __init__(self, *, principal: SecurityContext, day: date | None) -> None:
        self.principal = principal
        self.day = day

    async def process(self) -> dict[str, Any]:
        organisation_id = self.principal.organisation_id
        config = await insight_config_repository.for_organisation(organisation_id)
        organisation = await organisation_repository.aget(id=organisation_id)
        day = self.day or pipeline.covered_day(config, organisation)
        existing = await daily_insight_repository.one(
            organisation_id=organisation_id, day=day
        )
        if existing is not None and existing.status == DailyInsight.Status.READY:
            raise ValidationError("That day's insights are already ready.")

        await dispatch.start(organisation_id, day, force=True)
        digest = await daily_insight_repository.one(
            organisation_id=organisation_id, day=day
        )

        return await digest_view(self.principal, digest, config, day)


class InsightFeedbackService(BaseService):
    def __init__(
        self, *, principal: SecurityContext, item_id, useful: bool, reason: str
    ) -> None:
        self.principal = principal
        self.item_id = item_id
        self.useful = useful
        self.reason = reason

    async def process(self) -> dict[str, Any]:
        item = await daily_insight_repository.item_for(
            organisation_id=self.principal.organisation_id, item_id=self.item_id
        )
        # A card you may not see doesn't exist for you.
        if item is None or not delivery.visible([item], self.principal.scopes):
            raise NotFoundError("Insight not found.")

        await insight_feedback_repository.record(
            item=item,
            user_id=self.principal.user_id,
            useful=self.useful,
            reason="" if self.useful else self.reason,
        )

        return {"id": str(item.id), "my_feedback": self.useful}


async def internal_build(organisation_id, day: str, force: bool) -> dict[str, Any]:
    digest = await pipeline.build_digest(
        organisation_id, date.fromisoformat(day), force=force
    )
    if digest is None:
        digest = await daily_insight_repository.one(
            organisation_id=organisation_id, day=date.fromisoformat(day)
        )

    return {"status": digest.status if digest else "missing"}


async def internal_deliver(organisation_id, day: str) -> dict[str, Any]:
    digest = await daily_insight_repository.one(
        organisation_id=organisation_id, day=date.fromisoformat(day)
    )
    if digest is None:
        return {"sent": 0}

    return {"sent": await delivery.deliver(digest)}
