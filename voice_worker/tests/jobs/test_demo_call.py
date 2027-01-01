"""A visitor's call on the home page: its voice, its time limit, and no handover."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit import rtc
from livekit.plugins import cartesia

from voice_worker.config.schemas import AgentConfig, PipelineConfig, TtsSelection
from voice_worker.jobs.voice_call.demo import (
    SET_VOICE_METHOD,
    apply_demo,
    demo_call,
    let_visitor_change_voice,
    set_voice,
)
from voice_worker.jobs.voice_call.runtime import CallRuntimeState

METADATA = {
    "demo": {
        "voice": "gemma",
        "voices": {"gemma": "id-gemma", "arlo": "id-arlo"},
        "max_call_seconds": 180,
    }
}


def _demo():
    demo = demo_call(METADATA)
    assert demo is not None
    return demo


def _speech():
    return cartesia.TTS(api_key="test", voice="id-gemma")


def _room():
    room = MagicMock()
    room.local_participant.register_rpc_method = MagicMock()
    return room


def _handler(room):
    name, handler = room.local_participant.register_rpc_method.call_args.args
    assert name == SET_VOICE_METHOD
    return handler


@pytest.mark.parametrize("metadata", [{}, {"simulation": True}, {"demo": True}])
def test_other_calls_are_not_demo_calls(metadata):
    assert demo_call(metadata) is None


def test_the_chosen_voice_is_used_and_the_model_kept():
    config = AgentConfig(
        pipeline=PipelineConfig(
            tts=TtsSelection(provider="cartesia", model="sonic-3.6", voice="published")
        )
    )

    apply_demo(config, _demo())
    assert config.pipeline.tts.voice == "id-gemma"
    assert config.pipeline.tts.model == "sonic-3.6"


@pytest.mark.parametrize(("own_limit", "expected"), [(600, 180), (60, 60)])
def test_the_call_never_outlasts_the_demo_limit(own_limit, expected):
    config = AgentConfig(max_call_seconds=own_limit)
    apply_demo(config, _demo())
    assert config.max_call_seconds == expected


async def test_the_visitor_can_change_voice_during_the_call():
    room, speech = _room(), _speech()
    let_visitor_change_voice(room, SimpleNamespace(tts=speech), _demo())
    assert await _handler(room)(SimpleNamespace(payload="arlo")) == "ok"
    assert speech._opts.voice == "id-arlo"


async def test_a_voice_that_is_not_offered_is_refused():
    room, speech = _room(), _speech()
    let_visitor_change_voice(room, SimpleNamespace(tts=speech), _demo())

    with pytest.raises(rtc.RpcError):
        await _handler(room)(SimpleNamespace(payload="id-arlo"))

    assert speech._opts.voice == "id-gemma"


def test_a_backup_from_another_provider_keeps_its_voice():
    primary, backup = _speech(), MagicMock(spec=["update_options"])
    adapter = SimpleNamespace(_tts_instances=[primary, backup])
    assert set_voice(adapter, "id-arlo") is True
    assert primary._opts.voice == "id-arlo"
    backup.update_options.assert_not_called()


def _state(demo):
    return CallRuntimeState(
        voice_session_id="vs",
        interaction_id="ix",
        organisation_id="org",
        agent_config=AgentConfig(),
        session=MagicMock(),
        agent=MagicMock(),
        room_options=None,
        max_call_duration=180,
        ambient_sound=None,
        flags={},
        client=AsyncMock(),
        verified_tools=[],
        demo=demo,
    )


def test_a_demo_call_never_listens_for_a_handover():
    state, ctx = _state(_demo()), MagicMock()
    state._bind_live_controls(ctx)
    state.session.on.assert_not_called()
    ctx.room.on.assert_not_called()
    ctx.room.local_participant.register_rpc_method.assert_called_once()


def test_other_calls_get_no_voice_switch():
    state, ctx = _state(None), MagicMock()
    state._bind_live_controls(ctx)
    state.session.on.assert_called_once()
    ctx.room.local_participant.register_rpc_method.assert_not_called()
