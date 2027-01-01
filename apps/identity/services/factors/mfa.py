"""Optional multi-factor sign-in: authenticator app, email, SMS and passkeys."""

import hmac
from datetime import timedelta
from urllib.parse import quote

import pyotp
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.phone import require_phone
from apps.common.request_meta import request_meta
from apps.identity.crypto import decrypt_secret, encrypt_secret
from apps.identity.models import MfaFactor, OneTimeCode, User
from apps.identity.services.events import DirectEvent, publish_staged, stage_user_event
from apps.identity.services.factors import otp as otp_service
from apps.identity.services.sign_in import throttle

METHOD_ORDER = (
    MfaFactor.Kind.TOTP,
    MfaFactor.Kind.PASSKEY,
    MfaFactor.Kind.SMS,
    MfaFactor.Kind.EMAIL,
)
TOTP_DIGITS = 6
TOTP_PERIOD = 30


def _issuer() -> str:
    return str(getattr(settings, "AUTH_MFA_ISSUER", "Kora CX"))


def snooze_options() -> list[int]:
    return [
        int(day)
        for day in getattr(
            settings, "AUTH_MFA_PROMPT_SNOOZE_OPTIONS_DAYS", [1, 3, 7, 14]
        )
    ]


async def throttle_attempt(user: User, ip: str | None, scope: str) -> None:
    limit = int(getattr(settings, "AUTH_MFA_ATTEMPT_LIMIT", 10))
    window = int(getattr(settings, "AUTH_MFA_ATTEMPT_WINDOW_SECONDS", 900))
    await throttle.hit(f"mfa:{scope}:{user.id}", limit=limit, window=window)

    if ip:
        await throttle.hit(f"mfa:{scope}-ip:{ip}", limit=limit * 5, window=window)


# --- Factor state -----------------------------------------------------------


def _confirmed(user: User):
    return (
        MfaFactor.objects.filter(user=user, confirmed_at__isnull=False)
        .select_related("credential", "user")
        .order_by("-is_default", "created_at")
    )


async def confirmed_factors(user: User) -> list[MfaFactor]:
    return [factor async for factor in _confirmed(user)]


async def has_confirmed_factor(user: User) -> bool:
    return await MfaFactor.objects.filter(
        user=user, confirmed_at__isnull=False
    ).aexists()


async def challenge_methods(user: User) -> dict:
    """The second steps this person can use, with their default and masked contacts."""

    factors = await confirmed_factors(user)
    kinds = {factor.kind for factor in factors}
    methods = [kind.value for kind in METHOD_ORDER if kind in kinds]
    default = next((f.kind for f in factors if f.is_default), None)
    sms = next((f for f in factors if f.kind == MfaFactor.Kind.SMS), None)

    return {
        "methods": methods,
        "default_method": default or (methods[0] if methods else None),
        "masked_email": (
            otp_service.mask_email(user.email)
            if MfaFactor.Kind.EMAIL in kinds
            else None
        ),
        "masked_phone": otp_service.mask_phone(sms.destination) if sms else None,
    }


async def mfa_setup_prompt(user: User, *, now=None) -> bool:
    if await has_confirmed_factor(user):
        return False

    now = now or timezone.now()
    snoozed = user.mfa_prompt_snoozed_until

    return snoozed is None or snoozed <= now


async def mark_prompt_shown(user: User) -> None:
    user.mfa_prompt_last_shown_at = timezone.now()
    await user.asave(update_fields=["mfa_prompt_last_shown_at", "updated_at"])


async def snooze_prompt(user: User, days: int) -> User:
    if days not in snooze_options():
        raise ValidationError(
            "Choose a reminder interval from the list.", allowed=snooze_options()
        )

    user.mfa_prompt_snoozed_until = timezone.now() + timedelta(days=days)
    user.mfa_prompt_skip_count += 1
    user.mfa_prompt_last_shown_at = timezone.now()
    await user.asave(
        update_fields=[
            "mfa_prompt_snoozed_until",
            "mfa_prompt_skip_count",
            "mfa_prompt_last_shown_at",
            "updated_at",
        ]
    )

    return user


def factor_label(factor: MfaFactor) -> str:
    """Needs ``credential`` and ``user`` already loaded on ``factor``."""

    if factor.kind == MfaFactor.Kind.PASSKEY and factor.credential_id:
        return factor.credential.name if factor.credential is not None else "Passkey"
    if factor.kind == MfaFactor.Kind.SMS:
        return otp_service.mask_phone(factor.destination)
    if factor.kind == MfaFactor.Kind.EMAIL:
        return otp_service.mask_email(factor.user.email)

    return "Authenticator app"


async def list_factors(user: User) -> list[MfaFactor]:
    return await confirmed_factors(user)


