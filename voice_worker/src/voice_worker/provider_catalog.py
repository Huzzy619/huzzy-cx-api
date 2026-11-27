"""Curated provider / model / voice / ambient catalog for voice agents.

Canonical ids are mode-agnostic (``provider`` + ``model``). Optional
``inference_id`` is used only when the worker runs with
``VOICE_PIPELINE_MODE=inference``.

Keep in sync with ``apps.voice_agents.provider_catalog``.
"""

from __future__ import annotations

from typing import Any, Literal

DEFAULT_LLM_PROVIDER = "openai"
DEFAULT_LLM_MODEL = "gpt-4o-mini"
DEFAULT_STT_PROVIDER = "deepgram"
DEFAULT_STT_MODEL = "nova-3"
DEFAULT_TTS_PROVIDER = "cartesia"
DEFAULT_TTS_MODEL = "sonic-3"
DEFAULT_TTS_VOICE = "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"

LlmProvider = Literal["openai", "anthropic", "custom_openai"]
SttProvider = Literal["deepgram", "openai", "custom_openai"]
TtsProvider = Literal["cartesia", "elevenlabs", "openai", "custom_openai"]

PROVIDER_CATALOG: dict[str, Any] = {
    "llm": {
        "openai": {
            "label": "OpenAI",
            "default": DEFAULT_LLM_MODEL,
            "models": [
                {
                    "id": "gpt-4o-mini",
                    "label": "GPT-4o mini",
                    "inference_id": "openai/gpt-4o-mini",
                },
                {"id": "gpt-4o", "label": "GPT-4o", "inference_id": "openai/gpt-4o"},
                {
                    "id": "gpt-4.1-mini",
                    "label": "GPT-4.1 mini",
                    "inference_id": "openai/gpt-4.1-mini",
                },
                {"id": "gpt-4.1", "label": "GPT-4.1", "inference_id": "openai/gpt-4.1"},
            ],
        },
        "anthropic": {
            "label": "Anthropic",
            "default": "claude-sonnet-4-6",
            "models": [
                {
                    "id": "claude-sonnet-4-6",
                    "label": "Claude Sonnet 4.6",
                    "inference_id": "anthropic/claude-sonnet-4-6",
                },
                {
                    "id": "claude-haiku-4-5",
                    "label": "Claude Haiku 4.5",
                    "inference_id": "anthropic/claude-haiku-4-5",
                },
            ],
        },
        "custom_openai": {
            "label": "Custom OpenAI-compatible",
            "requires_endpoint": True,
            "default": None,
            "models": [],
        },
    },
    "stt": {
        "deepgram": {
            "label": "Deepgram",
            "default": DEFAULT_STT_MODEL,
            "models": [
                {"id": "nova-3", "label": "Nova 3", "inference_id": "deepgram/nova-3"},
                {"id": "nova-2", "label": "Nova 2", "inference_id": "deepgram/nova-2"},
            ],
        },
        "openai": {
            "label": "OpenAI",
            "default": "gpt-4o-transcribe",
            "models": [
                {
                    "id": "gpt-4o-transcribe",
                    "label": "GPT-4o Transcribe",
                    "inference_id": "openai/gpt-4o-transcribe",
                },
                {
                    "id": "gpt-4o-mini-transcribe",
                    "label": "GPT-4o mini Transcribe",
                    "inference_id": "openai/gpt-4o-mini-transcribe",
                },
            ],
        },
        "custom_openai": {
            "label": "Custom OpenAI-compatible",
            "requires_endpoint": True,
            "default": None,
            "models": [],
        },
    },
    "tts": {
        "cartesia": {
            "label": "Cartesia",
            "default_model": DEFAULT_TTS_MODEL,
            "default_voice": DEFAULT_TTS_VOICE,
            "models": [
                {
                    "id": "sonic-3",
                    "label": "Sonic 3",
                    "inference_id": "cartesia/sonic-3",
                },
                {
                    "id": "sonic-2",
                    "label": "Sonic 2",
                    "inference_id": "cartesia/sonic-2",
                },
            ],
            "voices": [
                {
                    "id": DEFAULT_TTS_VOICE,
                    "label": "Default (Cartesia)",
                },
            ],
        },
        "elevenlabs": {
            "label": "ElevenLabs",
            "default_model": "eleven_turbo_v2_5",
            "default_voice": "21m00Tcm4TlvDq8ikWAM",
            "models": [
                {
                    "id": "eleven_turbo_v2_5",
                    "label": "Turbo v2.5",
                    "inference_id": None,
                },
                {
                    "id": "eleven_multilingual_v2",
                    "label": "Multilingual v2",
                    "inference_id": None,
                },
            ],
            "voices": [
                {"id": "21m00Tcm4TlvDq8ikWAM", "label": "Rachel"},
            ],
        },
        "openai": {
            "label": "OpenAI",
            "default_model": "gpt-4o-mini-tts",
            "default_voice": "alloy",
            "models": [
                {
                    "id": "gpt-4o-mini-tts",
                    "label": "GPT-4o mini TTS",
                    "inference_id": "openai/gpt-4o-mini-tts",
                },
                {
                    "id": "gpt-4o-tts",
                    "label": "GPT-4o TTS",
                    "inference_id": "openai/gpt-4o-tts",
                },
            ],
            "voices": [
                {"id": "alloy", "label": "Alloy"},
                {"id": "ash", "label": "Ash"},
                {"id": "coral", "label": "Coral"},
                {"id": "echo", "label": "Echo"},
                {"id": "sage", "label": "Sage"},
                {"id": "shimmer", "label": "Shimmer"},
            ],
        },
        "custom_openai": {
            "label": "Custom OpenAI-compatible",
            "requires_endpoint": True,
            "default_model": None,
            "default_voice": None,
            "models": [],
            "voices": [],
        },
    },
    # Clip names must match livekit.agents.BuiltinAudioClip members.
    "ambient": [
        {"id": "office", "label": "Office", "clip": "OFFICE_AMBIENCE"},
        {"id": "city", "label": "City", "clip": "CITY_AMBIENCE"},
        {"id": "crowd", "label": "Crowded room", "clip": "CROWDED_ROOM"},
        {"id": "forest", "label": "Forest", "clip": "FOREST_AMBIENCE"},
        {"id": "hold", "label": "Hold music", "clip": "HOLD_MUSIC"},
        {
            "id": "keyboard_typing",
            "label": "Keyboard typing",
            "clip": "KEYBOARD_TYPING",
        },
        {
            "id": "keyboard_typing2",
            "label": "Keyboard typing 2",
            "clip": "KEYBOARD_TYPING2",
        },
    ],
}

