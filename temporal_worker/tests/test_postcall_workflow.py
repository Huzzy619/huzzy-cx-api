"""Stage 2 can fail once. Stage 1 is not run again."""

import asyncio

from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from temporal_worker.postcall.activities import (
    ensure_transcript_redacted,
    extract_core_wrapup,
    extract_deep,
    finalize_postcall,
    grade_qa,
    index_interaction,
    push_summary_ready,
)
from temporal_worker.postcall.workflow import PostCallEnrichmentWorkflow


def test_stage2_failure_does_not_repeat_stage1(monkeypatch):
    counts: dict[str, int] = {}

    async def _post(path: str, body: dict) -> dict:
        counts[path] = counts.get(path, 0) + 1
        if path.endswith("/qa") and counts[path] == 1:
            raise RuntimeError("qa failed")

        return {"ok": True}

    monkeypatch.setattr("temporal_worker.postcall.activities.activity_post", _post)
    asyncio.run(_run())
    assert counts["/internal/postcall/extract"] == 1
    assert counts["/internal/postcall/redact"] == 1
    assert counts["/internal/postcall/qa"] == 2
    assert counts["/internal/postcall/finalize"] == 1
    # Ask Kora search indexes the call once it is enriched.
    assert counts["/internal/assistant/index"] == 1


def test_indexing_failure_does_not_fail_the_enrichment(monkeypatch):
    calls: list[str] = []

    async def _post(path: str, body: dict) -> dict:
        calls.append(path)

        if path.endswith("/index"):
            raise RuntimeError("vector store down")

        return {"ok": True}

    monkeypatch.setattr("temporal_worker.postcall.activities.activity_post", _post)
    result = asyncio.run(_run())
    assert result == {"ok": True}
    assert calls.index("/internal/postcall/finalize") < calls.index(
        "/internal/assistant/index"
    )


async def _run() -> dict:
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue="kora.ai",
            workflows=[PostCallEnrichmentWorkflow],
            activities=[
                ensure_transcript_redacted,
                extract_core_wrapup,
                push_summary_ready,
                extract_deep,
                grade_qa,
                finalize_postcall,
                index_interaction,
            ],
        ),
    ):
        return await env.client.execute_workflow(
            PostCallEnrichmentWorkflow.run,
            args=["interaction-1", "corr-1", "org-1"],
            id="postcall:interaction-1",
            task_queue="kora.ai",
        )
