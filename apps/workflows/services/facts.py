"""What a "Check something" step can ask about the conversation it runs for."""

from dataclasses import dataclass
from typing import Literal

from apps.interactions.models import Interaction


@dataclass(frozen=True)
class Fact:
    key: str
    label: str
    kind: Literal["boolean", "choice", "text", "number"]
    choices: tuple[tuple[str, str], ...] = ()


FACTS: tuple[Fact, ...] = (
    Fact(
        "verified",
        "Identity check",
        "boolean",
        (("true", "Passed"), ("false", "Not passed")),
    ),
    Fact(
        "channel", "Where", "choice", (("voice", "Phone call"), ("digital", "Messages"))
    ),
    Fact(
        "customer_known",
        "Customer",
        "boolean",
        (("true", "Known"), ("false", "Unknown")),
    ),
)


async def conversation_facts(*, organisation_id, interaction_id) -> dict:
    """The facts as they are now, or none when there is no such conversation."""

    if not interaction_id:
        return {}

    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    if interaction is None:
        return {}

    voice = interaction.channel == Interaction.Channel.VOICE
    return {
        "verified": interaction.customer_verified,
        "channel": "voice" if voice else "digital",
        "customer_known": interaction.customer_id is not None,
    }


def with_facts(facts: dict, state: dict) -> dict:
    """What the run already holds wins; a blank there counts as not known."""

    held = {
        key: value
        for key, value in state.items()
        if key not in facts or value not in ("", None)
    }
    return {**facts, **held}
