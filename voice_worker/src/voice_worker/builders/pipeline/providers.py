"""Build LiveKit LLM / STT / TTS from resolved selections + pipeline mode."""

from __future__ import annotations

import logging
from typing import Any

from livekit.agents import inference, llm, stt, tts, vad

from voice_worker.builders.pipeline.custom_providers import (
    resolve_custom_llm,
    resolve_custom_stt,
    resolve_custom_tts,
)
from voice_worker.builders.pipeline.resolve import (
    ResolvedLlm,
    ResolvedPipeline,
    ResolvedStt,
    ResolvedTts,
    default_resolved_pipeline,
)
from voice_worker.config import get_settings

logger = logging.getLogger(__name__)

_DIARIZATION_INFERENCE_KWARGS: dict[str, dict[str, Any]] = {
    "deepgram": {"diarize": True},
    "assemblyai": {"speaker_labels": True},
    "speechmatics": {"diarization": "speaker"},
    "xai": {"diarize": True},
}


def _mode() -> str:
    return get_settings().voice_pipeline_mode


def _may_fall_back(resolved: ResolvedLlm | ResolvedStt | ResolvedTts) -> bool:
    if resolved.provider != "custom_openai":
        return True
    endpoint = (
        get_settings().endpoints().get(resolved.custom_endpoint_id or resolved.model)
    )
    return bool(endpoint and endpoint.allow_platform_fallback)


def build_llm(resolved: ResolvedLlm) -> llm.LLM:
    primary = _build_one_llm(resolved)
    if not _may_fall_back(resolved):
        return primary
    fallback_sel = default_resolved_pipeline(temperature=resolved.temperature).llm
    if (
        fallback_sel.provider == resolved.provider
        and fallback_sel.model == resolved.model
    ):
        return primary
    try:
        secondary = _build_one_llm(fallback_sel)
    except Exception:
        logger.exception("Failed to build LLM fallback; using primary only")
        return primary
    return llm.FallbackAdapter([primary, secondary])


def build_stt(resolved: ResolvedStt, *, vad_instance: vad.VAD | None = None) -> stt.STT:
    primary = _build_one_stt(resolved)
    if resolved.diarization:
        primary = _maybe_wrap_diarization(primary)
    if not _may_fall_back(resolved):
        return primary

    fallback_sel = default_resolved_pipeline(language=resolved.language).stt
    if (
        fallback_sel.provider == resolved.provider
        and fallback_sel.model == resolved.model
    ):
        return primary
    try:
        secondary = _build_one_stt(fallback_sel)
        if resolved.diarization:
            secondary = _maybe_wrap_diarization(secondary)
        # The VAD lets the adapter stream through providers that cannot.
        return stt.FallbackAdapter([primary, secondary], vad=vad_instance)
    except Exception:
        logger.exception("Failed to build STT fallback; using primary only")
        return primary


def build_tts(resolved: ResolvedTts) -> tts.TTS | tts.FallbackAdapter:
    primary = _build_one_tts(resolved)
    if not _may_fall_back(resolved):
        return primary
    fallback_sel = default_resolved_pipeline(language=resolved.language).tts
    if (
        fallback_sel.provider == resolved.provider
        and fallback_sel.model == resolved.model
    ):
        return primary
    try:
        secondary = _build_one_tts(fallback_sel)
    except Exception:
        logger.exception("Failed to build TTS fallback; using primary only")
        return primary
    return tts.FallbackAdapter([primary, secondary])


def build_pipeline_components(
    pipeline: ResolvedPipeline,
) -> tuple[llm.LLM, stt.STT, tts.TTS]:
    return build_llm(pipeline.llm), build_stt(pipeline.stt), build_tts(pipeline.tts)


def _build_one_llm(resolved: ResolvedLlm) -> llm.LLM:
    if resolved.provider == "custom_openai":
        custom = resolve_custom_llm(
            resolved.custom_endpoint_id or resolved.model,
            model=resolved.model or None,
            temperature=resolved.temperature,
        )
        if custom is None:
            raise RuntimeError(
                f"Unknown custom LLM endpoint {resolved.custom_endpoint_id!r}"
            )
        return custom

    # Custom endpoints always use plugins even in inference mode.
    if _mode() == "inference":
        inference_id = resolved.inference_id
        if not inference_id:
            raise RuntimeError(
                f"LLM {resolved.provider}/{resolved.model} has no LiveKit Inference "
                "mapping; set VOICE_PIPELINE_MODE=plugins or choose another model"
            )
        return inference.LLM(model=inference_id)

    settings = get_settings()
    if resolved.provider == "openai":
        from livekit.plugins import openai as openai_plugin

        kwargs: dict[str, Any] = {
            "model": resolved.model,
            "temperature": resolved.temperature,
        }
        if settings.openai_api_key:
            kwargs["api_key"] = settings.openai_api_key
        return openai_plugin.LLM(**kwargs)
    if resolved.provider == "anthropic":
        from livekit.plugins import anthropic as anthropic_plugin

        kwargs = {"model": resolved.model}
        if settings.anthropic_api_key:
            kwargs["api_key"] = settings.anthropic_api_key
        return anthropic_plugin.LLM(**kwargs)
    raise RuntimeError(f"Unsupported LLM provider {resolved.provider!r}")


