"""The AK00 demo tools: headline figures with demo data, and a plan proposal.

Bound only when ``ASSISTANT_DEMO_TOOLS`` is on (development), so the dev
pages can show surfaces and the plan card before AK02 brings real tools.
"""

import json
from typing import Any

from langchain_core.tools import tool


@tool
def get_kpi_snapshot(period: str = "today") -> str:
    """Show headline contact-centre figures.

    ``period`` is today, yesterday or last_7_days.
    """

    return json.dumps(_demo_kpis(period))


@tool
def propose_plan(title: str, steps: list[str]) -> str:
    """Propose a plan of changes for the user to approve before anything runs."""

    # Never runs: the review_plan node handles this call with an interrupt.
    raise NotImplementedError


DEMO_TOOLS = {tool_.name: tool_ for tool_ in (get_kpi_snapshot, propose_plan)}


ANSWERED_PER_HOUR = [92, 188, 241, 230, 207, 126]


def _demo_kpis(period: str) -> dict[str, Any]:
    hours = ["08:00", "10:00", "12:00", "14:00", "16:00", "18:00"]
    return {
        "period": period,
        "metrics": [
            {
                "label": "Answered calls",
                "value": "1,284",
                "delta": "+4.1%",
                "trend": "up",
                "caption": "Demo data",
            },
            {
                "label": "Service level",
                "value": "87%",
                "delta": "-2 pts",
                "trend": "down",
                "caption": "Demo data",
            },
        ],
        "chart": {
            "title": "Calls per hour",
            "series": [
                {
                    "name": "Answered",
                    "points": [
                        {"x": hour, "y": y}
                        for hour, y in zip(hours, ANSWERED_PER_HOUR, strict=True)
                    ],
                }
            ],
        },
        "table": {
            "title": "Busiest queues",
            "columns": [
                {"key": "queue", "label": "Queue"},
                {"key": "waiting", "label": "Waiting", "align": "end"},
                {"key": "sla", "label": "Service level", "align": "end"},
            ],
            "rows": [
                {"queue": "Billing", "waiting": 7, "sla": "81%"},
                {"queue": "Support", "waiting": 4, "sla": "90%"},
                {"queue": "Sales", "waiting": 1, "sla": "97%"},
            ],
        },
    }


def overview_parts(data: dict[str, Any]) -> dict[str, Any]:
    return {key: data[key] for key in ("metrics", "chart", "table")}
