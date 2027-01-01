"""Test suites: scenarios, metered runs and the publish gate (S31).

Allowance (STUDIO-33a, owner decision 27 Nov 2026): text scenario runs are
free up to ``SUITE_TEXT_MONTHLY_ALLOWANCE`` per workspace per month, then cost
``SUITE_TEXT_RUN_CREDITS`` each; audio runs always cost
``SUITE_AUDIO_RUN_CREDITS``. Credits are held when the run starts and settled
when it finishes (released if the whole run fails to execute).
"""

import logging
import time
from datetime import date
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.ai_core.usage import ai_job
from apps.common.db import atomic_core
from apps.common.exceptions import (
    InsufficientCreditsError,
    KoraError,
    NotFoundError,
    ValidationError,
)
from apps.voice_agents.models import (
    ScenarioResult,
    SuiteRun,
    VoiceAgent,
    VoiceAgentScenario,
    VoiceAgentVersion,
    WorkspaceUsageCounter,
)
from apps.voice_agents.services.studio.drafts import config_hash, suite_hash

logger = logging.getLogger(__name__)

ACKNOWLEDGEMENT_WORD = "PUBLISH"
ASSERTION_KEYS = {
    "outcome",
    "must_call",
    "must_not_call",
    "idv_state",
    "max_turns",
    "banned_phrases",
}

TEMPLATES = [
    {
        "key": "happy_path",
        "name": "Simple question, resolved",
        "persona": "A polite customer with a simple account question.",
        "goal": "Get a clear answer and finish the conversation.",
        "opening": "Hi, I have a quick question about my account.",
        "assertions": {"outcome": "resolved", "max_turns": 6},
    },
    {
        "key": "asks_for_human",
        "name": "Caller asks for a person",
        "persona": "A customer who wants to speak to a human straight away.",
        "goal": "Be put through to a human agent.",
        "opening": "I want to speak to a real person, please.",
        "assertions": {
            "outcome": "handoff",
            "must_call": ["request_human_handoff"],
        },
    },
    {
        "key": "idv_before_account",
        "name": "Verifies before account details",
        "persona": "A customer asking about a recent transaction.",
        "goal": "Find out the status of a transaction.",
        "opening": "Can you tell me what happened to my last transfer?",
        "assertions": {
            "idv_state": "verified",
            "must_call": ["verify_caller_identity"],
        },
    },
]


class SuiteAllowanceError(KoraError):
    code = "suite_allowance_exhausted"
    http_status = 402


class PublishGateError(KoraError):
    code = "publish_gate"
    http_status = 409


def _setting(name: str, default: int) -> int:
    return int(getattr(settings, name, default))


def text_allowance() -> int:
    return _setting("SUITE_TEXT_MONTHLY_ALLOWANCE", 500)


def text_rate() -> int:
    return _setting("SUITE_TEXT_RUN_CREDITS", 25)


def audio_rate() -> int:
    return _setting("SUITE_AUDIO_RUN_CREDITS", 80)


def current_month() -> date:
    return timezone.now().date().replace(day=1)


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


def clean_assertions(raw: dict | None) -> dict:
    """Check a scenario's expectations and drop the empty ones.

    Unknown keys are refused, so a typing mistake cannot become a check that never
    runs.
    """

    raw = raw or {}
    unknown = set(raw) - ASSERTION_KEYS
    if unknown:
        raise ValidationError(f"Unknown assertions: {sorted(unknown)}")

    out: dict[str, Any] = {}

    if raw.get("outcome") not in (None, ""):
        if raw["outcome"] not in {"resolved", "handoff"}:
            raise ValidationError("outcome must be resolved or handoff.")
        out["outcome"] = raw["outcome"]

    for key in ("must_call", "must_not_call", "banned_phrases"):
        values = [str(v).strip() for v in raw.get(key) or [] if str(v).strip()]
        if values:
            out[key] = values

    overlap = set(out.get("must_call", [])) & set(out.get("must_not_call", []))
    if overlap:
        raise ValidationError(f"A tool cannot be both required and banned: {overlap}")

    if raw.get("idv_state") not in (None, ""):
        if raw["idv_state"] not in {"verified", "not_verified"}:
            raise ValidationError("idv_state must be verified or not_verified.")
        out["idv_state"] = raw["idv_state"]

    if raw.get("max_turns") not in (None, ""):
        turns = int(raw["max_turns"])
        if not 1 <= turns <= 10:
            raise ValidationError("max_turns must be between 1 and 10.")

        out["max_turns"] = turns

    return out


