"""Plain wording for imported tools: what people read, kept apart from the code name."""

import pytest

from apps.identity.models import OrganisationMembership
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.integrations.services.sources import wording
from apps.integrations.services.sources.discovery import DiscoveredTool, sync_catalog
from apps.integrations.tests.integration.test_integrations_api import _member

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


async def _tool(organisation, name="freezeCard", **fields) -> ToolDefinition:
    source = await IntegrationSource.objects.acreate(
        organisation=organisation, name=f"Bank {name}", source_type="openapi"
    )
    return await ToolDefinition.objects.acreate(
        organisation=organisation,
        source=source,
        name=name,
        description="Freeze a card by id",
        **fields,
    )


async def test_wording_is_saved_without_touching_what_the_agent_uses(organisation):
    call = await _member(organisation)
    tool = await _tool(organisation, action_tier="write")
    saved = await call(
        "PATCH",
        f"/sources/{tool.source_id}/tools/{tool.id}",
        json={"display_name": " Freeze a card ", "summary": "Stops a lost card."},
    )

    assert saved.status_code == 200, saved.content
    body = saved.json()
    assert body["display_name"] == "Freeze a card"
    assert body["summary"] == "Stops a lost card."
    assert body["name"] == "freezeCard"
    assert body["description"] == "Freeze a card by id"
    assert body["action_tier"] == "write"
    assert body["classification_locked"] is False


async def test_wording_too_long_is_refused(organisation):
    call = await _member(organisation)
    tool = await _tool(organisation)
    refused = await call(
        "PATCH",
        f"/sources/{tool.source_id}/tools/{tool.id}",
        json={"display_name": "x" * 81},
    )

    assert refused.status_code == 422


@pytest.mark.django_db(transaction=True)
def test_rediscovery_keeps_wording(db):
    from asgiref.sync import async_to_sync

    from testkit import factories

    organisation = async_to_sync(factories.OrganisationFactory.create)()
    tool = async_to_sync(_tool)(
        organisation, display_name="Freeze a card", summary="Stops a lost card."
    )
    sync_catalog(
        tool.source,
        [
            DiscoveredTool(
                name="freezeCard",
                description="New text",
                speech_hint="",
                input_schema={},
            )
        ],
    )

    tool.refresh_from_db()
    assert tool.description == "New text"
    assert tool.display_name == "Freeze a card"
    assert tool.summary == "Stops a lost card."


async def test_suggestion_falls_back_to_readable_wording(organisation, monkeypatch):
    monkeypatch.setattr(wording, "chat_model_configured", lambda: False)
    call = await _member(organisation)
    tool = await _tool(organisation, name="getRecentTransactions")
    drafted = await call(
        "POST", f"/sources/{tool.source_id}/tools/{tool.id}/suggest-wording"
    )
    assert drafted.status_code == 200, drafted.content
    assert drafted.json() == {
        "display_name": "Get recent transactions",
        "summary": "Freeze a card by id",
    }
    await tool.arefresh_from_db()
    assert tool.display_name == ""


async def test_suggestion_uses_the_model_and_survives_its_failure(
    organisation, monkeypatch
):
    class Model:
        fail = False

        async def ainvoke(self, messages):
            if self.fail:
                raise RuntimeError("down")
            return wording.Wording(
                display_name="Freeze a card", summary="Stops a lost card."
            )

    monkeypatch.setattr(wording, "chat_model_configured", lambda: True)
    monkeypatch.setattr(wording, "build_chat_model", lambda **_: Model())
    monkeypatch.setattr(wording, "structured_model", lambda model, _schema: model)
    call = await _member(organisation)
    tool = await _tool(organisation)
    path = f"/sources/{tool.source_id}/tools/{tool.id}/suggest-wording"
    assert (await call("POST", path)).json()["summary"] == "Stops a lost card."
    Model.fail = True
    assert (await call("POST", path)).json()["display_name"] == "Freeze card"


async def test_labels_are_for_any_member_of_this_organisation(organisation):
    from testkit import factories

    other = await factories.OrganisationFactory.create()
    await _tool(organisation, display_name="Freeze a card")
    await _tool(organisation, name="getInvoice")
    await _tool(other, name="secretTool", display_name="Secret")
    call = await _member(organisation, role=OrganisationMembership.Role.AGENT)
    labels = await call("GET", "/tool-labels")
    assert labels.status_code == 200, labels.content
    assert labels.json() == [{"name": "freezeCard", "label": "Freeze a card"}]
