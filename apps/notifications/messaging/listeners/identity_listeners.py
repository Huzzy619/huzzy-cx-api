"""Which membership and invitation events send a message, and how."""

from collections.abc import Awaitable, Callable

from apps.notifications.messaging.listeners.actions import identity_actions


def get_routing_actions() -> dict[str, Callable[[dict], Awaitable[None]]]:
    return {
        "membership.invited": identity_actions.send_invitation,
    }
