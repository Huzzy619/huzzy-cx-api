"""Voice agent schemas: configuration validation and API contracts."""

import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Schema
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from apps.voice_agents.provider_catalog import DEFAULT_LANGUAGE, DEFAULT_LOCALE

# Tools the platform understands. Tenant configuration may only select from
# this set; it can never introduce new executable behaviour.
APPROVED_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "search_approved_knowledge",
        "verify_caller_identity",
        "get_support_case",
        "raise_ticket",
        "request_human_handoff",
        "end_interaction",
        "transfer_to_subagent",
        # Runs in the voice worker only: switches the call's STT/TTS language.
        "switch_language",
    }
)

# Integration ToolDefinition names may be bound via `integration_tools` and are
# validated against the org catalog at publish time (not this static set).

# Tools that require a verified customer before they may run.
VERIFICATION_REQUIRED_TOOLS: frozenset[str] = frozenset(
    {
        "get_support_case",
        # Offered when the agent remembers past conversations; never bound by hand.
        "recall_past_conversations",
    }
)


class CredentialInput(Schema):
    voice_session_id: UUID
    room_name: str = Field(default="", max_length=255)


class CredentialOutput(Schema):
    token: str
    expires_at: datetime
    organisation_id: UUID
    # None on a call that a person placed: no AI agent is on it.
    voice_agent_id: UUID | None
    session_id: UUID
    room_name: str


class WelcomeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str | None = Field(default=None, max_length=600)
    user_speak_first: bool = True


class TranscriptionConfig(BaseModel):
    """Legacy speech model ids + diarization/denoising flags.

    Prefer ``pipeline.stt`` / ``pipeline.tts``. Endpoints live in worker
    settings, not here.
    """

    model_config = ConfigDict(extra="forbid")

    stt_model: str | None = Field(default=None, max_length=120)
    tts_model: str | None = Field(default=None, max_length=120)
    background_noise_denoising: bool = False
    speaker_diarization: bool = False


class LlmSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["openai", "anthropic", "custom_openai"] | None = None
    model: str | None = Field(default=None, max_length=120)
    custom_endpoint_id: str | None = Field(default=None, max_length=120)


class SttSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["deepgram", "openai", "custom_openai"] | None = None
    model: str | None = Field(default=None, max_length=120)
    custom_endpoint_id: str | None = Field(default=None, max_length=120)


class TtsSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["cartesia", "elevenlabs", "openai", "custom_openai"] | None = None
    model: str | None = Field(default=None, max_length=120)
    voice: str | None = Field(default=None, max_length=120)
    custom_endpoint_id: str | None = Field(default=None, max_length=120)


class PipelineConfig(BaseModel):
    """Optional advanced LLM / STT / TTS overrides. Null fields → platform defaults."""

    model_config = ConfigDict(extra="forbid")

    llm: LlmSelection | None = None
    stt: SttSelection | None = None
    tts: TtsSelection | None = None


class SpeechConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    responsiveness: int = Field(default=5, ge=0, le=10)
    interruption_sensitivity: int = Field(default=5, ge=0, le=10)
    silence_reminder_interval: int = Field(default=5, ge=3, le=10)
    # Catalog ambient id; worker maps to LiveKit BuiltinAudioClip.
    ambient_sound: str | None = Field(default=None, max_length=40)


class CallConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voice_mail_detection: bool = False
    end_call_after_silence: int | None = Field(default=None, ge=3)
    ringing_duration: int | None = Field(default=None, ge=3)
    media_encryption: str | None = Field(default=None, max_length=40)


class EscalationTriggerConditions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_asks_for_human: bool = False
    anger_or_frustration_detected: bool = False
    query_is_beyond_agent_scope: bool = False
    payment_dispute_raised: bool = False
    legal_compliance_topic: bool = False


_TRANSFER_TARGET = re.compile(
    r"\+[1-9]\d{6,14}"  # E.164
    r"|tel:\+?[0-9*#]{3,32}"
    r"|sip:[^\s<>\"]+@[^\s<>\"]+"
)


class EscalationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enable_escalation: bool = False
    trigger_conditions: EscalationTriggerConditions | None = None
    # Where request_human_handoff sends the caller with SIP REFER: an E.164
    # number, or a tel: or sip: URI (sip: reaches a desk phone or softphone
    # without a carrier, e.g. a second Linphone account when self-hosting).
    call_transfer_number: str | None = Field(default=None, max_length=200)
    handoff_message: str | None = Field(default=None, max_length=600)
    email_addresses: list[EmailStr] = Field(default_factory=list)

    @field_validator("call_transfer_number")
    @classmethod
    def _transfer_target(cls, value: str | None) -> str | None:
        value = (value or "").strip()
        if not value:
            return None
        if _TRANSFER_TARGET.fullmatch(value):
            return value

        raise ValueError(
            "Use an E.164 number such as +2348031234567, or a tel: or sip: URI."
        )


class CallSecurityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sensitive_data_masking: bool = False
    post_call_data_extraction: bool = False


class SubAgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    system_prompt: str = Field(default="", max_length=8000)
    tools: list[str] = Field(default_factory=list)
    knowledge_source_ids: list[UUID] = Field(default_factory=list)


class VoiceAgentConfig(BaseModel):
    """Validated voice-agent configuration.

    Values are non-executable data. Provider credentials must not appear here.
    This schema is mirrored (Django-free) by the voice worker; keep both in
    sync.
    """

    model_config = ConfigDict(extra="forbid")

    greeting: str = Field(min_length=1, max_length=600)
    # Speech-provider language code (en, en-US…). STT and TTS receive it as-is,
    # so it must be a code the chosen models list (see provider_catalog).
    # ``locale`` is the caller's regional variant and only shapes the prompt:
    # en-NG adds Nigerian English / Pidgin guidance.
    language: str = Field(default=DEFAULT_LANGUAGE, max_length=20)
    locale: str | None = Field(default=DEFAULT_LOCALE, max_length=20)
    # Legacy LLM model string; prefer ``pipeline.llm``. Empty → platform default.
    model: str = Field(default="", max_length=120)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    # Legacy TTS voice; prefer ``pipeline.tts.voice``.
    voice: str | None = Field(default=None, max_length=120)
    system_prompt: str | None = Field(default=None, max_length=8000)
    # voice | text | both — Simulation UI and worker I/O follow this.
    mode: Literal["voice", "text", "both"] = "voice"
    tools: list[str] = Field(default_factory=list)
    # Named ToolDefinition bindings from apps.integrations (source-bound).
    integration_tools: list[str] = Field(default_factory=list)
    knowledge_source_ids: list[UUID] = Field(default_factory=list)
    sub_agents: list[SubAgentConfig] = Field(default_factory=list)
    default_queue_id: UUID | None = None
    max_call_seconds: int = Field(default=600, ge=30, le=3600)
    # When org requires recording, publish checklist enforces disclosure.
    recording_required: bool = False
    # Sim sessions: optional egress (default off to save storage).
    simulation_recording: bool = False

    pipeline: PipelineConfig | None = None
    welcome_config: WelcomeConfig | None = None
    transcription_config: TranscriptionConfig | None = None
    speech_config: SpeechConfig | None = None
    call_config: CallConfig | None = None
    escalation_config: EscalationConfig | None = None
    call_security_config: CallSecurityConfig | None = None
    recording_disclosure: str | None = Field(default=None, max_length=600)
    read_recording_disclosure: bool = False
    # Know a returning customer's earlier conversations (customers/services/memory).
    remember_conversations: bool = True

    def validate_tools(self) -> None:
        unknown = set(self.tools) - APPROVED_TOOL_NAMES
        if unknown:
            raise ValueError(f"Unsupported tools: {sorted(unknown)}")

        # A sub-agent may use platform tools and the agent's own integrations.
        known = APPROVED_TOOL_NAMES | set(self.integration_tools)
        for sub in self.sub_agents:
            unknown = set(sub.tools) - known
            if unknown:
                raise ValueError(
                    f"Sub-agent {sub.name!r} has unsupported tools: {sorted(unknown)}"
                )


class ProviderCatalogOutput(Schema):
    defaults: dict
    llm: dict
    stt: dict
    tts: dict
    ambient: list[dict]
    custom_endpoints: list[dict] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Public configuration API
# ---------------------------------------------------------------------------


class VoiceAgentCreateInput(Schema):
    contact_centre_id: UUID
    name: str = Field(min_length=1, max_length=120)


class VoiceAgentVersionCreateInput(Schema):
    config: dict


class VoiceAgentVersionRead(Schema):
    id: UUID
    version: int
    status: str
    config: dict
    published_at: datetime | None = None


class VoiceAgentRead(Schema):
    id: UUID
    name: str
    status: str
    active_version_id: UUID | None = None
    contact_centre_id: UUID | None = None
    # Hydrated in control._hydrate_agent_read (sync service) — do not query here
    # (async views cannot run sync ORM in Schema resolvers).
    latest_version_id: UUID | None = None
    latest_config: dict | None = None
    # Sent to API keys only.
    live_version: int | None = None


class PublicVoiceAgentRead(Schema):
    """All an API key may see of an agent: never its instructions."""

    id: UUID
    name: str
    status: str
    live_version: int | None = None


class StartSimulationSessionInput(Schema):
    version_id: UUID | None = None
    # Pretend to call from this number, so caller verification can match a
    # real customer. Leave empty for an anonymous test call.
    caller_number: str = Field(default="", max_length=32)


