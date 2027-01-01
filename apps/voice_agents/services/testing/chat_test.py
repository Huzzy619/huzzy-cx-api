"""Included HTTP chat test against a draft or published voice agent version.

The agent answers with its own model and tools, like a call in text mode:
see ``text_tools`` for what each tool does in a test.
"""

import logging
import uuid

from apps.ai_core import chat_model_configured, resolve_model_name
from apps.ai_core.usage import ai_job
from apps.common.db import atomic_core, release_db_connection
from apps.common.exceptions import ServiceUnavailableError, ValidationError
from apps.common.phone import require_phone
from apps.voice_agents.models import ChatTestThread, VoiceAgent
from apps.voice_agents.services.sessions.call_variables import (
    apply_call_variables,
    person_details,
)
from apps.voice_agents.services.sessions.facade import resolve_version_for_simulation
from apps.voice_agents.services.testing.chat_test_files import (
    SentFile,
    check_files,
    keep_photos,
    read_files,
    with_photos,
)

logger = logging.getLogger(__name__)


def _model_history(*, system: str, stored: list[dict]) -> list[dict]:
    """The stored thread as model messages, tool calls included.

    Consecutive tool rows came from one model reply, so they are replayed as
    one assistant message with tool calls followed by their results.
    """

    import json

    history: list[dict] = [{"role": "system", "content": system}]
    pending: list[dict] = []

    def flush() -> None:
        if not pending:
            return

        history.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"name": r["name"], "args": r.get("input") or {}, "id": r["id"]}
                    for r in pending
                ],
            }
        )

        history.extend(
            {
                "role": "tool",
                "content": json.dumps(r.get("output") or {}, default=str),
                "tool_call_id": r["id"],
            }
            for r in pending
        )

        pending.clear()

    for row in stored:
        role = row.get("role")
        if role == "tool" and row.get("id") and row.get("name"):
            pending.append(row)
            continue

        flush()

        if role in {"user", "assistant"} and row.get("content"):
            history.append({"role": role, "content": row["content"]})

    flush()
    return history


def _with_person(config: dict, details: dict | None, phone_number: str) -> dict:
    """The config a call to this person would get, placeholders filled."""

    known = {key: value for key, value in (details or {}).items() if value.strip()}
    values = person_details(known, phone_number=phone_number) if known else {}
    return apply_call_variables(config, values)


def _opening_section(greeting: str) -> str:
    """The greeting is shown, not sent, so the model is told it was said."""

    if not greeting.strip():
        return ""
    return f"\n\n# Already said\nYou opened this conversation with: {greeting}"


async def _llm_reply(
    *,
    organisation_id,
    config: dict,
    stored: list[dict],
    message: str,
    photos: list[dict] | None = None,
    caller_number: str = "",
) -> tuple[str | None, list[dict], str]:
    """The agent's reply, the tool rows it produced, and the model used."""

    from apps.voice_agents.prompting import compose_prompt_from_config
    from apps.voice_agents.services.sessions.call_clock import local_now, with_clock
    from apps.voice_agents.services.testing import suite_engine
    from apps.voice_agents.services.testing.text_tools import (
        agent_turn,
        answer_as,
        load_toolbox,
    )
    from apps.voice_agents.tools import compose_subagent

    model = suite_engine.agent_model_name(config)
    scripted = suite_engine.scripted_enabled(config)
    if not scripted and not chat_model_configured(model=model):
        return None, [], ""

    config = with_clock(config, await local_now(organisation_id=organisation_id))
    toolbox = await load_toolbox(organisation_id=organisation_id, config=config)
    config = await answer_as(toolbox, caller_number)
    # Chat test is text modality even when the agent is voice-capable.
    system = compose_prompt_from_config(config).for_mode("text")
    system += _opening_section(config.get("greeting") or "")
    for row in stored:
        if row.get("role") != "tool":
            continue

        output = row.get("output") or {}
        if (
            row.get("name") == "verify_caller_identity"
            and output.get("status") == "verified"
        ):
            toolbox.verified = True
            toolbox.customer_id = str(output.get("customer_id") or "")

        if row.get("name") == "transfer_to_subagent" and output.get("sub_agent"):
            try:
                system = compose_subagent(config, output["sub_agent"])[
                    "system_prompt_text"
                ]
                toolbox.sub_agent = output["sub_agent"]
            except ValidationError:
                pass  # the sub-agent was renamed since; keep the main prompt

    history = _model_history(system=system, stored=stored)
    said = [{"type": "text", "text": message}, *photos] if photos else message
    history.append({"role": "user", "content": said})

    try:
        agent = suite_engine.agent_model(config)
        await release_db_connection()  # agent_turn also releases before each model call

        async with ai_job("agent_try_out", organisation_id=organisation_id):
            turn = await agent_turn(agent, history, toolbox)
    except Exception:  # noqa: BLE001
        logger.exception("Chat test LLM reply failed")
        return None, [], ""

    used = "scripted" if scripted else resolve_model_name(model)
    return turn.reply or None, turn.tool_rows, used


