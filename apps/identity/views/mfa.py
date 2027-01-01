"""Manage the signed-in user's MFA methods, mounted at ``/auth/me/mfa``."""

from ninja import Router
from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.audit.services.security import record_security_event
from apps.common.request_meta import request_meta
from apps.common.security import SecurityContext, UniversalAuthBearer
from apps.identity.models import MfaFactor, User
from apps.identity.schemas import (
    CodeFactorStartInput,
    CodeFactorStartOut,
    CodeInput,
    FactorRemoveInput,
    FactorUpdateInput,
    MfaFactorOut,
    MfaStatusOut,
    PasskeyRegisterInput,
    SnoozeInput,
    SnoozeOut,
    StatusOut,
    TotpSetupOut,
)
from apps.identity.services.factors import mfa, passkeys
from apps.identity.services.sign_in.session import load_principal

router = Router(tags=["Identity & Access Management"])
auth_bearer = UniversalAuthBearer()

CODE_KINDS = {"email": MfaFactor.Kind.EMAIL, "sms": MfaFactor.Kind.SMS}


async def _user(request) -> tuple[User, SecurityContext]:
    context: SecurityContext = request.auth
    if not context.user_id:
        raise HttpError(403, "Human user authorization required.")

    user = await load_principal(context.user_id)
    if user is None:
        raise HttpError(403, "Human user authorization required.")

    return user, context


def _ip(request) -> str | None:
    return request_meta(request).ip


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def factor_out(factor: MfaFactor) -> MfaFactorOut:
    return MfaFactorOut(
        id=str(factor.id),
        kind=factor.kind,
        label=mfa.factor_label(factor),
        is_default=factor.is_default,
        created_at=factor.created_at.isoformat(),
        last_used_at=_iso(factor.last_used_at),
    )


async def _audit_factor(request, context, user, action, factor_kind: str) -> None:
    await record_security_event(
        organisation_id=context.organisation_id,
        actor_id=str(user.id),
        action=action,
        meta=request_meta(request),
        resource_type="MfaFactor",
        payload={"method": factor_kind},
    )


@router.get("", auth=auth_bearer, response=MfaStatusOut)
async def mfa_status(request):
    user, _ = await _user(request)
    factors = await mfa.list_factors(user)
    return MfaStatusOut(
        enabled=bool(factors),
        factors=[factor_out(factor) for factor in factors],
        setup_prompt=await mfa.mfa_setup_prompt(user),
        snoozed_until=_iso(user.mfa_prompt_snoozed_until),
        skip_count=user.mfa_prompt_skip_count,
        snooze_options=mfa.snooze_options(),
    )


@router.post("/totp/setup", auth=auth_bearer, response=TotpSetupOut)
async def totp_setup(request):
    user, _ = await _user(request)
    data = await mfa.start_totp_setup(user, ip=_ip(request))
    return TotpSetupOut(**{k: v for k, v in data.items() if k != "label"})


@router.post("/totp/confirm", auth=auth_bearer, response=MfaFactorOut)
async def totp_confirm(request, payload: CodeInput):
    user, context = await _user(request)

    try:
        factor = await mfa.confirm_totp(
            user,
            payload.code,
            ip=_ip(request),
            organisation_id=context.organisation_id,
            request=request,
        )
    except Exception:
        await _audit_factor(
            request,
            context,
            user,
            SecurityAuditEvent.Action.MFA_CHALLENGE_FAILED,
            MfaFactor.Kind.TOTP,
        )
        raise

    await _audit_factor(
        request, context, user, SecurityAuditEvent.Action.MFA_FACTOR_ADDED, factor.kind
    )
    return factor_out(factor)


@router.post("/{kind}/enable", auth=auth_bearer, response=CodeFactorStartOut)
async def code_enable(request, kind: str, payload: CodeFactorStartInput):
    if kind not in CODE_KINDS:
        raise HttpError(404, "Not found.")

    user, _ = await _user(request)
    data = await mfa.start_code_factor(
        user,
        CODE_KINDS[kind],
        phone_number=payload.phone_number,
        ip=_ip(request),
        user_agent=request_meta(request).user_agent,
    )

    return CodeFactorStartOut(**data)


@router.post("/{kind}/confirm", auth=auth_bearer, response=MfaFactorOut)
async def code_confirm(request, kind: str, payload: CodeInput):
    if kind not in CODE_KINDS:
        raise HttpError(404, "Not found.")

    factor_kind = CODE_KINDS[kind]
    user, context = await _user(request)

    try:
        factor = await mfa.confirm_code_factor(
            user,
            factor_kind,
            payload.code,
            ip=_ip(request),
            organisation_id=context.organisation_id,
            request=request,
        )
    except Exception:
        await _audit_factor(
            request,
            context,
            user,
            SecurityAuditEvent.Action.MFA_CHALLENGE_FAILED,
            factor_kind,
        )
        raise

    await _audit_factor(
        request, context, user, SecurityAuditEvent.Action.MFA_FACTOR_ADDED, factor_kind
    )
    return factor_out(factor)


@router.post("/passkeys/register/options", auth=auth_bearer, response=dict)
async def passkey_register_options(request):
    user, _ = await _user(request)
    return await passkeys.registration_options(user)


@router.post("/passkeys/register/verify", auth=auth_bearer, response=MfaFactorOut)
async def passkey_register_verify(request, payload: PasskeyRegisterInput):
    user, context = await _user(request)
    factor = await passkeys.register(
        user,
        payload.credential,
        name=payload.name,
        ip=_ip(request),
        organisation_id=context.organisation_id,
        request=request,
    )

    await _audit_factor(
        request, context, user, SecurityAuditEvent.Action.MFA_FACTOR_ADDED, factor.kind
    )

    return factor_out(factor)


@router.post("/snooze", auth=auth_bearer, response=SnoozeOut)
async def snooze(request, payload: SnoozeInput):
    user, context = await _user(request)
    user = await mfa.snooze_prompt(user, payload.days)
    await record_security_event(
        organisation_id=context.organisation_id,
        actor_id=str(user.id),
        action=SecurityAuditEvent.Action.MFA_PROMPT_SNOOZED,
        meta=request_meta(request),
        payload={"days": payload.days, "skip_count": user.mfa_prompt_skip_count},
    )

    return SnoozeOut(
        snoozed_until=_iso(user.mfa_prompt_snoozed_until) or "",
        skip_count=user.mfa_prompt_skip_count,
    )


@router.patch("/{factor_id}", auth=auth_bearer, response=MfaFactorOut)
async def update_factor(request, factor_id: str, payload: FactorUpdateInput):
    user, _ = await _user(request)
    factor = await mfa.get_factor(user, factor_id)

    if payload.name is not None:
        factor = await passkeys.rename(user, factor_id, payload.name)
    if payload.is_default:
        factor = await mfa.set_default(user, factor_id)

    return factor_out(factor)


@router.post("/{factor_id}/remove", auth=auth_bearer, response=StatusOut)
@router.delete("/{factor_id}", auth=auth_bearer, response=StatusOut)
async def remove_factor(request, factor_id: str, payload: FactorRemoveInput):
    user, context = await _user(request)
    factor = await mfa.get_factor(user, factor_id)

    await mfa.remove_factor(
        user,
        factor_id,
        password=payload.password,
        code=payload.code,
        ip=_ip(request),
        organisation_id=context.organisation_id,
        request=request,
    )

    await _audit_factor(
        request,
        context,
        user,
        SecurityAuditEvent.Action.MFA_FACTOR_REMOVED,
        factor.kind,
    )

    return StatusOut(status="removed")
