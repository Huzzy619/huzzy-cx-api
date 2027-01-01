"""Clears cached calling setup when a trunk, number or organisation changes."""

from apps.common.cache_layer import invalidates_on
from apps.organisations.models import Organisation
from apps.telephony.cache import trunks_cache, whatsapp_connections_cache
from apps.telephony.models import InboundDid, SipTrunk, WhatsAppVoiceConnection


@invalidates_on(SipTrunk, InboundDid)
def trunk_changed(row, *, deleted):
    trunks_cache.invalidate(scope_id=row.organisation_id)


@invalidates_on(WhatsAppVoiceConnection)
def whatsapp_connection_changed(connection, *, deleted):
    whatsapp_connections_cache.invalidate(scope_id=connection.organisation_id)


@invalidates_on(Organisation, skip_created=True)
def organisation_changed(organisation, *, deleted):
    # Connection payloads read organisation settings (WhatsApp voice).
    whatsapp_connections_cache.invalidate(scope_id=organisation.pk)
