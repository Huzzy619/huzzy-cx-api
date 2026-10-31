"""Customer API contracts."""

from __future__ import annotations

from uuid import UUID

from ninja import Schema
from pydantic import Field


class CustomerCreate(Schema):
    display_name: str = Field(default="", max_length=200)
    external_reference: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=32)


class CustomerRead(Schema):
    id: UUID
    display_name: str
    external_reference: str
