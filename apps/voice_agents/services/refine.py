"""NL prompt refine for draft voice-agent configs (never auto-publishes)."""

from apps.ai_core import (
    LlmUnavailable,
    build_chat_model,
    chat_model_configured,
    message_text,
)
from apps.common.db import release_db_connection
from apps.common.exceptions import ServiceUnavailableError, ValidationError
from apps.voice_agents.prompting import DEFAULT_SYSTEM_PROMPT_TEMPLATE

_REFINE_SYSTEM = """You refine contact-centre voice agent system prompts for LiveKit voice agents.

Return only the improved system prompt text — no markdown fences, no commentary.

The platform will automatically append Output rules, Conversational flow, Tools guidance,
and Guardrails at runtime. Do NOT include those platform sections in your output.

The tenant prompt should contain only:
1. Identity — start with "You are…" (name, role, responsibilities).
2. Goal — a Markdown "# Goal" section with what success looks like.
3. Optional domain policy — products, escalation preferences, tone as observable speech patterns
   (not vague traits like "be friendly").

Rules:
- Keep it under 4000 characters.
- Use Markdown headings where helpful.
- Preserve safety and escalation intent from the current prompt and the user's instruction.
- Prefer concise, voice-ready guidance (one question at a time, no invented account data).
- Do not invent tool names the user did not mention.
"""  # noqa


async def refine_prompt(*, current_prompt: str, instruction: str) -> dict:
    """Return a suggested system_prompt. Requires a configured chat model."""

    if not str(instruction or "").strip():
        raise ValidationError("instruction is required.")
    current = str(current_prompt or "").strip()
    if not chat_model_configured():
        raise ServiceUnavailableError(
            "Prompt refine requires a chat model. Set AI_MODEL and one of "
            "OPENAI_API_KEY, ANTHROPIC_API_KEY, or GOOGLE_API_KEY "
            "(or edit the system prompt manually)."
        )

    user = (
        f"Example structure (for reference only):\n{DEFAULT_SYSTEM_PROMPT_TEMPLATE}\n\n"
        f"Current system prompt:\n{current or '(empty)'}\n\n"
        f"Instruction:\n{instruction.strip()}\n"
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
    return {
        "system_prompt": suggested[:8000],
        "draft_only": True,
        "message": (
            "Suggestion only — save a new draft version to apply; never auto-publishes."
        ),
    }
