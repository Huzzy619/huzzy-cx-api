"""Integration API schemas. Secrets are accepted on write and never read back."""

from __future__ import annotations

from uuid import UUID

from ninja import Schema


class OpenApiSourceCreate(Schema):
    name: str
    base_url: str
    spec_url: str = ""
    spec: dict | None = None
    auth_type: str = "none"
    secret: dict | None = None


class McpSourceCreate(Schema):
    name: str
    mcp_server_url: str
    auth_type: str = "none"
    secret: dict | None = None


class SourceRead(Schema):
    id: UUID
    name: str
    source_type: str
    status: str
    auth_type: str
    base_url: str
    mcp_server_url: str
    last_error_class: str


class ToolRead(Schema):
    id: UUID
    name: str
    description: str
    action_tier: str
    status: str
    requires_idv: bool
    speech_hint: str
    proposed_by: str
    http_method: str
    http_path: str
    mcp_tool_name: str


class ExecuteInput(Schema):
    interaction_id: UUID
    tool_name: str
    parameters: dict = {}
    idempotency_key: str


class ExecuteOutput(Schema):
    status: str
    structured_result: dict
    speech_hint: str


class VerifyIdentityInput(Schema):
    interaction_id: UUID
    action: str
    code: str = ""


class VerifyIdentityOutput(Schema):
    challenge_id: UUID | None = None
    status: str
    customer_verified: bool
