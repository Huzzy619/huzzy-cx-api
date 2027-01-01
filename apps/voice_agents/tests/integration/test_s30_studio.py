"""S30: draft autosave, versions, diff, rollback and lint over the API."""

import pytest
from django.test import override_settings

from apps.voice_agents.models import VoiceAgentVersion
from apps.voice_agents.services.studio.drafts import diff_configs, lint_config
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "s30-studio-test-secret-32-bytes!"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)
BASE = {"greeting": "Hello, how can I help?", "system_prompt": "Be helpful."}


async def _client(organisation, role="owner"):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return AuthenticatedTestAsyncClient(token=token)


@pytest.fixture
def agent(db, organisation, contact_centre):
    return factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre, name="Studio"
    )


def _url(org, agent, tail=""):
    return f"/api/v1/{org.id}/voice-agents/{agent.id}{tail}"


@override_settings(**AUTH)
async def test_autosave_edits_one_draft_and_is_idempotent(db, organisation, agent):
    client = await _client(organisation)
    first = await client.patch(
        _url(organisation, agent, "/draft"), json={"config": BASE}
    )
    assert first.status_code == 200, first.content
    body = first.json()
    assert body["draft"]["version"] == 1 and body["saved"] is True
    assert body["live"] is None  # the editor says "not published yet"

    again = await client.patch(
        _url(organisation, agent, "/draft"),
        json={"config": BASE, "base_hash": body["draft_hash"]},
    )
    assert again.json()["saved"] is False
    assert again.json()["draft_hash"] == body["draft_hash"]

    edited = await client.patch(
        _url(organisation, agent, "/draft"),
        json={"config": BASE | {"greeting": "Hi!"}, "base_hash": body["draft_hash"]},
    )
    assert edited.json()["draft"]["id"] == body["draft"]["id"]
    assert await VoiceAgentVersion.objects.filter(voice_agent=agent).acount() == 1


@override_settings(**AUTH)
async def test_stale_autosave_conflicts(db, organisation, agent):
    client = await _client(organisation)
    first = (
        await client.patch(_url(organisation, agent, "/draft"), json={"config": BASE})
    ).json()
    await client.patch(
        _url(organisation, agent, "/draft"),
        json={"config": BASE | {"greeting": "Tab A"}, "base_hash": first["draft_hash"]},
    )
    stale = await client.patch(
        _url(organisation, agent, "/draft"),
        json={"config": BASE | {"greeting": "Tab B"}, "base_hash": first["draft_hash"]},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "draft_conflict"


@override_settings(**AUTH)
async def test_publish_then_changes_ahead_versions_diff_and_rollback(
    db, organisation, agent
):
    client = await _client(organisation)
    await client.patch(
        _url(organisation, agent, "/draft"),
        json={"config": BASE | {"system_prompt": "Line one\nLine two"}},
    )
    assert (await client.post(_url(organisation, agent, "/publish"))).status_code == 200

    state = (
        await client.patch(
            _url(organisation, agent, "/draft"),
            json={"config": BASE | {"system_prompt": "Line one\nLine 2"}},
        )
    ).json()

    assert state["draft"]["version"] == 2
    assert state["live"]["version"] == 1
    assert state["changes_ahead"] == 1
    assert (await client.post(_url(organisation, agent, "/publish"))).status_code == 200

    diff = (await client.get(_url(organisation, agent, "/versions/1/diff/2"))).json()
    [change] = diff["changes"]
    assert change["field"] == "system_prompt"
    assert {"op": "remove", "text": "Line two"} in change["lines"]
    assert {"op": "add", "text": "Line 2"} in change["lines"]

    rolled = await client.post(
        _url(organisation, agent, "/rollback"), json={"version": "1"}
    )
    assert rolled.status_code == 200, rolled.content
    assert rolled.json()["version"] == 3
    assert rolled.json()["config"]["system_prompt"] == "Line one\nLine two"

    versions = (await client.get(_url(organisation, agent, "/versions"))).json()
    assert [v["version"] for v in versions] == [3, 2, 1]
    assert versions[0]["is_live"] and versions[0]["source_version"] == 1

    again = await client.post(
        _url(organisation, agent, "/rollback"), json={"version": "3"}
    )
    assert again.status_code == 400  # already live


@override_settings(**AUTH)
async def test_agents_cannot_autosave(db, organisation, agent):
    client = await _client(organisation, role="agent")
    response = await client.patch(
        _url(organisation, agent, "/draft"), json={"config": BASE}
    )
    assert response.status_code == 403


def test_diff_ignores_empty_vs_missing_and_defaults():
    assert diff_configs({"voice": None, "tools": []}, {}) == []
    base = {"greeting": "Hi"}
    explicit = base | {
        "speech_config": {"responsiveness": 5},
        "call_security_config": {"sensitive_data_masking": False},
        "recording_required": False,
    }

    assert diff_configs(base, explicit) == []
    [change] = diff_configs(base, base | {"speech_config": {"responsiveness": 7}})
    assert change["field"] == "speech_config.responsiveness"


def test_lint_rules():
    items = lint_config(
        config={
            "greeting": " ".join(["word"] * 40),
            "mode": "voice",
            "system_prompt": "Use get_support_case to look things up.",
            "tools": [],
            "integration_tools": ["refund"],
        },
        integration_tools={"refund": {"action_tier": "write", "hra_code": ""}},
        covered_tools=set(),
    )

    keys = {row["key"] for row in items}
    assert "no_escalation" in keys
    assert "greeting_too_long" in keys
    assert "prompt_disabled_tool:get_support_case" in keys
    assert "ungated_mutating_tool:refund" in keys
    assert "tool_uncovered:refund" in keys
    ok = lint_config(
        config={"greeting": "Hi", "tools": ["request_human_handoff"]},
        covered_tools={"request_human_handoff"},
    )
    assert ok == []


@override_settings(**AUTH)
async def test_agents_overview_columns(db, organisation, agent):
    client = await _client(organisation)
    await client.patch(_url(organisation, agent, "/draft"), json={"config": BASE})
    await client.post(_url(organisation, agent, "/publish"))
    await client.patch(
        _url(organisation, agent, "/draft"), json={"config": BASE | {"greeting": "Yo"}}
    )
    rows = (await client.get(f"/api/v1/{organisation.id}/suite/agents")).json()
    [row] = [r for r in rows if r["id"] == str(agent.id)]
    assert row["live_version"] == 1 and row["has_draft"] is True
    assert row["changes_ahead"] == 1
    assert row["suite_status"] == "never_run" and row["channels"] == 0
