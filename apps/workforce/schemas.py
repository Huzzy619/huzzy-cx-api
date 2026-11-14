"""Escalation workforce API contracts."""

from __future__ import annotations

from uuid import UUID

from ninja import Schema
from pydantic import Field


class TeamCreate(Schema):
    name: str = Field(min_length=1, max_length=100)
    description: str = ""


class TeamRead(Schema):
    id: UUID
    name: str
    description: str


class AgentProfileCreate(Schema):
    membership_id: UUID
    team_id: UUID | None = None
    max_concurrent_voice: int = Field(default=1, ge=1, le=5)


class AgentProfileRead(Schema):
    id: UUID
    membership_id: UUID
    team_id: UUID | None = None
    status: str
    preferred_delivery: str
    max_concurrent_voice: int
    full_name: str = ""
    email: str = ""

    @staticmethod
    def resolve_full_name(obj) -> str:
        membership = getattr(obj, "membership", None)
        user = getattr(membership, "user", None)
        return (getattr(user, "full_name", None) or "") if user else ""

    @staticmethod
    def resolve_email(obj) -> str:
        membership = getattr(obj, "membership", None)
        user = getattr(membership, "user", None)
        return (getattr(user, "email", None) or "") if user else ""
