"""Mapping helpers shared by the pipeline, room, and agent builders."""

from livekit.agents import BuiltinAudioClip

from voice_worker.call.silence import silence_settings
from voice_worker.config.provider_catalog import (
    DEFAULT_LANGUAGE,
    ambient_clip_name,
    normalize_ambient_id,
)
from voice_worker.config.schemas import AgentConfig


def scale_to_range(value: int, high: float, low: float) -> float:
    """Map a 0-10 UI integer to a float between ``low`` (at 10) and ``high`` (at 0)."""

    clamped = max(0, min(10, value))
    return high + (low - high) * (clamped / 10)


def resolve_language(config: AgentConfig) -> str:
    return config.language or DEFAULT_LANGUAGE


def resolve_ambient_sound(config: AgentConfig) -> BuiltinAudioClip | None:
    """Map catalog ambient id → LiveKit ``BuiltinAudioClip`` (unknown → None)."""

    speech = config.speech_config
    if not speech or not speech.ambient_sound:
        return None

    ambient_id = normalize_ambient_id(speech.ambient_sound)
    clip_name = ambient_clip_name(ambient_id)
    if not clip_name:
        return None

    return getattr(BuiltinAudioClip, clip_name, None)


def max_call_seconds(config: AgentConfig) -> int:
    return config.max_call_seconds or 600


def resolve_user_away_timeout(config: AgentConfig) -> float | None:
    """Silence before LiveKit marks the caller away; ``None`` turns it off."""

    interval, limit = silence_settings(config)
    return interval if interval is not None else limit
