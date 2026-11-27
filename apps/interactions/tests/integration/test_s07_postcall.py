"""S07: outbox starter, desk summary, and the temporal bridge."""

import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from channels.testing import WebsocketCommunicator
from django.test import override_settings
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from apps.agents.consumers_workspace import WorkspaceConsumer
from apps.ai_core import SummaryResult
from apps.interactions.models import InteractionSummary
from apps.interactions.services.postcall import (
    extract_core_wrapup,
    push_summary_ready,
    redact_value,
)
from apps.interactions.services.temporal_starter import start_postcall_workflow
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token
from workers.outbox_tasks import handle_domain_event

pytestmark = pytest.mark.integration

SECRET = "s07-postcall-secret-key-32b"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


def _envelope(interaction, event_type: str) -> dict:
    return {
        "event_id": str(uuid.uuid4()),  # as OutboxEvent.envelope() does
        "event_type": event_type,
        "aggregate_id": str(interaction.id),
        "organisation_id": str(interaction.organisation_id),
        "correlation_id": str(interaction.correlation_id),
    }


@override_settings(TEMPORAL_POSTCALL="celery")
def test_celery_flag_does_not_open_a_temporal_client(db, interaction):
    envelope = _envelope(interaction, "interaction.completed")
    with (
        patch("workers.outbox_tasks.ack_outbox_delivered.delay"),
        patch("workers.ai_tasks.generate_interaction_summary.delay") as summary,
        patch("temporalio.client.Client") as client,
    ):
        handle_domain_event(envelope)
    summary.assert_called_once_with(str(interaction.id))
    client.connect.assert_not_called()


@override_settings(TEMPORAL_POSTCALL="temporal")
async def test_duplicate_start_is_the_same_workflow(db, interaction):
    calls: list[dict] = []

    class _Handle:
        async def start_workflow(self, workflow, **kwargs):
            if calls:
                raise WorkflowAlreadyStartedError(kwargs["id"], workflow)
            calls.append(kwargs)

    class _Client:
        @staticmethod
        async def connect(*args, **kwargs):  # noqa: ARG004
            return _Handle()

    with patch("temporalio.client.Client", _Client):
        first = await start_postcall_workflow(
            interaction_id=interaction.id,
            organisation_id=interaction.organisation_id,
            correlation_id=str(interaction.correlation_id),
        )
        second = await start_postcall_workflow(
            interaction_id=interaction.id,
            organisation_id=interaction.organisation_id,
            correlation_id=str(interaction.correlation_id),
        )
    assert first == "started"
    assert second == "exists"
    assert calls[0]["id"] == f"postcall:{interaction.id}"
    assert calls[0]["task_queue"] == "kora.ai"
    assert calls[0]["id_conflict_policy"] == WorkflowIDConflictPolicy.USE_EXISTING


@override_settings(**AUTH, TEMPORAL_POSTCALL="temporal")
async def test_extract_retry_does_not_call_the_model_again(db, interaction):
    calls = {"n": 0}

    async def _summarize(self, **kwargs):  # noqa: ARG001
        calls["n"] += 1
        return SummaryResult(
            summary="Customer asked about a transfer.",
            structured_outcome={"sentiment": "neutral"},
            model_name="test-model",
            prompt_version="v1",
        )

    with patch(
        "apps.interactions.services.postcall.PostCallSummarizer.summarize",
        _summarize,
    ):
        first = await extract_core_wrapup(
            interaction_id=interaction.id,
            organisation_id=interaction.organisation_id,
        )
        second = await extract_core_wrapup(
            interaction_id=interaction.id,
            organisation_id=interaction.organisation_id,
        )
    assert calls["n"] == 1
    assert second["executive_summary"] == first["executive_summary"]
    summary = await InteractionSummary.objects.aget(interaction=interaction, version=1)
    assert summary.review_status == InteractionSummary.ReviewStatus.DRAFT


@override_settings(**AUTH, TEMPORAL_POSTCALL="temporal")
@pytest.mark.django_db(transaction=True)
async def test_summary_ready_reaches_the_desk(db, organisation, interaction):
    await extract_core_wrapup(
        interaction_id=interaction.id,
        organisation_id=organisation.id,
    )
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    token = await aissue_hs256_token(
        subject=str(agent.user_id),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )

    desk = WebsocketCommunicator(
        WorkspaceConsumer.as_asgi(), f"/ws/v1/workspace?token={token}"
    )
    assert (await desk.connect(timeout=15))[0] is True
    await desk.receive_json_from()
    await push_summary_ready(
        interaction_id=interaction.id,
        organisation_id=organisation.id,
    )
    frame = await desk.receive_json_from()
    assert frame["type"] == "summary.ready"
    assert frame["payload"]["executive_summary"]
    assert "transcript" not in frame["payload"]
    await desk.disconnect()


@override_settings(**AUTH)
async def test_other_organisation_cannot_signal(db, organisation, interaction):
    other = await factories.OrganisationFactory.create()
    outsider = await factories.AgentProfileFactory.create(organisation=other)
    token = await aissue_hs256_token(
        subject=str(outsider.user_id),
        organisation_id=str(other.id),
        secret=SECRET,
    )
    with patch("temporalio.client.Client") as client:
        response = await AuthenticatedTestAsyncClient(token=token).post(
            f"/api/v1/{organisation.id}/internal/temporal/workflows/postcall:{interaction.id}"
            "/signal/approval.granted",
            json={"payload": {"ok": True}},
        )
    assert response.status_code == 404
    client.connect.assert_not_called()


def test_redaction_drops_secrets_emails_and_long_numbers():
    cleaned = redact_value(
        {
            "password": "nope",
            "note": "mail me at ada@example.com about 123456789012",
        }
    )
    assert "password" not in cleaned
    assert "ada@example.com" not in cleaned["note"]
    assert "123456789012" not in cleaned["note"]


def test_voice_worker_has_no_temporal_import():
    root = Path(__file__).resolve().parents[4] / "voice_worker"
    files = list((root / "src").rglob("*.py"))
    files.append(root / "pyproject.toml")
    for path in files:
        assert "temporalio" not in path.read_text(encoding="utf-8")
