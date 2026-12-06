"""Identity reads the console makes on every page load.

- ``profile_cache``: the person behind ``/auth/me`` (per user).
- ``user_organisations_cache``: the organisation switcher (per user).
- ``organisation_cache``: ``/organisations/me`` (per organisation).
- ``members_cache``: the team list, without live presence (per organisation).
  Presence changes by the second, so the view adds it after the cache read.
"""

from apps.common.cache_layer import BaseCacheRepository, Scope
from apps.identity.schemas import MembershipOut, OrganisationChoice, OrganisationOut


class ProfileCache(BaseCacheRepository[dict]):
    """The person's own fields of ``PrincipalRead`` (email, name, MFA state…)."""

    domain = "profile"
    scope = Scope.USER
    ttl = 300


class UserOrganisationsCache(BaseCacheRepository[list[OrganisationChoice]]):
    domain = "organisations"
    scope = Scope.USER
    schema = list[OrganisationChoice]
    ttl = 600


class OrganisationCache(BaseCacheRepository[OrganisationOut]):
    domain = "organisation"
    scope = Scope.ORG
    schema = OrganisationOut
    ttl = 600


class MembersCache(BaseCacheRepository[list[MembershipOut]]):
    domain = "members"
    scope = Scope.ORG
    schema = list[MembershipOut]
    ttl = 600


profile_cache = ProfileCache()
user_organisations_cache = UserOrganisationsCache()
organisation_cache = OrganisationCache()
members_cache = MembersCache()
