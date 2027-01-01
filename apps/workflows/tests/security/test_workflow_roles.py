"""Who may see, change and start workflows, and only in their workspace."""

import pytest
from django.test import override_settings

from apps.workflows.tests.integration.test_s20_canvas import (
    AUTH,
    _base,
    _client,
    _line,
)
from testkit import factories

pytestmark = pytest.mark.security


async def _published(organisation):
    client, token, _ = await _client(organisation)
    created = await client.post(
        f"{_base(organisation)}/definitions",
        json={"name": "Calls", "draft": _line()},
        token=token,
    )

    path = f"{_base(organisation)}/definitions/{created.json()['id']}"
    assert (await client.post(f"{path}/publish", token=token)).json()["ok"]

    return path


@override_settings(**AUTH)
async def test_agents_have_no_access(db, organisation):
    path = await _published(organisation)
    base = _base(organisation)
    client, token, _ = await _client(organisation, role="agent")
    refused = [
        await client.get(f"{base}/definitions", token=token),
        await client.get(path, token=token),
        await client.get(f"{path}/versions", token=token),
        await client.get(f"{path}/versions/1", token=token),
        await client.get(f"{path}/runs", token=token),
        await client.post(f"{base}/definitions", json={"name": "X"}, token=token),
        await client.put(f"{path}/draft", json=_line(), token=token),
        await client.post(f"{path}/validate", token=token),
        await client.post(f"{path}/check", json=_line(), token=token),
        await client.post(f"{path}/runs", json={}, token=token),
    ]

    assert [response.status_code for response in refused] == [403] * len(refused)


@override_settings(**AUTH)
async def test_supervisors_read_and_draft_but_do_not_start(db, organisation):
    path = await _published(organisation)
    base = _base(organisation)
    client, token, _ = await _client(organisation, role="supervisor")
    allowed = [
        await client.get(f"{base}/definitions", token=token),
        await client.get(path, token=token),
        await client.get(f"{path}/runs", token=token),
        await client.post(f"{base}/definitions", json={"name": "X"}, token=token),
        await client.post(f"{path}/validate", token=token),
        await client.post(f"{path}/check", json=_line(), token=token),
    ]

    assert [response.status_code for response in allowed] == [200] * len(allowed)
    started = await client.post(f"{path}/runs", json={}, token=token)
    assert started.status_code == 403


@override_settings(**AUTH)
async def test_admins_start_a_run(db, organisation):
    path = await _published(organisation)
    client, token, _ = await _client(organisation, role="admin")
    started = await client.post(f"{path}/runs", json={}, token=token)
    assert started.status_code == 200


@override_settings(**AUTH)
async def test_agent_versions_are_limited_to_the_workspace(
    db, organisation, voice_agent_version
):
    url = f"/workflows/agent-versions?ids={voice_agent_version.id}"
    client, token, _ = await _client(organisation)
    (row,) = (await client.get(f"/api/v1/{organisation.id}{url}", token=token)).json()
    assert row["version_id"] == str(voice_agent_version.id)
    assert row["agent_name"] and row["live_version_id"] is None
    other = await factories.OrganisationFactory.create()
    client, token, _ = await _client(other)
    hidden = await client.get(f"/api/v1/{other.id}{url}", token=token)
    assert hidden.json() == []
