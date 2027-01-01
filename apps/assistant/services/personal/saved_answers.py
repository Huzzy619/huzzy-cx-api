"""Answers saved to Reports (AK09, ASK-UX-25).

A saved answer keeps the recipe of the answer's surfaces: which lookups ran,
with which arguments, and how each was shown. It never keeps the data.
Opening one runs the lookups again as the viewer, with the viewer's scope
and redaction, and builds the surfaces afresh. A viewer who can't use every
lookup in the recipe can't open it, and doesn't see it in the list.
"""

import asyncio
import logging
from typing import Any

from django.utils import timezone

from apps.assistant.genui import select, surfaces
from apps.assistant.genui.catalog import CatalogError
from apps.assistant.models import SavedAnswer
from apps.assistant.repositories.assistant import (
    assistant_message_repository,
    saved_answer_repository,
)
from apps.assistant.tools import registry
from apps.assistant.tools.redaction import redact_result
from apps.assistant.tools.spec import ToolContext, ToolKind, ToolSpec
from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError, PermissionDeniedError, ValidationError
from apps.common.permissions import Permission
from apps.common.security import SecurityContext
from apps.organisations.repositories.organisation import organisation_repository

logger = logging.getLogger(__name__)


def recipe_tools(recipe: list[dict[str, Any]]) -> list[ToolSpec | None]:
    return [registry.get(str(part.get("tool") or "")) for part in recipe]


def can_open(principal: SecurityContext, saved: SavedAnswer) -> bool:
    """Whether the viewer may see this saved answer: it is theirs or shared
    with the organisation, and they can use every lookup in it."""

    if (
        str(saved.created_by_id) != str(principal.user_id)
        and saved.visibility != SavedAnswer.Visibility.ORGANISATION
    ):
        return False

    return all(
        spec is not None
        and spec.kind == ToolKind.READ
        and spec.scope_for(principal) is not None
        for spec in recipe_tools(saved.recipe or [])
    )


def required_permissions(recipe: list[dict[str, Any]]) -> list[str]:
    """The permissions the recipe's lookups name, for the list and audit."""

    needed: set[str] = set()
    for spec in recipe_tools(recipe):
        if spec is None:
            continue

        needed.update(
            p for p in (spec.permission or spec.own_permission,) if p is not None
        )
        needed.update(spec.also_requires)

    return sorted(needed)


def saved_view(saved: SavedAnswer, principal: SecurityContext) -> dict[str, Any]:
    owner = getattr(saved, "created_by", None)
    return {
        "id": str(saved.id),
        "title": saved.title,
        "question": saved.question,
        "visibility": saved.visibility,
        "created_by": owner.full_name if owner else "",
        "mine": str(saved.created_by_id) == str(principal.user_id),
        "pieces": len(saved.recipe or []),
        "created_at": saved.created_at,
        "last_opened_at": saved.last_opened_at,
    }


class SaveAnswerService(BaseService):
    """Save one of the user's answers that showed a table, chart or card."""

    def __init__(
        self,
        *,
        principal: SecurityContext,
        message_id: str,
        title: str,
        visibility: str,
    ):
        self.principal = principal
        self.message_id = message_id
        self.title = title.strip()
        self.visibility = visibility

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        answer = await assistant_message_repository.answer_of(
            organisation_id=self.principal.organisation_id,
            user_id=self.principal.user_id,
            message_id=self.message_id,
        )
        if answer is None:
            raise NotFoundError("Answer not found.")

        if not answer.recipe:
            raise ValidationError(
                "Only answers with a table, chart or card can be saved."
            )

        question = await assistant_message_repository.question_before(answer)
        saved = await saved_answer_repository.acreate(
            organisation_id=self.principal.organisation_id,
            created_by_id=self.principal.user_id,
            title=(self.title or question or "Saved answer")[:200],
            question=question,
            recipe=answer.recipe,
            visibility=self.visibility,
            required_permissions=required_permissions(answer.recipe),
            source_message=answer,
        )

        saved = await saved_answer_repository.one(
            organisation_id=self.principal.organisation_id, saved_id=saved.id
        )
        assert saved is not None

        return saved_view(saved, self.principal)


