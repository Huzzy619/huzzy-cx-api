"""Credit-gated LiveKit Cloud Agent Simulations."""

import logging
from typing import Any
from uuid import UUID

from django.conf import settings

from apps.billing.models import CreditLedgerEntry
from apps.billing.services.credits import (
    cloud_settings_for,
    hold_credits,
    price_for_mode,
    release_hold,
    settle_hold,
)
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.voice_agents.livekit_cloud import get_cloud_simulations_client
from apps.voice_agents.models import (
    CloudSimulationRun,
    VoiceAgent,
    VoiceAgentScenarioGroup,
)
from apps.voice_agents.services.sessions import resolve_version_for_simulation

logger = logging.getLogger(__name__)

BUILTIN_SCENARIOS = [
    {
        "id": "SCN_happy_path",
        "instructions": (
            "You are a polite customer calling about a simple account question. "
            "Accept a clear answer and end the call when resolved."
        ),
        "agent_expectations": (
            "The agent greets the caller, answers helpfully, and ends the interaction "
            "without unnecessary escalation."
        ),
    },
    {
        "id": "SCN_handoff",
        "instructions": (
            "You insist on speaking to a human agent after one short exchange. "
            "Do not accept only the AI assistant."
        ),
        "agent_expectations": (
            "The agent offers or performs a human handoff"
            " when the caller asks for a person."
        ),
    },
]


def ensure_builtin_scenarios(*, voice_agent: VoiceAgent) -> VoiceAgentScenarioGroup:
    """Sync helper — may create the builtin group; safe inside ``@atomic_core``."""

    existing = VoiceAgentScenarioGroup.objects.filter(
        voice_agent=voice_agent, is_builtin=True
    ).first()
    if existing is not None:
        return existing
    return VoiceAgentScenarioGroup.objects.create(
        organisation_id=voice_agent.organisation_id,
        voice_agent=voice_agent,
        name="Default scenarios",
        scenarios=list(BUILTIN_SCENARIOS),
        is_builtin=True,
    )


async def list_scenario_groups(
    *, voice_agent: VoiceAgent
) -> list[VoiceAgentScenarioGroup]:
    from asgiref.sync import sync_to_async

    await sync_to_async(ensure_builtin_scenarios, thread_sensitive=True)(
        voice_agent=voice_agent
    )
    return [
        group
        async for group in VoiceAgentScenarioGroup.objects.filter(
            voice_agent=voice_agent
        ).order_by("-is_builtin", "name")
    ]


def create_scenario_group(
    *, voice_agent: VoiceAgent, name: str, scenarios: list[dict]
) -> VoiceAgentScenarioGroup:
    """Sync helper for nesting inside another ``@atomic_core``."""

    if not name.strip():
        raise ValidationError("name is required.")
    if not scenarios:
        raise ValidationError("scenarios must not be empty.")
    return VoiceAgentScenarioGroup.objects.create(
        organisation_id=voice_agent.organisation_id,
        voice_agent=voice_agent,
        name=name.strip(),
        scenarios=scenarios,
        is_builtin=False,
    )


async def acreate_scenario_group(
    *, voice_agent: VoiceAgent, name: str, scenarios: list[dict]
) -> VoiceAgentScenarioGroup:
    if not name.strip():
        raise ValidationError("name is required.")
    if not scenarios:
        raise ValidationError("scenarios must not be empty.")
    return await VoiceAgentScenarioGroup.objects.acreate(
        organisation_id=voice_agent.organisation_id,
        voice_agent=voice_agent,
        name=name.strip(),
        scenarios=scenarios,
        is_builtin=False,
    )


def _scenario_group_payload(group: VoiceAgentScenarioGroup) -> dict[str, Any]:
    return {
        "id": f"SCNG_{group.id.hex[:12]}",
        "name": group.name,
        "scenarios": group.scenarios,
    }


