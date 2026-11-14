"""Record a Jev route decision against the live voice session."""

from __future__ import annotations

from apps.ai_core.decisions import decide_choice
from apps.common.db import atomic_core
from apps.voice_agents.models import VoiceSession


async def triage_voice_turn(
    *,
    session: VoiceSession,
    transcript: str,
    history: str = "",
) -> dict:
    decision = await decide_choice(transcript=transcript, history=history)
    await _append_trace(session_id=session.pk, trace_entry=decision.trace)
    return {
        "route": decision.route,
        "confidence": decision.confidence,
        "source": decision.source,
    }


@atomic_core
def _append_trace(*, session_id, trace_entry: dict) -> None:
    locked = VoiceSession.objects.select_for_update().get(pk=session_id)
    trace = list(locked.decision_trace or [])
    trace.append(trace_entry)
    locked.decision_trace = trace
    locked.save(update_fields=["decision_trace", "updated_at"])
