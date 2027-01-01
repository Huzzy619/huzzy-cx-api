"""Signing an AI app in: the approval, the code, and the tokens it buys."""

import threading
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.db import connection
from django.utils import timezone

from apps.connected_apps.models import (
    ConnectCode,
    ConnectedApp,
    ConnectedAppsSetting,
    ConnectRefreshToken,
)
from apps.connected_apps.services import grants, tokens
from apps.connected_apps.tests.conftest import (
    REDIRECT_URI,
    VERIFIER,
    as_member,
    basic,
    sign_in_request,
)
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.django_db, pytest.mark.security]


async def approve(membership, **changes):
    client = AuthenticatedTestAsyncClient()
    return await client.post(
        f"/{membership.organisation_id}/connected-apps/connect/approve",
        json=sign_in_request(**changes),
        **as_member(membership),
    )


async def code_for(membership) -> str:
    response = await approve(membership)
    assert response.status_code == 200, response.content
    return parse_qs(urlsplit(response.json()["redirect_to"]).query)["code"][0]


async def token_request(headers=None, **form):
    client = AuthenticatedTestAsyncClient()
    return await client.post(
        "/connect/token", data=None, POST=form, headers=headers or basic()
    )


async def redeem(code, headers=None, **changes):
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI,
        "code_verifier": VERIFIER,
        **changes,
    }
    return await token_request(headers, **form)


async def refresh(token, headers=None):
    return await token_request(headers, grant_type="refresh_token", refresh_token=token)


# --- approval -----------------------------------------------------------------


