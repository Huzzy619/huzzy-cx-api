"""Codes and tokens for our MCP server, Kora's only client here.

A code or refresh token is claimed by one ``UPDATE ... WHERE used_at IS NULL``,
so of any number of simultaneous requests exactly one gets tokens.
"""

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta

from django.utils import timezone

from apps.common.db import atomic_core
from apps.connected_apps.models import ConnectCode, ConnectedApp, ConnectRefreshToken
from apps.connected_apps.repositories import (
    connect_code_repository,
    connect_refresh_token_repository,
    connected_app_repository,
)
from apps.identity.tokens import hash_token, issue_access_token

TOKEN_KIND = "connected_app"
CODE_SECONDS = 60
# The app is looked up on every request, so a longer life here delays nothing.
ACCESS_SECONDS = 60 * 60
REFRESH_LIFE = timedelta(days=30)
# Two copies of our MCP server may refresh at the same moment. The second is
# refused; only a later reuse means a stolen token. FastMCP allows the same.
REUSE_GRACE_SECONDS = 60
USED_TOKENS_KEPT = timedelta(days=7)


@dataclass(frozen=True)
class IssuedTokens:
    access_token: str
    refresh_token: str
    expires_in: int
    refresh_expires_in: int


async def create_code(
    app: ConnectedApp, *, redirect_uri: str, code_challenge: str
) -> str:
    now = timezone.now()
    await connect_code_repository.adelete(expires_at__lt=now - timedelta(days=1))
    code = secrets.token_urlsafe(32)
    await connect_code_repository.acreate(
        app=app,
        code_hash=hash_token(code),
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        expires_at=now + timedelta(seconds=CODE_SECONDS),
    )

    return code


@atomic_core
def redeem_code(*, code: str, redirect_uri: str, verifier: str) -> IssuedTokens | None:
    """Tokens for a good code, or None. Any reason for None looks the same."""

    now = timezone.now()
    row = connect_code_repository.filter_first(code_hash=hash_token(code))
    if (
        row is None
        or row.redirect_uri != redirect_uri
        or not _verifier_matches(verifier, row.code_challenge)
    ):
        return None

    claimed = ConnectCode.objects.filter(
        pk=row.pk, used_at__isnull=True, expires_at__gt=now
    ).update(used_at=now)
    app = connected_app_repository.working(row.app_id).first() if claimed else None
    if app is None:
        return None

    ConnectedApp.objects.filter(pk=app.pk).update(connected_at=now)
    return _issue(app)


@atomic_core
def rotate_refresh_token(*, token: str) -> IssuedTokens | None:
    """New tokens for a refresh token, which stops working."""

    now = timezone.now()
    row = connect_refresh_token_repository.filter_first(token_hash=hash_token(token))
    if row is None:
        return None

    claimed = ConnectRefreshToken.objects.filter(
        pk=row.pk, used_at__isnull=True, expires_at__gt=now
    ).update(used_at=now)
    if not claimed:
        if row.used_at and row.used_at < now - timedelta(seconds=REUSE_GRACE_SECONDS):
            revoke(row.app_id)
        return None

    app = connected_app_repository.working(row.app_id).first()
    if app is None:
        # Give the token back: the workspace switch may be turned on again.
        ConnectRefreshToken.objects.filter(pk=row.pk).update(used_at=None)
        return None

    ConnectRefreshToken.objects.filter(
        app=app, used_at__lt=now - USED_TOKENS_KEPT
    ).delete()
    return _issue(app)


async def revoke_by_token(token: str) -> None:
    """The app's holder gave its access up."""

    row = await connect_refresh_token_repository.afilter_first(
        token_hash=hash_token(token)
    )
    if row is not None:
        await ConnectedApp.objects.filter(
            pk=row.app_id, revoked_at__isnull=True
        ).aupdate(revoked_at=timezone.now())


def revoke(app_id) -> None:
    ConnectedApp.objects.filter(pk=app_id, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )


def _issue(app: ConnectedApp) -> IssuedTokens:
    refresh_token = secrets.token_urlsafe(32)
    connect_refresh_token_repository.create(
        app=app,
        token_hash=hash_token(refresh_token),
        expires_at=timezone.now() + REFRESH_LIFE,
    )

    # The subject is the app, not the person: nothing that reads a user's
    # session token can mistake this for one.
    access_token = issue_access_token(
        subject=f"{TOKEN_KIND}:{app.pk}",
        organisation_id=str(app.organisation_id),
        ttl_seconds=ACCESS_SECONDS,
        extra_claims={"token_kind": TOKEN_KIND, "app_id": str(app.pk)},
    )

    return IssuedTokens(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=ACCESS_SECONDS,
        refresh_expires_in=int(REFRESH_LIFE.total_seconds()),
    )


def _verifier_matches(verifier: str, challenge: str) -> bool:
    digest = hashlib.sha256(verifier.encode()).digest()
    expected = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return hmac.compare_digest(expected.encode(), challenge.encode())
