"""Runtime configuration for the Kora CX voice worker.

Secrets are read from the environment (or a local ``.env``) and are never sent
to the model. Only the internal voice API base URL and the worker token are
required to reach the control plane.

Speech/LLM path (``VOICE_PIPELINE_MODE``) is independent of LiveKit hosting
(``LIVEKIT_URL``). Custom endpoints are registered by id so tenant config never
embeds credentials.
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class CustomEndpoint(BaseModel):
    """A named LLM / STT / TTS endpoint (OpenAI-compatible or raw audio)."""

    model_config = ConfigDict(extra="ignore")

    # None = legacy speech row (usable as STT or TTS by id).
    kind: Literal["llm", "stt", "tts"] | None = None
    model: str = ""
    base_url: str
    transport: str = "openai_compatible"
    api_key: str | None = None
    language: str | None = None
    # Language codes the endpoint accepts. None: unrestricted (not checked).
    languages: list[str] | None = None
    # Optional features it supports, as in the provider catalog (diarization).
    features: dict[str, bool] = Field(default_factory=dict)
    voice: str | None = None
    default_model: str | None = None
    response_text_key: str = "text"
    content_type: str = "audio/wav"
    request_text_key: str = "inputs"
    request_format: str = "json"
    response_audio_key: str | None = None
    response_format: str = "wav"
    # A custom endpoint may hold data that must not leave it. Falling back to
    # the platform's providers is therefore something the operator opts into.
    allow_platform_fallback: bool = False


# Backward-compatible alias.
CustomSpeechEndpoint = CustomEndpoint


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    kora_api_base_url: str = "http://localhost:8000/api/v1"
    voice_worker_token: str = ""

    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    # True when LIVEKIT_URL is a LiveKit Cloud project (enables Krisp and the
    # Cloud credentials for Inference). Unset: guessed from a *.livekit.cloud
    # host, so set it when Cloud sits behind a custom domain.
    livekit_is_cloud: bool | None = None
    voice_agent_name: str = "kora-voice-agent"
    # Pre-warmed job processes. Unset keeps the LiveKit default, which in
    # `start` mode is one per visible CPU (each loads the full model stack).
    num_idle_processes: int | None = None

    tool_timeout_seconds: float = 8.0

    # Optional LiveKit Cloud pair for Inference and the hosted turn and
    # interruption models. The Agents SDK reads the same variables.
    livekit_inference_url: str = ""
    livekit_inference_api_key: str = ""
    livekit_inference_api_secret: str = ""

    # plugins = BYO provider plugins; inference = LiveKit Inference.
    # Independent of LIVEKIT_URL (self-hosted SFU vs Cloud).
    voice_pipeline_mode: Literal["plugins", "inference"] = "plugins"

    # Provider keys for plugins mode (also used by custom openai clients).
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    deepgram_api_key: str = ""
    cartesia_api_key: str = ""
    eleven_api_key: str = ""
    # ai-coustics licence key: denoising when self-hosted (no LiveKit Cloud).
    # Usage is billed by ai-coustics, not LiveKit.
    ai_coustics_api_key: str = ""

    # Unified custom endpoints: id -> endpoint config.
    # Example:
    #   {"my-llm":{"kind":"llm","base_url":"...","api_key":"...","default_model":"..."}}
    custom_endpoints: str = Field(default="{}")

    # Legacy single-LLM + speech maps (merged into custom_endpoints at runtime).
    custom_llm_model: str = ""
    custom_llm_base_url: str = ""
    custom_llm_api_key: str = ""
    custom_speech_endpoints: str = Field(default="{}")

    @field_validator("voice_pipeline_mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: object) -> str:
        text = str(value or "plugins").strip().lower()
        if text in {"plugin", "byo", "plugins"}:
            return "plugins"
        if text in {"inference", "livekit_inference", "lk_inference"}:
            return "inference"

        raise ValueError(
            f"VOICE_PIPELINE_MODE must be 'plugins' or 'inference', not {value!r}"
        )

    def endpoints(self) -> dict[str, CustomEndpoint]:
        """Merged custom endpoint registry (new + legacy env vars).

        Raises ``ValueError`` on anything that cannot be used, so a typo stops
        the worker at startup instead of failing a call later.
        """

        endpoints: dict[str, CustomEndpoint] = {}

        def _ingest(raw_json: str, *, source: str) -> None:
            """Add custom model endpoints from a JSON setting.

            Errors name the bad entry.

            The original error is hidden because it could print the entry's values, API
            key included.
            """

            try:
                parsed = json.loads(raw_json or "{}")
            except json.JSONDecodeError as exc:
                raise ValueError(f"{source} is not valid JSON: {exc.msg}") from exc

            if not isinstance(parsed, dict):
                raise ValueError(f"{source} must be a JSON object keyed by id")

            for endpoint_id, raw in parsed.items():
                if not isinstance(raw, dict) or not raw.get("base_url"):
                    raise ValueError(f"{source}[{endpoint_id!r}] needs a base_url")

                payload = {**raw}
                if not payload.get("model"):
                    payload["model"] = str(payload.get("default_model") or endpoint_id)

                try:
                    endpoints[str(endpoint_id)] = CustomEndpoint.model_validate(payload)
                except ValidationError as exc:
                    # Field names only: the values may hold credentials.
                    fields = sorted({str(e["loc"][0]) for e in exc.errors()})
                    raise ValueError(
                        f"{source}[{endpoint_id!r}] has invalid {', '.join(fields)}"
                    ) from None

        _ingest(self.custom_endpoints, source="CUSTOM_ENDPOINTS")
        # Legacy speech map: leave kind unset so STT/TTS lookup by id still works.
        _ingest(self.custom_speech_endpoints, source="CUSTOM_SPEECH_ENDPOINTS")

        if self.custom_llm_base_url and self.custom_llm_model:
            endpoints.setdefault(
                self.custom_llm_model,
                CustomEndpoint(
                    kind="llm",
                    model=self.custom_llm_model,
                    base_url=self.custom_llm_base_url,
                    api_key=self.custom_llm_api_key or None,
                    default_model=self.custom_llm_model,
                ),
            )

        return endpoints

    def speech_endpoints(self) -> dict[str, CustomEndpoint]:
        """Legacy helper: STT/TTS (or untyped) endpoints keyed by id."""

        return {
            key: ep
            for key, ep in self.endpoints().items()
            if ep.kind in {None, "stt", "tts"}
        }

    def custom_endpoint_public_list(self) -> list[dict[str, str]]:
        return [
            {"id": endpoint_id, "kind": ep.kind or "custom"}
            for endpoint_id, ep in self.endpoints().items()
        ]


_settings: WorkerSettings | None = None


def get_settings() -> WorkerSettings:
    global _settings

    if _settings is None:
        _settings = WorkerSettings()

    return _settings


def reset_settings() -> None:
    """Test helper to clear the cached settings singleton."""

    global _settings
    _settings = None
