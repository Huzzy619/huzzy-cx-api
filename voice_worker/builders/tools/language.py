"""switch_language: change the language the agent hears and speaks mid-call.

Follows LiveKit's "Change Language" recipe: ``update_options(language=...)``
on the session's STT and TTS. A layer whose model works the language out for
itself (ElevenLabs Multilingual v2, OpenAI TTS) is left alone; telling it a
language is refused by the provider. Fallback and stream adapters are
unwrapped so every provider in the chain switches together.
"""

import logging
from typing import Any

from livekit.agents import RunContext, function_tool

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.pipeline.resolve import (
    PipelineConfigError,
    check_language,
    has_feature,
    resolve_pipeline,
)
from voice_worker.builders.tools.idempotency import idempotency_key
from voice_worker.config.constants import TOOL_SWITCH_LANGUAGE

logger = logging.getLogger(__name__)

LANGUAGE_SWITCHED = "voice.language_switched"
_WRAPPED = ("_stt_instances", "_tts_instances")
_INNER = ("wrapped_stt", "_stt", "_tts")


def provider_instances(component: Any) -> list[Any]:
    """The provider objects behind ``component``, adapters unwrapped."""

    if component is None:
        return []

    for attr in _WRAPPED:
        inner = getattr(component, attr, None)
        if inner:
            return [item for each in inner for item in provider_instances(each)]

    for attr in _INNER:
        inner = getattr(component, attr, None)
        if inner is not None and inner is not component:
            return provider_instances(inner)

    return [component]


def set_language(component: Any, language: str) -> int:
    """Switch every provider behind ``component``; how many accepted it."""

    switched = 0
    for instance in provider_instances(component):
        update = getattr(instance, "update_options", None)
        if update is None:
            continue

        try:
            update(language=language)
        except TypeError:
            continue  # this provider takes no language option
        except Exception:  # noqa: BLE001 - keep the call going on the others
            logger.exception("Could not switch %s to %s", instance, language)
            continue

        switched += 1

    return switched


def _unsupported(pipeline, language: str) -> list[str]:
    layers = []
    for layer, sel in (("stt", pipeline.stt), ("tts", pipeline.tts)):
        try:
            check_language(
                layer,
                sel.provider,
                sel.model,
                language,
                endpoint_id=sel.custom_endpoint_id,
            )
        except PipelineConfigError:
            layers.append(layer)

    return layers


def build_switch_language_tool(ctx: VoiceAgentContext) -> Any:
    pipeline = resolve_pipeline(ctx.config)
    told = {
        layer: has_feature(
            layer,
            sel.provider,
            sel.model,
            "language_param",
            endpoint_id=sel.custom_endpoint_id,
        )
        for layer, sel in (("stt", pipeline.stt), ("tts", pipeline.tts))
    }

    @function_tool(name=TOOL_SWITCH_LANGUAGE)
    async def switch_language(run_context: RunContext, language: str) -> dict:
        """Switch the language you listen and speak in.

        Use it when the caller asks for another language or keeps speaking
        one. Reply in that language from then on.

        Args:
            language: The language code, for example "fr", "es" or "yo".
        """

        code = (language or "").strip()
        if not code or code == "multi":
            return {"status": "unsupported", "language": code}

        refused = _unsupported(pipeline, code)
        if refused:
            return {
                "status": "unsupported",
                "language": code,
                "message": "This line cannot switch to that language. Carry on "
                "in the current language and offer a colleague if needed.",
            }

        session = run_context.session

        if told["stt"]:
            set_language(session.stt, code)
        if told["tts"]:
            set_language(session.tts, code)

        try:
            await ctx.client.record_event(
                voice_session_id=ctx.voice_session_id,
                event_type=LANGUAGE_SWITCHED,
                source_event_id=idempotency_key("language"),
                payload={"language": code},
            )
        except Exception:  # noqa: BLE001 - the switch already happened
            logger.exception("Could not record the language switch")

        return {
            "status": "switched",
            "language": code,
            "message": f"Now speak only {code} with the caller.",
        }

    return switch_language
