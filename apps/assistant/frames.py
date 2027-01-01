"""Pictures a user shares with one message: a camera or screen frame, or the
box they drew round part of the page (AK19, ASK-VOICE-60 to 63).

A picture lives for one run, in memory, and nowhere else:

- ``take_frames`` lifts the images out of the run input before the graph sees
  it and leaves ``[image shared]`` where each one was, so the checkpoint and
  the stored messages only ever hold that marker;
- the agent node adds the frames to its model call (``with_frames``), which
  is a copy of the history, never the state;
- the run's context is cleared when the run ends.

Only inline, small, real pictures pass. A frame the organisation has switched
off, or one that is too big, the wrong kind, or the third in a message, is
dropped, and the run carries a plain-words note saying so.
"""

import base64
import binascii
from dataclasses import dataclass, field
from typing import Any

from ag_ui.core import RunAgentInput, UserMessage

PLACEHOLDER = "[image shared]"
# Limits from ASK-VOICE-62. The app sends one frame per turn; two is a margin.
MAX_FRAMES = 2
MAX_BYTES = 500 * 1024

# What a real picture of each kind starts with, so a frame can't claim to be
# an image and carry something else.
SIGNATURES = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/webp": (b"RIFF",),
}

SHARING_OFF = (
    "Sharing is turned off for your organisation, so Kora didn't see the picture."
)
NOT_A_PICTURE = "Kora couldn't use that picture, so it answered without it."


@dataclass(frozen=True)
class Frame:
    mime_type: str
    # Base64. Never shown in a repr, so a log line can't carry it by accident.
    data: str = field(repr=False)

    @property
    def size(self) -> int:
        return len(self.data) * 3 // 4


@dataclass
class Taken:
    """What ``take_frames`` found in a run input."""

    run_input: RunAgentInput
    frames: list[Frame] = field(default_factory=list)
    # Plain words for the user when a picture was left out; "" otherwise.
    note: str = ""


def _frame(part: Any) -> Frame | None:
    """A shared screen picture, or nothing if it is not a safe image.

    The size is estimated from the base64 length first, so a huge upload is never
    decoded. The first bytes must match the stated type, which stops other files
    being passed off as images.
    """

    source = getattr(part, "source", None)
    if source is None or getattr(source, "type", "") != "data":
        return None

    mime = (source.mime_type or "").lower()
    if mime not in SIGNATURES:
        return None
    # Cheap check first, so an oversized body is never decoded.
    if len(source.value) * 3 // 4 > MAX_BYTES + 3:
        return None

    try:
        raw = base64.b64decode(source.value, validate=True)
    except binascii.Error, ValueError:
        return None

    if len(raw) > MAX_BYTES or not raw.startswith(SIGNATURES[mime]):
        return None
    if mime == "image/webp" and raw[8:12] != b"WEBP":
        return None

    return Frame(mime_type=mime, data=source.value)


def _flatten(
    message: UserMessage, *, keep: bool, allowed: bool
) -> tuple[str, list[Frame], int]:
    """The message as text, the frames it carried that may be used, and how
    many pictures were left out."""

    if isinstance(message.content, str):
        return message.content, [], 0

    texts: list[str] = []
    frames: list[Frame] = []
    left_out = 0
    for part in message.content:
        if part.type == "text":
            texts.append(part.text)
        elif part.type == "image":
            texts.append(PLACEHOLDER)
            frame = _frame(part) if keep and allowed else None
            if frame is not None and len(frames) < MAX_FRAMES:
                frames.append(frame)
            else:
                left_out += 1
        else:
            # Audio, video and documents aren't shared with Kora.
            texts.append(PLACEHOLDER)
            left_out += 1

    return "\n".join(text for text in texts if text), frames, left_out


def take_frames(run_input: RunAgentInput, *, new_message: bool, allowed: bool) -> Taken:
    """Lift the images out of ``run_input``.

    Only the last user message of a run that carries a new message can bring
    frames. Pictures in earlier messages are always dropped: a frame is seen
    once, on the turn it was shared.
    """

    messages = list(run_input.messages)
    last = max(
        (i for i, message in enumerate(messages) if message.role == "user"),
        default=-1,
    )
    frames: list[Frame] = []
    left_out = 0
    for index, message in enumerate(messages):
        if message.role != "user" or isinstance(message.content, str):
            continue

        text, found, dropped = _flatten(
            message, keep=new_message and index == last, allowed=allowed
        )
        messages[index] = message.model_copy(update={"content": text})
        frames += found
        left_out += dropped

    note = ""

    if left_out and new_message:
        note = NOT_A_PICTURE if allowed else SHARING_OFF

    return Taken(
        run_input=run_input.model_copy(update={"messages": messages}),
        frames=frames,
        note=note,
    )


def with_frames(history: list, frames: list[Frame]) -> list:
    """``history`` for one model call, with the frames on the latest question.

    A copy: the thread's own messages are left as they are.
    """

    if not frames:
        return history

    # Imported here: LangChain must not load at API startup
    # (apps/common/tests/test_startup_imports.py).
    from langchain_core.messages import HumanMessage

    for index in range(len(history) - 1, -1, -1):
        message = history[index]
        if isinstance(message, HumanMessage):
            content: list[str | dict] = [{"type": "text", "text": str(message.content)}]
            content += [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{f.mime_type};base64,{f.data}"},
                }
                for f in frames
            ]

            copy = list(history)
            copy[index] = HumanMessage(content=content, id=message.id)

            return copy

    return history
