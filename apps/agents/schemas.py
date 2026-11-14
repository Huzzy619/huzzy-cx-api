"""Agent presence request/response schemas."""

from __future__ import annotations

from ninja import Schema
from pydantic import Field


class PresenceStatusInput(Schema):
    status: str
    ttl_seconds: int | None = Field(default=None, ge=10, le=600)


class PresenceRead(Schema):
    status: str
    active_interactions: int
    within_capacity: bool
    ttl_seconds: int
