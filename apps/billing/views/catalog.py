"""Public, Lago-backed plan catalog."""

from ninja import Router

from apps.billing.schemas import BillingPlanRead
from apps.billing.services.plans.subscriptions import public_plan_catalog

router = Router(tags=["billing-catalog"], auth=None)


@router.get("/plans", response=list[BillingPlanRead])
async def list_billing_plans(request):
    """The plans on offer, with prices. Public, so visitors can see it.

    Used by: web Pricing (/pricing) and Settings > Billing > Plan; also the public
    API, with an API key.
    """

    return await public_plan_catalog()


@router.get("/rate-card", response=dict)
async def get_rate_card(request):
    """What a credit buys, from the same settings that charge it (ACT-55).

    Only rates the platform actually charges are listed; nothing is estimated here.

    Used by: web Pricing (/pricing), credit calculator; also the public API, with an
    API key.
    """

    from django.conf import settings

    return {
        "currency": getattr(settings, "LAGO_DEFAULT_CURRENCY", "NGN"),
        # Price of one prepaid credit in the currency's major unit.
        "credit_price": float(getattr(settings, "LAGO_WALLET_RATE_AMOUNT", "1") or 1),
        "rates": [
            {
                "key": "voice_minute",
                "label": "AI voice, per connected minute",
                "unit": "minute",
                "credits": int(
                    getattr(
                        settings,
                        "CAMPAIGN_PROVISIONAL_CREDITS_PER_CONNECTED_MINUTE",
                        10,
                    )
                ),
                "note": "Provisional rate, held per connected minute on calls.",
            },
            {
                "key": "whatsapp_voice_call",
                "label": "WhatsApp voice call",
                "unit": "call",
                "credits": int(
                    getattr(settings, "WHATSAPP_VOICE_CREDITS_PER_CALL", 40)
                ),
                "note": "Flat price per answered WhatsApp call.",
            },
            {
                "key": "ai_messaging",
                "label": "AI messaging, per 1,000 tokens",
                "unit": "1,000 tokens",
                "credits": settings.TEXT_AGENT_CREDITS_PER_1K_TOKENS,
                "note": (
                    "Plans include monthly credits. Only use beyond them is charged."
                ),
            },
        ],
    }
