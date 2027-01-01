"""Which surfaces a tool result can be shown as (ASK-UI §4).

After a lookup, the model is told the candidates (``offer``) and may pick
some with the ``show`` tool, giving a title. The surface is then built here
from the lookup's data, never from numbers the model wrote (ASK-UI-02).

Text comes first (ASK-UI-01): one figure is a sentence, so a single headline
number has no candidate of its own beyond the summary row; charts are offered
for twelve categories or fewer, tables otherwise.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from apps.assistant.genui.surfaces import Piece
from apps.assistant.index.chunker import best_line

# More categories than this read better as a table than as bars.
MAX_BARS = 12
TABLE_ROWS = 50
LIST_ITEMS = 5
# Excerpts offered from one search, and lines shown in each.
EXCERPTS = 3
EXCERPT_LINES = 8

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
        """Fill a table from the lookup's rows.

        Only the columns shown, and the key the row links with, are sent. The rest of
        each row stays on the server.
        """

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
        "summary": item.get("summary"),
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


# Conversation intelligence (AK05) ---------------------------------------------

# How each metrics_query figure reads: label, format, and which way is better.
METRICS: dict[str, tuple[str, Callable[[Any], str], str]] = {
    "conversations": ("Conversations", lambda v: "—" if v is None else f"{v:,}", "up"),
    "ai_resolved_rate": ("AI resolved", percent, "up"),
    "escalated_rate": ("Escalated", percent, "down"),
    "abandoned_rate": ("Abandoned", percent, "down"),
    "human_resolved_rate": ("Resolved by people", percent, "up"),
    "avg_handle_seconds": ("Avg handle time", duration, "down"),
    "quality_score": (
        "Quality score",
        lambda v: "—" if v is None else f"{v:.0f}",
        "up",
    ),
}
UNITS = {"avg_handle_seconds": "seconds", "conversations": "conversations"}
TIME_GROUPS = {"hour", "day"}


def _change(key: str, delta: float | None) -> str | None:
    if delta is None:
        return None
    if key.endswith("_rate"):
        return points(delta)
    if key == "avg_handle_seconds":
        return f"{delta:+.0f}s"

    return f"{delta:+,.0f}"


def _figures_row(data, args, title, source) -> Piece:
    current, delta = data["current"], data.get("delta") or {}
    items = []
    for key in data["metrics"][:4]:
        label, fmt, better_when = METRICS[key]
        item = {
            "label": label,
            "value": fmt(current.get(key)),
            "delta": _change(key, delta.get(key)),
            "trend": trend(delta.get(key)),
            "good": good(delta.get(key), better_when),
        }

        items.append({k: v for k, v in item.items() if v is not None})

    return Piece("StatRow", {"items": items, "source": source})


def every_day(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """The daily groups with the quiet days put back, so a chart's days are
    evenly spaced. A quiet day has no conversations, and no rate."""

    found = {group["key"]: group for group in data["groups"]}
    # The lookup keeps the latest days of a very long range.
    cut = data.get("group_count", 0) > len(found)
    day = date.fromisoformat(min(found) if cut else data["from"][:10])
    # The range stops just before "to", which may be midnight.
    end = datetime.fromisoformat(data["to"]) - timedelta(microseconds=1)
    quiet = 0 if key == "conversations" else None
    days = []

    while day <= end.date():
        value = found.get(day.isoformat(), {}).get(key, quiet)
        days.append({"label": f"{day:%-d %b}", key: value})
        day += timedelta(days=1)

    return days


def _group_chart(key: str):
    def build(data, args, title, source) -> Piece:
        groups = data["groups"]

        if data["group_by"] == "day":
            groups = every_day(data, key)

        label = METRICS[key][0]
        return Piece(
            "Chart",
            {
                "title": title,
                "kind": "line" if data["group_by"] in TIME_GROUPS else "bar",
                "unit": "%" if key.endswith("_rate") else UNITS.get(key),
                "series": [
                    _series(
                        label,
                        [str(group["label"]) for group in groups],
                        [group.get(key) for group in groups],
                    )
                ],
                "source": source,
            },
        )

    return build


def _group_table(data, args, title, source) -> Piece:
    keys = [key for key in data["metrics"] if key != "conversations"]
    columns = [("label", data["group_by"].replace("_", " ").capitalize(), "")]
    columns += [("conversations", "Conversations", "end")]
    columns += [(key, METRICS[key][0], "end") for key in keys]

    def row(group):
        return {"label": group["label"], "conversations": group["conversations"]} | {
            key: METRICS[key][1](group.get(key)) for key in keys
        }

    return _table(columns, rows=row)({"items": data["groups"]}, args, title, source)


def _metrics_query(data, args) -> list[Candidate]:
    """Ways to show a metrics lookup: figures, charts and a table.

    Time groups become lines and other groups become bars. Bars are left out when
    there are too many to read, and at most two metrics get a chart.
    """

    candidates = []

    if data.get("delta") is not None or len(data["metrics"]) > 1:
        candidates.append(
            Candidate(
                "figures",
                "row of the figures"
                + (" with their changes" if data.get("delta") else ""),
                "",
                _figures_row,
            )
        )

    groups = data.get("groups") or []
    if groups:
        by = data["group_by"].replace("_", " ")
        timed = data["group_by"] in TIME_GROUPS
        shape = "line" if timed else "bar"

        if timed or len(groups) <= MAX_BARS:
            for key in data["metrics"][:2]:
                label = METRICS[key][0]
                candidates.append(
                    Candidate(
                        f"{key}_chart",
                        f"{shape} chart of {label.lower()} by {by}",
                        f"{label} by {by}",
                        _group_chart(key),
                    )
                )

        candidates.append(
            Candidate(
                "table", f"table of the figures by {by}", f"By {by}", _group_table
            )
        )

    return candidates


FENCE = re.compile(r"^<customer_content>\n|\n</customer_content>$")
SPEAKER_LINE = re.compile(r"^(Customer|Agent): (.*)$")


def excerpt_lines(text: str, query: str) -> tuple[list[dict[str, str]], int | None]:
    """At most EXCERPT_LINES lines around the line that best matches the
    query, and that line's index among them."""

    lines = []
    for line in FENCE.sub("", text).splitlines():
        match = SPEAKER_LINE.match(line)
        if match:
            lines.append({"speaker": match.group(1), "text": match.group(2)})
        elif line.strip():
            lines.append({"text": line.strip()})

    if not lines:
        return [], None

    # The same line the search tool timed as t_match.
    best = best_line([line["text"] for line in lines], query)
    start = max(0, min((best or 0) - 2, len(lines) - EXCERPT_LINES))
    shown = lines[start : start + EXCERPT_LINES]

    return shown, None if best is None else best - start