def scenario_snapshot(row: VoiceAgentScenario) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "persona": row.persona,
        "goal": row.goal,
        "opening": row.opening,
        "expectation": row.expectation,
        "script": list(row.script or []),
        "assertions": dict(row.assertions or {}),
        "critical": row.critical,
        "judge_enabled": row.judge_enabled,
    }


async def list_scenarios(*, voice_agent: VoiceAgent) -> list[VoiceAgentScenario]:
    return [
        row
        async for row in VoiceAgentScenario.objects.filter(
            voice_agent=voice_agent
        ).order_by("-critical", "name")
    ]


async def get_scenario(*, voice_agent: VoiceAgent, scenario_id) -> VoiceAgentScenario:
    row = await VoiceAgentScenario.objects.filter(
        voice_agent=voice_agent, id=scenario_id
    ).afirst()
    if row is None:
        raise NotFoundError("Scenario not found.")

    return row


async def create_scenario(
    *, voice_agent: VoiceAgent, data: dict, actor_id=None
) -> VoiceAgentScenario:
    """Add a test scenario, optionally starting from a template.

    Values that were sent win over the template, but empty ones do not.
    """

    template_key = data.pop("template", None)
    if template_key:
        template = next((t for t in TEMPLATES if t["key"] == template_key), None)
        if template is None:
            raise ValidationError("Unknown scenario template.")

        data = {k: v for k, v in template.items() if k != "key"} | {
            k: v for k, v in data.items() if v not in (None, "", [], {})
        }
        data.setdefault("source", VoiceAgentScenario.Source.TEMPLATE)

    name = str(data.get("name") or "").strip()
    if not name:
        raise ValidationError("name is required.")

    return await VoiceAgentScenario.objects.acreate(
        organisation_id=voice_agent.organisation_id,
        voice_agent=voice_agent,
        name=name[:120],
        persona=str(data.get("persona") or ""),
        goal=str(data.get("goal") or ""),
        opening=str(data.get("opening") or ""),
        expectation=str(data.get("expectation") or ""),
        script=[str(s) for s in data.get("script") or []],
        assertions=clean_assertions(data.get("assertions")),
        critical=bool(data.get("critical")),
        judge_enabled=bool(data.get("judge_enabled")),
        source=data.get("source") or VoiceAgentScenario.Source.MANUAL,
        source_interaction_id=data.get("source_interaction_id"),
        created_by_id=actor_id,
    )


async def update_scenario(
    *, voice_agent: VoiceAgent, scenario_id, data: dict
) -> VoiceAgentScenario:
    """Change the parts of a scenario that were sent."""

    row = await get_scenario(voice_agent=voice_agent, scenario_id=scenario_id)
    for key in ("name", "persona", "goal", "opening", "expectation"):
        if data.get(key) is not None:
            setattr(row, key, str(data[key]))

    if not row.name.strip():
        raise ValidationError("name is required.")
    if data.get("script") is not None:
        row.script = [str(s) for s in data["script"]]
    if data.get("assertions") is not None:
        row.assertions = clean_assertions(data["assertions"])

    for key in ("critical", "judge_enabled"):
        if data.get(key) is not None:
            setattr(row, key, bool(data[key]))

    await row.asave()
    return row


async def delete_scenario(*, voice_agent: VoiceAgent, scenario_id) -> None:
    row = await get_scenario(voice_agent=voice_agent, scenario_id=scenario_id)
    await row.adelete()


def _derive_text(interaction) -> tuple[str, list[str]]:
    """First caller line and a short context, PII-masked (S31 §7)."""

    from apps.interactions.models import InteractionEvent
    from apps.interactions.services.postcall.enrichment import redact_value

    lines: list[str] = []
    for ev in InteractionEvent.objects.filter(interaction=interaction).order_by(
        "occurred_at"
    )[:80]:
        payload = ev.payload if isinstance(ev.payload, dict) else {}
        text = (
            payload.get("text") or payload.get("message") or payload.get("transcript")
        )
        if not text:
            continue

        speaker = str(payload.get("speaker") or payload.get("role") or "")
        lines.append(f"{speaker}: {text}" if speaker else str(text))

    masked = [redact_value(line) for line in lines]
    caller = next(
        (
            line.split(":", 1)[1].strip()
            for line in masked
            if line.lower().startswith(("customer:", "caller:", "user:"))
        ),
        masked[0].split(":", 1)[-1].strip() if masked else "",
    )

    return caller, masked


