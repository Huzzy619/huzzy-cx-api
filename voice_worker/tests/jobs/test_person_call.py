"""The worker on a call between people: dial, listen, report, hang up."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit import api

from voice_worker.jobs.people import person_call

CALLER = "softphone-u1"


class Room:
    name = "out-direct-1"

    def __init__(self):
        self.remote_participants = {}
        self._handlers = {}

    def on(self, event, handler):
        self._handlers.setdefault(event, []).append(handler)

    def emit(self, event, *args):
        for handler in self._handlers.get(event, []):
            handler(*args)

    def join(self, identity):
        self.remote_participants[identity] = SimpleNamespace(identity=identity)
        self.emit("participant_connected", None)

    def leave(self, identity):
        self.remote_participants.pop(identity, None)
        self.emit("participant_disconnected", None)


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch):
    monkeypatch.setattr(person_call, "CALLER_JOIN_SECONDS", 0.05)
    monkeypatch.setattr(person_call, "CALLER_RETURN_SECONDS", 0.05)


def call(dial_phone, *, caller_joins=True, dial=True):
    """Run one call and return what the platform was told, in order."""

    room = Room()

    if caller_joins:
        room.join(CALLER)

    told = []
    client = SimpleNamespace(
        use_session=AsyncMock(),
        aclose=AsyncMock(),
        report_call_outcome=AsyncMock(
            side_effect=lambda **kw: told.append(kw["outcome"])
        ),
        record_event=AsyncMock(side_effect=lambda **kw: told.append(kw["event_type"])),
    )

    async def delete_room():
        told.append("room closed")
        room.emit("disconnected")

    async def create_sip_participant(_request, timeout):
        await dial_phone(room)

    ctx = SimpleNamespace(
        room=room,
        connect=AsyncMock(),
        delete_room=delete_room,
        shutdown=MagicMock(),
        api=SimpleNamespace(
            sip=SimpleNamespace(create_sip_participant=create_sip_participant)
        ),
    )

    metadata = {
        "mode": "person_call",
        "voice_session_id": "s1",
        "organisation_id": "o1",
        "room_name": room.name,
    }

    if dial:
        metadata["dial"] = {
            "caller_identity": CALLER,
            "phone_number": "+2348030000000",
            "trunk_id": "ST_1",
        }
    else:
        asyncio.run(_handed_off(ctx, room, client, metadata))
        return told

    asyncio.run(
        asyncio.wait_for(
            person_call.run_person_call(ctx, metadata, client=client, engine=object()),
            timeout=5,
        )
    )

    return told


async def _handed_off(ctx, room, client, metadata):
    asyncio.get_running_loop().call_later(0.05, room.emit, "disconnected")
    await person_call.run_person_call(ctx, metadata, client=client, engine=object())


def leaving(who, after=0.02):
    async def answer(room):
        room.join("callee")
        asyncio.get_running_loop().call_later(after, room.leave, who)

    return answer


@pytest.mark.parametrize("who", ["callee", CALLER])
def test_the_call_ends_when_either_side_leaves(who):
    assert call(leaving(who)) == [
        "answered",
        "ended",
        "room closed",
        person_call.REPORT_EVENT,
    ]


def test_reloading_the_page_does_not_hang_up():
    async def answer(room):
        loop = asyncio.get_running_loop()
        room.join("callee")
        loop.call_later(0.01, room.leave, CALLER)
        loop.call_later(0.03, room.join, CALLER)
        loop.call_later(0.2, lambda: seen.append(CALLER in room.remote_participants))
        loop.call_later(0.2, room.leave, "callee")

    seen = []
    assert call(answer)[:2] == ["answered", "ended"]
    assert seen == [True]


@pytest.mark.parametrize(
    ("sip_code", "outcome"), [("486", "busy"), ("480", "no_answer")]
)
def test_an_unanswered_call_says_why(monkeypatch, sip_code, outcome):
    async def refuse(_room):
        raise SipRefused(sip_code)

    class SipRefused(Exception):
        def __init__(self, code):
            self.sip_status_code = code

    monkeypatch.setattr(api, "SipCallError", SipRefused)

    assert call(refuse) == [outcome, "room closed", person_call.REPORT_EVENT]


def test_nobody_is_rung_when_the_caller_never_joins():
    async def dial(_room):
        raise AssertionError("rang the customer")

    assert call(dial, caller_joins=False)[0] == "cancelled"


def test_leaving_while_it_rings_cancels():
    async def ring(room):
        room.leave(CALLER)
        await asyncio.sleep(10)

    assert call(ring)[0] == "cancelled"


def test_a_handed_over_call_is_only_written_down():
    assert call(None, dial=False) == [person_call.REPORT_EVENT]


def test_the_caller_is_released_when_the_worker_cannot_start():
    closed = AsyncMock()
    client = SimpleNamespace(use_session=AsyncMock(side_effect=RuntimeError("500")))
    ctx = SimpleNamespace(room=Room(), delete_room=closed)

    metadata = {
        "voice_session_id": "s1",
        "organisation_id": "o1",
        "room_name": "r1",
        "dial": {"caller_identity": CALLER},
    }

    with pytest.raises(RuntimeError):
        asyncio.run(person_call.run_person_call(ctx, metadata, client=client))

    closed.assert_awaited_once()


def test_speakers_are_told_apart():
    transcript = person_call.Transcript()
    transcript.add(SimpleNamespace(identity=CALLER), "Hello", 1.0)
    transcript.add(SimpleNamespace(identity="callee"), "Hi", 2.0)

    assert [turn["role"] for turn in transcript.turns] == ["agent", "user"]
