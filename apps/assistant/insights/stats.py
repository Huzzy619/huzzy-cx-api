"""Robust statistics for detectors: the median and a scaled MAD, so one odd
day in the baseline doesn't hide or fake a change."""

from statistics import median


def robust_z(value: float, baseline: list[float], floor: float) -> float:
    """How unusual ``value`` is against ``baseline``. ``floor`` is the
    smallest spread to assume, so a flat baseline doesn't make any change
    look infinite."""

    if not baseline:
        return 0.0

    middle = median(baseline)
    mad = median(abs(item - middle) for item in baseline) * 1.4826

    return (value - middle) / max(mad, floor)


def usual(baseline: list[float]) -> float:
    return median(baseline) if baseline else 0.0
