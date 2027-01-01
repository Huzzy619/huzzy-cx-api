"""Database access for payment attempts."""

from apps.billing.models import BillingPaymentIntent
from apps.common.base_repository import BaseRepository


class BillingPaymentIntentRepository(BaseRepository[BillingPaymentIntent]):
    model = BillingPaymentIntent

    async def in_organisation(
        self, *, organisation_id, reference: str
    ) -> BillingPaymentIntent | None:
        return await self.afilter_first(
            organisation_id=organisation_id, reference=reference
        )


billing_payment_intent_repository = BillingPaymentIntentRepository()
