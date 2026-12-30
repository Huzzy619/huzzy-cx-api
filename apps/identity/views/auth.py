"""Browser authentication routes."""

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from ninja import Body, Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common import rate_limits
from apps.common.client import client_for
from apps.common.pagination import PageEnvelope
from apps.common.security import SecurityContext, UniversalAuthBearer
from apps.identity.cache import profile_cache, user_organisations_cache
from apps.identity.schemas import (
    AcceptInvitationInput,
    AttestationChallengeOut,
    AttestationIn,
    AttestationOut,
    AuthTokensOut,
    CheckEmailInput,
    DeviceOut,
    EmailAvailabilityOut,
    EmailVerifyInput,
    ForgotPasswordInput,
    InvitationPreview,
    LoginInput,
    LogoutInput,
    LogoutOut,
    MFAChallengeInput,
    MfaSendInput,
    MfaSendOut,
    OrganisationChoice,
    PasskeyLoginInput,
    PasswordChange,
    PrincipalRead,
    ProfileUpdate,
    RefreshInput,
    RegisterInput,
    ResetPasswordInput,
    StatusOut,
    StepUpIn,
    StepUpOut,
    SwitchOrganisationInput,
    TempTokenInput,
)
from apps.identity.services import attestation, mfa
from apps.identity.services.account import change_password, update_profile
from apps.identity.services.devices import list_devices, revoke_device
from apps.identity.services.membership import (
    AcceptInvitationService,
    ListOrganisationsService,
    PreviewInvitationService,
    SwitchOrganisationService,
    has_account,
)
from apps.identity.services.recovery import (
    request_password_reset,
    reset_password,
    send_email_verification,
    verify_email,
)
from apps.identity.services.registration import (
    CheckEmailAvailabilityService,
    RegisterOrganisationService,
)
from apps.identity.services.session import (
    CurrentPrincipalService,
    LoginService,
    LogoutService,
    RefreshSessionService,
    SendMfaCodeService,
    VerifyMfaService,
    load_principal,
    passkey_login_options,
    passkey_login_verify,
)
from apps.identity.services.step_up import issue_step_up
from apps.identity.tokens import refresh_cookie_name, refresh_ttl_seconds
from apps.identity.views.mfa import router as mfa_router

router = Router(tags=["Identity & Access Management"])
auth_bearer = UniversalAuthBearer()
router.add_router("/me/mfa", mfa_router)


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


def tokens_response(data: dict, request=None) -> HttpResponse:
    """Token-issuing response. Web gets the refresh token as an HTTP-only cookie;
    the mobile app (``X-Kora-Client: mobile/…``) gets it in the body, no cookie."""

    mobile = request is not None and client_for(request).is_mobile
    refresh = data.get("refresh_token")
    body = AuthTokensOut(
        access_token=data.get("access_token") or "",
        token_type=data.get("token_type", "Bearer"),
        expires_in=data.get("expires_in", 0),
        mfa_required=bool(data.get("mfa_required")),
        temp_token=data.get("temp_token"),
        methods=list(data.get("methods") or []),
        default_method=data.get("default_method"),
        masked_email=data.get("masked_email"),
        masked_phone=data.get("masked_phone"),
        mfa_setup_prompt=bool(data.get("mfa_setup_prompt")),
        email_verified=bool(data.get("email_verified")),
        refresh_token=refresh if mobile else None,
        refresh_expires_in=data.get("refresh_expires_in")
        if mobile and refresh
        else None,
    )
    payload = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    response = JsonResponse(payload)
    if refresh and not mobile:
        set_refresh_cookie(response, refresh)
    return response


def _require_user(context: SecurityContext) -> str:
    if not context.user_id:
        raise HttpError(403, "Human user authorization required.")
    return context.user_id


@router.post("/register/check-email", auth=None, response=EmailAvailabilityOut)
async def register_check_email(request, payload: CheckEmailInput):
    """Used on signup step 1 before collecting the organisation name."""

    data = await CheckEmailAvailabilityService(
        request, email=str(payload.email)
    ).process()
    return EmailAvailabilityOut(**data)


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
    return tokens_response(data, request)


@router.post("/login", auth=None, response={200: AuthTokensOut})
async def login(request, payload: LoginInput):
    data = await LoginService(
        request, email=payload.email, password=payload.password
    ).process()
    return tokens_response(data, request)


