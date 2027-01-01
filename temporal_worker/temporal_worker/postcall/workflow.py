"""PostCallEnrichmentWorkflow. No I/O, clocks, or randomness in this module."""

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from temporal_worker.common.payloads import PostCallPayload
    from temporal_worker.postcall.activities import (
        ensure_transcript_redacted,
        extract_core_wrapup,
        extract_deep,
        finalize_postcall,
        grade_qa,
        index_interaction,
        push_summary_ready,
    )

_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=1))
_ONCE = RetryPolicy(maximum_attempts=1)
_TIMEOUT = timedelta(seconds=30)


@workflow.defn
class PostCallEnrichmentWorkflow:
    def __init__(self) -> None:
        self.stage = "started"
        self.signals: list[str] = []

    async def _run(self, activity, payload: PostCallPayload, *, retry_policy=_RETRY):
        return await workflow.execute_activity(
            activity,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=retry_policy,
        )

    @workflow.run
    async def run(
        self, interaction_id: str, correlation_id: str, organisation_id: str
    ) -> dict:
        payload: PostCallPayload = {
            "interaction_id": interaction_id,
            "correlation_id": correlation_id,
            "organisation_id": organisation_id,
        }

        self.stage = "redact"
        await self._run(ensure_transcript_redacted, payload)
        self.stage = "core"
        await self._run(extract_core_wrapup, payload)
        self.stage = "summary_ready"
        await self._run(push_summary_ready, payload, retry_policy=_ONCE)
        self.stage = "deep_and_qa"
        await asyncio.gather(
            self._run(extract_deep, payload),
            self._run(grade_qa, payload),
        )
        self.stage = "final"
        result = await self._run(finalize_postcall, payload, retry_policy=_ONCE)

        # Added in AK05: histories recorded before it replay without it.
        if workflow.patched("ask-kora-index"):
            self.stage = "index"
            try:
                await self._run(index_interaction, payload)
            except ActivityError:
                # Search is not worth failing the call's enrichment over;
                # the sweep indexes it on its next run.
                workflow.logger.warning("indexing failed; the sweep will retry")

        self.stage = "completed"
        return result

    @workflow.query(name="status")
    def status(self) -> str:
        return self.stage

    # Deprecated compatibility stubs: the operator bridge no longer accepts these
    # for postcall, but handlers stay so open histories that recorded them replay.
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
