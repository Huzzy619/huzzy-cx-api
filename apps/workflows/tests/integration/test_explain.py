"""Problems are explained in plain words, with only the fixes that are certain."""

import re
from pathlib import Path

import pytest
from django.test import override_settings

from apps.workflows.models import WorkflowDefinition
from apps.workflows.services.checks import explain as explain_module
from apps.workflows.services.publish import check_document
from apps.workflows.tests.integration.test_publish_checks import _with
from apps.workflows.tests.integration.test_s12_workflows import _edge, _graph, _node
from apps.workflows.tests.integration.test_s20_canvas import AUTH, _base, _client, _line
from testkit import factories

pytestmark = pytest.mark.integration

SERVICES = Path(explain_module.__file__).parent


async def _problems(organisation, document, severity="error"):
    found = await check_document(organisation_id=organisation.id, document=document)
    return [item for item in found if item["severity"] == severity]


def test_every_check_has_an_explanation():
    source = (SERVICES / "graph.py").read_text()
    codes = set(re.findall(r'code="(\w+)"', source))
    codes |= {"trigger_missing", "trigger_extra", "filter_invalid", "rule_invalid"}
    codes |= set(
        re.findall(r'^\s+"(\w+)",$', (SERVICES / "references.py").read_text(), re.M)
    )
    assert len(codes) > 35
    assert codes == set(explain_module.WORDS)


def test_the_words_are_for_people():
    every = [*explain_module.WORDS.values(), *explain_module._UNAVAILABLE.values()]
    for words in every:
        text = f"{words.title} {words.detail} {words.fix}"
        text = text.replace("{step}", "").replace("{about}", "")
        assert not re.search(r"\w_\w|\bnodes?\b|\bedges?\b|state\.", text), text
        assert "{" not in text


async def test_a_queue_saved_under_the_wrong_name_is_one_problem_with_one_fix(
    db, organisation
):
    centre = await factories.ContactCentreFactory.create(organisation=organisation)
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=centre, name="General"
    )
    document = _with(_node("s", "human", queue_id=str(queue.id)))

    (problem,) = await _problems(organisation, document)

    assert problem["title"] == "Customers handed over here would reach nobody"

    assert problem["actions"] == [
        {
            "kind": "set",
            "label": "Use General",
            "node_id": "s",
            "config": {"queue_id": "", "queue": str(queue.id)},
        }
    ]


@pytest.mark.parametrize("why", ["another workspace", "switched off", "gone"])
async def test_a_queue_that_cannot_be_used_is_never_offered(db, organisation, why):
    owner = (
        await factories.OrganisationFactory.create()
        if why == "another workspace"
        else organisation
    )

    centre = await factories.ContactCentreFactory.create(organisation=owner)
    queue = await factories.QueueFactory.create(
        organisation=owner,
        contact_centre=centre,
        name="Secret",
        is_active=why != "switched off",
    )

    saved = "old" if why == "gone" else str(queue.id)

    found = await _problems(organisation, _with(_node("s", "human", queue_id=saved)))

    assert [item["code"] for item in found] == ["setting_unread", "queue_missing"]
    assert found[1]["actions"] == []
    assert "Secret" not in str(found)


async def test_a_step_that_does_nothing_can_be_removed_unless_paths_split(
    db, organisation
):
    document = _with(_node("s", "verify", method="otp"))
    (problem,) = await _problems(organisation, document)
    assert [action["kind"] for action in problem["actions"]] == ["remove_step"]

    document["nodes"].append(_node("other", "end", outcome="failed"))
    document["edges"].append(_edge("3", "s", "other"))
    (problem,) = await _problems(organisation, document)
    assert problem["actions"] == []


async def test_advice_about_a_step_that_must_go_is_left_out(db, organisation):
    document = _graph(
        [
            _node("start", "trigger", event="campaign.dial"),
            _node("s", "verify", method="otp"),
            _node("end", "end", outcome="resolved"),
        ],
        [_edge("1", "start", "s"), _edge("2", "s", "end")],
    )
    assert await _problems(organisation, document, "warning") == []


async def test_an_unpublished_agent_is_named_and_linked(
    db, organisation, voice_agent_version
):
    step = _node("s", "agent", agent_version_id=str(voice_agent_version.id))
    agent = voice_agent_version.voice_agent
    (problem,) = await _problems(organisation, _with(step))
    assert problem["title"] == f"{agent.name} isn't published yet"
    assert problem["actions"][0]["href"] == f"/app/designer/voice-agents/{agent.id}"


async def test_step_names_with_braces_and_quotes_are_shown_as_typed(db, organisation):
    step = _node("s", "human")
    step["data"]["label"] = 'Desk {step} "A"'
    (problem,) = await _problems(organisation, _with(step))
    assert '“Desk {step} "A"”' in problem["detail"]


@override_settings(**AUTH)
async def test_checking_unsaved_edits_saves_nothing(db, organisation):
    client, token, _ = await _client(organisation)
    base = _base(organisation)
    created = await client.post(
        f"{base}/definitions", json={"name": "Calls", "draft": _line()}, token=token
    )
    path = f"{base}/definitions/{created.json()['id']}"

    empty = {"nodes": [], "edges": []}
    response = await client.post(f"{path}/check", json=empty, token=token)

    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert {item["code"] for item in response.json()["issues"]} == {
        "trigger_missing",
        "end_missing",
    }
    row = await WorkflowDefinition.objects.aget(pk=created.json()["id"])
    assert len(row.draft_json["nodes"]) == len(_line()["nodes"])

    other = await factories.OrganisationFactory.create()
    stranger, stranger_token, _ = await _client(other)
    hidden = await stranger.post(
        f"{_base(other)}/definitions/{row.id}/check", json=empty, token=stranger_token
    )
    assert hidden.status_code == 404
