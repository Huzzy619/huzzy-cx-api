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
    degraded: bool = False,
    summary: str = "",
) -> Prompt:
    """Build the system prompt.

    ``tools`` is "demo" when the demo data tools are bound, "none" when the
    question needs data that this build can't look up, and "" when the
    question needs no tools.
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
    elif tools == "demo":
        parts.append(fragment("demo_tools"))
    elif tools == "none":
        parts.append(fragment("no_tools"))
    if summary:
        parts.append(
            "Earlier in this conversation (summarised):\n"
            f"<conversation_summary>\n{summary}\n</conversation_summary>"
        )
    if page_context:
        parts.append(f"<page_context>\n{page_context}\n</page_context>")
    return Prompt("\n\n".join(parts))
