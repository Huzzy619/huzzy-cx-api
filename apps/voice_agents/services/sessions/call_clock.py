"""Tell the agent when the conversation is happening.

A model does not know today's date, so without this it can offer a deadline that
has already passed as if it were still to come.
"""

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone

from apps.contact_centres.models import ContactCentre
from apps.organisations.models import Organisation
from apps.voice_agents.prompting import DEFAULT_IDENTITY


async def local_now(*, organisation_id, contact_centre_id=None) -> datetime:
    """The time now at the contact centre, or at the organisation without one."""

    name = None

    if contact_centre_id:
        name = (
            await ContactCentre.objects.filter(
                pk=contact_centre_id, organisation_id=organisation_id
            )
            .values_list("timezone", flat=True)
            .afirst()
        )

    if not name:
        name = (
            await Organisation.objects.filter(pk=organisation_id)
            .values_list("default_timezone", flat=True)
            .afirst()
        )

    try:
        zone = ZoneInfo(name or "UTC")
    except ZoneInfoNotFoundError, ValueError:
        zone = ZoneInfo("UTC")

    return timezone.now().astimezone(zone)


def clock_section(now: datetime) -> str:
    day = f"{now:%A}, {now.day} {now:%B %Y}"
    return (
        "# Current date and time\n"
        f"This conversation started on {day} at {now:%H:%M} ({now.tzinfo}). "
        'Use it to work out "today", "tomorrow" and whether a date has passed. '
        "If something was due before today, say it is overdue; never describe a "
        "past date as still to come."
    )


def with_clock(config: dict, now: datetime) -> dict:
    """A copy of ``config`` whose prompts, sub-agents' included, say what day it is."""

    return with_section(config, clock_section(now))


def with_section(config: dict, section: str) -> dict:
    """A copy of ``config`` with ``section`` added to every prompt."""

    if not section:
        return config

    # An empty prompt means "use the default identity"; keep it.
    prompt = (config.get("system_prompt") or "").strip() or DEFAULT_IDENTITY
    out = {**config, "system_prompt": f"{prompt}\n\n{section}"}

    if isinstance(config.get("sub_agents"), list):
        out["sub_agents"] = [
            {**sub, "system_prompt": f"{sub['system_prompt']}\n\n{section}"}
            if isinstance(sub, dict) and (sub.get("system_prompt") or "").strip()
            else sub
            for sub in config["sub_agents"]
        ]

    return out
