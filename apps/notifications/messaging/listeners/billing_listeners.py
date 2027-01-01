"""Which billing events send a message, and how."""

from collections.abc import Awaitable, Callable

from apps.notifications.messaging.listeners.actions import billing_actions


def get_routing_actions() -> dict[str, Callable[[dict], Awaitable[None]]]:
    return {
        "billing.payment_succeeded": billing_actions.send_payment_success,
        "billing.payment_failed": billing_actions.send_payment_failed,
        "billing.invoice_ready": billing_actions.send_invoice_ready,
        "billing.credits_topped_up": billing_actions.send_credits_topped_up,
        "billing.low_balance": billing_actions.send_low_balance,
        "billing.ai_messaging_allowance": billing_actions.send_ai_messaging_allowance,
    }
