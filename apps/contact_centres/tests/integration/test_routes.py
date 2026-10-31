"""Contact-centre route smoke tests."""

from __future__ import annotations

import pytest
from django.test import Client, override_settings

from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.tokens import issue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "contact-centre-route-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


def _headers(*, user, organisation_id) -> dict[str, str]:
    token = issue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation_id),
        secret=SECRET,
    )
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@override_settings(**AUTH_SETTINGS)
def test_admin_can_create_and_list_contact_centre(db):
    organisation = factories.OrganisationFactory()
    user = factories.UserFactory()
    factories.MembershipFactory(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.ADMIN,
    )
    client = Client()
    headers = _headers(user=user, organisation_id=organisation.id)

    created = client.post(
        "/api/v1/contact-centres/",
        data={"name": "Lagos Voice", "timezone": "Africa/Lagos"},
        content_type="application/json",
        **headers,
    )
    assert created.status_code == 201, created.content
    centre_id = created.json()["id"]

    listed = client.get("/api/v1/contact-centres/", **headers)
    assert listed.status_code == 200
    assert any(row["id"] == centre_id for row in listed.json())
