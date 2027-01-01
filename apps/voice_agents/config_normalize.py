"""Normalize and validate voice-agent configs (legacy → pipeline)."""

from __future__ import annotations

from typing import Any

from apps.voice_agents.provider_catalog import (
    DEFAULT_LLM_MODEL,
    DEFAULT_LLM_PROVIDER,
    DEFAULT_STT_MODEL,
    DEFAULT_STT_PROVIDER,
    DEFAULT_TTS_MODEL,
    DEFAULT_TTS_PROVIDER,
    DEFAULT_TTS_VOICE,
    normalize_ambient_id,
    parse_legacy_model_string,
    provider_default_model,
    provider_default_voice,
    validate_compatibility,
    validate_pipeline_selection,
)
from apps.voice_agents.schemas import (
    LlmSelection,
    PipelineConfig,
    SttSelection,
    TtsSelection,
    VoiceAgentConfig,
)


def _merge_llm(config: VoiceAgentConfig) -> LlmSelection | None:
    """The language model choice, from the new settings or the old ``model`` text.

    Old text may lack a provider, so it is worked out from well-known name
    prefixes. Nothing is returned when that fails, and the platform default is
    used.
    """

    pipeline = config.pipeline
    existing = pipeline.llm if pipeline else None
    if existing and (
        existing.provider or existing.model or existing.custom_endpoint_id
    ):
        return existing

    provider, model = parse_legacy_model_string(config.model or None)
    if not provider and not model:
        return None

    if model and not provider:
        # Bare model id — assume openai for common gpt-* names, else leave unset
        # so validation can require provider when advanced fields are present.
        if model.startswith("gpt-") or model.startswith("o1") or model.startswith("o3"):
            provider = "openai"
        elif model.startswith("claude"):
            provider = "anthropic"

    if not provider:
        return None

    return LlmSelection(provider=provider, model=model)  # type: ignore[arg-type]


def _merge_stt(config: VoiceAgentConfig) -> SttSelection | None:
    """The speech-to-text choice, from the new settings or the old ones.

    Old settings with no provider meant Deepgram.
    """

    pipeline = config.pipeline
    existing = pipeline.stt if pipeline else None
    if existing and (
        existing.provider or existing.model or existing.custom_endpoint_id
    ):
        return existing

    transcription = config.transcription_config
    raw = transcription.stt_model if transcription else None
    provider, model = parse_legacy_model_string(raw)
    if not provider and not model:
        return None
    if model and not provider:
        provider = "deepgram"

    return SttSelection(provider=provider, model=model)  # type: ignore[arg-type]


def _merge_tts(config: VoiceAgentConfig) -> TtsSelection | None:
    """The voice choice, from the new settings or the old ones.

    Old settings named only a voice. OpenAI's voices are known by name and any
    other is Cartesia.
    """

    pipeline = config.pipeline
    existing = pipeline.tts if pipeline else None
    if existing and (
        existing.provider
        or existing.model
        or existing.voice
        or existing.custom_endpoint_id
    ):
        return existing

    transcription = config.transcription_config
    raw = transcription.tts_model if transcription else None
    provider, model = parse_legacy_model_string(raw)
    voice = config.voice
    if not provider and not model and not voice:
        return None

    if (model or voice) and not provider:
        if voice in {"alloy", "ash", "coral", "echo", "sage", "shimmer"}:
            provider = "openai"
        else:
            provider = "cartesia"

    return TtsSelection(
        provider=provider,  # type: ignore[arg-type]
        model=model,
        voice=voice,
    )


