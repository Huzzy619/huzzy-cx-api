"""NL prompt refine for draft voice-agent configs (never auto-publishes)."""

from __future__ import annotations

from django.conf import settings

from apps.common.exceptions import ServiceUnavailableError, ValidationError


async def refine_prompt(*, current_prompt: str, instruction: str) -> dict:
    """Return a suggested system_prompt. Requires OPENAI_API_KEY or raises 503."""

    if not str(instruction or "").strip():
        raise ValidationError("instruction is required.")
    current = str(current_prompt or "").strip()
    api_key = getattr(settings, "OPENAI_API_KEY", "") or ""
    if not api_key:
        raise ServiceUnavailableError(
            "Prompt refine requires OPENAI_API_KEY on the API. "
            "Set the key, or edit the system prompt manually."
        )

    import httpx

    system = (
        "You refine contact-centre voice agent system prompts. "
        "Return only the improved system prompt text, no markdown fences or commentary. "
        "Keep it under 4000 characters. Preserve safety and escalation intent."
    )
    user = (
        f"Current system prompt:\n{current or '(empty)'}\n\n"
        f"Instruction:\n{instruction.strip()}\n"
    )
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            response = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": "gpt-4o-mini",
                    "temperature": 0.3,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                },
            )
        response.raise_for_status()
        suggested = response.json()["choices"][0]["message"]["content"].strip()
    except Exception as exc:  # noqa: BLE001
        raise ServiceUnavailableError(
            "Could not refine prompt right now. Try again or edit manually."
        ) from exc

    if not suggested:
        raise ValidationError("Model returned an empty prompt.")
    return {
        "system_prompt": suggested[:8000],
        "draft_only": True,
        "message": "Suggestion only — save a new draft version to apply; never auto-publishes.",
    }
