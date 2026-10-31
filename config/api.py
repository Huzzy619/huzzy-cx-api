"""Top-level Django Ninja API.

Routers are versioned under ``/api/v1/`` by ``config.urls``. Each domain app
exposes its own router so the API surface stays close to the domain it serves.
"""

from ninja import NinjaAPI

from apps.agents.views import router as agents_router
from apps.campaigns.views import router as campaigns_router
from apps.common.exceptions import KoraError
from apps.contact_centres.views import router as contact_centres_router
from apps.customers.views import router as customers_router
from apps.identity.views import org_router as identity_org_router
from apps.identity.views import router as identity_auth_router
from apps.interactions.views import router as interactions_router
from apps.telephony.views import router as telephony_router
from apps.voice_agents.views import internal_router as voice_internal_router
from apps.voice_agents.views import router as voice_agents_router
from apps.workforce.views import router as workforce_router

api = NinjaAPI(
    title="Kora CX API",
    version="1.0.0",
    description="Agentic CX control plane for Kora CX.",
)


@api.exception_handler(KoraError)
def _kora_error_handler(request, exc: KoraError):
    return api.create_response(
        request,
        {"code": exc.code, "message": exc.message, "context": exc.context},
        status=exc.http_status,
    )


api.add_router("/auth/", identity_auth_router, tags=["auth"])
api.add_router("/organisations/", identity_org_router, tags=["organisations"])
api.add_router("/contact-centres/", contact_centres_router, tags=["contact-centres"])
api.add_router("/customers/", customers_router, tags=["customers"])
api.add_router("/workforce/", workforce_router, tags=["workforce"])
api.add_router("/agents/", agents_router, tags=["agents"])
api.add_router("/interactions/", interactions_router, tags=["interactions"])
api.add_router("/voice-agents/", voice_agents_router, tags=["voice-agents"])
api.add_router(
    "/internal/voice/", voice_internal_router, tags=["voice-internal"]
)
api.add_router("/campaigns/", campaigns_router, tags=["campaigns"])
api.add_router("/webhooks/telephony/", telephony_router, tags=["telephony-webhooks"])
