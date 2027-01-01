"""What happened when the agent dialled.

``place_call`` only gets the agent into a room. Whether the person answered is
known to the agent, which dials, and it reports that here.
"""

from typing import Literal
from uuid import UUID

from django.utils import timezone

from apps.campaigns.models import CallbackRequest, CampaignContact, DialAttempt
from apps.campaigns.services.dialling.engine import (
    _apply_attempt_outcome,
    _move_attempt,
)
from apps.campaigns.state import S
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError
from apps.interactions.models import Interaction
from apps.interactions.state import is_transition_allowed
from apps.telephony.providers.livekit import OUTBOUND_ROOM_PREFIX

DialStatus = Literal["answered", "busy", "no_answer", "failed"]
_AWAITING_REPORT = {S.REQUESTED, S.DIALING, S.UNKNOWN}


async def report_dial_outcome(
    *, session, attempt_id: UUID, status: DialStatus, sip_status_code: int = 0
) -> str:
    """Close the attempt once. Later or repeated reports change nothing."""

    attempt_status = await _store_outcome(
        interaction_id=session.interaction_id,
        organisation_id=session.organisation_id,
        attempt_id=attempt_id,
        status=status,
        sip_status_code=sip_status_code,
    )

    if status != "answered":
        from apps.voice_agents.services.sessions.facade import end_worker_leg

        # "failed" ends the session without completing the interaction.
        await end_worker_leg(session=session, reason="failed")

    return attempt_status


@atomic_core
def _store_outcome(
    *,
    interaction_id,
    organisation_id,
    attempt_id,
    status: DialStatus,
    sip_status_code: int,
) -> str:
    """Save whether the person answered, as the voice worker reported it.

    The room name must be the one made for this attempt, so a worker cannot report
    on another call. A second report changes nothing. An earlier ``UNKNOWN`` is
    cleared, because this report is certain.
    """

    attempt = (
        DialAttempt.objects.select_for_update(of=("self",))
        .select_related("organisation", "campaign")
        .filter(pk=attempt_id, organisation_id=organisation_id)
        .first()
    )

    interaction = (
        Interaction.objects.select_for_update().filter(pk=interaction_id).first()
    )
    # The call id names the attempt. The dialler may not have saved the link yet,
    # or ever, when its dispatch request timed out.
    if (
        attempt is None
        or interaction is None
        or interaction.provider_call_id != f"{OUTBOUND_ROOM_PREFIX}{attempt.id}"
    ):
        raise NotFoundError("Dial attempt not found for this call.")

    if attempt.status not in _AWAITING_REPORT:
        return attempt.status

    attempt.interaction_id = interaction.id
    attempt.provider_call_id = interaction.provider_call_id
    # The report replaces whatever the dialler had guessed.
    attempt.error_code = attempt.error_message = ""
    attempt.ended_at = None
    attempt.save(
        update_fields=[
            "interaction",
            "provider_call_id",
            "error_code",
            "error_message",
            "ended_at",
            "updated_at",
        ]
    )

    if attempt.callback_request_id:
        attempt.callback_request = CallbackRequest.objects.select_for_update().get(
            pk=attempt.callback_request_id
        )

    if attempt.campaign_contact_id:
        attempt.campaign_contact = CampaignContact.objects.select_for_update().get(
            pk=attempt.campaign_contact_id
        )

    now = timezone.now()

    if status == "answered":
        _set_interaction(interaction, Interaction.Status.ACTIVE, answered_at=now)
        _move_attempt(attempt, S.CONNECTED, now=now)
    else:
        _set_interaction(interaction, Interaction.Status.FAILED)
        detail = f" (SIP {sip_status_code})" if sip_status_code else ""
        _move_attempt(
            attempt,
            S.FAILED if status == "failed" else S.ABANDONED,
            now=now,
            error_code=status,
            error_message=f"The call was not answered: {status}{detail}.",
        )

    _apply_attempt_outcome(attempt, now)
    return attempt.status


def _set_interaction(interaction, target: str, *, answered_at=None) -> None:
    fields = ["updated_at"]

    if is_transition_allowed(interaction.status, target):
        interaction.status = target
        fields.append("status")

    if answered_at is not None and interaction.answered_at is None:
        interaction.answered_at = answered_at
        fields.append("answered_at")

    interaction.save(update_fields=fields)
