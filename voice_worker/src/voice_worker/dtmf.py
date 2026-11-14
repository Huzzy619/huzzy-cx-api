"""SIP DTMF digit buffer. Digits stay in the room until a code is complete."""

from __future__ import annotations


class DtmfBuffer:
    """Collect digits until ``#`` or ``length`` digits, then return the code."""

    def __init__(self, length: int = 4) -> None:
        self._length = length
        self.digits = ""

    def push(self, digit: str) -> str | None:
        if digit == "#":
            code = self.digits
            self.digits = ""
            return code or None
        if len(digit) != 1 or not digit.isdigit():
            return None
        self.digits += digit
        if len(self.digits) >= self._length:
            code = self.digits
            self.digits = ""
            return code
        return None

    def clear(self) -> None:
        self.digits = ""