def _excerpt(item: dict[str, Any]):
    def build(data, args, title, source) -> Piece:
        lines, highlight = excerpt_lines(item["text"], data.get("query") or "")
        props = {
            "interactionId": item["interaction_id"],
            "customer": item.get("customer"),
            "channel": item.get("channel") or "unknown",
            "startedAt": str(item.get("started_at") or "") or None,
            "lines": lines,
            "highlight": highlight,
            # From the line that matched when it is timed, else the excerpt's start.
            "startSeconds": item.get("t_match") or item.get("t_start"),
            "citation": item["n"],
            "source": source,
        }
        return Piece(
            "TranscriptExcerpt", {k: v for k, v in props.items() if v is not None}
        )

    return build


def _matched_conversations(data, args, title, source) -> Piece:
    """Each matched conversation once, in the order it was found."""

    seen: dict[str, dict[str, Any]] = {}
    for item in data["items"]:
        seen.setdefault(item["interaction_id"], item | {"id": item["interaction_id"]})

    return _interaction_list({"items": list(seen.values())}, {}, title, source)


def _semantic_search(data, args) -> list[Candidate]:
    candidates = [
        Candidate(
            f"excerpt_{item['n']}",
            f"excerpt [{item['n']}] of what was said"
            + (f" with {item['customer']}" if item.get("customer") else ""),
            "",
            _excerpt(item),
        )
        for item in data["items"]
        if item["kind"] in {"transcript", "messages"}
    ][:EXCERPTS]

    candidates.append(
        Candidate(
            "list",
            "list of the conversations found",
            "Conversations found",
            _matched_conversations,
        )
    )
    return candidates


def _when(item):
    return {"when": str(item["at"])[:16].replace("T", " "), "what": item["title"]}


def _changes(data, args) -> list[Candidate]:
    return [
        Candidate(
            "table",
            "table of what changed, oldest first",
            "What changed",
            _table([("when", "When", ""), ("what", "What", "")], rows=_when),
        )
    ]


def _customer_rows(item):
    return {
        "id": item["id"],
        "name": item.get("name") or "Unnamed",
        "reference": item.get("reference") or "—",
    }


def _customers(data, args) -> list[Candidate]:
    return [
        Candidate(
            "table",
            "table of the customers found",
            "Customers",
            _table(
                [("name", "Customer", ""), ("reference", "Reference", "")],
                link=("customer", "id"),
                rows=_customer_rows,
            ),
        )
    ]


