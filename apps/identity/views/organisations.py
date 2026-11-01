"""Organisation membership routes."""

from __future__ import annotations

from asgiref.sync import sync_to_async
from ninja import Router

from apps.common.decorators import enforce_authorize
from apps.common.permissions import Permission
from apps.identity.models import OrganisationMembership
from apps.identity.schemas import MembershipOut, UserInviteInput
from apps.identity.services.membership import (
    CurrentOrganisationService,
    InviteMemberService,
    ListMembersService,
    SuspendMemberService,
)
from apps.identity.views.auth import auth_bearer

router = Router(tags=["Identity & Access Management"], auth=auth_bearer)

_MANAGERS = [
    OrganisationMembership.Role.OWNER,
    OrganisationMembership.Role.ADMIN,
]


def membership_out(
    membership: OrganisationMembership, *, token: str | None = None
) -> MembershipOut:
    return MembershipOut(
        id=str(membership.id),
        email=membership.user.email,
        full_name=membership.user.full_name,
        role=membership.role,
        status=membership.status,
        joined_at=membership.joined_at.isoformat() if membership.joined_at else None,
        invitation_token=token,
    )


@router.get("/me", summary="Current organisation")
async def current_organisation(request):
    request.auth.require(Permission.ORGANISATIONS_READ)
    organisation = await CurrentOrganisationService(
        request.auth.organisation_id
    ).process()
    return {
        "id": str(organisation.id),
        "name": organisation.name,
        "slug": organisation.slug,
        "status": organisation.status,
        "country_code": organisation.country_code,
        "default_timezone": organisation.default_timezone,
    }


@router.post(
    "/me/users/invite",
    response=MembershipOut,
    summary="Invite a new user to the organization",
)
async def invite_user(request, payload: UserInviteInput):
    context = await sync_to_async(enforce_authorize)(
        request,
        roles=_MANAGERS,
        permissions=["workforce:manage"],
        allow_service_accounts=False,
    )
    membership = await InviteMemberService(
        request,
        organisation_id=context.organisation_id,
        actor_id=context.user_id or "",
        email=payload.email,
        full_name=payload.full_name,
        role=payload.role,
    ).process()
    return membership_out(membership, token=membership.invitation_token)


@router.get("/me/users", response=list[MembershipOut])
async def list_members(request):
    context = await sync_to_async(enforce_authorize)(
        request,
        roles=_MANAGERS,
        permissions=["workforce:manage"],
        allow_service_accounts=False,
    )
    memberships = await ListMembersService(
        organisation_id=context.organisation_id
    ).process()
    return [membership_out(membership) for membership in memberships]


@router.patch(
    "/me/users/{membership_id}/suspend",
    summary="Suspend an active member and terminate all sessions",
)
async def suspend_user(request, membership_id: str):
    context = await sync_to_async(enforce_authorize)(
        request,
        roles=_MANAGERS,
        permissions=["workforce:manage"],
        allow_service_accounts=False,
    )
    await SuspendMemberService(
        request,
        organisation_id=context.organisation_id,
        actor_id=context.user_id or "",
        membership_id=membership_id,
    ).process()
    return {"status": "suspended"}
