"""A step's record says what really happened: failed, waiting or done."""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from django.test import override_settings

from apps.actions.models import ActionRequest
from apps.actions.services.decisions import approve_action
from apps.integrations.services.tools.execute import ExecuteResult
from apps.interactions.models import InteractionAssignment
from apps.routing.services.escalate import HandoffOutcome
from apps.workflows.models import WorkflowRun
from apps.workflows.services.execution.nodes import apply_node
from apps.workflows.services.execution.runs import create_run, run_path
from apps.workflows.services.publish import publish_definition, save_draft
from apps.workflows.tests.integration.test_s12_workflows import (
    _definition,
    _graph,
    _line,
    _node,
)
from testkit import factories

pytestmark = pytest.mark.integration


async def _run(organisation, interaction=None) -> WorkflowRun:
    definition = await _definition(organisation)
    await save_draft(
        organisation_id=organisation.id,
        definition_id=definition.id,
        document=_graph(*_line()),
    )

    await publish_definition(
        organisation_id=organisation.id, definition_id=definition.id, user_id=None
    )

    return await create_run(
        organisation_id=organisation.id,
        definition_id=definition.id,
        interaction_id=interaction.id if interaction else None,
    )


async def _apply(run, node, phase="execute", output=None):
    run = await WorkflowRun.objects.aget(pk=run.pk)
    return await apply_node(
        run_id=run.id,
        organisation_id=run.organisation_id,
        node=node,
        state=run.state_json,
        phase=phase,
        output=output,
    )


async def _step(run, node_id):
    return await run.nodes.aget(node_id=node_id)


async def test_a_step_that_fails_is_recorded_as_failed(db, organisation, interaction):
    run = await _run(organisation, interaction)
    result = await _apply(run, _node("desk", "human"))
    assert result["output"]["ok"] is False
    step = await _step(run, "desk")
    assert (step.status, step.error) == ("failed", "queue_required")


async def test_a_failed_run_keeps_the_step_error(db, organisation, interaction):
    run = await _run(organisation, interaction)
    node = _node("desk", "human")
    await _apply(run, node)
    await _apply(run, node, "finalize", {"status": "failed", "error": "no_next_step"})
    step = await _step(run, "desk")
    assert (step.status, step.error) == ("failed", "queue_required")
    assert step.output_summary["error_code"] == "queue_required"
    await run.arefresh_from_db()
    assert run.status == "failed"


async def test_a_run_that_stops_says_why_when_the_step_did_not(db, organisation):
    run = await _run(organisation)
    node = _node("pause", "timer", seconds="1")
    await _apply(run, node, "mirror", {"ok": True, "slept": 1})
    await _apply(run, node, "finalize", {"status": "failed", "error": "no_next_step"})
    step = await _step(run, "pause")
    assert (step.status, step.error) == ("failed", "no_next_step")
    assert step.output_summary["slept"] == 1


async def test_a_waiting_agent_shows_as_waiting(
    db, organisation, interaction, voice_agent_version
):
    voice_agent_version.status = "published"
    await voice_agent_version.asave()
    version = voice_agent_version
    run = await _run(organisation, interaction)
    node = _node("talk", "agent", agent_version_id=version.id, channel="voice")
    await _apply(run, node)

    async def shown():
        path = await run_path(
            organisation_id=organisation.id,
            definition_id=run.definition_id,
            run_id=run.id,
        )
        return next(step for step in path["steps"] if step["node_id"] == "talk")

    waiting = await shown()
    assert (waiting["state"], waiting["finished_at"]) == ("waiting", None)
    await _apply(run, node, "mirror", {"ok": True, "exit_reason": "handoff"})
    done = await shown()
    assert (done["state"], done["exit_reason"]) == ("succeeded", "handoff")


