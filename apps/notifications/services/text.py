"""Render and redact notification text. Digit runs of eight or more stay masked."""

from __future__ import annotations

import re

_DIGITS = re.compile(r"\d{8,}")
_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_]+)\}")
_SECRET_KEYS = {
    "password",
    "secret",
    "token",
    "authorization",
    "api_key",
    "client_secret",
    "access_token",
}


def mask_digits(text: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        raw = match.group(0)
        return ("*" * (len(raw) - 4)) + raw[-4:]

    return _DIGITS.sub(_repl, text)


def render_template(template: str, values: dict) -> str:
    def _repl(match: re.Match[str]) -> str:
        return str(values.get(match.group(1), ""))

    return _PLACEHOLDER.sub(_repl, template or "")


def redact(value):
    if isinstance(value, dict):
        return {
            key: redact(item)
            for key, item in value.items()
            if str(key).lower() not in _SECRET_KEYS
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return mask_digits(value)
    return value
