"""What Ask Kora remembers about each user (AK11, ASK-ARCH-30, ASK-UX-24).

A memory is saved only when the user said yes in that turn: they asked Kora
to remember, or answered yes to Kora's "Want me to remember …?". It is
checked first: no customer details, no figures, nothing copied from a
conversation's content. The same thing said twice updates one memory.
Memories expire after 180 days unless renewed. Each question gets the five
most relevant, by embedding when one is configured, else by shared words.
"""

import logging
import math
import re
from datetime import timedelta
from typing import Any

from django.utils import timezone

from apps.assistant.models import AssistantMemory
from apps.assistant.repositories.memory import assistant_memory_repository
from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.permissions import Permission
from apps.common.security import SecurityContext
from apps.integrations.knowledge import build_embedding_client

logger = logging.getLogger(__name__)

KEEP_DAYS = 180
MAX_PER_USER = 50
TOP = 5
SAME_COSINE = 0.92
SAME_WORDS = 0.8
# Records a remembered name may point at, and who may see each.
REF_PERMISSIONS = {"team": Permission.WORKFORCE_READ, "queue": Permission.ROUTING_READ}

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE = re.compile(r"\+?\d[\d\s().-]{6,}\d")
# A figure: a number of three or more digits, a percentage or an amount.
_FIGURE = re.compile(
    r"\d{3,}|\d+(\.\d+)?\s*%|[₦$£€]\s*\d|\d+(\.\d+)?\s*(k|m|bn)\b", re.I
)


