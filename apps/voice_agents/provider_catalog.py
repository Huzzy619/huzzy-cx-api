"""Curated provider / model / voice / ambient catalog for voice agents.

Canonical ids are mode-agnostic (``provider`` + ``model``). Optional
``inference_id`` is used only when the worker runs with
``VOICE_PIPELINE_MODE=inference``.

Keep in sync with ``voice_worker.config.provider_catalog``.
"""

from __future__ import annotations

from typing import Any, Literal

DEFAULT_LLM_PROVIDER = "openai"
DEFAULT_LLM_MODEL = "gpt-6-sol"
DEFAULT_STT_PROVIDER = "deepgram"
DEFAULT_STT_MODEL = "nova-3"
DEFAULT_TTS_PROVIDER = "cartesia"
DEFAULT_TTS_MODEL = "sonic-3.6"
DEFAULT_TTS_VOICE = "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"

# Default spoken language. A code every default model accepts as-is.
DEFAULT_LANGUAGE = "en"
# Default caller locale. Prompt-only: never sent to a speech provider.
DEFAULT_LOCALE = "en-NG"

# Language codes exactly as each provider spells them, from the LiveKit docs
# for the plugin or model (https://docs.livekit.io/agents/models/). The worker
# passes the agent's language through untouched, so a code missing here is a
# code the provider rejects: Deepgram answers it with HTTP 400, for example.
DEEPGRAM_NOVA_3_LANGUAGES: tuple[str, ...] = (
    "ar", "ar-AE", "ar-SA", "ar-QA", "ar-KW", "ar-SY", "ar-LB", "ar-PS", "ar-JO",
    "ar-EG", "ar-SD", "ar-TD", "ar-MA", "ar-DZ", "ar-TN", "ar-IQ", "ar-IR", "be",
    "bn", "bs", "bg", "ca", "hr", "cs", "da", "da-DK", "nl", "nl-BE", "en",
    "en-US", "en-AU", "en-GB", "en-IN", "en-NZ", "et", "fi", "fr", "fr-CA", "de",
    "de-CH", "el", "he", "hi", "hu", "id", "it", "ja", "kn", "ko", "ko-KR", "lv",
    "lt", "mk", "ms", "mr", "no", "fa", "pl", "pt", "pt-BR", "pt-PT", "ro", "ru",
    "sr", "sk", "sl", "es", "es-419", "sv", "sv-SE", "tl", "ta", "te", "tr", "uk",
    "ur", "vi", "zh", "zh-CN", "zh-Hans", "zh-TW", "zh-Hant", "zh-HK", "multi",
)  # fmt: skip
DEEPGRAM_NOVA_2_LANGUAGES: tuple[str, ...] = (
    "multi", "bg", "ca", "zh", "zh-CN", "zh-Hans", "zh-TW", "zh-Hant", "zh-HK",
    "cs", "da", "da-DK", "nl", "nl-BE", "en", "en-US", "en-AU", "en-GB", "en-NZ",
    "en-IN", "et", "fi", "fr", "fr-CA", "de", "de-CH", "el", "hi", "hu", "id",
    "it", "ja", "ko", "ko-KR", "lv", "lt", "ms", "no", "pl", "pt", "pt-BR",
    "pt-PT", "ro", "ru", "sk", "es", "es-419", "sv", "sv-SE", "th", "th-TH", "tr",
    "uk", "vi",
)  # fmt: skip
# OpenAI speech models take ISO 639-1 codes from the Whisper language list.
OPENAI_SPEECH_LANGUAGES: tuple[str, ...] = (
    "af", "ar", "az", "be", "bg", "bs", "ca", "cs", "cy", "da", "de", "el", "en",
    "es", "et", "fa", "fi", "fr", "gl", "he", "hi", "hr", "hu", "hy", "id", "is",
    "it", "ja", "kk", "kn", "ko", "lt", "lv", "mi", "mk", "mr", "ms", "ne", "nl",
    "no", "pl", "pt", "ro", "ru", "sk", "sl", "sr", "sv", "sw", "ta", "th", "tl",
    "tr", "uk", "ur", "vi", "zh",
)  # fmt: skip
# GPT-Live Transcribe streams; it adds a few codes and multilingual mode.
OPENAI_LIVE_TRANSCRIBE_LANGUAGES: tuple[str, ...] = (
    *OPENAI_SPEECH_LANGUAGES,
    "iw", "zh-cn", "zh-tw", "zh-hk", "yue", "cmn", "fil", "multi",
)  # fmt: skip
CARTESIA_SONIC_3_LANGUAGES: tuple[str, ...] = (
    "en", "de", "es", "fr", "ja", "pt", "zh", "hi", "ko", "it", "nl", "pl", "ru",
    "sv", "tr", "tl", "bg", "ro", "ar", "cs", "el", "fi", "hr", "ms", "sk", "da",
    "ta", "uk", "hu", "no", "vi", "bn", "th", "he", "ka", "id", "te", "gu", "kn",
    "ml", "mr", "pa",
)  # fmt: skip
CARTESIA_SONIC_3_6_LANGUAGES: tuple[str, ...] = (
    *CARTESIA_SONIC_3_LANGUAGES,
    "or",
    "ur",
)
# Flash v2.5 and Turbo v2.5 share one language list.
ELEVENLABS_V2_5_LANGUAGES: tuple[str, ...] = (
    "en", "ja", "zh", "de", "hi", "fr", "ko", "pt", "it", "es", "id", "nl", "tr",
    "fil", "pl", "sv", "bg", "ro", "ar", "cs", "el", "fi", "hr", "ms", "sk", "da",
    "ta", "uk", "ru", "hu", "no", "vi",
)  # fmt: skip
ELEVENLABS_MULTILINGUAL_V2_LANGUAGES: tuple[str, ...] = (
    "en", "ja", "zh", "de", "hi", "fr", "ko", "pt", "it", "es", "id", "nl", "tr",
    "fil", "pl", "sv", "bg", "ro", "ar", "cs", "el", "fi", "hr", "ms", "sk", "da",
    "ta", "uk", "ru",
)  # fmt: skip

