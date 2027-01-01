"""S04 tool proxy: connect, ID&V, and read-only execution."""

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import respx
from asgiref.sync import sync_to_async
from django.test import override_settings

from apps.common.exceptions import (
    IdvRequiredError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from apps.customers.models import CustomerIdentifier, IdentityCheck
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.integrations.services.security.caller_codes import (
    check_challenge,
    send_challenge,
)
from apps.integrations.services.seed import (
    load_demo_spec,
    seed_demo_openapi_source,
)
from apps.integrations.services.sources import connect
from apps.integrations.services.tools.execute import execute_tool
from apps.organisations.models import Organisation
from apps.voice_agents.tokens import issue_voice_worker_token
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

MOCK = "http://mockoon:3001"
TXN = f"{MOCK}/v1/transactions/txn_demo_001"
REVERSED = {
    "transaction_id": "txn_demo_001",
    "amount": 20000,
    "currency": "NGN",
    "status": "REVERSED",
    "status_reason": "Duplicate debit reversed",
    "updated_at": "2026-10-31T12:00:00Z",
}
DEMO_CODE = "1234"


async def _seed(organisation):
    return await sync_to_async(seed_demo_openapi_source)(organisation)


async def _verify(interaction):
    """A business that texts codes, and a customer with this number."""

    organisation = await Organisation.objects.aget(pk=interaction.organisation_id)
    await IdentityCheck.objects.aupdate_or_create(
        organisation=organisation, defaults={"method": "code"}
    )
    interaction.from_number = "+2348012345678"
    await interaction.asave(update_fields=["from_number"])

    await CustomerIdentifier.objects.aget_or_create(
        organisation=organisation,
        identifier_type="phone",
        normalized_value=interaction.from_number,
        defaults={
            "customer": await factories.CustomerFactory.create(
                organisation=organisation
            )
        },
    )

    with override_settings(IDENTITY_VERIFICATION_DEMO_CODE=DEMO_CODE):
        await send_challenge(
            organisation_id=interaction.organisation_id,
            interaction_id=interaction.id,
        )
        return await check_challenge(
            organisation_id=interaction.organisation_id,
            interaction_id=interaction.id,
            code=DEMO_CODE,
        )


async def _execute(interaction, tool_name, parameters, key):
    return await execute_tool(
        organisation_id=interaction.organisation_id,
        interaction_id=interaction.id,
        tool_name=tool_name,
        parameters=parameters,
        idempotency_key=key,
    )


@override_settings(ENTERPRISE_MOCK_BASE_URL=MOCK, USE_ENTERPRISE_MOCK=True)
async def test_unverified_lookup_is_blocked(db, organisation, interaction):
    await _seed(organisation)

    with respx.mock:
        route = respx.get(TXN).mock(return_value=httpx.Response(200, json=REVERSED))
        with pytest.raises(IdvRequiredError):
            await _execute(
                interaction,
                "getTransaction",
                {"transaction_id": "txn_demo_001"},
                "k1",
            )

    assert route.call_count == 0


@override_settings(ENTERPRISE_MOCK_BASE_URL=MOCK, USE_ENTERPRISE_MOCK=True)
async def test_verified_seed_returns_reversed(db, organisation, interaction):
    await _seed(organisation)
    health = await ToolDefinition.objects.aget(organisation=organisation, name="health")
    assert health.status == ToolDefinition.Status.PROPOSED
    assert health.requires_idv is False
    checked = await _verify(interaction)
    assert checked["customer_verified"] is True
    await interaction.arefresh_from_db()
    assert interaction.customer_verified is True

    with respx.mock:
        respx.get(TXN).mock(return_value=httpx.Response(200, json=REVERSED))
        result = await _execute(
            interaction, "getTransaction", {"transaction_id": "txn_demo_001"}, "k2"
        )

    assert result.structured_result["status"] == "REVERSED"
    assert result.status == "succeeded"


@override_settings(ENTERPRISE_MOCK_BASE_URL=MOCK, USE_ENTERPRISE_MOCK=True)
async def test_connect_from_spec_returns_reversed(db, organisation, interaction):
    source = await connect.register_openapi(
        organisation_id=organisation.id,
        name="Connected bank",
        base_url=MOCK,
        spec=load_demo_spec(),
        auth_type="none",
    )

    with respx.mock:
        respx.get(f"{MOCK}/health").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        await connect.test_source(organisation_id=organisation.id, source_id=source.id)

    await source.arefresh_from_db()
    assert source.status == IntegrationSource.Status.CONNECTED
    tools = await connect.propose_source(
        organisation_id=organisation.id, source_id=source.id
    )
    lookup = next(tool for tool in tools if tool.name == "getTransaction")
    assert lookup.status == ToolDefinition.Status.PROPOSED
    assert lookup.requires_idv is True

    accepted = await connect.accept_tool(
        organisation_id=organisation.id,
        source_id=source.id,
        tool_id=lookup.id,
    )

    assert accepted.status == ToolDefinition.Status.ENABLED
    await _verify(interaction)

    with respx.mock:
        respx.get(TXN).mock(return_value=httpx.Response(200, json=REVERSED))
        result = await _execute(
            interaction, "getTransaction", {"transaction_id": "txn_demo_001"}, "k3"
        )

    assert result.structured_result["status"] == "REVERSED"


async def test_mcp_read_tool_executes_and_high_risk_needs_link(
    db, organisation, interaction
):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        method = body.get("method")
        if method == "initialize":
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": body["id"], "result": {}},
            )

        if method == "notifications/initialized":
            return httpx.Response(202)

        if method == "tools/list":
            payload = {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "tools": [
                        {
                            "name": "getTransaction",
                            "description": "Look up a transaction",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"transaction_id": {"type": "string"}},
                                "required": ["transaction_id"],
                            },
                            "annotations": {"readOnlyHint": True},
                        },
                        {
                            "name": "refundPayment",
                            "description": "Refund a payment",
                            "inputSchema": {"type": "object"},
                            "annotations": {"readOnlyHint": False},
                        },
                    ]
                },
            }

            text = "event: message\ndata: " + json.dumps(payload) + "\n\n"
            return httpx.Response(
                200,
                text=text,
                headers={"content-type": "text/event-stream"},
            )

        if method == "tools/call":
            calls["n"] += 1
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"structuredContent": {"status": "REVERSED"}},
                },
            )

        return httpx.Response(400)

    with respx.mock:
        respx.post(f"{MOCK}/mcp").mock(side_effect=handler)

        source = await connect.register_mcp(
            organisation_id=organisation.id,
            name="Bank MCP",
            mcp_server_url=f"{MOCK}/mcp",
        )

        await connect.test_source(organisation_id=organisation.id, source_id=source.id)
        tools = await connect.propose_source(
            organisation_id=organisation.id, source_id=source.id
        )
        read_tool = next(tool for tool in tools if tool.name == "getTransaction")
        write_tool = next(tool for tool in tools if tool.name == "refundPayment")
        assert write_tool.status == ToolDefinition.Status.PROPOSED
        assert write_tool.action_tier == ToolDefinition.ActionTier.HIGH_RISK

        await connect.accept_tool(
            organisation_id=organisation.id,
            source_id=source.id,
            tool_id=read_tool.id,
        )

        with pytest.raises(ValidationError):
            await connect.accept_tool(
                organisation_id=organisation.id,
                source_id=source.id,
                tool_id=write_tool.id,
            )

        await _verify(interaction)

        with pytest.raises(PermissionDeniedError):
            await _execute(interaction, "refundPayment", {}, "mcp-write")

        result = await _execute(
            interaction,
            "getTransaction",
            {"transaction_id": "txn_demo_001"},
            "mcp-read",
        )

        again = await _execute(
            interaction,
            "getTransaction",
            {"transaction_id": "txn_demo_001"},
            "mcp-read",
        )

    assert result.structured_result["status"] == "REVERSED"
    assert again.invocation_id == result.invocation_id
    assert calls["n"] == 1


