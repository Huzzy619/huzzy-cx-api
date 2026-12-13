"""Server-built A2UI 1.0 surfaces match the exported Kora catalog."""

import json

import pytest

from apps.assistant.genui import surfaces
from apps.assistant.genui.catalog import (
    CATALOG_PATH,
    CatalogError,
    catalog_id,
    validate_components,
)
from apps.assistant.graph import _demo_kpis

pytestmark = pytest.mark.unit


def test_catalog_is_the_exported_kora_catalog():
    catalog = json.loads(CATALOG_PATH.read_text())

    assert catalog["catalogId"] == "https://kora.cx/a2ui/assistant/v1"
    assert catalog["protocolVersion"] == "1.0"
    assert {"Stack", "MetricCard", "Chart", "DataTable"} <= set(catalog["components"])


def test_kpi_overview_is_one_valid_create_surface():
    data = _demo_kpis("today")

    operations = surfaces.kpi_overview(
        metrics=data["metrics"], chart=data["chart"], table=data["table"]
    )

    assert len(operations) == 1
    operation = operations[0]
    assert operation["version"] == "1.0"
    create = operation["createSurface"]
    assert create["catalogId"] == catalog_id()
    root = next(c for c in create["components"] if c["id"] == "root")
    assert root["component"] == "Stack"
    assert root["children"] == ["metric-0", "metric-1", "chart", "table"]
    assert create["dataModel"]["chart"]["series"][0]["name"] == "Answered"


@pytest.mark.parametrize(
    ("builder", "kwargs"),
    [
        (surfaces.metric_card, {"label": "Answered", "value": "12", "trend": "up"}),
        (
            surfaces.timeseries_chart,
            {
                "title": "Calls",
                "series": [{"name": "A", "points": [{"x": "1", "y": 2}]}],
            },
        ),
        (
            surfaces.data_table,
            {"columns": [{"key": "q", "label": "Queue"}], "rows": [{"q": "Billing"}]},
        ),
    ],
)
def test_each_builder_makes_a_valid_surface(builder, kwargs):
    (operation,) = builder(**kwargs)

    assert operation["createSurface"]["components"][0]["id"] == "root"


def test_unknown_component_is_rejected():
    with pytest.raises(CatalogError, match="unknown component"):
        validate_components([{"id": "root", "component": "Marquee"}])


def test_missing_required_prop_is_rejected():
    with pytest.raises(CatalogError, match="missing prop 'value'"):
        validate_components([{"id": "root", "component": "MetricCard", "label": "x"}])


def test_bound_value_of_the_wrong_type_is_rejected():
    with pytest.raises(CatalogError, match="MetricCard.trend"):
        surfaces.metric_card(label="Answered", value="12", trend="sideways")


def test_unknown_child_is_rejected():
    with pytest.raises(CatalogError, match="unknown children"):
        validate_components([{"id": "root", "component": "Stack", "children": ["x"]}])
