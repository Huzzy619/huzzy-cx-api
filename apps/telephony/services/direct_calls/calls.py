"""Direct calls: a person in the workspace calls a customer or contact themselves.

The caller's browser and the phone meet in a room of their own. The voice worker
is there too, but only to dial, transcribe and notice who left. From the hang-up
on, the call goes through the same steps as every other call.
"""

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.agents.presence import PresenceStatus, get_presence, set_presence
from apps.audit.models import arecord_audit_event
from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.common.exceptions import (
    InvalidTransitionError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationError,
)
from apps.common.outbox import write_outbox_event
from apps.identity.models import User
from apps.interactions.models import Interaction, InteractionAssignment
from apps.interactions.origin import DIRECT_CALL
from apps.routing.bridge import mint_room_token
from apps.routing.services.desk import wrap_up_interaction
from apps.telephony.providers.livekit import OUTBOUND_ROOM_PREFIX
from apps.telephony.repositories import (
    direct_call_repository,
    outbound_number_repository,
)
from apps.telephony.services.direct_calls.person_call import send_scribe
from apps.telephony.services.direct_calls.state import (
    CallOutcome,
    DialOutcome,
    close_unanswered,
    mark_answered,
)
from apps.telephony.services.direct_calls.target import (
    BLOCKED,
    CallTarget,
    PhoneChoice,
    find_target,
)
from apps.telephony.services.livekit.media_plane import SELF_HOSTED, media_plane
from apps.telephony.services.livekit.recording import start_session_recording
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.events import end_human_leg
from apps.voice_agents.services.sessions.hangup import hang_up_call
from apps.workforce.models import AgentProfile
from apps.workforce.repositories import agent_profile_repository

logger = logging.getLogger(__name__)

S = Interaction.Status
CONNECTED = (S.RINGING, S.IN_PROGRESS)
UNFINISHED = (*CONNECTED, S.WRAP_UP)
# The worker gives up on its own well before this (30 s to join, 60 s to ring).
LONGEST_RING = timedelta(minutes=2)
# What the call panel shows for each stored status.
_STAGES: dict[str, str] = {
    S.RINGING: "ringing",
    S.IN_PROGRESS: "live",
    S.WRAP_UP: "wrap_up",
    S.COMPLETED: "ended",
}


@dataclass(frozen=True)
class Caller:
    organisation_id: UUID
    user_id: UUID
    permissions: frozenset[str]


def _identity(profile: AgentProfile | None, user_id) -> str:
    # The prefix marks a person on the workspace's side (whisper, transcripts).
    return f"softphone-{profile.id if profile else user_id}"


async def _profile(caller: Caller) -> AgentProfile | None:
    """Owners and reviewers may have none; they can still call."""

    return await agent_profile_repository.afilter_first(
        organisation_id=caller.organisation_id,
        membership__user_id=caller.user_id,
        status=AgentProfile.Status.ACTIVE,
    )


async def _session(call: Interaction) -> VoiceSession:
    return await VoiceSession.objects.aget(interaction=call)


async def _own_call(caller: Caller, call_id: UUID) -> Interaction:
    call = await direct_call_repository.for_caller(
        organisation_id=caller.organisation_id,
        user_id=caller.user_id,
        interaction_id=call_id,
    )
    if call is None:
        raise NotFoundError("Call not found.")

    return call


async def _describe(call: Interaction, caller: Caller) -> dict:
    """The call as its panel needs it, with a way back in while it is connected."""

    metadata = call.metadata or {}
    described = {
        "id": call.id,
        "name": metadata.get("name") or "",
        "phone_label": metadata.get("phone_label") or "",
        "customer_id": call.customer_id,
        "stage": _STAGES.get(call.status) or metadata.get("dial_outcome") or "failed",
        "answered_at": call.answered_at,
        "ended_at": call.ended_at,
        "media_url": "",
        "token": "",
    }

    if call.status in CONNECTED:
        session = await _session(call)
        plane = media_plane(session.media_plane)
        described["media_url"] = plane.public_url
        described["token"] = mint_room_token(
            plane=plane,
            room_name=session.room_name,
            identity=_identity(await _profile(caller), caller.user_id),
            publish=True,
        )

    return described


