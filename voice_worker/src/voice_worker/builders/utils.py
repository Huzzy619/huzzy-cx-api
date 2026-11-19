"""Mapping helpers shared by the pipeline, room, and agent builders."""

from voice_worker.schemas import AgentConfig


def scale_to_range(value: int, high: float, low: float) -> float:
    """Map a 0-10 UI integer to a float between ``low`` (at 10) and ``high`` (at 0)."""
    clamped = max(0, min(10, value))
    return high + (low - high) * (clamped / 10)


def resolve_language(config: AgentConfig) -> str:
    return config.language or "en-NG"


def resolve_ambient_sound(config: AgentConfig) -> str | None:
    speech = config.speech_config
    if speech and speech.ambient_sound:
        return speech.ambient_sound
    return None


def max_call_seconds(config: AgentConfig) -> int:
    return config.max_call_seconds or 600


def resolve_user_away_timeout(config: AgentConfig) -> float | None:
    """Resolve ``AgentSession.user_away_timeout``.

    ``call.end_call_after_silence`` wins when set; otherwise
    ``speech.silence_reminder_interval`` is used.
    """
    call = config.call_config
    if call is not None and call.end_call_after_silence is not None:
        return float(call.end_call_after_silence)
    speech = config.speech_config
    if speech is not None:
        return float(speech.silence_reminder_interval)
    return None
