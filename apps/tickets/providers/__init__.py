from apps.integrations.services.security.vault import aload_secret
from apps.tickets.models import HelpDeskConnection
from apps.tickets.providers.base import HelpDeskProvider
from apps.tickets.providers.email import EmailProvider
from apps.tickets.providers.freshdesk import FreshdeskProvider
from apps.tickets.providers.own_system import OwnSystemProvider

_PROVIDERS: dict[str, type[HelpDeskProvider]] = {
    HelpDeskConnection.Provider.FRESHDESK: FreshdeskProvider,
    HelpDeskConnection.Provider.EMAIL: EmailProvider,
    HelpDeskConnection.Provider.OWN_SYSTEM: OwnSystemProvider,
}


def provider_class(provider: str) -> type[HelpDeskProvider]:
    return _PROVIDERS[provider]


def followed_providers() -> list[str]:
    """The help desks whose ticket statuses come back to Kora."""

    return [name for name, found in _PROVIDERS.items() if found.can_follow]


async def provider_for(connection: HelpDeskConnection) -> HelpDeskProvider:
    secret = None

    if connection.vault_secret_ref:
        secret = await aload_secret(
            organisation_id=connection.organisation_id, ref=connection.vault_secret_ref
        )

    return _PROVIDERS[connection.provider](connection, secret)


def provider_with(connection: HelpDeskConnection, secret: dict) -> HelpDeskProvider:
    """For details that have not been saved yet."""

    return _PROVIDERS[connection.provider](connection, secret)