class CallOptionsService(BaseService):
    """What the Call dialog offers: the person's numbers and your own."""

    def __init__(self, *, caller: Caller, customer_id=None, contact_id=None):
        self.caller = caller
        self.customer_id = customer_id
        self.contact_id = contact_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        target = await find_target(
            organisation_id=self.caller.organisation_id,
            permissions=self.caller.permissions,
            customer_id=self.customer_id,
            contact_id=self.contact_id,
        )

        numbers = await outbound_number_repository.for_organisation(
            self.caller.organisation_id
        )
        return {
            "name": target.name,
            "phones": [
                {
                    "id": phone.id,
                    "label": phone.label,
                    "blocked_reason": BLOCKED if phone.blocked else "",
                }
                for phone in target.phones
            ],
            "from_numbers": [
                {"id": row.id, "number": row.e164, "label": row.trunk.name}
                for row in numbers
            ],
        }


class StartDirectCallService(BaseService):
    def __init__(
        self,
        *,
        caller: Caller,
        request_id: UUID,
        from_number_id: UUID,
        customer_id: UUID | None = None,
        contact_id: UUID | None = None,
        phone_id: UUID | None = None,
    ):
        self.caller = caller
        self.request_id = request_id
        self.from_number_id = from_number_id
        self.customer_id = customer_id
        self.contact_id = contact_id
        self.phone_id = phone_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        caller = self.caller
        media_plane(SELF_HOSTED).require_token_credentials()

        target = await find_target(
            organisation_id=caller.organisation_id,
            permissions=caller.permissions,
            customer_id=self.customer_id,
            contact_id=self.contact_id,
        )

        phone = target.choose(self.phone_id)
        number = await outbound_number_repository.in_organisation(
            organisation_id=caller.organisation_id, number_id=self.from_number_id
        )
        if number is None:
            raise ValidationError("Choose one of your numbers that can place calls.")

        profile = await _profile(caller)
        await _close_own_stuck_calls(caller)

        call, created = await _open_call(
            caller=caller,
            request_id=self.request_id,
            target=target,
            phone=phone,
            number=number,
            profile=profile,
        )
        if not created:
            return await _describe(await _own_call(caller, call.id), caller)

        await _audit(call, caller, "direct_call.started", **target.source)
        await _hold_offers(call, profile)

        asked = await send_scribe(
            session=await _session(call),
            interaction=call,
            dial={
                "caller_identity": _identity(profile, caller.user_id),
                "phone_number": phone.number,
                "from_number": number.e164,
                "trunk_id": number.trunk.livekit_outbound_trunk_id,
            },
        )

        if not asked:
            await _close(call, "failed")
            raise ServiceUnavailableError(
                "We couldn’t place the call. Please try again in a moment."
            )

        return await _describe(call, caller)


