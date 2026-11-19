"""Membership list, invite, accept, switch, and suspend."""

import secrets
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.http import Http404
from django.utils import timezone
from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.audit.repositories import security_audit_event_repository
from apps.billing.models import BillingCustomerLink
from apps.billing.plan_catalog import plan_for_code
from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.common.exceptions import InvalidTransitionError
from apps.common.outbox import write_outbox_event
from apps.identity.models import OrganisationMembership, User
from apps.identity.repositories import (
    membership_repository,
    session_token_repository,
    user_repository,
)
from apps.identity.services import throttle
from apps.identity.services.registration import hash_password, require_strong_password
from apps.identity.services.session import session_or_mfa
from apps.organisations.models import Organisation


def issue_invitation_token() -> str:
    return secrets.token_urlsafe(32)


def _client_meta(request) -> tuple[str | None, str]:
    return request.META.get("REMOTE_ADDR"), request.META.get("HTTP_USER_AGENT", "")


async def _audit_membership(
    request,
    *,
    organisation_id,
    actor_id: str,
    action: str,
    membership: OrganisationMembership,
    payload: dict | None = None,
) -> None:
    ip, ua = _client_meta(request)
    await security_audit_event_repository.acreate(
        organisation_id=organisation_id,
        actor_id=actor_id or "",
        action=action,
        resource_type="OrganisationMembership",
        resource_id=str(membership.id),
        payload=payload or {},
        ip_address=ip,
        user_agent=ua,
    )


async def switch_organisation(request, *, user: User, organisation_id: str) -> dict:
    membership = await membership_repository.aactive_for_user_and_org(
        user=user, organisation_id=organisation_id
    )
    if membership is None or not membership.organisation.is_active:
        raise HttpError(404, "Organisation membership not found.")
    return await session_or_mfa(request, user, membership)


def invitation_expired(membership: OrganisationMembership) -> bool:
    if membership.invited_at is None:
        return False
    ttl = timedelta(days=int(getattr(settings, "INVITATION_TTL_DAYS", 7)))
    return membership.invited_at + ttl < timezone.now()


async def invitation_preview(*, token: str) -> OrganisationMembership:
    membership = await membership_repository.aby_invitation_token(token)
    if membership is None or membership.status != OrganisationMembership.Status.INVITED:
        raise HttpError(404, "Invitation not found.")
    if invitation_expired(membership):
        raise HttpError(410, "This invitation has expired. Ask for a new one.")
    return membership


@atomic_core
def _accept_invitation(
    *, token: str, password_hash: str, full_name: str | None
) -> OrganisationMembership:
    membership = membership_repository.lock_invitation(token)
    if membership is None or membership.status != OrganisationMembership.Status.INVITED:
        raise HttpError(404, "Invitation not found.")
    if invitation_expired(membership):
        raise HttpError(410, "This invitation has expired. Ask for a new one.")
    if not membership.organisation.is_active:
        raise HttpError(401, "Organisation is not active.")
    Organisation.objects.select_for_update().get(pk=membership.organisation_id)
    _assert_seat_available(
        organisation_id=membership.organisation_id,
        excluding_membership_id=membership.id,
    )
    user = membership.user
    user.password = password_hash
    if full_name and full_name.strip():
        user.full_name = full_name.strip()
    if not user.is_active:
        user.is_active = True
    # The invite link was delivered to this inbox.
    if user.email_verified_at is None:
        user.email_verified_at = timezone.now()
    user.save(update_fields=["password", "full_name", "is_active", "email_verified_at"])
    membership.status = OrganisationMembership.Status.ACTIVE
    membership.joined_at = timezone.now()
    membership.invitation_token = None
    membership.save(
        update_fields=["status", "joined_at", "invitation_token", "updated_at"]
    )
    _write_seat_change_event(membership)
    if membership.role == OrganisationMembership.Role.AGENT:
        from apps.common.exceptions import ValidationError
        from apps.workforce.services.workforce import create_agent_profile

        try:
            create_agent_profile(
                organisation=membership.organisation,
                membership=membership,
                team=None,
                max_concurrent_voice=1,
            )
        except ValidationError:
            # Profile may already exist from a prior invite cycle.
            pass
    return membership


