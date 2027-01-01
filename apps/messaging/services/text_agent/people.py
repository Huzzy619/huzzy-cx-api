"""Who has a conversation, and passing it from the AI agent to people."""

from apps.common.db import atomic_core
from apps.interactions.models import Interaction, InteractionAssignment
from apps.routing.services import request_human_handoff
from apps.routing.services.escalate import offer_when_someone_is_free
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.facade import mark_ai_leg_ended
from apps.voice_agents.tools import default_queue_for, on_handoff

PERSON = "person"
OFFERED = "offered"
AI = "ai"

RESERVED = "AGENT_RESERVED"
NOBODY_FREE = "OVERFLOW"

# Set while a customer waits for a person and the AI keeps helping.
_WAITING = "waiting_for_person"

HANDED_OVER_TEXT = (
    "Thanks. I'm passing this conversation to a colleague, who will reply to you here."
)
NOBODY_FREE_TEXT = (
    "Thanks for your message. Nobody is free to reply right now. A colleague "
    "will answer you here as soon as they can."
)

_WITH_A_PERSON = {Interaction.Status.IN_PROGRESS, Interaction.Status.WRAP_UP}


async def who_has(interaction_id) -> str:
    """``person``, ``offered`` (asked, not yet accepted) or ``ai``.

    An offer nobody took leaves the conversation "ringing", so only the
    assignments can tell whether someone is still being asked.
    """

    open_statuses = {
        status
        async for status in InteractionAssignment.objects.filter(
            interaction_id=interaction_id,
            ended_at__isnull=True,
            status__in=[
                InteractionAssignment.Status.OFFERED,
                InteractionAssignment.Status.ACCEPTED,
            ],
        ).values_list("status", flat=True)
    }
    if InteractionAssignment.Status.ACCEPTED in open_statuses:
        return PERSON

    if await Interaction.objects.filter(
        pk=interaction_id, status__in=_WITH_A_PERSON
    ).aexists():
        return PERSON

    return OFFERED if open_statuses else AI


async def leave_to_person(interaction_id) -> None:
    """A person has it: the AI's part of the conversation is over."""

    await mark_ai_leg_ended(interaction_id=interaction_id)


async def pass_to_people(
    *, interaction: Interaction, session: VoiceSession | None, reason: str
) -> str:
    """Offer the conversation to the team. Returns ``RESERVED`` or ``NOBODY_FREE``."""

    outcome = await request_human_handoff(
        interaction=interaction,
        default_queue_id=default_queue_for(session) if session else None,
        reason=reason,
    )
    if session is not None and outcome.status != "rejected":
        await on_handoff(session=session, reason=reason)

    if outcome.status == RESERVED:
        await set_waiting(interaction.pk, False)
        return RESERVED

    await set_waiting(interaction.pk, True, reason=reason)
    return NOBODY_FREE


async def offer_again(*, interaction: Interaction) -> bool:
    """Offer a waiting conversation again. True once a person has taken it."""

    holder = await who_has(interaction.pk)
    if holder == PERSON:
        await leave_to_person(interaction.pk)
        await set_waiting(interaction.pk, False)
        return True

    if holder == AI and not interaction.is_terminal:
        waiting = (interaction.metadata or {}).get(_WAITING) or {}
        await offer_when_someone_is_free(
            interaction=interaction, reason=str(waiting.get("reason") or "")
        )

    return False


def is_waiting(interaction: Interaction) -> bool:
    return bool((interaction.metadata or {}).get(_WAITING))


@atomic_core
def set_waiting(interaction_id, waiting: bool, *, reason: str = "") -> None:
    interaction = Interaction.objects.select_for_update().get(pk=interaction_id)
    metadata = dict(interaction.metadata or {})

    if waiting:
        metadata[_WAITING] = {"reason": reason[:500]}
    elif metadata.pop(_WAITING, None) is None:
        return

    interaction.metadata = metadata
    interaction.save(update_fields=["metadata", "updated_at"])
