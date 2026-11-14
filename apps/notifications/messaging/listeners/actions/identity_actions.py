"""Team invitation email."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings

from apps.notifications.messaging.context import frontend_url
from apps.notifications.messaging.listeners.actions.common import (
    ROLE_LABELS,
    first_name,
    format_date,
    payload_of,
)
from apps.notifications.messaging.notifications.manager import send_notification
from apps.notifications.messaging.notifications.schema import EmailConfig


def invitation_context(membership, inviter_name: str = "") -> dict:
    ttl = int(getattr(settings, "INVITATION_TTL_DAYS", 7))
    expires = (
        membership.invited_at + timedelta(days=ttl) if membership.invited_at else None
    )
    return {
        "first_name": first_name(membership.user.full_name),
        "inviter_name": inviter_name or f"Your team at {membership.organisation.name}",
        "organisation_name": membership.organisation.name,
        "role_label": ROLE_LABELS.get(membership.role, membership.role.title()),
        "expires_on": format_date(expires) if expires else "",
        "accept_url": frontend_url(
            "accept-invite?" + urlencode({"token": membership.invitation_token})
        ),
    }


async def _inviter_name(inviter_id) -> str:
    from apps.identity.models import User

    if not inviter_id:
        return ""
    inviter = (
        await User.objects.filter(pk=inviter_id).only("full_name", "email").afirst()
    )
    if inviter is None:
        return ""
    return inviter.full_name or inviter.email


async def _invited_membership(membership_id):
    from apps.identity.models import OrganisationMembership

    membership = await (
        OrganisationMembership.objects.select_related("user", "organisation")
        .filter(pk=membership_id)
        .afirst()
    )
    if (
        membership is None
        or membership.status != OrganisationMembership.Status.INVITED
        or not membership.invitation_token
    ):
        return None
    return membership


async def send_invitation(envelope: dict) -> None:
    payload = payload_of(envelope)
    membership = await _invited_membership(payload.get("membership_id"))
    if membership is None:
        return
    inviter_name = await _inviter_name(payload.get("inviter_id"))
    context = invitation_context(membership, inviter_name)
    await send_notification(
        user_id=membership.user_id,
        contact=membership.user.email,
        organisation_id=membership.organisation_id,
        data=context,
        email_config=EmailConfig(
            template="team/invitation",
            subject=(
                f"{context['inviter_name']} invited you to "
                f"{membership.organisation.name} on Kora CX"
            ),
        ),
        bypass_preferences=True,
        dedupe_key=f"invite:{envelope.get('event_id') or membership.id}",
    )


async def send_invitation_reminder(envelope: dict) -> None:
    payload = payload_of(envelope)
    membership = await _invited_membership(payload.get("membership_id"))
    if membership is None:
        return
    inviter_name = await _inviter_name(payload.get("inviter_id"))
    context = invitation_context(membership, inviter_name)
    await send_notification(
        user_id=membership.user_id,
        contact=membership.user.email,
        organisation_id=membership.organisation_id,
        data=context,
        email_config=EmailConfig(
            template="team/invitation_reminder",
            subject=f"Your invitation to {membership.organisation.name} is waiting",
        ),
        bypass_preferences=True,
        dedupe_key=(
            f"invite-reminder:{membership.id}:{membership.invitation_token[:12]}:"
            f"{payload.get('stage') or 'reminder'}"
        ),
    )
