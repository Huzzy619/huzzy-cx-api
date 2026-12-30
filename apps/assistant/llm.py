"""The chat models Ask Kora uses, by tier (ASK-DEC-04).

Each tier is one env var; a blank fast one uses ``AI_MODEL_SMALL``, a blank main
one ``AI_MODEL``. Models are built
only through ``build_chat_model`` so provider switching stays env-only.
"""

from enum import StrEnum
from typing import Any

from django.conf import settings

from apps.ai_core.chat import Effort, build_chat_model, small_model_name


class ModelTier(StrEnum):
    FAST = "fast"  # routing, titles, summaries
    MAIN = "main"  # answers with tools


def model_name(tier: ModelTier) -> str:
    """The configured model for ``tier``, or "" to use ``AI_MODEL``."""

    return {
        ModelTier.FAST: settings.ASSISTANT_MODEL_FAST or small_model_name(),
        ModelTier.MAIN: settings.ASSISTANT_MODEL_MAIN,
    }[tier]


# Sorting a question needs no thought; choosing lookups needs some.
EFFORT: dict[ModelTier, Effort] = {ModelTier.FAST: "low", ModelTier.MAIN: "medium"}


def default_model(tier: ModelTier = ModelTier.MAIN) -> Any:
    return build_chat_model(
        model=model_name(tier) or None,
        temperature=0.2,
        timeout=60,
        effort=EFFORT[tier],
    )
