"""Voice agent configuration lifecycle and session services.

Facade re-exporting focused modules so existing imports stay stable.
"""

from apps.telephony.services.livekit_control import get_livekit_control
from apps.voice_agents.services.session_events import (
    end_voice_session,
    issue_session_worker_credential,
    record_voice_session_event,
)
from apps.voice_agents.services.session_init import (
    allowed_tools_for_session,
    archive_voice_agent,
    create_voice_agent,
    create_voice_agent_version,
    get_active_voice_agent,
    initialize_voice_session,
    publish_voice_agent_version,
    validate_voice_agent_version,
)
from apps.voice_agents.services.session_simulation import (
    SimulationSessionStart,
    resolve_version_for_simulation,
    start_simulation_session,
)
from apps.voice_agents.services.session_verification import (
    IdentityVerificationResult,
    mark_authentication_verified,
    verify_caller_identity,
)

__all__ = [
    "IdentityVerificationResult",
    "SimulationSessionStart",
    "allowed_tools_for_session",
    "archive_voice_agent",
    "create_voice_agent",
    "create_voice_agent_version",
    "end_voice_session",
    "get_active_voice_agent",
    "get_livekit_control",
    "initialize_voice_session",
    "issue_session_worker_credential",
    "mark_authentication_verified",
    "publish_voice_agent_version",
    "record_voice_session_event",
    "resolve_version_for_simulation",
    "start_simulation_session",
    "validate_voice_agent_version",
    "verify_caller_identity",
]
