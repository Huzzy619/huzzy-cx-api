"""A2UI 1.0 operations, built on the server from tool results (ASK-UI-02).

CopilotKit's Python helpers (``copilotkit.a2ui``) still build v0.9 operations,
which the 1.0 engine rejects, so Ask Kora builds its own. The shapes follow
CopilotKit's validator (``@copilotkit/shared`` ``validateOperation``):

- every operation carries ``"version": "1.0"`` and exactly one operation key;
- ``createSurface`` may carry the components and the data model inline;
- a prop bound to the data model is ``{"@path": "/pointer"}``.

Surfaces reach the browser and the app as a ``render_ui`` tool call that the
graph emits itself (see ``apps.assistant.graph``); the runtime validates the
operations again against the catalog the client sent.
"""

from typing import Any

A2UI_VERSION = "1.0"
# The tool name the CopilotKit runtime watches for (GENERATIVE_UI_RENDER_TOOL).
RENDER_TOOL = "render_ui"
CHAT_TARGET = "chat"


def bind(pointer: str) -> dict[str, str]:
    """A prop value read from the surface data model at ``pointer``."""

    return {"@path": pointer}


def create_surface(
    surface_id: str,
    *,
    catalog_id: str,
    components: list[dict[str, Any]],
    data_model: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "surfaceId": surface_id,
        "catalogId": catalog_id,
        "components": components,
    }

    if data_model is not None:
        payload["dataModel"] = data_model

    return {"version": A2UI_VERSION, "createSurface": payload}


def update_data_model(surface_id: str, value: Any, path: str = "/") -> dict[str, Any]:
    return {
        "version": A2UI_VERSION,
        "updateDataModel": {"surfaceId": surface_id, "path": path, "value": value},
    }


def delete_surface(surface_id: str) -> dict[str, Any]:
    return {"version": A2UI_VERSION, "deleteSurface": {"surfaceId": surface_id}}


def render_ui_args(
    operations: list[dict[str, Any]], *, target: str = CHAT_TARGET
) -> dict[str, Any]:
    """The arguments of a ``render_ui`` call, as the runtime expects them."""

    return {"target": target, "operations": operations}
