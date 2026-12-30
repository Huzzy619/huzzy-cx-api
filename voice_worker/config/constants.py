"""Defaults and shared constants for worker-side builders."""

from voice_worker.config.provider_catalog import (
    AMBIENT_IDS,
    DEFAULT_LLM_MODEL,
    DEFAULT_LLM_PROVIDER,
    DEFAULT_STT_PROVIDER,
    DEFAULT_TTS_PROVIDER,
)
from voice_worker.config.provider_catalog import (
    DEFAULT_STT_MODEL as CATALOG_STT_MODEL,
)
from voice_worker.config.provider_catalog import (
    DEFAULT_TTS_MODEL as CATALOG_TTS_MODEL,
)

# Legacy Inference-style strings (compat for logs / older code paths).
DEFAULT_LLM = f"{DEFAULT_LLM_PROVIDER}/{DEFAULT_LLM_MODEL}"
DEFAULT_LLM_FALLBACK = DEFAULT_LLM
DEFAULT_STT_MODEL = f"{DEFAULT_STT_PROVIDER}/{CATALOG_STT_MODEL}"
DEFAULT_TTS_MODEL = f"{DEFAULT_TTS_PROVIDER}/{CATALOG_TTS_MODEL}"

# Tool ids shared with the platform allow-list.
TOOL_KNOWLEDGE = "search_approved_knowledge"
TOOL_VERIFY_IDENTITY = "verify_caller_identity"
TOOL_GET_SUPPORT_CASE = "get_support_case"
TOOL_RAISE_TICKET = "raise_ticket"
TOOL_RECALL = "recall_past_conversations"
TOOL_HANDOFF = "request_human_handoff"
TOOL_END_INTERACTION = "end_interaction"
TOOL_TRANSFER_SUBAGENT = "transfer_to_subagent"
TOOL_SWITCH_LANGUAGE = "switch_language"

# Consecutive tool calls in one turn before the agent must answer. LiveKit's
# default is 3, which cuts off chains like verify -> look up -> act.
MAX_TOOL_STEPS = 6

# Catalog ambient ids (see provider_catalog.AMBIENT).
AMBIENT_SOUND_CLIPS = tuple(sorted(AMBIENT_IDS))