@atomic_core
def _open_call(
    *,
    caller: Caller,
    request_id: UUID,
    target: CallTarget,
    phone: PhoneChoice,
    number,
    profile: AgentProfile | None,
) -> tuple[Interaction, bool]:
    """Pressing Call twice sends the same ``request_id`` and opens one call."""

    # One person, one call at a time: the lock makes two requests take turns.
    user = User.objects.select_for_update().get(pk=caller.user_id)
    call_id = f"{OUTBOUND_ROOM_PREFIX}direct-{request_id}"
    connection = number.channel_connection
    own_calls = direct_call_repository.placed_by(
        organisation_id=caller.organisation_id, user_id=user.id
    )
    existing = own_calls.filter(provider_call_id=call_id).first()
    if existing is not None:
        return existing, False
    if own_calls.filter(status__in=CONNECTED).exists():
        raise InvalidTransitionError("You’re already on a call. End it first.")

    now = timezone.now()

    try:
        with transaction.atomic():
            call = Interaction.objects.create(
                organisation=connection.organisation,
                contact_centre=connection.contact_centre,
                channel_connection=connection,
                provider_call_id=call_id,
                channel=Interaction.Channel.VOICE,
                direction=Interaction.Direction.OUTBOUND,
                status=S.RINGING,
                customer_id=target.customer_id,
                assigned_user=user,
                assigned_agent=profile,
                from_number=number.e164,
                to_number=phone.number,
                started_at=now,
                metadata={
                    "origin": DIRECT_CALL,
                    "name": target.name,
                    "phone_label": phone.label,
                    "placed_by": user.full_name,
                    **target.source,
                },
            )
    except IntegrityError as exc:
        raise ValidationError("This call can’t be placed. Start a new one.") from exc

    VoiceSession.objects.create(
        organisation=connection.organisation,
        interaction=call,
        status=VoiceSession.Status.INITIALIZING,
        room_name=call_id,
        started_at=now,
        # No assistant was ever on the line, so the hang-up is a person's.
        ai_leg_ended_at=now,
    )

    if profile is not None:
        # Puts the call under "mine" and in the person's own figures.
        InteractionAssignment.objects.create(
            interaction=call,
            agent=profile,
            status=InteractionAssignment.Status.ACCEPTED,
            assigned_at=now,
            reason=DIRECT_CALL,
        )

    write_outbox_event(
        organisation=connection.organisation,
        aggregate_type="interaction",
        aggregate_id=call.id,
        event_type="interaction.created",
        payload={
            "channel": call.channel,
            "direction": call.direction,
            "provider_call_id": call_id,
        },
        correlation_id=call.correlation_id,
    )

    return call, True


async def _audit(call: Interaction, caller: Caller, action: str, **metadata) -> None:
    await arecord_audit_event(
        organisation=call.organisation,
        actor_type="user",
        actor_id=str(caller.user_id),
        action=action,
        resource_type="interaction",
        resource_id=str(call.id),
        metadata=metadata,
    )


async def _hold_offers(call: Interaction, profile: AgentProfile | None) -> None:
    """An available desk agent is busy while they call, so nothing is offered."""

    if profile is None:
        return

    key: dict[str, Any] = {
        "organisation_id": call.organisation_id,
        "agent_id": profile.id,
    }
    if await get_presence(**key) is PresenceStatus.AVAILABLE:
        await set_presence(**key, status=PresenceStatus.BUSY)
        call.metadata = {**call.metadata, "held_offers": True}
        await call.asave(update_fields=["metadata", "updated_at"])


async def _resume_offers(call: Interaction) -> None:
    """Undo ``_hold_offers``, unless the agent changed their status meanwhile."""

    if not (call.metadata or {}).get("held_offers") or not call.assigned_agent_id:
        return

    key: dict[str, Any] = {
        "organisation_id": call.organisation_id,
        "agent_id": call.assigned_agent_id,
    }
    if await get_presence(**key) is PresenceStatus.BUSY:
        await set_presence(**key, status=PresenceStatus.AVAILABLE)


async def _close(call: Interaction, outcome: DialOutcome) -> bool:
    closed = await close_unanswered(interaction_id=call.id, outcome=outcome)
    if closed:
        await _resume_offers(call)

    return closed


async def close_stuck_calls(**owner) -> int:
    """End calls still "ringing" after the worker should have said what happened.

    Without it, a worker that died leaves the caller watching a call that never
    rings, and unable to start another.
    """

    stuck = await direct_call_repository.ringing_since_before(
        timezone.now() - LONGEST_RING, **owner
    )
    for call in stuck:
        logger.error("Direct call %s never got past ringing", call.pk)
        await _close(call, "failed")
        await hang_up_call(await _session(call))

    return len(stuck)