async def test_approval_sends_the_person_back_with_a_code_and_their_state(member):
    response = await approve(member)
    target = urlsplit(response.json()["redirect_to"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == REDIRECT_URI
    assert parse_qs(target.query)["state"] == ["txn-1"]


@pytest.mark.parametrize(
    "changes",
    [
        {"redirect_uri": "https://evil.test/auth/callback"},
        {"redirect_uri": REDIRECT_URI + "/"},
        {"redirect_uri": REDIRECT_URI + "?next=x"},
        {"client_id": "someone-else"},
        {"response_type": "token"},
        {"code_challenge_method": "plain"},
        {"code_challenge": ""},
    ],
)
async def test_a_request_that_is_not_ours_is_refused(member, changes):
    response = await approve(member, **changes)
    assert response.status_code == 400
    assert await ConnectCode.objects.acount() == 0


async def test_approval_is_refused_while_the_workspace_switch_is_off(member):
    await ConnectedAppsSetting.objects.aupdate(enabled=False)
    assert (await approve(member)).status_code == 403


async def test_the_switch_is_off_until_someone_turns_it_on(member):
    await ConnectedAppsSetting.objects.all().adelete()
    assert (await approve(member)).status_code == 403


async def test_check_says_what_the_person_would_be_sharing(member):
    client = AuthenticatedTestAsyncClient()
    response = await client.post(
        f"/{member.organisation_id}/connected-apps/connect/check",
        json=sign_in_request(),
        **as_member(member),
    )

    body = response.json()
    assert response.status_code == 200, response.content
    assert body["enabled"] is True
    assert body["can_read"] and body["can_draft"]
    assert body["cancel_url"].startswith(REDIRECT_URI + "?error=access_denied")


# --- the code -----------------------------------------------------------------


async def test_a_code_buys_tokens_and_nothing_secret_is_stored(member):
    code = await code_for(member)
    response = await redeem(code)
    body = response.json()
    assert response.status_code == 200, response.content
    assert body["token_type"] == "Bearer"
    assert response["Cache-Control"] == "no-store"
    stored = await ConnectCode.objects.aget()
    refresh_row = await ConnectRefreshToken.objects.aget()
    assert code != stored.code_hash
    assert body["refresh_token"] != refresh_row.token_hash


async def test_a_code_works_once(member):
    code = await code_for(member)
    assert (await redeem(code)).status_code == 200
    again = await redeem(code)
    assert (again.status_code, again.json()["error"]) == (400, "invalid_grant")


async def test_a_code_lasts_sixty_seconds(member):
    code = await code_for(member)
    row = await ConnectCode.objects.aget()
    assert row.expires_at <= timezone.now() + timedelta(seconds=60)
    await ConnectCode.objects.aupdate(expires_at=timezone.now())
    assert (await redeem(code)).json()["error"] == "invalid_grant"


@pytest.mark.parametrize(
    "changes",
    [
        {"redirect_uri": "https://mcp.test/other"},
        {"code_verifier": "w" * 64},
        {"code_verifier": ""},
        {"code": "made-up"},
    ],
)
async def test_the_wrong_address_or_verifier_buys_nothing(member, changes):
    code = await code_for(member)
    response = await redeem(**{"code": code, **changes})
    assert (response.status_code, response.json()["error"]) == (400, "invalid_grant")
    assert await ConnectRefreshToken.objects.acount() == 0


@pytest.mark.parametrize("headers", [basic("wrong"), basic(client_id="x"), {"X": "y"}])
async def test_only_our_server_may_use_the_token_endpoint(member, headers):
    code = await code_for(member)
    response = await redeem(code, headers)
    assert (response.status_code, response.json()["error"]) == (401, "invalid_client")


async def test_the_endpoint_is_closed_when_no_secret_is_configured(member, settings):
    code = await code_for(member)
    settings.MCP_CLIENT_SECRET = ""
    assert (await redeem(code, basic(""))).status_code == 401


async def test_an_unknown_grant_type_is_refused(member):
    response = await token_request(grant_type="password")
    assert response.json()["error"] == "unsupported_grant_type"


# --- the access token ----------------------------------------------------------


async def test_the_token_acts_as_the_person_with_the_role_they_have_now(member):
    body = (await redeem(await code_for(member))).json()
    grant = await grants.principal_for_token(body["access_token"])
    assert grant is not None
    assert grant.principal.role == "owner"
    member.role = "agent"
    await member.asave(update_fields=["role"])
    grant = await grants.principal_for_token(body["access_token"])
    assert grant is not None
    assert grant.principal.role == "agent"
    assert not grant.principal.has_permission("billing:read")


async def _suspend(member):
    member.status = "suspended"
    await member.asave(update_fields=["status"])


async def _deactivate_user(member):
    member.user.is_active = False
    await member.user.asave(update_fields=["is_active"])


async def _close_workspace(member):
    member.organisation.status = "suspended"
    await member.organisation.asave(update_fields=["status"])


async def _switch_off(member):
    await ConnectedAppsSetting.objects.aupdate(enabled=False)


async def _disconnect(member):
    await ConnectedApp.objects.aupdate(revoked_at=timezone.now())


@pytest.mark.parametrize(
    "change", [_suspend, _deactivate_user, _close_workspace, _switch_off, _disconnect]
)
async def test_access_stops_at_once_for_both_tokens(member, change):
    body = (await redeem(await code_for(member))).json()
    await change(member)
    assert await grants.principal_for_token(body["access_token"]) is None
    assert (await refresh(body["refresh_token"])).json()["error"] == "invalid_grant"


async def test_a_connected_app_token_is_refused_by_the_normal_api(member):
    body = (await redeem(await code_for(member))).json()
    client = AuthenticatedTestAsyncClient(token=body["access_token"])
    for path in ("/auth/me", f"/{member.organisation_id}/interactions"):
        assert (await client.get(path)).status_code == 401


async def test_a_normal_session_token_is_refused_for_connected_apps(member):
    from apps.identity.tokens import issue_access_token

    session = issue_access_token(
        subject=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role="owner",
    )

    assert await grants.principal_for_token(session) is None
    assert await grants.principal_for_token("not-a-token") is None


# --- refresh --------------------------------------------------------------------


async def test_refreshing_replaces_the_refresh_token(member):
    first = (await redeem(await code_for(member))).json()
    second = (await refresh(first["refresh_token"])).json()
    assert second["refresh_token"] != first["refresh_token"]
    assert await grants.principal_for_token(second["access_token"]) is not None


async def test_a_duplicate_moments_later_is_refused_but_harmless(member):
    first = (await redeem(await code_for(member))).json()
    second = (await refresh(first["refresh_token"])).json()
    assert (await refresh(first["refresh_token"])).json()["error"] == "invalid_grant"
    assert await grants.principal_for_token(second["access_token"]) is not None


async def test_an_old_refresh_token_used_again_disconnects_the_app(member):
    first = (await redeem(await code_for(member))).json()
    second = (await refresh(first["refresh_token"])).json()
    await ConnectRefreshToken.objects.filter(used_at__isnull=False).aupdate(
        used_at=timezone.now() - timedelta(seconds=tokens.REUSE_GRACE_SECONDS + 1)
    )
    assert (await refresh(first["refresh_token"])).json()["error"] == "invalid_grant"
    assert await grants.principal_for_token(second["access_token"]) is None
    assert (await refresh(second["refresh_token"])).json()["error"] == "invalid_grant"


async def test_an_app_can_hand_its_access_back(member):
    body = (await redeem(await code_for(member))).json()
    client = AuthenticatedTestAsyncClient()
    response = await client.post(
        "/connect/revoke", POST={"token": body["refresh_token"]}, headers=basic()
    )
    assert response.status_code == 200
    assert await grants.principal_for_token(body["access_token"]) is None


# --- two requests at once ---------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["code", "refresh"])
def test_only_one_of_many_simultaneous_requests_wins(kind):
    from asgiref.sync import async_to_sync

    from testkit import factories

    member = async_to_sync(factories.MembershipFactory.create)(role="owner")
    ConnectedAppsSetting.objects.create(
        organisation_id=member.organisation_id, enabled=True
    )
    secret = async_to_sync(code_for)(member)

    if kind == "refresh":
        secret = async_to_sync(redeem)(secret).json()["refresh_token"]

    start = threading.Barrier(6)
    results = []

    def attempt():
        try:
            start.wait()
            if kind == "code":
                results.append(
                    tokens.redeem_code.sync(
                        code=secret, redirect_uri=REDIRECT_URI, verifier=VERIFIER
                    )
                )
            else:
                results.append(tokens.rotate_refresh_token.sync(token=secret))
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt) for _ in range(6)]
    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join()

    assert len(results) == 6
    assert len([issued for issued in results if issued is not None]) == 1
