"""Organisation membership routes."""

from ninja import Router
from ninja.pagination import paginate

from apps.common.decorators import aenforce_authorize
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import require_permission
from apps.identity.models import OrganisationMembership
from apps.identity.schemas import MembershipOut, OrganisationUpdate, UserInviteInput
from apps.identity.services.membership import (
    CurrentOrganisationService,
    InviteMemberService,
    ListMembersService,
    ResendInvitationService,
    SuspendMemberService,
)
from apps.identity.utils import (
    apply_organisation_update,
    membership_out,
    organisation_body,
)
from apps.identity.views.auth import auth_bearer

router = Router(tags=["Identity & Access Management"], auth=auth_bearer)

_MANAGERS = [
    OrganisationMembership.Role.OWNER,
    OrganisationMembership.Role.ADMIN,
]


@router.get("/me", summary="Current organisation")
@require_permission(Permission.ORGANISATIONS_READ)
async def current_organisation(request):
    organisation = await CurrentOrganisationService(
        request.auth.organisation_id
    ).process()
    return organisation_body(organisation)


@router.patch("/me", summary="Update the current organisation")
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def update_organisation(request, payload: OrganisationUpdate):
    organisation = await apply_organisation_update(
        request.auth.organisation_id, payload
    )
    return organisation_body(organisation)


@router.post(
    "/me/users/invite",
    response=MembershipOut,
    summary="Invite a new user to the organization",
)
async def invite_user(request, payload: UserInviteInput):
    context = await aenforce_authorize(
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


@router.post(
    "/me/users/{membership_id}/invite/resend",
    response=MembershipOut,
    summary="Resend a pending invitation with a fresh link",
)
async def resend_invite(request, membership_id: str):
    context = await aenforce_authorize(
        request,
        roles=_MANAGERS,
        permissions=["workforce:manage"],
        allow_service_accounts=False,
    )
    membership = await ResendInvitationService(
        request,
        organisation_id=context.organisation_id,
        actor_id=context.user_id or "",
        membership_id=membership_id,
    ).process()
    return membership_out(membership, token=membership.invitation_token)


@router.get("/me/users", response=list[MembershipOut])
@paginate(PageEnvelope)
async def list_members(request):
    context = await aenforce_authorize(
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
    context = await aenforce_authorize(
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
