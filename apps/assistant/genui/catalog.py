"""The Ask Kora catalog, and a check of server-built components against it.

``catalog.schema.json`` is generated from the web app's
``src/features/assistant/catalog/schema.ts`` by
``scripts/export-assistant-catalog.mts`` (never edit it by hand). It is an
A2UI 1.0 catalog: every prop also accepts a data binding or a function call,
which point at A2UI's ``common_types.json``.

The server only ever binds props to its own data model, so the check resolves
each ``{"@path"}`` against that data model and validates the resolved value
against the literal schema of the prop. A builder that drifts from the catalog
fails in tests instead of in a user's chat.
"""

import json
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

CATALOG_PATH = Path(__file__).with_name("catalog.schema.json")
# Envelope keys every A2UI component may carry besides its props.
_ENVELOPE_KEYS = {"id", "component", "catalogId", "metadata", "accessibility"}


class CatalogError(ValueError):
    """A server-built component does not match the catalog."""


@cache
def load_catalog() -> dict[str, Any]:
    return json.loads(CATALOG_PATH.read_text())


def catalog_id() -> str:
    return load_catalog()["catalogId"]


def _literal_schema(schema: Any) -> Any:
    """``schema`` without the binding and function-call alternatives."""

    if isinstance(schema, list):
        return [_literal_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    result = {key: _literal_schema(value) for key, value in schema.items()}
    options = result.get("anyOf")
    if isinstance(options, list):
        literal = [
            option
            for option in options
            if not (isinstance(option, dict) and "$ref" in option)
        ]

        result.pop("anyOf")

        if len(literal) == 1:
            result.update(literal[0])
        elif literal:
            result["anyOf"] = literal

    return result


def _resolve(pointer: str, data_model: dict[str, Any]) -> Any:
    value: Any = data_model
    for segment in pointer.strip("/").split("/"):
        if not segment:
            continue

        key = segment.replace("~1", "/").replace("~0", "~")

        if isinstance(value, list):
            value = value[int(key)]
        elif isinstance(value, dict) and key in value:
            value = value[key]
        else:
            raise CatalogError(f"binding {pointer!r} has no value in the data model")

    return value


def validate_components(
    components: list[dict[str, Any]], data_model: dict[str, Any] | None = None
) -> None:
    """Raise ``CatalogError`` when a component or a prop is not in the catalog."""

    definitions = load_catalog()["components"]
    data_model = data_model or {}
    ids = {component["id"] for component in components}
    if "root" not in ids:
        raise CatalogError('a surface needs a component with id "root"')

    for component in components:
        name = component.get("component")
        definition = definitions.get(name)
        if definition is None:
            raise CatalogError(f"unknown component {name!r}")

        properties = definition.get("properties", {})
        props = {
            key: value for key, value in component.items() if key not in _ENVELOPE_KEYS
        }
        for key in props:
            if key not in properties:
                raise CatalogError(f"{name}: unknown prop {key!r}")

        for key in definition.get("required", []):
            if key != "component" and key not in props:
                raise CatalogError(f"{name}: missing prop {key!r}")

        for key, value in props.items():
            schema = properties[key]
            if schema.get("$ref", "").endswith("/ChildList"):
                missing = [child for child in value if child not in ids]
                if missing:
                    raise CatalogError(f"{name}.{key}: unknown children {missing}")

                continue

            if isinstance(value, dict) and set(value) == {"@path"}:
                value = _resolve(value["@path"], data_model)

            validator = Draft202012Validator(_literal_schema(schema))
            errors = list(validator.iter_errors(value))
            if errors:
                raise CatalogError(f"{name}.{key}: {errors[0].message}")
