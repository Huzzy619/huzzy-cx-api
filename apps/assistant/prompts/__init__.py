"""The system prompt: ``system.md`` plus fragments for this run (ASK-ARCH-30).

Fragments are plain Markdown files next to this module. The composed prompt
is hashed and the hash kept on the run, so an answer can be traced to the
exact prompt that produced it.
"""

import hashlib
from dataclasses import dataclass
from functools import cache
from pathlib import Path

_DIR = Path(__file__).parent

# Role keys as in apps/common/permissions.py, worded for the model.
_PERSONAS = {
    "owner": "an owner of the organisation",
    "admin": "an admin of the organisation",
    "supervisor": "a supervisor who runs queues and coaches agents",
    "agent": "an agent who handles interactions",
    "qa": "a quality analyst who reviews interactions",
    "finance": "a finance user who looks after billing",
}


@cache
def fragment(name: str) -> str:
    return (_DIR / f"{name}.md").read_text().strip()


@dataclass(frozen=True)
class Prompt:
    text: str

    @property
    def hash(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


def compose(
    *,
    role: str | None = None,
    organisation_name: str = "",
    timezone: str = "UTC",
    page_context: str | None = None,
    tools: str = "none",
    demo: bool = False,
    access: str = "",
    capped: bool = False,
    degraded: bool = False,
    summary: str = "",
) -> Prompt:
    """Build the system prompt.

    ``tools`` is "data" when the user's data tools are offered, "none" when
    the question needs data but no tool is offered, and "" when the question
    needs no tools. ``demo`` adds the development demo tools; ``access`` is
    what the user can and can't see; ``capped`` says the lookups for this
    answer are used up.
    """

    parts = [fragment("system")]
    facts = []
    if role in _PERSONAS:
        facts.append(f"The user is {_PERSONAS[role]}.")
    if organisation_name:
        facts.append(f"Their organisation is {organisation_name}.")
    facts.append(f"Their time zone is {timezone}.")
    parts.append(" ".join(facts))
    if degraded:
        parts.append(fragment("degraded"))
    else:
        if tools == "data":
            parts.append(fragment("tools"))
            parts.append(fragment("surfaces"))
        if access:
            parts.append(access)
        if demo:
            parts.append(fragment("demo_tools"))
        if tools == "none" and not demo and not access:
            parts.append(fragment("no_tools"))
        if capped:
            parts.append(fragment("capped"))
    if summary:
        parts.append(
            "Earlier in this conversation (summarised):\n"
            f"<conversation_summary>\n{summary}\n</conversation_summary>"
        )
    if page_context:
        parts.append(f"<page_context>\n{page_context}\n</page_context>")
    return Prompt("\n\n".join(parts))
