"""Reusable LangChain chat-model helpers for the contact-centre API.

Keys are the standard provider env vars LangChain already reads:
``OPENAI_API_KEY``, ``ANTHROPIC_API_KEY``, ``GOOGLE_API_KEY``. Select the
provider and model together via ``AI_MODEL`` using the ``provider:model``
form, e.g. ``openai:gpt-4o-mini``.

LangChain is imported inside the functions that use it, so processes that never
call a chat model do not load it.
"""

import os
from typing import TYPE_CHECKING, Any

from django.conf import settings

if TYPE_CHECKING:
    from langchain_core.messages import BaseMessage

_PROVIDER_ENV_KEYS = (
    ("OPENAI_API_KEY", "OPENAI_API_KEY"),
    ("ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
    ("GOOGLE_API_KEY", "GOOGLE_API_KEY"),
)


class LlmUnavailable(RuntimeError):
    """Raised when no AI provider is configured or the call fails."""


def _setting(name: str, default: str = "") -> str:
    return str(getattr(settings, name, default) or default).strip()


def resolve_model_name(explicit: str | None = None) -> str:
    """Prefer an explicit model, else ``AI_MODEL``."""

    return (explicit or "").strip() or _setting("AI_MODEL")


def _normalise_model_name(model_name: str) -> str:
    """Return a LangChain ``provider:model`` identifier.

    Voice agents store ``provider/model`` (LiveKit's form). A bare model keeps
    the historical OpenAI default; new configuration should spell the provider
    out explicitly.
    """

    if ":" in model_name:
        return model_name
    provider, slash, model = model_name.partition("/")
    if slash and provider in {"openai", "anthropic"}:
        return f"{provider}:{model}"
    return f"openai:{model_name}"


def provider_credentials_available() -> bool:
    """True when any standard provider key is set."""

    return any(_setting(setting_name) for setting_name, _ in _PROVIDER_ENV_KEYS)


def chat_model_configured(*, model: str | None = None) -> bool:
    """True when a model name and at least one provider credential are set."""

    return bool(resolve_model_name(model) and provider_credentials_available())


def _mirror_provider_keys_into_environ() -> None:
    """Ensure LangChain can see Django settings (tests, some hosts)."""

    for setting_name, env_name in _PROVIDER_ENV_KEYS:
        value = _setting(setting_name)
        if value and not os.environ.get(env_name):
            os.environ[env_name] = value


def build_chat_model(
    *,
    model: str | None = None,
    temperature: float | None = 0.2,
    timeout: float = 30,
    max_retries: int = 2,
):
    """Build a LangChain chat model; keys come from the provider env vars.

    ``temperature=None`` sends none, for reasoning models that refuse one.
    """

    model_name = resolve_model_name(model)
    if not model_name:
        raise LlmUnavailable("No AI model configured (set AI_MODEL).")
    if not provider_credentials_available():
        raise LlmUnavailable(
            "No AI provider key configured. Set OPENAI_API_KEY, "
            "ANTHROPIC_API_KEY, or GOOGLE_API_KEY."
        )

    _mirror_provider_keys_into_environ()
    kwargs: dict[str, Any] = {"timeout": timeout, "max_retries": max_retries}
    if temperature is not None:
        kwargs["temperature"] = temperature
    from langchain.chat_models import init_chat_model

    return init_chat_model(_normalise_model_name(model_name), **kwargs)


def message_text(response: Any) -> str:
    """Normalize LangChain message content (string or content blocks) to text."""

    content = getattr(response, "content", response)
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            else:
                text = getattr(block, "text", None)
                if text:
                    parts.append(str(text))
        return "".join(parts).strip()
    return str(content or "").strip()


def to_langchain_messages(
    messages: list[dict[str, str]],
    *,
    system: str | None = None,
) -> list[BaseMessage]:
    """Convert OpenAI-style role/content dicts into LangChain messages."""

    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

    out: list[BaseMessage] = []
    if system:
        out.append(SystemMessage(content=system))
    for row in messages:
        role = str(row.get("role") or "")
        content = str(row.get("content") or "")
        if not content:
            continue
        if role == "system":
            out.append(SystemMessage(content=content))
        elif role == "assistant":
            out.append(AIMessage(content=content))
        else:
            out.append(HumanMessage(content=content))
    return out
