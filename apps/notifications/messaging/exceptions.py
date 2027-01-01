"""What a provider can report: a failure, a missing setup or a skipped recipient."""


class ProviderError(Exception):
    """The provider returned an error or the transport failed."""


class ProviderNotConfiguredError(ProviderError):
    """The selected provider is missing credentials."""


class RecipientSuppressed(Exception):  # noqa: N818 - reads as an outcome, not an error
    """The guard refused this recipient; the provider was never called.

    Not a ``ProviderError``: nothing failed, so callers record it as skipped and never
    retry it.
    """

    def __init__(self, reason: str, recipient: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.recipient = recipient


class InvalidPushToken(ProviderError):  # noqa: N818 - reads as an outcome
    """The provider says this device token will never work again (MOB-PUSH-04)."""
