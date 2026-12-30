"""The CRMs Kora can connect to."""

from apps.connections.providers.base import CrmProvider
from apps.connections.providers.hubspot import HubSpot
from apps.connections.providers.zoho import ZohoCrm

PROVIDERS: dict[str, CrmProvider] = {"hubspot": HubSpot(), "zoho": ZohoCrm()}