def activate_factor(
    user: User,
    factor: MfaFactor,
    *,
    organisation_id=None,
    request=None,
    notify: bool = True,
) -> DirectEvent | None:
    """Confirm ``factor``. Runs inside a core; returns any event to publish."""

    first = not MfaFactor.objects.filter(user=user, confirmed_at__isnull=False).exists()
    factor.confirmed_at = timezone.now()
    factor.is_default = first or factor.is_default
    factor.save()
    user.mfa_enabled = True
    user.mfa_prompt_snoozed_until = None
    user.mfa_prompt_skip_count = 0
    user.save(
        update_fields=[
            "mfa_enabled",
            "mfa_prompt_snoozed_until",
            "mfa_prompt_skip_count",
            "updated_at",
        ]
    )

    if not notify:
        return None

    return stage_user_event(
        user,
        "auth.mfa_enabled",
        {"method": factor.kind},
        organisation_id=organisation_id,
        meta=request_meta(request),
    )


@atomic_core
def _replace_pending_factor(user: User, kind: str, **fields) -> MfaFactor:
    MfaFactor.objects.filter(user=user, kind=kind, confirmed_at__isnull=True).delete()
    return MfaFactor.objects.create(user=user, kind=kind, **fields)


@atomic_core
def _confirm_factor(
    user: User,
    factor: MfaFactor,
    *,
    organisation_id=None,
    request=None,
) -> DirectEvent | None:
    """Replace any confirmed factor of the same kind with ``factor``."""

    MfaFactor.objects.filter(
        user=user, kind=factor.kind, confirmed_at__isnull=False
    ).exclude(pk=factor.pk).delete()

    if factor.kind == MfaFactor.Kind.SMS and factor.destination != user.phone_number:
        user.phone_number = factor.destination
        user.save(update_fields=["phone_number", "updated_at"])

    return activate_factor(
        user, factor, organisation_id=organisation_id, request=request
    )


# --- Authenticator app (TOTP) ------------------------------------------------


def totp_for(factor: MfaFactor) -> pyotp.TOTP:
    return pyotp.TOTP(decrypt_secret(factor.secret_encrypted))


def group_secret(secret: str) -> str:
    return " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))


async def start_totp_setup(user: User, *, ip: str | None = None) -> dict:
    await throttle_attempt(user, ip, "totp-setup")
    secret = pyotp.random_base32()
    factor = await _replace_pending_factor(
        user, MfaFactor.Kind.TOTP, secret_encrypted=encrypt_secret(secret)
    )
    issuer = _issuer()
    uri = pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name=issuer)
    parsed = pyotp.parse_uri(uri)
    if parsed.secret != secret or parsed.issuer != issuer:
        raise ValidationError("Could not build an authenticator setup link.")

    return {
        "factor_id": str(factor.id),
        "otpauth_uri": uri,
        "secret": secret,
        "secret_grouped": group_secret(secret),
        "issuer": issuer,
        "account_name": user.email,
        "digits": TOTP_DIGITS,
        "period": TOTP_PERIOD,
        "algorithm": "SHA1",
        "label": quote(f"{issuer}:{user.email}"),
    }


async def verify_totp_code(factor: MfaFactor, code: str, *, now=None) -> bool:
    """Accept a code within ±1 step that is newer than the last one used."""

    code = (code or "").strip().replace(" ", "")
    if len(code) != TOTP_DIGITS or not code.isdigit():
        return False

    totp = totp_for(factor)
    if not totp.secret:
        return False

    now = now or timezone.now()
    current = totp.timecode(now)
    last = factor.last_used_timecode
    matched = None
    for step in (current - 1, current, current + 1):
        if last is not None and step <= last:
            continue
        if hmac.compare_digest(totp.generate_otp(step), code):
            matched = step
            break

    if matched is None:
        return False

    # The conditional update makes replays of the same step lose the race.
    updated = await (
        MfaFactor.objects.filter(pk=factor.pk)
        .filter(Q(last_used_timecode__isnull=True) | Q(last_used_timecode__lt=matched))
        .aupdate(last_used_timecode=matched, last_used_at=now, updated_at=now)
    )
    if not updated:
        return False

    factor.last_used_timecode = matched
    factor.last_used_at = now

    return True


async def confirm_totp(
    user: User,
    code: str,
    *,
    ip: str | None = None,
    organisation_id=None,
    request=None,
) -> MfaFactor:
    await throttle_attempt(user, ip, "totp-confirm")

    factor = await (
        MfaFactor.objects.filter(
            user=user, kind=MfaFactor.Kind.TOTP, confirmed_at__isnull=True
        )
        .order_by("-created_at")
        .afirst()
    )
    if factor is None:
        raise ValidationError("Start authenticator setup first.")
    if not await verify_totp_code(factor, code):
        raise ValidationError("That code didn't match. Check the time on your device.")

    await factor.arefresh_from_db()
    factor.user = user
    event = await _confirm_factor(
        user, factor, organisation_id=organisation_id, request=request
    )
    await publish_staged(event)

    return factor


# --- Email and SMS codes -----------------------------------------------------


