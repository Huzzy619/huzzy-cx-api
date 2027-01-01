"""``/campaigns/callbacks`` and friends must not be read as a campaign id."""

import pytest

from apps.developer.tests.conftest import (  # noqa: F401
    _auth_settings,
    client,
    owner,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("path", ["callbacks", "suppressions"])
async def test_fixed_list_is_reachable(client, owner, path):  # noqa: F811
    response = await client.get(
        f"/api/v1/{owner.organisation.id}/campaigns/{path}", headers=owner.headers
    )
    assert response.status_code == 200, response.content
    assert response.json()["items"] == []


@pytest.mark.parametrize("path", ["callbacks", "suppressions", "opt-outs"])
async def test_fixed_create_is_reachable(client, owner, path):  # noqa: F811
    response = await client.post(
        f"/api/v1/{owner.organisation.id}/campaigns/{path}",
        json={"phone_number": "1"},
        headers=owner.headers,
    )
    # Reached the route's own validation (too short), not "method not allowed".
    assert response.status_code == 422, response.content


async def test_suppressions_are_listed(client, owner):  # noqa: F811
    path = f"/api/v1/{owner.organisation.id}/campaigns/suppressions"
    added = await client.post(
        path,
        json={"phone_number": "+2348030000001", "reason": "Asked us to stop"},
        headers=owner.headers,
    )

    assert added.status_code == 201, added.content
    response = await client.get(path, headers=owner.headers)
    assert response.status_code == 200, response.content
    (entry,) = response.json()["items"]
    assert entry["id"] == added.json()["id"]
    assert entry["phone_number"] == "+2348030000001"
    assert entry["reason"] == "Asked us to stop"
    assert entry["is_active"] is True
