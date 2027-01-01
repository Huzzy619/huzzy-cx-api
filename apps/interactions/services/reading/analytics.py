"""Analytics reads (S27, FLEET-20): server-side figures over the full range."""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.utils import timezone
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.interactions.analytics import metrics
from apps.voice_agents.repositories.voice_agent import voice_agent_repository


def parse_range(frm: str | None, to: str | None) -> tuple[datetime, datetime]:
    try:
        end = datetime.fromisoformat(to) if to else timezone.now()
        start = datetime.fromisoformat(frm) if frm else end - timedelta(days=30)
    except ValueError as exc:
        raise HttpError(
            422, "Dates must be ISO 8601, e.g. 2026-11-01T00:00:00Z."
        ) from exc

    if timezone.is_naive(start):
        start = timezone.make_aware(start)
    if timezone.is_naive(end):
        end = timezone.make_aware(end)
    if start >= end:
        raise HttpError(422, "`from` must be before `to`.")

    return start, end


def _flags(include_simulation: bool, mode: str, voice_agent_id=None) -> dict:
    flags = {"include_simulation": include_simulation, "sample": mode == "sample"}

    if voice_agent_id:
        flags["voice_agent_id"] = voice_agent_id

    return flags


class AnalyticsSummaryService(BaseService):
    def __init__(
        self,
        *,
        organisation_id,
        frm: str | None,
        to: str | None,
        compare: str | None,
        include_simulation: bool,
        mode: str,
        voice_agent_id: UUID | None,
    ):
        self.organisation_id = organisation_id
        self.frm = frm
        self.to = to
        self.compare = compare
        self.include_simulation = include_simulation
        self.mode = mode
        self.voice_agent_id = voice_agent_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        frm, end = parse_range(self.frm, self.to)
        org = self.organisation_id
        flags = _flags(self.include_simulation, self.mode, self.voice_agent_id)
        current = await metrics.summary(org, frm, end, **flags)
        body: dict = {
            "from": frm.isoformat(),
            "to": end.isoformat(),
            "current": current,
        }

        if self.compare == "previous":
            span = end - frm
            previous = await metrics.summary(org, frm - span, frm, **flags)
            body |= {"previous": previous, "delta": metrics.delta(current, previous)}

        return body


class EscalationReasonsService(BaseService):
    def __init__(
        self,
        *,
        organisation_id,
        frm: str | None,
        to: str | None,
        include_simulation: bool,
        mode: str,
        voice_agent_id: UUID | None,
    ):
        self.organisation_id = organisation_id
        self.frm = frm
        self.to = to
        self.include_simulation = include_simulation
        self.mode = mode
        self.voice_agent_id = voice_agent_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        frm, end = parse_range(self.frm, self.to)
        items = await metrics.escalation_reasons(
            self.organisation_id,
            frm,
            end,
            **_flags(self.include_simulation, self.mode, self.voice_agent_id),
        )
        return {"from": frm.isoformat(), "to": end.isoformat(), "items": items}


class AgentsAnalyticsService(BaseService):
    def __init__(
        self,
        *,
        organisation_id,
        frm: str | None,
        to: str | None,
        include_simulation: bool,
        mode: str,
    ):
        self.organisation_id = organisation_id
        self.frm = frm
        self.to = to
        self.include_simulation = include_simulation
        self.mode = mode

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        frm, end = parse_range(self.frm, self.to)
        items = await metrics.by_agent(
            self.organisation_id,
            frm,
            end,
            **_flags(self.include_simulation, self.mode),
        )
        return {"from": frm.isoformat(), "to": end.isoformat(), "items": items}


class AgentPerformanceService(BaseService):
    """STUDIO-50: the fleet metrics for one agent, split by version."""

    def __init__(
        self,
        *,
        organisation_id,
        agent_id: UUID,
        frm: str | None,
        to: str | None,
        include_simulation: bool,
        mode: str,
    ):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.frm = frm
        self.to = to
        self.include_simulation = include_simulation
        self.mode = mode

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        org = self.organisation_id
        agent_id = self.agent_id
        if not await voice_agent_repository.aexists(organisation_id=org, id=agent_id):
            raise HttpError(404, "Voice agent not found.")

        frm, end = parse_range(self.frm, self.to)
        flags = _flags(self.include_simulation, self.mode, agent_id)
        base = _flags(self.include_simulation, self.mode)

        return {
            "from": frm.isoformat(),
            "to": end.isoformat(),
            "agent_id": str(agent_id),
            "summary": await metrics.summary(org, frm, end, **flags),
            "versions": await metrics.by_version(
                org, frm, end, voice_agent_id=agent_id, **base
            ),
            "escalation_reasons": await metrics.escalation_reasons(
                org, frm, end, **flags
            ),
            "tools": await metrics.tool_errors(org, frm, end, voice_agent_id=agent_id),
            # Not attributed per conversation yet (FLEET-22); never a made-up figure.
            "cost_per_conversation": None,
            "quality_score": None,
        }