async def test_a_rejected_handover_is_a_failure(
    db, organisation, interaction, contact_centre
):
    run = await _run(organisation, interaction)
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )

    with patch(
        "apps.routing.services.escalate.escalate_interaction",
        AsyncMock(return_value=HandoffOutcome(status="rejected")),
    ):
        result = await _apply(run, _node("desk", "human", queue=queue.id))

    assert result["output"]["error_code"] == "handover_rejected"
    assert (await _step(run, "desk")).status == "failed"


async def test_a_handover_nobody_can_take_is_a_failure(
    db, organisation, interaction, contact_centre
):
    # The queue has nobody in it and ends the call when that happens.
    run = await _run(organisation, interaction)
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    result = await _apply(run, _node("desk", "human", queue=queue.id))
    assert result["output"]["error_code"] == "nobody_available"
    queue.overflow_action = "callback"
    await queue.asave(update_fields=["overflow_action"])
    result = await _apply(run, _node("desk2", "human", queue=queue.id))
    assert result["output"]["ok"] is True


async def test_a_handover_records_the_queue_that_was_really_used(
    db, organisation, interaction, contact_centre
):
    run = await _run(organisation, interaction)
    used, asked = uuid4(), uuid4()
    outcome = HandoffOutcome(status="AGENT_RESERVED", queue_id=used)
    with patch(
        "apps.routing.services.escalate.escalate_interaction",
        AsyncMock(return_value=outcome),
    ):
        result = await _apply(run, _node("desk", "human", queue=asked))

    assert result["output"]["queue"] == str(used)


async def test_a_customer_already_offered_to_someone_is_not_offered_again(
    db, organisation, interaction, contact_centre
):
    # The AI agent hands over during the call, before the run reaches this step.
    run = await _run(organisation, interaction)
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    offer = await InteractionAssignment.objects.acreate(
        interaction=interaction, queue=queue
    )
    escalate = AsyncMock()
    with patch("apps.routing.services.escalate.escalate_interaction", escalate):
        result = await _apply(run, _node("desk", "human", queue=queue.id))

    escalate.assert_not_awaited()
    assert result["output"]["ok"] is True
    assert result["output"]["assignment_id"] == str(offer.id)


@override_settings(TEMPORAL_HRA="temporal", TEMPORAL_WORKFLOWS="temporal")
async def test_first_of_two_approvals_does_not_resume_the_workflow(
    db, organisation, interaction
):
    interaction.customer_verified = True
    await interaction.asave()
    run = await _run(organisation, interaction)
    await _apply(run, _node("gate", "approval", action="refund", amount="20000"))
    path = await run_path(
        organisation_id=organisation.id, definition_id=run.definition_id, run_id=run.id
    )
    assert path["steps"][-1]["state"] == "waiting"
    request = await ActionRequest.objects.aget(workflow_run_id=run.id)

    async def approve(role):
        member = await factories.MembershipFactory.create(
            organisation=organisation, role=role
        )
        await approve_action(
            request_id=request.id,
            organisation_id=organisation.id,
            user_id=member.user_id,
        )

    signal = AsyncMock()
    with patch("apps.interactions.services.temporal_bridge.signal_workflow", signal):
        await approve("supervisor")
        assert [c.kwargs["workflow_id"] for c in signal.await_args_list] == [
            f"hra:{request.id}"
        ]
        await approve("finance")

    assert signal.await_args_list[-1].kwargs["workflow_id"] == f"dagrun:{run.id}"


@pytest.mark.parametrize(
    ("status", "ok"),
    [("succeeded", True), ("pending_approval", True), ("failed", False)],
)
async def test_an_action_that_failed_is_not_a_success(
    db, organisation, interaction, status, ok
):
    run = await _run(organisation, interaction)
    result = ExecuteResult(
        status=status, structured_result={}, speech_hint="", invocation_id=run.id
    )
    with patch(
        "apps.workflows.services.execution.nodes.execute_tool",
        AsyncMock(return_value=result),
    ):
        output = (await _apply(run, _node("act", "action", operation="x")))["output"]

    assert output["ok"] is ok
    assert output.get("error_code") == (None if ok else "action_failed")
    assert (await _step(run, "act")).status == ("succeeded" if ok else "failed")
