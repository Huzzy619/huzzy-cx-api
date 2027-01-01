"""Turning cached values into bytes and back.

A value is stored inside a small envelope so a reader also learns when it
expires and how long it took to build, which early refresh needs:

    {"v": <value>, "e": <expires at, unix seconds>, "d": <build seconds>}
    {"n": 1, "e": …}   a cached "not found"

``JsonSerializer`` is for raw Redis. With a ``schema`` (any type pydantic
accepts: a Ninja schema, ``list[MemberOut]``, a dataclass) values are dumped
in JSON mode and validated back into that type on read. Without one, values
must be plain JSON data.

``PassthroughSerializer`` is for Django's cache backend, which pickles the
envelope itself.
"""

from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property
from typing import Any

import orjson
from pydantic import TypeAdapter


@dataclass(frozen=True)
class Envelope:
    value: Any
    expires_at: float
    build_seconds: float = 0.0
    missing: bool = False

    def to_data(self, dump) -> dict:
        if self.missing:
            return {"n": 1, "e": self.expires_at}
        return {"v": dump(self.value), "e": self.expires_at, "d": self.build_seconds}

    @classmethod
    def from_data(cls, data: dict, load) -> Envelope:
        if data.get("n"):
            return cls(value=None, expires_at=data["e"], missing=True)
        return cls(
            value=load(data["v"]),
            expires_at=data["e"],
            build_seconds=data.get("d", 0.0),
        )


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value)

    raise TypeError(f"{type(value).__name__} is not JSON serialisable")


class JsonSerializer:
    def __init__(self, schema: Any = None) -> None:
        self.schema = schema

    @cached_property
    def _adapter(self) -> TypeAdapter | None:
        return TypeAdapter(self.schema) if self.schema is not None else None

    def coerce(self, value: Any) -> Any:
        """Turn a builder's result (ORM rows, dicts) into the schema's type."""

        if value is None:
            return value

        if self._adapter is None:
            # Plain data: round-trip it so a fresh build looks exactly like a
            # cached read (dates as ISO strings, decimals as strings).
            return orjson.loads(orjson.dumps(value, default=_json_default))

        return self._adapter.validate_python(value, from_attributes=True)

    def dump_value(self, value: Any) -> Any:
        if self._adapter is None:
            return value
        return self._adapter.dump_python(value, mode="json")

    def load_value(self, data: Any) -> Any:
        if self._adapter is None:
            return data
        return self._adapter.validate_python(data)

    def dumps(self, envelope: Envelope) -> bytes:
        return orjson.dumps(envelope.to_data(self.dump_value), default=_json_default)

    def loads(self, raw: bytes) -> Envelope:
        return Envelope.from_data(orjson.loads(raw), self.load_value)

    def dumps_plain(self, value: Any) -> bytes:
        """For hash fields and set members, which carry no envelope."""

        return orjson.dumps(self.dump_value(value), default=_json_default)

    def loads_plain(self, raw: bytes) -> Any:
        return self.load_value(orjson.loads(raw))


class PassthroughSerializer:
    """Django's cache pickles whatever it is given, so hand it the envelope."""

    def coerce(self, value: Any) -> Any:
        return value

    def dumps(self, envelope: Envelope) -> dict:
        return envelope.to_data(lambda value: value)

    def loads(self, raw: dict) -> Envelope:
        return Envelope.from_data(raw, lambda value: value)
