"""Campaign list and the campaign board (progress columns).

The board counts contacts and dial attempts, which change on every call of a
running campaign, so it keeps a short TTL and refreshes on each change; the
``campaign.updated`` push that makes clients re-fetch fires on the same
writes.
"""

from apps.campaigns.schemas import CampaignRead
from apps.common.cache_layer import BaseCacheRepository, Scope


class _CampaignCache[T](BaseCacheRepository[T]):
    scope = Scope.ORG
    generation = "campaigns"


class CampaignsCache(_CampaignCache[list[CampaignRead]]):
    domain = "campaigns"  # ident: {"status": …}
    schema = list[CampaignRead]
    ttl = 300


class CampaignBoardCache(_CampaignCache[dict]):
    domain = "campaign-board"  # ident: page, page size, search and status
    ttl = 30


campaigns_cache = CampaignsCache()
campaign_board_cache = CampaignBoardCache()


def campaigns_changed(organisation_id) -> None:
    campaigns_cache.invalidate(scope_id=organisation_id)
