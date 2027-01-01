"""First spoken turn for a voice session (LiveKit ``on_enter`` owner)."""

from typing import Any

from voice_worker.config.schemas import AgentConfig


async def speak_welcome(session: Any, config: AgentConfig) -> None:
    """Deliver the first spoken turn. Sole owner of welcome/greeting speech."""

    welcome = config.welcome_config
    if welcome is None or welcome.user_speak_first:
        return

    spoken = (welcome.message or config.greeting or "").strip()
    if spoken:
        await session.say(spoken)
    else:
        await session.generate_reply(
            instructions="Greet the caller with a warm welcome."
        )
