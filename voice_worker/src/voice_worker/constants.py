"""Defaults and shared constants for worker-side builders."""

DEFAULT_LLM = "openai/gpt-4o-mini"
DEFAULT_LLM_FALLBACK = "google/gemini-2.5-flash"
DEFAULT_STT_MODEL = "deepgram/nova-3:en"
DEFAULT_TTS_MODEL = "cartesia/sonic-3"
DEFAULT_TTS_VOICE = "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"

# Tool ids shared with the platform allow-list.
TOOL_KNOWLEDGE = "search_approved_knowledge"
TOOL_VERIFY_IDENTITY = "verify_caller_identity"
TOOL_GET_SUPPORT_CASE = "get_support_case"
TOOL_HANDOFF = "request_human_handoff"
TOOL_END_INTERACTION = "end_interaction"

# LiveKit BuiltinAudioClip names -> worker constant names.
AMBIENT_SOUND_CLIPS = ("keyboard_typing", "keyboard_typing2", "office", "crowd")