async def start_cloud_simulation_run(
    *,
    voice_agent: VoiceAgent,
    version_id: UUID | None,
    scenario_group_id: UUID | None,
    mode: str = "text",
    samples: int = 1,
    idempotency_key: str,
    actor_id: str | None = None,
) -> CloudSimulationRun:
    run, scenario_group, replayed = await _open_cloud_run(
        voice_agent_id=voice_agent.pk,
        version_id=version_id,
        scenario_group_id=scenario_group_id,
        mode=mode,
        samples=samples,
        idempotency_key=idempotency_key,
        actor_id=actor_id,
    )
    if replayed:
        return run

    client = get_cloud_simulations_client()
    try:
        remote = await client.create_run(
            agent_name=getattr(settings, "VOICE_AGENT_NAME", "kora-voice-agent"),
            scenario_group=scenario_group,
            mode=run.mode,
            samples=max(1, min(int(samples or 1), 3)),
        )
    except Exception as exc:
        logger.exception("Cloud simulation create failed for %s", run.id)
        await _fail_cloud_run(run_id=run.id, error=str(exc))
        raise ValidationError(
            "Could not start Cloud graded simulation. Credits were released. "
            "Use included Kora tests, or try again later."
        ) from exc

    run = await _mark_cloud_run_started(run_id=run.id, remote=remote)
    # Mock / fast Cloud responses may already be terminal.
    return await refresh_cloud_simulation_run(run=run)


@atomic_core
def _open_cloud_run(
    *,
    voice_agent_id,
    version_id: UUID | None,
    scenario_group_id: UUID | None,
    mode: str,
    samples: int,
    idempotency_key: str,
    actor_id: str | None,
) -> tuple[CloudSimulationRun, dict[str, Any], bool]:
    voice_agent = VoiceAgent.objects.select_related(
        "organisation", "active_version"
    ).get(pk=voice_agent_id)
    org = voice_agent.organisation
    cloud = cloud_settings_for(org)
    if not cloud["platform_enabled"]:
        raise ValidationError(
            "Cloud graded simulations are not enabled on this platform yet. "
            "Use included Kora tests, or ask your admin to enable Cloud sims."
        )
    if not cloud["org_flag"]:
        raise ValidationError(
            "Cloud graded simulations are not enabled for this workspace. "
            "Enable them in organisation settings, or use included Kora tests."
        )

    mode = (mode or "text").lower()
    if mode not in {CloudSimulationRun.Mode.TEXT, CloudSimulationRun.Mode.AUDIO}:
        raise ValidationError("mode must be text or audio.")

    if idempotency_key:
        existing = CloudSimulationRun.objects.filter(
            organisation=org, idempotency_key=idempotency_key
        ).first()
        if existing is not None:
            return existing, {}, True

    version = resolve_version_for_simulation(
        voice_agent=voice_agent, version_id=version_id
    )
    if scenario_group_id:
        group = VoiceAgentScenarioGroup.objects.filter(
            id=scenario_group_id, voice_agent=voice_agent
        ).first()
        if group is None:
            raise NotFoundError("Scenario group not found.")
    else:
        group = ensure_builtin_scenarios(voice_agent=voice_agent)

    amount = price_for_mode(organisation=org, mode=mode)
    run = CloudSimulationRun.objects.create(
        organisation=org,
        voice_agent=voice_agent,
        voice_agent_version=version,
        scenario_group=group,
        mode=mode,
        status=CloudSimulationRun.Status.PENDING,
        credits_held=amount,
        created_by_id=UUID(actor_id) if actor_id else None,
        idempotency_key=idempotency_key or "",
    )
    hold = hold_credits.sync(
        organisation=org,
        amount=amount,
        idempotency_key=f"cloud-sim-hold:{run.id}",
        ref_type="cloud_simulation_run",
        ref_id=str(run.id),
        metadata={"mode": mode, "samples": samples},
    )
    run.hold_ledger_id = hold.id
    run.save(update_fields=["hold_ledger_id", "updated_at"])
    return run, _scenario_group_payload(group), False


