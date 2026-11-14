"""Smoke tests for the Unfold backoffice dashboards and admin actions."""

from __future__ import annotations

import pytest
from django.http import HttpRequest
from django.test import RequestFactory
from django.urls import reverse

from apps.common.models import ProviderLog
from backoffice.permissions import can_view, is_staff, is_superuser
from backoffice.sections.catalog import SECTIONS
from testkit.factories import UserFactory


@pytest.fixture
def staff_client(client, db):
    user = UserFactory(email="staff-bo@example.com", is_staff=True)
    client.force_login(user)
    return client


@pytest.fixture
def superuser_client(client, db):
    user = UserFactory(email="super-bo@example.com", is_staff=True)
    user.is_superuser = True
    user.save(update_fields=["is_superuser"])
    client.force_login(user)
    return client


def _request_for(user) -> HttpRequest:
    request = RequestFactory().get("/admin/")
    request.user = user
    return request


@pytest.mark.unit
def test_dashboard_requires_login(client, db):
    response = client.get(reverse("admin:index"))
    assert response.status_code == 302
    assert "/admin/login" in response.url


@pytest.mark.unit
def test_dashboard_renders_for_staff(staff_client):
    response = staff_client.get(reverse("admin:index"))
    assert response.status_code == 200
    assert b"Operations dashboard" in response.content
    assert b"Platform health" in response.content


@pytest.mark.unit
@pytest.mark.parametrize("section", SECTIONS, ids=lambda section: section.slug)
def test_section_dashboard_renders(superuser_client, section):
    response = superuser_client.get(reverse(section.url_name))
    assert response.status_code == 200
    assert section.subtitle.encode() in response.content


@pytest.mark.unit
def test_section_dashboard_hidden_without_permission(staff_client):
    response = staff_client.get(reverse("backoffice-section-billing"))
    assert response.status_code == 403


@pytest.mark.unit
def test_cache_refresh_is_post_only(staff_client):
    url = reverse("backoffice-cache-refresh")
    assert staff_client.get(url).status_code == 405
    response = staff_client.post(url, {"target": "overview", "days": "7"})
    assert response.status_code == 302
    assert response.url.startswith(reverse("admin:index"))


@pytest.mark.unit
def test_sidebar_permission_callables(db):
    staff = UserFactory(email="perm-staff@example.com", is_staff=True)
    superuser = UserFactory(email="perm-super@example.com", is_staff=True)
    superuser.is_superuser = True
    superuser.save(update_fields=["is_superuser"])

    assert is_staff(_request_for(staff)) is True
    assert is_superuser(_request_for(staff)) is False
    assert is_superuser(_request_for(superuser)) is True
    assert can_view("billing.billingpaymentintent")(_request_for(staff)) is False
    assert can_view("billing.billingpaymentintent")(_request_for(superuser)) is True


@pytest.mark.unit
def test_provider_log_retry_is_superuser_only(client, db, monkeypatch):
    log = ProviderLog.objects.create(provider=ProviderLog.Providers.LAGO, kind="wallet")
    url = reverse("admin:common_providerlog_retry_provider_log", args=[log.pk])

    staff = UserFactory(email="retry-staff@example.com", is_staff=True)
    client.force_login(staff)
    assert client.post(url).status_code == 403

    superuser = UserFactory(email="retry-super@example.com", is_staff=True)
    superuser.is_superuser = True
    superuser.save(update_fields=["is_superuser"])
    client.force_login(superuser)
    monkeypatch.setattr(
        "backoffice.control_room.billing_ops.services.enqueue_provider_log_retry",
        lambda log: "task-1",
    )
    allowed = client.post(url)
    assert allowed.status_code in (200, 302)
