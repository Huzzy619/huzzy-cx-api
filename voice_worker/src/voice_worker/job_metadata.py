"""Parse LiveKit job metadata JSON into a plain dict."""

import json
from typing import Any


def parse_job_metadata(raw: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}
