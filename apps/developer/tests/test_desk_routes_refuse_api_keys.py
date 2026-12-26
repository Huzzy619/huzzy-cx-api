"""Desk routes serve signed-in people only: no API key may use them.

They check who the person is, not a permission, so a key that reached them
could read conversations or message customers.
"""

from uuid import UUID

import pytest

from apps.developer.models import APIKey
from apps.developer.scopes import PUBLIC_SCOPE_NAMES

pytestmark = [pytest.mark.integration, pytest.mark.security]

ID = UUID(int=1)

DESK_ROUTES = [
    ("GET", f"interactions/{ID}/conversation"),
    ("POST", f"interactions/{ID}/messages"),
    ("POST", f"interactions/{ID}/attachments"),
    ("GET", f"interactions/{ID}/attachments/{ID}"),
    ("GET", "me/preferences"),
    ("PUT", "me/preferences"),
    ("GET", f"workspace/interactions/{ID}/screen-pop"),
    ("POST", f"workspace/interactions/{ID}/wrap-up"),
    ("POST", f"workspace/interactions/{ID}/listen"),
    ("POST", "workspace/presence"),
    ("GET", "workspace/dispositions"),
    ("GET", "workspace/offers"),
    ("POST", f"workspace/offers/{ID}/accept"),
    ("POST", f"workspace/offers/{ID}/reject"),
    ("GET", "workspace/calls/active"),
    ("POST", f"workspace/calls/{ID}/rejoin"),
    ("POST", f"workspace/calls/{ID}/end"),
    ("POST", f"workspace/rings/{ID}/delivered"),
    ("POST", f"interactions/{ID}/hold"),
    ("POST", f"interactions/{ID}/resume"),
    ("GET", f"interactions/{ID}/interventions"),
    ("POST", f"interactions/{ID}/interventions"),
    ("POST", f"interactions/{ID}/takeover"),
    ("PATCH", f"interventions/{ID}"),
    ("DELETE", f"interventions/{ID}"),
    ("GET", "agents/presence"),
    ("PUT", "agents/presence"),
    ("POST", "agents/presence/heartbeat"),
    ("GET", "direct-calls/options"),
    ("GET", "direct-calls/active"),
    ("POST", "direct-calls"),
    ("GET", f"direct-calls/{ID}"),
    ("POST", f"direct-calls/{ID}/end"),
    ("POST", f"direct-calls/{ID}/wrap-up"),
]


@pytest.mark.parametrize(("method", "path"), DESK_ROUTES)
async def test_desk_route_refuses_an_api_key(client, owner, method, path):
    _, secret = await APIKey.agenerate(
        owner.organisation, "Every scope", sorted(PUBLIC_SCOPE_NAMES)
    )
    response = await getattr(client, method.lower())(
        f"/api/v1/{owner.organisation.id}/{path}",
        headers={"Authorization": f"Bearer {secret}"},
    )
    assert response.status_code == 401, response.content


async def test_signed_in_person_still_reaches_the_desk(client, owner):
    response = await client.get(
        f"/api/v1/{owner.organisation.id}/workspace/dispositions",
        headers=owner.headers,
    )
    assert response.status_code == 200, response.content
