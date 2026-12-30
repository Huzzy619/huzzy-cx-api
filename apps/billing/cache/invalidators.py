"""Which writes refresh which billing reads."""

from apps.billing.cache.billing import billing_read_cache, plan_code_cache
from apps.billing.models import (
    BillingCustomerLink,
    BillingPaymentIntent,
    CreditLedgerEntry,
    OrgCreditWallet,
    PaymentMethodRef,
)
from apps.common.cache_layer import invalidates_on
from apps.identity.models import OrganisationMembership
from apps.organisations.models import Organisation
from apps.voice_agents.models import WorkspaceUsageCounter


@invalidates_on(BillingCustomerLink)
def billing_link_changed(link, *, deleted):
    plan_code_cache.invalidate(scope_id=link.organisation_id)
    billing_read_cache.invalidate(scope_id=link.organisation_id)


@invalidates_on(
    OrgCreditWallet,
    CreditLedgerEntry,
    BillingPaymentIntent,
    PaymentMethodRef,
    OrganisationMembership,  # seat counts on the subscription page
    WorkspaceUsageCounter,  # AI messaging used this month
)
def billing_figures_changed(row, *, deleted):
    billing_read_cache.invalidate(scope_id=row.organisation_id)


@invalidates_on(Organisation, skip_created=True)
def organisation_changed(organisation, *, deleted):
    billing_read_cache.invalidate(scope_id=organisation.pk)
