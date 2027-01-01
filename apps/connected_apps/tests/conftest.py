"""A person, their workspace, and the sign-in request an AI app would start."""

import base64
import hashlib

import pytest
from asgiref.sync import async_to_sync

from testkit import factories

CLIENT_SECRET = "test-mcp-client-secret-0123456789abcdef"
REDIRECT_URI = "https://mcp.test/auth/callback"
VERIFIER = "v" * 64


def challenge(verifier: str = VERIFIER) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def basic(secret: str = CLIENT_SECRET, client_id: str = "kora-mcp") -> dict[str, str]:
    raw = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


@pytest.fixture(autouse=True)
def mcp_settings(settings):
    settings.MCP_CLIENT_SECRET = CLIENT_SECRET
    settings.MCP_PUBLIC_URL = "https://mcp.test"


@pytest.fixture
def member(db):
    """An owner of a workspace that has connected apps turned on."""

    from apps.connected_apps.models import ConnectedAppsSetting

    membership = async_to_sync(factories.MembershipFactory.create)(role="owner")
    ConnectedAppsSetting.objects.create(
        organisation_id=membership.organisation_id, enabled=True
    )

    return membership


def as_member(membership) -> dict:
    return {
        "user_id": membership.user_id,
        "organisation_id": membership.organisation_id,
        "membership_id": membership.id,
        "role": membership.role,
    }


def sign_in_request(**changes) -> dict:
    return {
        "response_type": "code",
        "client_id": "kora-mcp",
        "redirect_uri": REDIRECT_URI,
        "state": "txn-1",
        "code_challenge": challenge(),
        "code_challenge_method": "S256",
        **changes,
    }