async def accept_invitation(
    request,
    *,
    token: str,
    password: str,
    full_name: str | None = None,
) -> dict:
    require_strong_password(password)
    membership = await _accept_invitation(
        token=token,
        password_hash=await hash_password(password),
        full_name=full_name,
    )
    return await session_or_mfa(request, membership.user, membership)


async def load_user(user_id: str) -> User:
    user = await user_repository.aby_id(user_id)
    if user is None:
        raise Http404
    return user


def _write_invited_event(membership: OrganisationMembership, actor_id: str) -> None:
    write_outbox_event(
        organisation=membership.organisation_id,
        aggregate_type="OrganisationMembership",
        aggregate_id=membership.id,
        event_type="membership.invited",
        payload={
            "membership_id": str(membership.id),
            "inviter_id": actor_id or "",
        },
    )


def _assert_seat_available(*, organisation_id, excluding_membership_id=None) -> None:
    plan_code = (
        BillingCustomerLink.objects.filter(organisation_id=organisation_id)
        .values_list("plan_code", flat=True)
        .first()
    )
    limit = plan_for_code(plan_code).max_seats
    if limit is None:
        return
    reserved_seats = OrganisationMembership.objects.filter(
        organisation_id=organisation_id,
        status__in=[
            OrganisationMembership.Status.ACTIVE,
            OrganisationMembership.Status.INVITED,
        ],
    )
    if excluding_membership_id is not None:
        reserved_seats = reserved_seats.exclude(pk=excluding_membership_id)
    if reserved_seats.count() >= limit:
        raise InvalidTransitionError(
            "This plan has no available seats. Upgrade the plan or remove an "
            "existing member invitation.",
            max_seats=limit,
        )


def _write_seat_change_event(membership: OrganisationMembership) -> None:
    write_outbox_event(
        organisation=membership.organisation_id,
        aggregate_type="OrganisationMembership",
        aggregate_id=membership.id,
        event_type="billing.seats_changed",
        payload={
            "membership_id": str(membership.id),
            "membership_status": membership.status,
        },
    )


@atomic_core
def _invite_member(
    *,
    organisation_id,
    actor_id: str,
    email: str,
    full_name: str,
    role: OrganisationMembership.Role,
) -> OrganisationMembership:
    Organisation.objects.select_for_update().get(pk=organisation_id)
    user, _created = User.objects.get_or_create(
        email=email, defaults={"full_name": full_name}
    )
    if not user.full_name and full_name:
        user.full_name = full_name
        user.save(update_fields=["full_name"])

    invitation_token = issue_invitation_token()
    memberships = OrganisationMembership.objects.select_for_update()
    membership, created = memberships.get_or_create(
        organisation_id=organisation_id,
        user=user,
        defaults={
            "role": role,
            "status": OrganisationMembership.Status.INVITED,
            "invited_at": timezone.now(),
            "invitation_token": invitation_token,
        },
    )
    membership.user = user
    if not created and membership.status == OrganisationMembership.Status.ACTIVE:
        raise HttpError(409, "User is already an active member.")
    if not created:
        membership.role = role
        membership.status = OrganisationMembership.Status.INVITED
        membership.invited_at = timezone.now()
        membership.invitation_token = invitation_token
        membership.save(
            update_fields=[
                "role",
                "status",
                "invited_at",
                "invitation_token",
                "updated_at",
            ]
        )
    _assert_seat_available(
        organisation_id=organisation_id,
        excluding_membership_id=membership.id,
    )
    _write_invited_event(membership, actor_id)
    return membership


async def invite_member(
    request,
    *,
    organisation_id,
    actor_id: str,
    email: str,
    full_name: str,
    role: str,
) -> OrganisationMembership:
    try:
        parsed_role = OrganisationMembership.Role(role)
    except ValueError as exc:
        raise HttpError(422, "Invalid role.") from exc
    membership = await _invite_member(
        organisation_id=organisation_id,
        actor_id=actor_id,
        email=email.lower(),
        full_name=full_name,
        role=parsed_role,
    )
    await _audit_membership(
        request,
        organisation_id=organisation_id,
        actor_id=actor_id,
        action=SecurityAuditEvent.Action.USER_INVITED,
        membership=membership,
        payload={"email": email, "role": role},
    )
    return membership