class ListSavedAnswersService(BaseService):
    """The saved answers this user may open: "Saved from Ask Kora"."""

    def __init__(self, *, principal: SecurityContext):
        self.principal = principal

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        rows = await saved_answer_repository.visible_to(
            organisation_id=self.principal.organisation_id,
            user_id=self.principal.user_id,
        )
        return {
            "items": [
                saved_view(row, self.principal)
                for row in rows
                if can_open(self.principal, row)
            ]
        }


async def _visible(principal: SecurityContext, saved_id) -> SavedAnswer:
    saved = await saved_answer_repository.one(
        organisation_id=principal.organisation_id, saved_id=saved_id
    )
    if saved is None or (
        str(saved.created_by_id) != str(principal.user_id)
        and saved.visibility != SavedAnswer.Visibility.ORGANISATION
    ):
        raise NotFoundError("Saved answer not found.")

    if not can_open(principal, saved):
        raise PermissionDeniedError(
            "This saved answer uses information your role can't see."
        )

    return saved


async def rebuild(
    principal: SecurityContext, zone: str, recipe: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]] | None, int]:
    """Run the recipe's lookups as ``principal`` and build its surface. Also
    returns how many pieces couldn't be built (a lookup failed, or now
    returns nothing that fits)."""

    # Imported here: it loads LangChain (apps/common/tests/test_startup_imports.py).
    from apps.assistant.tools.runner import TOOL_TIMEOUT_SECONDS, jsonable

    pieces: list[surfaces.Piece] = []
    skipped = 0
    for index, part in enumerate(recipe):
        spec = registry.get(str(part.get("tool") or ""))
        scope = spec.scope_for(principal) if spec else None
        if spec is None or scope is None or spec.kind != ToolKind.READ:
            skipped += 1
            continue

        try:
            args = spec.args_model.model_validate(part.get("args") or {})
            data = await asyncio.wait_for(
                spec.function(ToolContext(principal, scope, zone), args),
                timeout=TOOL_TIMEOUT_SECONDS,
            )
            data = jsonable(redact_result(data).value)
            dumped = args.model_dump(mode="json")
            found = select.find(spec.name, data, dumped, str(part.get("kind") or ""))
            if found is None:
                skipped += 1
                continue

            title = str(part.get("title") or found.title)
            pieces.append(found.build(data, dumped, title, f"saved-{index}"))
        except Exception:
            logger.warning(
                "Saved answer piece failed", extra={"tool": spec.name}, exc_info=True
            )
            skipped += 1

    if not pieces:
        return None, skipped

    try:
        return surfaces.surface(pieces), skipped
    except CatalogError:
        logger.warning("Saved answer failed the catalog check", exc_info=True)
        return None, len(recipe)


class OpenSavedAnswerService(BaseService):
    """Run a saved answer again with fresh data, as the viewer."""

    def __init__(self, *, principal: SecurityContext, saved_id):
        self.principal = principal
        self.saved_id = saved_id

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        saved = await _visible(self.principal, self.saved_id)
        organisation = await organisation_repository.aget(
            id=self.principal.organisation_id
        )
        operations, skipped = await rebuild(
            self.principal, organisation.timezone or "UTC", saved.recipe or []
        )
        saved.last_opened_at = timezone.now()
        await saved.asave(update_fields=["last_opened_at", "updated_at"])
        logger.info(
            "Saved answer opened",
            extra={"saved_answer_id": str(saved.id), "skipped": skipped},
        )

        return saved_view(saved, self.principal) | {
            "a2ui": operations,
            "skipped": skipped,
            "ran_at": saved.last_opened_at,
        }


class DeleteSavedAnswerService(BaseService):
    """Remove a saved answer: its owner, or anyone who manages the
    organisation."""

    def __init__(self, *, principal: SecurityContext, saved_id):
        self.principal = principal
        self.saved_id = saved_id

    async def process(self, *args: Any, **kwargs: Any) -> None:
        saved = await saved_answer_repository.one(
            organisation_id=self.principal.organisation_id, saved_id=self.saved_id
        )
        if saved is None:
            raise NotFoundError("Saved answer not found.")

        mine = str(saved.created_by_id) == str(self.principal.user_id)
        if not mine and not self.principal.has_permission(
            Permission.ORGANISATIONS_MANAGE
        ):
            raise PermissionDeniedError("Only the person who saved it can remove it.")

        await saved.adelete()
