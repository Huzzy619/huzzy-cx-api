"""Which sign-in and security events send a message, and how."""

from collections.abc import Awaitable, Callable

from apps.notifications.messaging.listeners.actions import auth_actions

# Carry one-time codes or reset tokens, so they are published directly and
# never written to the outbox table.
DIRECT_ACTIONS = frozenset(
    {
        "auth.otp_requested",
        "auth.password_reset_requested",
    }
)


def get_routing_actions() -> dict[str, Callable[[dict], Awaitable[None]]]:
    return {
        "auth.otp_requested": auth_actions.send_otp,
        "auth.password_reset_requested": auth_actions.send_password_reset,
        "auth.password_changed": auth_actions.send_password_changed,
        "auth.new_login": auth_actions.send_new_login_alert,
        "auth.mfa_enabled": auth_actions.send_mfa_enabled,
        "auth.mfa_disabled": auth_actions.send_mfa_disabled,
        "auth.passkey_added": auth_actions.send_passkey_added,
    }
