"""Agent canvas nodes: start a conversation session and resume the DAG on exit."""

import logging
from uuid import UUID

from apps.common.db import atomic_core
from apps.interactions.services import temporal_bridge
from apps.voice_agents.models import VoiceAgentVersion, VoiceSession
from apps.workflows.models import WorkflowRun

logger = logging.getLogger(__name__)


async def start_agent_for_node(
    *,
    run: WorkflowRun,
    node_id: str,
    config: dict,
    state: dict,
) -> dict:
    """Pin a published agent, attach/start the session, then wait for an exit signal."""

    result = await _start_agent_for_node_db(
        run=run, node_id=node_id, config=config, state=state
    )
    if not result.get("ok"):
        return result

    if result.get("channel") == "digital":
        from apps.messaging.services.conversation.starter import ensure_digital_agent

        inbound = {
            "body": str(state.get("body") or ""),
            "customer_key": str(state.get("customer_key") or ""),
            "message_id": str(state.get("message_id") or ""),
        }

        try:
            await ensure_digital_agent(
                interaction_id=state.get("interaction_id"),
                organisation_id=run.organisation_id,
                correlation_id=str(state.get("correlation_id") or ""),
                inbound=inbound if any(inbound.values()) else None,
            )
        except Exception:
            logger.exception(
                "digital agent start failed for workflow run=%s node=%s",
                run.id,
                node_id,
            )
            return {**result, "ok": False, "error_code": "digital_agent_start_failed"}

    return result


@atomic_core
def _start_agent_for_node_db(
    *,
    run: WorkflowRun,
    node_id: str,
    config: dict,
    state: dict,
) -> dict:
    """Point the conversation at the step's agent and mark the run as waiting for it.

    Calls keep this on the voice session, and written conversations in the
    interaction's metadata. ``awaiting_agent`` in the run's state is how the run is
    found again when the agent finishes.
    """

    locked = WorkflowRun.objects.select_for_update().get(pk=run.pk)
    agent_version_id = str(config.get("agent_version_id") or "").strip()
    channel = str(config.get("channel") or "voice").strip() or "voice"
    exit_on = str(config.get("exit_on") or "end_interaction,handoff,fallback").strip()

    if not agent_version_id:
        return {"ok": False, "error_code": "agent_version_required"}

    try:
        version_uuid = UUID(agent_version_id)
    except ValueError:
        return {"ok": False, "error_code": "agent_version_invalid"}

    version = (
        VoiceAgentVersion.objects.filter(
            pk=version_uuid,
            voice_agent__organisation_id=locked.organisation_id,
            status=VoiceAgentVersion.Status.PUBLISHED,
        )
        .select_related("voice_agent")
        .first()
    )
    if version is None:
        return {"ok": False, "error_code": "agent_version_not_found"}

    interaction_id = state.get("interaction_id")
    session_id = None

    if interaction_id and channel == "voice":
        session = (
            VoiceSession.objects.filter(
                organisation_id=locked.organisation_id,
                interaction_id=interaction_id,
            )
            .exclude(status__in=[VoiceSession.Status.ENDED, VoiceSession.Status.FAILED])
            .order_by("-created_at")
            .first()
        )

        if session is None:
            session = (
                VoiceSession.objects.filter(
                    organisation_id=locked.organisation_id,
                    interaction_id=interaction_id,
                )
                .order_by("-created_at")
                .first()
            )

        if session is not None:
            session.voice_agent_version = version
            session.workflow_run_id = locked.id
            session.workflow_node_id = node_id[:64]
            session.save(
                update_fields=[
                    "voice_agent_version",
                    "workflow_run",
                    "workflow_node_id",
                    "updated_at",
                ]
            )

            session_id = str(session.id)

    if interaction_id and channel == "digital":
        from apps.interactions.models import Interaction

        interaction = (
            Interaction.objects.select_for_update()
            .filter(pk=interaction_id, organisation_id=locked.organisation_id)
            .first()
        )
        if interaction is not None:
            meta = dict(interaction.metadata or {})
            meta["workflow_run_id"] = str(locked.id)
            meta["workflow_node_id"] = node_id[:64]
            meta["workflow_agent_version_id"] = str(version.id)
            interaction.metadata = meta
            interaction.save(update_fields=["metadata", "updated_at"])

    awaiting = {
        "node_id": node_id,
        "agent_version_id": str(version.id),
        "channel": channel,
        "exit_on": exit_on,
        "max_turns": str(config.get("max_turns") or ""),
        "idle_seconds": str(config.get("idle_seconds") or ""),
        "outcome_key": str(config.get("outcome_key") or ""),
        "session_id": session_id or "",
    }

    state_json = dict(locked.state_json or {})
    state_json["awaiting_agent"] = awaiting
    locked.state_json = state_json
    locked.snapshot = {"node_id": node_id, "phase": "waiting_agent"}
    locked.save(update_fields=["state_json", "snapshot", "updated_at"])

    return {
        "ok": True,
        "waiting": True,
        "agent_version_id": str(version.id),
        "channel": channel,
        "exit_on": exit_on,
        "session_id": session_id or "",
    }


