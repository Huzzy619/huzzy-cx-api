"""Schemas for the template gallery and the ways to start an agent."""

from uuid import UUID

from ninja import Schema
from pydantic import Field

from apps.activation.catalog import BLANK, GREETING_MAX, PROMPT_MAX


class GalleryTemplate(Schema):
    """A published template, the same for every organisation (as cached)."""

    key: str
    name: str
    category: str
    industry: str
    summary: str
    greeting: str
    system_prompt: str
    tools: list[str]
    mock_tools: list[str]
    connect_later: list[str]
    escalation: str
    featured: bool
    # (what the caller does, what the agent should do)
    tests: list[tuple[str, str]]


class TemplateRead(Schema):
    key: str
    name: str
    category: str
    industry: str
    summary: str
    greeting: str
    system_prompt: str
    tools: list[str]
    mock_tools: list[str]
    mock_tools_unavailable: list[str]
    connect_later: list[str]
    escalation: str
    featured: bool
    starter_suite_size: int


class AgentSetup(Schema):
    """What an agent starts with: its words and what it can do."""

    greeting: str = Field(min_length=1, max_length=GREETING_MAX)
    system_prompt: str = Field(min_length=1, max_length=PROMPT_MAX)
    tools: list[str] = Field(default_factory=list, max_length=20)
    integration_tools: list[str] = Field(default_factory=list, max_length=50)


class DescribeAgentInput(Schema):
    description: str = Field(min_length=10, max_length=2000)


class DescribeAgentOutput(Schema):
    suggested_name: str
    setup: AgentSetup
    # What the business still has to add or switch on, in plain words.
    still_needed: list[str]


class FromTemplateInput(Schema):
    template_key: str = Field(default=BLANK, min_length=1, max_length=40)
    name: str = Field(default="", max_length=120)
    # Left out: the organisation's first contact centre.
    contact_centre_id: UUID | None = None
    # A setup from "describe it"; used in place of a template.
    setup: AgentSetup | None = None


class AgentStartInput(Schema):
    # A template's key, "blank" or "described".
    template_key: str = Field(min_length=1, max_length=40)


class FromTemplateOutput(Schema):
    agent_id: UUID
    version_id: UUID
    template_key: str
    mock_tools: list[str]
    starter_suite_id: UUID | None = None
