"""Start and end a visitor's call.

The limits are counted in the database, inside the lock that adds the call. If
the database can't be reached nothing is counted and nothing starts.
"""

import hmac
import logging
import secrets
import uuid
from datetime import timedelta
from typing import Any

from django.utils import timezone

from apps.assistant.voices.catalogue import VOICES, is_voice, voice_for
from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.public_demo.exceptions import (
    AllLinesBusyError,
    DailyLimitError,
    DemoUnavailableError,
    VisitorLimitError,
)
from apps.public_demo.models import DemoAgent, DemoCall, DemoSettings
from apps.public_demo.origin import DEMO_CALL_PREFIX
from apps.public_demo.repositories import demo_agent_repository, demo_call_repository
from apps.public_demo.services.catalogue import can_take_calls, is_safe
from apps.public_demo.services.visitors import token_hash, visitor_hash
from apps.telephony.services.livekit.control import get_livekit_control
from apps.voice_agents.services.sessions.simulation import start_simulation_session

logger = logging.getLogger(__name__)

DAY = timedelta(hours=24)


class StartDemoCallService(BaseService):
    def __init__(self, *, slug: str, voice: str, ip: str | None):
        self.slug = slug
        self.voice = voice
        self.ip = ip

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        demo = await DemoSettings.aload()
        if not can_take_calls(demo):
            raise DemoUnavailableError("The demo is not available right now.")

        agent = await self._agent()
        voice_agent = agent.voice_agent
        assert voice_agent is not None, "is_safe hides a demo with no voice agent"
        voice = voice_for(self.voice or agent.voice).slug
        end_token = secrets.token_urlsafe(32)
        call = await _take_a_line(
            demo_agent=agent,
            voice=voice,
            visitor=visitor_hash(self.ip),
            end_token=end_token,
        )

        try:
            started = await start_simulation_session(
                voice_agent=voice_agent,
                version_id=voice_agent.active_version_id,
                actor_identity=f"visitor-{call.id}",
                call_name=call.call_name,
                demo=_worker_options(voice, demo.max_call_seconds),
            )
        except Exception as exc:
            logger.exception("Could not start demo call %s", call.id)
            await demo_call_repository.close(
                call.id, reason=DemoCall.EndReason.NOT_STARTED, at=timezone.now()
            )
            raise DemoUnavailableError("The demo is not available right now.") from exc

        return {
            "call_id": call.id,
            "end_token": end_token,
            "media_url": started.media_url,
            "room_token": started.token,
            "max_call_seconds": demo.max_call_seconds,
        }

    async def _agent(self) -> DemoAgent:
        agent = await demo_agent_repository.published().filter(slug=self.slug).afirst()
        if agent is None:
            raise NotFoundError("That agent is not available.")
        if not is_safe(agent):
            raise DemoUnavailableError("The demo is not available right now.")
        if self.voice and not is_voice(self.voice):
            raise ValidationError("That voice is not available.")

        return agent


def _worker_options(voice: str, max_call_seconds: int) -> dict[str, Any]:
    """What the voice worker needs to run this as a demo call."""

    return {
        "voice": voice,
        "voices": {choice.slug: choice.provider_id for choice in VOICES},
        "max_call_seconds": max_call_seconds,
    }


@atomic_core
def _take_a_line(
    *, demo_agent: DemoAgent, voice: str, visitor: str, end_token: str
) -> DemoCall:
    """Check every limit and add the call, as one step."""

    demo_call_repository.lock_limits()
    limits = DemoSettings.load()
    if demo_call_repository.open().count() >= limits.calls_at_once:
        raise AllLinesBusyError("All demo lines are busy.", retry_after=60)

    today = demo_call_repository.counted_since(timezone.now() - DAY)
    if today.filter(visitor_hash=visitor).count() >= limits.calls_per_visitor:
        raise VisitorLimitError("You have used today's demo calls.")
    if today.count() >= limits.calls_per_day:
        raise DailyLimitError("Today's demo calls are used up.")

    return demo_call_repository.create(
        demo_agent=demo_agent,
        call_name=f"{DEMO_CALL_PREFIX}{uuid.uuid4()}",
        visitor_hash=visitor,
        end_token_hash=token_hash(end_token),
        voice=voice,
    )


class EndDemoCallService(BaseService):
    """The visitor hanging up. Repeats do nothing."""

    def __init__(self, *, call_id, end_token: str):
        self.call_id = call_id
        self.end_token = end_token

    async def process(self, *args: Any, **kwargs: Any) -> None:
        call = await demo_call_repository.afilter_first(id=self.call_id)
        if call is None or not hmac.compare_digest(
            call.end_token_hash, token_hash(self.end_token)
        ):
            raise NotFoundError("Call not found.")

        if call.ended_at is None:
            await hang_up(call, reason=DemoCall.EndReason.VISITOR)


async def hang_up(call: DemoCall, *, reason: str) -> bool:
    """Disconnect everyone, then free the line.

    If the media server can't be reached the call stays open, and keeps its
    line, until the clean-up manages to end it.
    """

    control = get_livekit_control()
    if control is None:
        return False

    try:
        await control.delete_room(call.call_name)
    except Exception as exc:  # noqa: BLE001 - the SDK raises many types
        if getattr(exc, "code", "") != "not_found":
            logger.exception("Could not end demo call %s", call.id)
            return False

    return await demo_call_repository.close(call.id, reason=reason, at=timezone.now())
