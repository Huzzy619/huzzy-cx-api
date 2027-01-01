"""Users' Ask Kora memories (AK11)."""

from django.utils import timezone

from apps.assistant.models import AssistantMemory
from apps.common.base_repository import BaseRepository
from apps.contact_centres.models import Queue
from apps.workforce.models import Team


class AssistantMemoryRepository(BaseRepository[AssistantMemory]):
    model = AssistantMemory

    def _mine(self, *, organisation_id, user_id):
        return self.model.objects.filter(
            organisation_id=organisation_id, user_id=user_id
        )

    async def live(self, *, organisation_id, user_id) -> list[AssistantMemory]:
        """The user's memories that haven't expired, newest first."""

        rows = (
            self._mine(organisation_id=organisation_id, user_id=user_id)
            .filter(expires_at__gt=timezone.now())
            .order_by("-updated_at")
        )
        return [row async for row in rows]

    async def one(self, *, organisation_id, user_id, memory_id):
        return (
            await self._mine(organisation_id=organisation_id, user_id=user_id)
            .filter(id=memory_id)
            .afirst()
        )

    async def mark_used(self, ids: list) -> None:
        await self.model.objects.filter(id__in=ids).aupdate(last_used_at=timezone.now())

    async def existing_refs(self, organisation_id, refs: list[dict]) -> list[dict]:
        """The refs whose record still exists in the organisation."""

        kept = []
        for ref in refs:
            model = {"team": Team, "queue": Queue}.get(str(ref.get("type")))
            if model is None:
                continue

            row = await model.objects.filter(
                organisation_id=organisation_id, id=ref.get("id")
            ).afirst()
            if row is not None:
                kept.append({"type": ref["type"], "id": str(row.id), "label": row.name})

        return kept


assistant_memory_repository = AssistantMemoryRepository()
