"""Reusable LangChain chat-model helpers for the contact-centre API.

Keys come from settings (``OPENAI_API_KEY``, ``ANTHROPIC_API_KEY``,
``GOOGLE_API_KEY``) and are passed to the model directly. Select the provider
and model together via ``AI_MODEL`` using the ``provider:model`` form, e.g.
``openai:gpt-4o-mini``. ``AI_GATEWAY_URL`` and ``AI_GATEWAY_API_KEY`` point the provider
at a gateway or an OpenAI-compatible server instead of its public API.

LangChain is imported inside the functions that use it, so processes that never
call a chat model do not load it.
"""

from typing import TYPE_CHECKING, Any, Literal

from django.conf import settings

if TYPE_CHECKING:
    from langchain_core.messages import BaseMessage

Effort = Literal["low", "medium", "high"]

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


def small_model_name() -> str:
    """The cheap model for small jobs: sorting, titles, short summaries. Blank
    ``AI_MODEL_SMALL`` means ``AI_MODEL``."""

    return _setting("AI_MODEL_SMALL") or _setting("AI_MODEL")


def after_call_model_name() -> str:
    """The model that summarises and grades finished conversations. Blank
    ``AI_MODEL_AFTER_CALL`` means ``AI_MODEL``."""

    return _setting("AI_MODEL_AFTER_CALL") or _setting("AI_MODEL")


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

    return bool(_gateway_key()) or any(
        _setting(setting_name) for setting_name, _ in _PROVIDER_ENV_KEYS
    )


def _gateway_key() -> str:
    """The gateway's own key; ignored unless a gateway URL is set."""

    return _setting("AI_GATEWAY_API_KEY") if _setting("AI_GATEWAY_URL") else ""


_PROVIDER_KEY = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "google_genai": "GOOGLE_API_KEY",
}


def model_credentials_available(model: str | None = None) -> bool:
    """True when the key for this model's own provider is set.

    ``provider_credentials_available`` only says some key exists; an Anthropic
    model with only an OpenAI key would still fail on its first call.
    """

    name = resolve_model_name(model)
    if not name:
        return False

    provider = _normalise_model_name(name).partition(":")[0]

    if _gateway_key():
        return True

    key = _PROVIDER_KEY.get(provider)
    return bool(_setting(key)) if key else provider_credentials_available()


def chat_model_configured(*, model: str | None = None) -> bool:
    """True when a model name and at least one provider credential are set."""

    return bool(resolve_model_name(model) and provider_credentials_available())


def _connection_kwargs(provider: str) -> dict[str, Any]:
    """API key and endpoint for ``provider``, passed straight to LangChain."""

    kwargs: dict[str, Any] = {}
    key_setting = _PROVIDER_KEY.get(provider)
    api_key = _gateway_key() or (_setting(key_setting) if key_setting else "")
    if api_key:
        kwargs["api_key"] = api_key

    base_url = _setting("AI_GATEWAY_URL")
    if base_url:
        kwargs["base_url"] = base_url

    return kwargs


def build_chat_model(
    *,
    model: str | None = None,
    temperature: float | None = 0.2,
    timeout: float = 30,
    max_retries: int = 2,
    effort: Effort | None = None,
):
    """Build a LangChain chat model; keys come from the provider env vars.

    ``temperature`` is a preference: it is left out for models that refuse one,
    so callers don't need to know which model they get. So is ``effort``, how
    much a reasoning model thinks before it answers: thinking is billed as
    output, and most models think a lot unless told otherwise.
    """

    model_name = resolve_model_name(model)
    if not model_name:
        raise LlmUnavailable("No AI model configured (set AI_MODEL).")

    if not provider_credentials_available():
        raise LlmUnavailable(
            "No AI provider key configured. Set OPENAI_API_KEY, "
            "ANTHROPIC_API_KEY, or GOOGLE_API_KEY."
        )

    model_id = _normalise_model_name(model_name)
    provider = model_id.partition(":")[0]
    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "max_retries": max_retries,
        **_connection_kwargs(provider),
    }

    if effort and _takes_effort(model_id):
        kwargs["reasoning_effort"] = effort

    from langchain.chat_models import init_chat_model

    if temperature is not None and _may_take_temperature(model_id):
        chat = init_chat_model(model_id, temperature=temperature, **kwargs)
        # LangChain's model profile knows of refusals our catalogue doesn't list.
        if (getattr(chat, "profile", None) or {}).get("temperature") is not False:
            return chat

    return init_chat_model(model_id, **kwargs)


def _may_take_temperature(model_id: str) -> bool:
    # Current Claude models reject it, including ones newer than any list.
    if model_id.startswith("anthropic:"):
        return False

    from apps.voice_agents.provider_catalog import takes_temperature

    return takes_temperature(model_id)


def _takes_effort(model_id: str) -> bool:
    from apps.voice_agents.provider_catalog import takes_temperature

    # The catalogue marks reasoning models: they take an effort instead.
    return not takes_temperature(model_id)


def structured_model(model: Any, schema: type, **kwargs: Any) -> Any:
    """``model.with_structured_output(schema)``, by the method its provider takes.

    LangChain's default for Claude forces a tool call, which thinking models
    refuse, so Claude is given the JSON schema instead.
    """

    is_claude = getattr(model, "_llm_type", None) == "anthropic-chat"
    profile = getattr(model, "profile", None) or {}
    if is_claude and profile.get("structured_output") is not False:
        kwargs["method"] = "json_schema"

    return model.with_structured_output(schema, **kwargs)


def _join_parts(parts: list[str]) -> str:
    """One text. A part that starts a new sentence gets a space before it."""

    text = ""
    for part in parts:
        if text.endswith((".", "!", "?")) and part[:1].isupper():
            text += " "
        text += part

    return text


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

        return _join_parts(parts).strip()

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
