"""Which writes drop which credential snapshots (see ``cache_layer.invalidation``)."""

from apps.common.cache_layer import invalidates_on
from apps.developer.models import APIKey, ServiceAccount
from apps.identity.cache.auth import (
    api_key_snapshot_cache,
    membership_snapshot_cache,
    revoked_token_cache,
    service_account_snapshot_cache,
)
from apps.identity.cache.reads import (
    members_cache,
    organisation_cache,
    profile_cache,
    user_organisations_cache,
)
from apps.identity.models import (
    MfaFactor,
    OrganisationMembership,
    RevokedAccessToken,
    User,
    WebAuthnCredential,
)
from apps.organisations.models import Organisation


@invalidates_on(OrganisationMembership, skip_created=True)
def membership_changed(membership, *, deleted):
    membership_snapshot_cache.invalidate(str(membership.id))


@invalidates_on(User, skip_created=True)
def user_changed(user, *, deleted):
    # Deactivating a person signs them out of every organisation at once.
    for membership_id in OrganisationMembership.super_objects.filter(
        user_id=user.pk
    ).values_list("id", flat=True):
        membership_snapshot_cache.invalidate(str(membership_id))


@invalidates_on(Organisation, skip_created=True)
def organisation_changed(organisation, *, deleted):
    # Snapshots carry the organisation's active flag.
    for membership_id in OrganisationMembership.super_objects.filter(
        organisation_id=organisation.pk
    ).values_list("id", flat=True):
        membership_snapshot_cache.invalidate(str(membership_id))
    for key_hash in APIKey.super_objects.filter(
        organisation_id=organisation.pk
    ).values_list("key_hash", flat=True):
        api_key_snapshot_cache.invalidate(key_hash)


@invalidates_on(APIKey, skip_created=True)
def api_key_changed(api_key, *, deleted):
    api_key_snapshot_cache.invalidate(api_key.key_hash)


@invalidates_on(ServiceAccount, skip_created=True)
def service_account_changed(account, *, deleted):
    service_account_snapshot_cache.invalidate(account.client_id)


@invalidates_on(RevokedAccessToken)
def revocation_recorded(revoked, *, deleted):
    # Drops a cached "not revoked"; the session service also writes "revoked".
    revoked_token_cache.invalidate(revoked.jti)


# --- console reads ----------------------------------------------------------------


@invalidates_on(OrganisationMembership)
def membership_listed(membership, *, deleted):
    # Joining, leaving or a role change shows in the team list and the switcher.
    members_cache.invalidate(scope_id=membership.organisation_id)
    user_organisations_cache.invalidate(scope_id=membership.user_id)


@invalidates_on(User, skip_created=True)
def person_changed(user, *, deleted):
    profile_cache.invalidate(scope_id=user.pk)
    # Names and emails appear in every team list the person is on.
    for organisation_id in OrganisationMembership.super_objects.filter(
        user_id=user.pk
    ).values_list("organisation_id", flat=True):
        members_cache.invalidate(scope_id=organisation_id)


@invalidates_on(MfaFactor, WebAuthnCredential)
def second_factor_changed(factor, *, deleted):
    profile_cache.invalidate(scope_id=factor.user_id)


@invalidates_on(Organisation, skip_created=True)
def organisation_details_changed(organisation, *, deleted):
    organisation_cache.invalidate(scope_id=organisation.pk)
    # Its name and slug appear in each member's organisation switcher.
    for user_id in OrganisationMembership.super_objects.filter(
        organisation_id=organisation.pk
    ).values_list("user_id", flat=True):
        user_organisations_cache.invalidate(scope_id=user_id)
