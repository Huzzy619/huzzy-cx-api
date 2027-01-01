"""Smoke tests for Django Control Room internal panels."""

import pytest
from django.urls import reverse

from testkit.factories import InteractionFactory, OrganisationFactory, UserFactory


@pytest.fixture
def staff_client(client, db):
    user = UserFactory(email="staff-dcr@example.com", is_staff=True)
    client.force_login(user)
    return client


@pytest.fixture
def superuser_client(client, db):
    user = UserFactory(email="super-dcr@example.com", is_staff=True)
    user.is_superuser = True
    user.save(update_fields=["is_superuser"])
    client.force_login(user)

    return client


PANEL_INDEXES = [
    "dcr_org_console:index",
    "dcr_billing_ops:index",
    "dcr_telephony_ops:index",
    "dcr_platform_health:index",
    "dcr_integrations_ops:index",
]


@pytest.mark.unit
@pytest.mark.parametrize("url_name", [*PANEL_INDEXES, "dj_control_room:index"])
def test_panel_index_requires_auth(client, db, url_name):
    response = client.get(reverse(url_name))
    assert response.status_code == 302
    assert "/admin/login" in response.url


@pytest.mark.unit
@pytest.mark.parametrize("url_name", PANEL_INDEXES)
def test_panel_index_ok_for_staff(staff_client, url_name):
    response = staff_client.get(reverse(url_name))
    assert response.status_code == 200


@pytest.mark.unit
def test_org_console_search_and_detail(staff_client, db):
    org = OrganisationFactory(slug="acme-bank", name="Acme Bank")
    list_response = staff_client.get(reverse("dcr_org_console:index"), {"q": "acme"})
    assert list_response.status_code == 200
    assert b"acme-bank" in list_response.content

    detail_response = staff_client.get(
        reverse("dcr_org_console:detail", kwargs={"org_id": org.id})
    )
    assert detail_response.status_code == 200
    assert b"Acme Bank" in detail_response.content
    assert b"Billing" in detail_response.content


@pytest.mark.unit
def test_org_console_search_helper(db):
    from backoffice.control_room.org_console.services import search_organisations

    OrganisationFactory(slug="zeta-co", name="Zeta")
    OrganisationFactory(slug="alpha-co", name="Alpha")
    results = list(search_organisations("alpha"))
    assert len(results) == 1
    assert results[0].slug == "alpha-co"


@pytest.mark.unit
def test_interaction_investigation(staff_client, db):
    interaction = InteractionFactory()
    response = staff_client.get(
        reverse(
            "dcr_org_console:interaction_detail",
            kwargs={"interaction_id": interaction.id},
        )
    )

    assert response.status_code == 200
    assert str(interaction.id).encode() in response.content


@pytest.mark.unit
def test_interaction_lookup_redirect(staff_client, db):
    interaction = InteractionFactory()
    response = staff_client.get(
        reverse("dcr_org_console:index"),
        {"interaction": str(interaction.id)},
    )
    assert response.status_code == 302
    assert str(interaction.id) in response.url


@pytest.mark.unit
def test_billing_org_filter(staff_client, db):
    org = OrganisationFactory(slug="bill-me")
    response = staff_client.get(reverse("dcr_billing_ops:index"), {"org": org.slug})
    assert response.status_code == 200
    assert b"bill-me" in response.content


@pytest.mark.unit
def test_staff_cannot_redrive_outbox(staff_client, db):
    response = staff_client.post(reverse("dcr_platform_health:outbox_redrive"))
    assert response.status_code == 403


@pytest.mark.unit
def test_superuser_can_redrive_outbox(superuser_client, db, monkeypatch):
    monkeypatch.setattr(
        "backoffice.control_room.platform_health.services.redrive_failed_outbox",
        lambda: 3,
    )
    response = superuser_client.post(reverse("dcr_platform_health:outbox_redrive"))
    assert response.status_code == 302


@pytest.mark.unit
def test_org_lookup_mcp_tool(db):
    from dj_control_room_base.core.panel_tool import PanelToolContext

    from backoffice.control_room.org_console.conf import panel_config
    from backoffice.control_room.org_console.tools import handle_org_lookup

    OrganisationFactory(slug="tool-co", name="Tool Co")
    user = UserFactory(email="agent@example.com", is_staff=True)
    result = handle_org_lookup(
        PanelToolContext(user=user, inputs={"query": "tool"}, config=panel_config)
    )
    assert result.success is True
    assert result.data["organisations"][0]["slug"] == "tool-co"
    assert result.success is True
    assert result.data["organisations"][0]["slug"] == "tool-co"
    assert result.success is True
    assert result.data["organisations"][0]["slug"] == "tool-co"
