"""Inbound frame schemas. Anything a client sends is validated here first."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ClientFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(min_length=1, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)
    request_id: str | None = Field(default=None, max_length=64)
    # Only meaningful on ``auth`` frames; kept top-level so it is easy to strip
    # from anything that logs frames.
    token: str | None = Field(default=None, max_length=8192, repr=False)
