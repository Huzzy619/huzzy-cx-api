"""Who a connected app is acting for, asked on every request it makes."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from django.utils import timezone

from apps.common.permissions import permissions_for_role
from apps.common.security import SecurityContext
from apps.connected_apps.repositories import connected_app_repository
from apps.connected_apps.services.tokens import TOKEN_KIND
from apps.identity.tokens import TokenError, decode_access_token

LAST_USED_EVERY = timedelta(minutes=1)


@dataclass(frozen=True)
class Grant:
    app_id: str
    app_name: str
    timezone: str
    principal: SecurityContext
    expires_at: datetime


async def principal_for_token(token: str) -> Grant | None:
    """The person behind a connected app's token, with their role as it is now.

    None when the token isn't one of ours, or its access has ended.
    """

    try:
        claims = decode_access_token(token)
    except TokenError:
        return None

    if claims.get("token_kind") != TOKEN_KIND:
        return None

    app = await connected_app_repository.working(claims["app_id"]).afirst()
    if app is None:
        return None

    member = app.membership
    return Grant(
        app_id=str(app.pk),
        app_name=app.name,
        timezone=app.organisation.default_timezone,
        principal=SecurityContext(
            user_id=str(member.user_id),
            organisation_id=str(app.organisation_id),
            membership_id=str(member.pk),
            role=member.role,
            scopes=list(permissions_for_role(member.role)),
        ),
        expires_at=datetime.fromtimestamp(claims["exp"], tz=UTC),
    )


async def record_use(app_id: str) -> None:
    await connected_app_repository.atouch(
        app_id, before=timezone.now() - LAST_USED_EVERY
    )


async def record_name(app_id: str, name: str) -> None:
    """Keep the name the app gave itself. Anyone can pick any name, so it is
    only ever shown as plain text."""

    printable = "".join(char for char in name if char.isprintable()).strip()
    await connected_app_repository.filter(pk=app_id).aupdate(name=printable[:120])
