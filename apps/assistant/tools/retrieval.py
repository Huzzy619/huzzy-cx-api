"""Which tools to offer the model for a question (ASK-TOOL-11).

The model sees the core tools plus the ``TOP_K`` permitted tools whose name,
description and example questions best match the question. Matching uses the
embedding service when ``EMBEDDING_BASE_URL`` is set, and word overlap
otherwise (or when the embedding service fails), so tool selection never
depends on a service being up.
"""

import logging
import math
import re
from collections import Counter

from apps.assistant.tools.spec import ToolSpec

logger = logging.getLogger(__name__)

TOP_K = 12

# Tool texts embedded once per process: tools are code, so they only change
# with a deploy.
_embedded: dict[str, list[float]] = {}

_STOP_WORDS = frozenset(
    "a an and are as at be by did do does for from how i in is it me my of on "
    "or our show tell that the this to was we were what when which who why "
    "with you your".split()
)


def tool_text(spec: ToolSpec) -> str:
    return " ".join(
        [spec.name.replace("_", " "), spec.domain, spec.description, *spec.examples]
    )


def words(text: str) -> list[str]:
    """Lower-case words without stop words, with a plural "s" dropped."""

    out = []
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        if word in _STOP_WORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return out


def lexical_rank(question: str, specs: list[ToolSpec]) -> list[ToolSpec]:
    """Rank by shared words, rarer words counting more."""

    documents = {spec.name: Counter(words(tool_text(spec))) for spec in specs}
    frequency = Counter(word for doc in documents.values() for word in doc)
    total = len(specs) or 1
    query = set(words(question))

    def score(spec: ToolSpec) -> float:
        doc = documents[spec.name]
        return sum(
            math.log(1 + total / frequency[word]) * (1 + math.log(doc[word]))
            for word in query
            if word in doc
        )

    return sorted(specs, key=score, reverse=True)


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


async def embedding_rank(question: str, specs: list[ToolSpec]) -> list[ToolSpec] | None:
    """Rank by embedding similarity, or None when embeddings aren't set up."""

    from apps.integrations.knowledge import build_embedding_client

    client = build_embedding_client()
    if client is None:
        return None
    try:
        missing = [spec for spec in specs if spec.name not in _embedded]
        if missing:
            vectors = await client.embed_many([tool_text(spec) for spec in missing])
            _embedded.update(
                {
                    spec.name: vector
                    for spec, vector in zip(missing, vectors, strict=True)
                }
            )
        query = await client.embed(question)
    except Exception:
        logger.warning(
            "Tool embedding failed; matching on words instead", exc_info=True
        )
        return None
    return sorted(
        specs, key=lambda spec: _cosine(query, _embedded[spec.name]), reverse=True
    )


async def select(
    question: str, specs: list[ToolSpec], top_k: int = TOP_K
) -> list[ToolSpec]:
    """The core tools plus the best ``top_k`` of the rest for ``question``."""

    core = [spec for spec in specs if spec.core]
    others = [spec for spec in specs if not spec.core]
    ranked = await embedding_rank(question, others) or lexical_rank(question, others)
    return core + ranked[:top_k]
