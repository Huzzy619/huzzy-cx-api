import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from livekit import rtc
from livekit.agents import stt

from voice_worker.jobs.people import transcribe


def person(identity, kind=rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD):
    return SimpleNamespace(identity=identity, kind=kind)


def test_only_transcribe_metadata_is_a_transcribe_job():
    assert transcribe.is_transcribe_job({"mode": "transcribe"})
    assert not transcribe.is_transcribe_job({"mode": "hold"})


def test_transcribes_the_customer_and_agent_only():
    assert transcribe.should_transcribe(
        person("sip-caller", rtc.ParticipantKind.PARTICIPANT_KIND_SIP)
    )
    assert transcribe.should_transcribe(person("softphone-a1"))
    assert not transcribe.should_transcribe(person("supervisor-u1"))
    assert not transcribe.should_transcribe(
        person("kora-ai", rtc.ParticipantKind.PARTICIPANT_KIND_AGENT)
    )


def test_segments_use_livekit_transcription_attributes():
    assert transcribe.transcript_attributes(
        track_sid="TR_1", segment_id="s1", final=True
    ) == {
        "lk.transcribed_track_id": "TR_1",
        "lk.segment_id": "s1",
        "lk.transcription_final": "true",
    }


def test_a_segment_is_sent_as_the_speaker():
    writer = MagicMock(write=AsyncMock(), aclose=AsyncMock())
    room = MagicMock()
    room.local_participant.stream_text = AsyncMock(return_value=writer)

    asyncio.run(
        transcribe.publish_segment(
            room,
            person("softphone-a1"),
            track_sid="TR_1",
            segment_id="s1",
            text="Hello",
            final=False,
        )
    )

    kwargs = room.local_participant.stream_text.call_args.kwargs
    assert kwargs["topic"] == "lk.transcription"
    assert kwargs["sender_identity"] == "softphone-a1"
    assert kwargs["attributes"]["lk.transcription_final"] == "false"
    writer.write.assert_awaited_once_with("Hello")


def test_final_text_starts_a_new_segment(monkeypatch):
    events = [
        stt.SpeechEvent(
            type=stt.SpeechEventType.INTERIM_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="en", text="Hel")],
        ),
        stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="en", text="Hello")],
        ),
        stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language="en", text="Bye")],
        ),
    ]

    class Recogniser:
        def push_frame(self, _frame):
            pass

        def __aiter__(self):
            return self._events()

        async def _events(self):
            for event in events:
                yield event

        async def aclose(self):
            pass

    class Audio:
        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(10)

        async def aclose(self):
            pass

    monkeypatch.setattr(transcribe.rtc, "AudioStream", lambda _track: Audio())
    sent = []

    async def capture(_room, _speaker, **kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(transcribe, "publish_segment", capture)
    engine = MagicMock(stream=lambda: Recogniser())

    asyncio.run(
        transcribe.transcribe_track(
            MagicMock(), engine, SimpleNamespace(sid="TR_1"), person("softphone-a1")
        )
    )

    assert [(s["text"], s["final"]) for s in sent] == [
        ("Hel", False),
        ("Hello", True),
        ("Bye", True),
    ]

    assert sent[0]["segment_id"] == sent[1]["segment_id"] != sent[2]["segment_id"]
