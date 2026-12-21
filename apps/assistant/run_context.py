"""Who a run is for and how it may behave, held in a ContextVar (ASK-ARCH-10).

The AG-UI view builds it from the forwarded bearer token for every request,
including a resume after an interrupt, and sets it before the run starts.
Graph nodes and tools read it; they never take identity from the
model's arguments.
"""

from contextvars import ContextVar
from dataclasses import dataclass, field

from apps.common.security import SecurityContext


@dataclass
class RunContext:
    principal: SecurityContext
    organisation_name: str = ""
    timezone: str = "UTC"
    # Over the organisation's daily credit cap: short answers, no tools.
    degraded: bool = False
    # The thread the run answers in: plans belong to it.
    thread_id: str = ""
    # The organisation lets Ask Kora make changes for this user (ASK-PLAN-52).
    writes_allowed: bool = False
    # Filled in by the graph so the run record can keep them.
    prompt_hash: str = ""
    models_used: set[str] = field(default_factory=set)
    # One entry per tool call (ASK-SEC-12), and the seconds tools have taken.
    tool_calls: list[dict] = field(default_factory=list)
    tool_seconds: float = 0.0
    # The answer kept a figure no tool result supports (ASK-ARCH-25).
    ungrounded: bool = False
    # The exception that ended the run. The AG-UI adapter turns it into a bare
    # RUN_ERROR, so the run keeps it to report a proper error code.
    failure: BaseException | None = None
    # Pictures shared with this one message (AK19). In memory for this run
    # only, and never in a repr, a checkpoint or a stored message.
    frames: list = field(default_factory=list, repr=False)
    # Why a picture was left out, in words for the user; "" when none was.
    frames_note: str = ""


# Custom AG-UI events the client shows: banners (degraded, limits, unverified
# figures) and the tool status line.
NOTICE_EVENT = "kora.notice"
# Which question a run answers, and whether it started the turn (AK21).
TURN_EVENT = "kora.turn"

_current: ContextVar[RunContext | None] = ContextVar("assistant_run", default=None)


def current_run() -> RunContext | None:
    return _current.get()


def set_current_run(run: RunContext | None) -> None:
    _current.set(run)
