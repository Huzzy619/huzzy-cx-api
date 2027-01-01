"""Periodic voice housekeeping."""

from asgiref.sync import async_to_sync

from apps.common.tasks import shared_task


@shared_task(name="workers.voice_tasks.fail_stale_voice_sessions")
def fail_stale_voice_sessions() -> int:
    from apps.telephony.services.direct_calls.calls import close_stuck_calls
    from apps.voice_agents.services.sessions.stale import fail_stale_sessions

    return async_to_sync(close_stuck_calls)() + async_to_sync(fail_stale_sessions)()
