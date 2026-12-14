"""Database access for Ask Kora threads, messages and runs."""

from datetime import datetime

from django.db.models import F, QuerySet, Sum

from apps.assistant.models import AssistantMessage, AssistantRun, AssistantThread
from apps.common.base_repository import BaseRepository


class AssistantThreadRepository(BaseRepository[AssistantThread]):
    model = AssistantThread

    def for_user(self, *, organisation_id, user_id) -> QuerySet[AssistantThread]:
        """The user's open threads: pinned first, then the latest conversation."""

        return self.filter(organisation_id=organisation_id, user_id=user_id).order_by(
            "-pinned", F("last_message_at").desc(nulls_last=True), "-created_at"
        )

    async def owned(
        self, *, organisation_id, user_id, thread_id, archived_too: bool = False
    ) -> AssistantThread | None:
        manager = self.model.super_objects if archived_too else self.model.objects
        return await manager.filter(
            id=thread_id, organisation_id=organisation_id, user_id=user_id
        ).afirst()

    async def get_or_create_by_id(
        self, *, thread_id, organisation_id, user_id
    ) -> AssistantThread:
        """The thread with this id, created for the user on first use. The
        caller checks the owner: an existing thread may be someone else's."""

        thread, _ = await self.model.super_objects.aget_or_create(
            id=thread_id,
            defaults={"organisation_id": organisation_id, "user_id": user_id},
        )
        return thread


class AssistantMessageRepository(BaseRepository[AssistantMessage]):
    model = AssistantMessage

    async def upsert_texts(self, rows: list[AssistantMessage]) -> None:
        """Insert the messages, or update the text of those already stored."""

        if rows:
            await self.model.objects.abulk_create(
                rows,
                update_conflicts=True,
                unique_fields=["thread", "message_id"],
                update_fields=["text", "context", "a2ui", "provenance", "updated_at"],
            )

    def for_thread(self, thread):
        return self.filter(thread=thread)

    async def answer_of(
        self, *, organisation_id, user_id, message_id: str
    ) -> AssistantMessage | None:
        """One of the user's own assistant messages, by checkpoint id."""

        return await self.afilter_first(
            message_id=message_id,
            role=AssistantMessage.Role.ASSISTANT,
            thread__organisation_id=organisation_id,
            thread__user_id=user_id,
        )


class AssistantRunRepository(BaseRepository[AssistantRun]):
    model = AssistantRun

    async def credits_since(self, *, organisation_id, since: datetime) -> int:
        totals = await self.filter(
            organisation_id=organisation_id, created_at__gte=since
        ).aaggregate(total=Sum("credits"))
        return totals["total"] or 0


assistant_thread_repository = AssistantThreadRepository()
assistant_message_repository = AssistantMessageRepository()
assistant_run_repository = AssistantRunRepository()
