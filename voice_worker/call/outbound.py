"""Dial the number of an outbound call, as LiveKit recommends: from the agent.

The agent is already in the room when the phone rings, so answering-machine
detection hears the first words, and the callee speaks first.
"""

import logging
from contextlib import nullcontext
from datetime import timedelta
from typing import Any

from google.protobuf.duration_pb2 import Duration
from livekit import api
from livekit.agents import AMD, AMDCategory, AMDReason
from livekit.protocol.sip import SIPMediaEncryption

from voice_worker.config.capabilities import Capabilities

logger = logging.getLogger(__name__)

CALLEE_IDENTITY = "callee"
# LiveKit's API request must outlast the time the phone is left ringing.
_DIAL_TIMEOUT_SECONDS = 60.0

_BUSY = {486, 600, 603}

# What an agent's call_config.media_encryption may say, as LiveKit's SRTP modes.
_ENCRYPTION = {
    "disable": SIPMediaEncryption.SIP_MEDIA_ENCRYPT_DISABLE,
    "disabled": SIPMediaEncryption.SIP_MEDIA_ENCRYPT_DISABLE,
    "none": SIPMediaEncryption.SIP_MEDIA_ENCRYPT_DISABLE,
    "off": SIPMediaEncryption.SIP_MEDIA_ENCRYPT_DISABLE,
    "allow": SIPMediaEncryption.SIP_MEDIA_ENCRYPT_ALLOW,
    "allowed": SIPMediaEncryption.SIP_MEDIA_ENCRYPT_ALLOW,
    "optional": SIPMediaEncryption.SIP_MEDIA_ENCRYPT_ALLOW,
    "require": SIPMediaEncryption.SIP_MEDIA_ENCRYPT_REQUIRE,
    "required": SIPMediaEncryption.SIP_MEDIA_ENCRYPT_REQUIRE,
    "srtp": SIPMediaEncryption.SIP_MEDIA_ENCRYPT_REQUIRE,
}


def dial_options(
    *, ringing_duration: int | None = None, media_encryption: str | None = None
) -> dict[str, Any]:
    """Extra CreateSIPParticipantRequest fields from the agent's call config."""

    options: dict[str, Any] = {}

    if ringing_duration:
        options["ringing_timeout"] = Duration(seconds=int(ringing_duration))

    mode = (media_encryption or "").strip().lower()
    if mode:
        if mode in _ENCRYPTION:
            options["media_encryption"] = _ENCRYPTION[mode]
        else:
            logger.warning("Ignoring unknown media_encryption %r", media_encryption)

    return options


def _api_timeout(ringing_duration: int | None) -> float:
    # The API request must outlast the ringing, or it gives up first.
    ring = timedelta(seconds=int(ringing_duration or 0)).total_seconds()
    return max(_DIAL_TIMEOUT_SECONDS, ring + 15.0)


_NO_ANSWER = {408, 480, 487}


def classify_dial_failure(sip_status_code: int) -> str:
    if sip_status_code in _BUSY:
        return "busy"
    if sip_status_code in _NO_ANSWER:
        return "no_answer"

    return "failed"


async def place_outbound_call(
    job: Any,
    session: Any,
    client: Any,
    *,
    voice_session_id: str,
    call: dict[str, str],
    detect_voicemail: bool,
    capabilities: Capabilities,
    ringing_duration: int | None = None,
    media_encryption: str | None = None,
) -> bool:
    """True when a person is on the line and the agent should carry on."""

    async def _report(status: str, sip_status_code: int = 0) -> None:
        try:
            await client.report_dial_outcome(
                voice_session_id=voice_session_id,
                attempt_id=call["attempt_id"],
                status=status,
                sip_status_code=sip_status_code,
            )
        except Exception:
            logger.exception("Could not report dial outcome %s", status)

    async with _detector(session, detect_voicemail, capabilities) as detector:
        try:
            await job.api.sip.create_sip_participant(
                api.CreateSIPParticipantRequest(
                    room_name=job.room.name,
                    sip_trunk_id=call["trunk_id"],
                    sip_call_to=call["phone_number"],
                    # Unset, LiveKit shows any number on the trunk.
                    sip_number=call.get("from_number") or "",
                    participant_identity=CALLEE_IDENTITY,
                    wait_until_answered=True,
                    **dial_options(
                        ringing_duration=ringing_duration,
                        media_encryption=media_encryption,
                    ),
                ),
                timeout=_api_timeout(ringing_duration),
            )
        except api.SipCallError as exc:
            code = int(exc.sip_status_code or 0)
            logger.info("Outbound call not answered (SIP %s)", code)
            await _report(classify_dial_failure(code), code)
            await _end(job, "call not answered")

            return False
        except Exception:
            logger.exception("Could not place the outbound call")
            await _report("failed")
            await _end(job, "dial failed")

            return False

        if detector is None:
            await _report("answered")
            return True

        # "Answered" waits for the verdict: a full mailbox also picks up, and
        # reporting it as answered would use up the contact's remaining attempts.
        if CALLEE_IDENTITY not in job.room.remote_participants:
            await _report("no_answer")
            await _end(job, "callee left")
            return False

        try:
            result = await detector.execute()
        except Exception:
            logger.exception("Answering-machine detection failed")
            await _report("failed")
            await _end(job, "answering machine detection failed")

            return False

    await _record_verdict(client, voice_session_id, result)
    status = _dial_status(result)
    await _report(status)

    if status != "answered" or _left_voicemail(result):
        await _end(job, "answering machine or lost call")
        return False

    return True


def _left_voicemail(result: Any) -> bool:
    return bool(result.voicemail_message_played) and (
        result.category != AMDCategory.HUMAN
    )


def _dial_status(result: Any) -> str:
    # A delivered message counts: calling again would only leave another one.
    if _left_voicemail(result):
        return "answered"
    if result.is_error:
        return "failed"

    if (
        result.reason == AMDReason.PARTICIPANT_DISCONNECTED
        or result.category == AMDCategory.MACHINE_UNAVAILABLE
    ):
        return "no_answer"

    return "answered"


def _detector(session: Any, enabled: bool, capabilities: Capabilities) -> Any:
    if not enabled:
        return nullcontext()

    options: dict[str, Any] = {"participant_identity": CALLEE_IDENTITY}

    if not capabilities.inference_credentials:
        # None means the agent's own LLM and transcripts. Left unset, the SDK
        # reaches for LiveKit Inference, even with only a self-hosted key.
        options["llm"] = None
        options["stt"] = None

    return AMD(session, **options)


async def _record_verdict(client: Any, voice_session_id: str, result: Any) -> None:
    try:
        await client.record_event(
            voice_session_id=voice_session_id,
            event_type="voice_session.amd",
            source_event_id=f"amd:{voice_session_id}",
            payload={
                "category": str(getattr(result.category, "value", result.category)),
                "reason": str(getattr(result.reason, "value", result.reason)),
                "voicemail_message_played": bool(result.voicemail_message_played),
            },
        )
    except Exception:
        logger.exception("Could not record the answering-machine result")


async def _end(job: Any, reason: str) -> None:
    try:
        await job.delete_room()
    except Exception:
        logger.exception("Could not delete the outbound room")
    finally:
        job.shutdown(reason)
