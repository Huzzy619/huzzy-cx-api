import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from livekit import rtc

from voice_worker.jobs.people import hold


class FakeRoom:
    name = "call-1"

    def __init__(self):
        self.handlers = {}

    def on(self, event, handler):
        self.handlers[event] = handler


def _ctx():
    ctx = MagicMock()
    ctx.connect = AsyncMock()
    ctx.room = FakeRoom()

    return ctx


def test_only_hold_metadata_is_a_hold_job():
    assert hold.is_hold_job({"mode": "hold"})
    assert not hold.is_hold_job({})
    assert not hold.is_hold_job({"mode": "voice"})


def test_plays_hold_music_until_the_customer_leaves():
    ctx = _ctx()
    player = MagicMock(start=AsyncMock(), aclose=AsyncMock())

    async def scenario():
        with patch.object(hold, "BackgroundAudioPlayer", return_value=player) as build:
            task = asyncio.create_task(hold.run_hold_job(ctx, max_seconds=5))
            await asyncio.sleep(0.01)
            clip = build.call_args.kwargs["ambient_sound"][0]
            assert clip == hold.BuiltinAudioClip.HOLD_MUSIC
            # A desk agent leaving is not the customer leaving.
            ctx.room.handlers["participant_disconnected"](
                MagicMock(kind=rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD)
            )
            await asyncio.sleep(0.01)
            assert not task.done()
            ctx.room.handlers["participant_disconnected"](
                MagicMock(kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP)
            )
            await task

    asyncio.run(scenario())
    player.start.assert_awaited_once()
    player.aclose.assert_awaited_once()
    ctx.shutdown.assert_called_once()


def test_leaves_after_the_limit():
    ctx = _ctx()
    player = MagicMock(start=AsyncMock(), aclose=AsyncMock())
    with patch.object(hold, "BackgroundAudioPlayer", return_value=player):
        asyncio.run(hold.run_hold_job(ctx, max_seconds=0.01))

    ctx.shutdown.assert_called_once()
