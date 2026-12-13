"""Vendor-neutral metrics for app code.

Instruments come from the global OpenTelemetry meter. Logfire registers itself
as that meter's provider at startup (config/observability.py), and it also
exports to any OTLP backend named by the standard ``OTEL_EXPORTER_OTLP_*``
variables. Changing the observability vendor therefore never touches the
code that records metrics. Before a provider is set, or under test, the
instruments are no-ops.
"""

from opentelemetry import metrics

_meter = metrics.get_meter("kora")


def counter(name: str, *, description: str = "", unit: str = "") -> metrics.Counter:
    return _meter.create_counter(name, unit=unit, description=description)


def histogram(name: str, *, description: str = "", unit: str = "") -> metrics.Histogram:
    return _meter.create_histogram(name, unit=unit, description=description)
