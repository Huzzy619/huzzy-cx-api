"""Which surfaces a tool result can be shown as (ASK-UI §4).

After a lookup, the model is told the candidates (``offer``) and may pick
some with the ``show`` tool, giving a title. The surface is then built here
from the lookup's data, never from numbers the model wrote (ASK-UI-02).

Text comes first (ASK-UI-01): one figure is a sentence, so a single headline
number has no candidate of its own beyond the summary row; charts are offered
for twelve categories or fewer, tables otherwise.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from apps.assistant.genui.surfaces import Piece

# More categories than this read better as a table than as bars.
MAX_BARS = 12
TABLE_ROWS = 50
LIST_ITEMS = 5

Builder = Callable[[dict[str, Any], dict[str, Any], str, str], Piece]


@dataclass(frozen=True)
class Candidate:
    kind: str
    # What the model is told the surface is, e.g. 'bar chart of escalation rate'.
    about: str
    title: str
    build: Builder


# Formatting ---------------------------------------------------------------


def percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}%"


def points(value: float | None) -> str | None:
    if value is None:
        return None
    return f"{value:+.1f} pts"


def duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {rest:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def trend(delta: float | None) -> str | None:
    if delta is None:
        return None
    return "up" if delta > 0 else "down" if delta < 0 else "flat"


def good(delta: float | None, better_when: str) -> bool | None:
    if not delta:
        return None
    return (delta > 0) == (better_when == "up")


def bucket_labels(frm: str, to: str, buckets: int) -> list[str]:
    """A label for the start of each equal slice: a time of day when the range
    is two days or less, else a date."""

    start, end = datetime.fromisoformat(frm), datetime.fromisoformat(to)
    width = (end - start) / buckets
    hourly = (end - start).total_seconds() <= 2 * 86400
    labels = []
    for index in range(buckets):
        at = start + width * index
        labels.append(at.strftime("%H:%M") if hourly else at.strftime("%-d %b"))
    return labels


def _series(name: str, labels: list[str], values: list[Any]) -> dict[str, Any]:
    return {
        "name": name,
        "points": [
            {"x": label, "y": value}
            for label, value in zip(labels, values, strict=False)
        ],
    }


# Builders per result shape --------------------------------------------------


def _summary_row(data, args, title, source) -> Piece:
    current, delta = data["current"], data.get("delta") or {}
    items = [
        {
            "label": "Conversations",
            "value": f"{current['conversations']:,}",
            "delta": None
            if delta.get("conversations") is None
            else f"{delta['conversations']:+,.0f}",
            "trend": trend(delta.get("conversations")),
        },
        {
            "label": "AI resolved",
            "value": percent(current["ai_resolved_rate"]),
            "delta": points(delta.get("ai_resolved_rate")),
            "trend": trend(delta.get("ai_resolved_rate")),
            "good": good(delta.get("ai_resolved_rate"), "up"),
        },
        {
            "label": "Escalated",
            "value": percent(current["escalated_rate"]),
            "delta": points(delta.get("escalated_rate")),
            "trend": trend(delta.get("escalated_rate")),
            "good": good(delta.get("escalated_rate"), "down"),
        },
        {
            "label": "Avg handle time",
            "value": duration(current["avg_handle_seconds"]),
            "delta": None
            if delta.get("avg_handle_seconds") is None
            else f"{delta['avg_handle_seconds']:+.0f}s",
            "trend": trend(delta.get("avg_handle_seconds")),
            "good": good(delta.get("avg_handle_seconds"), "down"),
        },
    ]
    clean = [
        {key: value for key, value in item.items() if value is not None}
        for item in items
    ]
    return Piece("StatRow", {"items": clean, "source": source})


def _metric(key: str, label: str, better_when: str, fmt: Callable[[Any], str]):
    def build(data, args, title, source) -> Piece:
        value = data["current"][key]
        change = (data.get("delta") or {}).get(key)
        delta = None
        if change is not None:
            delta = points(change) if key.endswith("_rate") else f"{change:+,.0f}"
        return Piece(
            "MetricCard",
            {
                "label": title or label,
                "value": fmt(value),
                "delta": delta,
                "trend": trend(change),
                "good": good(change, better_when),
                "caption": "vs the previous period" if delta else None,
                "source": source,
            },
        )

    return build


def _series_chart(keys: list[tuple[str, str]], unit: str | None):
    def build(data, args, title, source) -> Piece:
        count = len(data[keys[0][0]])
        labels = bucket_labels(data["from"], data["to"], count)
        return Piece(
            "Chart",
            {
                "title": title,
                "kind": "line",
                "unit": unit,
                "series": [_series(name, labels, data[key]) for key, name in keys],
                "source": source,
            },
        )

    return build


def _bars(label_key: str, value_key: str, name: str, unit: str | None, label=None):
    def build(data, args, title, source) -> Piece:
        items = data["items"]
        labels = [label(item) if label else str(item[label_key]) for item in items]
        return Piece(
            "Chart",
            {
                "title": title,
                "kind": "bar",
                "unit": unit,
                "series": [_series(name, labels, [item[value_key] for item in items])],
                "source": source,
            },
        )

    return build


def _table(columns: list[tuple[str, str, str]], link=None, rows=None):
    """``columns``: (key, label, align); values are taken from each item as
    shown by ``rows`` (a function of the item) or as they are."""

    def build(data, args, title, source) -> Piece:
        items = data["items"]
        shaped = [rows(item) if rows else item for item in items[:TABLE_ROWS]]
        keep = {key for key, _, _ in columns} | ({link[1]} if link else set())
        table_rows = [
            {key: value for key, value in row.items() if key in keep} for row in shaped
        ]
        props: dict[str, Any] = {
            "title": title,
            "columns": [
                {"key": key, "label": label, **({"align": align} if align else {})}
                for key, label, align in columns
            ],
            "rows": table_rows,
            "totalCount": len(items) if len(items) > TABLE_ROWS else None,
            "source": source,
        }
        if link:
            props["rowLink"] = {"type": link[0], "key": link[1]}
        return Piece("DataTable", props)

    return build


def _interaction_props(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "interactionId": item["id"],
        "customer": item.get("customer"),
        "channel": item.get("channel") or "unknown",
        "direction": item.get("direction"),
        "status": item.get("status") or "unknown",
        "queue": item.get("queue"),
        "startedAt": str(item.get("started_at") or ""),
        "disposition": item.get("disposition"),
    }


def _interaction_list(data, args, title, source) -> Piece:
    items = data["items"]
    return Piece(
        "InteractionList",
        {
            "title": title,
            "items": [
                {k: v for k, v in _interaction_props(item).items() if v is not None}
                for item in items[:LIST_ITEMS]
            ],
            "totalCount": len(items),
            "view": "escalated" if args.get("view") == "escalated" else "all",
            "source": source,
        },
    )


def _interaction_card(data, args, title, source) -> Piece:
    props = {k: v for k, v in _interaction_props(data).items() if v is not None}
    return Piece("InteractionCard", props)


def _agent_props(item: dict[str, Any], source: str) -> dict[str, Any]:
    return {
        "agentId": item["id"],
        "name": item.get("name") or "Unnamed",
        "team": item.get("team"),
        "status": item.get("status"),
        "languages": item.get("languages") or None,
        "source": source,
    }


def _agent_card(data, args, title, source) -> Piece:
    item = data["items"][0] if "items" in data else data
    return Piece("AgentCard", _agent_props(item, source))


def _queue_props(item: dict[str, Any], source: str) -> dict[str, Any]:
    return {
        "queueId": item["id"],
        "name": item.get("name") or "Queue",
        "contactCentre": item.get("contact_centre"),
        "routing": item.get("routing_strategy"),
        "maxWaitSeconds": item.get("max_wait_seconds"),
        "overflow": item.get("overflow_queue"),
        "active": item.get("active"),
        "source": source,
    }


def _queue_card(data, args, title, source) -> Piece:
    item = data["items"][0] if "items" in data else data
    return Piece("QueueStatus", _queue_props(item, source))


def _activity_bars(data, args, title, source) -> Piece:
    minutes = data.get("minutes_by_state") or {}
    labels = [state.replace("_", " ").capitalize() for state in minutes]
    return Piece(
        "Chart",
        {
            "title": title,
            "kind": "bar",
            "unit": "min",
            "series": [_series("Minutes", labels, list(minutes.values()))],
            "source": source,
        },
    )


def _agent_name(item):
    return item.get("name") or "Unnamed agent"


def _version_name(item):
    return f"v{item['version']}"


def _agent_rows(item):
    return {
        "agent_id": item["agent_id"],
        "name": item["name"],
        "conversations": item["conversations"],
        "ai_resolved_rate": percent(item["ai_resolved_rate"]),
        "escalated_rate": percent(item["escalated_rate"]),
    }


def _version_rows(item):
    return _agent_rows(
        {**item, "agent_id": item["version_id"], "name": _version_name(item)}
    )


def _tool_rows(item):
    return item | {"error_rate": percent(item.get("error_rate"))}


def _reason_rows(item):
    return {
        "label": item["label"],
        "count": item["count"],
        "example": item.get("example"),
    }


def _person_rows(item):
    return {
        "id": item["id"],
        "name": item["name"],
        "team": item.get("team"),
        "status": item.get("status"),
    }


def _queue_rows(item):
    return {
        "id": item["id"],
        "name": item["name"],
        "contact_centre": item.get("contact_centre"),
        "routing": (item.get("routing_strategy") or "").replace("_", " "),
        "max_wait": duration(item.get("max_wait_seconds")),
    }


def _interaction_rows(item):
    return {
        "id": item["id"],
        "customer": item.get("customer") or "Unknown",
        "channel": item.get("channel"),
        "status": item.get("status"),
        "queue": item.get("queue"),
        "started": str(item.get("started_at") or "")[:16].replace("T", " "),
    }


AGENT_TABLE = _table(
    [
        ("name", "AI agent", ""),
        ("conversations", "Conversations", "end"),
        ("ai_resolved_rate", "AI resolved", "end"),
        ("escalated_rate", "Escalated", "end"),
    ],
    link=("voice_agent", "agent_id"),
    rows=_agent_rows,
)


# Candidates per tool ----------------------------------------------------------


def _summary(data, args) -> list[Candidate]:
    return [
        Candidate(
            "stat_row", "row of the headline figures with changes", "", _summary_row
        ),
        Candidate(
            "escalated",
            "card of the escalation rate with its change",
            "Escalation rate",
            _metric("escalated_rate", "Escalation rate", "down", percent),
        ),
        Candidate(
            "ai_resolved",
            "card of the AI resolution rate with its change",
            "AI resolution rate",
            _metric("ai_resolved_rate", "AI resolution rate", "up", percent),
        ),
    ]


def _series_candidates(data, args) -> list[Candidate]:
    return [
        Candidate(
            "rates_chart",
            "line chart of AI resolution and escalation rates over time",
            "AI resolution and escalation rate",
            _series_chart(
                [("ai_resolved_rate", "AI resolved"), ("escalated_rate", "Escalated")],
                "%",
            ),
        ),
        Candidate(
            "volume_chart",
            "line chart of conversations over time",
            "Conversations",
            _series_chart([("conversations", "Conversations")], "conversations"),
        ),
    ]


def _reasons(data, args) -> list[Candidate]:
    if len(data["items"]) <= MAX_BARS:
        return [
            Candidate(
                "chart",
                "bar chart of escalations by reason",
                "Escalations by reason",
                _bars("label", "count", "Escalations", "conversations"),
            )
        ]
    return [
        Candidate(
            "table",
            "table of escalation reasons",
            "Escalation reasons",
            _table(
                [
                    ("label", "Reason", ""),
                    ("count", "Escalations", "end"),
                    ("example", "Example", ""),
                ],
                rows=_reason_rows,
            ),
        )
    ]


def _by_agent(data, args) -> list[Candidate]:
    candidates = []
    if len(data["items"]) <= MAX_BARS:
        candidates += [
            Candidate(
                "escalated_chart",
                "bar chart of escalation rate per AI agent",
                "Escalation rate by AI agent",
                _bars("name", "escalated_rate", "Escalation rate", "%", _agent_name),
            ),
            Candidate(
                "resolved_chart",
                "bar chart of AI resolution rate per AI agent",
                "AI resolution rate by AI agent",
                _bars(
                    "name", "ai_resolved_rate", "AI resolution rate", "%", _agent_name
                ),
            ),
            Candidate(
                "volume_chart",
                "bar chart of conversations per AI agent",
                "Conversations by AI agent",
                _bars(
                    "name",
                    "conversations",
                    "Conversations",
                    "conversations",
                    _agent_name,
                ),
            ),
        ]
    candidates.append(
        Candidate(
            "table", "table of every AI agent's figures", "AI agents", AGENT_TABLE
        )
    )
    return candidates


def _by_version(data, args) -> list[Candidate]:
    return [
        Candidate(
            "escalated_chart",
            "bar chart of escalation rate per version",
            "Escalation rate by version",
            _bars("version", "escalated_rate", "Escalation rate", "%", _version_name),
        ),
        Candidate(
            "table",
            "table of each version's figures",
            "Versions",
            _table(
                [
                    ("name", "Version", ""),
                    ("conversations", "Conversations", "end"),
                    ("ai_resolved_rate", "AI resolved", "end"),
                    ("escalated_rate", "Escalated", "end"),
                ],
                rows=_version_rows,
            ),
        ),
    ]


def _tool_errors(data, args) -> list[Candidate]:
    return [
        Candidate(
            "table",
            "table of calls and failures per agent tool",
            "Agent tool errors",
            _table(
                [
                    ("tool", "Tool", ""),
                    ("calls", "Calls", "end"),
                    ("failed", "Failed", "end"),
                    ("error_rate", "Error rate", "end"),
                ],
                rows=_tool_rows,
            ),
        )
    ]


def _search(data, args) -> list[Candidate]:
    return [
        Candidate(
            "list",
            "list of the first five conversations",
            "Conversations",
            _interaction_list,
        ),
        Candidate(
            "table",
            "table of the conversations",
            "Conversations",
            _table(
                [
                    ("customer", "Customer", ""),
                    ("channel", "Channel", ""),
                    ("status", "Status", ""),
                    ("queue", "Queue", ""),
                    ("started", "Started", ""),
                ],
                link=("interaction", "id"),
                rows=_interaction_rows,
            ),
        ),
    ]


def _people(data, args) -> list[Candidate]:
    if len(data["items"]) == 1:
        return [Candidate("card", "card of the person", "", _agent_card)]
    return [
        Candidate(
            "table",
            "table of the people",
            "Team",
            _table(
                [("name", "Name", ""), ("team", "Team", ""), ("status", "Status", "")],
                link=("agent", "id"),
                rows=_person_rows,
            ),
        )
    ]


def _queues(data, args) -> list[Candidate]:
    if len(data["items"]) == 1:
        return [Candidate("card", "card of the queue's set-up", "", _queue_card)]
    return [
        Candidate(
            "table",
            "table of the queues",
            "Queues",
            _table(
                [
                    ("name", "Queue", ""),
                    ("contact_centre", "Contact centre", ""),
                    ("routing", "Routing", ""),
                    ("max_wait", "Max wait", "end"),
                ],
                link=("queue", "id"),
                rows=_queue_rows,
            ),
        )
    ]


def _single(kind: str, about: str, builder: Builder):
    def candidates(data, args) -> list[Candidate]:
        return [Candidate(kind, about, "", builder)]

    return candidates


def _activity(data, args) -> list[Candidate]:
    if not data.get("minutes_by_state"):
        return []
    return [
        Candidate(
            "chart",
            "bar chart of minutes in each state today",
            "Time in each state today",
            _activity_bars,
        )
    ]


CANDIDATES: dict[str, Callable[[dict[str, Any], dict[str, Any]], list[Candidate]]] = {
    "analytics_summary": _summary,
    "analytics_series": _series_candidates,
    "analytics_escalation_reasons": _reasons,
    "analytics_by_agent": _by_agent,
    "analytics_by_version": _by_version,
    "analytics_tool_errors": _tool_errors,
    "search_interactions": _search,
    "get_interaction": _single("card", "card of the conversation", _interaction_card),
    "team_roster": _people,
    "resolve_person": _people,
    "agent_profile": _single("card", "card of the person", _agent_card),
    "agent_activity_today": _activity,
    "list_queues": _queues,
    "resolve_queue": _queues,
    "queue_config": _single("card", "card of the queue's set-up", _queue_card),
}


def candidates_for(tool: str, data: Any, args: dict[str, Any]) -> list[Candidate]:
    """The surfaces this result can be shown as; none for empty results."""

    offer = CANDIDATES.get(tool)
    if offer is None or not isinstance(data, dict):
        return []
    if "items" in data and not data["items"]:
        return []
    try:
        return offer(data, args)
    except KeyError, TypeError, ValueError:
        return []


def find(tool: str, data: Any, args: dict[str, Any], kind: str) -> Candidate | None:
    return next((c for c in candidates_for(tool, data, args) if c.kind == kind), None)