async def _close_own_stuck_calls(caller: Caller) -> None:
    await close_stuck_calls(
        organisation_id=caller.organisation_id, assigned_user_id=caller.user_id
    )


class GetDirectCallService(BaseService):
    def __init__(self, *, caller: Caller, call_id: UUID):
        self.caller = caller
        self.call_id = call_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        await _close_own_stuck_calls(self.caller)
        return await _describe(await _own_call(self.caller, self.call_id), self.caller)


class ActiveDirectCallService(BaseService):
    """The caller's unfinished call, to restore the panel after a reload."""

    def __init__(self, *, caller: Caller):
        self.caller = caller

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        await _close_own_stuck_calls(self.caller)

        call = await direct_call_repository.newest_with_status(
            organisation_id=self.caller.organisation_id,
            user_id=self.caller.user_id,
            statuses=UNFINISHED,
        )
        return {"call": await _describe(call, self.caller) if call else None}


class EndDirectCallService(BaseService):
    """Cancel while it rings, hang up once it is answered."""

    def __init__(self, *, caller: Caller, call_id: UUID):
        self.caller = caller
        self.call_id = call_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        call = await _own_call(self.caller, self.call_id)
        session = await _session(call)
        # Closed before the room goes, so the hang-up can't be read as anything else.
        await _close(call, "cancelled")
        await hang_up_call(session)
        await end_human_leg(session=session, reason="caller_ended")

        return await _describe(await _own_call(self.caller, self.call_id), self.caller)


class WrapUpDirectCallService(BaseService):
    def __init__(self, *, caller: Caller, call_id: UUID, code: str, notes: str = ""):
        self.caller = caller
        self.call_id = call_id
        self.code = code
        self.notes = notes

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        call = await _own_call(self.caller, self.call_id)
        if call.status != S.WRAP_UP:
            raise ValidationError("You can wrap up once the call has ended.")

        await wrap_up_interaction(
            organisation_id=self.caller.organisation_id,
            interaction_id=call.id,
            code=self.code,
            notes=self.notes,
        )

        await _resume_offers(call)

        return await _describe(await _own_call(self.caller, self.call_id), self.caller)


class ReportCallOutcomeService(BaseService):
    """The voice worker saying what happened on the line."""

    def __init__(self, *, session: VoiceSession, outcome: CallOutcome):
        self.session = session
        self.outcome = outcome

    async def process(self, *args: Any, **kwargs: Any) -> None:
        call = await direct_call_repository.afilter_first(
            id=self.session.interaction_id, metadata__origin=DIRECT_CALL
        )
        if call is None:
            raise NotFoundError("This session is not a direct call.")

        if self.outcome == "answered":
            if await mark_answered(interaction_id=call.id):
                await self._record()
        elif self.outcome == "ended":
            await end_human_leg(session=self.session, reason="hung_up")
        else:
            # Every other report means nobody answered.
            await _close(call, cast(DialOutcome, self.outcome))

    async def _record(self) -> None:
        """Every direct call is recorded. A failure is noted, not fatal."""

        try:
            result = await start_session_recording(self.session)
            error = result.get("error", "")
        except Exception as exc:  # noqa: BLE001 - the conversation goes on
            logger.exception("Recording did not start for %s", self.session.pk)
            error = type(exc).__name__

        if error:
            logger.error("Direct call %s is not recorded: %s", self.session.pk, error)
            await VoiceSession.objects.filter(pk=self.session.pk).aupdate(
                hook_error=f"recording: {error}"[:2000]
            )


async def close_ringing_call(event) -> Interaction | None:
    """The room of a direct call that was never answered.

    The phone's leg ends before the worker can say why (busy, no answer), so only
    the end of the whole room closes the call, in case the worker never reports.
    """

    call = await direct_call_repository.unanswered_in_room(event.room_name)
    if call is not None and (event.raw_event or {}).get("event") == "room_finished":
        await _close(call, "failed")

    return call