# What a model can be asked for beyond its language. A feature a model lacks is
# left out of the request, not sent and rejected:
# - diarization: label speakers (STT).
# - language_param: the provider takes the language as a request option. When
#   False the language is only checked, never sent (the model works it out).
# - reasoning: a reasoning LLM. It takes a reasoning effort, not a temperature.
FEATURES = ("diarization", "language_param", "reasoning")

LlmProvider = Literal["openai", "anthropic", "custom_openai"]
SttProvider = Literal["deepgram", "openai", "custom_openai"]
TtsProvider = Literal["cartesia", "elevenlabs", "openai", "custom_openai"]

# Only models that work today. A model leaves this list when its provider
# retires it, and a data migration moves stored agents off it. Each provider
# also offers one ``budget`` model: cheaper, if less capable, for testing and
# cost-sensitive agents.
PROVIDER_CATALOG: dict[str, Any] = {
    "llm": {
        "openai": {
            "label": "OpenAI",
            "default": DEFAULT_LLM_MODEL,
            "models": [
                {
                    "id": "gpt-6-sol",
                    "label": "GPT-6 Sol",
                    "inference_id": "openai/gpt-6-sol",
                    "features": {"reasoning": True},
                },
                {
                    "id": "gpt-6.2-sol",
                    "label": "GPT-6.2 Sol",
                    "inference_id": "openai/gpt-6.2-sol",
                    "features": {"reasoning": True},
                },
                {
                    "id": "gpt-6.2-astra",
                    "label": "GPT-6.2 Astra",
                    "inference_id": "openai/gpt-6.2-astra",
                    "features": {"reasoning": True},
                },
                {
                    "id": "gpt-6-luna",
                    "label": "GPT-6 Luna (budget)",
                    "inference_id": "openai/gpt-6-luna",
                    "budget": True,
                    "features": {"reasoning": True},
                },
            ],
        },
        "anthropic": {
            "label": "Anthropic",
            "default": "claude-opus-5-5",
            # Not on LiveKit Inference: plugins mode only.
            "models": [
                {
                    "id": "claude-opus-5-5",
                    "label": "Claude Opus 5.5",
                    "inference_id": None,
                    "features": {"reasoning": True},
                },
                {
                    "id": "claude-sonnet-5-5",
                    "label": "Claude Sonnet 5.5",
                    "inference_id": None,
                    "features": {"reasoning": True},
                },
                {
                    "id": "claude-haiku-5-5",
                    "label": "Claude Haiku 5.5 (budget)",
                    "inference_id": None,
                    "budget": True,
                    "features": {"reasoning": True},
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
                {
                    "id": "nova-3",
                    "label": "Nova 3",
                    "inference_id": "deepgram/nova-3",
                    "languages": list(DEEPGRAM_NOVA_3_LANGUAGES),
                    "features": {"diarization": True, "language_param": True},
                },
                {
                    "id": "nova-2",
                    "label": "Nova 2 (budget)",
                    "inference_id": "deepgram/nova-2",
                    "budget": True,
                    "languages": list(DEEPGRAM_NOVA_2_LANGUAGES),
                    "features": {"diarization": True, "language_param": True},
                },
            ],
        },
        "openai": {
            "label": "OpenAI",
            "default": "gpt-live-transcribe",
            "models": [
                {
                    "id": "gpt-live-transcribe",
                    "label": "GPT-Live Transcribe (streaming)",
                    "inference_id": "openai/gpt-live-transcribe",
                    "languages": list(OPENAI_LIVE_TRANSCRIBE_LANGUAGES),
                    "features": {"diarization": False, "language_param": True},
                },
                {
                    "id": "gpt-4o-transcribe",
                    "label": "GPT-4o Transcribe",
                    "inference_id": None,
                    "languages": list(OPENAI_SPEECH_LANGUAGES),
                    "features": {"diarization": False, "language_param": True},
                },
                {
                    "id": "gpt-4o-mini-transcribe",
                    "label": "GPT-4o mini Transcribe (budget)",
                    "inference_id": None,
                    "languages": list(OPENAI_SPEECH_LANGUAGES),
                    "features": {"diarization": False, "language_param": True},
                    "budget": True,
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
                    "id": "sonic-3.6",
                    "label": "Sonic 3.6",
                    "inference_id": "cartesia/sonic-3.6",
                    "languages": list(CARTESIA_SONIC_3_6_LANGUAGES),
                    "features": {"language_param": True},
                },
                {
                    "id": "sonic-3",
                    "label": "Sonic 3",
                    "inference_id": "cartesia/sonic-3",
                    "languages": list(CARTESIA_SONIC_3_LANGUAGES),
                    "features": {"language_param": True},
                },
            ],
            "voices": [
                {
                    "id": DEFAULT_TTS_VOICE,
                    "label": "Jacqueline (Cartesia)",
                },
            ],
        },
        "elevenlabs": {
            "label": "ElevenLabs",
            "default_model": "eleven_flash_v2_5",
            "default_voice": "21m00Tcm4TlvDq8ikWAM",
            # Retired from LiveKit Inference: plugins mode only.
            "models": [
                {
                    "id": "eleven_flash_v2_5",
                    "label": "Flash v2.5 (budget, lowest latency)",
                    "inference_id": None,
                    "budget": True,
                    "languages": list(ELEVENLABS_V2_5_LANGUAGES),
                    "features": {"language_param": True},
                },
                {
                    "id": "eleven_turbo_v2_5",
                    "label": "Turbo v2.5",
                    "inference_id": None,
                    "languages": list(ELEVENLABS_V2_5_LANGUAGES),
                    "features": {"language_param": True},
                },
                {
                    "id": "eleven_multilingual_v2",
                    "label": "Multilingual v2",
                    "inference_id": None,
                    "languages": list(ELEVENLABS_MULTILINGUAL_V2_LANGUAGES),
                    # Takes no language override; it reads the text's language.
                    "features": {"language_param": False},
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
            # Not on LiveKit Inference: plugins mode only.
            "models": [
                {
                    "id": "gpt-4o-mini-tts",
                    "label": "GPT-4o mini TTS (budget)",
                    "inference_id": None,
                    "budget": True,
                    "languages": list(OPENAI_SPEECH_LANGUAGES),
                    # The plugin takes no language; the model reads the text.
                    "features": {"language_param": False},
                },
            ],
            "voices": [
                {"id": "alloy", "label": "Alloy"},
                {"id": "ash", "label": "Ash"},
                {"id": "ballad", "label": "Ballad"},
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
            "language": DEFAULT_LANGUAGE,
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


def model_spec(layer: str, provider: str, model: str | None) -> dict[str, Any] | None:
    """The catalog row for a model, or None for unknown and custom models."""

    if not model:
        return None

    entry = PROVIDER_CATALOG.get(layer, {}).get(provider) or {}
    for row in entry.get("models") or []:
        if row["id"] == model:
            return row

    return None


def model_languages(layer: str, provider: str, model: str | None) -> list[str] | None:
    """Codes the model accepts, or None when the catalog does not restrict it."""

    row = model_spec(layer, provider, model)
    if row is None:
        return None

    return row.get("languages")


def supports_language(
    layer: str, provider: str, model: str | None, language: str | None
) -> bool:
    if not language:
        return True

    allowed = model_languages(layer, provider, model)
    return allowed is None or language in allowed


def supports_feature(
    layer: str, provider: str, model: str | None, feature: str
) -> bool:
    row = model_spec(layer, provider, model)
    if row is None:
        return False

    return bool((row.get("features") or {}).get(feature, False))


def _close_codes(language: str, allowed: list[str]) -> list[str]:
    base = language.split("-", 1)[0].lower()
    return [code for code in allowed if code.split("-", 1)[0].lower() == base]


def validate_compatibility(
    *, layer: str, provider: str | None, model: str | None, language: str | None
) -> list[str]:
    """Errors when the chosen model does not accept ``language``. Enforced at
    publish so a running agent never fails on a catalog change."""

    if not provider:
        return []

    row = model_spec(layer, provider, model)
    if row is None:
        return []

    errors: list[str] = []
    allowed = row.get("languages")

    if language == "multi" and layer == "tts":
        # A voice that reads the language from the text follows the caller;
        # one that is told its language cannot (it needs switch_language).
        if (row.get("features") or {}).get("language_param", False):
            errors.append(
                f"{layer} model {provider}/{model} speaks one set language, so it "
                "cannot follow a multilingual caller. Choose a model that reads "
                "the language from the text (ElevenLabs Multilingual v2, OpenAI "
                "gpt-4o-mini-tts), or set one language and add switch_language."
            )

        return errors

    if language and allowed is not None and language not in allowed:
        close = _close_codes(language, allowed)
        hint = (
            f" Did you mean one of {close}?"
            if close
            else f" Supported: {', '.join(allowed)}."
        )

        errors.append(
            f"language {language!r} is not supported by {layer} model "
            f"{provider}/{model}.{hint}"
        )

    return errors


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


def takes_temperature(model: str | None) -> bool:
    """False for a reasoning LLM, which refuses a sampling temperature.

    Accepts the forms stored on configs: ``provider/model``, LangChain's
    ``provider:model``, or a bare id (read as OpenAI). Unknown models keep
    their temperature.
    """

    text = (model or "").strip()
    if ":" in text and "/" not in text:
        text = text.replace(":", "/", 1)

    provider, model_id = parse_legacy_model_string(text)
    return not supports_feature("llm", provider or "openai", model_id, "reasoning")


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
