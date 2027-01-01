"""Context the desk shows before and after accept (S17: SPACE-10/30, INT-33)."""

from typing import Any

from apps.interactions.models import VerificationChallenge
from apps.voice_agents.models import VoiceSession

REASON_KEYS = ("handoff_reason", "reason", "exit_reason")


def handoff_reason(trace: list[dict[str, Any]]) -> str | None:
    """The latest handoff reason the AI gave, as words ("refund over ai limit")."""

    for entry in reversed(trace or []):
        for key in REASON_KEYS:
            value = entry.get(key) if isinstance(entry, dict) else None
            if isinstance(value, str) and value.strip():
                return value.strip().replace("_", " ")

    return None


def summary_line(trace: list[dict[str, Any]]) -> str | None:
    """One line of what the AI already did: the latest step that carries a summary."""

    for entry in reversed(trace or []):
        value = entry.get("summary") if isinstance(entry, dict) else None
        if isinstance(value, str) and value.strip():
            return value.strip()[:200]
    return None


async def verification_state(interaction) -> str:
    """Never a bare boolean: cleared · by_number · pending · failed · unknown."""

    if interaction.customer_verified:
        return "cleared"

    if await VoiceSession.objects.filter(
        interaction_id=interaction.id,
        authentication_status=VoiceSession.AuthenticationStatus.BY_NUMBER,
    ).aexists():
        return "by_number"

    latest = await (
        VerificationChallenge.objects.filter(interaction_id=interaction.id)
        .order_by("-created_at")
        .afirst()
    )
    if latest is None:
        return "unknown"
    if latest.status == VerificationChallenge.Status.VERIFIED:
        return "cleared"
    if latest.status == VerificationChallenge.Status.PENDING:
        return "pending"

    return "failed"
