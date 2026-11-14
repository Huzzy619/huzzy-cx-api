"""Shared shapes for dashboard payloads (all JSON-serialisable)."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta

from django.db.models import Count, QuerySet
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.common.admin_base import STATUS_LABELS

# Palette resolved by Unfold's chart JS (var(--…) is read from the page CSS).
SERIES_COLORS = [
    "var(--color-primary-600)",
    "var(--color-primary-300)",
    "#10b981",
    "#f59e0b",
    "#ef4444",
    "#06b6d4",
    "#8b5cf6",
    "#64748b",
]


def status_variant(status: str | None) -> str:
    return STATUS_LABELS.get((status or "").lower(), "")


def day_range(days: int) -> list[date]:
    today = timezone.localdate()
    return [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]


def start_of_window(days: int) -> datetime:
    start = timezone.localdate() - timedelta(days=days - 1)
    return timezone.make_aware(datetime.combine(start, datetime.min.time()))


def start_of_today() -> datetime:
    return timezone.make_aware(
        datetime.combine(timezone.localdate(), datetime.min.time())
    )


def daily_counts(
    qs: QuerySet, field: str, days: int, *, split_by: str | None = None
) -> dict[str, dict[str, int]]:
    """{series: {iso_date: count}} for rows whose ``field`` falls in the window."""
    qs = qs.filter(**{f"{field}__gte": start_of_window(days)}).annotate(
        _day=TruncDate(field)
    )
    group = ["_day", split_by] if split_by else ["_day"]
    out: dict[str, dict[str, int]] = {}
    for row in qs.values(*group).annotate(_n=Count("pk")).order_by():
        series = str(row[split_by]) if split_by else "total"
        out.setdefault(series, {})[row["_day"].isoformat()] = row["_n"]
    return out


def series_chart(
    counts: Mapping[str, Mapping[str, int]],
    days: int,
    *,
    labels: Mapping[str, str] | None = None,
) -> str:
    """Line/bar chart JSON, zero-filling missing days."""
    window = day_range(days)
    datasets = []
    for index, (series, by_day) in enumerate(sorted(counts.items())):
        color = SERIES_COLORS[index % len(SERIES_COLORS)]
        datasets.append(
            {
                "label": (labels or {}).get(series, series.replace("_", " ").title()),
                "data": [by_day.get(day.isoformat(), 0) for day in window],
                "backgroundColor": color,
                "borderColor": color,
            }
        )
    if not datasets:
        datasets.append(
            {
                "label": "Total",
                "data": [0 for _ in window],
                "backgroundColor": SERIES_COLORS[0],
                "borderColor": SERIES_COLORS[0],
            }
        )
    return json.dumps(
        {"labels": [day.strftime("%d %b") for day in window], "datasets": datasets}
    )


def breakdown(qs: QuerySet, field: str, *, limit: int = 8) -> list[dict]:
    """[{key, label, count, percent, variant}] sorted by count desc."""
    rows = list(qs.values(field).annotate(_n=Count("pk")).order_by("-_n")[:limit])
    total = sum(row["_n"] for row in rows) or 0
    return [
        {
            "key": str(row[field]),
            "label": str(row[field] or "—").replace("_", " ").title(),
            "count": row["_n"],
            "percent": round(100 * row["_n"] / total, 1) if total else 0,
            "variant": status_variant(str(row[field])),
        }
        for row in rows
    ]


def doughnut_chart(items: Iterable[Mapping]) -> str:
    items = list(items)
    return json.dumps(
        {
            "labels": [item["label"] for item in items],
            "datasets": [
                {
                    "data": [item["count"] for item in items],
                    "backgroundColor": [
                        SERIES_COLORS[i % len(SERIES_COLORS)] for i in range(len(items))
                    ],
                }
            ],
        }
    )


def kpi(
    title: str,
    value,
    *,
    icon: str = "",
    footer: str = "",
    href: str = "",
    variant: str = "",
) -> dict:
    return {
        "title": title,
        "value": value,
        "icon": icon,
        "footer": footer,
        "href": href,
        "variant": variant,
    }


def percent(part: int, whole: int) -> str:
    return f"{(100 * part / whole):.1f}%" if whole else "—"


def delta_footer(today: int, yesterday: int) -> str:
    if not yesterday:
        return "vs. 0 yesterday" if today else "No activity yesterday"
    change = 100 * (today - yesterday) / yesterday
    sign = "+" if change >= 0 else ""
    return f"{sign}{change:.0f}% vs. yesterday ({yesterday})"


def table(
    headers: list[str], rows: list[list], *, links: list[str] | None = None
) -> dict:
    """Payload for backoffice/includes/data_table.html.

    Cells may be plain values or ``label_cell`` dicts rendered as Unfold labels.
    ``links`` (same length as rows) makes the first cell a link.
    """
    links = links or []

    def cell(value) -> dict:
        if isinstance(value, dict):
            return {
                "text": value["text"],
                "variant": value.get("variant", ""),
                "label": True,
            }
        return {"text": "—" if value is None else value, "label": False}

    return {
        "headers": headers,
        "rows": [
            {
                "cells": [cell(value) for value in row],
                "link": links[index] if index < len(links) else "",
            }
            for index, row in enumerate(rows)
        ],
    }


def label_cell(value: str | None) -> dict:
    return {"text": (value or "—").replace("_", " "), "variant": status_variant(value)}