# Legacy / alternate ambient ids → catalog ids.
AMBIENT_ALIASES: dict[str, str] = {}

AMBIENT_IDS: frozenset[str] = frozenset(
    row["id"] for row in PROVIDER_CATALOG["ambient"]
)


def public_catalog(
    *, custom_endpoints: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    """Catalog payload for the Designer (no secrets)."""
    return {
        "defaults": {
            "llm": {"provider": DEFAULT_LLM_PROVIDER, "model": DEFAULT_LLM_MODEL},
            "stt": {"provider": DEFAULT_STT_PROVIDER, "model": DEFAULT_STT_MODEL},
            "tts": {
                "provider": DEFAULT_TTS_PROVIDER,
                "model": DEFAULT_TTS_MODEL,
                "voice": DEFAULT_TTS_VOICE,
            },
        },
        "llm": PROVIDER_CATALOG["llm"],
        "stt": PROVIDER_CATALOG["stt"],
        "tts": PROVIDER_CATALOG["tts"],
        "ambient": PROVIDER_CATALOG["ambient"],
        "custom_endpoints": custom_endpoints or [],
    }


def _model_ids(layer: str, provider: str) -> set[str]:
    entry = PROVIDER_CATALOG.get(layer, {}).get(provider) or {}
    return {m["id"] for m in entry.get("models") or []}


def _voice_ids(provider: str) -> set[str]:
    entry = PROVIDER_CATALOG["tts"].get(provider) or {}
    return {v["id"] for v in entry.get("voices") or []}


def provider_default_model(layer: str, provider: str) -> str | None:
    entry = PROVIDER_CATALOG.get(layer, {}).get(provider) or {}
    if layer == "tts":
        return entry.get("default_model")
    return entry.get("default")


def provider_default_voice(provider: str) -> str | None:
    entry = PROVIDER_CATALOG["tts"].get(provider) or {}
    return entry.get("default_voice")


def inference_id_for(layer: str, provider: str, model: str) -> str | None:
    entry = PROVIDER_CATALOG.get(layer, {}).get(provider) or {}
    for row in entry.get("models") or []:
        if row["id"] == model:
            return row.get("inference_id")
    return None


def normalize_ambient_id(value: str | None) -> str | None:
    if not value:
        return None
    mapped = AMBIENT_ALIASES.get(value, value)
    return mapped if mapped in AMBIENT_IDS else None


def ambient_clip_name(ambient_id: str | None) -> str | None:
    """Return BuiltinAudioClip attribute name (e.g. OFFICE_AMBIENCE)."""
    normalized = normalize_ambient_id(ambient_id)
    if not normalized:
        return None
    for row in PROVIDER_CATALOG["ambient"]:
        if row["id"] == normalized:
            return row["clip"]
    return None


def parse_legacy_model_string(value: str | None) -> tuple[str | None, str | None]:
    """Split Inference-style ``provider/model`` or bare model ids."""
    if not value:
        return None, None
    text = value.strip()
    if not text:
        return None, None
    # Strip language suffix used by Inference STT (e.g. deepgram/nova-3:en).
    if ":" in text and "/" in text:
        text = text.split(":", 1)[0]
    if "/" in text:
        provider, model = text.split("/", 1)
        return provider.lower() or None, model or None
    return None, text


def validate_pipeline_selection(
    *,
    layer: Literal["llm", "stt", "tts"],
    provider: str | None,
    model: str | None,
    voice: str | None = None,
    custom_endpoint_id: str | None = None,
    known_custom_endpoint_ids: set[str] | None = None,
) -> list[str]:
    """Return validation error messages (empty if ok)."""
    errors: list[str] = []
    if (
        provider is None
        and model is None
        and voice is None
        and custom_endpoint_id is None
    ):
        return errors
    if provider is None:
        errors.append(f"pipeline.{layer}: provider is required when any field is set")
        return errors
    providers = PROVIDER_CATALOG.get(layer) or {}
    if provider not in providers:
        errors.append(f"pipeline.{layer}: unsupported provider {provider!r}")
        return errors
    entry = providers[provider]
    if entry.get("requires_endpoint"):
        if not custom_endpoint_id:
            errors.append(
                f"pipeline.{layer}: custom_endpoint_id is required "
                f"for provider {provider!r}"
            )
        elif (
            known_custom_endpoint_ids is not None
            and custom_endpoint_id not in known_custom_endpoint_ids
        ):
            errors.append(
                f"pipeline.{layer}: unknown custom_endpoint_id {custom_endpoint_id!r}"
            )
        return errors
    if model is not None and model not in _model_ids(layer, provider):
        errors.append(
            f"pipeline.{layer}: unknown model {model!r} for provider {provider!r}"
        )
    if layer == "tts" and voice is not None:
        allowed = _voice_ids(provider)
        if allowed and voice not in allowed:
            # Allow unknown voices for providers that support custom voice UUIDs
            # (Cartesia / ElevenLabs) — curated list is non-exhaustive.
            if provider not in {"cartesia", "elevenlabs"}:
                errors.append(
                    f"pipeline.tts: unknown voice {voice!r} for provider {provider!r}"
                )
    return errors
