"""Staff run the demo from the admin pages alone."""

import pytest
from django.urls import reverse

from apps.integrations.models import KnowledgeDocument
from apps.public_demo.models import DemoAgent, DemoSettings
from apps.public_demo.services.setup import add_starting_agents

pytestmark = pytest.mark.integration


@pytest.fixture
def staff(client, django_user_model, settings):
    settings.SECURE_SSL_REDIRECT = False

    client.force_login(
        django_user_model.objects.create_superuser(
            email="staff@example.com", password="Str0ng-pass!"
        )
    )
    return client


def _form(agent: DemoAgent, **changes) -> dict:
    facts = list(agent.facts.all())
    data = {
        "slug": agent.slug,
        "name": agent.name,
        "business": agent.business,
        "description": agent.description,
        "suggestions": "\n".join(agent.suggestions),
        "voice": agent.voice,
        "greeting": agent.greeting,
        "instructions": agent.instructions,
        "position": agent.position,
        "is_active": "on",
        "facts-TOTAL_FORMS": len(facts),
        "facts-INITIAL_FORMS": len(facts),
    }

    for place, fact in enumerate(facts):
        data[f"facts-{place}-id"] = fact.pk
        data[f"facts-{place}-demo_agent"] = agent.pk
        data[f"facts-{place}-title"] = fact.title
        data[f"facts-{place}-content"] = fact.content

    return {**data, **changes}


def _save(client, agent, callbacks, **changes):
    url = reverse("admin:public_demo_demoagent_change", args=[agent.pk])

    with callbacks(execute=True):
        response = client.post(url, _form(agent, **changes))

    assert response.status_code == 302, response.context["errors"]


def test_saving_an_agent_puts_the_change_live(
    db, staff, django_capture_on_commit_callbacks
):
    add_starting_agents.sync()
    bank = DemoAgent.objects.get(slug="bank")
    _save(
        staff,
        bank,
        django_capture_on_commit_callbacks,
        greeting="Good day.",
        **{"facts-0-content": "The card is blue."},
    )

    bank.refresh_from_db()
    assert bank.voice_agent.active_version.config["greeting"] == "Good day."
    source = bank.voice_agent.active_version.config["knowledge_source_ids"][0]
    known = KnowledgeDocument.objects.filter(source_id=source)
    assert known.filter(content="The card is blue.").count() == 1
    assert known.count() == bank.facts.count()


def test_a_removed_fact_is_forgotten(db, staff, django_capture_on_commit_callbacks):
    add_starting_agents.sync()
    bank = DemoAgent.objects.get(slug="bank")
    title = bank.facts.first().title
    _save(staff, bank, django_capture_on_commit_callbacks)
    assert KnowledgeDocument.objects.filter(title=title).exists()
    _save(staff, bank, django_capture_on_commit_callbacks, **{"facts-0-DELETE": "on"})
    assert not KnowledgeDocument.objects.filter(title=title).exists()


def test_the_settings_open_as_one_page_and_save(db, staff):
    page = staff.get(reverse("admin:public_demo_demosettings_changelist"), follow=True)
    assert page.status_code == 200
    row = DemoSettings.objects.get()
    assert row.is_on

    staff.post(
        reverse("admin:public_demo_demosettings_change", args=[row.pk]),
        {
            "max_call_seconds": 120,
            "calls_per_visitor": 2,
            "calls_at_once": 4,
            "calls_per_day": 50,
        },
    )

    saved = DemoSettings.load()
    assert (saved.is_on, saved.max_call_seconds) == (False, 120)


def test_the_list_says_what_visitors_can_reach(db, staff):
    add_starting_agents.sync()
    page = staff.get(reverse("admin:public_demo_demoagent_changelist"))
    assert "getting ready" in page.content.decode()
