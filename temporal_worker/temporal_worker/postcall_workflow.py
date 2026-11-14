"""PostCallEnrichmentWorkflow. No I/O, clocks, or randomness in this module."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from temporal_worker.postcall_activities import (
        ensure_transcript_redacted,
        extract_core_wrapup,
        extract_deep,
        finalize_postcall,
        grade_qa,
        push_summary_ready,
    )

_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=1))
_TIMEOUT = timedelta(seconds=30)


@workflow.defn
class PostCallEnrichmentWorkflow:
    def __init__(self) -> None:
        self.stage = "started"
        self.signals: list[str] = []

    @workflow.run
    async def run(
        self, interaction_id: str, correlation_id: str, organisation_id: str
    ) -> dict:
        payload = {
            "interaction_id": interaction_id,
            "correlation_id": correlation_id,
            "organisation_id": organisation_id,
        }
        self.stage = "redact"
        await workflow.execute_activity(
            ensure_transcript_redacted,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )
        self.stage = "core"
        await workflow.execute_activity(
            extract_core_wrapup,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )
        self.stage = "summary_ready"
        await workflow.execute_activity(
            push_summary_ready,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )
        self.stage = "stage2"
        await asyncio.gather(
            workflow.execute_activity(
                extract_deep,
                payload,
                start_to_close_timeout=_TIMEOUT,
                retry_policy=_RETRY,
            ),
            workflow.execute_activity(
                grade_qa,
                payload,
                start_to_close_timeout=_TIMEOUT,
                retry_policy=_RETRY,
            ),
        )
        self.stage = "final"
        result = await workflow.execute_activity(
            finalize_postcall,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )
        self.stage = "completed"
        return result

    @workflow.query(name="status")
    def status(self) -> str:
        return self.stage

    @workflow.signal(name="approval.granted")
    async def approval_granted(self, payload: dict | None = None) -> None:
        self.signals.append("approval.granted")

    @workflow.signal(name="dial.disposed")
    async def dial_disposed(self, payload: dict | None = None) -> None:
        self.signals.append("dial.disposed")

    @workflow.signal(name="message.received")
    async def message_received(self, payload: dict | None = None) -> None:
        self.signals.append("message.received")

    @workflow.update(name="note")
    async def note(self, text: str) -> str:
        return text
