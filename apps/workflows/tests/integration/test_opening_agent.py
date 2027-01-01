"""The attached workflow decides who answers, once per conversation."""

import json

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.campaigns.services.dialling.engine import _reserve_attempt
from apps.messaging.services.conversation import ingest
from apps.messaging.tests.integration.test_s08_messaging import (
    META_PAYLOAD,
    _meta_channel,
)
from apps.telephony.tests.integration.test_livekit_ingress import (
    RecordingControl,
    _body,
    _did,
    _post,
    livekit_settings,  # noqa: F401
)
from apps.voice_agents.models import VoiceSession
from apps.workflows.models import (
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowRun,
)
from apps.workflows.tests.integration.test_s12_workflows import _edge, _graph, _node
from testkit import factories

pytestmark = pytest.mark.integration


async def _agent_version(organisation, contact_centre, name):
    agent = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre, name=name
    )
    return await factories.VoiceAgentVersionFactory.create(
        voice_agent=agent, status="published"
    )


async def _live(organisation, version, *, fork=False, event="inbound.voice"):
    """A workflow already live, whatever today's checks would say about it."""

    nodes = [
        _node("start", "trigger", event=event),
        _node("wait", "timer", seconds="0"),
        _node("talk", "agent", agent_version_id=version.id, channel="voice"),
        _node("end", "end"),
    ]

    edges = [
        _edge("1", "start", "wait"),
        _edge("2", "wait", "talk"),
        _edge("3", "talk", "end", "fallback"),
    ]

    if fork:
        edges.append(_edge("4", "wait", "end"))

    definition = await WorkflowDefinition.objects.acreate(
        organisation=organisation, name="Calls", status="active"
    )
    definition.active_version = await WorkflowDefinitionVersion.objects.acreate(
        definition=definition,
        version_int=1,
        dag_json=_graph(nodes, edges),
        published_at=timezone.now(),
    )

    await definition.asave()

    return definition


async def _call(organisation, contact_centre, monkeypatch, *, number_agent, workflow):
    """Rings a number and returns the agent the room was told to use."""

    control = RecordingControl()
    monkeypatch.setattr(
        "apps.telephony.services.ingress.livekit.get_livekit_control", lambda: control
    )
    did = await _did(organisation, contact_centre)
    did.voice_agent_version = number_agent
    did.workflow_definition = workflow
    await did.asave()
    response = await _post(
        _body(event="participant_joined", kind="SIP", event_id="evt")
    )
    assert response.status_code == 200, response.content
    session = await VoiceSession.objects.aget(organisation=organisation)
    told = control.metadata[-1][1]["voice_agent_version_id"]
    assert told == str(session.voice_agent_version_id)

    return told


async def test_attached_workflow_decides_who_answers(
    livekit_settings,  # noqa: F811
    db,
    organisation,
    contact_centre,
    monkeypatch,
):
    number = await _agent_version(organisation, contact_centre, "Number")
    ada = await _agent_version(organisation, contact_centre, "Ada")
    answered = await _call(
        organisation,
        contact_centre,
        monkeypatch,
        number_agent=number,
        workflow=await _live(organisation, ada),
    )

    assert answered == str(ada.id)


async def test_number_agent_answers_when_the_workflow_has_none(
    livekit_settings,  # noqa: F811
    db,
    organisation,
    contact_centre,
    monkeypatch,
):
    number = await _agent_version(organisation, contact_centre, "Number")
    ada = await _agent_version(organisation, contact_centre, "Ada")
    answered = await _call(
        organisation,
        contact_centre,
        monkeypatch,
        number_agent=number,
        workflow=await _live(organisation, ada, fork=True),
    )

    assert answered == str(number.id)


async def test_campaign_dials_with_the_workflow_agent(
    db, organisation, contact_centre, channel_connection
):
    own = await _agent_version(organisation, contact_centre, "Own")
    ada = await _agent_version(organisation, contact_centre, "Ada")

    campaign = await factories.OutboundCampaignFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        voice_agent=own.voice_agent,
        voice_agent_version=own,
    )

    async def dialled_with():
        plan = await sync_to_async(_reserve_attempt)(
            organisation=organisation,
            connection=channel_connection,
            target_number="+2348000000001",
            campaign=campaign,
        )
        return plan.metadata["voice_agent_version_id"]

    assert await dialled_with() == str(own.id)
    campaign.workflow_definition = await _live(organisation, ada, event="campaign.dial")
    await campaign.asave()
    assert await dialled_with() == str(ada.id)


async def _message(channel, message_id):
    payload = json.loads(json.dumps(META_PAYLOAD))
    value = payload["entry"][0]["changes"][0]["value"]
    value["messages"][0]["id"] = message_id
    result = await ingest.handle_webhook(
        channel_id=channel.id, headers={}, body=json.dumps(payload).encode()
    )
    assert result["accepted"] == 1


@pytest.fixture
def chat(settings):
    settings.TEMPORAL_WORKFLOWS = "celery"
    settings.DEBUG = True
    settings.META_APP_SECRET = ""


async def _attached_channel(organisation, contact_centre):
    await factories.BillingCustomerLinkFactory.create(
        organisation=organisation, plan_code="kora_business_monthly"
    )
    ada = await _agent_version(organisation, contact_centre, "Ada")
    channel = await _meta_channel(organisation, contact_centre, name="WA")
    channel.workflow_definition = await _live(
        organisation, ada, event="inbound.message"
    )
    await channel.asave()

    return channel


async def test_second_message_reuses_the_open_run(
    chat, db, organisation, contact_centre
):
    channel = await _attached_channel(organisation, contact_centre)
    await _message(channel, "wamid.1")
    await _message(channel, "wamid.2")
    assert await WorkflowRun.objects.filter(organisation=organisation).acount() == 1


async def test_a_finished_run_allows_a_new_one(chat, db, organisation, contact_centre):
    channel = await _attached_channel(organisation, contact_centre)
    await _message(channel, "wamid.1")
    await WorkflowRun.objects.filter(organisation=organisation).aupdate(
        status="succeeded"
    )
    await _message(channel, "wamid.2")
    assert await WorkflowRun.objects.filter(organisation=organisation).acount() == 2
