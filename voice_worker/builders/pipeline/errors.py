"""Errors raised while turning agent config into a speech pipeline."""


class PipelineConfigError(RuntimeError):
    """The agent asks a provider for something it does not accept.

    Raised before any connection is opened, so the log names the setting
    instead of showing the provider's bare HTTP error.
    """