class StartSimulationSessionOutput(Schema):
    token: str
    room_name: str
    media_url: str
    voice_agent_version_id: UUID
    provider_call_id: str


class EndSimulationSessionInput(Schema):
    provider_call_id: str = Field(min_length=1, max_length=255)
    reason: str = Field(default="designer_ended", max_length=120)


class EndSimulationSessionOutput(Schema):
    status: str
    voice_session_id: UUID | None = None
    interaction_id: UUID | None = None


class ChatTestInput(Schema):
    # Empty only when a photo or voice note is sent on its own.
    message: str = Field(default="", max_length=4000)
    thread_id: str | None = Field(default=None, max_length=120)
    version_id: UUID | None = None
    # Verify as this caller (a real identity check); empty simulates a pass.
    caller_number: str = Field(default="", max_length=32)
    # Who the agent is calling, for agents that make calls: fills {{name}} etc.
    details: dict[str, str] = Field(default_factory=dict, max_length=30)


class ChatTestOutput(Schema):
    thread_id: str
    reply: str
    messages: list[dict]
    voice_agent_version_id: UUID
    # The model that answered: the agent's own, or the platform default when
    # the API has no key for the agent's provider.
    model: str = ""
    simulation: bool = True


class ScenarioGroupCreateInput(Schema):
    name: str = Field(min_length=1, max_length=120)
    scenarios: list[dict]


class ScenarioGroupRead(Schema):
    id: UUID
    name: str
    scenarios: list[dict]
    is_builtin: bool


class PublishChecklistInput(Schema):
    config: dict


class PublishChecklistOutput(Schema):
    ready: bool
    required: list[dict]
    warnings: list[dict]


class RefinePromptInput(Schema):
    current_prompt: str = Field(default="", max_length=8000)
    instruction: str = Field(min_length=1, max_length=2000)
    # Rewrite only this part, which must appear in ``current_prompt``.
    passage: str | None = Field(default=None, max_length=8000)
    enabled_tools: list[str] = Field(default_factory=list, max_length=200)


class RefinePromptOutput(Schema):
    system_prompt: str
    passage: str | None = None
    draft_only: bool = True
    message: str = ""


class DeriveScenarioInput(Schema):
    interaction_id: UUID
    name: str = Field(default="", max_length=120)


class ScenariosExportOutput(Schema):
    yaml: str
    content_type: str = "application/x-yaml"


# ---------------------------------------------------------------------------
# Internal worker API
# ---------------------------------------------------------------------------


class SipCallInput(Schema):
    """Attributes the media server puts on the SIP participant."""

    call_id: str = Field(min_length=1, max_length=255)
    trunk_id: str = Field(min_length=1, max_length=255)
    trunk_phone_number: str = Field(min_length=1, max_length=40)
    from_number: str = Field(default="", max_length=40)


class OutboundCallInput(Schema):
    """From the metadata of a dispatch the dialler made."""

    attempt_id: UUID
    channel_connection_id: UUID
    phone_number: str = Field(min_length=1, max_length=40)


class DialOutcomeInput(Schema):
    attempt_id: UUID
    status: Literal["answered", "busy", "no_answer", "failed"]
    sip_status_code: int = 0


class CallOutcomeInput(Schema):
    """What happened on a call a person placed. ``ended`` follows ``answered``."""

    outcome: Literal["answered", "busy", "no_answer", "failed", "cancelled", "ended"]


class SessionInitializeInput(Schema):
    outbound: OutboundCallInput | None = None
    sip: SipCallInput | None = None
    provider_connection_id: str
    provider_call_id: str
    room_name: str = Field(min_length=1, max_length=255)
    language: str | None = None
    voice_agent_version_id: UUID | None = None
    voice_agent_id: UUID | None = None
    simulation: bool = False
    caller_number: str = Field(default="", max_length=32)  # simulations only


class SessionInitializeOutput(Schema):
    interaction_id: UUID
    voice_session_id: UUID
    organisation_id: UUID
    voice_agent_version_id: UUID
    config: dict
    allowed_tools: list[str]
    unverified_tools: list[str]
    verified_tools: list[str]
    customer_verified: bool
    # Digits to collect from the keypad for an identity check. 0: none.
    keypad_digits: int = 0
    greeting: str
    language: str
    model: str = ""
    noise_cancellation: str = "BVCTelephony"
    # name, description and JSON schema of each bound integration tool.
    integration_tool_specs: list[dict] = Field(default_factory=list)


class VerifyIdentityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voice_session_id: UUID
    # Blank to begin: a code is texted, or the agent is told what to ask for.
    factor: str = Field(default="", max_length=120)
    method: str = Field(default="factor", max_length=40)
    idempotency_key: str = Field(min_length=1, max_length=255)


