"""Server-built Ask Kora surfaces, made from catalog pieces.

The layout lives here, the values go in the data model, and props read them
with ``@path`` bindings, so the model never writes layout (ASK-AGUI-22).
"""

from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from apps.assistant.genui.catalog import CatalogError, catalog_id, validate_components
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


# Pieces (AK04) -----------------------------------------------------------
#
# A piece is one catalog component with literal props. ``surface`` puts the
# props in the data model and binds every prop to it, so stored surfaces carry
# their data and re-render exactly (ASK-UI-07). Several pieces share one
# surface in a ``Stack``.


@dataclass(frozen=True)
class Piece:
    component: str
    props: dict[str, Any]


def surface(pieces: list[Piece], *, kind: str = "answer") -> list[dict[str, Any]]:
    """One surface with the pieces in order. Raises ``CatalogError`` when a
    piece doesn't match the catalog."""

    if not pieces:
        raise CatalogError("a surface needs at least one piece")

    data: dict[str, Any] = {}
    components: list[dict[str, Any]] = []
    single = len(pieces) == 1
    for index, piece in enumerate(pieces):
        key = f"p{index}"
        props = {
            name: value for name, value in piece.props.items() if value is not None
        }
        data[key] = props
        component: dict[str, Any] = {
            "id": "root" if single else key,
            "component": piece.component,
        }
        component.update({name: bind(f"/{key}/{name}") for name in props})
        components.append(component)

    if not single:
        components.insert(
            0,
            {
                "id": "root",
                "component": "Stack",
                "gap": "md",
                "children": [f"p{index}" for index in range(len(pieces))],
            },
        )

    return _surface(kind, components, data)
