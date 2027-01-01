"""Top-level Django Ninja API.

Routers are versioned under ``/api/v1/`` by ``config.urls``. Each domain app
exposes its own router so the API surface stays close to the domain it serves.
"""

import logging

from django.conf import settings
from django.db import OperationalError
from ninja import NinjaAPI
from psycopg_pool import PoolTimeout

from apps.actions.views.actions import router as actions_router
from apps.actions.views.definitions import router as action_definitions_router
from apps.actions.views.internal import router as internal_actions_router
from apps.activation.views import agents_router as activation_agents_router
from apps.activation.views import router as activation_router
from apps.agents.views.calls import router as calls_router
from apps.agents.views.desk_channels import router as desk_channels_router
from apps.agents.views.interventions import router as interventions_router
from apps.agents.views.presence import router as agents_router
from apps.agents.views.workspace import router as workspace_router
from apps.assistant.views.assistance import router as assistant_router
from apps.assistant.views.insights import router as assistant_insights_router
from apps.assistant.views.internal import router as internal_assistant_router
from apps.assistant.views.memories import router as assistant_memories_router
from apps.assistant.views.plans import router as assistant_plans_router
from apps.assistant.views.saved_answers import router as assistant_saved_router
from apps.assistant.views.screen_actions import router as assistant_screen_router
from apps.assistant.views.threads import router as assistant_threads_router
from apps.assistant.views.voice import router as assistant_voice_router
from apps.audit.views.events import router as audit_router
from apps.billing.views.catalog import router as billing_catalog_router
from apps.billing.views.credits import router as billing_credits_router
from apps.billing.views.paystack_callback import router as paystack_callback_router
from apps.billing.views.paystack_webhooks import router as paystack_webhooks_router
from apps.billing.views.subscriptions import router as billing_subscriptions_router
from apps.billing.views.webhooks import router as lago_webhooks_router
from apps.campaigns.views.campaigns import router as campaigns_router
from apps.common.exceptions import KoraError
from apps.common.mobile_config import router as mobile_config_router
from apps.common.overload import busy_response
from apps.connected_apps.views import router as connected_apps_router
from apps.connected_apps.views import token_router as connect_token_router
from apps.connections.views.crm import router as crm_router
from apps.contact_centres.views.centres import router as contact_centres_router
from apps.contact_centres.views.voice_channels import router as voice_channels_router
from apps.customers.views.customers import router as customers_router
from apps.developer.views.internal import router as internal_svix_router
from apps.developer.views.keys import router as developer_keys_router
from apps.developer.views.webhooks import router as developer_webhooks_router
from apps.identity.views.auth import router as identity_auth_router
from apps.identity.views.internal import router as internal_auth_router
from apps.identity.views.organisations import router as identity_org_router
from apps.integrations.views.internal import router as internal_tools_router
from apps.integrations.views.knowledge import router as integrations_knowledge_router
from apps.integrations.views.sources import router as integrations_router
from apps.integrations.views.support_cases import router as support_cases_router
from apps.interactions.views.analytics import router as analytics_router
from apps.interactions.views.interactions import router as interactions_router
from apps.interactions.views.internal import router as internal_interactions_router
from apps.interactions.views.postcall import router as internal_postcall_router
from apps.interactions.views.temporal import router as internal_temporal_router
from apps.leads.views import router as leads_router
from apps.messaging.views.channels import router as messaging_router
from apps.messaging.views.internal import router as internal_messaging_router
from apps.messaging.views.webhooks import router as messaging_webhooks_router
from apps.mobile.views import router as mobile_home_router
from apps.notifications.views.devices import router as push_devices_router
from apps.notifications.views.inbox import router as notifications_router
from apps.notifications.views.internal import router as internal_notifications_router
from apps.public_demo.views import router as public_demo_router
from apps.routing.views.internal import router as internal_routing_router
from apps.telephony.views.direct_calls import router as direct_calls_router
from apps.telephony.views.trunks import router as telephony_trunks_router
from apps.telephony.views.webhooks import router as telephony_router
from apps.telephony.views.whatsapp_webhooks import router as whatsapp_webhooks_router
from apps.tickets.views import help_desk_router, ticket_types_router, tickets_router
from apps.voice_agents.views.agents import router as voice_agents_router
from apps.voice_agents.views.internal import (
    discovery_router as voice_discovery_router,
)
from apps.voice_agents.views.internal import (
    router as voice_internal_router,
)
from apps.voice_agents.views.studio import suite_router as voice_suite_router
from apps.workflows.views import router as workflows_router
from apps.workflows.views.internal import router as internal_workflows_router
from apps.workforce.views.workforce import router as workforce_router