def _build_one_stt(resolved: ResolvedStt) -> stt.STT:
    if resolved.provider == "custom_openai":
        custom = resolve_custom_stt(
            resolved.custom_endpoint_id or resolved.model,
            language=resolved.language,
        )
        if custom is None:
            raise RuntimeError(
                f"Unknown custom STT endpoint {resolved.custom_endpoint_id!r}"
            )
        return custom

    if _mode() == "inference":
        inference_id = resolved.inference_id
        if not inference_id:
            raise RuntimeError(
                f"STT {resolved.provider}/{resolved.model} "
                "has no LiveKit Inference mapping"
            )
        model = inference_id
        if resolved.language:
            model = f"{model}:{resolved.language}"
        extra = (
            _DIARIZATION_INFERENCE_KWARGS.get(resolved.provider)
            if resolved.diarization
            else None
        )
        if extra:
            return inference.STT(model=model, extra_kwargs=extra)
        return inference.STT.from_model_string(model)

    settings = get_settings()
    if resolved.provider == "deepgram":
        from livekit.plugins import deepgram

        kwargs: dict[str, Any] = {"model": resolved.model}
        if resolved.language:
            kwargs["language"] = resolved.language
        if resolved.diarization:
            kwargs["enable_diarization"] = True
        if settings.deepgram_api_key:
            kwargs["api_key"] = settings.deepgram_api_key
        return deepgram.STT(**kwargs)
    if resolved.provider == "openai":
        from livekit.plugins import openai as openai_plugin

        kwargs = {"model": resolved.model}
        if resolved.language:
            kwargs["language"] = resolved.language
        if settings.openai_api_key:
            kwargs["api_key"] = settings.openai_api_key
        return openai_plugin.STT(**kwargs)
    raise RuntimeError(f"Unsupported STT provider {resolved.provider!r}")


def _build_one_tts(resolved: ResolvedTts) -> tts.TTS:
    if resolved.provider == "custom_openai":
        custom = resolve_custom_tts(
            resolved.custom_endpoint_id or resolved.model,
            voice=resolved.voice or None,
        )
        if custom is None:
            raise RuntimeError(
                f"Unknown custom TTS endpoint {resolved.custom_endpoint_id!r}"
            )
        return custom

    if _mode() == "inference":
        inference_id = resolved.inference_id
        if not inference_id:
            raise RuntimeError(
                f"TTS {resolved.provider}/{resolved.model} has no LiveKit Inference "
                "mapping; use VOICE_PIPELINE_MODE=plugins (required for ElevenLabs)"
            )
        kwargs: dict[str, Any] = {"model": inference_id}
        if resolved.voice:
            kwargs["voice"] = resolved.voice
        if resolved.language:
            kwargs["language"] = resolved.language
        return inference.TTS(**kwargs)

    settings = get_settings()
    if resolved.provider == "cartesia":
        from livekit.plugins import cartesia

        kwargs = {"model": resolved.model, "voice": resolved.voice}
        if resolved.language:
            kwargs["language"] = resolved.language
        if settings.cartesia_api_key:
            kwargs["api_key"] = settings.cartesia_api_key
        return cartesia.TTS(**kwargs)
    if resolved.provider == "elevenlabs":
        from livekit.plugins import elevenlabs

        kwargs = {"model": resolved.model, "voice_id": resolved.voice}
        if settings.eleven_api_key:
            kwargs["api_key"] = settings.eleven_api_key
        return elevenlabs.TTS(**kwargs)
    if resolved.provider == "openai":
        from livekit.plugins import openai as openai_plugin

        kwargs = {"model": resolved.model, "voice": resolved.voice or "alloy"}
        if settings.openai_api_key:
            kwargs["api_key"] = settings.openai_api_key
        return openai_plugin.TTS(**kwargs)
    raise RuntimeError(f"Unsupported TTS provider {resolved.provider!r}")


def _maybe_wrap_diarization(base: stt.STT) -> stt.STT:
    capabilities = getattr(base, "capabilities", None)
    if capabilities is None or not getattr(capabilities, "diarization", False):
        logger.warning(
            "Diarization requested but configured STT does not report support"
        )
        return base
    return stt.MultiSpeakerAdapter(
        stt=base,
        detect_primary_speaker=True,
        suppress_background_speaker=True,
        primary_format="{text}",
        background_format="[Speaker {speaker_id}] {text}",
    )
