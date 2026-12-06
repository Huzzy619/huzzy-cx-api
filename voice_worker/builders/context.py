"""Session-scoped context passed through the voice builder tree."""

from dataclasses import dataclass, field

from voice_worker.clients.kora_client import KoraClient
from voice_worker.config.schemas import AgentConfig


@dataclass
class HandoffState:
    """Shared by the tool, triage and silence handling of one call."""

    reserved: bool = False


@dataclass(frozen=True)
class VoiceAgentContext:
    organisation_id: str
    voice_session_id: str
    interaction_id: str
    config: AgentConfig
    client: KoraClient
    verified_tools: tuple[str, ...] = ()
    # "voice", "whatsapp" or empty; decides how the call is hung up.
    channel: str = ""
    # The agent dialled this call, so the other side has not answered yet.
    outbound: bool = False
    # name, description and JSON schema of each bound integration tool.
    integration_tool_specs: list[dict] = field(default_factory=list)
    handoff: HandoffState = field(default_factory=HandoffState)
