"""One Ask Kora run, from first event to the run record (ASK-AGUI-43).

The run is a task of its own that writes AG-UI events to a queue; the HTTP
response only reads the queue. When the client disconnects, Django cancels
the response, but the task finishes and its answer lands in the checkpoint,
so the client can reload it. A stop is different: it is an explicit request
(``POST …/threads/{id}/stop``) that sets a flag in the shared cache, and a
watcher cancels the run within a quarter of a second, in whichever API
process holds it.

When the run ends, however it ends, the task writes the ``AssistantRun``
(tokens, credits, latency, status), the billing usage row, and the message
projection, then frees the thread for its next run.
"""

import asyncio
import contextlib
import contextvars
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    EventType,
    RunAgentInput,
    RunErrorEvent,
)
from asgiref.sync import ThreadSensitiveContext
from django.utils import timezone
from langchain_core.callbacks import get_usage_metadata_callback

from apps.ai_core.chat import LlmUnavailable
from apps.ai_core.usage import record as record_ai_usage
from apps.assistant.models import AssistantRun, AssistantThread
from apps.assistant.run_context import NOTICE_EVENT, RunContext, set_current_run
from apps.assistant.services.runs import limits, metering
from apps.assistant.services.runs.projection import project_thread
from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

# A run that takes longer than this is stopped (ASK-QA-41 allows 60 s of
# reads; the rest is model time).
RUN_TIMEOUT_SECONDS = 120
STOP_POLL_SECONDS = 0.25
INTERRUPT_EVENT = "on_interrupt"

# Running tasks, so they are not garbage-collected mid-run, and so the view
# can count them against ASSISTANT_MAX_CONCURRENT_RUNS.
active_runs: set[asyncio.Task] = set()


@dataclass
class Run:
    """What a run needs: its input, a clone of the agent, and its records."""

    run_input: RunAgentInput
    agent: Any
    thread: AssistantThread
    record: AssistantRun
    context: RunContext


def _error_event(code: str, message: str) -> RunErrorEvent:
    return RunErrorEvent(type=EventType.RUN_ERROR, code=code, message=message)


def notice_event(kind: str, message: str) -> CustomEvent:
    """A notice for the client to show as a banner (degraded, limits)."""

    return CustomEvent(
        type=EventType.CUSTOM,
        name=NOTICE_EVENT,
        value={"kind": kind, "message": message},
    )


def _failure(error: BaseException) -> tuple[str, str]:
    """Map an exception (or what caused it) to an error code and message."""

    seen: BaseException | None = error
    while seen is not None:
        if isinstance(seen, LlmUnavailable):
            return (
                "ASSISTANT_MODEL_UNAVAILABLE",
                "Ask Kora isn't set up yet: no AI model is configured.",
            )

        if isinstance(seen, TimeoutError):
            return ("ASSISTANT_TIMEOUT", "Ask Kora took too long to answer.")

        seen = seen.__cause__ or seen.__context__

    return ("ASSISTANT_RUN_FAILED", "Ask Kora could not finish this answer.")


async def _watch_for_stop(
    thread_id: str, task: asyncio.Task, stopped: asyncio.Event
) -> None:
    while not task.done():
        if await limits.stop_requested(thread_id):
            stopped.set()
            task.cancel()
            return
        await asyncio.sleep(STOP_POLL_SECONDS)


def start_run(run: Run) -> asyncio.Queue:
    """Start ``run`` in its own task and return the queue of its events.

    ``None`` on the queue marks the end of the run.
    """

    queue: asyncio.Queue = asyncio.Queue()
    # A fresh context, not the request's: the request's thread-sensitive
    # executor (kept in a context variable) quits when the response ends, and
    # every ORM call after that would fail.
    task = asyncio.create_task(_detached(run, queue), context=contextvars.Context())
    active_runs.add(task)
    task.add_done_callback(active_runs.discard)

    return queue


async def _detached(run: Run, queue: asyncio.Queue) -> None:
    """Run with a thread-sensitive executor of its own for the ORM."""

    async with ThreadSensitiveContext():
        await _run(run, queue)


