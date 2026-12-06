"""Build LiveKit LLM / STT / TTS from resolved selections + pipeline mode.

Provider specifics live in ``specs``; this module picks the spec, and adds
the platform fallback when the fallback can serve the same agent.
"""

from __future__ import annotations

import dataclasses
import logging

from livekit.agents import llm, stt, tts, vad

from voice_worker.builders.pipeline.resolve import (
    ResolvedLlm,
    ResolvedPipeline,
    ResolvedStt,
    ResolvedTts,
    accepted_languages,
    default_resolved_pipeline,
    has_feature,
)
from voice_worker.builders.pipeline.specs import llm_spec, stt_spec, tts_spec
from voice_worker.config.settings import get_settings

logger = logging.getLogger(__name__)


def _mode() -> str:
    return get_settings().voice_pipeline_mode


def _may_fall_back(resolved: ResolvedLlm | ResolvedStt | ResolvedTts) -> bool:
    if resolved.provider != "custom_openai":
        return True
    endpoint = (
        get_settings().endpoints().get(resolved.custom_endpoint_id or resolved.model)
    )
    return bool(endpoint and endpoint.allow_platform_fallback)


def _same_model(
    a: ResolvedLlm | ResolvedStt | ResolvedTts,
    b: ResolvedLlm | ResolvedStt | ResolvedTts,
) -> bool:
    return a.provider == b.provider and a.model == b.model


def _fallback_accepts(layer: str, fallback: ResolvedStt | ResolvedTts) -> bool:
    """A fallback that would refuse the agent's language is no fallback."""
    if not fallback.language:
        return True
    allowed = accepted_languages(layer, fallback.provider, fallback.model)
    if allowed is None or fallback.language in allowed:
        return True
    logger.info(
        "No %s fallback: %s/%s does not accept language %r",
        layer.upper(),
        fallback.provider,
        fallback.model,
        fallback.language,
    )
    return False


def _build_one_llm(resolved: ResolvedLlm) -> llm.LLM:
    spec = llm_spec(resolved.provider, mode=_mode())
    return spec.build(resolved, get_settings())


def _build_one_stt(resolved: ResolvedStt) -> stt.STT:
    spec = stt_spec(resolved.provider, mode=_mode())
    return spec.build(resolved, get_settings())


def _build_one_tts(resolved: ResolvedTts) -> tts.TTS:
    spec = tts_spec(resolved.provider, mode=_mode())
    return spec.build(resolved, get_settings())


def build_llm(resolved: ResolvedLlm) -> llm.LLM:
    primary = _build_one_llm(resolved)
    if not _may_fall_back(resolved):
        return primary
    fallback_sel = default_resolved_pipeline(temperature=resolved.temperature).llm
    if _same_model(fallback_sel, resolved):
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
    if _same_model(fallback_sel, resolved) or not _fallback_accepts(
        "stt", fallback_sel
    ):
        return primary
    fallback_sel = dataclasses.replace(
        fallback_sel,
        diarization=resolved.diarization
        and has_feature(
            "stt", fallback_sel.provider, fallback_sel.model, "diarization"
        ),
    )
    try:
        secondary = _build_one_stt(fallback_sel)
        if fallback_sel.diarization:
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
    if _same_model(fallback_sel, resolved) or not _fallback_accepts(
        "tts", fallback_sel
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