@override_settings(ENTERPRISE_MOCK_BASE_URL=MOCK, USE_ENTERPRISE_MOCK=True)
async def test_write_tool_accept_and_execute(db, organisation, interaction):
    source = await connect.register_openapi(
        organisation_id=organisation.id,
        name="Notes API",
        base_url=MOCK,
        spec={
            "openapi": "3.0.0",
            "info": {"title": "Notes", "version": "1"},
            "paths": {
                "/notes": {
                    "post": {
                        "operationId": "createNote",
                        "summary": "Create a note",
                        "requestBody": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {"text": {"type": "string"}},
                                    }
                                }
                            }
                        },
                        "responses": {"200": {"description": "ok"}},
                    }
                }
            },
        },
        auth_type="none",
    )

    with respx.mock:
        respx.get(f"{MOCK}/health").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        await connect.test_source(organisation_id=organisation.id, source_id=source.id)

    tools = await connect.propose_source(
        organisation_id=organisation.id, source_id=source.id
    )
    write = next(tool for tool in tools if tool.name == "createNote")
    assert write.action_tier == ToolDefinition.ActionTier.WRITE
    assert write.status == ToolDefinition.Status.PROPOSED
    await connect.accept_tool(
        organisation_id=organisation.id, source_id=source.id, tool_id=write.id
    )

    with respx.mock:
        route = respx.post(f"{MOCK}/notes").mock(
            return_value=httpx.Response(200, json={"id": "n1", "ok": True})
        )
        result = await _execute(interaction, "createNote", {"text": "hello"}, "write-1")

    sent = route.calls.last.request
    assert json.loads(sent.content) == {"text": "hello"}
    assert sent.url.query == b""
    assert result.status == "succeeded"
    assert result.structured_result["ok"] is True


