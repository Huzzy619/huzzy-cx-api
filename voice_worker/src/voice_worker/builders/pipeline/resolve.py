"""Resolve agent config + catalog into concrete pipeline selections."""

from __future__ import annotations

from dataclasses import dataclass

from voice_worker.provider_catalog import (
    DEFAULT_LLM_MODEL,
    DEFAULT_LLM_PROVIDER,
    DEFAULT_STT_MODEL,
    DEFAULT_STT_PROVIDER,
    DEFAULT_TTS_MODEL,
    DEFAULT_TTS_PROVIDER,
    DEFAULT_TTS_VOICE,
    inference_id_for,
    parse_legacy_model_string,
    provider_default_model,
    provider_default_voice,
)
from voice_worker.schemas import AgentConfig, LlmSelection, SttSelection, TtsSelection


@dataclass(frozen=True)
class ResolvedLlm:
    provider: str
    model: str
    custom_endpoint_id: str | None = None
    temperature: float = 0.0

    @property
    def inference_id(self) -> str | None:
        if self.provider == "custom_openai":
            return None
        return inference_id_for("llm", self.provider, self.model) or (
            f"{self.provider}/{self.model}"
        )


@dataclass(frozen=True)
class ResolvedStt:
    provider: str
    model: str
    custom_endpoint_id: str | None = None
    language: str | None = None
    diarization: bool = False

    @property
    def inference_id(self) -> str | None:
        if self.provider == "custom_openai":
            return None
        return inference_id_for("stt", self.provider, self.model) or (
            f"{self.provider}/{self.model}"
        )


@dataclass(frozen=True)
class ResolvedTts:
    provider: str
    model: str
    voice: str
    custom_endpoint_id: str | None = None
    language: str | None = None

    @property
    def inference_id(self) -> str | None:
        if self.provider == "custom_openai":
            return None
        return inference_id_for("tts", self.provider, self.model) or (
            f"{self.provider}/{self.model}"
        )


@dataclass(frozen=True)
class ResolvedPipeline:
    llm: ResolvedLlm
    stt: ResolvedStt
    tts: ResolvedTts


def _resolve_llm(config: AgentConfig) -> ResolvedLlm:
    sel: LlmSelection | None = config.pipeline.llm if config.pipeline else None
    provider = sel.provider if sel else None
    model = sel.model if sel else None
    endpoint = sel.custom_endpoint_id if sel else None

    if not provider and not model and not endpoint:
        legacy_provider, legacy_model = parse_legacy_model_string(config.model or None)
        provider = legacy_provider
        model = legacy_model

    if not provider:
        provider = DEFAULT_LLM_PROVIDER
    if provider == "custom_openai":
        return ResolvedLlm(
            provider=provider,
            model=model or "",
            custom_endpoint_id=endpoint,
            temperature=config.temperature,
        )
    if not model:
        model = provider_default_model("llm", provider) or DEFAULT_LLM_MODEL
    return ResolvedLlm(
        provider=provider,
        model=model,
        custom_endpoint_id=None,
        temperature=config.temperature,
    )


def _resolve_stt(config: AgentConfig) -> ResolvedStt:
    sel: SttSelection | None = config.pipeline.stt if config.pipeline else None
    provider = sel.provider if sel else None
    model = sel.model if sel else None
    endpoint = sel.custom_endpoint_id if sel else None
    transcription = config.transcription_config
    diarization = bool(transcription and transcription.speaker_diarization)

    if not provider and not model and not endpoint:
        raw = transcription.stt_model if transcription else None
        provider, model = parse_legacy_model_string(raw)

    if not provider:
        provider = DEFAULT_STT_PROVIDER
    if provider == "custom_openai":
        return ResolvedStt(
            provider=provider,
            model=model or "",
            custom_endpoint_id=endpoint,
            language=config.language or None,
            diarization=diarization,
        )
    if not model:
        model = provider_default_model("stt", provider) or DEFAULT_STT_MODEL
    return ResolvedStt(
        provider=provider,
        model=model,
        custom_endpoint_id=None,
        language=config.language or None,
        diarization=diarization,
    )


def _resolve_tts(config: AgentConfig) -> ResolvedTts:
    sel: TtsSelection | None = config.pipeline.tts if config.pipeline else None
    provider = sel.provider if sel else None
    model = sel.model if sel else None
    voice = sel.voice if sel else None
    endpoint = sel.custom_endpoint_id if sel else None
    transcription = config.transcription_config

    if not provider and not model and not voice and not endpoint:
        raw = transcription.tts_model if transcription else None
        provider, model = parse_legacy_model_string(raw)
        voice = config.voice

    if not provider:
        provider = DEFAULT_TTS_PROVIDER
    if provider == "custom_openai":
        return ResolvedTts(
            provider=provider,
            model=model or "",
            voice=voice or "",
            custom_endpoint_id=endpoint,
            language=config.language or None,
        )
    if not model:
        model = provider_default_model("tts", provider) or DEFAULT_TTS_MODEL
    if not voice:
        voice = (
            config.voice
            or provider_default_voice(provider)
            or DEFAULT_TTS_VOICE
        )
    return ResolvedTts(
        provider=provider,
        model=model,
        voice=voice,
        custom_endpoint_id=None,
        language=config.language or None,
    )


def resolve_pipeline(config: AgentConfig) -> ResolvedPipeline:
    return ResolvedPipeline(
        llm=_resolve_llm(config),
        stt=_resolve_stt(config),
        tts=_resolve_tts(config),
    )


def default_resolved_pipeline(*, temperature: float = 0.0, language: str | None = None) -> ResolvedPipeline:
    return ResolvedPipeline(
        llm=ResolvedLlm(
            provider=DEFAULT_LLM_PROVIDER,
            model=DEFAULT_LLM_MODEL,
            temperature=temperature,
        ),
        stt=ResolvedStt(
            provider=DEFAULT_STT_PROVIDER,
            model=DEFAULT_STT_MODEL,
            language=language,
        ),
        tts=ResolvedTts(
            provider=DEFAULT_TTS_PROVIDER,
            model=DEFAULT_TTS_MODEL,
            voice=DEFAULT_TTS_VOICE,
            language=language,
        ),
    )