class VerifyIdentityOutput(Schema):
    status: Literal[
        "verified",
        "failed",
        "locked_out",
        "not_recognised",
        "unavailable",
        "code_sent",
        "number_needed",
        "code_expired",
    ]
    attempts_remaining: int
    message: str = ""
    # Once verified: what the agent may now know about earlier conversations.
    background: str = ""


class KnowledgeSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voice_session_id: UUID
    query: str = Field(min_length=1, max_length=500)
    idempotency_key: str = Field(min_length=1, max_length=255)
    # The sub-agent now handling the call; searches its sources if it has any.
    sub_agent: str = Field(default="", max_length=80)


class KnowledgeMatch(Schema):
    document_id: str
    title: str
    snippet: str


class KnowledgeSearchOutput(Schema):
    query: str
    matches: list[KnowledgeMatch]


class SupportCaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voice_session_id: UUID
    reference: str | None = Field(default=None, max_length=64)
    subject: str | None = Field(default=None, max_length=255)
    idempotency_key: str = Field(min_length=1, max_length=255)


class SupportCaseOutput(Schema):
    reference: str
    subject: str
    status: str
    created_via: str
    # What the agent may say about it.
    message: str = ""


class HandoffInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voice_session_id: UUID
    queue_id: UUID | None = None
    reason: str = Field(default="", max_length=255)


class HandoffOutput(Schema):
    status: Literal["AGENT_RESERVED", "OVERFLOW", "rejected"]
    queue_id: UUID | None = None
    fallback_message: str = ""
    assignment_id: UUID | None = None
    reserved_agent_id: UUID | None = None


class LiveLineInput(BaseModel):
    """One final line of a call in progress, for Ask Kora's live view (AK06)."""

    model_config = ConfigDict(extra="forbid")

    role: str = Field(min_length=1, max_length=20)
    text: str = Field(min_length=1, max_length=4000)
    # Unix time the line was spoken.
    spoken_at: float | None = None


class SessionEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: str = Field(min_length=1, max_length=100)
    source_event_id: str = Field(min_length=1, max_length=255)
    occurred_at: datetime | None = None
    payload: dict = Field(default_factory=dict)


class TriageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voice_session_id: UUID
    transcript: str = Field(min_length=1, max_length=4000)
    history: str = Field(default="", max_length=4000)


class TriageOutput(Schema):
    route: str
    confidence: float
    source: str


class SessionEndInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=120)


class SessionEndOutput(Schema):
    voice_session_id: UUID
    status: str


class VoiceToolRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voice_session_id: UUID
    tool_name: str = Field(min_length=1, max_length=120)
    idempotency_key: str = Field(min_length=1, max_length=255)
    payload: dict = Field(default_factory=dict)


# --- Agent Studio (S30/S31) -------------------------------------------------------


class VersionOut(Schema):
    id: UUID
    version: int
    status: str
    config: dict
    published_at: datetime | None = None
    updated_at: datetime | None = None


class StudioStateOut(Schema):
    draft: VersionOut | None = None
    live: VersionOut | None = None
    changes_ahead: int
    draft_hash: str | None = None
    live_hash: str | None = None
    saved: bool | None = None


class DraftIn(Schema):
    config: dict
    base_hash: str | None = None


class RollbackIn(Schema):
    version: str = Field(min_length=1, max_length=64)
    acknowledgement: str = ""


class LintIn(Schema):
    config: dict


class Assertions(Schema):
    outcome: Literal["resolved", "handoff"] | None = None
    must_call: list[str] = Field(default_factory=list)
    must_not_call: list[str] = Field(default_factory=list)
    idv_state: Literal["verified", "not_verified"] | None = None
    max_turns: int | None = Field(default=None, ge=1, le=10)
    banned_phrases: list[str] = Field(default_factory=list)


class ScenarioIn(Schema):
    name: str | None = Field(default=None, max_length=120)
    persona: str | None = Field(default=None, max_length=2000)
    goal: str | None = Field(default=None, max_length=2000)
    opening: str | None = Field(default=None, max_length=2000)
    expectation: str | None = Field(default=None, max_length=2000)
    script: list[str] | None = None
    assertions: Assertions | None = None
    critical: bool | None = None
    judge_enabled: bool | None = None
    template: str | None = None


class ScenarioOut(Schema):
    id: UUID
    name: str
    persona: str
    goal: str
    opening: str
    expectation: str
    script: list
    assertions: dict
    critical: bool
    judge_enabled: bool
    source: str
    source_interaction_id: UUID | None = None
    created_at: datetime


class DeriveIn(Schema):
    interaction_id: UUID
    name: str = Field(default="", max_length=120)


class SuiteRunIn(Schema):
    mode: Literal["text", "audio"] = "text"


class SuiteSettingsIn(Schema):
    publish_requires_all_pass: bool
