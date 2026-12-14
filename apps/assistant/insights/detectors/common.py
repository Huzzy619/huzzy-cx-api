"""Helpers the detectors share."""

from datetime import datetime, timedelta

from apps.assistant.insights.candidate import Window

WEEKS = 4


def same_weekdays(
    window: Window, weeks: int = WEEKS
) -> list[tuple[datetime, datetime]]:
    """The same day of the week in each of the previous ``weeks`` weeks."""

    return [
        (window.frm - timedelta(days=7 * n), window.to - timedelta(days=7 * n))
        for n in range(1, weeks + 1)
    ]


def day_label(window: Window) -> str:
    return f"{window.day:%a %d %b}"


def pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}%"


def signed(value: float, unit: str = "") -> str:
    return f"{value:+,.1f}{unit}" if value % 1 else f"{value:+,.0f}{unit}"
