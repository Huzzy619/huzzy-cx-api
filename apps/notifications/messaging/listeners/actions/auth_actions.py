"""Security email and SMS for sign-in, codes, passwords and MFA.

Every message here bypasses notification opt-outs.
"""

import logging
from urllib.parse import urlencode

from apps.notifications.messaging.context import frontend_url
from apps.notifications.messaging.enums import NotificationChannel
from apps.notifications.messaging.listeners.actions.common import (
    first_name,
    format_when,
    method_label,
    payload_of,
)
from apps.notifications.messaging.notifications.manager import send_notification
from apps.notifications.messaging.notifications.schema import EmailConfig, SMSConfig

OTP_EMAIL = {
    "login": ("auth/login_otp", "Your Kora CX sign-in code"),
    "mfa_setup": ("auth/mfa_setup_code", "Confirm your Kora CX sign-in method"),
    "verify_email": ("auth/verify_email", "Verify your email for Kora CX"),
}
OTP_SMS = {
    "login": "login_otp",
    "mfa_setup": "mfa_setup_otp",
    "reset_password": "password_reset_otp",
}

logger = logging.getLogger(__name__)


async def _user(user_id):
    from apps.identity.models import User

    return await User.objects.filter(pk=user_id).afirst()


def _sign_in_context(payload: dict) -> dict:
    return {
        "occurred_at": format_when(payload.get("occurred_at")),
        "ip_address": payload.get("ip_address") or "",
        "user_agent": payload.get("user_agent") or "",
    }


async def send_otp(envelope: dict) -> None:
    """Send a one-time code by text or email.

    ``destination`` is used when a new address is being confirmed and is not on the
    account yet.
    """

    payload = payload_of(envelope)
    user = await _user(payload.get("user_id"))
    if user is None:
        return

    purpose = str(payload.get("purpose") or "login")
    channel = str(payload.get("channel") or "email")
    data = {
        "first_name": first_name(user.full_name),
        "email": user.email,
        "code": payload.get("code"),
        "expires_minutes": payload.get("expires_minutes") or 10,
        "method_label": method_label(payload.get("method") or channel),
        **_sign_in_context(payload),
    }

    if channel == NotificationChannel.SMS:
        await send_notification(
            user_id=user.id,
            contact=payload.get("destination") or user.phone_number,
            data=data,
            channels={NotificationChannel.SMS},
            sms_config=SMSConfig(template=OTP_SMS.get(purpose, "login_otp")),
            bypass_preferences=True,
        )
        return

    template, subject = OTP_EMAIL.get(purpose, OTP_EMAIL["login"])

    if purpose == "verify_email":
        data["verify_url"] = frontend_url(
            "verify-email?" + urlencode({"email": user.email})
        )

    await send_notification(
        user_id=user.id,
        contact=payload.get("destination") or user.email,
        data=data,
        email_config=EmailConfig(template=template, subject=subject),
        bypass_preferences=True,
    )


async def send_password_reset(envelope: dict) -> None:
    payload = payload_of(envelope)
    user = await _user(payload.get("user_id"))
    if user is None:
        return

    reset_url = frontend_url(
        "reset-password?"
        + urlencode({"token": payload.get("token") or "", "email": user.email})
    )
    logger.info("password reset email prepared user_id=%s", user.id)

    await send_notification(
        user_id=user.id,
        contact=user.email,
        data={
            "first_name": first_name(user.full_name),
            "email": user.email,
            "code": payload.get("code"),
            "reset_url": reset_url,
            "expires_minutes": payload.get("expires_minutes") or 30,
        },
        email_config=EmailConfig(
            template="auth/password_reset", subject="Reset your Kora CX password"
        ),
        bypass_preferences=True,
    )


async def send_password_changed(envelope: dict) -> None:
    payload = payload_of(envelope)
    user = await _user(payload.get("user_id"))
    if user is None:
        return

    await send_notification(
        user_id=user.id,
        contact=user.email,
        organisation_id=envelope.get("organisation_id"),
        data={
            "first_name": first_name(user.full_name),
            "email": user.email,
            "reset_url": frontend_url("forgot-password"),
            **_sign_in_context(payload),
        },
        email_config=EmailConfig(
            template="auth/password_changed",
            subject="Your Kora CX password was changed",
        ),
        bypass_preferences=True,
    )


async def send_new_login_alert(envelope: dict) -> None:
    payload = payload_of(envelope)
    user = await _user(payload.get("user_id"))
    if user is None:
        return

    await send_notification(
        user_id=user.id,
        contact=user.email,
        organisation_id=envelope.get("organisation_id"),
        data={
            "first_name": first_name(user.full_name),
            "organisation_name": payload.get("organisation_name") or "",
            **_sign_in_context(payload),
        },
        email_config=EmailConfig(
            template="auth/new_login_alert", subject="New sign-in to Kora CX"
        ),
        bypass_preferences=True,
    )


async def send_mfa_enabled(envelope: dict) -> None:
    payload = payload_of(envelope)
    user = await _user(payload.get("user_id"))
    if user is None:
        return

    await send_notification(
        user_id=user.id,
        contact=user.email,
        organisation_id=envelope.get("organisation_id"),
        data={
            "first_name": first_name(user.full_name),
            "method_label": method_label(payload.get("method")),
            "occurred_at": format_when(payload.get("occurred_at")),
        },
        email_config=EmailConfig(
            template="auth/mfa_enabled",
            subject="Two-factor authentication is on for Kora CX",
        ),
        bypass_preferences=True,
    )


async def send_mfa_disabled(envelope: dict) -> None:
    payload = payload_of(envelope)
    user = await _user(payload.get("user_id"))
    if user is None:
        return

    await send_notification(
        user_id=user.id,
        contact=user.email,
        organisation_id=envelope.get("organisation_id"),
        data={
            "first_name": first_name(user.full_name),
            "method_label": method_label(payload.get("method")),
            "has_other_methods": bool(payload.get("has_other_methods")),
            "occurred_at": format_when(payload.get("occurred_at")),
        },
        email_config=EmailConfig(
            template="auth/mfa_disabled",
            subject="A sign-in method was removed from Kora CX",
        ),
        bypass_preferences=True,
    )


async def send_passkey_added(envelope: dict) -> None:
    payload = payload_of(envelope)
    user = await _user(payload.get("user_id"))
    if user is None:
        return

    await send_notification(
        user_id=user.id,
        contact=user.email,
        organisation_id=envelope.get("organisation_id"),
        data={
            "first_name": first_name(user.full_name),
            "passkey_name": payload.get("passkey_name") or "Passkey",
            **_sign_in_context(payload),
        },
        email_config=EmailConfig(
            template="auth/passkey_added",
            subject="A passkey was added to your Kora CX account",
        ),
        bypass_preferences=True,
    )
