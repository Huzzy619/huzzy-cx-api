"""Shared API response envelopes for django-ninja."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

codes_4xx = frozenset({400, 403, 404, 405, 422})


class ErrResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    message: str | None = None
    success: bool = True


class Response[T](ErrResponse):
    data: T | None = None


class ErrorResponse(ErrResponse):
    code: str
    success: bool = False
    context: dict | None = None
