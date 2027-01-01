"""Turn a finished conversation into searchable chunks (ASK-CI-30).

One chunk holds the summary. The transcript (or the messages of a chat) is
cut into windows of whole turns, about 400 tokens each with about 50 tokens
of overlap, so a quote is never split mid-sentence and each window knows the
seconds it covers for "play from here".
"""

import re
from dataclasses import dataclass

# About 4 characters a token.
WINDOW_CHARS = 1600
OVERLAP_CHARS = 200
SPEAKERS = {"user": "Customer", "customer": "Customer", "inbound": "Customer"}


@dataclass(frozen=True)
class Turn:
    speaker: str  # "Customer", "Agent", or "" for a line without a speaker
    text: str
    at: float | None  # seconds from the start


@dataclass(frozen=True)
class Chunk:
    kind: str
    text: str
    t_start: float | None = None
    t_end: float | None = None
    # Seconds of each line, for "play from" the line that matched.
    times: tuple[float | None, ...] = ()


def speaker(role: str) -> str:
    return SPEAKERS.get(role, "Agent")


def turn_line(turn: Turn) -> str:
    text = re.sub(r"\s+", " ", turn.text).strip()
    return f"{turn.speaker}: {text}" if turn.speaker else text


def words(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9']+", text.lower()) if len(word) > 2}


def best_line(lines: list[str], query: str) -> int | None:
    """The line sharing most words with the query; None when none does."""

    wanted = words(query)
    spoken = [re.sub(r"^(Customer|Agent): ", "", line) for line in lines]
    scores = [len(wanted & words(line)) for line in spoken]
    if not scores or max(scores) == 0:
        return None

    return scores.index(max(scores))


def summary_chunk(
    *, executive_summary: str, primary_intent: str = "", issue_category: str = ""
) -> Chunk | None:
    """The summary with its topic labels, so a search for "billing dispute"
    finds a conversation labelled that way even if nobody said those words."""

    text = (executive_summary or "").strip()
    if not text:
        return None

    labels = [
        label.replace("_", " ")
        for label in (primary_intent, issue_category)
        if label and label not in {"general", "resolve"}
    ]
    if labels:
        text = f"{text}\nTopics: {', '.join(labels)}"

    return Chunk(kind="summary", text=text)


def windows(turns: list[Turn], *, kind: str) -> list[Chunk]:
    """Windows of whole turns. A turn longer than a window is a window alone."""

    chunks: list[Chunk] = []
    start = 0
    while start < len(turns):
        size = 0
        end = start
        while end < len(turns) and (end == start or size < WINDOW_CHARS):
            size += len(turn_line(turns[end])) + 1
            end += 1

        window = turns[start:end]
        timed = [turn.at for turn in window if turn.at is not None]
        chunks.append(
            Chunk(
                kind=kind,
                text="\n".join(turn_line(turn) for turn in window),
                t_start=min(timed) if timed else None,
                t_end=max(timed) if timed else None,
                times=tuple(turn.at for turn in window),
            )
        )

        if end >= len(turns):
            break

        # Step back over whole turns worth about OVERLAP_CHARS.
        back = end
        overlap = 0
        while back - 1 > start and overlap < OVERLAP_CHARS:
            back -= 1
            overlap += len(turn_line(turns[back])) + 1

        start = back if back > start else end

    return chunks
