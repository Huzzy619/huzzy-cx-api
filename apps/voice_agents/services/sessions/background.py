"""The customer's earlier conversations, for a session's agent."""

from apps.customers.services.memory import (
    background_note,
    past_conversations,
    remembers,
)
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.call_clock import local_now


async def background_for(session: VoiceSession) -> str:
    """The note this session may see now. More of it after an identity check."""

    version = session.voice_agent_version
    if version is None or not remembers(version.config or {}):
        return ""

    return await background_note(
        session.interaction,
        verified_customer_id=_verified_customer(session),
        zone=await _zone(session),
    )


async def recall(session: VoiceSession) -> dict:
    return await past_conversations(
        session.interaction,
        verified_customer_id=_verified_customer(session),
        zone=await _zone(session),
    )


def _verified_customer(session: VoiceSession):
    return session.verified_customer_id if session.knows_customer() else None


async def _zone(session: VoiceSession):
    now = await local_now(
        organisation_id=session.organisation_id,
        contact_centre_id=session.interaction.contact_centre_id,
    )
    return now.tzinfo


async def background_after_check(*, session_id) -> str:
    """Read the session again: the check has just verified it."""

    session = await VoiceSession.objects.select_related(
        "interaction", "voice_agent_version"
    ).aget(pk=session_id)
    return await background_for(session) if session.knows_customer() else ""
