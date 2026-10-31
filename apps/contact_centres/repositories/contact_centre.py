from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.contact_centres.models import ChannelConnection, ContactCentre, Queue


class ContactCentreRepository(BaseRepository[ContactCentre]):
    model = ContactCentre


class QueueRepository(BaseRepository[Queue]):
    model = Queue


class ChannelConnectionRepository(BaseRepository[ChannelConnection]):
    model = ChannelConnection


contact_centre_repository = ContactCentreRepository()
queue_repository = QueueRepository()
channel_connection_repository = ChannelConnectionRepository()
