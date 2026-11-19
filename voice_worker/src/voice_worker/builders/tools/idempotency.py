"""Shared idempotency-key helper for voice tool calls."""

import uuid


def idempotency_key(prefix: str) -> str:
    return f"{prefix}:{uuid.uuid4().hex}"
