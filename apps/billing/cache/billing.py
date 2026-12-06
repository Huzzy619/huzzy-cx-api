"""Billing reads: the organisation's plan code, its billing pages, and plans.

- ``plan_code_cache`` answers ``plan_code_for_organisation``, which API-key
  requests ask on every call (plan entitlement).
- ``billing_read_cache`` holds the console's billing reads (credits, status,
  subscription, summary, invoices) for one organisation. They share one
  generation, so any wallet, ledger, link or payment write refreshes them all.
- ``plan_catalog_cache`` holds the public plan list, which otherwise costs one
  Lago call per plan on every request.
"""

from apps.billing.plan_catalog import PLAN_CATALOG
from apps.common.cache_layer import BaseCacheRepository, Scope, params_hash


class PlanCodeCache(BaseCacheRepository[str]):
    domain = "plan-code"
    scope = Scope.ORG
    ttl = 600


class BillingReadCache(BaseCacheRepository[dict]):
    """One entry per page (``ident``: credits, status, subscription, …).

    Short TTL: a few figures (this month's conversations, Lago invoices)
    change without a local write.
    """

    domain = "billing"
    scope = Scope.ORG
    ttl = 60
    generation = "billing"


class PlanCatalogCache(BaseCacheRepository[list[dict]]):
    domain = "plans"
    scope = Scope.GLOBAL
    ttl = 3600

    @staticmethod
    def catalog_version() -> str:
        """Changes when the plans defined in code change (a deploy)."""

        return params_hash({"codes": [spec.code for spec in PLAN_CATALOG]})


plan_code_cache = PlanCodeCache()
billing_read_cache = BillingReadCache()
plan_catalog_cache = PlanCatalogCache()