def unsafe_reason(text: str, untrusted: list[str]) -> str | None:
    """Why ``text`` can't be remembered, or None."""

    if _EMAIL.search(text) or _PHONE.search(text):
        return "it has contact details"
    if _FIGURE.search(text):
        return "it has figures, which go out of date; ask me for them instead"

    lowered = " ".join(text.lower().split())
    for content in untrusted:
        if len(lowered) >= 20 and lowered in " ".join(content.lower().split()):
            return "it came from a conversation's content, not from you"

    return None


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def _overlap(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


async def _embed(texts: list[str]) -> list[list[float]] | None:
    client = build_embedding_client()
    if client is None or not texts:
        return None

    try:
        return await client.embed_many(texts)
    except Exception:
        logger.warning("Memory embedding failed", exc_info=True)
        return None


def same(memory: AssistantMemory, text: str, vector: list[float] | None) -> bool:
    if " ".join(memory.text.lower().split()) == " ".join(text.lower().split()):
        return True
    if vector and memory.embedding:
        return _cosine(vector, memory.embedding) >= SAME_COSINE

    return _overlap(words(memory.text), words(text)) >= SAME_WORDS


async def remember(
    principal: SecurityContext,
    *,
    text: str,
    kind: str,
    refs: list[dict] | None,
    consented: bool,
    untrusted: list[str],
) -> dict[str, Any]:
    """Save (or renew) a memory. Returns what happened, for the model."""

    text = " ".join(text.split())[:300]

    if not consented:
        return {
            "saved": False,
            "reason": "The user hasn't said yes. Ask first with the confirm tool.",
        }

    reason = unsafe_reason(text, untrusted)
    if reason:
        return {"saved": False, "reason": f"Not remembered: {reason}."}

    organisation_id, user_id = principal.organisation_id, principal.user_id
    checked = await _allowed_refs(principal, refs or [])
    vectors = await _embed([text])
    vector = vectors[0] if vectors else None
    now = timezone.now()
    live = await assistant_memory_repository.live(
        organisation_id=organisation_id, user_id=user_id
    )
    match = next((m for m in live if same(m, text, vector)), None)
    if match is None and len(live) >= MAX_PER_USER:
        return {
            "saved": False,
            "reason": "The user has too many memories; ask them to remove some.",
        }

    memory = match or AssistantMemory(organisation_id=organisation_id, user_id=user_id)
    memory.kind = kind
    memory.text = text
    memory.refs = checked
    memory.embedding = vector or []
    memory.expires_at = now + timedelta(days=KEEP_DAYS)
    memory.confirmed_at = now
    await memory.asave()

    return {
        "saved": True,
        "updated": match is not None,
        "id": str(memory.id),
        "text": text,
    }


async def _allowed_refs(principal: SecurityContext, refs: list[dict]) -> list[dict]:
    """Refs to records that exist in the organisation and that the user
    may see now (ASK-SEC: remembered ids are checked every time)."""

    visible = [
        ref
        for ref in refs
        if REF_PERMISSIONS.get(str(ref.get("type")))
        and principal.has_permission(REF_PERMISSIONS[str(ref.get("type"))])
    ]
    return await assistant_memory_repository.existing_refs(
        principal.organisation_id, visible
    )


async def relevant(principal: SecurityContext, question: str) -> list[dict]:
    """The user's most relevant memories for ``question`` (up to five),
    with remembered records checked again."""

    if not principal.user_id:
        return []

    live = await assistant_memory_repository.live(
        organisation_id=principal.organisation_id, user_id=principal.user_id
    )
    if not live:
        return []
    if len(live) > TOP:
        live = await _rank(live, question)

    chosen = live[:TOP]
    await assistant_memory_repository.mark_used([m.id for m in chosen])

    return [
        {"text": m.text, "kind": m.kind, "refs": await _allowed_refs(principal, m.refs)}
        for m in chosen
    ]


async def _rank(live: list[AssistantMemory], question: str) -> list[AssistantMemory]:
    vectors = await _embed([question]) if any(m.embedding for m in live) else None
    if vectors:
        asked = vectors[0]
        return sorted(live, key=lambda m: -_cosine(asked, m.embedding or []))

    asked_words = words(question)
    return sorted(live, key=lambda m: -len(asked_words & words(m.text)))


def memory_note(memories: list[dict]) -> str:
    """The system prompt's lines about the user."""

    if not memories:
        return ""

    lines = []
    for memory in memories:
        line = f"- {memory['text']}"

        if memory["refs"]:
            names = ", ".join(
                f"{r['type']} {r['label']} (id {r['id']})" for r in memory["refs"]
            )
            line += f" [refers to: {names}]"

        lines.append(line)

    return "\n".join(lines)


def memory_view(memory: AssistantMemory) -> dict[str, Any]:
    return {
        "id": str(memory.id),
        "kind": memory.kind,
        "text": memory.text,
        "refs": memory.refs or [],
        "expires_at": memory.expires_at,
        "created_at": memory.created_at,
        "last_used_at": memory.last_used_at,
    }


class ListMemoriesService(BaseService):
    def __init__(self, *, principal: SecurityContext) -> None:
        self.principal = principal

    async def process(self) -> dict[str, Any]:
        rows = await assistant_memory_repository.live(
            organisation_id=self.principal.organisation_id,
            user_id=self.principal.user_id,
        )
        return {"items": [memory_view(row) for row in rows]}


class UpdateMemoryService(BaseService):
    """Edit a memory's words, or renew it for another 180 days."""

    def __init__(
        self, *, principal: SecurityContext, memory_id, text: str | None, renew: bool
    ) -> None:
        self.principal = principal
        self.memory_id = memory_id
        self.text = text
        self.renew = renew

    async def process(self) -> dict[str, Any]:
        memory = await _mine(self.principal, self.memory_id)

        if self.text is not None:
            text = " ".join(self.text.split())[:300]
            reason = unsafe_reason(text, [])
            if not text or reason:
                raise ValidationError(
                    f"Can't remember that: {reason or 'it is empty'}."
                )

            memory.text = text
            vectors = await _embed([text])
            memory.embedding = vectors[0] if vectors else []

        if self.renew:
            memory.expires_at = timezone.now() + timedelta(days=KEEP_DAYS)

        await memory.asave()
        return memory_view(memory)


class DeleteMemoryService(BaseService):
    def __init__(self, *, principal: SecurityContext, memory_id) -> None:
        self.principal = principal
        self.memory_id = memory_id

    async def process(self) -> None:
        memory = await _mine(self.principal, self.memory_id)
        await memory.adelete()


async def _mine(principal: SecurityContext, memory_id) -> AssistantMemory:
    memory = await assistant_memory_repository.one(
        organisation_id=principal.organisation_id,
        user_id=principal.user_id,
        memory_id=memory_id,
    )
    if memory is None:
        raise NotFoundError("Memory not found.")

    return memory
