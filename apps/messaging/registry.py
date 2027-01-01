"""Messaging adapter registry."""

from apps.common.exceptions import ValidationError
from apps.messaging.adapters.generic_webhook import GenericWebhookMessagingAdapter
from apps.messaging.adapters.meta_cloud import MetaCloudMessagingAdapter
from apps.messaging.ports import MessagingAdapter

_REGISTRY: dict[str, MessagingAdapter] = {
    "meta_cloud": MetaCloudMessagingAdapter(),
    "generic_webhook": GenericWebhookMessagingAdapter(),
}

CONNECTABLE_PROVIDERS = frozenset({"meta_cloud", "generic_webhook"})


def get_adapter(provider_type: str) -> MessagingAdapter:
    adapter = _REGISTRY.get(provider_type)
    if adapter is None:
        raise ValidationError(f"Unknown messaging provider: {provider_type}")

    return adapter


def assert_connectable(provider_type: str) -> None:
    if provider_type not in CONNECTABLE_PROVIDERS:
        raise ValidationError(f"Unknown messaging provider: {provider_type}")
        raise ValidationError(f"Unknown messaging provider: {provider_type}")
        raise ValidationError(f"Unknown messaging provider: {provider_type}")
