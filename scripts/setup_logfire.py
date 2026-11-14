#!/usr/bin/env python3
"""Provision Logfire dashboards and starter alerts for Kora CX.

Requires a project API key with Dashboards + Alerts management scopes
(not the app write token alone). Set credentials in the environment or a
local ``.env`` — never commit them.

Usage::

    export LOGFIRE_API_KEY=...          # project API key
    export LOGFIRE_PROJECT_ID=...       # UUID from project settings
    # optional overrides:
    # export LOGFIRE_API_BASE_URL=https://api-eu.pydantic.dev
    # export LOGFIRE_SERVICE_NAME=huzzy-cx-api

    uv run python scripts/setup_logfire.py

Idempotent for dashboards: if the slug already exists (HTTP 409), the script
prints the existing slug and continues. Alerts are created only when no alert
with the same name already exists.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]


def _load_dotenv() -> None:
    env_path = ROOT / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        os.environ.setdefault(key, value)


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        print(f"Missing required env var: {name}", file=sys.stderr)
        sys.exit(1)
    return value


def _api_base() -> str:
    return os.environ.get("LOGFIRE_API_BASE_URL", "https://api-us.pydantic.dev").rstrip(
        "/"
    )


def _service_name() -> str:
    return os.environ.get("LOGFIRE_SERVICE_NAME", "huzzy-cx-api")


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _ts_query(sql: str) -> dict[str, Any]:
    return {
        "kind": "TimeSeriesQuery",
        "spec": {
            "plugin": {
                "kind": "LogfireTimeSeriesQuery",
                "spec": {"query": sql},
            }
        },
    }


def _panel(
    name: str,
    *,
    kind: str,
    query: str,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "kind": "Panel",
        "spec": {
            "display": {"name": name},
            "plugin": {"kind": kind, "spec": settings or {}},
            "queries": [_ts_query(query)],
        },
    }


def build_api_dashboard(service: str) -> dict[str, Any]:
    """Perses definition for API request rate, errors, and latency."""
    svc = service.replace("'", "''")
    http_filter = (
        "attributes->>'http.route' IS NOT NULL "
        "OR attributes->>'http.request.method' IS NOT NULL"
    )

    request_rate = f"""
SELECT
  time_bucket($resolution, start_timestamp) AS time,
  count(*) AS "Requests"
FROM records
WHERE service_name = '{svc}' AND ({http_filter})
GROUP BY time
ORDER BY time
""".strip()

    error_rate = f"""
SELECT
  time_bucket($resolution, start_timestamp) AS time,
  count(*) FILTER (
    WHERE (attributes->>'http.response.status_code')::int >= 500
       OR is_exception
  ) AS "5xx / exceptions",
  count(*) AS "All spans"
FROM records
WHERE service_name = '{svc}'
GROUP BY time
ORDER BY time
""".strip()

    latency = f"""
SELECT
  time_bucket($resolution, start_timestamp) AS time,
  avg(duration) / 1e6 AS "Avg ms",
  approx_percentile_cont(0.95) WITHIN GROUP (ORDER BY duration) / 1e6 AS "p95 ms"
FROM records
WHERE service_name = '{svc}' AND ({http_filter})
GROUP BY time
ORDER BY time
""".strip()

    top_routes = f"""
SELECT
  time_bucket($resolution, start_timestamp) AS time,
  coalesce(attributes->>'http.route', span_name) AS route,
  count(*) AS "Requests"
