"""NL prompt refine for draft voice-agent configs (never auto-publishes)."""

from collections.abc import Sequence

from apps.ai_core import (
    LlmUnavailable,
    build_chat_model,
    chat_model_configured,
    message_text,
)
from apps.ai_core.usage import ai_job
from apps.common.db import release_db_connection
from apps.common.exceptions import ServiceUnavailableError, ValidationError
from apps.voice_agents.prompting import DEFAULT_SYSTEM_PROMPT_TEMPLATE

# The same limit the saved config has (VoiceAgentConfig.system_prompt).
PROMPT_MAX = 8000
_TOO_LONG = "The suggestion is too long. Try improving one section instead."

_REFINE_SYSTEM = """You edit the instructions of a contact-centre voice agent for the business that owns it.

Make the change they ask for and nothing else:
- Copy every line the request does not affect word for word, including its headings, order and Markdown style.
- Keep every existing rule about verification, privacy, approvals, money and handover, unless the request names that rule.
- Write short, plain sentences a new member of staff would understand.
- Use Markdown "#" headings and "-" bullets where the text already does.

Tools:
- Name a tool only if it is already in the text or listed as on, spelled exactly as given.
- Never invent a tool, price, policy, phone number or any other fact.

The platform adds its own general rules for voice output, conversation flow and tool use. Do not add those.

Return only the edited text: no code fences, no commentary."""  # noqa: E501


@ai_job("refine_instructions")
async def refine_prompt(
    *,
    current_prompt: str,
    instruction: str,
    passage: str | None = None,
    enabled_tools: Sequence[str] = (),
) -> dict:
    """Suggest an edit to the whole prompt, or to one ``passage`` of it.

    With a passage, ``system_prompt`` comes back unchanged and ``passage``
    holds its replacement. Requires a configured chat model.
    """

    if not str(instruction or "").strip():
        raise ValidationError("instruction is required.")

    current = str(current_prompt or "").strip()

    if passage is not None and (
        not passage.strip() or passage not in str(current_prompt or "")
    ):
        raise ValidationError("That part of the instructions has changed. Try again.")

    if not chat_model_configured():
        raise ServiceUnavailableError(
            "Suggestions aren't available right now. You can still edit the "
            "instructions yourself."
        )

    user = (
        f"Current instructions:\n{current or DEFAULT_SYSTEM_PROMPT_TEMPLATE}\n\n"
        f"Tools that are on: {', '.join(enabled_tools) or 'none given'}\n\n"
        f"Request:\n{instruction.strip()}\n"
    )

    if passage is not None:
        user += (
            "\nRewrite only the passage below. Return only its replacement.\n"
            f"Passage to rewrite:\n{passage}\n"
        )

    try:
        from langchain_core.messages import HumanMessage, SystemMessage

        llm = build_chat_model(temperature=0.3, timeout=45)
        await release_db_connection()

        response = await llm.ainvoke(
            [
                SystemMessage(content=_REFINE_SYSTEM),
                HumanMessage(content=user),
            ]
        )

        suggested = message_text(response)
    except LlmUnavailable as exc:
        raise ServiceUnavailableError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise ServiceUnavailableError(
            "Could not refine prompt right now. Try again or edit manually."
        ) from exc

    if not suggested:
        raise ValidationError("Model returned an empty prompt.")

    # Strip accidental fences if the model ignores instructions.
    if suggested.startswith("```"):
        lines = suggested.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        suggested = "\n".join(lines).strip()

    current_length = len(str(current_prompt or ""))
    kept_length = 0 if passage is None else current_length - len(passage)
    if kept_length + len(suggested) > PROMPT_MAX:
        raise ValidationError(_TOO_LONG)

    return {
        "system_prompt": suggested if passage is None else current_prompt,
        "passage": None if passage is None else suggested,
        "draft_only": True,
        "message": "Review the suggested changes.",
    }
