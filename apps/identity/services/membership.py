"""Membership list, invite, accept, switch, and suspend."""

from __future__ import annotations

import secrets
from typing import Any

from asgiref.sync import sync_to_async
from django.db import transaction
from django.http import Http404
from django.utils import timezone
from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.audit.repositories import security_audit_event_repository
from apps.common.base_service import BaseService
from apps.identity.models import OrganisationMembership, User
from apps.identity.repositories import (
    membership_repository,
    session_token_repository,
    user_repository,
)
from apps.identity.services.registration import require_strong_password
from apps.identity.services.session import session_or_mfa
from apps.organisations.repositories import organisation_repository


def issue_invitation_token() -> str:
    return secrets.token_urlsafe(32)


def _client_meta(request) -> tuple[str | None, str]:
    return request.META.get("REMOTE_ADDR"), request.META.get("HTTP_USER_AGENT", "")


def list_user_organisations(*, user: User) -> list[OrganisationMembership]:
    return membership_repository.list_active_for_user(user)


def switch_organisation(request, *, user: User, organisation_id: str) -> dict:
    membership = membership_repository.active_for_user_and_org(
        user=user, organisation_id=organisation_id
    )
    if membership is None or not membership.organisation.is_active:
        raise HttpError(404, "Organisation membership not found.")
    return session_or_mfa(request, user, membership)


def invitation_preview(*, token: str) -> OrganisationMembership:
    membership = membership_repository.by_invitation_token(token)
    if membership is None or membership.status != OrganisationMembership.Status.INVITED:
        raise HttpError(404, "Invitation not found.")
    return membership


def accept_invitation(
    request,
    *,
    token: str,
    password: str,
    full_name: str | None = None,
) -> dict:
    require_strong_password(password)
    with transaction.atomic():
        membership = membership_repository.lock_invitation(token)
        if (
            membership is None
            or membership.status != OrganisationMembership.Status.INVITED
        ):
            raise HttpError(404, "Invitation not found.")
        if not membership.organisation.is_active:
            raise HttpError(401, "Organisation is not active.")
        user = membership.user
        user.set_password(password)
        if full_name and full_name.strip():
            user.full_name = full_name.strip()
        if not user.is_active:
            user.is_active = True
        user.save(update_fields=["password", "full_name", "is_active"])
        membership.status = OrganisationMembership.Status.ACTIVE
        membership.joined_at = timezone.now()
        membership.invitation_token = None
        membership.save(
            update_fields=["status", "joined_at", "invitation_token", "updated_at"]
        )
    return session_or_mfa(request, user, membership)


def load_user(user_id: str) -> User:
    user = user_repository.filter_first(id=user_id)
    if user is None:
        raise Http404
    return user


def load_organisation(organisation_id: str):
    from django.core.exceptions import ObjectDoesNotExist

    try:
        return organisation_repository.get(pk=organisation_id)
    except ObjectDoesNotExist as exc:
        raise Http404 from exc


def invite_member(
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

    user, _created = user_repository.get_or_create(
        email=email.lower(),
        defaults={"full_name": full_name},
    )
    if not user.full_name and full_name:
        user.full_name = full_name
        user.save(update_fields=["full_name"])

    invitation_token = issue_invitation_token()
    membership, created = membership_repository.get_or_create(
        organisation_id=organisation_id,
        user=user,
        defaults={
            "role": parsed_role,
            "status": OrganisationMembership.Status.INVITED,
            "invited_at": timezone.now(),
            "invitation_token": invitation_token,
        },
    )
    if not created and membership.status == OrganisationMembership.Status.ACTIVE:
        raise HttpError(409, "User is already an active member.")

    if not created:
        membership.role = parsed_role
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

    ip, ua = _client_meta(request)
    security_audit_event_repository.create(
        organisation_id=organisation_id,
        actor_id=actor_id or "",
        action=SecurityAuditEvent.Action.USER_INVITED,
        resource_type="OrganisationMembership",
        resource_id=str(membership.id),
        payload={"email": email, "role": role},
        ip_address=ip,
        user_agent=ua,
    )
    return membership


def list_members(*, organisation_id) -> list[OrganisationMembership]:
    return membership_repository.list_for_organisation(organisation_id)


def suspend_member(
    request, *, organisation_id, actor_id: str, membership_id: str
) -> None:
    membership = membership_repository.in_organisation(
        membership_id=membership_id,
        organisation_id=organisation_id,
    )
    if membership is None:
        raise Http404
    membership.status = OrganisationMembership.Status.SUSPENDED
    membership.save(update_fields=["status", "updated_at"])
    session_token_repository.revoke_for_user(membership.user)
    ip, ua = _client_meta(request)
    security_audit_event_repository.create(
        organisation_id=organisation_id,
        actor_id=actor_id or "",
        action=SecurityAuditEvent.Action.USER_SUSPENDED,
        resource_type="OrganisationMembership",
        resource_id=str(membership.id),
        ip_address=ip,
        user_agent=ua,
    )


class ListOrganisationsService(BaseService):
    def __init__(self, *, user_id: str):
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any) -> list[OrganisationMembership]:
        def _run():
            return list_user_organisations(user=load_user(self.user_id))

        return await sync_to_async(_run)()


class SwitchOrganisationService(BaseService):
    def __init__(self, request, *, user_id: str, organisation_id: str):
        self.request = request
        self.user_id = user_id
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        def _run():
            return switch_organisation(
                self.request,
                user=load_user(self.user_id),
                organisation_id=self.organisation_id,
            )

        return await sync_to_async(_run)()


class PreviewInvitationService(BaseService):
    def __init__(self, token: str):
        self.token = token

    async def process(self, *args: Any, **kwargs: Any) -> OrganisationMembership:
        return await sync_to_async(invitation_preview)(token=self.token)


class AcceptInvitationService(BaseService):
    def __init__(self, request, *, token: str, password: str, full_name: str | None):
        self.request = request
        self.token = token
        self.password = password
        self.full_name = full_name

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(accept_invitation)(
            self.request,
            token=self.token,
            password=self.password,
            full_name=self.full_name,
        )


class CurrentOrganisationService(BaseService):
    def __init__(self, organisation_id: str):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any):
        return await sync_to_async(load_organisation)(self.organisation_id)


class InviteMemberService(BaseService):
    def __init__(self, request, **fields: Any):
        self.request = request
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> OrganisationMembership:
        return await sync_to_async(invite_member)(self.request, **self.fields)


class ListMembersService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[OrganisationMembership]:
        return await sync_to_async(list_members)(organisation_id=self.organisation_id)


class SuspendMemberService(BaseService):
    def __init__(self, request, **fields: Any):
        self.request = request
        self.fields = fields

    async def process(self, *args: Any, **kwargs: Any) -> None:
        await sync_to_async(suspend_member)(self.request, **self.fields)
