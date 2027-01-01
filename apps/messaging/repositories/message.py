"""Database access for messages."""

from apps.common.base_repository import BaseRepository
from apps.messaging.models import Message


class MessageRepository(BaseRepository[Message]):
    model = Message

    async def for_interaction(
        self, *, organisation_id, interaction_id
    ) -> list[Message]:
        """Oldest first."""

        qs = self.filter(organisation_id=organisation_id, interaction_id=interaction_id)
        return [row async for row in qs.order_by("created_at")]


message_repository = MessageRepository()
