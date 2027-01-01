"""S11: separation of duties, one ledger post, and UNKNOWN reconcile."""

import re
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from asgiref.sync import sync_to_async
from django.test import override_settings
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from apps.actions.models import ActionRequest, ExecutionAttempt
from apps.actions.services.ledger import (
    execute_action,
    open_approvals,
    reconcile_action,
)
from apps.actions.services.policy import ensure_refund_definition
from apps.actions.services.starter import start_hra_workflow
from apps.actions.services.submit import submit_action
from apps.common.outbox import OutboxEvent
from apps.identity.models import OrganisationMembership
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.integrations.services.tools.execute import execute_tool
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _ledger_urls(settings):
    # HTTP is patched per test; the ledger only sends when an address is set.
    settings.HRA_LEDGER_BASE_URL = "http://ledger.test/actions/refund"
    settings.HRA_RECONCILE_URL = "http://ledger.test/actions/status"


SECRET = "s11-high-risk-secret-key-32bytes"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)
LEDGER_POST = "apps.actions.services.ledger.httpx.AsyncClient.post"
LEDGER_GET = "apps.actions.services.ledger.httpx.AsyncClient.get"


async def _submit(organisation, interaction, user, amount):
    interaction.customer_verified = True
    await interaction.asave(update_fields=["customer_verified"])
    await sync_to_async(ensure_refund_definition)(organisation)

    return await submit_action(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        code="refund",
        amount=Decimal(amount),
        payload={},
        user_id=user.id,
        initiated_by="user",
        is_service=False,
    )


async def _token(user_id, organisation_id) -> str:
    return await aissue_hs256_token(
        subject=str(user_id),
        organisation_id=str(organisation_id),
        secret=SECRET,
    )


@override_settings(**AUTH)
async def test_initiator_cannot_approve(db, organisation, interaction):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.SUPERVISOR,
    )

    request = await _submit(organisation, interaction, user, "1000")
    token = await _token(user.id, organisation.id)

    with patch("temporalio.client.Client") as client:
        response = await AuthenticatedTestAsyncClient().post(
            f"/api/v1/{organisation.id}/actions/{request.id}/approve", token=token
        )

    assert response.status_code == 403
    client.connect.assert_not_called()


async def test_threshold_selects_supervisor_then_finance(db, organisation, interaction):
    user = await factories.UserFactory.create()
    small = await _submit(organisation, interaction, user, "10000")
    large = await _submit(organisation, interaction, user, "10000.01")
    assert small.policy_snapshot["roles"] == ["supervisor"]
    assert large.policy_snapshot["roles"] == ["supervisor", "finance"]


async def test_success_posts_once(db, organisation, interaction):
    user = await factories.UserFactory.create()
    request = await _submit(organisation, interaction, user, "1000")

    ok = httpx.Response(200, json={"id": "ledger-1"})
    with patch(LEDGER_POST, new=AsyncMock(return_value=ok)) as posted:
        first = await execute_action(
            request_id=request.id, organisation_id=organisation.id
        )
        second = await execute_action(
            request_id=request.id, organisation_id=organisation.id
        )

    assert posted.await_count == 1
    assert first["outcome"] == "succeeded"
    assert second["idempotency_key"] == f"{request.id}:1"
    assert await ExecutionAttempt.objects.filter(request=request).acount() == 1
    await request.arefresh_from_db()
    assert request.status == ActionRequest.Status.SUCCEEDED
    assert posted.call_args.kwargs["headers"]["X-Idempotency-Key"] == f"{request.id}:1"


async def test_timeout_then_reconcile_does_not_post_again(
    db, organisation, interaction
):
    user = await factories.UserFactory.create()
    request = await _submit(organisation, interaction, user, "1000")
    timeout = httpx.TimeoutException("timed out")
    committed = httpx.Response(200, json={"status": "COMMITTED"})

    with patch(LEDGER_POST, new=AsyncMock(side_effect=timeout)) as posted:
        unknown = await execute_action(
            request_id=request.id, organisation_id=organisation.id
        )

    assert unknown["outcome"] == "unknown"
    await request.arefresh_from_db()
    assert request.status == ActionRequest.Status.UNKNOWN

    with (
        patch(LEDGER_POST, new=AsyncMock(side_effect=timeout)) as posted_again,
        patch(LEDGER_GET, new=AsyncMock(return_value=committed)),
    ):
        resolved = await reconcile_action(
            request_id=request.id, organisation_id=organisation.id
        )

    posted_again.assert_not_awaited()
    assert posted.await_count == 1
    assert resolved["outcome"] == "succeeded"
    assert resolved["reconcile_result"] == "COMMITTED"
    await request.arefresh_from_db()
    assert request.status == ActionRequest.Status.SUCCEEDED


