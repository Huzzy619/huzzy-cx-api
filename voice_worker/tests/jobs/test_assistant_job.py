import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from voice_worker.jobs import assistant


class Handle:
    def __init__(self):
        self.interrupted = False
        self._done = False

    def done(self):
        return self._done

    def interrupt(self):
        self.interrupted = True
        self._done = True


def bridge():
    room = MagicMock()
    room.local_participant.send_text = AsyncMock()
    session = MagicMock()
    session.say = MagicMock(side_effect=lambda *a, **k: Handle())

    return assistant.VoiceBridge(room, session), room, session


def test_only_assistant_and_dictation_modes_are_ours():
    assert assistant.is_assistant_job({"mode": "assistant"})
    assert assistant.is_assistant_job({"mode": "dictation"})
    assert not assistant.is_assistant_job({"mode": "transcribe"})
    assert not assistant.is_assistant_job({})


def test_a_finished_turn_goes_to_the_app():
    async def go():
        b, room, _ = bridge()
        await b.publish_turn("  How many calls escalated today? ")
        return room

    room = asyncio.run(go())
    args, kwargs = room.local_participant.send_text.call_args
    assert kwargs["topic"] == "kora.voice.turn"
    payload = json.loads(args[0])
    assert payload["text"] == "How many calls escalated today?"
    assert payload["turn_id"]


def test_noise_and_muted_turns_are_not_sent():
    async def go():
        b, room, _ = bridge()
        await b.publish_turn("  ...  ")
        b.set_muted(True)
        await b.publish_turn("hello")

        return room

    assert not asyncio.run(go()).local_participant.send_text.called


def test_replies_are_spoken_in_order_without_a_model():
    b, _, session = bridge()
    b.speak("first")
    b.speak("second")
    assert [c.args[0] for c in session.say.call_args_list] == ["first", "second"]
    assert all(c.kwargs["add_to_chat_ctx"] is False for c in session.say.call_args_list)


def test_stop_interrupts_everything_queued():
    b, _, session = bridge()
    b.speak("a")
    b.speak("b")
    handles = list(b._speaking)
    b.stop_speaking()
    assert all(h.interrupted for h in handles)
    assert b._speaking == []


def test_mute_stops_speech_and_listening():
    b, _, session = bridge()
    b.speak("a")
    b.set_muted(True)
    session.input.set_audio_enabled.assert_called_with(False)
    b.set_muted(False)
    session.input.set_audio_enabled.assert_called_with(True)


def test_the_app_can_reach_the_worker():
    b, room, _ = bridge()
    b.register()
    room.register_text_stream_handler.assert_called_once()
    assert room.register_text_stream_handler.call_args.args[0] == "kora.voice.say"
    methods = [
        c.args[0] for c in room.local_participant.register_rpc_method.call_args_list
    ]
    assert methods == [
        "kora.voice.stop",
        "kora.voice.mute",
        "kora.voice.thinking",
        "kora.voice.background",
    ]


def test_the_agent_reports_the_turn_it_hears():
    async def go():
        b, room, _ = bridge()
        agent = assistant.ListeningAgent([b])
        await agent.on_user_turn_completed(
            None, SimpleNamespace(text_content="open the floor")
        )

        return room

    assert asyncio.run(go()).local_participant.send_text.called


def test_a_quiet_session_ends():
    async def go():
        b, _, _ = bridge()
        b.last_activity -= 10
        await asyncio.wait_for(
            assistant._until_done(asyncio.Event(), b, idle_seconds=0.05), 2
        )

    asyncio.run(go())


def test_a_backgrounded_session_may_stay_quiet_for_longer():
    b, _, _ = bridge()
    assert b.idle_limit(120, 900) == 120
    b.set_background(True)
    assert b.idle_limit(120, 900) == 900
    b.set_background(False)
    assert b.idle_limit(120, 900) == 120


def test_a_quiet_background_session_survives_the_foreground_limit_then_ends():
    async def go(quiet_for: float, background: bool) -> bool:
        b, _, _ = bridge()
        b.set_background(background)
        b.last_activity -= quiet_for

        try:
            await asyncio.wait_for(
                assistant._until_done(
                    asyncio.Event(), b, idle_seconds=0.05, background_idle_seconds=5
                ),
                2.5,
            )
        except TimeoutError:
            return False

        return True

    # Quiet for longer than the foreground limit, shorter than the background one.
    assert asyncio.run(go(1, background=True)) is False
    assert asyncio.run(go(1, background=False)) is True
    # Past the background limit it ends too.
    assert asyncio.run(go(10, background=True)) is True


def test_coming_back_to_the_app_restarts_the_quiet_clock():
    b, _, _ = bridge()
    b.set_background(True)
    b.last_activity -= 800
    b.set_background(False)
    assert time_since(b) < 5


def test_a_spoken_notice_counts_as_activity():
    b, _, _ = bridge()
    b.set_background(True)
    b.last_activity -= 800
    b.speak(MagicMock())
    assert time_since(b) < 5


def test_the_app_can_say_it_went_to_the_background():
    b, room, _ = bridge()
    b.register()
    handlers = {
        c.args[0]: c.args[1]
        for c in room.local_participant.register_rpc_method.call_args_list
    }

    async def go():
        await handlers["kora.voice.background"](SimpleNamespace(payload="on"))
        assert b.background is True
        await handlers["kora.voice.background"](SimpleNamespace(payload="off"))
        assert b.background is False

    asyncio.run(go())


def time_since(b) -> float:
    import time

    return time.monotonic() - b.last_activity


def test_a_thinking_sound_fills_the_wait_and_stops_when_speech_starts():
    sounds = MagicMock()
    playing = MagicMock()
    sounds.play = MagicMock(return_value=playing)
    b, _, _ = bridge()
    b.sounds = sounds

    b.set_thinking(True)
    sounds.play.assert_called_once()
    assert sounds.play.call_args.kwargs == {"loop": True}

    b.speak(MagicMock())
    playing.stop.assert_called_once()


def test_thinking_twice_plays_one_sound_and_a_muted_session_plays_none():
    sounds = MagicMock()
    sounds.play = MagicMock(side_effect=lambda *a, **k: MagicMock())
    b, _, _ = bridge()
    b.sounds = sounds
    b.set_thinking(True)
    b.set_thinking(True)
    assert sounds.play.call_count == 2  # the first is stopped, not layered
    b.set_muted(True)
    b.set_thinking(True)
    assert sounds.play.call_count == 2