@override_settings(ENTERPRISE_MOCK_BASE_URL=MOCK, USE_ENTERPRISE_MOCK=True)
async def test_disabled_and_unknown_tools_are_forbidden(db, organisation, interaction):
    source = await _seed(organisation)
    tool = await source.tools.aget(name="getTransaction")
    await connect.disable_tool(
        organisation_id=organisation.id, source_id=source.id, tool_id=tool.id
    )
    await _verify(interaction)

    with pytest.raises(PermissionDeniedError):
        await _execute(
            interaction,
            "getTransaction",
            {"transaction_id": "txn_demo_001"},
            "off",
        )

    with pytest.raises(PermissionDeniedError):
        await _execute(interaction, "not_a_tool", {}, "missing")


@override_settings(ENTERPRISE_MOCK_BASE_URL=MOCK, USE_ENTERPRISE_MOCK=True)
async def test_idempotency_key_calls_out_once(db, organisation, interaction):
    await _seed(organisation)
    await _verify(interaction)

    with respx.mock:
        route = respx.get(TXN).mock(return_value=httpx.Response(200, json=REVERSED))
        first = await _execute(
            interaction, "getTransaction", {"transaction_id": "txn_demo_001"}, "same"
        )
        second = await _execute(
            interaction, "getTransaction", {"transaction_id": "txn_demo_001"}, "same"
        )

    assert route.call_count == 1
    assert second.invocation_id == first.invocation_id
    assert second.structured_result["status"] == "REVERSED"


async def test_other_org_cannot_see_source_or_interaction(
    db, organisation, interaction
):
    source = await connect.register_openapi(
        organisation_id=organisation.id,
        name="Private",
        base_url=MOCK,
        spec=load_demo_spec(),
    )

    other = await factories.OrganisationFactory.create()

    with pytest.raises(NotFoundError):
        await connect.test_source(organisation_id=other.id, source_id=source.id)

    with pytest.raises(NotFoundError):
        await execute_tool(
            organisation_id=other.id,
            interaction_id=interaction.id,
            tool_name="getTransaction",
            parameters={"transaction_id": "txn_demo_001"},
            idempotency_key="cross",
        )


async def test_bad_auth_marks_source_error_and_enables_nothing(db, organisation):
    source = await connect.register_openapi(
        organisation_id=organisation.id,
        name="Locked bank",
        base_url=MOCK,
        spec=load_demo_spec(),
        auth_type="bearer",
        secret={"token": "super-secret-value"},
    )

    with respx.mock:
        respx.get(f"{MOCK}/health").mock(return_value=httpx.Response(401))
        tested = await connect.test_source(
            organisation_id=organisation.id, source_id=source.id
        )

    assert tested.status == IntegrationSource.Status.ERROR
    assert tested.last_error_class
    assert not await tested.tools.filter(status=ToolDefinition.Status.ENABLED).aexists()


