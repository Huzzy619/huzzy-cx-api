"""An agent session only resumes a run that is waiting for one."""

import uuid
from unittest.mock import AsyncMock, patch

import pytest
from django.utils import timezone

from apps.workflows.models import (
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowRun,
)
from apps.workflows.services.execution.agent_session import complete_agent_session

pytestmark = pytest.mark.integration

_SIGNAL = (
    "apps.workflows.services.execution.agent_session.temporal_bridge.signal_workflow"
)


async def _running_run(organisation, state: dict) -> WorkflowRun:
    definition = await WorkflowDefinition.objects.acreate(
        organisation=organisation, name="Handover"
    )
    version = await WorkflowDefinitionVersion.objects.acreate(
        definition=definition, version_int=1, published_at=timezone.now()
    )
    return await WorkflowRun.objects.acreate(
        organisation=organisation,
        definition=definition,
        dag_version=version,
        temporal_workflow_id=f"dagrun:{uuid.uuid4()}",
        status=WorkflowRun.Status.RUNNING,
        state_json=state,
        correlation_id=uuid.uuid4(),
    )


async def test_a_run_that_is_not_waiting_is_not_signalled(db, organisation):
    run = await _running_run(organisation, {})

    with patch(_SIGNAL, new=AsyncMock()) as signal:
        result = await complete_agent_session(
            organisation_id=organisation.id, workflow_run_id=run.id
        )

    assert result == {"signalled": False, "reason": "no_waiting_run"}
    signal.assert_not_awaited()


async def test_a_waiting_run_is_signalled_once(db, organisation):
    awaiting = {"node_id": "a", "exit_on": "handoff,fallback"}
    run = await _running_run(organisation, {"awaiting_agent": awaiting})

    with patch(_SIGNAL, new=AsyncMock()) as signal:
        first = await complete_agent_session(
            organisation_id=organisation.id,
            workflow_run_id=run.id,
            exit_reason="handoff",
        )
        second = await complete_agent_session(
            organisation_id=organisation.id,
            workflow_run_id=run.id,
            exit_reason="end_interaction",
        )

    assert first["exit_reason"] == "handoff"
    assert second == {"signalled": False, "reason": "no_waiting_run"}
    signal.assert_awaited_once()


async def test_the_next_agent_step_keeps_waiting(db, organisation):
    """The signalled workflow can reach its next agent node before we return."""

    run = await _running_run(organisation, {"awaiting_agent": {"node_id": "a"}})

    async def reach_next_agent_node(**_kwargs):
        await WorkflowRun.objects.filter(pk=run.pk).aupdate(
            state_json={"awaiting_agent": {"node_id": "b"}}
        )

    with patch(_SIGNAL, new=AsyncMock(side_effect=reach_next_agent_node)):
        await complete_agent_session(
            organisation_id=organisation.id, workflow_run_id=run.id
        )

    await run.arefresh_from_db()
    assert run.state_json == {"awaiting_agent": {"node_id": "b"}}
