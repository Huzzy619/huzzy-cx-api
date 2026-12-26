"""Integration API schemas. Secrets are accepted on write and never read back."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Schema
from pydantic import Field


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


class SourceCredentialsUpdate(Schema):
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
    hra_code: str = ""
    # Effective rule: requires_idv, or a linked action that needs a verified
    # customer. The model only sees the tool once the caller is verified.
    requires_verified_customer: bool = False
    classification_locked: bool = False
    # Plain wording for people; blank until someone saves it.
    display_name: str = ""
    summary: str = ""


class ToolWording(Schema):
    display_name: str
    summary: str


class ToolLabel(Schema):
    name: str
    label: str


class ToolUpdate(Schema):
    hra_code: str | None = None
    action_tier: Literal["read", "write", "high_risk"] | None = None
    requires_idv: bool | None = None
    display_name: str | None = Field(default=None, max_length=80)
    summary: str | None = Field(default=None, max_length=200)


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


class KnowledgeStatusRead(Schema):
    configured: bool
    collection: str
    message: str


class KnowledgeSourceCreate(Schema):
    name: str
    description: str = ""


class KnowledgeSourceUpdate(Schema):
    name: str | None = None
    description: str | None = None


class KnowledgeSourceRead(Schema):
    id: UUID
    name: str
    description: str
    status: str
    last_error_class: str
    document_count: int = 0
    indexed_count: int = 0


class KnowledgeDocumentCreate(Schema):
    title: str
    content: str


class KnowledgeDocumentFromUrl(Schema):
    url: str
    title: str = ""


class KnowledgeFormatRead(Schema):
    key: str
    label: str
    extensions: list[str]
    mime_types: list[str]
    notes: str = ""
    image: bool = False


class KnowledgeFormatsResponse(Schema):
    formats: list[KnowledgeFormatRead]
    accept: str


class KnowledgeDocumentRead(Schema):
    id: UUID
    source_id: UUID
    title: str
    status: str
    chunk_count: int
    last_error_class: str
    content_hash: str
    original_filename: str = ""
    content_type: str = ""
    size_bytes: int = 0
    source_url: str = ""
    created_at: str

    @staticmethod
    def resolve_created_at(obj) -> str:
        return obj.created_at.isoformat()


# --- Support cases ------------------------------------------------------------

SupportCaseStatus = Literal["open", "pending", "resolved", "closed"]


class CaseCreate(Schema):
    subject: str = Field(min_length=1, max_length=255)
    customer_id: UUID | None = None
    reference: str = Field(default="", max_length=64)
    external_reference: str = Field(default="", max_length=255)


class CaseUpdate(Schema):
    subject: str | None = Field(default=None, min_length=1, max_length=255)
    status: SupportCaseStatus | None = None
    external_reference: str | None = Field(default=None, max_length=255)


class CaseOut(Schema):
    id: UUID
    reference: str
    subject: str
    status: str
    customer_id: UUID | None
    external_reference: str
    created_via: str
    created_at: datetime
    updated_at: datetime
