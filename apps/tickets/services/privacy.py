"""Card numbers, PINs and one-time codes never go into a ticket."""

import re

REMOVED = "[removed]"

# Cards start with 2 to 6 and have 14 to 19 digits. Order numbers mostly don't.
_LONG_NUMBER = re.compile(r"(?<![\w+])[2-6]\d(?:[ -]?\d){12,17}(?!\w)")
# "PIN is 1234", "OTP: 482 157", "cvv 123"
_SPOKEN_SECRET = re.compile(
    r"\b(pin|otp|cvv|cvc|password|passcode|one[- ]time (?:code|password))\b"
    r"(\s*(?:number|code)?\s*(?:is|was|:|=|-)?\s*)"
    r"(\d(?:[ -]?\d){2,7})\b",
    re.IGNORECASE,
)


def _is_card(digits: str) -> bool:
    """The check digit rule every payment card number follows."""

    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)

        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2

        total += value

    return total % 10 == 0


def remove_secrets(text: str) -> str:
    def card(match: re.Match) -> str:
        digits = re.sub(r"\D", "", match.group())
        return REMOVED if _is_card(digits) else match.group()

    text = _LONG_NUMBER.sub(card, text)
    return _SPOKEN_SECRET.sub(rf"\1\2{REMOVED}", text)