async def _run(run: Run, queue: asyncio.Queue) -> None:
    set_current_run(run.context)
    record = run.record
    started = time.monotonic()
    thread_id = str(run.thread.id)
    await limits.clear_stop(thread_id)

    async def stream() -> None:
        async for event in run.agent.run(run.run_input):
            if event.type == EventType.RUN_ERROR:
                # The adapter caught an exception and would send its raw text.
                raise run.context.failure or RuntimeError(event.message)

            queue.put_nowait(event)
            _observe(event, run, started, queue)

    with get_usage_metadata_callback() as usage:
        stopped = asyncio.Event()
        streaming = asyncio.create_task(stream())
        watcher = asyncio.create_task(_watch_for_stop(thread_id, streaming, stopped))

        try:
            async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
                await streaming
            if record.status == AssistantRun.Status.RUNNING:
                record.status = AssistantRun.Status.COMPLETED
        except asyncio.CancelledError:
            if not stopped.is_set():
                raise  # the server is shutting down, not a stop

            record.status = AssistantRun.Status.STOPPED
            record.error_code = "ASSISTANT_STOPPED"
        except Exception as error:
            code, message = _failure(error)
            logger.exception(
                "Ask Kora run failed", extra={"assistant_thread": thread_id}
            )
            record.status = AssistantRun.Status.FAILED
            record.error_code = code
            queue.put_nowait(_error_event(code, message))
        finally:
            watcher.cancel()
            # A shared picture is for this run only.
            run.context.frames = []

            try:
                await _finish(run, usage.usage_metadata, started)
            except Exception:
                logger.exception("Ask Kora could not record a run")

            queue.put_nowait(None)


def _observe(event: BaseEvent, run: Run, started: float, queue: asyncio.Queue) -> None:
    """Note what the run record needs as events go by."""

    record = run.record

    if event.type == EventType.RUN_STARTED and run.context.frames_note:
        queue.put_nowait(notice_event("frames", run.context.frames_note))

    if event.type == EventType.RUN_STARTED and run.context.degraded:
        queue.put_nowait(
            notice_event(
                "degraded",
                "Your organisation has used today's Ask Kora allowance, so "
                "answers are short until tomorrow.",
            )
        )
    elif event.type == EventType.TEXT_MESSAGE_CONTENT and record.first_token_ms is None:
        record.first_token_ms = int((time.monotonic() - started) * 1000)
    elif (
        event.type == EventType.CUSTOM and getattr(event, "name", "") == INTERRUPT_EVENT
    ):
        record.status = AssistantRun.Status.INTERRUPTED


async def _finish(run: Run, usage: dict[str, Any], started: float) -> None:
    record = run.record
    record.input_tokens = sum(item.get("input_tokens", 0) for item in usage.values())
    record.output_tokens = sum(item.get("output_tokens", 0) for item in usage.values())
    record.credits = metering.credits_for(record.input_tokens + record.output_tokens)
    record.models_used = sorted(run.context.models_used | set(usage))
    record.prompt_hash = run.context.prompt_hash
    record.tool_calls = run.context.tool_calls
    record.ungrounded = run.context.ungrounded
    record.duration_ms = int((time.monotonic() - started) * 1000)
    record.finished_at = timezone.now()

    try:
        await record.asave()
        await metering.record_run_usage(record)
        await record_ai_usage("ask_kora", usage, organisation_id=record.organisation_id)
        state = await run.agent.graph.aget_state(
            {"configurable": {"thread_id": str(run.thread.id)}}
        )
        await project_thread(run.thread, state.values)
    finally:
        await limits.release_thread_run(str(run.thread.id), str(record.id))
        # This task is not a request, so Django won't hand its connection
        # back to the pool by itself.
        with contextlib.suppress(Exception):
            await release_db_connection()


async def stream_events(queue: asyncio.Queue, encode) -> AsyncIterator[bytes]:
    """Encode the run's events for the response until the run ends."""

    while (event := await queue.get()) is not None:
        yield encode(event).encode()
