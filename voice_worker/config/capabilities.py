"""What this worker may use, decided by its credentials and transport.

LiveKit's hosted turn and interruption models need LiveKit Cloud credentials,
and its enhanced noise cancellation needs LiveKit Cloud transport. Agent
config can ask for a feature; it cannot make an unavailable one available.
"""

from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from voice_worker.config.provider_catalog import (
    DEFAULT_LLM_PROVIDER,
    DEFAULT_STT_PROVIDER,
    DEFAULT_TTS_PROVIDER,
)
from voice_worker.config.settings import WorkerSettings

_PROVIDER_KEY_FIELDS = {
    "openai": "openai_api_key",
    "anthropic": "anthropic_api_key",
    "deepgram": "deepgram_api_key",
    "cartesia": "cartesia_api_key",
    "elevenlabs": "eleven_api_key",
}


class ConfigurationError(RuntimeError):
    """The worker cannot serve calls with this configuration."""


@dataclass(frozen=True)
class Capabilities:
    inference_credentials: bool
    cloud_transport: bool

    @property
    def turn_detector_version(self) -> Literal["v1", "v1-mini"]:
        # v1 runs on LiveKit Inference; v1-mini runs locally inside the SDK.
        return "v1" if self.inference_credentials else "v1-mini"

    @property
    def interruption_mode(self) -> Literal["adaptive", "vad"]:
        return "adaptive" if self.inference_credentials else "vad"


def resolve_capabilities(settings: WorkerSettings) -> Capabilities:
    cloud_transport = settings.livekit_is_cloud
    if cloud_transport is None:
        host = (urlsplit(settings.livekit_url).hostname or "").lower()
        cloud_transport = host.endswith(".livekit.cloud")

    inference_pair = bool(
        settings.livekit_inference_api_key and settings.livekit_inference_api_secret
    )
    cloud_pair = cloud_transport and bool(
        settings.livekit_api_key and settings.livekit_api_secret
    )

    return Capabilities(
        inference_credentials=inference_pair or cloud_pair,
        cloud_transport=cloud_transport,
    )


def startup_errors(settings: WorkerSettings) -> list[str]:
    errors: list[str] = []

    try:
        settings.endpoints()
    except ValueError as exc:
        errors.append(str(exc))

    if settings.voice_pipeline_mode == "inference":
        if not resolve_capabilities(settings).inference_credentials:
            errors.append(
                "VOICE_PIPELINE_MODE=inference needs LiveKit Cloud credentials: set "
                "LIVEKIT_INFERENCE_API_KEY and LIVEKIT_INFERENCE_API_SECRET, or "
                "point LIVEKIT_URL and its key pair at a LiveKit Cloud project"
            )

        return errors

    for provider in dict.fromkeys(
        (DEFAULT_LLM_PROVIDER, DEFAULT_STT_PROVIDER, DEFAULT_TTS_PROVIDER)
    ):
        field = _PROVIDER_KEY_FIELDS[provider]
        if not getattr(settings, field):
            errors.append(
                f"VOICE_PIPELINE_MODE=plugins needs {field.upper()} "
                f"({provider} is a platform default)"
            )

    return errors


def check_startup(settings: WorkerSettings) -> None:
    errors = startup_errors(settings)
    if errors:
        raise ConfigurationError("; ".join(errors))


def describe(settings: WorkerSettings) -> str:
    """One log line saying what calls will use. Never includes secrets."""

    caps = resolve_capabilities(settings)
    if caps.cloud_transport:
        noise = "on request"
    elif settings.ai_coustics_api_key:
        noise = "on request (ai-coustics)"
    else:
        noise = "unavailable"

    return (
        f"voice worker: mode={settings.voice_pipeline_mode} "
        f"turn_detector={caps.turn_detector_version} "
        f"interruption={caps.interruption_mode} "
        f"noise_cancellation={noise}"
    )
