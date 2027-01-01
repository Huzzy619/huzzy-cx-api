"""Organisation membership routes."""

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.common.decorators import aenforce_authorize
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import require_permission
from apps.identity.cache import members_cache, organisation_cache
from apps.identity.models import OrganisationMembership
from apps.identity.schemas import (
    MembershipOut,
    OrganisationOut,
    OrganisationUpdate,
    SuspendOut,
    UserInviteInput,
)
from apps.identity.services.people.membership import (
    CurrentOrganisationService,
    InviteMemberService,
    ListMembersService,
    ResendInvitationService,
    SuspendMemberService,
)
from apps.identity.services.people.team import UpdateOrganisationService, desk_presence
from apps.identity.utils import membership_out, organisation_body
from apps.identity.views.auth import auth_bearer

router = Router(tags=["Identity & Access Management"], auth=auth_bearer)

_MANAGERS = [
    OrganisationMembership.Role.OWNER,
    OrganisationMembership.Role.ADMIN,
]


@router.get("/me", response=OrganisationOut, summary="Current organisation")
@require_permission(Permission.ORGANISATIONS_READ)
async def current_organisation(request):
    """The current organisation's details and settings.

    Used by: web on every signed-in page (session store) and Settings >
    Organisation; mobile app start.
    """

    organisation_id = request.auth.organisation_id

    async def build() -> OrganisationOut:
        organisation = await CurrentOrganisationService(organisation_id).process()
        return OrganisationOut(**organisation_body(organisation))

    return await organisation_cache.aget_or_build(build, scope_id=organisation_id)


@router.patch(
    "/me", response=OrganisationOut, summary="Update the current organisation"
)
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def update_organisation(request, payload: OrganisationUpdate):
    """Change the organisation's name and other details.

    Used by: web Settings > Organisation.
    """

    organisation = await UpdateOrganisationService(
        organisation_id=request.auth.organisation_id, payload=payload
    ).process()
    return organisation_body(organisation)


@router.post(
    "/me/users/invite",
    response=MembershipOut,
    summary="Invite a new user to the organization",
)
async def invite_user(request, payload: UserInviteInput):
    """Invite a person to the organisation by email, with a role.

    Owners and managers only.

    Used by: web Settings > Team; mobile Team.
    """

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
        actor_role=context.role,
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
async def resend_invite(request, membership_id: UUID):
    """Send a pending invitation again.

    Used by: mobile Team.
    """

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
        actor_role=context.role,
        membership_id=membership_id,
    ).process()
    return membership_out(membership, token=membership.invitation_token)


@router.get("/me/users", response=list[MembershipOut])
@paginate(PageEnvelope)
async def list_members(request):
    """Everyone in the organisation, including invitations not yet accepted.

    Used by: web Overview, Settings and Settings > Team; mobile Team.
    """

    context = await aenforce_authorize(
        request,
        roles=_MANAGERS,
        permissions=["workforce:manage"],
        allow_service_accounts=False,
    )

    async def build() -> list[MembershipOut]:
        memberships = await ListMembersService(
            organisation_id=context.organisation_id
        ).process()
        return [membership_out(membership) for membership in memberships]

    members = await members_cache.aget_or_build(build, scope_id=context.organisation_id)
    # Presence is live, so it is added after the cached list.
    presence = await desk_presence(organisation_id=context.organisation_id)

    return [
        member.model_copy(update={"presence": presence.get(member.id)})
        for member in members
    ]


@router.patch(
    "/me/users/{membership_id}/suspend",
    response=SuspendOut,
    summary="Suspend an active member and terminate all sessions",
)
async def suspend_user(request, membership_id: UUID):
    """Suspend a member, which ends their access.

    Used by: web Settings > Team; mobile Team.
    """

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
        actor_role=context.role,
        membership_id=membership_id,
    ).process()
    return {"status": "suspended"}