async def start_code_factor(
    user: User,
    kind: str,
    *,
    phone_number: str | None = None,
    ip: str | None = None,
    user_agent: str = "",
) -> dict:
    if kind == MfaFactor.Kind.EMAIL:
        destination = user.email
        channel = OneTimeCode.Channel.EMAIL
    elif kind == MfaFactor.Kind.SMS:
        destination = require_phone(
            phone_number or user.phone_number or "",
            "Enter a valid phone number, including country code.",
        )
        channel = OneTimeCode.Channel.SMS
    else:
        raise ValidationError("Unsupported method.")

    factor = await _replace_pending_factor(
        user,
        kind,
        destination=destination if kind == MfaFactor.Kind.SMS else "",
    )

    await otp_service.send_otp(
        user,
        OneTimeCode.Purpose.MFA_SETUP,
        channel,
        ip=ip,
        user_agent=user_agent,
        destination=destination,
        method=kind,
    )

    masked = (
        otp_service.mask_phone(destination)
        if kind == MfaFactor.Kind.SMS
        else otp_service.mask_email(destination)
    )

    return {"factor_id": str(factor.id), "method": kind, "destination": masked}


async def confirm_code_factor(
    user: User,
    kind: str,
    code: str,
    *,
    ip: str | None = None,
    organisation_id=None,
    request=None,
) -> MfaFactor:
    factor = await (
        MfaFactor.objects.filter(user=user, kind=kind, confirmed_at__isnull=True)
        .order_by("-created_at")
        .afirst()
    )
    if factor is None:
        raise ValidationError("Request a code first.")

    channel = OneTimeCode.Channel.EMAIL

    if kind == MfaFactor.Kind.SMS:
        channel = OneTimeCode.Channel.SMS

    await otp_service.verify_otp(
        user, OneTimeCode.Purpose.MFA_SETUP, code, ip=ip, channel=channel
    )
    factor.user = user
    event = await _confirm_factor(
        user, factor, organisation_id=organisation_id, request=request
    )
    await publish_staged(event)

    return factor


# --- Management --------------------------------------------------------------


async def get_factor(user: User, factor_id: str) -> MfaFactor:
    factor = await (
        MfaFactor.objects.select_related("credential", "user")
        .filter(user=user, pk=factor_id, confirmed_at__isnull=False)
        .afirst()
    )
    if factor is None:
        raise NotFoundError("Not found.")

    return factor


@atomic_core
def _set_default(user: User, factor_id: str) -> MfaFactor:
    factor = (
        MfaFactor.objects.select_for_update(of=("self",))
        .select_related("credential", "user")
        .filter(user=user, pk=factor_id, confirmed_at__isnull=False)
        .first()
    )
    if factor is None:
        raise NotFoundError("Not found.")

    MfaFactor.objects.filter(user=user).exclude(pk=factor.pk).update(is_default=False)
    factor.is_default = True
    factor.save(update_fields=["is_default", "updated_at"])

    return factor


async def set_default(user: User, factor_id: str) -> MfaFactor:
    return await _set_default(user, factor_id)


async def _recheck(user: User, *, password: str | None, code: str | None) -> None:
    if password and await user.acheck_password(password):
        return

    if code:
        for factor in await confirmed_factors(user):
            if factor.kind == MfaFactor.Kind.TOTP and await verify_totp_code(
                factor, code
            ):
                return

    raise ValidationError("Confirm your password or a current authenticator code.")


@atomic_core
def _remove_factor(
    user: User,
    factor_id: str,
    *,
    organisation_id=None,
    request=None,
) -> DirectEvent | None:
    factor = (
        MfaFactor.objects.select_for_update(of=("self",))
        .select_related("credential")
        .filter(user=user, pk=factor_id, confirmed_at__isnull=False)
        .first()
    )
    if factor is None:
        raise NotFoundError("Not found.")

    kind = factor.kind
    was_default = factor.is_default
    credential = factor.credential
    factor.delete()

    if credential is not None:
        credential.delete()

    remaining = list(_confirmed(user))
    if was_default and remaining:
        remaining[0].is_default = True
        remaining[0].save(update_fields=["is_default", "updated_at"])

    if user.mfa_enabled != bool(remaining):
        user.mfa_enabled = bool(remaining)
        user.save(update_fields=["mfa_enabled", "updated_at"])

    return stage_user_event(
        user,
        "auth.mfa_disabled",
        {"method": kind, "has_other_methods": bool(remaining)},
        organisation_id=organisation_id,
        meta=request_meta(request),
    )


async def remove_factor(
    user: User,
    factor_id: str,
    *,
    password: str | None = None,
    code: str | None = None,
    ip: str | None = None,
    organisation_id=None,
    request=None,
) -> None:
    await throttle_attempt(user, ip, "factor-remove")
    await get_factor(user, factor_id)
    await _recheck(user, password=password, code=code)
    event = await _remove_factor(
        user, factor_id, organisation_id=organisation_id, request=request
    )
    await publish_staged(event)