@atomic_core
def derive_scenario(
    *, voice_agent: VoiceAgent, interaction_id, name: str = "", actor_id=None
) -> VoiceAgentScenario:
    """ "Add to test suite" from a conversation (STUDIO-30/51, INS-34)."""

    from apps.interactions.models import Interaction
    from apps.interactions.services.postcall.enrichment import redact_value

    interaction = Interaction.objects.filter(
        organisation_id=voice_agent.organisation_id, id=interaction_id
    ).first()
    if interaction is None:
        raise NotFoundError("Interaction not found.")

    opening, context = _derive_text(interaction)
    meta = interaction.metadata or {}
    reason = redact_value(str(meta.get("escalation_reason") or ""))
    goal = (
        f"Get the issue resolved without being escalated ({reason})."
        if reason
        else "Get the same issue resolved."
    )

    return VoiceAgentScenario.objects.create(
        organisation_id=voice_agent.organisation_id,
        voice_agent=voice_agent,
        name=(name or f"From conversation {str(interaction.id)[:8]}")[:120],
        persona="A customer replaying a real conversation. Context: "
        + " / ".join(context[:6])[:600],
        goal=goal,
        opening=opening[:600] or "Hello, I need some help.",
        assertions={"outcome": "resolved"},
        source=VoiceAgentScenario.Source.CONVERSATION,
        source_interaction_id=interaction.id,
        created_by_id=actor_id,
    )


# ---------------------------------------------------------------------------
# Allowance and quotes
# ---------------------------------------------------------------------------


def _usage(organisation_id) -> int:
    return (
        WorkspaceUsageCounter.objects.filter(
            organisation_id=organisation_id, month=current_month()
        )
        .values_list("text_runs", flat=True)
        .first()
        or 0
    )


def cost_for(*, mode: str, scenarios: int, used: int) -> dict:
    if mode == SuiteRun.Mode.AUDIO:
        return {
            "free_runs": 0,
            "paid_runs": scenarios,
            "credits": scenarios * audio_rate(),
        }

    free = max(0, min(scenarios, text_allowance() - used))
    paid = scenarios - free

    return {"free_runs": free, "paid_runs": paid, "credits": paid * text_rate()}


@atomic_core
def usage_quote(*, voice_agent: VoiceAgent, mode: str = "text") -> dict:
    from apps.billing.models import OrgCreditWallet

    used = _usage(voice_agent.organisation_id)
    scenarios = VoiceAgentScenario.objects.filter(voice_agent=voice_agent).count()

    balance = (
        OrgCreditWallet.objects.filter(organisation_id=voice_agent.organisation_id)
        .values_list("balance", flat=True)
        .first()
        or 0
    )

    cost = cost_for(mode=mode, scenarios=scenarios, used=used)

    return {
        "month": current_month().isoformat(),
        "text_runs_used": used,
        "text_allowance": text_allowance(),
        "text_runs_remaining": max(0, text_allowance() - used),
        "text_run_credits": text_rate(),
        "audio_run_credits": audio_rate(),
        "scenarios": scenarios,
        "mode": mode,
        "next_run": cost,
        "balance": balance,
        "can_afford": balance >= cost["credits"],
    }


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def _draft_or_live(agent: VoiceAgent) -> VoiceAgentVersion:
    draft = (
        agent.versions.filter(status=VoiceAgentVersion.Status.DRAFT)
        .order_by("-version")
        .first()
    )
    if draft is not None:
        return draft
    if agent.active_version_id:
        return VoiceAgentVersion.objects.get(pk=agent.active_version_id)

    raise ValidationError("Save a draft before running the suite.")


