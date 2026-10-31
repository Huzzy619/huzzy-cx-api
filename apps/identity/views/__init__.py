"""Identity & access management API."""

from __future__ import annotations

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router
from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.common.decorators import enforce_authorize
from apps.common.security import SecurityContext, UniversalAuthBearer
from apps.identity.models import OrganisationMembership, User, UserSessionToken
from apps.identity.schemas import (
    AuthTokensOut,
    LoginInput,
    LogoutOut,
    MembershipOut,
    MFAChallengeInput,
    PrincipalRead,
    UserInviteInput,
)
from apps.identity.services.auth import (
    LoginService,
    LogoutService,
    RefreshSessionService,
    VerifyMfaService,
)
from apps.identity.tokens import refresh_cookie_name, refresh_ttl_seconds

router = Router(tags=["Identity & Access Management"])
auth_bearer = UniversalAuthBearer()


def _set_refresh_cookie(response: HttpResponse, refresh_token: str) -> None:
    secure = not getattr(settings, "DEBUG", False)
    response.set_cookie(
        refresh_cookie_name(),
        refresh_token,
        max_age=refresh_ttl_seconds(),
        httponly=True,
        secure=secure,
        samesite="Strict",
        path="/api/v1/auth/",
    )


def _clear_refresh_cookie(response: HttpResponse) -> None:
    response.delete_cookie(refresh_cookie_name(), path="/api/v1/auth/")


def _tokens_response(data: dict) -> HttpResponse:
    body = AuthTokensOut(
        access_token=data.get("access_token") or "",
        token_type=data.get("token_type", "Bearer"),
        expires_in=data.get("expires_in", 0),
        mfa_required=bool(data.get("mfa_required")),
        temp_token=data.get("temp_token"),
    )
    # Django Ninja will serialize Schema returns; for cookies we build JsonResponse.
    from django.http import JsonResponse

    payload = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    response = JsonResponse(payload)
    refresh = data.get("refresh_token")
    if refresh:
        _set_refresh_cookie(response, refresh)
    return response


@router.post("/login", auth=None, response={200: AuthTokensOut})
async def login(request, payload: LoginInput):
    data = await LoginService(
        request, email=payload.email, password=payload.password
    ).process()
    return _tokens_response(data)


@router.post("/mfa/challenge", auth=None, response={200: AuthTokensOut})
async def mfa_challenge(request, payload: MFAChallengeInput):
    data = await VerifyMfaService(
        request, temp_token=payload.temp_token, totp_code=payload.totp_code
    ).process()
    return _tokens_response(data)


@router.post("/refresh", auth=None, response={200: AuthTokensOut})
async def refresh(request):
    cookie = request.COOKIES.get(refresh_cookie_name(), "")
    data = await RefreshSessionService(request, refresh_token=cookie).process()
    return _tokens_response(data)


@router.post("/logout", auth=auth_bearer, response=LogoutOut)
async def logout(request):
    context: SecurityContext = request.auth
    await LogoutService(request, user_id=context.user_id).process()
    from django.http import JsonResponse

    response = JsonResponse({"status": "logged_out"})
    _clear_refresh_cookie(response)
    return response


@router.get("/me", auth=auth_bearer, response=PrincipalRead)
def me(request):
    context: SecurityContext = request.auth
    return PrincipalRead(
        user_id=context.user_id,
        organisation_id=context.organisation_id,
        membership_id=context.membership_id,
        role=context.role,
        permissions=sorted(context.scopes),
        is_service=context.is_service,
    )


org_router = Router(
    tags=["Identity & Access Management"],
    auth=auth_bearer,
)


@org_router.get("/me", summary="Current organisation")
def current_organisation(request):
    from apps.common.permissions import Permission
    from apps.organisations.models import Organisation

    request.auth.require(Permission.ORGANISATIONS_READ)
    organisation = get_object_or_404(Organisation, pk=request.auth.organisation_id)
    return {
        "id": str(organisation.id),
        "name": organisation.name,
        "slug": organisation.slug,
        "status": organisation.status,
        "country_code": organisation.country_code,
        "default_timezone": organisation.default_timezone,
    }


@org_router.post(
    "/me/users/invite",
    response=MembershipOut,
    summary="Invite a new user to the organization",
)
def invite_user(request, payload: UserInviteInput):
    context = enforce_authorize(
        request,
        roles=[
            OrganisationMembership.Role.OWNER,
            OrganisationMembership.Role.ADMIN,
        ],
        permissions=["workforce:manage"],
        allow_service_accounts=False,
    )
    try:
        role = OrganisationMembership.Role(payload.role)
    except ValueError as exc:
        raise HttpError(422, "Invalid role.") from exc

    user, _ = User.objects.get_or_create(
        email=payload.email.lower(),
        defaults={"full_name": payload.full_name},
    )
    if not user.full_name and payload.full_name:
        user.full_name = payload.full_name
        user.save(update_fields=["full_name"])

    membership, created = OrganisationMembership.objects.get_or_create(
        organisation_id=context.organisation_id,
        user=user,
        defaults={
            "role": role,
            "status": OrganisationMembership.Status.INVITED,
            "invited_at": timezone.now(),
        },
    )
    if not created and membership.status == OrganisationMembership.Status.ACTIVE:
        raise HttpError(409, "User is already an active member.")

    if not created:
        membership.role = role
        membership.status = OrganisationMembership.Status.INVITED
        membership.invited_at = timezone.now()
        membership.save(
            update_fields=["role", "status", "invited_at", "updated_at"]
        )

    SecurityAuditEvent.objects.create(
        organisation_id=context.organisation_id,
        actor_id=context.user_id or "",
        action=SecurityAuditEvent.Action.USER_INVITED,
        resource_type="OrganisationMembership",
        resource_id=str(membership.id),
        payload={"email": payload.email, "role": payload.role},
        ip_address=request.META.get("REMOTE_ADDR"),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
    )
    return MembershipOut(
        id=str(membership.id),
        email=user.email,
        full_name=user.full_name,
        role=membership.role,
        status=membership.status,
        joined_at=membership.joined_at.isoformat() if membership.joined_at else None,
    )


@org_router.patch(
    "/me/users/{membership_id}/suspend",
    summary="Suspend an active member and terminate all sessions",
)
def suspend_user(request, membership_id: str):
    context = enforce_authorize(
        request,
        roles=[
            OrganisationMembership.Role.OWNER,
            OrganisationMembership.Role.ADMIN,
        ],
        permissions=["workforce:manage"],
        allow_service_accounts=False,
    )
    membership = get_object_or_404(
        OrganisationMembership,
        id=membership_id,
        organisation_id=context.organisation_id,
    )
    membership.status = OrganisationMembership.Status.SUSPENDED
    membership.save(update_fields=["status", "updated_at"])

    UserSessionToken.objects.filter(
        user=membership.user, is_revoked=False
    ).update(is_revoked=True)

    SecurityAuditEvent.objects.create(
        organisation_id=context.organisation_id,
        actor_id=context.user_id or "",
        action=SecurityAuditEvent.Action.USER_SUSPENDED,
        resource_type="OrganisationMembership",
        resource_id=str(membership.id),
        ip_address=request.META.get("REMOTE_ADDR"),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
    )
    return {"status": "suspended"}