@override_settings(**AUTH, TEMPORAL_HRA="temporal")
async def test_reject_finishes_without_an_attempt(db, organisation, interaction):
    initiator = await factories.UserFactory.create()
    supervisor = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=supervisor,
        role=OrganisationMembership.Role.SUPERVISOR,
    )

    request = await _submit(organisation, interaction, initiator, "1000")
    token = await _token(supervisor.id, organisation.id)

    with patch(
        "apps.interactions.services.temporal_bridge.signal_workflow",
        new=AsyncMock(return_value={"signalled": "approval.rejected"}),
    ) as signalled:
        response = await AuthenticatedTestAsyncClient().post(
            f"/api/v1/{organisation.id}/actions/{request.id}/reject", token=token
        )

    assert response.status_code == 200
    signalled.assert_awaited_once()
    assert signalled.call_args.kwargs["name"] == "approval.rejected"
    assert signalled.call_args.kwargs["workflow_id"] == f"hra:{request.id}"
    await request.arefresh_from_db()
    assert request.status == ActionRequest.Status.REJECTED
    assert await ExecutionAttempt.objects.filter(request=request).acount() == 0


@override_settings(**AUTH, TEMPORAL_HRA="celery")
async def test_celery_quorum_executes_after_the_decision(db, organisation, interaction):
    initiator = await factories.UserFactory.create()
    supervisor = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=supervisor,
        role=OrganisationMembership.Role.SUPERVISOR,
    )

    request = await _submit(organisation, interaction, initiator, "1000")
    token = await _token(supervisor.id, organisation.id)
    ok = httpx.Response(200, json={"id": "ledger-1"})
    with patch(LEDGER_POST, new=AsyncMock(return_value=ok)) as posted:
        response = await AuthenticatedTestAsyncClient().post(
            f"/api/v1/{organisation.id}/actions/{request.id}/approve", token=token
        )

    assert response.status_code == 200, response.content
    assert response.json()["status"] == ActionRequest.Status.SUCCEEDED
    posted.assert_awaited_once()


@override_settings(TEMPORAL_HRA="temporal")
async def test_duplicate_start_reuses_the_workflow(db, organisation):
    calls: list[dict] = []

    class _Handle:
        async def start_workflow(self, workflow, **kwargs):
            if calls:
                raise WorkflowAlreadyStartedError(kwargs["id"], workflow)
            calls.append(kwargs)

    class _Client:
        @staticmethod
        async def connect(*_args, **_kwargs):
            return _Handle()

    with patch("temporalio.client.Client", _Client):
        first = await start_hra_workflow(
            request_id="00000000-0000-0000-0000-000000000001",
            organisation_id=organisation.id,
            correlation_id="",
        )
        second = await start_hra_workflow(
            request_id="00000000-0000-0000-0000-000000000001",
            organisation_id=organisation.id,
            correlation_id="",
        )

    assert first == "started"
    assert second == "exists"
    assert calls[0]["id"] == "hra:00000000-0000-0000-0000-000000000001"
    assert calls[0]["task_queue"] == "kora.actions"
    assert calls[0]["id_conflict_policy"] == WorkflowIDConflictPolicy.USE_EXISTING


async def test_opening_approvals_writes_one_pending_event(
    db, organisation, interaction
):
    user = await factories.UserFactory.create()
    request = await _submit(organisation, interaction, user, "1000")
    await open_approvals(request_id=request.id, organisation_id=organisation.id)
    await open_approvals(request_id=request.id, organisation_id=organisation.id)
    events = OutboxEvent.objects.filter(
        aggregate_id=request.id,
        event_type="high_risk_action.pending_approval",
    )
    assert await events.acount() == 1
    assert (await events.aget()).payload["roles"] == ["supervisor"]


