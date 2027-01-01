"""Parse LiveKit job metadata JSON into a plain dict."""

import json
from typing import Any

from livekit import rtc


def parse_job_metadata(raw: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def resolve_call(ctx: Any, metadata: dict[str, Any]) -> dict[str, Any]:
    """Complete the metadata of a job the SIP dispatch rule created.

    The rule's metadata is the same for every call, so the call itself is read
    from the attributes LiveKit puts on the SIP participant.
    """

    if metadata.get("source") != "sip_rule":
        return metadata

    await ctx.connect()
    participant = await ctx.wait_for_participant(
        kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP
    )
    attributes = participant.attributes or {}
    sip = {
        "call_id": attributes.get("sip.callID", ""),
        "trunk_id": attributes.get("sip.trunkID", ""),
        "trunk_phone_number": attributes.get("sip.trunkPhoneNumber", ""),
        "from_number": attributes.get("sip.phoneNumber", ""),
    }

    return {
        **metadata,
        "room_name": ctx.room.name,
        "provider_connection_id": sip["trunk_id"],
        "provider_call_id": sip["call_id"],
        "sip": sip,
    }


def simulation_call_metadata(
    metadata: dict[str, Any], userdata: dict[str, Any], *, room_name: str
) -> dict[str, Any]:
    """Call details for a LiveKit simulation, which starts with none."""

    if metadata.get("provider_connection_id"):
        return metadata

    kora = userdata.get("kora")
    agent_id = kora.get("voice_agent_id") if isinstance(kora, dict) else None
    if not agent_id:
        raise ValueError(
            "Set userdata.kora.voice_agent_id on the scenario (the console's "
            "scenario export does this)."
        )

    return {
        **metadata,
        "voice_agent_id": str(agent_id),
        "provider_connection_id": "cli-simulation",
        "provider_call_id": room_name,
        "simulation": True,
    }
