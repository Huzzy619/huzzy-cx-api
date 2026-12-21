"""Database access for Ask Kora threads, messages and runs."""

from datetime import datetime
from zoneinfo import ZoneInfo

from django.db.models import F, Q, QuerySet, Sum
from django.db.models.functions import TruncDate

from apps.assistant.models import (
    AssistantMessage,
    AssistantRun,
    AssistantThread,
    AssistantVoiceSession,
    SavedAnswer,
)
from apps.common.base_repository import BaseRepository


class AssistantThreadRepository(BaseRepository[AssistantThread]):
    model = AssistantThread

    def for_user(self, *, organisation_id, user_id) -> QuerySet[AssistantThread]:
        """The user's open threads: pinned first, then the latest conversation."""

        return self.filter(organisation_id=organisation_id, user_id=user_id).order_by(
            "-pinned", F("last_message_at").desc(nulls_last=True), "-created_at"
        )

    def search(self, *, organisation_id, user_id, q: str) -> QuerySet[AssistantThread]:
        """The user's threads whose title or messages mention ``q`` (AK11)."""

        return (
            self.for_user(organisation_id=organisation_id, user_id=user_id)
            .filter(Q(title__icontains=q) | Q(messages__text__icontains=q))
            .distinct()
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
                update_fields=[
                    "text",
                    "context",
                    "a2ui",
                    "provenance",
                    "recipe",
                    "updated_at",
                ],
            )

    def for_thread(self, thread):
        return self.filter(thread=thread)

    async def question_before(self, answer: AssistantMessage) -> str:
        """The text of the user's message that the answer replied to."""

        question = await (
            self.model.objects.filter(
                thread_id=answer.thread_id,
                role=AssistantMessage.Role.USER,
                created_at__lte=answer.created_at,
            )
            .order_by("-created_at")
            .afirst()
        )
        return question.text if question else ""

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

    async def credits_by_day(
        self, *, organisation_id, since: datetime, zone: str
    ) -> list[dict]:
        """Ask Kora credits for each day since ``since``, in ``zone``."""

        rows = (
            self.filter(organisation_id=organisation_id, created_at__gte=since)
            .annotate(day=TruncDate("created_at", tzinfo=ZoneInfo(zone)))
            .values("day")
            .annotate(credits=Sum("credits"))
            .order_by("day")
        )
        return [
            {"day": row["day"], "credits": row["credits"] or 0} async for row in rows
        ]


class AssistantVoiceSessionRepository(BaseRepository[AssistantVoiceSession]):
    model = AssistantVoiceSession

    async def credits_since(self, *, organisation_id, since: datetime) -> int:
        totals = await self.filter(
            organisation_id=organisation_id, created_at__gte=since
        ).aaggregate(total=Sum("credits"))
        return totals["total"] or 0

    async def open_for_user(
        self, *, organisation_id, user_id
    ) -> list[AssistantVoiceSession]:
        """Sessions the user started and has not ended."""

        return [
            row
            async for row in self.filter(
                organisation_id=organisation_id, user_id=user_id, ended_at__isnull=True
            )
        ]


assistant_thread_repository = AssistantThreadRepository()
assistant_message_repository = AssistantMessageRepository()
assistant_run_repository = AssistantRunRepository()
assistant_voice_session_repository = AssistantVoiceSessionRepository()


class SavedAnswerRepository(BaseRepository[SavedAnswer]):
    model = SavedAnswer

    async def visible_to(self, *, organisation_id, user_id) -> list[SavedAnswer]:
        """The user's own saved answers and those shared with the
        organisation, newest first."""

        rows = (
            self.model.objects.filter(organisation_id=organisation_id)
            .filter(
                Q(created_by_id=user_id)
                | Q(visibility=SavedAnswer.Visibility.ORGANISATION)
            )
            .select_related("created_by")
            .order_by("-created_at")
        )
        return [row async for row in rows[:200]]

    async def one(self, *, organisation_id, saved_id) -> SavedAnswer | None:
        return await (
            self.model.objects.filter(organisation_id=organisation_id, id=saved_id)
            .select_related("created_by")
            .afirst()
        )


saved_answer_repository = SavedAnswerRepository()