FROM records
WHERE service_name = '{svc}' AND ({http_filter})
GROUP BY time, route
ORDER BY time
""".strip()

    panels = {
        "request_rate": _panel(
            "Request rate",
            kind="TimeSeriesChart",
            query=request_rate,
            settings={
                "legend": {"position": "bottom"},
                "yAxis": {"format": {"unit": "ops/sec"}},
            },
        ),
        "errors": _panel(
            "Errors vs traffic",
            kind="TimeSeriesChart",
            query=error_rate,
            settings={"legend": {"position": "bottom"}},
        ),
        "latency": _panel(
            "Latency (avg / p95)",
            kind="TimeSeriesChart",
            query=latency,
            settings={
                "legend": {"position": "bottom"},
                "yAxis": {"format": {"unit": "milliseconds"}},
            },
        ),
        "routes": _panel(
            "Traffic by route",
            kind="TimeSeriesChart",
            query=top_routes,
            settings={"legend": {"position": "bottom"}},
        ),
    }

    layouts = [
        {
            "kind": "Grid",
            "spec": {
                "display": {"title": "Kora CX API", "collapse": {"open": True}},
                "items": [
                    {
                        "x": 0,
                        "y": 0,
                        "width": 12,
                        "height": 7,
                        "content": {"$ref": "#/spec/panels/request_rate"},
                    },
                    {
                        "x": 12,
                        "y": 0,
                        "width": 12,
                        "height": 7,
                        "content": {"$ref": "#/spec/panels/errors"},
                    },
                    {
                        "x": 0,
                        "y": 7,
                        "width": 12,
                        "height": 7,
                        "content": {"$ref": "#/spec/panels/latency"},
                    },
                    {
                        "x": 12,
                        "y": 7,
                        "width": 12,
                        "height": 7,
                        "content": {"$ref": "#/spec/panels/routes"},
                    },
                ],
            },
        }
    ]

    return {
        "kind": "Dashboard",
        "metadata": {"name": "Kora CX API"},
        "spec": {
            "display": {
                "name": "Kora CX API",
                "description": (
                    f"Request rate, errors, and latency for service `{service}`."
                ),
            },
            "variables": [
                {
                    "kind": "ListVariable",
                    "spec": {
                        "name": "resolution",
                        "allowMultiple": False,
                        "allowAllValue": False,
                        "plugin": {"kind": "TimeBucketVariable", "spec": {}},
                    },
                }
            ],
            "panels": panels,
            "layouts": layouts,
            "duration": "1h",
            "refreshInterval": "30s",
        },
    }


def build_alerts(service: str) -> list[dict[str, Any]]:
    svc = service.replace("'", "''")
    return [
        {
            "name": "Kora CX API exceptions",
            "description": (
                "Fires when the API service records exception spans in the window."
            ),
            "query": (
                "SELECT count(*) AS exceptions\n"
                "FROM records\n"
                f"WHERE service_name = '{svc}' AND is_exception\n"
                "HAVING count(*) > 0"
            ),
            "time_window": "PT15M",
            "frequency": "PT5M",
            "watermark": "PT2M",
            "notify_when": "starts_having_matches",
            "active": True,
            "environments": [],
        },
        {
            "name": "Kora CX API 5xx responses",
            "description": "Fires when HTTP 5xx responses appear for the API service.",
            "query": (
                "SELECT count(*) AS errors\n"
                "FROM records\n"
                f"WHERE service_name = '{svc}'\n"
                "  AND (attributes->>'http.response.status_code')::int >= 500\n"
                "HAVING count(*) > 0"
            ),
            "time_window": "PT15M",
            "frequency": "PT5M",
            "watermark": "PT2M",
            "notify_when": "starts_having_matches",
            "active": True,
            "environments": [],
        },
    ]


def create_dashboard(
    client: httpx.Client,
    *,
    project_id: str,
    name: str,
    slug: str,
    definition: dict[str, Any],
) -> None:
    url = f"{_api_base()}/v1/projects/{project_id}/dashboards/"
    payload = {"name": name, "slug": slug, "definition": definition}
    response = client.post(url, json=payload)
    if response.status_code in {200, 201}:
        body = response.json()
        print(f"Created dashboard: {body.get('dashboard_slug', slug)}")
        return
    if response.status_code == 409:
        print(f"Dashboard already exists: {slug}")
        return
    print(
        f"Failed to create dashboard {slug}: {response.status_code} {response.text}",
        file=sys.stderr,
    )
    sys.exit(1)


def list_alert_names(client: httpx.Client, *, project_id: str) -> set[str]:
    url = f"{_api_base()}/v1/projects/{project_id}/alerts/"
    response = client.get(url)
    if response.status_code != 200:
        print(
            f"Failed to list alerts: {response.status_code} {response.text}",
            file=sys.stderr,
        )
        sys.exit(1)
    data = response.json()
    if isinstance(data, list):
        items = data
    else:
        items = data.get("items", data.get("alerts", []))
    names: set[str] = set()
    for item in items:
        if isinstance(item, dict) and item.get("name"):
            names.add(item["name"])
    return names


def create_alert(
    client: httpx.Client, *, project_id: str, alert: dict[str, Any]
) -> None:
    url = f"{_api_base()}/v1/projects/{project_id}/alerts/"
    response = client.post(url, json=alert)
    if response.status_code in {200, 201}:
        print(f"Created alert: {alert['name']}")
        return
    print(
        f"Failed to create alert {alert['name']}: "
        f"{response.status_code} {response.text}",
        file=sys.stderr,
    )
    sys.exit(1)


def main() -> None:
    _load_dotenv()
    api_key = _require("LOGFIRE_API_KEY")
    project_id = _require("LOGFIRE_PROJECT_ID")
    service = _service_name()

    print(f"API base: {_api_base()}")
    print(f"Project:  {project_id}")
    print(f"Service:  {service}")

    with httpx.Client(headers=_headers(api_key), timeout=60.0) as client:
        create_dashboard(
            client,
            project_id=project_id,
            name="Kora CX API",
            slug="kora-cx-api",
            definition=build_api_dashboard(service),
        )

        existing = list_alert_names(client, project_id=project_id)
        for alert in build_alerts(service):
            if alert["name"] in existing:
                print(f"Alert already exists: {alert['name']}")
                continue
            create_alert(client, project_id=project_id, alert=alert)

    print(
        json.dumps(
            {
                "ok": True,
                "dashboard_slug": "kora-cx-api",
                "ui_hint": (
                    "Open your Logfire project → Dashboards → Kora CX API. "
                    "Attach a notification channel to the new alerts when ready."
                ),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
