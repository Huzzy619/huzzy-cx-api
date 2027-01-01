"""Render and redact notification text. Digit runs of eight or more stay masked."""

import re

from apps.common import redaction

_DIGITS = re.compile(r"\d{8,}")
_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_]+)\}")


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
    return redaction.redact(value, clean_text=mask_digits)
