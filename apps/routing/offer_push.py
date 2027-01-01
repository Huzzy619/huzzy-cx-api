"""Offer pushes to the agent's phones (MOB-BE-41).

Digital offers ring every phone where the agent is Available with a working
push token (see ``apps.agents.surfaces``). When the offer closes (accepted,
declined, expired), a replacement push with the same collapse id clears the
banner on every phone that got it. Voice offers ring as calls instead
(``apps.routing.rings``, M08).

Pushes never block or break routing: failures are logged and dropped.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from apps.interactions.models import Interaction, InteractionAssignment

logger = logging.getLogger(__name__)


async def agent_user_id(agent_id):
    from apps.workforce.models import AgentProfile

    return await (
        AgentProfile.objects.filter(pk=agent_id)
        .values_list("membership__user_id", flat=True)
        .afirst()
    )


async def notify_offer_created(
    interaction: Interaction, assignment: InteractionAssignment
) -> None:
    from apps.routing import rings

    try:
        if interaction.channel == Interaction.Channel.VOICE:
            await rings.ring_voice_offer(interaction, assignment)
        else:
            await _send_offer(interaction, assignment)
    except Exception:  # noqa: BLE001 - a push problem must not stop the offer
        logger.exception("offer push failed assignment=%s", assignment.pk)


async def _send_offer(interaction: Interaction, assignment: InteractionAssignment):
    """Ring the agent's phone for an offered conversation.

    Returns a short reason when nothing is sent. The caller's details are added
    only if the agent allows them on the lock screen.
    """

    from apps.agents.surfaces import ringable_phone_sessions
    from apps.contact_centres.models import Queue
    from apps.notifications.models import NotificationPreference
    from apps.notifications.services.delivery import push
    from apps.routing.services.desk import offer_timeout_seconds

    sessions = await ringable_phone_sessions(
        organisation_id=interaction.organisation_id, agent_id=assignment.agent_id
    )
    if not sessions:
        return "no-device"

    user_id = await agent_user_id(assignment.agent_id)
    preference = await NotificationPreference.objects.filter(
        organisation_id=interaction.organisation_id, user_id=user_id
    ).afirst()
    if preference and preference.push_opt_out:
        return "opt-out"

    queue_name = ""

    if assignment.queue_id:
        queue_name = (
            await Queue.objects.filter(pk=assignment.queue_id)
            .values_list("name", flat=True)
            .afirst()
        ) or ""

    details = ""

    if preference and preference.lock_screen_details:
        from apps.routing.context import summary_line
        from apps.voice_agents.models import VoiceSession

        session = await (
            VoiceSession.objects.filter(interaction_id=interaction.pk)
            .order_by("-started_at")
            .afirst()
        )

        details = (
            summary_line(list(session.decision_trace or []) if session else []) or ""
        )

    message = push.offer_message(
        organisation_id=interaction.organisation_id,
        assignment_id=assignment.pk,
        interaction_id=interaction.pk,
        channel=interaction.channel,
        queue_name=queue_name,
        expires_at=assignment.created_at + timedelta(seconds=offer_timeout_seconds()),
        details=details,
    )

    return await push.push_offer(
        user_id=user_id, device_session_ids=sessions, message=message
    )


async def notify_offer_closed(
    assignment: InteractionAssignment,
    *,
    organisation_id,
    reason: str,
    except_session=None,
) -> None:
    from apps.notifications.services.delivery import push
    from apps.routing import rings

    try:
        await rings.on_offer_closed(
            assignment, reason=reason, answered_session=except_session
        )
        user_id = await agent_user_id(assignment.agent_id)
        await push.push_offer_closed(
            user_id=user_id,
            organisation_id=organisation_id,
            assignment_id=assignment.pk,
            reason=reason,
            except_session=except_session,
        )
    except Exception:  # noqa: BLE001
        logger.exception("offer replacement push failed assignment=%s", assignment.pk)
