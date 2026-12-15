"""What a lookup was, for "How I got this" (ASK-UX-30, ASK-UI-05).

One entry per tool call: in plain words what was checked, the date window,
the filters the model chose, how many records came back, whether simulated
conversations were left out, whether only the user's own records were in
scope, and when it was read. The id is the tool call id, so a figure built
from the result can point back at it.
"""

from datetime import datetime
from typing import Any

from django.utils import timezone
from pydantic import BaseModel

from apps.assistant.tools.periods import PeriodArgs, resolve
from apps.assistant.tools.spec import Scope, ToolSpec

PROVENANCE_EVENT = "kora.provenance"

# Arguments shown as the window, or that only shape the answer.
_NOT_FILTERS = {
    "period",
    "start_date",
    "end_date",
    "compare_previous",
    "buckets",
    "limit",
}
# Status-line verbs ("Checking the figures") in the past tense.
_PAST = {
    "Adding": "Added",
    "Booking": "Booked",
    "Building": "Built",
    "Cancelling": "Cancelled",
    "Changing": "Changed",
    "Checking": "Checked",
    "Comparing": "Compared",
    "Drafting": "Drafted",
    "Finding": "Found",
    "Forecasting": "Forecast",
    "Looking": "Looked",
    "Making": "Made",
    "Messaging": "Messaged",
    "Opening": "Opened",
    "Pausing": "Paused",
    "Reading": "Read",
    "Requesting": "Requested",
    "Resuming": "Resumed",
    "Searching": "Searched",
    "Setting": "Set",
    "Taking": "Took",
    "Transferring": "Transferred",
    "Updating": "Updated",
    "Working": "Worked",
}


def past_label(label: str) -> str:
    verb, _, rest = label.partition(" ")
    return f"{_PAST[verb]} {rest}" if verb in _PAST and rest else label


def _filters(args: BaseModel) -> dict[str, str]:
    values = args.model_dump(mode="json", exclude_none=True)
    return {
        key.replace("_", " ").capitalize(): str(value)
        for key, value in values.items()
        if key not in _NOT_FILTERS and not key.endswith("_id") and value not in ("", [])
    }


def _window(args: BaseModel, tz: str) -> tuple[datetime | None, datetime | None]:
    if isinstance(args, PeriodArgs):
        return resolve(args, tz)
    return None, None


def entry(
    *,
    call_id: str,
    spec: ToolSpec,
    scope: Scope,
    args: BaseModel,
    rows: int | None,
    tz: str,
) -> dict[str, Any]:
    frm, to = _window(args, tz)
    return {
        "id": call_id,
        "tool": spec.name,
        "label": past_label(spec.label),
        # The date window, start inclusive and end exclusive.
        "start": frm.isoformat() if frm else None,
        "end": to.isoformat() if to else None,
        "filters": _filters(args),
        "count": rows,
        "read_at": timezone.now().isoformat(),
        # Analytics figures leave simulated conversations out, like Reports.
        "excludes_simulations": spec.domain == "analytics",
        "own_only": scope == Scope.OWN,
    }
