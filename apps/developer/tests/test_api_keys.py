"""Public API keys: issue, scope, revoke, expire, rate limit, tenant isolation."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.developer.models import APIKey
from apps.developer.tests.conftest import amake_member
from apps.identity.models import OrganisationMembership

pytestmark = pytest.mark.integration


def _bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


async def _create(client, who, **body):
    payload = {
        "name": "CRM sync",
        "scopes": ["interactions:read"],
        "environment": "live",
        **body,
    }
    return await client.post(f"{who.base}/api-keys", json=payload, headers=who.headers)


async def _public_get(client, who, secret, path="interactions"):
    return await client.get(
        f"/api/v1/{who.organisation.id}/{path}", headers=_bearer(secret)
    )


async def test_create_key_returns_secret_once_and_scoped_get_works(client, owner):
    created = await _create(client, owner)
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["secret"].startswith("kora_live_")
    assert body["secret"].startswith(body["key_prefix"] + "_")
    assert body["scopes"] == ["interactions:read"]

    listed = await client.get(f"{owner.base}/api-keys", headers=owner.headers)
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert [i["id"] for i in items] == [body["id"]]
    assert "secret" not in items[0]
    assert "key_hash" not in items[0]

    # Only the hash is stored.
    stored = await APIKey.objects.aget(pk=body["id"])
    assert body["secret"] not in stored.key_hash
    assert stored.created_by_id == owner.user.pk

    ok = await _public_get(client, owner, body["secret"])
    assert ok.status_code == 200, ok.content


async def test_test_environment_prefix(client, owner):
    body = (await _create(client, owner, environment="test")).json()
    assert body["secret"].startswith("kora_test_")
    assert body["environment"] == "test"


async def test_missing_scope_returns_403(client, owner):
    secret = (await _create(client, owner, scopes=["campaigns:read"])).json()["secret"]
    denied = await _public_get(client, owner, secret, "interactions")
    assert denied.status_code == 403


async def test_revoked_key_returns_401(client, owner):
    body = (await _create(client, owner)).json()
    assert (await _public_get(client, owner, body["secret"])).status_code == 200

    revoked = await client.delete(
        f"{owner.base}/api-keys/{body['id']}", headers=owner.headers
    )
    assert revoked.status_code == 200
    assert revoked.json()["is_active"] is False
    assert revoked.json()["revoked_at"] is not None
    assert (await _public_get(client, owner, body["secret"])).status_code == 401


async def test_expired_key_returns_401(client, owner):
    body = (await _create(client, owner)).json()
    await APIKey.objects.filter(pk=body["id"]).aupdate(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    assert (await _public_get(client, owner, body["secret"])).status_code == 401


async def test_over_limit_returns_429_with_retry_after(client, owner):
    secret = (await _create(client, owner)).json()["secret"]
    with override_settings(PUBLIC_API_RATE_LIMIT=2, PUBLIC_API_RATE_WINDOW_SECONDS=60):
        assert (await _public_get(client, owner, secret)).status_code == 200
        assert (await _public_get(client, owner, secret)).status_code == 200
        limited = await _public_get(client, owner, secret)
    assert limited.status_code == 429
    assert int(limited["Retry-After"]) >= 1
    assert limited.json()["code"] == "rate_limited"


async def test_unknown_scope_is_rejected(client, owner):
    for scopes in (["developer:keys:manage"], ["workflows:publish"], []):
        response = await _create(client, owner, scopes=scopes)
        assert response.status_code == 400, (scopes, response.content)
    assert await APIKey.objects.acount() == 0


async def test_member_without_permission_cannot_manage_keys(client, db):
    agent = await amake_member(role=OrganisationMembership.Role.AGENT)
    assert (await _create(client, agent)).status_code == 403
    listed = await client.get(f"{agent.base}/api-keys", headers=agent.headers)
    assert listed.status_code == 403


async def test_api_key_cannot_manage_keys_or_reach_control_plane(client, owner):
    secret = (await _create(client, owner)).json()["secret"]
    bearer = _bearer(secret)
    listing = await client.get(f"{owner.base}/api-keys", headers=bearer)
    assert listing.status_code in (401, 403)
    creating = await client.post(
        f"{owner.base}/api-keys",
        json={"name": "x", "scopes": ["interactions:read"]},
        headers=bearer,
    )
    assert creating.status_code in (401, 403)
    portal = await client.post(f"{owner.base}/svix/portal-session", headers=bearer)
    assert portal.status_code in (401, 403)
    bridge = await client.post(
        f"/api/v1/{owner.organisation.id}/internal/temporal/workflows/x/signal/y",
        json={"payload": {}},
        headers=bearer,
    )
    assert bridge.status_code == 401


async def test_tenant_isolation_for_keys(client, owner, other_owner):
    mine = (await _create(client, owner)).json()
    theirs = (await _create(client, other_owner, name="Theirs")).json()

    listed = (await client.get(f"{owner.base}/api-keys", headers=owner.headers)).json()
    assert [i["id"] for i in listed["items"]] == [mine["id"]]

    # Cannot revoke another organisation's key through my own org path.
    stolen = await client.delete(
        f"{owner.base}/api-keys/{theirs['id']}", headers=owner.headers
    )
    assert stolen.status_code == 404
    assert (await APIKey.objects.aget(pk=theirs["id"])).is_active

    # My token against their org path is a 404, never their data.
    cross = await client.get(f"{other_owner.base}/api-keys", headers=owner.headers)
    assert cross.status_code in (401, 404)

    # Their key is unusable on my org path.
    wrong_org = await _public_get(client, owner, theirs["secret"])
    assert wrong_org.status_code in (401, 404)


async def test_openapi_is_3_1_with_bearer_auth_and_rate_limit_docs(client, db):
    from config.api import api

    schema = api.get_openapi_schema()
    assert schema["openapi"].startswith("3.1")
    assert "Retry-After" in schema["info"]["description"]
    scheme = schema["components"]["securitySchemes"]["bearerAuth"]
    assert scheme["type"] == "http"
    assert scheme["scheme"] == "bearer"
    assert "UniversalAuthBearer" not in schema["components"]["securitySchemes"]
    operation = schema["paths"]["/api/v1/{organisation_id}/developers/api-keys"]["get"]
    assert operation["security"] == [{"bearerAuth": []}]
