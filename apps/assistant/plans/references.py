"""One plan step using what an earlier step made (AK13).

A plan that builds an AI agent and then a workflow that uses it can't name the
agent's id when it is drafted: the agent doesn't exist yet. The model writes
``"$step:1.voice_agent_id"`` instead, meaning "the ``voice_agent_id`` that
step 1 returns". Steps are numbered from 1, as the user sees them.

Until the step runs, the token stands in for a placeholder id, so the
arguments still validate and the dry run can say "the AI agent from step 1".
Just before the step runs, the token becomes the real value from the earlier
step's result.
"""

import re
from typing import Any
from uuid import UUID

TOKEN = re.compile(r"^\$step:(\d+)\.([a-z_]+)$")
_PLACEHOLDER = "00000000-0000-4000-8000-{step:06d}{slot:06d}"


class UnknownReference(Exception):
    """A token names a step or a field that isn't there."""


def _walk(value: Any, change) -> Any:
    if isinstance(value, dict):
        return {key: _walk(item, change) for key, item in value.items()}
    if isinstance(value, list):
        return [_walk(item, change) for item in value]
    if isinstance(value, str):
        return change(value)

    return value


def _tokens(args: Any) -> list[str]:
    found: list[str] = []

    def collect(text: str) -> str:
        if TOKEN.match(text) and text not in found:
            found.append(text)
        return text

    _walk(args, collect)

    return found


def steps_used(args: Any) -> list[int]:
    """The step numbers (from 1) these arguments use."""

    return sorted({int(TOKEN.match(token).group(1)) for token in _tokens(args)})  # type: ignore[union-attr]


def with_placeholders(args: Any) -> tuple[Any, dict[str, str]]:
    """The arguments with each token swapped for a placeholder id, and the
    placeholder → token map to swap them back."""

    swaps: dict[str, str] = {}
    for slot, token in enumerate(_tokens(args), start=1):
        step = int(TOKEN.match(token).group(1))  # type: ignore[union-attr]
        swaps[token] = _PLACEHOLDER.format(step=step, slot=slot)

    replaced = _walk(args, lambda text: swaps.get(text, text))
    return replaced, {placeholder: token for token, placeholder in swaps.items()}


def restore(args: Any, placeholders: dict[str, str]) -> Any:
    """Put the tokens back where the placeholders are."""

    if not placeholders:
        return args
    return _walk(args, lambda text: placeholders.get(text, text))


def pending_step(value: Any) -> int | None:
    """The step number a placeholder id stands for, else None."""

    text = str(value)
    if not text.startswith("00000000-0000-4000-8000-"):
        return None

    try:
        UUID(text)
    except ValueError:
        return None

    return int(text[-12:-6]) or None


def resolve(args: Any, results: dict[int, dict[str, Any]]) -> Any:
    """The arguments with each token replaced by what the earlier step
    returned. ``results`` maps step numbers (from 1) to their results."""

    def value_for(text: str) -> str:
        match = TOKEN.match(text)
        if match is None:
            return text

        step, field = int(match.group(1)), match.group(2)
        value = (results.get(step) or {}).get(field)
        if value in (None, ""):
            raise UnknownReference(f"Step {step} didn't return a {field}.")

        return str(value)

    return _walk(args, value_for)
