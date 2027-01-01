"""Which reminder events send a message, and how."""

from collections.abc import Awaitable, Callable

from apps.notifications.messaging.listeners.actions import (
    billing_actions,
    identity_actions,
    reminder_actions,
)


def get_routing_actions() -> dict[str, Callable[[dict], Awaitable[None]]]:
    return {
        "reminders.invitation": identity_actions.send_invitation_reminder,
        "reminders.invoice_unpaid": billing_actions.send_invoice_unpaid_reminder,
        "reminders.mfa_setup": reminder_actions.send_mfa_setup_nudge,
    }