_API_DESCRIPTION = """\
Agentic CX control plane for Kora CX.

## Authentication
Send `Authorization: Bearer <token>`. Public API keys look like
`kora_live_<id>_<secret>` or `kora_test_<id>_<secret>`, carry explicit scopes
(for example `interactions:read`, `campaigns:run`, `callbacks:create`) and are
bound to one organisation.

## Rate limits
Each API key is limited to a fixed window (default 600 requests per 60 seconds).
When exceeded the API returns `429` with a `Retry-After` header (seconds).

## Webhooks
Outbound events are signed with the Standard Webhooks scheme (`webhook-id`,
`webhook-timestamp`, `webhook-signature`), so any Standard Webhooks library can
verify them. Manage endpoints in the Developer > Webhooks page.
"""

api = NinjaAPI(
    title="Kora CX API",
    version="1.0.0",
    description=_API_DESCRIPTION,
    # Customers read the published docs instead; this one lists internal routes.
    docs_url="/docs" if settings.API_DOCS_ENABLED else None,
    openapi_url="/openapi.json" if settings.API_DOCS_ENABLED else None,
)

_original_openapi_schema = api.get_openapi_schema


def _openapi_schema_with_bearer_auth(*args, **kwargs):
    """Publish the bearer scheme as ``bearerAuth`` (OpenAPI 3.1)."""

    schema = _original_openapi_schema(*args, **kwargs)
    schemes = schema.get("components", {}).get("securitySchemes", {})
    if "UniversalAuthBearer" in schemes:
        schemes["bearerAuth"] = schemes.pop("UniversalAuthBearer")

    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue

            security = operation.get("security")
            if security:
                operation["security"] = [
                    {"bearerAuth": v} if k == "UniversalAuthBearer" else {k: v}
                    for entry in security
                    for k, v in entry.items()
                ]

    return schema


api.get_openapi_schema = _openapi_schema_with_bearer_auth


logger = logging.getLogger(__name__)


@api.exception_handler(KoraError)
def _kora_error_handler(request, exc: KoraError):
    response = api.create_response(
        request,
        {"code": exc.code, "message": exc.message, "context": exc.context},
        status=exc.http_status,
    )

    retry_after = exc.context.get("retry_after")
    if retry_after is not None:
        response["Retry-After"] = str(retry_after)

    return response


@api.exception_handler(OperationalError)
def _database_error_handler(request, exc: OperationalError):
    """Every pooled connection stayed in use: busy, so worth trying again."""

    if isinstance(exc.__cause__, PoolTimeout):
        logger.warning("No database connection became free", exc_info=exc)
        return busy_response()
    raise exc


api.add_router("/auth", identity_auth_router, tags=["auth"])
api.add_router("/mobile", mobile_config_router, tags=["mobile"])
api.add_router("/notifications", push_devices_router, tags=["notifications"])
api.add_router("/internal/auth", internal_auth_router, tags=["internal-auth"])
api.add_router("/internal/voice", voice_discovery_router, tags=["voice-discovery"])
api.add_router("/internal/svix", internal_svix_router, tags=["svix-internal"])
api.add_router("/webhooks/telephony", telephony_router, tags=["telephony-webhooks"])
api.add_router(
    "/webhooks/whatsapp", whatsapp_webhooks_router, tags=["whatsapp-webhooks"]
)
api.add_router(
    "/webhooks/messaging", messaging_webhooks_router, tags=["messaging-webhooks"]
)
api.add_router("/webhooks/lago", lago_webhooks_router, tags=["lago-webhooks"])
api.add_router(
    "/webhooks/paystack", paystack_webhooks_router, tags=["paystack-webhooks"]
)
api.add_router("/billing", paystack_callback_router, tags=["billing-callback"])
api.add_router("", billing_catalog_router)
api.add_router("", leads_router)
api.add_router("/connect", connect_token_router)
api.add_router("", public_demo_router)


