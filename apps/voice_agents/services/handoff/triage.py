"""Record a Jev route decision against the live voice session."""

from typing import Any

from django.utils import timezone

from apps.ai_core.decisions import decide_choice, decide_escalation
from apps.common.db import atomic_core
from apps.voice_agents.models import VoiceSession


def _escalation_from_session(session: VoiceSession) -> tuple[bool, dict[str, Any]]:
    config = getattr(session.voice_agent_version, "config", None) or {}
    if not isinstance(config, dict):
        return False, {}

    escalation = config.get("escalation_config")
    if not isinstance(escalation, dict):
        return False, {}

    enabled = bool(escalation.get("enable_escalation", False))
    conditions = escalation.get("trigger_conditions")
    triggers = conditions if isinstance(conditions, dict) else {}

    return enabled, triggers


async def triage_voice_turn(
    *,
    session: VoiceSession,
    transcript: str,
    history: str = "",
) -> dict:
    enable_escalation, triggers = _escalation_from_session(session)
    if enable_escalation:
        decision = await decide_escalation(
            transcript=transcript,
            history=history,
            enable_escalation=True,
            trigger_conditions=triggers or None,
        )
    else:
        # S05 default: still triage explicit ask-for-human without full trigger set.
        decision = await decide_choice(transcript=transcript, history=history)

    await _append_trace(session_id=session.pk, trace_entry=decision.trace)

    return {
        "route": decision.route,
        "confidence": decision.confidence,
        "source": decision.source,
        "signals": decision.signals,
    }


@atomic_core
def record_handoff_outcome(*, session_id, status: str) -> None:
    """Note on the latest check whether its handoff found a person."""

    locked = VoiceSession.objects.select_for_update().get(pk=session_id)
    trace = list(locked.decision_trace or [])
    if not trace or trace[-1].get("route") != "handoff":
        return

    trace[-1] = {**trace[-1], "outcome": status}
    locked.decision_trace = trace
    locked.save(update_fields=["decision_trace", "updated_at"])


@atomic_core
def _append_trace(*, session_id, trace_entry: dict) -> None:
    locked = VoiceSession.objects.select_for_update().get(pk=session_id)
    trace = list(locked.decision_trace or [])
    # The decision itself has no time; the timeline needs one to place it.
    trace.append({**trace_entry, "at": timezone.now().isoformat()})
    locked.decision_trace = trace
    locked.save(update_fields=["decision_trace", "updated_at"])
