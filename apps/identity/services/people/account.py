"""Profile and password changes for the signed-in person."""

from django.utils import timezone

from apps.audit.models import SecurityAuditEvent
from apps.audit.services.security import record_security_event
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.request_meta import RequestMeta, request_meta
from apps.identity.models import OrganisationMembership, User
from apps.identity.repositories import session_token_repository
from apps.identity.services.devices.sessions import IssuedSession, new_device_session
from apps.identity.services.events import stage_user_event
from apps.identity.services.sign_in.registration import (
    hash_password,
    require_strong_password,
)
from apps.identity.services.sign_in.session import (
    load_principal,
    log_access,
    tokens_payload,
)


async def update_profile(
    *,
    user_id: str | None,
    full_name: str | None,
    phone_number: str | None,
) -> User:
    user = await load_principal(user_id)
    if user is None:
        raise NotFoundError("Not found.")

    fields: list[str] = []

    if full_name is not None:
        cleaned = full_name.strip()
        if not cleaned:
            raise ValidationError("Name is required.")

        user.full_name = cleaned
        fields.append("full_name")

    if phone_number is not None:
        user.phone_number = phone_number.strip() or None
        fields.append("phone_number")

    if fields:
        await user.asave(update_fields=[*fields, "updated_at"])

    return user


@atomic_core
def _apply_password_change(
    meta: RequestMeta, *, user: User, password_hash: str, membership_id: str | None
) -> IssuedSession:
    membership = (
        OrganisationMembership.objects.select_related("organisation")
        .filter(
            id=membership_id,
            user_id=user.id,
            status=OrganisationMembership.Status.ACTIVE,
        )
        .first()
    )
    if membership is None:
        raise NotFoundError("Not found.")

    user.password = password_hash
    user.last_login_at = timezone.now()
    user.save(update_fields=["password", "last_login_at"])
    # Every other device is signed out; this one gets a fresh session.
    session_token_repository.revoke_for_user_id(user.id)
    issued = new_device_session(
        meta, user=user, membership=membership, mfa_verified=True
    )

    stage_user_event(
        user,
        "auth.password_changed",
        organisation_id=membership.organisation_id,
        meta=meta,
    )

    return issued


async def change_password(
    request,
    *,
    user_id: str | None,
    membership_id: str | None,
    current_password: str,
    new_password: str,
) -> dict:
    user = await load_principal(user_id)
    if user is None or not await user.acheck_password(current_password):
        raise ValidationError("Current password is incorrect.")

    require_strong_password(new_password)

    if current_password == new_password:
        raise ValidationError("Choose a different password.")

    meta = request_meta(request)
    issued = await _apply_password_change(
        meta,
        user=user,
        password_hash=await hash_password(new_password),
        membership_id=membership_id,
    )

    organisation_id = issued.row["organisation_id"]
    log_access(
        event="auth.session.issued",
        meta=meta,
        organisation_id=organisation_id,
        user_id=user.id,
    )

    await record_security_event(
        organisation_id=organisation_id,
        actor_id=str(user.id),
        action=SecurityAuditEvent.Action.PASSWORD_CHANGED,
        meta=meta,
    )

    return await tokens_payload(
        access=issued.access,
        refresh=issued.refresh,
        expires_in=issued.expires_in,
        user=user,
        refresh_expires_in=issued.refresh_expires_in,
    )