@router.post("/mfa/challenge", auth=None, response={200: AuthTokensOut})
@router.post("/mfa/verify", auth=None, response={200: AuthTokensOut})
async def mfa_challenge(request, payload: MFAChallengeInput):
    data = await VerifyMfaService(
        request,
        temp_token=payload.temp_token,
        code=payload.code,
        method=payload.method,
        totp_code=payload.totp_code,
    ).process()
    return tokens_response(data, request)


@router.post("/mfa/send", auth=None, response=MfaSendOut)
async def mfa_send(request, payload: MfaSendInput):
    data = await SendMfaCodeService(
        request, temp_token=payload.temp_token, method=payload.method
    ).process()
    return MfaSendOut(**data)


@router.post("/mfa/passkey/options", auth=None, response=dict)
async def mfa_passkey_options(request, payload: TempTokenInput):
    return await passkey_login_options(temp_token=payload.temp_token)


@router.post("/mfa/passkey/verify", auth=None, response={200: AuthTokensOut})
async def mfa_passkey_verify(request, payload: PasskeyLoginInput):
    data = await passkey_login_verify(
        request, temp_token=payload.temp_token, credential=payload.credential
    )
    return tokens_response(data, request)


_FORGOT_DETAIL = "If an account exists for that email, we've sent reset instructions."


@router.post("/password/forgot", auth=None, response=StatusOut)
async def password_forgot(request, payload: ForgotPasswordInput):
    await request_password_reset(request, email=payload.email)
    return StatusOut(status="sent", detail=_FORGOT_DETAIL)


@router.post("/password/reset", auth=None, response=StatusOut)
async def password_reset(request, payload: ResetPasswordInput):
    await reset_password(
        request,
        new_password=payload.new_password,
        token=payload.token,
        email=payload.email,
        code=payload.code,
    )
    response = JsonResponse({"status": "reset", "detail": ""})
    clear_refresh_cookie(response)
    return response


@router.post("/email/verify/send", auth=auth_bearer, response=StatusOut)
async def email_verify_send(request):
    user = await load_principal(_require_user(request.auth))
    if user is None:
        raise HttpError(403, "Human user authorization required.")
    sent = await send_email_verification(request, user)
    return StatusOut(status="sent" if sent else "already_verified")


@router.post("/email/verify", auth=None, response=StatusOut)
async def email_verify(request, payload: EmailVerifyInput):
    await verify_email(request, email=payload.email, code=payload.code)
    return StatusOut(status="verified")


def _refresh_token_from(request, payload) -> str:
    """Mobile sends its refresh token in the body and never uses the cookie, even if
    one is present (a shared cookie jar must not stand in for the app's own token).
    Web uses the cookie, falling back to the body."""

    body = (payload.refresh_token if payload else "") or ""
    if client_for(request).is_mobile:
        return body
    return request.COOKIES.get(refresh_cookie_name(), "") or body


@router.post("/refresh", auth=None, response={200: AuthTokensOut})
async def refresh(request, payload: Body[RefreshInput | None] = None):
    """Web: the cookie. Mobile: ``{refresh_token, device_id}`` in the body."""

    token = _refresh_token_from(request, payload)
    device_id = payload.device_id if payload else None
    data = await RefreshSessionService(
        request, refresh_token=token, device_id=device_id
    ).process()
    return tokens_response(data, request)


@router.post("/logout", auth=auth_bearer, response=LogoutOut)
async def logout(request, payload: Body[LogoutInput | None] = None):
    context: SecurityContext = request.auth
    refresh_token = _refresh_token_from(request, payload) or None
    await LogoutService(
        request,
        user_id=context.user_id,
        jti=context.token_jti,
        expires_at=context.expires_at,
        refresh_token=refresh_token,
    ).process()
    response = JsonResponse({"status": "logged_out"})
    clear_refresh_cookie(response)
    return response


@router.get("/devices", auth=auth_bearer, response=list[DeviceOut])
async def devices(request):
    """Signed-in devices for the current user (MOB-BE-12), this one flagged."""

    context: SecurityContext = request.auth
    return await list_devices(
        user_id=_require_user(context), current_id=context.device_session_id
    )


@router.delete("/devices/{device_id}", auth=auth_bearer, response={204: None})
async def delete_device(request, device_id: str):
    context: SecurityContext = request.auth
    await revoke_device(
        request,
        user_id=_require_user(context),
        organisation_id=context.organisation_id,
        device_session_id=device_id,
    )
    return 204, None


