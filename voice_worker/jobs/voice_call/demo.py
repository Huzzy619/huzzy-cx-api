"""A visitor's call on the public home page.

It is a browser test call with three differences: it starts in the voice the
visitor chose, they can change it while they talk, and it never runs longer
than the platform allows, whatever the agent's own limit is.

Only the platform can start one: ``demo`` comes with the job, never from the
room. The visitor sends our short name for a voice and it is looked up here, so
no other voice can be used.
"""

import logging
from dataclasses import dataclass, field
from typing import Any

from livekit import rtc

from voice_worker.builders.tools.language import provider_instances
from voice_worker.config.schemas import AgentConfig, PipelineConfig, TtsSelection

logger = logging.getLogger(__name__)

SET_VOICE_METHOD = "kora.demo.voice"
# The voices on offer belong to this provider. A backup from another one keeps
# its own voice, because it would refuse these.
VOICE_PROVIDER_MODULE = "livekit.plugins.cartesia"


@dataclass(frozen=True)
class DemoCall:
    voice: str
    max_call_seconds: int
    voices: dict[str, str] = field(default_factory=dict)

    @property
    def voice_id(self) -> str | None:
        return self.voices.get(self.voice)


def demo_call(metadata: dict[str, Any]) -> DemoCall | None:
    """The demo options of this job, or None for any other call."""

    demo = metadata.get("demo")
    if not isinstance(demo, dict):
        return None

    return DemoCall(
        voice=str(demo["voice"]),
        max_call_seconds=int(demo["max_call_seconds"]),
        voices=dict(demo["voices"]),
    )


def apply_demo(config: AgentConfig, demo: DemoCall) -> None:
    """Set this call's voice and time limit. The published agent is unchanged."""

    config.max_call_seconds = min(config.max_call_seconds, demo.max_call_seconds)

    if demo.voice_id is None:
        return

    pipeline = config.pipeline or PipelineConfig()
    speech = pipeline.tts or TtsSelection(provider="cartesia")
    config.pipeline = pipeline.model_copy(
        update={"tts": speech.model_copy(update={"voice": demo.voice_id})}
    )


def set_voice(speech: Any, voice_id: str) -> bool:
    """Use another voice from the next sentence. False if nothing took it."""

    changed = False
    for instance in provider_instances(speech):
        if type(instance).__module__.startswith(VOICE_PROVIDER_MODULE):
            instance.update_options(voice=voice_id)
            changed = True

    return changed


def let_visitor_change_voice(room: rtc.Room, session: Any, demo: DemoCall) -> None:
    async def on_set_voice(data: rtc.RpcInvocationData) -> str:
        voice_id = demo.voices.get(str(data.payload).strip())
        if voice_id is None:
            raise rtc.RpcError(1500, "That voice is not available.")
        if not set_voice(session.tts, voice_id):
            raise rtc.RpcError(1501, "The voice could not be changed.")

        return "ok"

    room.local_participant.register_rpc_method(SET_VOICE_METHOD, on_set_voice)
