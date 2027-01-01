"""One rule for stripping secrets before data is stored, shown or sent on."""

from collections.abc import Callable
from typing import Any

SECRET_KEYS = frozenset(
    {
        "password",
        "secret",
        "token",
        "authorization",
        "api_key",
        "client_secret",
        "access_token",
    }
)


def redact(
    value: Any,
    *,
    clean_text: Callable[[str], str] | None = None,
    max_items: int | None = None,
    max_chars: int | None = None,
    max_depth: int | None = None,
) -> Any:
    """Copy ``value`` without secret keys.

    ``clean_text`` rewrites every string. ``max_items`` caps lists,
    ``max_chars`` caps strings, and anything nested deeper than ``max_depth``
    becomes ``None``. A limit left out does not apply.
    """

    def walk(item: Any, depth: int) -> Any:
        """Drop secret keys and trim depth, list length and text as it goes."""

        if max_depth is not None and depth > max_depth:
            return None

        if isinstance(item, dict):
            return {
                key: walk(child, depth + 1)
                for key, child in item.items()
                if str(key).lower() not in SECRET_KEYS
            }

        if isinstance(item, list):
            return [walk(child, depth + 1) for child in item[:max_items]]

        if isinstance(item, str):
            if clean_text is not None:
                item = clean_text(item)
            return item if max_chars is None else item[:max_chars]

        return item

    return walk(value, 0)