@router.post("/step-up", auth=auth_bearer, response=StepUpOut)
async def step_up(request, payload: StepUpIn):
    """A short-lived, single-use token for one decision on this phone (M10)."""

    context: SecurityContext = request.auth
    if not client_for(request).is_mobile:
        raise HttpError(400, "Step-up is only for the Kora phone app.")
    user_id = _require_user(context)
    await rate_limits.check(request, "step_up", user_id=user_id)
    token, expires_in = await issue_step_up(
        user_id=user_id,
        organisation_id=context.organisation_id,
        device_session_id=context.device_session_id,
        method=payload.method,
        scope=payload.scope,
    )
    return StepUpOut(step_up_token=token, expires_in=expires_in)


def _phone_session(request) -> str:
    """The caller's device session; device checks are for the phone app only."""

    session_id = request.auth.device_session_id
    if not client_for(request).is_mobile or not session_id:
        raise HttpError(400, "Device checks are for the Kora phone app.")
    return session_id


@router.post(
    "/attestation/challenge",
    auth=auth_bearer,
    response=AttestationChallengeOut,
)
async def attestation_challenge(request):
    """Step 1 of the device check (M13, MOB-BE-61)."""

    session_id = _phone_session(request)
    await rate_limits.check(request, "attestation", user_id=request.auth.user_id)
    challenge = await attestation.issue_challenge(session_id)
    return AttestationChallengeOut(
        challenge=challenge, expires_in=attestation.CHALLENGE_TTL_SECONDS
    )


@router.post("/attestation", auth=auth_bearer, response=AttestationOut)
async def attestation_result(request, payload: AttestationIn):
    """Step 2: record what App Attest or Play Integrity says. Never blocks."""

    session_id = _phone_session(request)
    status = await attestation.record(
        device_session_id=session_id,
        platform=client_for(request).platform,
        bundle_id=payload.bundle_id,
        token=payload.token,
        key_id=payload.key_id,
    )
    return AttestationOut(integrity=status)


async def _principal(context: SecurityContext, user) -> PrincipalRead:
    return _principal_from(context, await _profile(user) if user else None)


async def _profile(user) -> dict:
    """The person's own fields of ``PrincipalRead`` (cached per user)."""

    return {
        "email": user.email,
        "full_name": user.full_name,
        "phone_number": user.phone_number,
        "mfa_enabled": bool(user.mfa_enabled),
        "mfa_setup_prompt": bool(await mfa.mfa_setup_prompt(user)),
        "email_verified": bool(user.email_verified_at),
    }


def _principal_from(context: SecurityContext, profile: dict | None) -> PrincipalRead:
    return PrincipalRead(
        user_id=context.user_id,
        organisation_id=context.organisation_id,
        membership_id=context.membership_id,
        role=context.role,
        permissions=sorted(context.scopes),
        is_service=context.is_service,
        **(profile or {}),
    )


@router.get("/me", auth=auth_bearer, response=PrincipalRead)
async def me(request):
    context: SecurityContext = request.auth
    if not context.user_id:
        return await _principal(context, None)

    async def build() -> dict | None:
        user = await CurrentPrincipalService(context.user_id).process()
        return await _profile(user) if user else None

    profile = await profile_cache.aget_or_build(build, scope_id=context.user_id)
    return _principal_from(context, profile)


@router.patch("/me", auth=auth_bearer, response=PrincipalRead)
async def update_me(request, payload: ProfileUpdate):
    context: SecurityContext = request.auth
    user = await update_profile(
        user_id=_require_user(context),
        full_name=payload.full_name,
        phone_number=payload.phone_number,
    )
    return await _principal(context, user)


@router.post("/password", auth=auth_bearer, response={200: AuthTokensOut})
async def update_password(request, payload: PasswordChange):
    context: SecurityContext = request.auth
    data = await change_password(
        request,
        user_id=_require_user(context),
        membership_id=context.membership_id,
        current_password=payload.current_password,
        new_password=payload.new_password,
    )
    return tokens_response(data, request)


@router.get("/organisations", auth=auth_bearer, response=list[OrganisationChoice])
@paginate(PageEnvelope)
async def my_organisations(request):
    user_id = _require_user(request.auth)

    async def build() -> list[OrganisationChoice]:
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

    return await user_organisations_cache.aget_or_build(build, scope_id=user_id)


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
    return tokens_response(data, request)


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
    return tokens_response(data, request)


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
        has_account=has_account(membership.user),
    )
