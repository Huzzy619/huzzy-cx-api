"""The dialling rules shared by preview, the engine, import and campaign setup.

Only what every caller agrees on lives here. A check that one caller makes and
another doesn't stays with that caller.
"""

import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db.models import Q
from django.utils import timezone

from apps.campaigns.models import (
    ContactPreference,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.contact_centres.models import ChannelConnection
from apps.voice_agents.models import VoiceAgentVersion

# A callback has no campaign to set its hours, so it uses the campaign defaults.
CALLING_HOURS_START = time(9, 0)
CALLING_HOURS_END = time(17, 0)


def next_calling_time(now: datetime, zone_name: str) -> datetime:
    """``now`` when it is inside calling hours there, else when they next start."""

    zone = ZoneInfo(zone_name if is_valid_time_zone(zone_name) else "UTC")
    local = now.astimezone(zone)
    if CALLING_HOURS_START <= local.time() < CALLING_HOURS_END:
        return now

    day = local.date()

    if local.time() >= CALLING_HOURS_END:
        day += timedelta(days=1)

    return datetime.combine(day, CALLING_HOURS_START, tzinfo=zone)


def has_live_version(agent) -> bool:
    """An active agent whose current version is published."""

    return is_agent_version_usable(
        agent,
        agent.active_version,
        statuses={VoiceAgentVersion.Status.PUBLISHED},
    )


def has_consent_evidence(
    *, ref: str, given_at, purpose: str, campaign_purpose: str, now
) -> bool:
    """A referenced, dated, past consent for this campaign's purpose."""

    return bool(
        ref.strip()
        and given_at
        and timezone.is_aware(given_at)
        and given_at <= now
        and purpose == campaign_purpose
    )


def is_valid_time_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return False
    return bool(name.strip())


def is_dialable_phone(phone_number: str) -> bool:
    return bool(re.fullmatch(r"\+[1-9]\d{6,14}", phone_number))


def _opt_outs(organisation_id):
    return ContactPreference.objects.filter(
        organisation_id=organisation_id, allow_calls=False
    )


def _active_suppressions(organisation_id, now):
    return SuppressionEntry.objects.filter(
        organisation_id=organisation_id, is_active=True
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))


def is_number_blocked(organisation_id, phone_number: str, *, now=None) -> bool:
    """Opted out or suppressed."""

    now = now or timezone.now()
    return (
        _opt_outs(organisation_id).filter(phone_number=phone_number).exists()
        or _active_suppressions(organisation_id, now)
        .filter(phone_number=phone_number)
        .exists()
    )


def blocked_numbers(organisation_id, phones: set[str], *, now=None) -> set[str]:
    """Those of ``phones`` that are opted out or suppressed."""

    now = now or timezone.now()
    opted_out = _opt_outs(organisation_id).filter(phone_number__in=phones)
    suppressed = _active_suppressions(organisation_id, now).filter(
        phone_number__in=phones
    )

    return set(opted_out.values_list("phone_number", flat=True)) | set(
        suppressed.values_list("phone_number", flat=True)
    )


def is_agent_version_usable(agent, version, *, statuses) -> bool:
    """An active agent with one of its own published versions in ``statuses``."""

    return (
        agent.status == agent.Status.ACTIVE
        and version is not None
        and version.voice_agent_id == agent.id
        and version.status in statuses
        and version.published_at is not None
    )


def is_dialling_setup_usable(campaign: OutboundCampaign) -> bool:
    """Purpose, pinned agent version and voice channel, as needed to dial.

    A version archived after it was pinned still dials.
    """

    agent = campaign.voice_agent
    version = campaign.voice_agent_version
    channel = campaign.channel_connection

    return (
        campaign.purpose in OutboundCampaign.Purpose.values
        and agent is not None
        and is_agent_version_usable(
            agent,
            version,
            statuses={
                VoiceAgentVersion.Status.PUBLISHED,
                VoiceAgentVersion.Status.ARCHIVED,
            },
        )
        and channel.is_active
        and channel.channel == ChannelConnection.Channel.VOICE
        and channel.contact_centre_id == campaign.contact_centre_id
    )
