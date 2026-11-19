"""Phone-number parsing and E.164 normalisation.

Parsing and validation are delegated to libphonenumber through
``django-phonenumber-field``. The platform only needs the library's parser, not
its model field, so numbers stay stored as plain strings.
"""

from phonenumber_field.phonenumber import PhoneNumber
from phonenumbers import NumberParseException

from apps.common.exceptions import ValidationError


def parse_phone(value: str) -> PhoneNumber | None:
    """Parse a number, returning ``None`` when it is empty or invalid."""

    raw = (value or "").strip()
    if not raw:
        return None
    try:
        number = PhoneNumber.from_string(raw)
    except NumberParseException:
        return None
    return number if number.is_valid() else None


def normalise_phone(value: str) -> str:
    """Return the E.164 form of ``value``, or ``""`` when it is invalid."""

    number = parse_phone(value)
    return str(number.as_e164) if number is not None else ""


def require_phone(
    value: str,
    message: str = "A valid phone number, including country code, is required.",
) -> str:
    """Return the E.164 form of ``value`` or raise a validation error."""

    normalised = normalise_phone(value)
    if not normalised:
        raise ValidationError(message)
    return normalised