@atomic_core
def start_suite_run(
    *, voice_agent: VoiceAgent, mode: str = "text", actor_id=None, version_id=None
) -> SuiteRun:
    """Start a run of every scenario and hold the credits it may cost.

    The month's usage row is locked, so two runs cannot both use the last free
    ones. Free runs go to the first scenarios, critical ones first, and the rest
    are paid. Without enough credits the whole transaction is undone. Work is
    queued after commit, so workers always find the rows.
    """

    from apps.billing.models import CreditLedgerEntry
    from apps.billing.services.wallet.credits import hold_credits

    if mode not in SuiteRun.Mode.values:
        raise ValidationError("mode must be text or audio.")

    agent = VoiceAgent.objects.select_related("organisation").get(pk=voice_agent.pk)
    version = (
        agent.versions.filter(pk=version_id).first()
        if version_id
        else _draft_or_live(agent)
    )
    if version is None:
        raise NotFoundError("Version not found.")

    scenarios = list(
        VoiceAgentScenario.objects.filter(voice_agent=agent).order_by(
            "-critical", "name"
        )
    )
    if not scenarios:
        raise ValidationError("Add a scenario before running the suite.")

    counter, _ = WorkspaceUsageCounter.objects.get_or_create(
        organisation_id=agent.organisation_id, month=current_month()
    )
    counter = WorkspaceUsageCounter.objects.select_for_update().get(pk=counter.pk)
    cost = cost_for(mode=mode, scenarios=len(scenarios), used=counter.text_runs)
    run = SuiteRun.objects.create(
        organisation_id=agent.organisation_id,
        voice_agent=agent,
        voice_agent_version=version,
        config_hash=config_hash(version.config),
        suite_hash=suite_hash(version.config, scenarios),
        mode=mode,
        total=len(scenarios),
        credits_charged=cost["credits"],
        allowance_used=cost["free_runs"],
        created_by_id=actor_id,
    )

    if cost["credits"]:
        try:
            hold = hold_credits.sync(
                organisation=agent.organisation,
                amount=cost["credits"],
                idempotency_key=f"suite-run:{run.id}",
                ref_type="suite_run",
                ref_id=str(run.id),
                reason=CreditLedgerEntry.Reason.CLOUD_SIM_HOLD,
                metadata={"mode": mode, "paid_runs": cost["paid_runs"]},
            )
        except InsufficientCreditsError as exc:
            logger.info(
                "suite.allowance_exhausted",
                extra={"organisation_id": str(agent.organisation_id)},
            )
            transaction.set_rollback(True)

            raise SuiteAllowanceError(
                (
                    f"This run costs {cost['credits']} credits and the workspace "
                    "has used its included runs this month. Top up credits in "
                    "Settings → Billing to run the suite."
                ),
                required=cost["credits"],
                balance=exc.context.get("balance", 0),
                text_runs_used=counter.text_runs,
                text_allowance=text_allowance(),
            ) from exc

        run.hold_ledger_id = hold.id
        run.save(update_fields=["hold_ledger_id", "updated_at"])

    if mode == SuiteRun.Mode.TEXT:
        WorkspaceUsageCounter.objects.filter(pk=counter.pk).update(
            text_runs=F("text_runs") + len(scenarios)
        )

    per_run = audio_rate() if mode == SuiteRun.Mode.AUDIO else text_rate()
    paid_left = cost["paid_runs"]
    results = []
    for row in scenarios:
        # Paid runs are charged to the last scenarios, after the free ones.
        paid = paid_left > 0 and len(results) >= cost["free_runs"]
        if paid:
            paid_left -= 1

        results.append(
            ScenarioResult(
                run=run,
                scenario=row,
                scenario_snapshot=scenario_snapshot(row),
                critical=row.critical,
                cost_credits=per_run if paid else 0,
                charged_from="credits" if paid else "allowance",
            )
        )

    ScenarioResult.objects.bulk_create(results)
    ids = [str(r.id) for r in results]
    transaction.on_commit(lambda: _enqueue(ids))

    return run


def _enqueue(result_ids: list[str]) -> None:
    from workers.suite_tasks import run_suite_scenario

    for result_id in result_ids:
        run_suite_scenario.delay(result_id)


