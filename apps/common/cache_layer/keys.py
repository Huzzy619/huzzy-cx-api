"""How cache keys are named.

Every key is ``{prefix}:v{schema}:{scope}[:{scope_id}]:{domain}[:{ident}]``:

    cache:v1:global:plans
    cache:v1:auth:membership:8f1c…
    cache:v1:org:7f3c…:members:3a9e04c1d2b7f0aa:g1733400000123

- ``scope`` says who the value belongs to. Organisation and user data always
  carries the owner's id, so one tenant can never read another tenant's entry,
  and everything an organisation owns can be found with one prefix scan.
- ``ident`` picks the entry. Mappings (filters, pages, date ranges) are turned
  into a short stable hash so equal queries share a key.
- Collection caches append ``g{generation}``; see ``invalidation.py``.
"""

import hashlib
from collections.abc import Mapping
from enum import StrEnum

import orjson
from django.conf import settings


class Scope(StrEnum):
    GLOBAL = "global"  # same for every caller: catalogues, plans
    AUTH = "auth"  # credential snapshots, keyed by their own ids
    ORG = "org"  # one organisation's data
    USER = "user"  # one person's data


def root() -> str:
    return f"{settings.CACHE_KEY_PREFIX}:v{settings.CACHE_SCHEMA_VERSION}"


def params_hash(params: Mapping) -> str:
    """A short stable hash of query parameters (key order does not matter)."""

    encoded = orjson.dumps(params, option=orjson.OPT_SORT_KEYS, default=str)
    return hashlib.sha1(encoded, usedforsecurity=False).hexdigest()[:16]


def ident_part(ident: object) -> str:
    if ident is None or ident == "":
        return ""
    if isinstance(ident, Mapping):
        return params_hash(ident)

    return str(ident)


def build_key(
    *,
    scope: Scope,
    domain: str,
    scope_id: object = None,
    ident: object = None,
    generation: int | None = None,
) -> str:
    parts = [root(), scope.value]

    if scope in (Scope.ORG, Scope.USER):
        if not scope_id:
            raise ValueError(f"A {scope} cache key needs the owner's id.")
        parts.append(str(scope_id))

    parts.append(domain)
    ident_text = ident_part(ident)
    if ident_text:
        parts.append(ident_text)
    if generation is not None:
        parts.append(f"g{generation}")

    return ":".join(parts)


def generation_key(*, scope: Scope, collection: str, scope_id: object = None) -> str:
    owner = f":{scope_id}" if scope_id else ""
    return f"{root()}:gen:{scope.value}{owner}:{collection}"


def lease_key(key: str) -> str:
    return f"{key}:lease"


def org_pattern(organisation_id: object) -> str:
    return f"{root()}:org:{organisation_id}:*"


def domain_pattern(domain: str) -> str:
    return f"{root()}:*:{domain}*"


def everything_pattern() -> str:
    return f"{settings.CACHE_KEY_PREFIX}:*"
