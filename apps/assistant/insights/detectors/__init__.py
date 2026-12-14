"""One module per detector (ASK-DI-10). Each has
``async def detect(window) -> list[Candidate]``, deterministic and grounded
in the same metrics Reports shows."""

from apps.assistant.insights.detectors import (
    best_day,
    campaign_health,
    cost_trend,
    metric_shift,
    queue_health,
    reason_spike,
    version_regression,
)

DETECTORS = {
    "metric_shift": metric_shift.detect,
    "reason_spike": reason_spike.detect,
    "version_regression": version_regression.detect,
    "queue_health": queue_health.detect,
    "cost_trend": cost_trend.detect,
    "campaign_health": campaign_health.detect,
    "best_day": best_day.detect,
}
