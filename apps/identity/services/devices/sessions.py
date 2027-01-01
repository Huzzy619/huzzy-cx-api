"""Device sessions: resolve, expire, issue, and revoke (MOB-BE-12).

Everything here is sync; call it inside a transaction.
"""

import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.common.permissions import permissions_for_role
from apps.common.request_meta import RequestMeta
from apps.identity.models import (
    DeviceSession,
    OrganisationMembership,
    User,
    UserSessionToken,
)
from apps.identity.tokens import (
    generate_refresh_token,
    hash_token,
    issue_access_token,
    refresh_ttl_seconds,
)


@dataclass(frozen=True)
class IssuedSession:
    access: str
    refresh: str
    expires_in: int
    row: dict
    refresh_expires_in: int = 0
    device_created: bool = False


def _short_user_agent(user_agent: str) -> str:
    """A readable browser label for the devices list ("Chrome on macOS")."""

    ua = user_agent or ""
    browser = next(
        (
            name
            for token, name in (
                ("Edg/", "Edge"),
                ("Firefox/", "Firefox"),
                ("Chrome/", "Chrome"),
                ("Safari/", "Safari"),
            )
            if token in ua
        ),
        "Browser",
    )

    system = next(
        (
            name
            for token, name in (
                ("iPhone", "iPhone"),
                ("iPad", "iPad"),
                ("Android", "Android"),
                ("Mac OS X", "macOS"),
                ("Windows", "Windows"),
                ("Linux", "Linux"),
            )
            if token in ua
        ),
        "",
    )

    return f"{browser} on {system}" if system else browser


def resolve_device(
    meta: RequestMeta, *, user: User, organisation_id
) -> tuple[DeviceSession, bool]:
    """The device session for this sign-in (sync; call inside a transaction).

    A phone reuses its live row (matched on the app's install id) so that
    switching organisation or changing the password keeps one device. A browser
    gets a new row per sign-in. Returns ``(device, created)``.
    """

    client = meta.client
    now = timezone.now()

    if client.is_mobile and meta.device_id:
        device = (
            DeviceSession.objects.select_for_update()
            .filter(
                user=user,
                device_id=meta.device_id,
                kind=DeviceSession.Kind.MOBILE,
                revoked_at__isnull=True,
            )
            .order_by("-created_at")
            .first()
        )
        if device is not None:
            device.organisation_id = organisation_id
            device.app_version = client.version or device.app_version
            device.name = meta.device_name or device.name
            device.ip_address = meta.ip
            device.user_agent = meta.user_agent
            device.last_seen_at = now
            device.save(
                update_fields=[
                    "organisation",
                    "app_version",
                    "name",
                    "ip_address",
                    "user_agent",
                    "last_seen_at",
                    "updated_at",
                ]
            )

            return device, False

    device = DeviceSession.objects.create(
        user=user,
        organisation_id=organisation_id,
        kind=DeviceSession.Kind.MOBILE if client.is_mobile else DeviceSession.Kind.WEB,
        platform=client.platform if client.is_mobile and client.platform else "web",
        device_id=meta.device_id or uuid.uuid4().hex,
        name=meta.device_name or _short_user_agent(meta.user_agent),
        app_version=client.version or "",
        user_agent=meta.user_agent,
        ip_address=meta.ip,
        last_seen_at=now,
    )

    return device, True


def touch_device(device: DeviceSession, meta: RequestMeta, *, organisation_id) -> None:
    """Record that an existing device has just refreshed its session."""

    device.last_seen_at = timezone.now()
    device.ip_address = meta.ip
    device.organisation_id = organisation_id

    if meta.client.is_mobile and meta.client.version:
        device.app_version = meta.client.version

    device.save(
        update_fields=[
            "last_seen_at",
            "ip_address",
            "organisation",
            "app_version",
            "updated_at",
        ]
    )


def refresh_expiry(device: DeviceSession):
    """Web: the refresh TTL. Mobile: 30 days sliding, capped 90 days after sign-in."""

    now = timezone.now()

    if device.kind == DeviceSession.Kind.MOBILE:
        sliding = now + timedelta(
            seconds=int(
                getattr(settings, "AUTH_MOBILE_REFRESH_TOKEN_TTL_SECONDS", 30 * 86400)
            )
        )

        absolute = (device.created_at or now) + timedelta(
            seconds=int(
                getattr(settings, "AUTH_MOBILE_SESSION_MAX_AGE_SECONDS", 90 * 86400)
            )
        )
        return min(sliding, absolute)

    return now + timedelta(seconds=refresh_ttl_seconds())


def build_session(
    *,
    meta: RequestMeta,
    user: User,
    membership: OrganisationMembership,
    mfa_verified: bool,
    device: DeviceSession,
    device_created: bool = False,
) -> IssuedSession:
    access = issue_access_token(
        subject=str(user.id),
        organisation_id=str(membership.organisation_id),
        role=membership.role,
        membership_id=str(membership.id),
        scopes=list(permissions_for_role(membership.role)),
        is_service=False,
        extra_claims={"mfa_verified": mfa_verified, "dvc": str(device.id)},
    )

    refresh = generate_refresh_token()
    expires_at = refresh_expiry(device)
    row = {
        "user": user,
        "refresh_token_hash": hash_token(refresh),
        "ip_address": meta.ip,
        "user_agent": meta.user_agent,
        "expires_at": expires_at,
        "organisation_id": membership.organisation_id,
        "membership": membership,
        "device_session": device,
    }

    expires_in = int(getattr(settings, "AUTH_ACCESS_TOKEN_TTL_SECONDS", 900))

    return IssuedSession(
        access=access,
        refresh=refresh,
        expires_in=expires_in,
        row=row,
        refresh_expires_in=max(0, int((expires_at - timezone.now()).total_seconds())),
        device_created=device_created,
    )


def new_device_session(
    meta: RequestMeta,
    *,
    user: User,
    membership: OrganisationMembership,
    mfa_verified: bool,
) -> IssuedSession:
    """Resolve the device and store its new refresh token (sync, in a transaction)."""

    device, created = resolve_device(
        meta, user=user, organisation_id=membership.organisation_id
    )
    issued = build_session(
        meta=meta,
        user=user,
        membership=membership,
        mfa_verified=mfa_verified,
        device=device,
        device_created=created,
    )

    UserSessionToken.objects.create(**issued.row)

    return issued


def revoke_device_family(device: DeviceSession) -> int:
    """Revoke a device and every refresh token it holds (sync, in a transaction)."""

    if device.revoked_at is None:
        device.revoked_at = timezone.now()
        device.save(update_fields=["revoked_at", "updated_at"])
    # Pushes stop at once: delivery skips devices whose session is revoked.
    return UserSessionToken.objects.filter(
        device_session=device, is_revoked=False
    ).update(is_revoked=True)
