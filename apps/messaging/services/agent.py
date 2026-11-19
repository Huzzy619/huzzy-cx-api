"""Digital agent helpers used by Temporal Activities via internal HTTP."""

from uuid import UUID

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError
from apps.interactions.models import Interaction, InteractionEvent
from apps.messaging.services.outbound import send_outbound
from apps.routing.services.escalate import escalate_interaction


@atomic_core
def append_decision_trace(
    *,
    organisation_id: UUID,
    interaction_id: UUID,
    trace: dict,
) -> dict:
    interaction = (
        Interaction.objects.select_for_update()
        .filter(pk=interaction_id, organisation_id=organisation_id)
        .first()
    )
    if interaction is None:
        raise NotFoundError("Interaction not found.")
    meta = dict(interaction.metadata or {})
    traces = list(meta.get("decision_trace") or [])
    traces.append(trace)
    meta["decision_trace"] = traces[-50:]
    interaction.metadata = meta
    interaction.save(update_fields=["metadata", "updated_at"])
    InteractionEvent.objects.create(
        organisation_id=organisation_id,
        interaction=interaction,
        source=InteractionEvent.Source.WORKFLOW,
        source_scope="digital_agent",
        source_event_id=f"trace:{trace.get('turn_id') or len(traces)}",
        event_type="digital.decision_trace",
        payload=trace,
    )
    return {"ok": True, "trace_count": len(meta["decision_trace"])}


async def escalate(
    *,
    organisation_id: UUID,
    interaction_id: UUID,
    queue_id: UUID | None = None,
    reason: str = "",
) -> dict:
    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")
    outcome = await escalate_interaction(
        interaction=interaction,
        queue_id=queue_id,
        reason=reason or "digital_agent_handoff",
    )
    meta = dict(interaction.metadata or {})
    workflow_run_id = meta.get("workflow_run_id")
    if workflow_run_id:
        from apps.workflows.services.agent_session import complete_agent_session

        await complete_agent_session(
            organisation_id=organisation_id,
            interaction_id=interaction_id,
            workflow_run_id=workflow_run_id,
            exit_reason="handoff",
        )
    return {
        "status": outcome.status,
        "queue_id": str(outcome.queue_id) if outcome.queue_id else None,
        "assignment_id": (
            str(outcome.assignment_id) if outcome.assignment_id else None
        ),
        "agent_id": (
            str(outcome.reserved_agent_id) if outcome.reserved_agent_id else None
        ),
        "overflow_action": outcome.overflow_action or "",
        "fallback_message": outcome.fallback_message or "",
    }


async def reply(
    *,
    organisation_id: UUID,
    interaction_id: UUID,
    body: str,
    idempotency_key: str = "",
    template_name: str | None = None,
) -> dict:
    return await send_outbound(
        organisation_id=organisation_id,
        interaction_id=interaction_id,
        body=body,
        template_name=template_name,
        idempotency_key=idempotency_key,
    )