def _org(prefix: str, router, **kwargs) -> None:
    api.add_router("/{organisation_id}" + prefix, router, **kwargs)


_org("/organisations", identity_org_router, tags=["organisations"])
_org("/direct-calls", direct_calls_router, tags=["direct-calls"])
_org("/contact-centres", contact_centres_router, tags=["contact-centres"])
_org("/voice-channels", voice_channels_router, tags=["contact-centres"])
_org("/customers", customers_router, tags=["customers"])
_org("/workforce", workforce_router, tags=["workforce"])
_org("/agents", agents_router, tags=["agents"])
_org("/workspace", workspace_router, tags=["workspace"])
_org("", interventions_router, tags=["interventions"])
_org("", desk_channels_router, tags=["desk"])
_org("", calls_router, tags=["calls"])
_org("/internal/routing", internal_routing_router, tags=["routing-internal"])
_org("/interactions", interactions_router, tags=["interactions"])
_org("/analytics", analytics_router, tags=["analytics"])
_org(
    "/internal/interactions",
    internal_interactions_router,
    tags=["internal-interactions"],
)
_org("/internal/postcall", internal_postcall_router, tags=["postcall"])
_org("/internal/assistant", internal_assistant_router, tags=["assistant-internal"])
_org("/internal/temporal", internal_temporal_router, tags=["temporal-bridge"])
_org("/notifications", notifications_router, tags=["notifications"])
_org(
    "/internal/notifications",
    internal_notifications_router,
    tags=["notifications-internal"],
)
_org("/voice-agents", activation_agents_router, tags=["voice-agents"])
_org("/voice-agents", voice_agents_router, tags=["voice-agents"])
_org("", activation_router, tags=["activation"])
_org("/suite", voice_suite_router, tags=["voice-agents"])
_org("/internal/voice", voice_internal_router, tags=["voice-internal"])
_org("/campaigns", campaigns_router, tags=["campaigns"])
_org("/actions", actions_router, tags=["actions"])
_org("/action-definitions", action_definitions_router, tags=["action-definitions"])
_org("/support-cases", support_cases_router, tags=["support-cases"])
_org("/help-desk", help_desk_router, tags=["help-desk"])
_org("/ticket-types", ticket_types_router, tags=["ticket-types"])
_org("/crm", crm_router, tags=["crm"])
_org("/tickets", tickets_router, tags=["tickets"])
_org("/connected-apps", connected_apps_router, tags=["connected-apps"])
_org("/internal/actions", internal_actions_router, tags=["actions-internal"])
_org("/workflows", workflows_router, tags=["workflows"])
_org(
    "/internal/workflows",
    internal_workflows_router,
    tags=["workflows-internal"],
)
_org("/telephony", telephony_trunks_router, tags=["telephony"])
_org("/messaging", messaging_router, tags=["messaging"])
_org("/internal/messaging", internal_messaging_router, tags=["messaging-internal"])
_org("/integrations", integrations_router, tags=["integrations"])
_org("/integrations", integrations_knowledge_router, tags=["integrations"])
_org("/internal/tools", internal_tools_router, tags=["internal-tools"])
_org("/developers", developer_keys_router, tags=["developers"])
_org("/developers", developer_webhooks_router, tags=["developers"])
_org("/billing", billing_credits_router, tags=["billing"])
_org("/billing", billing_subscriptions_router, tags=["billing"])
_org("/audit", audit_router, tags=["audit"])
_org("/mobile", mobile_home_router, tags=["mobile"])
_org("/assistant/threads", assistant_threads_router, tags=["assistant"])
_org("/assistant/voice", assistant_voice_router, tags=["assistant"])
_org("/assistant/screen-actions", assistant_screen_router, tags=["assistant"])
_org("/assistant", assistant_router, tags=["assistant"])
_org("/assistant", assistant_plans_router, tags=["assistant"])
_org("/assistant", assistant_saved_router, tags=["assistant"])
_org("/assistant", assistant_insights_router, tags=["assistant"])
_org("/assistant", assistant_memories_router, tags=["assistant"])
