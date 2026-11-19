"""Shared TypedDict payloads for Temporal activities."""

from typing import TypedDict


class PostCallPayload(TypedDict):
    interaction_id: str
    correlation_id: str
    organisation_id: str
