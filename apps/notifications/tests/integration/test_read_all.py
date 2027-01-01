"""POST /notifications/read-all marks only the caller's unread items (S25, RT-30)."""

from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.identity.models import OrganisationMembership
from apps.notifications.models import NotificationInboxItem
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "notifications-read-all-test-secret"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)


@override_settings(**AUTH)
async def test_read_all_marks_only_the_callers_items(db, organisation):
    me = await factories.UserFactory.create()
    other = await factories.UserFactory.create()
    for user in (me, other):
        await factories.MembershipFactory.create(
            organisation=organisation, user=user, role=OrganisationMembership.Role.OWNER
        )

    expires = timezone.now() + timedelta(days=7)
    for user in (me, me, other):
        await NotificationInboxItem.objects.acreate(
            organisation=organisation, user=user, title="t", expires_at=expires
        )

    token = await aissue_hs256_token(
        subject=str(me.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    client = AuthenticatedTestAsyncClient(token=token)

    response = await client.post(f"/api/v1/{organisation.id}/notifications/read-all")
    assert response.status_code == 200
    assert response.json() == {"marked": 2}
    unread_me = NotificationInboxItem.objects.filter(user=me, read_at__isnull=True)
    unread_other = NotificationInboxItem.objects.filter(
        user=other, read_at__isnull=True
    )
    assert await unread_me.acount() == 0
    assert await unread_other.acount() == 1