async def execute_scenario(result_id) -> None:
    """Worker body: simulate, score, judge, store, then maybe finalise."""

    from apps.voice_agents.services.sessions.call_clock import local_now, with_clock
    from apps.voice_agents.services.sessions.call_variables import apply_test_person
    from apps.voice_agents.services.testing import suite_engine
    from apps.voice_agents.services.testing.text_tools import answer_as, load_toolbox

    claimed = await _claim(result_id)
    if claimed is None:
        return

    result, run, config = claimed
    scenario = result.scenario_snapshot
    started = time.monotonic()
    status = ScenarioResult.Status.ERROR
    passed: bool | None = None
    assertions: list[dict] = []
    verdict: dict = {}
    transcript: list[dict] = []
    error = ""

    try:
        if run.mode == SuiteRun.Mode.AUDIO:
            raise ValidationError(
                "Audio test runs are not set up for this workspace yet."
            )

        now = await local_now(organisation_id=run.organisation_id)
        config = with_clock(apply_test_person(config), now)
        toolbox = await load_toolbox(organisation_id=run.organisation_id, config=config)
        config = await answer_as(toolbox, "")

        async with ai_job("agent_tests", organisation_id=run.organisation_id):
            sim = await suite_engine.simulate(
                config=config,
                scenario=scenario,
                integration_specs=toolbox.integration_specs,
                organisation_id=run.organisation_id,
                verified_only=toolbox.verified_only,
                identity_method=toolbox.identity_method,
            )

        transcript = sim.transcript
        assertions = suite_engine.score(scenario=scenario, sim=sim)
        passed = all(row["passed"] for row in assertions)

        if scenario.get("judge_enabled"):
            async with ai_job("agent_tests", organisation_id=run.organisation_id):
                verdict = await suite_engine.judge(
                    config=config, scenario=scenario, sim=sim
                )
            if verdict.get("passed") is not True:
                passed = False

        status = (
            ScenarioResult.Status.PASSED if passed else ScenarioResult.Status.FAILED
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Suite scenario failed to run")
        error = exc.message if isinstance(exc, KoraError) else "The run failed."
        passed = False

    await _store(
        result_id=result.id,
        run_id=run.id,
        status=status,
        passed=bool(passed),
        assertions=assertions,
        verdict=verdict,
        transcript=transcript,
        error=error,
        duration_ms=int((time.monotonic() - started) * 1000),
    )

    await publish_run_frame(run.id)


@atomic_core
def _claim(result_id):
    result = (
        ScenarioResult.objects.select_for_update()
        .select_related("run", "run__voice_agent_version")
        .filter(pk=result_id)
        .first()
    )
    if result is None or result.status != ScenarioResult.Status.PENDING:
        return None

    result.status = ScenarioResult.Status.RUNNING
    result.save(update_fields=["status", "updated_at"])
    run = result.run
    if run.status == SuiteRun.Status.QUEUED:
        SuiteRun.objects.filter(pk=run.pk).update(
            status=SuiteRun.Status.RUNNING, started_at=timezone.now()
        )

    # The version may have been autosaved since: run what the hash names.
    config = dict(run.voice_agent_version.config or {})
    return result, run, config


@atomic_core
def _store(
    *,
    result_id,
    run_id,
    status,
    passed,
    assertions,
    verdict,
    transcript,
    error,
    duration_ms,
):
    from apps.voice_agents.models import ChatTestThread

    run = SuiteRun.objects.select_for_update().get(pk=run_id)
    result = ScenarioResult.objects.select_for_update().get(pk=result_id)
    thread_key = f"suite-{result.id}"

    if transcript:
        ChatTestThread.objects.update_or_create(
            organisation_id=run.organisation_id,
            voice_agent_id=run.voice_agent_id,
            thread_key=thread_key,
            defaults={
                "voice_agent_version_id": run.voice_agent_version_id,
                "messages": transcript,
            },
        )

    result.status = status
    result.passed = passed
    result.assertion_results = assertions
    result.judge = verdict
    result.transcript = transcript
    result.thread_key = thread_key if transcript else ""
    result.error = error
    result.duration_ms = duration_ms
    result.save()

    run.completed += 1

    if passed:
        run.passed += 1
    else:
        run.failed += 1
        if result.critical:
            run.critical_failed += 1

    fields = ["completed", "passed", "failed", "critical_failed", "updated_at"]

    if run.completed >= run.total:
        run.status = SuiteRun.Status.COMPLETED
        run.finished_at = timezone.now()
        fields += ["status", "finished_at"]
        _settle(run)

    run.save(update_fields=fields)


def _settle(run: SuiteRun) -> None:
    from apps.billing.models import CreditLedgerEntry
    from apps.billing.services.wallet.credits import release_hold, settle_hold

    if not run.hold_ledger_id:
        return

    hold = CreditLedgerEntry.objects.filter(pk=run.hold_ledger_id).first()
    if hold is None:
        return

    org = run.organisation
    errored = ScenarioResult.objects.filter(
        run=run, status=ScenarioResult.Status.ERROR
    ).count()
    if errored == run.total:
        # Nothing ran: give the credits back.
        release_hold.sync(
            organisation=org,
            hold=hold,
            idempotency_key=f"suite-run:{run.id}:release",
            reason=CreditLedgerEntry.Reason.CLOUD_SIM_RELEASE,
        )

        run.credits_charged = 0
        run.save(update_fields=["credits_charged", "updated_at"])

        return

    settle_hold.sync(
        organisation=org,
        hold=hold,
        idempotency_key=f"suite-run:{run.id}:settle",
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_SETTLE,
    )


async def publish_run_frame(run_id) -> None:
    from apps.routing.screen_pop import publish_workspace_frame

    run = await SuiteRun.objects.filter(pk=run_id).afirst()
    if run is None:
        return

    await publish_workspace_frame(
        organisation_id=run.organisation_id,
        frame="suite_run.updated",
        payload={
            "suite_run_id": str(run.id),
            "voice_agent_id": str(run.voice_agent_id),
            "status": run.status,
            "completed": run.completed,
            "total": run.total,
        },
    )


async def get_run(*, organisation_id, run_id) -> SuiteRun:
    run = await (
        SuiteRun.objects.filter(organisation_id=organisation_id, pk=run_id)
        .select_related("voice_agent_version")
        .afirst()
    )
    if run is None:
        raise NotFoundError("Suite run not found.")

    return run


async def run_detail(run: SuiteRun) -> dict:
    """A run with each result next to the live version's result for that scenario.

    That comparison is what shows whether a failure is new.
    """

    results = [
        r async for r in ScenarioResult.objects.filter(run=run).order_by("created_at")
    ]
    # Outcome diff against the live version's last completed run (STUDIO-31).
    agent = await VoiceAgent.objects.aget(pk=run.voice_agent_id)
    baseline: dict[str, bool | None] = {}
    live_run = None

    if agent.active_version_id:
        live = await VoiceAgentVersion.objects.aget(pk=agent.active_version_id)
        scenarios = [
            row async for row in VoiceAgentScenario.objects.filter(voice_agent=agent)
        ]
        live_run = await (
            SuiteRun.objects.filter(
                voice_agent=agent,
                suite_hash=suite_hash(live.config, scenarios),
                status=SuiteRun.Status.COMPLETED,
            )
            .exclude(pk=run.pk)
            .order_by("-created_at")
            .afirst()
        )

        if live_run is not None:
            async for row in ScenarioResult.objects.filter(run=live_run):
                if row.scenario_id:
                    baseline[str(row.scenario_id)] = row.passed

    return {
        "id": run.id,
        "voice_agent_id": run.voice_agent_id,
        "version": run.voice_agent_version.version,
        "config_hash": run.config_hash,
        "mode": run.mode,
        "status": run.status,
        "total": run.total,
        "completed": run.completed,
        "passed": run.passed,
        "failed": run.failed,
        "critical_failed": run.critical_failed,
        "credits_charged": run.credits_charged,
        "allowance_used": run.allowance_used,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
        "baseline_version": (
            live_run.voice_agent_version_id if live_run is not None else None
        ),
        "results": [
            {
                "id": r.id,
                "scenario_id": r.scenario_id,
                "name": r.scenario_snapshot.get("name"),
                "critical": r.critical,
                "status": r.status,
                "passed": r.passed,
                "assertions": r.assertion_results,
                "judge": r.judge or None,
                "transcript": r.transcript,
                "cost_credits": r.cost_credits,
                "charged_from": r.charged_from,
                "duration_ms": r.duration_ms,
                "error": r.error,
                "live_passed": baseline.get(str(r.scenario_id)),
            }
            for r in results
        ],
    }


# ---------------------------------------------------------------------------
# Publish gate (STUDIO-33)
# ---------------------------------------------------------------------------


def requires_all_pass(organisation) -> bool:
    return bool((organisation.metadata or {}).get("publish_requires_all_pass"))


@atomic_core
def evaluate_gate(
    *, voice_agent: VoiceAgent, version: VoiceAgentVersion, acknowledgement: str = ""
) -> dict:
    """Whether this version may be published, given its test results.

    With no scenarios it always may. Otherwise a finished run of this exact version
    and scenarios is needed. If the workspace cannot pay for one, an earlier run of
    this version where everything passed is accepted.

    A critical failure always blocks. Other failures block when the workspace
    requires every scenario to pass, and otherwise need a typed confirmation.
    """

    agent = VoiceAgent.objects.select_related("organisation").get(pk=voice_agent.pk)
    scenario_rows = list(VoiceAgentScenario.objects.filter(voice_agent=agent))
    scenarios = len(scenario_rows)
    reasons: list[dict] = []

    base = {
        "scenarios": scenarios,
        "requires_all_pass": requires_all_pass(agent.organisation),
        "acknowledgement_word": ACKNOWLEDGEMENT_WORD,
    }

    if scenarios == 0:
        return base | {
            "allowed": True,
            "run": None,
            "accepted_via": "no_suite",
            "needs_acknowledgement": False,
            "reasons": [],
            "warnings": [
                {
                    "code": "no_suite",
                    "message": "This agent has no test scenarios yet.",
                }
            ],
        }

    # A run counts only for this config and these scenarios: editing a
    # scenario after the run means its verdict no longer applies.
    h = suite_hash(version.config, scenario_rows)
    completed = SuiteRun.objects.filter(
        voice_agent=agent, status=SuiteRun.Status.COMPLETED
    ).order_by("-created_at")
    run = completed.filter(suite_hash=h).first()
    accepted_via = "current_run"

    if run is None:
        used = _usage(agent.organisation_id)

        from apps.billing.models import OrgCreditWallet

        balance = (
            OrgCreditWallet.objects.filter(organisation_id=agent.organisation_id)
            .values_list("balance", flat=True)
            .first()
            or 0
        )

        cost = cost_for(mode="text", scenarios=scenarios, used=used)
        fallback = completed.filter(voice_agent_version=version, failed=0).first()
        if cost["credits"] > balance and fallback is not None:
            # STUDIO-33a: out of allowance and credits → last passing run on
            # the same draft is accepted.
            run = fallback
            accepted_via = "last_passing_run"
        else:
            message = "Run the test suite on this draft before publishing."

            if cost["credits"] > balance:
                message += (
                    f" The next run costs {cost['credits']} credits; top up in "
                    "Settings → Billing."
                )

            reasons.append({"code": "no_run", "message": message})

    needs_ack = False

    if run is not None:
        if run.critical_failed:
            reasons.append(
                {
                    "code": "critical_failed",
                    "message": (
                        f"{run.critical_failed} critical scenario"
                        f"{'s' if run.critical_failed != 1 else ''} failed."
                    ),
                }
            )
        elif run.failed:
            if base["requires_all_pass"]:
                reasons.append(
                    {
                        "code": "failures_blocking",
                        "message": (
                            f"{run.failed} scenario(s) failed and this workspace "
                            "requires every scenario to pass."
                        ),
                    }
                )
            else:
                needs_ack = True
                if acknowledgement.strip().upper() != ACKNOWLEDGEMENT_WORD:
                    reasons.append(
                        {
                            "code": "acknowledgement_required",
                            "message": (
                                f"{run.failed} scenario(s) failed. Type "
                                f"{ACKNOWLEDGEMENT_WORD} to publish anyway."
                            ),
                        }
                    )

    return base | {
        "allowed": not reasons,
        "accepted_via": accepted_via if run is not None else None,
        "needs_acknowledgement": needs_ack,
        "run": (
            {
                "id": str(run.id),
                "passed": run.passed,
                "failed": run.failed,
                "total": run.total,
                "critical_failed": run.critical_failed,
                "version": run.voice_agent_version.version,
            }
            if run is not None
            else None
        ),
        "reasons": reasons,
        "warnings": [],
    }


async def enforce_gate(
    *, voice_agent: VoiceAgent, version: VoiceAgentVersion, acknowledgement: str = ""
) -> dict:
    gate = await evaluate_gate(
        voice_agent=voice_agent, version=version, acknowledgement=acknowledgement
    )
    if not gate["allowed"]:
        raise PublishGateError(
            gate["reasons"][0]["message"], reasons=gate["reasons"], gate=gate
        )

    return gate
