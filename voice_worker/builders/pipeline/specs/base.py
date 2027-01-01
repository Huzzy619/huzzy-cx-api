"""Shared shape of a provider spec."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from voice_worker.builders.pipeline.resolve import has_feature
from voice_worker.config.settings import WorkerSettings


class ProviderSpec[R, P](ABC):
    """Build one provider's plugin (P) from a resolved selection (R)."""

    layer: ClassVar[str]
    provider: ClassVar[str]
    # WorkerSettings field holding this provider's key, if it has one.
    api_key_field: ClassVar[str | None] = None

    @abstractmethod
    def plugin_kwargs(self, resolved: R, settings: WorkerSettings) -> dict[str, Any]:
        """Arguments for the plugin constructor. Pure, so tests can read it."""

    @abstractmethod
    def create(self, **kwargs: Any) -> P:
        """Call the plugin constructor."""

    def build(self, resolved: R, settings: WorkerSettings) -> P:
        return self.create(**self.plugin_kwargs(resolved, settings))

    def api_key(self, settings: WorkerSettings) -> dict[str, str]:
        if not self.api_key_field:
            return {}

        value = getattr(settings, self.api_key_field, "")
        # Unset: the plugin reads its own environment variable.
        return {"api_key": value} if value else {}

    def language_kwarg(
        self, model: str, language: str | None, *, provider: str | None = None
    ) -> dict[str, str]:
        """The language, only for models that take it as an option."""

        if not language:
            return {}

        owner = provider or self.provider
        if not has_feature(self.layer, owner, model, "language_param"):
            return {}

        return {"language": language}
