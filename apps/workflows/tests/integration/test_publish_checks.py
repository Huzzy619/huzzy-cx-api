"""Publishing refuses what points at something missing, off or not published."""

from decimal import Decimal

import pytest

from apps.actions.models import HighRiskActionDefinition
from apps.common.exceptions import InvalidTransitionError
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.workflows.models import WorkflowDefinitionVersion
from apps.workflows.services import publish
from apps.workflows.services.checks.graph import blocking
from apps.workflows.services.checks.references import reference_issues
from apps.workflows.tests.integration.test_s12_workflows import (
    _definition,
    _edge,
    _graph,
    _node,
)
from testkit import factories

pytestmark = pytest.mark.integration


def _with(step):
    edges = [_edge("1", "start", step["id"]), _edge("2", step["id"], "end")]

    if step["data"]["kind"] == "agent":
        edges[1]["label"] = "fallback"

    return _graph(
        [
            _node("start", "trigger", event="interaction.completed"),
            step,
            _node("end", "end", outcome="resolved"),
        ],
        edges,
    )


async def _publish(organisation, document):
    definition = await _definition(organisation)
    await publish.save_draft(
        organisation_id=organisation.id, definition_id=definition.id, document=document
    )
    result = await publish.publish_definition(
        organisation_id=organisation.id, definition_id=definition.id, user_id=None
    )

    return definition, result


async def _codes(organisation, step):
    found = await reference_issues(
        organisation_id=organisation.id, document=_with(step)
    )
    assert all(i["severity"] == "error" and i["node_id"] == "s" for i in found)
    return [item["code"] for item in found]


async def _refused(organisation, step, code):
    definition, result = await _publish(organisation, _with(step))
    assert result["ok"] is False
    assert code in [item.get("code") for item in result["issues"]]
    assert not any(item["severity"] == "info" for item in result["issues"])
    assert not await WorkflowDefinitionVersion.objects.filter(
        definition=definition
    ).aexists()


async def test_publish_refuses_an_unpublished_agent(
    db, organisation, voice_agent_version
):
    voice_agent_version.status = "draft"
    await voice_agent_version.asave()
    step = _node("s", "agent", agent_version_id=voice_agent_version.id)
    await _refused(organisation, step, "agent_not_published")


async def test_publish_refuses_another_workspaces_agent(db, voice_agent_version):
    other = await factories.OrganisationFactory.create()
    step = _node("s", "agent", agent_version_id=voice_agent_version.id)
    assert await _codes(other, step) == ["agent_not_found"]


async def test_publish_refuses_another_workspaces_queue(
    db, organisation, contact_centre
):
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    step = _node("s", "human", queue=queue.id)
    assert await _codes(organisation, step) == []
    other = await factories.OrganisationFactory.create()
    await _refused(other, step, "queue_not_found")
    assert await _codes(organisation, _node("s", "human", queue="general")) == [
        "queue_not_found"
    ]
    queue.is_active = False
    await queue.asave(update_fields=["is_active"])
    assert await _codes(organisation, step) == ["queue_switched_off"]


async def test_an_action_must_be_switched_on_and_connected(db, organisation):
    source = await IntegrationSource.objects.acreate(
        organisation=organisation,
        name="bank",
        source_type=IntegrationSource.SourceType.OPENAPI,
        base_url="http://bank.test",
        status=IntegrationSource.Status.CONNECTED,
    )

    tool = await ToolDefinition.objects.acreate(
        organisation=organisation,
        source=source,
        name="get_balance",
        status=ToolDefinition.Status.ENABLED,
    )

    step = _node("s", "action", operation="get_balance")
    assert await _codes(organisation, step) == []
    tool.status = ToolDefinition.Status.DISABLED
    await tool.asave()
    assert await _codes(organisation, step) == ["action_unavailable"]
    assert await _codes(organisation, _node("s", "action", operation="nope")) == [
        "action_unavailable"
    ]


async def test_an_approval_needs_a_policy_that_allows_it(db, organisation):
    async def codes(action, amount="10"):
        return await _codes(
            organisation, _node("s", "approval", action=action, amount=amount)
        )

    # Refund is made with its defaults on first use.
    assert await codes("refund") == []
    assert await codes("refund", "500000.01") == ["approval_amount_too_high"]
    assert await codes("write_off") == ["approval_policy_not_found"]
    policy = await HighRiskActionDefinition.objects.acreate(
        organisation=organisation, code="write_off", maximum_amount=Decimal("50")
    )
    assert await codes("write_off") == ["approval_policy_people_only"]
    policy.allow_ai_initiation = True
    await policy.asave()
    assert await codes("write_off") == []
    assert await codes("write_off", "51") == ["approval_amount_too_high"]


async def test_existing_live_version_is_untouched_by_new_checks(
    db, organisation, contact_centre
):
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    definition, result = await _publish(
        organisation, _with(_node("s", "human", queue=queue.id))
    )
    assert result["ok"] is True
    await publish.create_draft_from_version(
        organisation_id=organisation.id, definition_id=definition.id, version=1
    )

    await publish.save_draft(
        organisation_id=organisation.id,
        definition_id=definition.id,
        document=_with(_node("s", "human", queue_id=queue.id)),
    )

    refused = await publish.publish_definition(
        organisation_id=organisation.id, definition_id=definition.id, user_id=None
    )
    assert blocking(refused["issues"])
    await definition.arefresh_from_db()
    live = await WorkflowDefinitionVersion.objects.aget(definition=definition)
    assert definition.active_version_id == live.id
    assert definition.status == "active"


async def test_a_draft_changed_during_the_checks_is_not_published(
    db, organisation, monkeypatch
):
    real = publish.check_document

    async def changed_meanwhile(*, organisation_id, document):
        issues = await real(organisation_id=organisation_id, document=document)

        await publish.save_draft(
            organisation_id=organisation_id,
            definition_id=definition.id,
            document=_graph([], []),
        )
        return issues

    definition = await _definition(organisation)
    await publish.save_draft(
        organisation_id=organisation.id,
        definition_id=definition.id,
        document=_with(_node("s", "timer", seconds="1")),
    )

    monkeypatch.setattr(publish, "check_document", changed_meanwhile)

    with pytest.raises(InvalidTransitionError):
        await publish.publish_definition(
            organisation_id=organisation.id, definition_id=definition.id, user_id=None
        )
