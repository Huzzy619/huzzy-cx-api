"""The committed openapi.json is the mobile app's typed-client contract (M00)."""

import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.common.management.commands.export_openapi import render_schema

pytestmark = pytest.mark.unit


def test_render_is_deterministic_and_uses_bearer_auth():
    first = render_schema()
    assert first == render_schema()
    schema = json.loads(first)
    assert "bearerAuth" in schema["components"]["securitySchemes"]


def test_mobile_contract_routes_are_typed():
    paths = json.loads(render_schema())["paths"]

    def response_schema(path, method):
        content = paths[path][method]["responses"]["200"]["content"]
        return content["application/json"]["schema"]

    for path, method in [
        ("/api/v1/{organisation_id}/organisations/me", "get"),
        ("/api/v1/{organisation_id}/organisations/me", "patch"),
        ("/api/v1/{organisation_id}/notifications/read-all", "post"),
        ("/api/v1/auth/me", "get"),
    ]:
        assert "$ref" in json.dumps(response_schema(path, method)), (path, method)


def test_check_mode_flags_a_stale_file(tmp_path):
    target = tmp_path / "openapi.json"
    target.write_text("{}\n", encoding="utf-8")

    with pytest.raises(CommandError, match="stale"):
        call_command("export_openapi", "--check", "--output", str(target))

    call_command("export_openapi", "--output", str(target))
    call_command("export_openapi", "--check", "--output", str(target))
