"""Build the OpenAPI document published with the developer docs.

It starts from the real API schema, keeps only the endpoints listed in
``operations`` and adds what readers need: descriptions, examples and errors.
"""

import json
import re
from typing import Any

from django.conf import settings

from apps.developer.public_api import examples
from apps.developer.public_api.events import build_webhooks
from apps.developer.public_api.fields import (
    CHOICES,
    PARAMETER_VALUES,
    field_description,
    parameter_description,
)
from apps.developer.public_api.operations import OPERATIONS, TAGS, PublicOperation
from apps.developer.public_api.schemas import RESPONSES as DICT_RESPONSES

SCHEMA_REF = "#/components/schemas/"
SECURITY_SCHEME = "bearerAuth"

ERROR_SCHEMA = {
    "type": "object",
    "description": "Either `detail`, or `code` and `message`.",
    "properties": {
        "detail": {"description": "What went wrong: text, or a list of bad fields."},
        "code": {"type": "string", "description": "Stable name for the problem."},
        "message": {"type": "string", "description": "What went wrong, in words."},
        "context": {
            "type": "object",
            "description": "Extra detail, when there is any.",
        },
    },
}

_BAD_ID = {
    "detail": [
        {
            "type": "uuid_parsing",
            "loc": ["path"],
            "msg": "Input should be a valid UUID",
        }
    ]
}


BAD_REQUESTS: dict[str, dict[str, Any]] = {
    "Campaigns": {"detail": "Only running campaigns can be paused."},
    "Callbacks": {"detail": "Choose a voice agent that is active and published."},
    "Webhook endpoints": {
        "code": "validation_error",
        "message": "Enter a full https:// address for the endpoint.",
        "context": {},
    },
}


def _forbidden(scope: str) -> dict[str, Any]:
    return {
        "code": "permission_denied",
        "message": f"Missing permission: {scope}",
        "context": {"required_permission": scope, "role": "api_consumer"},
    }


def _error(description: str, example: dict[str, Any]) -> dict[str, Any]:
    return {
        "description": description,
        "content": {
            "application/json": {
                "schema": {"$ref": f"{SCHEMA_REF}Error"},
                "example": example,
            }
        },
    }


def _errors(operation: PublicOperation) -> dict[str, Any]:
    if operation.scope is None:
        return {}

    errors = {
        "401": _error(
            "The API key is missing, wrong, expired or revoked.",
            {"detail": "Unauthorized"},
        ),
        "403": _error(
            f"The key does not have the `{operation.scope}` scope.",
            _forbidden(operation.scope),
        ),
        "422": _error("A value in the request is not valid.", _BAD_ID),
        "429": _error(
            "Too many requests. Wait for the seconds in `Retry-After`.",
            {"code": "rate_limited", "message": "Too many requests.", "context": {}},
        ),
    }

    if operation.method in ("post", "patch"):
        errors["400"] = _error(
            "The request is not allowed, or not in the current state.",
            BAD_REQUESTS[operation.tag],
        )

    if operation.path.count("{") > 1:
        errors["404"] = _error(
            "Nothing with this ID exists in your workspace.", {"detail": "Not Found"}
        )

    return errors


def _set_values(schema: dict[str, Any], values: list[str]) -> None:
    """List the allowed values, on the text branch when the field may be null."""

    options = schema.get("anyOf", [schema])
    text = next(option for option in options if option.get("type") == "string")
    text["enum"] = list(values)


def _parameters(operation: PublicOperation, source: dict) -> list[dict[str, Any]]:
    parameters = []
    for parameter in source.get("parameters", []):
        name = parameter["name"]
        key = f"{operation.operation_id}.{name}"
        if key in PARAMETER_VALUES:
            _set_values(parameter["schema"], PARAMETER_VALUES[key])

        parameter["description"] = parameter_description(operation.operation_id, name)
        parameters.append(parameter)

    return parameters


