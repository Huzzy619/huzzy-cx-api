"""Email the agent's escalation contacts when a call is handed to people.

``escalation.email_addresses`` on a voice agent lists who hears about each
handoff. The email goes out from Celery after the request commits, at most
once per interaction, so a handoff that is both queued and transferred does
not send twice.
"""

import logging

from asgiref.sync import sync_to_async
from django.core.cache import cache

from apps.voice_agents.models import VoiceSession

logger = logging.getLogger(__name__)

_ONCE_SECONDS = 24 * 3600


def escalation_addresses(config: dict | None) -> list[str]:
    escalation = (config or {}).get("escalation") or {}
    if not escalation.get("enable_escalation", True):
        return []

    return [str(a) for a in escalation.get("email_addresses") or [] if a]


async def queue_escalation_email(*, session: VoiceSession, reason: str) -> None:
    from apps.voice_agents.models import VoiceAgentVersion

    # Read the config afresh: callers' sessions may not have the version loaded.
    config = await (
        VoiceAgentVersion.objects.filter(pk=session.voice_agent_version_id)
        .values_list("config", flat=True)
        .afirst()
    )
    if not escalation_addresses(config):
        return

    from workers.notification_tasks import send_escalation_email

    try:
        await sync_to_async(send_escalation_email.delay)(str(session.id), reason[:500])
    except Exception:  # noqa: BLE001 - a lost email must not fail the handoff
        logger.exception("Could not queue the escalation email session=%s", session.id)


def _body(session: VoiceSession, reason: str) -> tuple[str, str]:
    interaction = session.interaction
    version = session.voice_agent_version
    assert version is not None, "the caller checked the session has a version"
    agent = version.voice_agent.name
    caller = interaction.from_number or "unknown"
    subject = f"Handoff from {agent}"

    lines = [
        f"The voice agent {agent} handed a call to your team.",
        f"Caller: {caller}",
        f"Reason: {reason or 'not given'}",
        f"Interaction: {interaction.id}",
    ]

    return subject, "\n".join(lines)


async def send_escalation_email_now(*, voice_session_id: str, reason: str) -> int:
    """Send to every address; how many sent. Runs in the Celery task."""

    from apps.notifications.services.delivery.providers import send_email

    session = await (
        VoiceSession.objects.select_related(
            "interaction", "voice_agent_version__voice_agent"
        )
        .filter(pk=voice_session_id)
        .afirst()
    )
    if session is None or session.voice_agent_version is None:
        return 0

    addresses = escalation_addresses(session.voice_agent_version.config)
    if not addresses:
        return 0

    if not await cache.aadd(
        f"escalation-email:{session.interaction_id}", 1, _ONCE_SECONDS
    ):
        return 0

    subject, body = _body(session, reason)
    sent = 0
    for address in addresses:
        try:
            await send_email(to=address, subject=subject, body=body)
            sent += 1
        except Exception:  # noqa: BLE001 - try the other addresses
            logger.exception("Escalation email failed session=%s", voice_session_id)

    return sent
