"""Factories for custom OpenAI-compatible / raw-audio endpoints.

Endpoints are keyed by id in ``WorkerSettings.custom_endpoints`` (plus legacy
``CUSTOM_LLM_*`` / ``CUSTOM_SPEECH_ENDPOINTS``). Tenant config only stores the
endpoint id — never credentials.
"""

from __future__ import annotations

from typing import Any

from livekit.agents import llm, stt, tts
from livekit.plugins import openai

from voice_worker.builders.pipeline.custom.raw_audio import RawAudioSTT, RawAudioTTS
from voice_worker.config.settings import CustomEndpoint, get_settings


def _endpoint(endpoint_id: str | None) -> CustomEndpoint | None:
    if not endpoint_id:
        return None
    return get_settings().endpoints().get(endpoint_id)


def resolve_custom_llm(
    endpoint_id: str | None,
    *,
    model: str | None = None,
    temperature: float = 0.0,
) -> llm.LLM | None:
    config = _endpoint(endpoint_id)
    if config is None or not config.base_url:
        return None
    if config.kind not in {None, "llm"}:
        return None

    resolved_model = model or config.default_model or config.model or endpoint_id
    kwargs: dict[str, Any] = {
        "model": resolved_model,
        "base_url": config.base_url.rstrip("/"),
        # Never another provider's key: it would be sent to this base_url.
        "api_key": config.api_key or "unused",
        "temperature": temperature,
    }

    return openai.LLM(**kwargs)


def resolve_custom_stt(
    model_id: str | None, *, language: str | None = None
) -> stt.STT | None:
    """Speech-to-text for a customer's own endpoint, or nothing if it is not set up.

    ``raw_audio`` endpoints take plain audio. Others are treated as
    OpenAI-compatible.
    """

    if not model_id:
        return None

    config = _endpoint(model_id)
    if config is None or not config.base_url:
        return None

    resolved_language = config.language or language or "en"
    model_name = config.default_model or config.model or model_id

    if config.transport == "raw_audio":
        return RawAudioSTT(
            endpoint_url=config.base_url,
            token=config.api_key or "",
            model=model_name,
            language=resolved_language,
            response_text_key=config.response_text_key,
            content_type=config.content_type,
        )

    return openai.STT(
        model=model_name,
        base_url=config.base_url.rstrip("/"),
        api_key=config.api_key or "unused",
        language=resolved_language,
    )


def resolve_custom_tts(
    model_id: str | None, *, voice: str | None = None
) -> tts.TTS | None:
    """A voice from a customer's own endpoint, or nothing if it is not set up.

    ``raw_audio`` endpoints return plain audio. Others are treated as
    OpenAI-compatible.
    """

    if not model_id:
        return None

    config = _endpoint(model_id)
    if config is None or not config.base_url:
        return None

    resolved_voice = voice or config.voice
    model_name = config.default_model or config.model or model_id

    if config.transport == "raw_audio":
        return RawAudioTTS(
            endpoint_url=config.base_url,
            token=config.api_key or "",
            model=model_name,
            language=config.language,
            voice=resolved_voice,
            request_text_key=config.request_text_key,
            request_format=config.request_format,
            response_audio_key=config.response_audio_key,
            response_format=config.response_format,
        )

    kwargs: dict[str, Any] = {
        "model": model_name,
        "base_url": config.base_url.rstrip("/"),
        "api_key": config.api_key or "unused",
        "voice": resolved_voice or "ash",
    }

    if config.language:
        kwargs["language"] = config.language

    return openai.TTS(**kwargs)
