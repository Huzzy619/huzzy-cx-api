"""Browser authentication routes."""

from __future__ import annotations

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from ninja import Router
from ninja.errors import HttpError

from apps.common.security import SecurityContext, UniversalAuthBearer
from apps.identity.schemas import (
    AcceptInvitationInput,
    AuthTokensOut,
    InvitationPreview,
    LoginInput,
    LogoutOut,
    MFAChallengeInput,
    OrganisationChoice,
    PrincipalRead,
    RegisterInput,
    SwitchOrganisationInput,
)
from apps.identity.services.membership import (
    AcceptInvitationService,
    ListOrganisationsService,
    PreviewInvitationService,
    SwitchOrganisationService,
)
from apps.identity.services.registration import RegisterOrganisationService
from apps.identity.services.session import (
    CurrentPrincipalService,
    LoginService,
    LogoutService,
    RefreshSessionService,
    VerifyMfaService,
)
from apps.identity.tokens import refresh_cookie_name, refresh_ttl_seconds

router = Router(tags=["Identity & Access Management"])
auth_bearer = UniversalAuthBearer()


def set_refresh_cookie(response: HttpResponse, refresh_token: str) -> None:
    response.set_cookie(
        refresh_cookie_name(),
        refresh_token,
        max_age=refresh_ttl_seconds(),
        httponly=True,
        secure=not getattr(settings, "DEBUG", False),
        samesite="Strict",
        path="/api/v1/auth/",
    )


def clear_refresh_cookie(response: HttpResponse) -> None:
    response.delete_cookie(refresh_cookie_name(), path="/api/v1/auth/")


def tokens_response(data: dict) -> HttpResponse:
    body = AuthTokensOut(
        access_token=data.get("access_token") or "",
        token_type=data.get("token_type", "Bearer"),
        expires_in=data.get("expires_in", 0),
        mfa_required=bool(data.get("mfa_required")),
        enrollment_required=bool(data.get("enrollment_required")),
        otpauth_uri=data.get("otpauth_uri"),
        temp_token=data.get("temp_token"),
    )
    payload = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    response = JsonResponse(payload)
    refresh = data.get("refresh_token")
    if refresh:
        set_refresh_cookie(response, refresh)
    return response


def _require_user(context: SecurityContext) -> str:
    if not context.user_id:
        raise HttpError(403, "Human user authorization required.")
    return context.user_id


@router.post("/register", auth=None, response={200: AuthTokensOut})
async def register(request, payload: RegisterInput):
    data = await RegisterOrganisationService(
        request,
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
        organisation_name=payload.organisation_name,
        phone_number=payload.phone_number,
        country_code=payload.country_code,
    ).process()
    return tokens_response(data)


@router.post("/login", auth=None, response={200: AuthTokensOut})
async def login(request, payload: LoginInput):
    data = await LoginService(
        request, email=payload.email, password=payload.password
    ).process()
    return tokens_response(data)


@router.post("/mfa/challenge", auth=None, response={200: AuthTokensOut})
@router.post("/mfa/verify", auth=None, response={200: AuthTokensOut})
async def mfa_challenge(request, payload: MFAChallengeInput):
    data = await VerifyMfaService(
        request, temp_token=payload.temp_token, totp_code=payload.totp_code
    ).process()
    return tokens_response(data)


@router.post("/refresh", auth=None, response={200: AuthTokensOut})
async def refresh(request):
    cookie = request.COOKIES.get(refresh_cookie_name(), "")
    data = await RefreshSessionService(request, refresh_token=cookie).process()
    return tokens_response(data)


@router.post("/logout", auth=auth_bearer, response=LogoutOut)
async def logout(request):
    context: SecurityContext = request.auth
    await LogoutService(
        request,
        user_id=context.user_id,
        jti=context.token_jti,
        expires_at=context.expires_at,
    ).process()
    response = JsonResponse({"status": "logged_out"})
    clear_refresh_cookie(response)
    return response


@router.get("/me", auth=auth_bearer, response=PrincipalRead)
async def me(request):
    context: SecurityContext = request.auth
    user = await CurrentPrincipalService(context.user_id).process()
    return PrincipalRead(
        user_id=context.user_id,
        organisation_id=context.organisation_id,
        membership_id=context.membership_id,
        role=context.role,
        permissions=sorted(context.scopes),
        is_service=context.is_service,
        email=user.email if user else None,
        full_name=user.full_name if user else "",
    )


@router.get("/organisations", auth=auth_bearer, response=list[OrganisationChoice])
async def my_organisations(request):
    user_id = _require_user(request.auth)
    memberships = await ListOrganisationsService(user_id=user_id).process()
    return [
        OrganisationChoice(
            organisation_id=str(membership.organisation_id),
            organisation_name=membership.organisation.name,
            organisation_slug=membership.organisation.slug,
            membership_id=str(membership.id),
            role=membership.role,
            status=membership.status,
        )
        for membership in memberships
    ]


@router.post(
    "/switch-organisation",
    auth=auth_bearer,
    response={200: AuthTokensOut},
)
async def switch_org(request, payload: SwitchOrganisationInput):
    user_id = _require_user(request.auth)
    data = await SwitchOrganisationService(
        request, user_id=user_id, organisation_id=payload.organisation_id
    ).process()
    return tokens_response(data)


@router.post(
    "/invitations/accept",
    auth=None,
    response={200: AuthTokensOut},
)
async def accept_invite(request, payload: AcceptInvitationInput):
    data = await AcceptInvitationService(
        request,
        token=payload.token,
        password=payload.password,
        full_name=payload.full_name,
    ).process()
    return tokens_response(data)


@router.get(
    "/invitations/{token}",
    auth=None,
    response=InvitationPreview,
)
async def preview_invitation(request, token: str):
    membership = await PreviewInvitationService(token).process()
    return InvitationPreview(
        organisation_name=membership.organisation.name,
        organisation_slug=membership.organisation.slug,
        email=membership.user.email,
        full_name=membership.user.full_name,
        role=membership.role,
    )