async def complete_agent_session(
    *,
    organisation_id,
    interaction_id=None,
    workflow_run_id=None,
    exit_reason: str = "end_interaction",
    state_patch: dict | None = None,
) -> dict:
    """Signal dagrun when an agent session exits (handoff, end, idle, etc.)."""

    run = await _find_waiting_run(
        organisation_id=organisation_id,
        interaction_id=interaction_id,
        workflow_run_id=workflow_run_id,
    )

    awaiting = dict((run.state_json or {}).get("awaiting_agent") or {}) if run else {}
    if run is None or not awaiting:
        return {"signalled": False, "reason": "no_waiting_run"}

    allowed = {
        part.strip()
        for part in str(awaiting.get("exit_on") or "").split(",")
        if part.strip()
    }

    reason = str(exit_reason or "fallback").strip() or "fallback"
    if allowed and reason not in allowed:
        # Still resume on fallback edge so the graph cannot stick forever.
        reason = "fallback"

    payload = {
        "exit_reason": reason,
        "state_patch": dict(state_patch or {}),
        "node_id": awaiting.get("node_id") or "",
    }

    await temporal_bridge.signal_workflow(
        workflow_id=run.temporal_workflow_id,
        name="agent.session.completed",
        organisation_id=organisation_id,
        payload=payload,
    )

    await _clear_awaiting(run.id, node_id=payload["node_id"])

    return {
        "signalled": True,
        "workflow_run_id": str(run.id),
        "exit_reason": reason,
    }


async def _find_waiting_run(*, organisation_id, interaction_id, workflow_run_id):
    """The run that is waiting for this conversation's agent.

    Tried in order: the id given, the voice session, the interaction's metadata,
    then the newest running workflows. The last is a slow fallback, so it looks at
    twenty.
    """

    if workflow_run_id:
        return await WorkflowRun.objects.filter(
            pk=workflow_run_id,
            organisation_id=organisation_id,
            status=WorkflowRun.Status.RUNNING,
        ).afirst()

    if not interaction_id:
        return None

    session = await (
        VoiceSession.objects.filter(
            organisation_id=organisation_id,
            interaction_id=interaction_id,
            workflow_run_id__isnull=False,
        )
        .order_by("-created_at")
        .afirst()
    )

    if session is not None and session.workflow_run_id:
        return await WorkflowRun.objects.filter(
            pk=session.workflow_run_id,
            organisation_id=organisation_id,
        ).afirst()

    from apps.interactions.models import Interaction

    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    meta_run = (
        (interaction.metadata or {}).get("workflow_run_id") if interaction else None
    )
    if meta_run:
        run = await WorkflowRun.objects.filter(
            pk=meta_run,
            organisation_id=organisation_id,
            status=WorkflowRun.Status.RUNNING,
        ).afirst()
        if run is not None:
            return run

    async for run in WorkflowRun.objects.filter(
        organisation_id=organisation_id,
        status=WorkflowRun.Status.RUNNING,
    ).order_by("-created_at")[:20]:
        state = run.state_json or {}
        if str(state.get("interaction_id") or "") == str(interaction_id):
            if state.get("awaiting_agent"):
                return run

    return None


@atomic_core
def _clear_awaiting(run_id, *, node_id: str) -> None:
    """Drop the wait that was just signalled, not one a later node has set."""

    run = WorkflowRun.objects.select_for_update().get(pk=run_id)
    state = dict(run.state_json or {})
    if (state.get("awaiting_agent") or {}).get("node_id", "") != node_id:
        return

    state.pop("awaiting_agent")
    run.state_json = state
    run.save(update_fields=["state_json", "updated_at"])
