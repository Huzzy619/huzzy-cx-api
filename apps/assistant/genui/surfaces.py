"""Server-built Ask Kora surfaces: a fixed layout per kind, filled with data.

Each builder returns the A2UI 1.0 operations for one surface. The layout lives
here, the values go in the data model, and props read them with ``@path``
bindings, so the model never writes layout for these answers (ASK-AGUI-22).
"""

from typing import Any
from uuid import uuid4

from apps.assistant.genui.catalog import catalog_id, validate_components
from apps.assistant.genui.operations import bind, create_surface


def _surface(
    kind: str, components: list[dict[str, Any]], data_model: dict[str, Any]
) -> list[dict[str, Any]]:
    validate_components(components, data_model)
    surface_id = f"{kind}-{uuid4().hex[:12]}"
    return [
        create_surface(
            surface_id,
            catalog_id=catalog_id(),
            components=components,
            data_model=data_model,
        )
    ]


def metric_card(
    *,
    label: str,
    value: str,
    delta: str | None = None,
    trend: str | None = None,
    caption: str | None = None,
) -> list[dict[str, Any]]:
    data = {"label": label, "value": value}
    for key, optional in (("delta", delta), ("trend", trend), ("caption", caption)):
        if optional is not None:
            data[key] = optional
    component: dict[str, Any] = {"id": "root", "component": "MetricCard"}
    component.update({key: bind(f"/{key}") for key in data})
    return _surface("metric", [component], data)


def timeseries_chart(
    *, title: str, series: list[dict[str, Any]], unit: str | None = None
) -> list[dict[str, Any]]:
    data: dict[str, Any] = {"title": title, "series": series}
    component: dict[str, Any] = {
        "id": "root",
        "component": "Chart",
        "kind": "line",
        "title": bind("/title"),
        "series": bind("/series"),
    }
    if unit is not None:
        data["unit"] = unit
        component["unit"] = bind("/unit")
    return _surface("chart", [component], data)


def data_table(
    *,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    title: str | None = None,
) -> list[dict[str, Any]]:
    data: dict[str, Any] = {"columns": columns, "rows": rows}
    component: dict[str, Any] = {
        "id": "root",
        "component": "DataTable",
        "columns": bind("/columns"),
        "rows": bind("/rows"),
    }
    if title is not None:
        data["title"] = title
        component["title"] = bind("/title")
    return _surface("table", [component], data)


def kpi_overview(
    *,
    metrics: list[dict[str, Any]],
    chart: dict[str, Any],
    table: dict[str, Any],
) -> list[dict[str, Any]]:
    """Metric cards, a chart and a table in one stack: the AK00 demo answer."""

    components: list[dict[str, Any]] = []
    children: list[str] = []
    for index, metric in enumerate(metrics):
        component_id = f"metric-{index}"
        children.append(component_id)
        component: dict[str, Any] = {"id": component_id, "component": "MetricCard"}
        component.update({key: bind(f"/metrics/{index}/{key}") for key in metric})
        components.append(component)
    components.append(
        {
            "id": "chart",
            "component": "Chart",
            "kind": "line",
            "title": bind("/chart/title"),
            "series": bind("/chart/series"),
        }
    )
    components.append(
        {
            "id": "table",
            "component": "DataTable",
            "title": bind("/table/title"),
            "columns": bind("/table/columns"),
            "rows": bind("/table/rows"),
        }
    )
    children += ["chart", "table"]
    components.insert(
        0, {"id": "root", "component": "Stack", "gap": "md", "children": children}
    )
    data = {"metrics": metrics, "chart": chart, "table": table}
    return _surface("overview", components, data)
