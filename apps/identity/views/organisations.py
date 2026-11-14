"""Organisation membership routes."""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from ninja import Router, Schema
from ninja.pagination import paginate

from apps.common.decorators import aenforce_authorize
from apps.common.exceptions import ValidationError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.identity.models import OrganisationMembership
from apps.identity.schemas import MembershipOut, UserInviteInput
from apps.identity.services.membership import (
    CurrentOrganisationService,
    InviteMemberService,
    ListMembersService,
    ResendInvitationService,
    SuspendMemberService,
)
from apps.identity.views.auth import auth_bearer
from apps.organisations.models import Organisation

router = Router(tags=["Identity & Access Management"], auth=auth_bearer)


class OrganisationUpdate(Schema):
    name: str | None = None
    country_code: str | None = None
    default_timezone: str | None = None
    billing_email: str | None = None


def _organisation_body(organisation: Organisation) -> dict:
    return {
        "id": str(organisation.id),
        "name": organisation.name,
        "slug": organisation.slug,
        "status": organisation.status,
        "country_code": organisation.country_code,
        "default_timezone": organisation.default_timezone,
        "billing_email": organisation.billing_email,
    }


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
    return _organisation_body(organisation)


async def _apply_organisation_update(organisation_id, payload: OrganisationUpdate):
    organisation = await Organisation.objects.aget(id=organisation_id)
    fields: list[str] = []
    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise ValidationError("Name is required.")
        organisation.name = name
        fields.append("name")
    if payload.country_code is not None:
        code = payload.country_code.strip().upper()
        if len(code) != 2:
            raise ValidationError("Country code must be two letters.")
        organisation.country_code = code
        fields.append("country_code")
    if payload.default_timezone is not None:
        zone = payload.default_timezone.strip()
        if not zone:
            raise ValidationError("Timezone is required.")
        organisation.default_timezone = zone
        fields.append("default_timezone")
    if payload.billing_email is not None:
        billing_email = payload.billing_email.strip().lower()
        if billing_email:
            try:
                validate_email(billing_email)
            except DjangoValidationError as exc:
                raise ValidationError("Enter a valid billing email.") from exc
        organisation.billing_email = billing_email
        fields.append("billing_email")
    if fields:
        await organisation.asave(update_fields=[*fields, "updated_at"])
    return organisation


@router.patch("/me", summary="Update the current organisation")
async def update_organisation(request, payload: OrganisationUpdate):
    request.auth.require(Permission.ORGANISATIONS_MANAGE)
    organisation = await _apply_organisation_update(
        request.auth.organisation_id, payload
    )
    return _organisation_body(organisation)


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
