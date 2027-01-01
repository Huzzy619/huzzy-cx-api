"""Check on a silent caller, and hang up if the agent is set to.

LiveKit marks the user "away" after ``user_away_timeout`` of silence from both
sides; what happens next is the application's job.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from voice_worker.config.schemas import AgentConfig

logger = logging.getLogger(__name__)

# Without a hang-up limit, stop nagging after this many reminders.
_REMINDERS_WITHOUT_LIMIT = 2


class SilenceMonitor:
    def __init__(
        self,
        *,
        interval: float | None,
        end_after: float | None,
        remind: Callable[[], Awaitable[object]],
        hang_up: Callable[[], Awaitable[object]],
        is_paused: Callable[[], bool],
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._interval = interval
        self._end_after = end_after
        self._remind = remind
        self._hang_up = hang_up
        self._is_paused = is_paused
        self._sleep = sleep
        self._task: asyncio.Task[None] | None = None

    def on_user_state(self, state: str) -> None:
        self.cancel()
        if state == "away":
            self._task = asyncio.create_task(self._follow_up())

    def cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    async def wait(self) -> None:
        if self._task is None:
            return
        try:
            await self._task
        except asyncio.CancelledError:
            pass

    async def _follow_up(self) -> None:
        """Remind a silent caller, then hang up at the limit.

        With no hang-up limit the reminders stop after a few, so a forgotten call is
        not talked to for ever. The caller speaking cancels this task.
        """

        # "away" fires after the first interval of silence, or after the whole
        # limit when the agent sends no reminders.
        silent = self._interval or self._end_after or 0
        reminders = 0

        try:
            while not self._is_paused():
                if self._end_after is not None and silent >= self._end_after:
                    await self._hang_up()
                    return

                if not self._interval:
                    return
                if self._end_after is None and reminders >= _REMINDERS_WITHOUT_LIMIT:
                    return

                await self._remind()
                reminders += 1
                await self._sleep(self._interval)
                silent += self._interval
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Silence follow-up failed")


def silence_settings(config: AgentConfig) -> tuple[float | None, float | None]:
    """``(reminder interval, hang-up limit)`` in seconds."""

    speech, call = config.speech_config, config.call_config
    interval = float(speech.silence_reminder_interval) if speech else None
    limit = call.end_call_after_silence if call else None

    return interval, float(limit) if limit is not None else None


def build_silence_monitor(
    config: AgentConfig,
    remind: Callable[[], Awaitable[object]],
    hang_up: Callable[[], Awaitable[object]],
    is_paused: Callable[[], bool],
) -> SilenceMonitor | None:
    interval, limit = silence_settings(config)
    if interval is None and limit is None:
        return None

    return SilenceMonitor(
        interval=interval,
        end_after=limit,
        remind=remind,
        hang_up=hang_up,
        is_paused=is_paused,
    )