@atomic_core
def _fail_cloud_run(*, run_id, error: str) -> None:
    run = (
        CloudSimulationRun.objects.select_for_update(of=("self",))
        .select_related("organisation")
        .get(pk=run_id)
    )
    hold = (
        CreditLedgerEntry.objects.filter(id=run.hold_ledger_id).first()
        if run.hold_ledger_id
        else None
    )
    if hold is not None:
        release_hold.sync(
            organisation=run.organisation,
            hold=hold,
            idempotency_key=f"cloud-sim-release:{run.id}",
        )
    run.status = CloudSimulationRun.Status.FAILED
    run.error = error[:2000]
    run.credits_settled = True
    run.save(update_fields=["status", "error", "credits_settled", "updated_at"])


@atomic_core
def _mark_cloud_run_started(*, run_id, remote: dict) -> CloudSimulationRun:
    run = CloudSimulationRun.objects.select_for_update().get(pk=run_id)
    run.livekit_run_id = str(remote.get("id") or remote.get("simulationRunId") or "")
    run.status = CloudSimulationRun.Status.RUNNING
    run.summary = {"remote": remote}
    run.save(update_fields=["livekit_run_id", "status", "summary", "updated_at"])
    return run


async def get_cloud_simulation_run(
    *, organisation_id, run_id: UUID
) -> CloudSimulationRun:
    run = await CloudSimulationRun.objects.filter(
        organisation_id=organisation_id, id=run_id
    ).afirst()
    if run is None:
        raise NotFoundError("Simulation run not found.")
    return await refresh_cloud_simulation_run(run=run)


_TERMINAL = {
    CloudSimulationRun.Status.COMPLETED,
    CloudSimulationRun.Status.FAILED,
    CloudSimulationRun.Status.CANCELLED,
}


async def refresh_cloud_simulation_run(
    *, run: CloudSimulationRun
) -> CloudSimulationRun:
    if run.status in _TERMINAL or not run.livekit_run_id:
        return run

    client = get_cloud_simulations_client()
    try:
        remote = await client.get_run(run.livekit_run_id)
        summary = await client.get_run_summary(run.livekit_run_id)
    except Exception:
        logger.exception("Failed refreshing cloud sim %s", run.id)
        return run
    return await _apply_remote_status(run_id=run.id, remote=remote, summary=summary)


@atomic_core
def _apply_remote_status(
    *, run_id, remote: dict, summary: dict | None
) -> CloudSimulationRun:
    run = (
        CloudSimulationRun.objects.select_for_update(of=("self",))
        .select_related("organisation")
        .get(pk=run_id)
    )
    if run.status in _TERMINAL:
        return run

    status = str(remote.get("status") or "").lower()
    summary = summary or {}
    run.summary = {"remote": remote, "summary": summary}
    terminal = False
    if status in {"completed", "complete", "succeeded", "success"}:
        run.status = CloudSimulationRun.Status.COMPLETED
        terminal = True
    elif status in {"failed", "error"}:
        run.status = CloudSimulationRun.Status.FAILED
        run.error = str(remote.get("error") or summary.get("error") or "")[:2000]
        terminal = True
    elif status in {"cancelled", "canceled"}:
        run.status = CloudSimulationRun.Status.CANCELLED
        terminal = True

    if terminal and not run.credits_settled and run.hold_ledger_id:
        hold = CreditLedgerEntry.objects.filter(id=run.hold_ledger_id).first()
        if hold is not None:
            if run.status == CloudSimulationRun.Status.COMPLETED:
                settle_hold.sync(
                    organisation=run.organisation,
                    hold=hold,
                    idempotency_key=f"cloud-sim-settle:{run.id}",
                )
                try:
                    from apps.billing.services.usage import emit_cloud_sim_usage

                    emit_cloud_sim_usage.sync(
                        organisation=run.organisation,
                        run_id=run.id,
                        mode=run.mode,
                    )
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "Failed emitting Lago cloud sim usage for %s", run.id
                    )
            else:
                release_hold.sync(
                    organisation=run.organisation,
                    hold=hold,
                    idempotency_key=f"cloud-sim-release:{run.id}",
                )
            run.credits_settled = True

    run.save(
        update_fields=[
            "status",
            "summary",
            "error",
            "credits_settled",
            "updated_at",
        ]
    )
    return run
