"""The system prompt: ``system.md`` plus fragments for this run (ASK-ARCH-30).

Fragments are plain Markdown files next to this module. The composed prompt
is hashed and the hash kept on the run, so an answer can be traced to the
exact prompt that produced it.
"""

import hashlib
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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


def local_now(timezone: str) -> str:
    try:
        zone = ZoneInfo(timezone or "UTC")
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")
    now = datetime.now(zone)
    # The day in words as well, so "tomorrow" and "next Monday" resolve right.
    return f"{now:%A %-d %B %Y, %H:%M} ({now.isoformat(timespec='minutes')})"


def compose(
    *,
    role: str | None = None,
    organisation_name: str = "",
    timezone: str = "UTC",
    page_context: str | None = None,
    tools: str = "none",
    writes: bool = False,
    building: bool = False,
    access: str = "",
    capped: bool = False,
    degraded: bool = False,
    summary: str = "",
    memories: str | None = None,
    voice: bool = False,
    frames: bool = False,
    screen: bool = False,
) -> Prompt:
    """Build the system prompt.

    ``tools`` is "data" when the user's data tools are offered, "none" when
    the question needs data but no tool is offered, and "" when the question
    needs no tools. ``writes`` says changes are offered (a plan, with the
    time now so reminders land right); ``building`` says Kora may build AI
    agents and workflows (AK13); ``access`` is
    what the user can and can't see; ``capped`` says the lookups for this
    answer are used up. ``memories`` is what Kora remembers about the user
    that bears on the question (None: no user, so no memory tools).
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
        if writes:
            parts.append(fragment("writes"))
            parts.append(f"It is now {local_now(timezone)}.")
        if building:
            parts.append(fragment("building"))
        if tools == "none" and not access:
            parts.append(fragment("no_tools"))
        if capped:
            parts.append(fragment("capped"))
        if memories is not None:
            parts.append(fragment("memory"))
        if screen:
            parts.append(fragment("screen"))
    if voice:
        parts.append(fragment("voice"))
    if frames:
        parts.append(fragment("frames"))
    if memories:
        parts.append(
            "What you remember about this user (their own words; use when it "
            f"helps):\n<about_the_user>\n{memories}\n</about_the_user>"
        )
    if summary:
        parts.append(
            "Earlier in this conversation (summarised):\n"
            f"<conversation_summary>\n{summary}\n</conversation_summary>"
        )
    if page_context:
        parts.append(f"<page_context>\n{page_context}\n</page_context>")
    return Prompt("\n\n".join(parts))