def _history(data, args) -> list[Candidate]:
    return [
        Candidate(
            "list",
            "list of the customer's latest conversations with their summaries",
            "Conversation history",
            _interaction_list,
        )
    ]


# Live (AK06) ------------------------------------------------------------------

# Live cards offered from one floor answer, besides its table.
LIVE_CARDS = 3


def _live_props(item: dict[str, Any], as_of: str | None, source: str) -> dict:
    """Props for the live conversation card, without the empty ones."""

    state = item.get("summary") or {}
    recent = item.get("recent_lines") or []
    props = {
        "interactionId": item["interaction_id"],
        "customer": item.get("customer"),
        "channel": item.get("channel") or "unknown",
        "queue": item.get("queue"),
        "status": item.get("status") or "unknown",
        "handledBy": item.get("handled_by") or "ai",
        "agentName": item.get("agent_name"),
        "startedAt": item.get("started_at"),
        "lines": [
            {"speaker": line["speaker"], "text": line["text"]} for line in recent[-4:]
        ]
        or None,
        "summary": (state.get("lines") or [])[:3] or None,
        "sentiment": state.get("sentiment"),
        "trend": state.get("trend"),
        "signals": [
            {"key": signal["key"], "reason": signal["reason"]}
            for signal in (item.get("signals") or [])[:5]
        ]
        or None,
        "asOf": as_of,
        "source": source,
    }

    return {key: value for key, value in props.items() if value is not None}


def _live_card(item: dict[str, Any]):
    def build(data, args, title, source) -> Piece:
        return Piece("LiveCallCard", _live_props(item, data.get("as_of"), source))

    return build


def _live_interaction(data, args) -> list[Candidate]:
    if not data.get("live"):
        return []
    return [
        Candidate(
            "card", "live card of the conversation, kept current", "", _live_card(data)
        )
    ]


def _floor_figures(data, args, title, source) -> Piece:
    kpis = data["kpis"]
    items = [
        {"label": "Waiting", "value": f"{kpis['waiting']:,}"},
        {"label": "Longest wait", "value": duration(kpis.get("oldest_wait_seconds"))},
        {"label": "Service level", "value": percent(kpis.get("service_level"))},
        {
            "label": "Live now",
            "value": f"{kpis['ai_live']} AI · {kpis['people_live']} people",
        },
    ]
    return Piece("StatRow", {"items": items, "source": source})


def _live_rows(item):
    reasons = [signal["reason"] for signal in item.get("signals") or []]
    who = {"ai": "AI", "waiting": "Waiting"}.get(
        item.get("handled_by"), item.get("agent_name") or "Person"
    )
    return {
        "interaction_id": item["interaction_id"],
        "customer": item.get("customer") or "Unknown",
        "channel": item.get("channel"),
        "queue": item.get("queue"),
        "handled_by": who,
        "elapsed": duration(item.get("elapsed_seconds")),
        "attention": "; ".join(reasons) or "—",
    }


LIVE_TABLE = _table(
    [
        ("customer", "Customer", ""),
        ("channel", "Channel", ""),
        ("queue", "Queue", ""),
        ("handled_by", "Handled by", ""),
        ("elapsed", "For", "end"),
        ("attention", "Needs attention", ""),
    ],
    link=("interaction", "interaction_id"),
    rows=_live_rows,
)


def _live_table(data, args, title, source) -> Piece:
    return LIVE_TABLE({"items": data["live"]}, args, title, source)


def _floor(data, args) -> list[Candidate]:
    candidates = [
        Candidate("figures", "row of the floor's figures now", "", _floor_figures)
    ]
    flagged = [item for item in data["live"] if item.get("signals")]
    candidates += [
        Candidate(
            f"card_{number}",
            "live card of the conversation"
            + (f" with {item['customer']}" if item.get("customer") else "")
            + f" ({item['signals'][0]['reason'].lower()})",
            "",
            _live_card(item),
        )
        for number, item in enumerate(flagged[:LIVE_CARDS], start=1)
    ]

    if data["live"]:
        candidates.append(
            Candidate(
                "table",
                "table of the live conversations, those needing attention first",
                "Live conversations",
                _live_table,
            )
        )

    return candidates


def _queue_now(data, args, title, source) -> Piece:
    props = {
        "queueId": data["id"],
        "name": data.get("name") or "Queue",
        "maxWaitSeconds": data.get("target_wait_seconds"),
        "waiting": data.get("waiting"),
        "longestWaitSeconds": data.get("oldest_wait_seconds"),
        "slaPct": data.get("service_level"),
        "abandonedToday": data.get("abandoned_today"),
        "live": True,
        "source": source,
    }
    return Piece("QueueStatus", {k: v for k, v in props.items() if v is not None})


