"""WEBHOOK_PROVIDER picks the dispatcher; an unknown name fails loudly."""

import pytest

from apps.developer.providers import get_webhook_provider, webhooks_configured
from apps.developer.providers.svix import SvixProvider

pytestmark = pytest.mark.unit


def test_svix_is_selected_by_setting(settings):
    settings.WEBHOOK_PROVIDER = "svix"
    settings.SVIX_AUTH_TOKEN = ""
    assert webhooks_configured() is False
    settings.SVIX_AUTH_TOKEN = "testsk_token.eu"
    assert webhooks_configured() is True
    assert isinstance(get_webhook_provider(), SvixProvider)


def test_unknown_provider_is_an_error(settings):
    settings.WEBHOOK_PROVIDER = "nope"
    with pytest.raises(ValueError, match="Unknown webhook provider"):
        get_webhook_provider()