def _success(operation: PublicOperation, source: dict) -> dict[str, Any]:
    code = next(code for code in source["responses"] if str(code).startswith("2"))
    content = source["responses"][code].get("content", {})
    schema = content.get("application/json", {}).get("schema")
    if schema is None and operation.operation_id not in examples.RESPONSES:
        return {str(code): {"description": "Success. Nothing is returned."}}

    documented = DICT_RESPONSES.get(operation.operation_id)
    if documented:
        schema = {"$ref": f"{SCHEMA_REF}{documented.__name__}"}

    body: dict[str, Any] = {
        "application/json": {
            "schema": schema,
            "example": examples.RESPONSES[operation.operation_id],
        }
    }

    if operation.operation_id == "exportInteractions":
        body["text/csv"] = {
            "schema": {"type": "string"},
            "example": examples.EXPORT_CSV,
        }

    return {str(code): {"description": "Success", "content": body}}


def _build_operation(operation: PublicOperation, source: dict) -> dict[str, Any]:
    description = operation.description

    if operation.scope:
        description += f"\n\nRequires the `{operation.scope}` scope."

    built = {
        "operationId": operation.operation_id,
        "tags": [operation.tag],
        "summary": operation.title,
        "description": description,
        "parameters": _parameters(operation, source),
        "responses": {**_success(operation, source), **_errors(operation)},
        "security": [{SECURITY_SCHEME: []}] if operation.scope else [],
    }

    if "requestBody" in source:
        body = source["requestBody"]
        body["content"]["application/json"]["example"] = examples.REQUESTS[
            operation.operation_id
        ]
        built["requestBody"] = body

    return built


def _add_dict_schemas(schemas: dict[str, Any]) -> None:
    for model in DICT_RESPONSES.values():
        schema = model.model_json_schema(
            ref_template=SCHEMA_REF + "{model}", mode="serialization"
        )
        schemas.update(schema.pop("$defs", {}))
        schemas[model.__name__] = schema


def _used_schemas(paths: dict, schemas: dict[str, Any]) -> dict[str, Any]:
    used: dict[str, Any] = {}
    waiting = _references(paths)
    while waiting:
        name = waiting.pop()
        if name not in used:
            used[name] = schemas[name]
            waiting |= _references(schemas[name])

    return dict(sorted(used.items()))


def _references(node: Any) -> set[str]:
    return set(re.findall(rf'"{SCHEMA_REF}([^"]+)"', json.dumps(node)))


def _describe_fields(schemas: dict[str, Any]) -> None:
    for name, schema in schemas.items():
        if name == "Error":
            continue

        # Docstrings are written for developers of Kora, not for readers.
        schema.pop("description", None)

        for field, body in schema.get("properties", {}).items():
            body["description"] = field_description(name, field)
            choices = CHOICES.get(f"{name}.{field}")
            if choices:
                _set_values(body, choices.values)


def _source_schema() -> dict[str, Any]:
    # Imported here: config.api imports every app's views.
    from config.api import api

    # A plain copy, so our changes never reach the API's own schema.
    return json.loads(json.dumps(api.get_openapi_schema(path_prefix=""), default=str))


def build_public_openapi() -> dict[str, Any]:
    source = _source_schema()
    source_paths = {
        "/" + path.lstrip("/"): item for path, item in source["paths"].items()
    }
    paths: dict[str, Any] = {}
    for operation in OPERATIONS:
        found = source_paths[operation.path][operation.method]
        paths.setdefault(operation.path, {})[operation.method] = _build_operation(
            operation, found
        )

    schemas = {**source["components"]["schemas"], "Error": ERROR_SCHEMA}
    _add_dict_schemas(schemas)
    schemas = _used_schemas(paths, schemas)
    _describe_fields(schemas)

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Kora API",
            "version": source["info"]["version"],
            "description": "Read conversations, run campaigns, request callbacks "
            "and manage webhooks.",
        },
        "servers": [{"url": f"{settings.DEVELOPER_DOCS_API_URL}/api/v1"}],
        "tags": [{"name": n, "description": text} for n, text in TAGS.items()],
        "paths": paths,
        "components": {
            "schemas": schemas,
            "securitySchemes": {
                SECURITY_SCHEME: {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "Your API key, such as `kora_live_...`.",
                }
            },
        },
        "webhooks": build_webhooks(),
    }
