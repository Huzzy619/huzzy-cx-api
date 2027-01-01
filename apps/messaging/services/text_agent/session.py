"""Which agent answers a conversation, and its session.

A chat uses a ``VoiceSession`` without a room, so identity checks, tools,
tickets, the timeline and agent reports work as they do on a call.
"""

from uuid import UUID

from django.utils import timezone

from apps.audit.models import record_audit_event
from apps.common.db import atomic_core
from apps.interactions.models import Interaction
from apps.messaging.models import MessagingChannel
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion, VoiceSession
from apps.voice_agents.schemas import VERIFICATION_REQUIRED_TOOLS
from apps.voice_agents.services.sessions.identity_methods import (
    apply_identity_choice_now,
)
from apps.voice_agents.services.sessions.initialisation import get_active_voice_agent

TEXT_ENGINE = "text"
LEFT_TO_WORKFLOW = "workflow_continues"

_OVER = [VoiceSession.Status.ENDED, VoiceSession.Status.FAILED]


def answering_agent(channel: MessagingChannel) -> VoiceAgent | None:
    """The channel's own agent, else the centre's active one, if it is live."""

    if channel.voice_agent_id is None:
        return get_active_voice_agent(
            organisation=channel.organisation, contact_centre=channel.contact_centre
        )
    return (
        VoiceAgent.objects.select_related("active_version")
        .filter(
            pk=channel.voice_agent_id,
            organisation_id=channel.organisation_id,
            status=VoiceAgent.Status.ACTIVE,
            active_version__isnull=False,
        )
        .first()
    )


def _answering_version(
    *, channel: MessagingChannel, interaction: Interaction
) -> VoiceAgentVersion | None:
    pinned = _workflow_version(interaction)
    if pinned is not None:
        return pinned

    agent = answering_agent(channel)
    return agent.active_version if agent else None


def _workflow_version(interaction: Interaction) -> VoiceAgentVersion | None:
    version_id = (interaction.metadata or {}).get("workflow_agent_version_id")
    if not version_id:
        return None

    return VoiceAgentVersion.objects.filter(
        pk=version_id,
        voice_agent__organisation_id=interaction.organisation_id,
        status=VoiceAgentVersion.Status.PUBLISHED,
    ).first()


@atomic_core
def open_text_session(*, interaction_id, channel_id) -> VoiceSession | None:
    """The conversation's session, started if needed; None when no agent answers.

    A conversation keeps the version it started with, unless a workflow moves
    it to another agent.
    """

    interaction = (
        Interaction.objects.select_for_update(of=("self",))
        .select_related("organisation")
        .get(pk=interaction_id)
    )

    session = (
        VoiceSession.objects.select_related("voice_agent_version", "interaction")
        .filter(interaction=interaction, engine_provider=TEXT_ENGINE)
        .exclude(status__in=_OVER)
        .order_by("-created_at")
        .first()
    )

    run_id, node_id = _workflow_step(interaction)
    if session is not None and session.workflow_run_id == run_id:
        if session.workflow_node_id == node_id:
            return session

    channel = MessagingChannel.objects.select_related(
        "organisation", "contact_centre"
    ).get(pk=channel_id)
    version = _answering_version(channel=channel, interaction=interaction)
    if version is None:
        return None
    if session is not None:
        close_text_session(session, reason="workflow_moved_on")

    return _start(interaction, version, run_id=run_id, node_id=node_id)


def _workflow_step(interaction: Interaction) -> tuple[UUID | None, str]:
    metadata = interaction.metadata or {}
    if not metadata.get("workflow_agent_version_id"):
        return None, ""

    run_id = metadata.get("workflow_run_id")
    return (
        UUID(str(run_id)) if run_id else None,
        str(metadata.get("workflow_node_id") or ""),
    )


def _start(
    interaction: Interaction,
    version: VoiceAgentVersion,
    *,
    run_id: UUID | None,
    node_id: str,
) -> VoiceSession:
    config = version.config or {}
    needs_check = bool(set(config.get("tools") or []) & VERIFICATION_REQUIRED_TOOLS)
    session = VoiceSession.objects.create(
        organisation=interaction.organisation,
        interaction=interaction,
        voice_agent_version=version,
        status=VoiceSession.Status.ACTIVE,
        engine_provider=TEXT_ENGINE,
        language=str(config.get("language") or "en"),
        authentication_status=(
            VoiceSession.AuthenticationStatus.PENDING
            if needs_check
            else VoiceSession.AuthenticationStatus.NOT_REQUIRED
        ),
        workflow_run_id=run_id,
        workflow_node_id=node_id,
        started_at=timezone.now(),
    )

    apply_identity_choice_now(session, interaction)

    record_audit_event(
        organisation=interaction.organisation,
        actor_type="system",
        action="text_session.started",
        resource_type="voice_session",
        resource_id=str(session.id),
        metadata={"voice_agent_version_id": str(version.id)},
    )

    return session


def close_text_session(session: VoiceSession, *, reason: str) -> None:
    """End the agent's part only: the conversation itself goes on."""

    session.status = VoiceSession.Status.ENDED
    session.ended_at = timezone.now()
    session.termination_reason = reason
    session.save(
        update_fields=["status", "ended_at", "termination_reason", "updated_at"]
    )


@atomic_core
def leave_to_workflow(*, session_id) -> None:
    """The agent step is done, so the workflow decides what happens next."""

    session = VoiceSession.objects.select_for_update().get(pk=session_id)
    close_text_session(session, reason=LEFT_TO_WORKFLOW)
    interaction = Interaction.objects.select_for_update().get(pk=session.interaction_id)
    metadata = dict(interaction.metadata or {})
    metadata.pop("workflow_agent_version_id", None)
    metadata.pop("workflow_node_id", None)
    interaction.metadata = metadata
    interaction.save(update_fields=["metadata", "updated_at"])
