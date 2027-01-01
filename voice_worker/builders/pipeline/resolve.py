"""Resolve agent config + catalog into concrete pipeline selections.

A resolved selection holds only what the chosen model accepts: a language the
model does not list raises ``PipelineConfigError``, and an optional feature it
lacks (diarization) is switched off. Switching provider therefore never sends
the new provider a setting that only the old one understood.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from voice_worker.builders.pipeline.errors import PipelineConfigError
from voice_worker.config.provider_catalog import (
    DEFAULT_LLM_MODEL,
    DEFAULT_LLM_PROVIDER,
    DEFAULT_STT_MODEL,
    DEFAULT_STT_PROVIDER,
    DEFAULT_TTS_MODEL,
    DEFAULT_TTS_PROVIDER,
    DEFAULT_TTS_VOICE,
    inference_id_for,
    model_languages,
    parse_legacy_model_string,
    provider_default_model,
    provider_default_voice,
    supports_feature,
)
from voice_worker.config.schemas import (
    AgentConfig,
    LlmSelection,
    SttSelection,
    TtsSelection,
)
from voice_worker.config.settings import get_settings

logger = logging.getLogger(__name__)

CUSTOM_PROVIDER = "custom_openai"


def _custom_endpoint(endpoint_id: str | None):
    if not endpoint_id:
        return None
    return get_settings().endpoints().get(endpoint_id)


def accepted_languages(
    layer: str, provider: str, model: str, *, endpoint_id: str | None = None
) -> list[str] | None:
    """Codes this model accepts; None when nothing restricts them."""

    if provider == CUSTOM_PROVIDER:
        endpoint = _custom_endpoint(endpoint_id or model)
        return endpoint.languages if endpoint else None
    return model_languages(layer, provider, model)


def has_feature(
    layer: str,
    provider: str,
    model: str,
    feature: str,
    *,
    endpoint_id: str | None = None,
) -> bool:
    if provider == CUSTOM_PROVIDER:
        endpoint = _custom_endpoint(endpoint_id or model)
        return bool(endpoint and endpoint.features.get(feature, False))
    return supports_feature(layer, provider, model, feature)


def check_language(
    layer: str,
    provider: str,
    model: str,
    language: str | None,
    *,
    endpoint_id: str | None = None,
) -> None:
    if not language:
        return

    if (
        language == "multi"
        and layer == "tts"
        and not has_feature(
            layer, provider, model, "language_param", endpoint_id=endpoint_id
        )
    ):
        return  # the voice reads the language from the text it is given

    allowed = accepted_languages(layer, provider, model, endpoint_id=endpoint_id)
    if allowed is None or language in allowed:
        return

    raise PipelineConfigError(
        f"{layer.upper()} {provider}/{model or endpoint_id} does not accept "
        f"language {language!r}. Set the agent language to one of: "
        f"{', '.join(allowed)}"
    )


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


def resolve_llm(config: AgentConfig) -> ResolvedLlm:
    """Settle the language model: new settings, then old ones, then the default."""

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


def resolve_stt(config: AgentConfig) -> ResolvedStt:
    """Settle speech-to-text: new settings, then old ones, then the default.

    The language is checked now, so a wrong pair fails before the call starts.
    Telling speakers apart is dropped with a log line when the model cannot do it.
    """

    sel: SttSelection | None = config.pipeline.stt if config.pipeline else None
    provider = sel.provider if sel else None
    model = sel.model if sel else None
    endpoint = sel.custom_endpoint_id if sel else None
    transcription = config.transcription_config
    wants_diarization = bool(transcription and transcription.speaker_diarization)

    if not provider and not model and not endpoint:
        raw = transcription.stt_model if transcription else None
        provider, model = parse_legacy_model_string(raw)

    if not provider:
        provider = DEFAULT_STT_PROVIDER

    if provider == CUSTOM_PROVIDER:
        model = model or ""
    else:
        endpoint = None
        if not model:
            model = provider_default_model("stt", provider) or DEFAULT_STT_MODEL

    language = config.language or None
    check_language("stt", provider, model, language, endpoint_id=endpoint)
    diarization = wants_diarization and has_feature(
        "stt", provider, model, "diarization", endpoint_id=endpoint
    )
    if wants_diarization and not diarization:
        logger.info(
            "Speaker diarization is off: STT %s/%s does not support it",
            provider,
            model or endpoint,
        )

    return ResolvedStt(
        provider=provider,
        model=model,
        custom_endpoint_id=endpoint,
        language=language,
        diarization=diarization,
    )


def resolve_tts(config: AgentConfig) -> ResolvedTts:
    """Settle the voice: new settings, then old ones, then the default."""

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

    language = config.language or None

    if provider == CUSTOM_PROVIDER:
        check_language("tts", provider, model or "", language, endpoint_id=endpoint)
        return ResolvedTts(
            provider=provider,
            model=model or "",
            voice=voice or "",
            custom_endpoint_id=endpoint,
            language=language,
        )

    if not model:
        model = provider_default_model("tts", provider) or DEFAULT_TTS_MODEL
    if not voice:
        voice = config.voice or provider_default_voice(provider) or DEFAULT_TTS_VOICE

    check_language("tts", provider, model, language)

    return ResolvedTts(
        provider=provider,
        model=model,
        voice=voice,
        custom_endpoint_id=None,
        language=language,
    )


def resolve_pipeline(config: AgentConfig) -> ResolvedPipeline:
    return ResolvedPipeline(
        llm=resolve_llm(config),
        stt=resolve_stt(config),
        tts=resolve_tts(config),
    )


def default_resolved_pipeline(
    *, temperature: float = 0.0, language: str | None = None
) -> ResolvedPipeline:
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
