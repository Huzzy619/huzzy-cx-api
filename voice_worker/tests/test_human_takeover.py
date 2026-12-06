"""When a person joins, the assistant leaves and stops acting on the call."""

import asyncio
from unittest.mock import MagicMock

import pytest

from voice_worker.call.takeover import leave_when_a_person_joins


class _Room:
    def __init__(self, *present: str) -> None:
        self.remote_participants = {name: _participant(name) for name in present}
        self.handlers: dict = {}

    def on(self, event, handler):
        self.handlers[event] = handler

    def join(self, identity: str) -> None:
        self.handlers["participant_connected"](_participant(identity))


def _participant(identity: str):
    return MagicMock(identity=identity)


def _job(room):
    job = MagicMock()
    job.room = room
    return job


async def test_desk_agent_joining_makes_the_assistant_leave():
    room = _Room("caller")
    job = _job(room)
    cleanups = MagicMock()
    leave_when_a_person_joins(job, on_takeover=cleanups)

    room.join("softphone-1234")

    cleanups.assert_called_once()
    job.shutdown.assert_called_once()
    job.delete_room.assert_not_called()  # the people stay connected


@pytest.mark.parametrize("identity", ["caller", "supervisor-1", "sip_+234", "EG_x"])
async def test_other_participants_change_nothing(identity):
    room = _Room()
    job = _job(room)
    leave_when_a_person_joins(job, on_takeover=MagicMock())
    room.join(identity)
    job.shutdown.assert_not_called()


async def test_agent_already_in_the_room_counts_and_only_once():
    room = _Room("softphone-1234")
    job = _job(room)
    cleanups = MagicMock()
    leave_when_a_person_joins(job, on_takeover=cleanups)
    room.join("softphone-5678")
    await asyncio.sleep(0)
    cleanups.assert_called_once()
    job.shutdown.assert_called_once()


async def test_supervisor_take_over_attribute_makes_the_assistant_leave():
    room = _Room("caller")
    job = _job(room)
    cleanups = MagicMock()
    leave_when_a_person_joins(job, on_takeover=cleanups)

    whisper = MagicMock(
        identity="supervisor-1", attributes={"kora.intervention": "whisper"}
    )
    room.handlers["participant_attributes_changed"]({}, whisper)
    job.shutdown.assert_not_called()

    takeover = MagicMock(
        identity="supervisor-1", attributes={"kora.intervention": "takeover"}
    )
    room.handlers["participant_attributes_changed"]({}, takeover)
    cleanups.assert_called_once()
    job.shutdown.assert_called_once()