def _presence_rows(item):
    return {
        "id": item["id"],
        "name": item["name"],
        "presence": (item.get("presence") or "").replace("_", " ").capitalize(),
        "live_conversations": item.get("live_conversations", 0),
    }


def _presence(data, args) -> list[Candidate]:
    return [
        Candidate(
            "table",
            "table of who is available now",
            "Presence now",
            _table(
                [
                    ("name", "Name", ""),
                    ("presence", "Presence", ""),
                    ("live_conversations", "Live conversations", "end"),
                ],
                link=("agent", "id"),
                rows=_presence_rows,
            ),
        )
    ]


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


# AK09: campaigns, voice agents, billing, inbox and audit ----------------


def _day_label(value: Any) -> str:
    """An ISO date or time as '14 Dec 2026' (or '—')."""

    if not value:
        return "—"

    text = str(value)

    try:
        from datetime import datetime as _dt

        return f"{_dt.fromisoformat(text.replace('Z', '+00:00')):%d %b %Y}"
    except ValueError:
        return text[:10]


def _label(value: Any) -> str:
    return str(value or "").replace("_", " ").capitalize() or "—"


def _plain_table(
    about: str,
    title: str,
    columns: list[tuple[str, str, str]],
    rows=None,
    link=None,
):
    def candidates(data, args) -> list[Candidate]:
        return [Candidate("table", about, title, _table(columns, link=link, rows=rows))]

    return candidates


def _campaign_rows(item):
    return item | {
        "status": _label(item["status"]),
        "purpose": _label(item["purpose"]),
        "created_at": _day_label(item.get("created_at")),
    }


def _campaign_stats(data, args) -> list[Candidate]:
    def row(data, args, title, source) -> Piece:
        totals = data["totals"]
        rate = data.get("connect_rate")
        return Piece(
            "StatRow",
            {
                "items": [
                    {"label": "Dialled", "value": f"{totals['dialed']:,}"},
                    {"label": "Connected", "value": f"{totals['connected']:,}"},
                    {"label": "Connect rate", "value": percent(rate)},
                    {"label": "Opted out", "value": f"{totals['opted_out']:,}"},
                ],
                "source": source,
            },
        )

    def chart(data, args, title, source) -> Piece:
        days = list(reversed(data["items"]))
        labels = [_day_label(day["day"]) for day in days]
        return Piece(
            "Chart",
            {
                "title": title,
                "kind": "bar",
                "series": [
                    _series("Dialled", labels, [d["dialed"] for d in days]),
                    _series("Connected", labels, [d["connected"] for d in days]),
                ],
                "source": source,
            },
        )

    found = [Candidate("stat_row", "row of the campaign's totals", "", row)]

    if len(data.get("items") or []) > 1:
        found.append(
            Candidate(
                "chart",
                "bar chart of calls dialled and connected each day",
                f"{data['name']}: calls per day",
                chart,
            )
        )

    return found


def _studio_version_rows(item):
    passed, total = item.get("tests_passed"), item.get("tests_total")
    return {
        "version": f"v{item['version']}",
        "status": "Live" if item["live"] else _label(item["status"]),
        "published_at": _day_label(item.get("published_at")),
        "published_by": item.get("published_by") or "—",
        "tests": f"{passed}/{total}" if total else "—",
    }


def _suite_rows(item):
    return {
        "version": f"v{item['version']}",
        "status": _label(item["status"]),
        "passed": f"{item['passed']}/{item['total']}",
        "critical_failed": item["critical_failed"],
        "at": _day_label(item.get("at")),
    }


def _wallet_card(data, args, title, source) -> Piece:
    return Piece(
        "BillingSummary", {"balance": f"{data['balance']:,} credits", "source": source}
    )


def _forecast(data, args) -> list[Candidate]:
    def card(data, args, title, source) -> Piece:
        props: dict[str, Any] = {
            "balance": f"{data['balance']:,} credits",
            "burnPerDay": f"{data['burn_per_day']:,} credits",
            "source": source,
        }

        if data.get("run_out_date"):
            props["runOutDate"] = data["run_out_date"]

        return Piece("BillingSummary", props)

    return [
        Candidate(
            "card",
            "card of the balance, daily spend and run-out date",
            "",
            card,
        )
    ]


