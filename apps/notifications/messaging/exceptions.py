from __future__ import annotations


class ProviderError(Exception):
    """The provider returned an error or the transport failed."""


class ProviderNotConfiguredError(ProviderError):
    """The selected provider is missing credentials."""
