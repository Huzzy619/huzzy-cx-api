"""The system prompt: ``system.md`` plus fragments for this run (ASK-ARCH-30).

Fragments are plain Markdown files next to this module. The composed prompt
is hashed and the hash kept on the run, so an answer can be traced to the
exact prompt that produced it.

The prompt has two parts, so that providers can reuse it
(``apps/ai_core/caching.py``): ``shared`` is the same for everyone asking the
same kind of question, and ``personal`` is about this user and conversation.
What changes with each message (the time, the page, what is on the screen) is in
neither: ``message_note`` puts it with the message it belongs to.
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
    shared: str
    personal: str = ""

    @property
    def text(self) -> str:
        return "\n\n".join(filter(None, (self.shared, self.personal)))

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
    tools: str = "none",
    writes: bool = False,
    building: bool = False,
    access: str = "",
    capped: bool = False,
    degraded: bool = False,
    summary: str = "",
    memory: bool = False,
    voice: bool = False,
    frames: bool = False,
    screen: bool = False,
) -> Prompt:
    """Build the system prompt.

    ``tools`` is "data" when the user's data tools are offered, "none" when
    the question needs data but no tool is offered, and "" when the question
    needs no tools. ``writes`` says changes are offered (a plan); ``building``
    says Kora may build AI agents and workflows (AK13); ``access`` is
    what the user can and can't see; ``capped`` says the lookups for this
    answer are used up. ``memory`` says the memory tools are offered.
    """

    shared = [fragment("system")]

    if not degraded:
        if tools == "data":
            shared += [fragment("tools"), fragment("surfaces")]
        if writes:
            shared.append(fragment("writes"))
        if building:
            shared.append(fragment("building"))
        if memory:
            shared.append(fragment("memory"))
        if screen:
            shared.append(fragment("screen"))

    facts = []

    if role in _PERSONAS:
        facts.append(f"The user is {_PERSONAS[role]}.")
    if organisation_name:
        facts.append(f"Their organisation is {organisation_name}.")

    facts.append(f"Their time zone is {timezone}.")
    personal = [" ".join(facts)]

    if degraded:
        personal.append(fragment("degraded"))
    else:
        if access:
            personal.append(access)
        elif tools == "none":
            personal.append(fragment("no_tools"))
        if capped:
            personal.append(fragment("capped"))

    if voice:
        personal.append(fragment("voice"))
    if frames:
        personal.append(fragment("frames"))

    if summary:
        personal.append(
            "Earlier in this conversation (summarised):\n"
            f"<conversation_summary>\n{summary}\n</conversation_summary>"
        )

    return Prompt("\n\n".join(shared), "\n\n".join(personal))


def message_note(
    *,
    timezone: str = "",
    page: str | None = None,
    screen: str | None = None,
    memories: str = "",
) -> str:
    """What was true when a message was sent, to go above its text.

    ``page`` and ``screen`` are None when they haven't changed since the last
    note, and "" when there is nothing there any more.
    """

    parts = []

    if timezone:
        parts.append(f"<now>{local_now(timezone)}</now>")
    if page is not None:
        parts.append(f"<page_context>\n{page or 'Not shared.'}\n</page_context>")
    if screen is not None:
        parts.append(f"<screen_controls>\n{screen or 'None.'}\n</screen_controls>")

    if memories:
        parts.append(
            "What you remember about this user (their own words; use when it "
            f"helps):\n<about_the_user>\n{memories}\n</about_the_user>"
        )

    return "\n".join(parts)
