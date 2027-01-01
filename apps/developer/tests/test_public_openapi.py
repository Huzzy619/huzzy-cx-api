"""The published API reference matches what an API key can really do."""

import json
import re
from uuid import uuid4

import jsonschema
import pytest
from django.core.management import CommandError, call_command

from apps.developer.catalog import PUBLIC_EVENT_NAMES
from apps.developer.models import APIKey
from apps.developer.public_api.examples import REQUESTS
from apps.developer.public_api.openapi import build_public_openapi
from apps.developer.public_api.operations import LEFT_OUT, ONE_ENDPOINT, OPERATIONS
from apps.developer.scopes import PUBLIC_SCOPE_NAMES
from apps.developer.tests.conftest import accepts_keys
from config.api import api
from testkit import factories

METHODS = ("get", "post", "put", "patch", "delete")
# Vendors behind the platform, test keys and sprint references stay out of the docs.
FORBIDDEN = re.compile(
    r"livekit|svix|lago(?!s)|paystack|temporal|celery|redis|kora_test|/internal"
    r"|\b(MOB|STUDIO|INS|ACT|INT|SPACE)-\d",
    re.IGNORECASE,
)

NOTHING_RETURNED = {
    ("delete", ONE_ENDPOINT),
    ("post", ONE_ENDPOINT + "/deliveries/{message_id}/retry"),
}

SCOPED = [operation for operation in OPERATIONS if operation.scope]


@pytest.fixture(scope="module")
def spec():
    return build_public_openapi()


def _operations(spec):
    for path, item in spec["paths"].items():
        for method in METHODS:
            if method in item:
                yield method, path, item[method]


@pytest.mark.unit
def test_spec_holds_exactly_the_listed_operations(spec):
    published = {(method, path) for method, path, _ in _operations(spec)}
    assert published == {(o.method, o.path) for o in OPERATIONS}


@pytest.mark.unit
def test_spec_has_no_vendor_or_internal_wording(spec):
    found = FORBIDDEN.search(json.dumps(spec))
    assert found is None, f"{found.group(0)!r} is in the public spec"


@pytest.mark.unit
def test_every_operation_and_field_is_described(spec):
    for method, path, operation in _operations(spec):
        assert operation["summary"] and operation["description"], (method, path)
        for parameter in operation.get("parameters", []):
            assert parameter.get("description"), (path, parameter["name"])

    missing = [
        f"{name}.{field}"
        for name, schema in spec["components"]["schemas"].items()
        for field, body in schema.get("properties", {}).items()
        if not body.get("description")
    ]

    assert missing == []


@pytest.mark.unit
def test_examples_match_their_schemas(spec):
    def check(content, where):
        for media in content.values():
            if "example" in media and "schema" in media:
                schema = {**media["schema"], "components": spec["components"]}
                try:
                    jsonschema.validate(media["example"], schema)
                except jsonschema.ValidationError as exc:
                    raise AssertionError(f"{where}: {exc.message}") from exc

    for method, path, operation in _operations(spec):
        success = next(
            body for code, body in operation["responses"].items() if code[0] == "2"
        )
        if "content" not in success:
            assert (method, path) in NOTHING_RETURNED
            continue

        assert all("example" in media for media in success["content"].values()), path
        check(success["content"], f"{method} {path}")

        if "requestBody" in operation:
            check(operation["requestBody"]["content"], f"{method} {path} body")

    for name, item in spec["webhooks"].items():
        check(item["post"]["requestBody"]["content"], name)


@pytest.mark.unit
def test_every_reference_resolves_and_no_schema_is_unused(spec):
    used = set(re.findall(r'"#/components/schemas/([^"]+)"', json.dumps(spec)))
    assert used == set(spec["components"]["schemas"])


@pytest.mark.unit
def test_spec_covers_every_webhook_event(spec):
    assert set(spec["webhooks"]) == PUBLIC_EVENT_NAMES


async def _key(owner, scopes) -> dict[str, str]:
    _, secret = await APIKey.agenerate(owner.organisation, "Docs", list(scopes))
    return {"Authorization": f"Bearer {secret}"}


async def _url(owner, path: str) -> str:
    """A real address: an interaction is looked up before its scope is checked."""

    values = {"organisation_id": owner.organisation.id, "version": 1}

    if "{interaction_id}" in path:
        interaction = await factories.InteractionFactory.create(
            organisation=owner.organisation
        )
        values["interaction_id"] = interaction.id

    return "/api/v1" + re.sub(
        r"\{(\w+)\}", lambda match: str(values.get(match[1], uuid4())), path
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "operation", SCOPED, ids=lambda operation: operation.operation_id
)
async def test_operation_needs_exactly_its_documented_scope(
    client, owner, operation, fake_svix, settings
):
    settings.SVIX_AUTH_TOKEN = "testsk_x"
    url = await _url(owner, operation.path)
    sent = REQUESTS.get(operation.operation_id, {})
    body = {} if operation.method == "get" else {"json": sent}
    call = getattr(client, operation.method)

    allowed = await call(url, headers=await _key(owner, [operation.scope]), **body)
    assert allowed.status_code in (200, 201, 204, 404), allowed.content

    others = PUBLIC_SCOPE_NAMES - {operation.scope}
    refused = await call(url, headers=await _key(owner, others), **body)
    assert refused.status_code == 403, refused.content


@pytest.mark.integration
async def test_new_routes_a_key_can_read_must_be_documented_or_left_out(client, owner):
    """Adding a route that keys can reach fails here until someone decides."""

    headers = await _key(owner, PUBLIC_SCOPE_NAMES)
    decided = {(o.method, o.path) for o in OPERATIONS} | set(LEFT_OUT)
    undecided = []
    for path, item in api.get_openapi_schema(path_prefix="").get("paths", {}).items():
        path = "/" + path.lstrip("/")
        if "get" not in item or "{organisation_id}" not in path:
            continue
        if ("get", path) in decided:
            continue

        # Some routes need a list of IDs before they check the permission.
        url = f"{await _url(owner, path)}?ids={uuid4()}"
        response = await client.get(url, headers=headers)
        if response.status_code not in (401, 403):
            undecided.append((path, response.status_code))

    assert not undecided, f"List these in operations.py: {undecided}"


@pytest.mark.integration
def test_routes_guarded_by_a_public_scope_are_documented_or_left_out():
    decided = {(o.method, o.path) for o in OPERATIONS} | set(LEFT_OUT)
    undecided = []
    for prefix, router in api._routers:
        for route, view in router.path_operations.items():
            for operation in view.operations:
                needs = getattr(operation.view_func, "required_permissions", None)

                if not accepts_keys(router, operation):
                    continue
                if needs is None or not set(needs) <= PUBLIC_SCOPE_NAMES:
                    continue

                path = "/" + f"{prefix}/{route}".replace("//", "/").strip("/")
                undecided += [
                    (method.lower(), path)
                    for method in operation.methods
                    if (method.lower(), path) not in decided
                ]

    assert not undecided, f"List these in operations.py: {undecided}"


@pytest.mark.unit
def test_export_check_fails_on_a_stale_file(tmp_path):
    (tmp_path / "docs.json").write_text("{}")

    with pytest.raises(CommandError):
        call_command("export_public_openapi", "--check", f"--docs-dir={tmp_path}")

    call_command("export_public_openapi", f"--docs-dir={tmp_path}")
    call_command("export_public_openapi", "--check", f"--docs-dir={tmp_path}")