@atomic_core
def _resend_invitation(
    *, organisation_id, actor_id: str, membership_id: str
) -> OrganisationMembership:
    membership = (
        OrganisationMembership.objects.select_for_update()
        .select_related("organisation", "user")
        .filter(pk=membership_id, organisation_id=organisation_id)
        .first()
    )
    if membership is None:
        raise Http404
    if membership.status != OrganisationMembership.Status.INVITED:
        raise HttpError(409, "Only pending invitations can be resent.")
    membership.invitation_token = issue_invitation_token()
    membership.invited_at = timezone.now()
    membership.save(update_fields=["invitation_token", "invited_at", "updated_at"])
    _write_invited_event(membership, actor_id)
    return membership


async def resend_invitation(
    request, *, organisation_id, actor_id: str, membership_id: str
) -> OrganisationMembership:
    await throttle.cooldown(f"invite-resend:{membership_id}", seconds=60)
    membership = await _resend_invitation(
        organisation_id=organisation_id,
        actor_id=actor_id,
        membership_id=membership_id,
    )
    await _audit_membership(
        request,
        organisation_id=organisation_id,
        actor_id=actor_id,
        action=SecurityAuditEvent.Action.USER_INVITED,
        membership=membership,
        payload={"email": membership.user.email, "resent": True},
    )
    return membership


@atomic_core
def _suspend_member(*, organisation_id, membership_id: str) -> OrganisationMembership:
    membership = (
        OrganisationMembership.objects.select_for_update()
        .filter(id=membership_id, organisation_id=organisation_id)
        .first()
    )
    if membership is None:
        raise Http404
    was_active = membership.status == OrganisationMembership.Status.ACTIVE
    membership.status = OrganisationMembership.Status.SUSPENDED
    membership.save(update_fields=["status", "updated_at"])
    if was_active:
        _write_seat_change_event(membership)
    session_token_repository.revoke_for_user_id(membership.user_id)
    return membership


async def suspend_member(
    request, *, organisation_id, actor_id: str, membership_id: str
) -> None:
    membership = await _suspend_member(
        organisation_id=organisation_id, membership_id=membership_id
    )
    await _audit_membership(
        request,
        organisation_id=organisation_id,
        actor_id=actor_id,
        action=SecurityAuditEvent.Action.USER_SUSPENDED,
        membership=membership,
    )


class ListOrganisationsService(BaseService):
    def __init__(self, *, user_id: str):
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any) -> list[OrganisationMembership]:
        return await membership_repository.alist_active_for_user(
            await load_user(self.user_id)
        )


class SwitchOrganisationService(BaseService):
    def __init__(self, request, *, user_id: str, organisation_id: str):
        self.request = request
        self.user_id = user_id
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await switch_organisation(
            self.request,
            user=await load_user(self.user_id),
            organisation_id=self.organisation_id,
        )


class PreviewInvitationService(BaseService):
    def __init__(self, token: str):
        self.token = token

    async def process(self, *args: Any, **kwargs: Any) -> OrganisationMembership:
        return await invitation_preview(token=self.token)


class AcceptInvitationService(BaseService):
    def __init__(self, request, *, token: str, password: str, full_name: str | None):
        self.request = request
        self.token = token
        self.password = password
        self.full_name = full_name

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await accept_invitation(
            self.request,
            token=self.token,
            password=self.password,
            full_name=self.full_name,
        )


class CurrentOrganisationService(BaseService):
    def __init__(self, organisation_id: str):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> Organisation:
        try:
            return await Organisation.objects.aget(pk=self.organisation_id)
        except ObjectDoesNotExist as exc:
            raise Http404 from exc


class InviteMemberService(BaseService):
    def __init__(self, request, **fields: Any):
        self.request = request
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> OrganisationMembership:
        return await invite_member(self.request, **self.fields)


class ResendInvitationService(BaseService):
    def __init__(self, request, **fields: Any):
        self.request = request
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> OrganisationMembership:
        return await resend_invitation(self.request, **self.fields)


class ListMembersService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[OrganisationMembership]:
        return await membership_repository.alist_for_organisation(self.organisation_id)


class SuspendMemberService(BaseService):
    def __init__(self, request, **fields: Any):
        self.request = request
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> None:
        await suspend_member(self.request, **self.fields)