def _usage(data, args) -> list[Candidate]:
    def chart(data, args, title, source) -> Piece:
        days = data["ask_kora_by_day"]
        return Piece(
            "Chart",
            {
                "title": title,
                "kind": "bar",
                "unit": "credits",
                "series": [
                    _series(
                        "Ask Kora",
                        [_day_label(day["day"]) for day in days],
                        [day["credits"] for day in days],
                    )
                ],
                "source": source,
            },
        )

    found = []

    if data.get("items"):
        found.append(
            Candidate(
                "table",
                "table of credits used by what used them",
                "Credits used",
                _table(
                    [("label", "Used for", ""), ("credits", "Credits", "end")],
                ),
            )
        )

    if any(day["credits"] for day in data.get("ask_kora_by_day") or []):
        found.append(
            Candidate(
                "chart",
                "bar chart of Ask Kora credits each day",
                "Ask Kora credits",
                chart,
            )
        )

    return found


def _invoices(data, args) -> list[Candidate]:
    if not data.get("items"):
        return []

    def rows(item):
        return {
            "number": item["number"],
            "issued_on": _day_label(item.get("issued_on")),
            "amount": f"{item['amount_cents'] / 100:,.2f} {item['currency']}",
            "payment_status": _label(item["payment_status"]),
        }

    return [
        Candidate(
            "table",
            "table of recent invoices",
            "Invoices",
            _table(
                [
                    ("number", "Invoice", ""),
                    ("issued_on", "Issued", ""),
                    ("amount", "Amount", "end"),
                    ("payment_status", "Status", ""),
                ],
                rows=rows,
            ),
        )
    ]


def _approval_rows(item):
    return {
        "what": item["what"],
        "requested_by": item.get("requested_by") or "—",
        "awaiting_me": "Yes" if item["awaiting_me"] else "No",
        "expires_at": _day_label(item.get("expires_at")),
    }


def _audit_rows(item):
    return {
        "at": _day_label(item.get("at")),
        "who": item["who"],
        "action": item["action"],
        "record": _label(item["record"]),
    }


def _notification_rows(item):
    return {
        "title": item["title"],
        "read": "Read" if item["read"] else "New",
        "at": _day_label(item.get("at")),
    }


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
    "metrics_query": _metrics_query,
    "semantic_search_interactions": _semantic_search,
    "change_events": _changes,
    "find_customer": _customers,
    "get_customer_history": _history,
    "live_interaction": _live_interaction,
    "floor_snapshot": _floor,
    "queue_status": _single("card", "live card of the queue now", _queue_now),
    "agent_presence": _presence,
    "list_campaigns": _plain_table(
        "table of the campaigns",
        "Campaigns",
        [
            ("name", "Campaign", ""),
            ("status", "Status", ""),
            ("purpose", "Purpose", ""),
            ("created_at", "Created", ""),
        ],
        rows=_campaign_rows,
        link=("campaign", "id"),
    ),
    "campaign_stats": _campaign_stats,
    "list_voice_agents": _plain_table(
        "table of the AI agents",
        "AI agents",
        [("name", "AI agent", ""), ("status", "Status", "")],
        rows=lambda item: item | {"status": _label(item["status"])},
        link=("voice_agent", "id"),
    ),
    "voice_agent_versions": _plain_table(
        "table of the agent's versions",
        "Versions",
        [
            ("version", "Version", ""),
            ("status", "Status", ""),
            ("published_at", "Published", ""),
            ("published_by", "By", ""),
            ("tests", "Tests passed", "end"),
        ],
        rows=_studio_version_rows,
    ),
    "suite_results": _plain_table(
        "table of recent test runs",
        "Test runs",
        [
            ("version", "Version", ""),
            ("status", "Status", ""),
            ("passed", "Passed", "end"),
            ("critical_failed", "Critical failures", "end"),
            ("at", "Run", ""),
        ],
        rows=_suite_rows,
    ),
    "wallet_balance": _single("card", "card of the credit balance", _wallet_card),
    "credit_forecast": _forecast,
    "usage_breakdown": _usage,
    "invoices": _invoices,
    "pending_approvals": _plain_table(
        "table of requests waiting for approval",
        "Waiting for approval",
        [
            ("what", "Request", ""),
            ("requested_by", "Requested by", ""),
            ("awaiting_me", "Waiting for me", ""),
            ("expires_at", "Expires", ""),
        ],
        rows=_approval_rows,
    ),
    "audit_search": _plain_table(
        "table of audit log entries",
        "Audit log",
        [
            ("at", "When", ""),
            ("who", "Who", ""),
            ("action", "Action", ""),
            ("record", "Record", ""),
        ],
        rows=_audit_rows,
    ),
    "my_notifications": _plain_table(
        "table of your notifications",
        "Notifications",
        [("title", "Notification", ""), ("read", "Status", ""), ("at", "When", "")],
        rows=_notification_rows,
    ),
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
