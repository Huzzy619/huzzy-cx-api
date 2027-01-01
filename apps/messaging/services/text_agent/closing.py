"""Close a conversation that has gone quiet."""

from datetime import timedelta

from django.utils import timezone

from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError
from apps.interactions.models import Interaction
from apps.messaging.models import Message, TextAgentTurn
from apps.messaging.services.text_agent import people
from apps.messaging.services.text_agent.session import TEXT_ENGINE
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.events import end_quiet_conversation

# A message this new is about to get its own turn.
_JUST_ARRIVED = timedelta(minutes=5)


class OfferToPeopleService(BaseService):
    """Try again to find a person for a customer who is waiting."""

    async def process(self, *, organisation_id, interaction_id) -> dict:
        interaction = await Interaction.objects.filter(
            pk=interaction_id, organisation_id=organisation_id
        ).afirst()
        if interaction is None:
            raise NotFoundError("Interaction not found.")

        taken = await people.offer_again(interaction=interaction)
        return {"with_people": taken or interaction.is_terminal}


async def close_conversation(*, organisation_id, interaction_id, reason: str) -> dict:
    if await people.who_has(interaction_id) != people.AI:
        await people.leave_to_person(interaction_id)
        return {"closed": False, "with_people": True}

    closed = await _close(
        organisation_id=organisation_id, interaction_id=interaction_id, reason=reason
    )
    return {"closed": closed, "with_people": False}


@atomic_core
def _close(*, organisation_id, interaction_id, reason: str) -> bool:
    # New messages lock the same row, so one can't slip in while this closes.
    interaction = (
        Interaction.objects.select_for_update()
        .filter(pk=interaction_id, organisation_id=organisation_id)
        .first()
    )
    if interaction is None or interaction.is_terminal:
        return True
    if _has_new_message(interaction):
        return False

    if people.is_waiting(interaction):
        # Nobody came, so this was not resolved whatever the agent managed.
        interaction.metadata = {**interaction.metadata, "ai_outcome": "unresolved"}
        interaction.save(update_fields=["metadata", "updated_at"])

    session = (
        VoiceSession.objects.filter(
            interaction=interaction, engine_provider=TEXT_ENGINE
        )
        .order_by("-created_at")
        .first()
    )

    end_quiet_conversation.sync(
        interaction_id=interaction.pk,
        session_id=session.pk if session else None,
        reason=reason,
    )

    return True


def _has_new_message(interaction: Interaction) -> bool:
    recent = Message.objects.filter(
        interaction=interaction,
        direction=Message.Direction.INBOUND,
        created_at__gte=timezone.now() - _JUST_ARRIVED,
    ).values_list("pk", flat=True)

    answered = {
        key
        for ids in TextAgentTurn.objects.filter(
            interaction=interaction, status=TextAgentTurn.Status.ANSWERED
        ).values_list("message_ids", flat=True)
        for key in ids
    }
    return any(str(pk) not in answered for pk in recent)
