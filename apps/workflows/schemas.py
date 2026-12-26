"""Workflow designer and internal request schemas."""

from uuid import UUID

from ninja import Schema


class DefinitionIn(Schema):
    name: str
    channel_scope: str = "any"
    draft: dict | None = None


class DraftIn(Schema):
    schema_version: int = 1
    nodes: list[dict]
    edges: list[dict]


class RunIn(Schema):
    interaction_id: UUID | None = None
    state: dict = {}


class NodeIn(Schema):
    run_id: UUID
    organisation_id: UUID
    correlation_id: str = ""
    node: dict = {}
    state: dict = {}
    phase: str = "execute"
    output: dict = {}


class AgentVersionOut(Schema):
    version_id: UUID
    agent_id: UUID
    agent_name: str
    version: int
    status: str
    live_version_id: UUID | None
    live_version: int | None