def normalize_voice_agent_config(
    raw: dict[str, Any],
    *,
    known_custom_endpoint_ids: set[str] | None = None,
    check_compatibility: bool = False,
) -> dict[str, Any]:
    """Validate, migrate legacy fields into ``pipeline``, return a plain dict.

    ``check_compatibility`` also refuses a ``language`` the chosen STT or TTS
    model does not accept. Publish sets it; drafts and
    running sessions do not, so a catalog change never breaks a live call.
    """

    parsed = VoiceAgentConfig.model_validate(raw)
    parsed.validate_tools()

    llm = _merge_llm(parsed)
    stt = _merge_stt(parsed)
    tts = _merge_tts(parsed)

    errors: list[str] = []

    if llm is not None:
        errors.extend(
            validate_pipeline_selection(
                layer="llm",
                provider=llm.provider,
                model=llm.model,
                custom_endpoint_id=llm.custom_endpoint_id,
                known_custom_endpoint_ids=known_custom_endpoint_ids,
            )
        )

    if stt is not None:
        errors.extend(
            validate_pipeline_selection(
                layer="stt",
                provider=stt.provider,
                model=stt.model,
                custom_endpoint_id=stt.custom_endpoint_id,
                known_custom_endpoint_ids=known_custom_endpoint_ids,
            )
        )

    if tts is not None:
        errors.extend(
            validate_pipeline_selection(
                layer="tts",
                provider=tts.provider,
                model=tts.model,
                voice=tts.voice,
                custom_endpoint_id=tts.custom_endpoint_id,
                known_custom_endpoint_ids=known_custom_endpoint_ids,
            )
        )

    if check_compatibility:
        errors.extend(_compatibility_errors(parsed, stt=stt, tts=tts))
    if errors:
        raise ValueError("; ".join(errors))

    if parsed.speech_config and parsed.speech_config.ambient_sound:
        ambient = normalize_ambient_id(parsed.speech_config.ambient_sound)
        parsed.speech_config.ambient_sound = ambient

    pipeline = PipelineConfig(llm=llm, stt=stt, tts=tts)
    if pipeline.llm is None and pipeline.stt is None and pipeline.tts is None:
        parsed.pipeline = None
    else:
        parsed.pipeline = pipeline

    # Keep legacy mirrors populated for older workers / chat-test paths.
    if llm and llm.provider and llm.provider != "custom_openai":
        model_id = llm.model or provider_default_model("llm", llm.provider)
        if model_id:
            parsed.model = f"{llm.provider}/{model_id}"
    elif not parsed.model:
        parsed.model = f"{DEFAULT_LLM_PROVIDER}/{DEFAULT_LLM_MODEL}"

    if tts and tts.voice:
        parsed.voice = tts.voice
    elif tts and tts.provider and tts.provider != "custom_openai":
        parsed.voice = tts.voice or provider_default_voice(tts.provider)

    if parsed.transcription_config is None and (stt or tts):
        from apps.voice_agents.schemas import TranscriptionConfig

        parsed.transcription_config = TranscriptionConfig()

    if parsed.transcription_config is not None:
        if stt and stt.provider and stt.provider != "custom_openai":
            stt_model = stt.model or provider_default_model("stt", stt.provider)
            if stt_model:
                parsed.transcription_config.stt_model = f"{stt.provider}/{stt_model}"
        if tts and tts.provider and tts.provider != "custom_openai":
            tts_model = tts.model or provider_default_model("tts", tts.provider)
            if tts_model:
                parsed.transcription_config.tts_model = f"{tts.provider}/{tts_model}"

    return parsed.model_dump(mode="json")


def _compatibility_errors(
    config: VoiceAgentConfig,
    *,
    stt: SttSelection | None,
    tts: TtsSelection | None,
) -> list[str]:
    """Check the effective selection: what the worker will run after defaults."""

    stt_provider = stt.provider if stt and stt.provider else DEFAULT_STT_PROVIDER
    stt_model = (stt.model if stt else None) or (
        provider_default_model("stt", stt_provider) or DEFAULT_STT_MODEL
    )
    tts_provider = tts.provider if tts and tts.provider else DEFAULT_TTS_PROVIDER
    tts_model = (tts.model if tts else None) or (
        provider_default_model("tts", tts_provider) or DEFAULT_TTS_MODEL
    )

    errors = validate_compatibility(
        layer="stt",
        provider=stt_provider,
        model=stt_model,
        language=config.language,
    )

    errors.extend(
        validate_compatibility(
            layer="tts",
            provider=tts_provider,
            model=tts_model,
            language=config.language,
        )
    )

    return errors


def platform_pipeline_defaults() -> dict[str, Any]:
    return {
        "llm": {"provider": DEFAULT_LLM_PROVIDER, "model": DEFAULT_LLM_MODEL},
        "stt": {"provider": DEFAULT_STT_PROVIDER, "model": DEFAULT_STT_MODEL},
        "tts": {
            "provider": DEFAULT_TTS_PROVIDER,
            "model": DEFAULT_TTS_MODEL,
            "voice": DEFAULT_TTS_VOICE,
        },
    }
