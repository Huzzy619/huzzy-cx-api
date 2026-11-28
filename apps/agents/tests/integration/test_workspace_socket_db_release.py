"""A workspace socket must not hold a DB connection while it stays open.

Django returns a connection to the pool when an HTTP request finishes; a WebSocket
never "finishes", so a consumer that queried on connect kept a pooled connection
for its whole life. Ten open sockets exhausted DB_POOL_MAX_SIZE=10 and every
request then failed with PoolTimeout.
"""

import pytest
from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.db import connection
from django.test import override_settings

from apps.agents.consumers_workspace import WorkspaceConsumer
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "workspace-socket-db-release-secret"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)


@sync_to_async
def _connection_is_open() -> bool:
    return connection.connection is not None


@pytest.mark.django_db(transaction=True)
@override_settings(**AUTH)
async def test_open_socket_releases_its_db_connection(db, organisation):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.AGENT,
    )
    await factories.AgentProfileFactory.create(
        organisation=organisation, membership=membership
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    socket = WebsocketCommunicator(
        WorkspaceConsumer.as_asgi(), f"/ws/v1/workspace?token={token}"
    )
    connected, _ = await socket.connect(timeout=15)
    assert connected is True
    await socket.receive_json_from()  # presence hello

    assert await _connection_is_open() is False

    await socket.disconnect()
    assert await _connection_is_open() is False