@override_settings(ENTERPRISE_MOCK_BASE_URL=MOCK, USE_ENTERPRISE_MOCK=True)
async def test_rediscover_keeps_accepted_tool_and_proposes_new_one(db, organisation):
    source = await _seed(organisation)
    accepted = await source.tools.aget(name="getTransaction")
    spec = load_demo_spec()
    spec["paths"]["/v1/accounts/{account_id}"] = {
        "get": {
            "operationId": "getBalance",
            "summary": "Read an account balance",
            "parameters": [
                {
                    "name": "account_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                }
            ],
            "responses": {"200": {"description": "Balance"}},
        }
    }

    source.spec = spec
    await source.asave(update_fields=["spec", "updated_at"])
    tools = await connect.rediscover_source(
        organisation_id=organisation.id, source_id=source.id
    )
    refreshed = next(tool for tool in tools if tool.name == "getTransaction")
    added = next(tool for tool in tools if tool.name == "getBalance")
    assert refreshed.id == accepted.id
    assert refreshed.status == ToolDefinition.Status.ENABLED
    assert added.status == ToolDefinition.Status.PROPOSED
    assert added.requires_idv is True


async def test_loopback_and_metadata_targets_are_rejected(db, organisation):
    with pytest.raises(ValidationError):
        await connect.register_openapi(
            organisation_id=organisation.id,
            name="Loopback",
            base_url="http://127.0.0.1:3001",
            spec=load_demo_spec(),
        )

    with pytest.raises(ValidationError):
        await connect.register_mcp(
            organisation_id=organisation.id,
            name="Metadata",
            mcp_server_url="http://169.254.169.254/",
        )


async def test_register_response_does_not_echo_the_secret(db, organisation):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role="admin",
    )

    token = await aissue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation.id),
    )
    response = await AuthenticatedTestAsyncClient().post(
        f"/api/v1/{organisation.id}/integrations/sources/openapi",
        json={
            "name": "Secret bank",
            "base_url": MOCK,
            "spec": load_demo_spec(),
            "auth_type": "api_key",
            "secret": {"header": "X-Api-Key", "value": "super-secret-value"},
        },
        token=token,
    )

    assert response.status_code == 201, response.content
    body = response.content.decode()
    assert "super-secret-value" not in body
    assert "ciphertext" not in body
    assert "vault" not in body


@override_settings(
    ENTERPRISE_MOCK_BASE_URL=MOCK,
    USE_ENTERPRISE_MOCK=True,
    TEMPORAL_WORKER_TOKEN="temporal-token",
)
async def test_worker_execute_requires_verification(db, organisation, interaction):
    await _seed(organisation)

    response = await AuthenticatedTestAsyncClient().post(
        f"/api/v1/{organisation.id}/internal/tools/execute",
        json={
            "interaction_id": str(interaction.id),
            "tool_name": "getTransaction",
            "parameters": {"transaction_id": "txn_demo_001"},
            "idempotency_key": "http-1",
        },
        token="temporal-token",
    )

    assert response.status_code == 403
    assert response.json()["code"] == "idv_required"


async def test_worker_token_for_another_org_is_not_found(db, organisation, interaction):
    other = await factories.OrganisationFactory.create()
    token, _expires = issue_voice_worker_token(
        organisation_id=other.id,
        voice_agent_id=uuid4(),
        session_id=uuid4(),
    )

    response = await AuthenticatedTestAsyncClient().post(
        f"/api/v1/{organisation.id}/internal/tools/execute",
        json={
            "interaction_id": str(interaction.id),
            "tool_name": "getTransaction",
            "parameters": {},
            "idempotency_key": "http-cross",
        },
        token=token,
    )

    assert response.status_code == 404


def test_voice_worker_package_has_no_tenant_coordinates():
    root = Path(__file__).resolve().parents[4] / "voice_worker"

    banned = (
        "ENTERPRISE_MOCK",
        "FINTECH_TRANSACTION",
        "VAULT_FERNET",
        "vault_secret",
        "mcp_server_url",
        "http://mockoon",
        "metadata.google.internal",
    )

    for path in root.rglob("*.py"):
        if any(part in {".venv", "__pycache__"} for part in path.parts):
            continue

        text = path.read_text(encoding="utf-8")
        for needle in banned:
            assert needle not in text, f"{needle} found in {path}"
