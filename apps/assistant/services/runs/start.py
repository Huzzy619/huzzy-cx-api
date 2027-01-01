"""Start one Ask Kora run for an authenticated user (ASK-AGUI-04, ASK-QA-40).

In order: the thread's owner, message rate limits, this process's run limit,
one run per thread, then the run record and the detached run itself
(``apps.assistant.services.runs.run``).
"""

import asyncio
import logging
import uuid
from typing import Any

from ag_ui.core import RunAgentInput
from django.conf import settings

from apps.assistant import frames as shared_frames
from apps.assistant.exceptions import ThreadBusyError
from apps.assistant.models import AssistantThread
from apps.assistant.repositories.assistant import (
    assistant_run_repository,
    assistant_thread_repository,
)
from apps.assistant.run_context import RunContext
from apps.assistant.services.runs import limits, metering
from apps.common.base_service import BaseService
from apps.common.exceptions import PermissionDeniedError, RateLimitedError
from apps.common.security import SecurityContext
from apps.organisations.repositories.organisation import organisation_repository

logger = logging.getLogger(__name__)

# Seconds a client should wait when this process is at its run limit.
BUSY_RETRY_AFTER = 5


def sends_new_message(run_input: RunAgentInput) -> bool:
    """True when the run carries a new user message, not a resume or the
    result of a frontend tool."""

    forwarded = run_input.forwarded_props or {}
    if isinstance(forwarded, dict) and (forwarded.get("command") or {}).get("resume"):
        return False

    return bool(run_input.messages) and run_input.messages[-1].role == "user"


class StartRunService(BaseService):
    """Returns the queue of the run's AG-UI events (``None`` ends it)."""

    def __init__(
        self,
        *,
        principal: SecurityContext,
        run_input: RunAgentInput,
        thread_id: uuid.UUID,
    ):
        self.principal = principal
        self.run_input = run_input
        self.thread_id = thread_id

    async def process(self, *args: Any, **kwargs: Any) -> asyncio.Queue:
        thread = await self._own_thread()

        if sends_new_message(self.run_input):
            hit = await limits.count_message(
                str(self.principal.user_id), self.principal.organisation_id
            )
            if hit is not None:
                raise RateLimitedError(hit.detail, retry_after=hit.retry_after)

        # Imported here: the agent loads LangChain, which the API must not load
        # at startup (apps/common/tests/test_startup_imports.py).
        from apps.assistant.agent import get_agent
        from apps.assistant.services.runs.run import Run, active_runs, start_run

        if len(active_runs) >= settings.ASSISTANT_MAX_CONCURRENT_RUNS:
            raise RateLimitedError(
                "Ask Kora is busy. Try again in a moment.",
                retry_after=BUSY_RETRY_AFTER,
            )

        run_id = uuid.uuid4()
        if not await limits.claim_thread_run(str(thread.id), str(run_id)):
            raise ThreadBusyError("Ask Kora is still answering in this conversation.")

        try:
            context = await self._run_context(thread)
            taken = await self._take_frames(context)

            record = await assistant_run_repository.acreate(
                id=run_id,
                organisation_id=self.principal.organisation_id,
                user_id=self.principal.user_id,
                thread=thread,
                degraded=context.degraded,
            )
        except Exception:
            await limits.release_thread_run(str(thread.id), str(run_id))
            raise

        agent = (await get_agent()).clone()
        return start_run(
            Run(
                run_input=taken.run_input,
                agent=agent,
                thread=thread,
                record=record,
                context=context,
            )
        )

    async def _take_frames(self, context: RunContext) -> shared_frames.Taken:
        """Lift shared pictures out of the run input (AK19). They stay on the
        run's context; the graph and the checkpoint only see a marker."""

        from apps.assistant.services.changes.writes import settings_for

        allowed = (await settings_for(self.principal.organisation_id))["allow_sharing"]
        taken = shared_frames.take_frames(
            self.run_input,
            new_message=sends_new_message(self.run_input),
            allowed=allowed,
        )

        context.frames = taken.frames
        context.frames_note = taken.note

        if taken.frames:
            # Count and size only, never the picture (ASK-VOICE, AK19 §10).
            logger.info(
                "Ask Kora frames shared",
                extra={
                    "assistant_frames": len(taken.frames),
                    "assistant_frame_bytes": sum(f.size for f in taken.frames),
                },
            )

        return taken

    async def _own_thread(self) -> AssistantThread:
        thread = await assistant_thread_repository.get_or_create_by_id(
            thread_id=self.thread_id,
            organisation_id=self.principal.organisation_id,
            user_id=self.principal.user_id,
        )

        mine = str(thread.organisation_id) == str(
            self.principal.organisation_id
        ) and str(thread.user_id) == str(self.principal.user_id)
        if not mine:
            raise PermissionDeniedError("This conversation belongs to someone else.")

        return thread

    async def _run_context(self, thread: AssistantThread) -> RunContext:
        from apps.assistant.services.changes.writes import writes_allowed

        organisation = await organisation_repository.aget(
            id=self.principal.organisation_id
        )
        return RunContext(
            principal=self.principal,
            organisation_name=organisation.name,
            timezone=organisation.timezone,
            degraded=await metering.over_daily_cap(self.principal.organisation_id),
            thread_id=str(thread.id),
            writes_allowed=await writes_allowed(self.principal),
        )