async def run_chat_test(
    *,
    voice_agent: VoiceAgent,
    message: str,
    thread_id: str | None = None,
    version_id=None,
    caller_number: str = "",
    details: dict[str, str] | None = None,
    files: list[SentFile] | None = None,
) -> dict:
    """Send one message to the agent in the studio's chat test.

    The thread follows the version being tested, so switching version keeps the
    messages so far. Pictures and the new turns are saved only after the model has
    answered, so a failed message can be sent again.
    """

    if not message.strip() and not files:
        raise ValidationError("message is required.")

    check_files(files or [])
    caller = ""

    if caller_number.strip():
        caller = require_phone(
            caller_number, "caller_number must be a phone number with country code."
        )

    version, thread_key, history = await _open_thread(
        voice_agent_id=voice_agent.pk,
        thread_key=thread_id or str(uuid.uuid4()),
        version_id=version_id,
    )

    read = await read_files(files or [])
    said = "\n".join(part for part in [message.strip(), *read.words] if part)
    turn = {"role": "user", "content": said}

    reply, tool_rows, model = await _llm_reply(
        organisation_id=voice_agent.organisation_id,
        config=_with_person(version.config, details, caller),
        stored=await with_photos(voice_agent.pk, thread_key, history),
        message=said,
        photos=read.photos,
        caller_number=caller,
    )

    if not reply:
        # Nothing is stored: a made-up reply would say nothing about the agent.
        raise ServiceUnavailableError(
            "The AI model did not answer. Check AI_MODEL and its API key."
        )

    await keep_photos(voice_agent.pk, thread_key, len(history), read.photos)

    messages = await _append_turn(
        voice_agent_id=voice_agent.pk,
        thread_key=thread_key,
        turns=[turn, *tool_rows, {"role": "assistant", "content": reply}],
    )

    return {
        "thread_id": thread_key,
        "reply": reply,
        "messages": messages,
        "voice_agent_version_id": version.id,
        "model": model,
        "simulation": True,
    }


@atomic_core
def _open_thread(*, voice_agent_id, thread_key: str, version_id=None):
    voice_agent = VoiceAgent.objects.select_related("active_version").get(
        pk=voice_agent_id
    )
    version = resolve_version_for_simulation(
        voice_agent=voice_agent, version_id=version_id
    )
    thread, _ = ChatTestThread.objects.select_for_update().get_or_create(
        organisation_id=voice_agent.organisation_id,
        voice_agent=voice_agent,
        thread_key=thread_key,
        defaults={
            "voice_agent_version": version,
            "messages": [],
        },
    )

    if thread.voice_agent_version_id != version.id:
        thread.voice_agent_version = version
        thread.save(update_fields=["voice_agent_version", "updated_at"])

    return version, thread.thread_key, list(thread.messages or [])


@atomic_core
def _append_turn(*, voice_agent_id, thread_key: str, turns: list[dict]) -> list:
    thread = ChatTestThread.objects.select_for_update().get(
        voice_agent_id=voice_agent_id, thread_key=thread_key
    )
    thread.messages = [*(thread.messages or []), *turns]
    thread.save(update_fields=["messages", "updated_at"])

    return thread.messages
