"""Runtime configuration for the Kora CX voice worker.

Secrets are read from the environment (or a local ``.env``) and are never sent
to the model. Only the internal voice API base URL and the worker token are
required to reach the control plane.

Self-hosted speech endpoints are configured here, by model id, so tenant
configuration only ever references an approved model id.
"""

import json

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class CustomSpeechEndpoint(BaseModel):
    """A self-hosted STT/TTS endpoint keyed by an approved model id."""

    model_config = ConfigDict(extra="ignore")

    model: str = ""
    base_url: str
    transport: str = "openai_compatible"
    api_key: str | None = None
    language: str | None = None
    voice: str | None = None
    response_text_key: str = "text"
    content_type: str = "audio/wav"
    request_text_key: str = "inputs"
    request_format: str = "json"
    response_audio_key: str | None = None
    response_format: str = "wav"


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
    voice_agent_name: str = "kora-voice-agent"
    # Pre-warmed job processes. Unset keeps the LiveKit default, which in
    # `start` mode is one per visible CPU (each loads the full model stack).
    num_idle_processes: int | None = None

    tool_timeout_seconds: float = 8.0

    # Optional OpenAI-compatible LLM endpoint for a single model id
    # (for example a self-hosted model). When unset, LiveKit Inference is used.
    custom_llm_model: str = ""
    custom_llm_base_url: str = ""
    custom_llm_api_key: str = ""

    # JSON object mapping model id -> endpoint config, used for self-hosted
    # STT/TTS. Example:
    #   {"ncair1/yoruba-asr": {"base_url": "...", "transport": "raw_audio"}}
    custom_speech_endpoints: str = Field(default="{}")

    def speech_endpoints(self) -> dict[str, CustomSpeechEndpoint]:
        try:
            parsed = json.loads(self.custom_speech_endpoints or "{}")
        except json.JSONDecodeError:
            return {}
        if not isinstance(parsed, dict):
            return {}
        endpoints: dict[str, CustomSpeechEndpoint] = {}
        for model_id, raw in parsed.items():
            if not isinstance(raw, dict) or not raw.get("base_url"):
                continue
            payload = {**raw, "model": str(raw.get("model") or model_id)}
            try:
                endpoints[str(model_id)] = CustomSpeechEndpoint.model_validate(payload)
            except Exception:
                continue
        return endpoints


_settings: WorkerSettings | None = None


def get_settings() -> WorkerSettings:
    global _settings
    if _settings is None:
        _settings = WorkerSettings()
    return _settings