@override_settings(TEMPORAL_HRA="celery")
async def test_celery_flag_does_not_open_a_temporal_client(db, organisation):
    with patch("temporalio.client.Client") as client:
        result = await start_hra_workflow(
            request_id="00000000-0000-0000-0000-000000000001",
            organisation_id=organisation.id,
            correlation_id="",
        )

    assert result == "skipped"
    client.connect.assert_not_called()


async def test_high_risk_tool_submits_action_request_not_ledger(
    db, organisation, interaction
):
    from apps.actions.services.policy import ensure_refund_definition
    from apps.common.exceptions import ValidationError

    await sync_to_async(ensure_refund_definition)(organisation)
    interaction.customer_verified = True
    await interaction.asave(update_fields=["customer_verified"])

    source = await IntegrationSource.objects.acreate(
        organisation=organisation,
        name="ledger",
        source_type=IntegrationSource.SourceType.OPENAPI,
        base_url="http://mockoon:3001",
        status=IntegrationSource.Status.CONNECTED,
    )

    await ToolDefinition.objects.acreate(
        organisation=organisation,
        source=source,
        name="refund_funds",
        http_method="POST",
        http_path="/actions/refund",
        action_tier=ToolDefinition.ActionTier.HIGH_RISK,
        status=ToolDefinition.Status.ENABLED,
        hra_code="refund",
        requires_idv=True,
        input_schema={"type": "object"},
    )

    with patch("apps.integrations.services.tools.execute.call_openapi") as called:
        result = await execute_tool(
            organisation_id=organisation.id,
            interaction_id=interaction.id,
            tool_name="refund_funds",
            parameters={"amount": "1500"},
            idempotency_key="hra-tool-1",
            is_service=True,
        )

    called.assert_not_called()
    assert result.status == "pending_approval"
    assert result.structured_result["status"] == "pending_approval"
    assert await ActionRequest.objects.filter(
        organisation=organisation, definition__code="refund"
    ).aexists()

    unlinked = await ToolDefinition.objects.acreate(
        organisation=organisation,
        source=source,
        name="refund_unlinked",
        http_method="POST",
        http_path="/actions/refund",
        action_tier=ToolDefinition.ActionTier.HIGH_RISK,
        status=ToolDefinition.Status.ENABLED,
        hra_code="",
        input_schema={"type": "object"},
    )

    with pytest.raises(ValidationError):
        await execute_tool(
            organisation_id=organisation.id,
            interaction_id=interaction.id,
            tool_name=unlinked.name,
            parameters={"amount": "10"},
            idempotency_key="hra-tool-2",
            is_service=True,
        )


@override_settings(**AUTH)
async def test_other_organisation_cannot_read_or_approve(db, organisation, interaction):
    user = await factories.UserFactory.create()
    request = await _submit(organisation, interaction, user, "1000")
    other = await factories.OrganisationFactory.create()
    outsider = await factories.MembershipFactory.create(organisation=other)
    token = await _token(outsider.user_id, other.id)
    client = AuthenticatedTestAsyncClient()
    listed = await client.get(
        f"/api/v1/{organisation.id}/actions/{request.id}", token=token
    )
    decided = await client.post(
        f"/api/v1/{organisation.id}/actions/{request.id}/approve", token=token
    )
    assert listed.status_code == 404
    assert decided.status_code == 404


@override_settings(**AUTH)
async def test_member_lists_and_reads_actions(db, organisation, interaction):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.SUPERVISOR,
    )

    request = await _submit(organisation, interaction, user, "1000")
    token = await _token(user.id, organisation.id)
    client = AuthenticatedTestAsyncClient()
    listed = await client.get(f"/api/v1/{organisation.id}/actions", token=token)
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["items"]] == [str(request.id)]
    detail = await client.get(
        f"/api/v1/{organisation.id}/actions/{request.id}", token=token
    )
    assert detail.status_code == 200
    assert detail.json()["required_roles"] == ["supervisor"]
    assert detail.json()["code"] == "refund"


def test_the_spoken_reference_is_short_and_always_the_same():
    from uuid import UUID

    from apps.actions.utils import spoken_reference

    request_id = UUID("50be683d-2c1d-4cc9-8594-cbc42d89c5ad")
    reference = spoken_reference(request_id)
    assert re.fullmatch(r"\d{4}-\d{4}", reference)
    assert spoken_reference(str(request_id)) == reference
