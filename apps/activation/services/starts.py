"""How people start their agents: recorded once per start, counted in the admin."""

from datetime import datetime

from django.db.models import Count, QuerySet

from apps.activation.catalog import BLANK, DESCRIBED
from apps.activation.models import AgentStart, AgentTemplate

Method = AgentStart.Method
Via = AgentStart.Via


def start_of(key: str) -> dict:
    """``method`` and ``template_key`` for a gallery key, "blank" or "described"."""

    if key in (BLANK, DESCRIBED):
        return {"method": Method(key), "template_key": ""}
    return {"method": Method.TEMPLATE, "template_key": key}


async def record_start(*, organisation_id, voice_agent_id, key: str, via: str) -> None:
    await AgentStart.objects.acreate(
        organisation_id=organisation_id,
        voice_agent_id=voice_agent_id,
        via=via,
        **start_of(key),
    )


# Figures for the admin dashboard (sync, like the rest of the backoffice) ---------


def starts_since(since: datetime) -> QuerySet[AgentStart]:
    return AgentStart.objects.filter(started_at__gte=since)


def new_agents(starts: QuerySet[AgentStart]) -> QuerySet[AgentStart]:
    """Without the times an existing agent was filled in again."""

    return starts.exclude(via=Via.STUDIO)


def template_usage(starts: QuerySet[AgentStart]) -> list[dict]:
    """Every template used, most used first: new agents and existing ones."""

    rows = (
        starts.filter(method=Method.TEMPLATE)
        .values("template_key")
        .annotate(
            uses=Count("pk"),
            organisations=Count("organisation_id", distinct=True),
        )
        .order_by("-uses", "template_key")
    )

    names = dict(AgentTemplate.super_objects.values_list("key", "name"))
    return [
        {**row, "name": names.get(row["template_key"], row["template_key"])}
        for row in rows
    ]
