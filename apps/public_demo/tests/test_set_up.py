"""The set-up command: four safe, live agents, and safe to run again."""

from io import StringIO

import pytest
from django.core.management import call_command

from apps.contact_centres.models import Queue
from apps.identity.models import OrganisationMembership
from apps.integrations.models import KnowledgeDocument
from apps.public_demo.models import DemoAgent
from apps.public_demo.services.safety import demo_problems
from apps.voice_agents.models import VoiceAgentVersion

pytestmark = pytest.mark.integration


def _run(tmp_path) -> str:
    page = tmp_path / "index.mdx"
    page.write_text('---\ntitle: "Hello"\n---\n<Card>Kora answers calls.</Card>\n')
    out = StringIO()
    call_command("set_up_public_demo", docs=tmp_path, stdout=out)

    return out.getvalue()


def test_it_puts_four_safe_agents_live(db, tmp_path):
    _run(tmp_path)
    agents = list(DemoAgent.objects.select_related("voice_agent__active_version"))
    assert [agent.slug for agent in agents] == ["kora", "bank", "delivery", "clinic"]

    for agent in agents:
        assert agent.voice_agent and agent.voice_agent.active_version
        assert demo_problems(agent.voice_agent.active_version.config) == []


async def test_visitors_see_them_without_any_other_step(db, tmp_path, api):
    from asgiref.sync import sync_to_async

    await sync_to_async(_run)(tmp_path)

    assert [agent["name"] for agent in await api().agents()] == [
        "Kora",
        "Bank",
        "Delivery",
        "Clinic",
    ]


def test_the_hidden_workspace_has_no_people_and_no_queue(db, tmp_path):
    _run(tmp_path)
    workspace = DemoAgent.objects.get(slug="bank").voice_agent.organisation
    assert not Queue.objects.filter(organisation=workspace).exists()
    assert not OrganisationMembership.objects.filter(organisation=workspace).exists()


def test_running_it_twice_adds_nothing(db, tmp_path):
    _run(tmp_path)
    _run(tmp_path)
    assert DemoAgent.objects.count() == 4
    assert VoiceAgentVersion.objects.count() == 4


def test_it_keeps_what_staff_changed_or_deleted(db, tmp_path):
    _run(tmp_path)
    DemoAgent.objects.filter(slug="bank").update(greeting="Hello, new bank.")
    DemoAgent.objects.get(slug="clinic").delete()
    _run(tmp_path)
    assert not DemoAgent.objects.filter(slug="clinic").exists()
    bank = DemoAgent.objects.get(slug="bank")
    assert bank.voice_agent.active_version.config["greeting"] == "Hello, new bank."


def test_the_receptionist_learns_the_docs_without_markup(db, tmp_path):
    _run(tmp_path)
    page = KnowledgeDocument.objects.get(title="Kora docs: Hello")
    assert page.content == "Kora answers calls."


def test_it_works_while_billing_is_down_and_says_so(db, tmp_path):
    assert "Plans could not be read" in _run(tmp_path)
