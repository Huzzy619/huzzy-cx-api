"""Factory Boy factories for Kora CX domain models."""

from django.contrib.auth import get_user_model
from factory.declarations import LazyFunction, SelfAttribute, Sequence, SubFactory

from apps.agents.models import AgentQueueMembership
from apps.billing.models import BillingCustomerLink
from apps.campaigns.models import (
    CallbackRequest,
    CampaignAudience,
    CampaignContact,
    ContactPreference,
    DialAttempt,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.contact_centres.models import ChannelConnection, ContactCentre, Queue
from apps.customers.models import Customer, CustomerIdentifier
from apps.identity.models import OrganisationMembership
from apps.integrations.models import SupportCase
from apps.interactions.models import Interaction
from apps.organisations.models import Organisation
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion, VoiceSession
from apps.workforce.models import AgentProfile, Team
from testkit.async_factory import AsyncFactory

DEFAULT_VOICE_CONFIG = {
    "greeting": "Hello, thanks for calling Kora CX. How can I help?",
    "language": "en",
    "locale": "en-NG",
    "model": "test-model",
    "temperature": 0.0,
    "system_prompt": (
        "You are a helpful contact-centre voice assistant for Kora CX.\n\n"
        "# Goal\n\n"
        "Help callers resolve their requests efficiently and correctly. "
        "Escalate to a human when asked."
    ),
    "tools": [
        "search_approved_knowledge",
        "verify_caller_identity",
        "get_support_case",
        "request_human_handoff",
    ],
    "max_call_seconds": 600,
}

User = get_user_model()


class OrganisationFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = Organisation

    name = Sequence(lambda n: f"Organisation {n}")
    slug = Sequence(lambda n: f"organisation-{n}")


class BillingCustomerLinkFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = BillingCustomerLink

    organisation = SubFactory(OrganisationFactory)
    external_customer_id = Sequence(lambda n: f"customer-{n}")
    external_subscription_id = Sequence(lambda n: f"subscription-{n}")
    plan_code = "kora_business_monthly"


class UserFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = User
        django_get_or_create = ("email",)

    email = Sequence(lambda n: f"user-{n}@example.com")
    full_name = Sequence(lambda n: f"User {n}")

    @classmethod
    async def _create(cls, model_class, *args, **kwargs):
        password = kwargs.pop("password", "password123")
        return await model_class.objects.acreate_user(password=password, **kwargs)


class MembershipFactory(AsyncFactory):
    """Factory for OrganisationMembership (historical name kept for tests)."""

    class Meta:  # type: ignore[misc]
        model = OrganisationMembership

    organisation = SubFactory(OrganisationFactory)
    user = SubFactory(UserFactory)
    role = OrganisationMembership.Role.AGENT
    status = OrganisationMembership.Status.ACTIVE


class ContactCentreFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = ContactCentre

    organisation = SubFactory(OrganisationFactory)
    name = Sequence(lambda n: f"Contact Centre {n}")


class TeamFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = Team

    organisation = SubFactory(OrganisationFactory)
    name = Sequence(lambda n: f"Team {n}")


class QueueFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = Queue

    organisation = SubFactory(OrganisationFactory)
    contact_centre = SubFactory(
        ContactCentreFactory, organisation=SelfAttribute("..organisation")
    )
    name = Sequence(lambda n: f"Queue {n}")


class ChannelConnectionFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = ChannelConnection

    organisation = SubFactory(OrganisationFactory)
    contact_centre = SubFactory(
        ContactCentreFactory, organisation=SelfAttribute("..organisation")
    )
    channel = ChannelConnection.Channel.VOICE
    provider = "livekit"
    provider_account_id = Sequence(lambda n: f"account-{n}")
    inbound_number = Sequence(lambda n: f"+234800000{n:04d}")
    credential_reference = "secret://kora/telephony/mock"
    status = ChannelConnection.Status.ACTIVE


class AgentProfileFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = AgentProfile

    organisation = SubFactory(OrganisationFactory)
    status = AgentProfile.Status.ACTIVE

    @classmethod
    async def _create(cls, model_class, *args, **kwargs):
        organisation = kwargs.get("organisation")
        if organisation is None:
            organisation = await OrganisationFactory.create()
            kwargs["organisation"] = organisation

        user = kwargs.pop("user", None)
        membership = kwargs.pop("membership", None)
        if membership is None:
            membership = await MembershipFactory.create(
                organisation=organisation,
                user=user or await UserFactory.create(),
                role=OrganisationMembership.Role.AGENT,
            )

        kwargs["membership"] = membership
        return await super()._create(model_class, *args, **kwargs)


class AgentQueueMembershipFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = AgentQueueMembership

    organisation = SubFactory(OrganisationFactory)
    agent = SubFactory(
        AgentProfileFactory, organisation=SelfAttribute("..organisation")
    )
    queue = SubFactory(QueueFactory, organisation=SelfAttribute("..organisation"))


class CustomerFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = Customer

    organisation = SubFactory(OrganisationFactory)
    display_name = Sequence(lambda n: f"Customer {n}")


class CustomerIdentifierFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = CustomerIdentifier

    organisation = SubFactory(OrganisationFactory)
    customer = SubFactory(CustomerFactory, organisation=SelfAttribute("..organisation"))
    identifier_type = CustomerIdentifier.Type.PHONE
    normalized_value = Sequence(lambda n: f"+23490000{n:04d}")


class VoiceAgentFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = VoiceAgent

    organisation = SubFactory(OrganisationFactory)
    contact_centre = SubFactory(
        ContactCentreFactory, organisation=SelfAttribute("..organisation")
    )
    name = Sequence(lambda n: f"Voice Agent {n}")
    status = VoiceAgent.Status.DRAFT


class VoiceAgentVersionFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = VoiceAgentVersion

    voice_agent = SubFactory(VoiceAgentFactory)
    version = Sequence(lambda n: n + 1)
    status = VoiceAgentVersion.Status.DRAFT
    config = LazyFunction(lambda: dict(DEFAULT_VOICE_CONFIG))


class SupportCaseFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = SupportCase

    organisation = SubFactory(OrganisationFactory)
    customer = SubFactory(CustomerFactory, organisation=SelfAttribute("..organisation"))
    reference = Sequence(lambda n: f"CASE-{n:05d}")
    subject = "Test case"


class InteractionFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = Interaction

    organisation = SubFactory(OrganisationFactory)
    contact_centre = SubFactory(
        ContactCentreFactory, organisation=SelfAttribute("..organisation")
    )
    channel_connection = SubFactory(
        ChannelConnectionFactory,
        organisation=SelfAttribute("..organisation"),
        contact_centre=SelfAttribute("..contact_centre"),
    )
    channel = Interaction.Channel.VOICE
    direction = Interaction.Direction.INBOUND
    provider_call_id = Sequence(lambda n: f"call-{n}")
    status = Interaction.Status.CREATED


class VoiceSessionFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = VoiceSession

    organisation = SubFactory(OrganisationFactory)
    interaction = SubFactory(
        InteractionFactory, organisation=SelfAttribute("..organisation")
    )
    voice_agent_version = SubFactory(VoiceAgentVersionFactory)
    status = VoiceSession.Status.INITIALIZING
    engine_provider = "livekit"
    room_name = Sequence(lambda n: f"room-{n}")
    language = "en-NG"


class OutboundCampaignFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = OutboundCampaign

    organisation = SubFactory(OrganisationFactory)
    contact_centre = SubFactory(
        ContactCentreFactory, organisation=SelfAttribute("..organisation")
    )
    channel_connection = SubFactory(
        ChannelConnectionFactory,
        organisation=SelfAttribute("..organisation"),
        contact_centre=SelfAttribute("..contact_centre"),
    )
    name = Sequence(lambda n: f"Campaign {n}")
    status = OutboundCampaign.Status.DRAFT


class CampaignAudienceFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = CampaignAudience

    organisation = SubFactory(OrganisationFactory)
    campaign = SubFactory(
        OutboundCampaignFactory,
        organisation=SelfAttribute("..organisation"),
    )
    name = Sequence(lambda n: f"Audience {n}")
    status = CampaignAudience.Status.READY


class CampaignContactFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = CampaignContact

    organisation = SubFactory(OrganisationFactory)
    campaign = SubFactory(
        OutboundCampaignFactory,
        organisation=SelfAttribute("..organisation"),
    )
    audience = SubFactory(
        CampaignAudienceFactory,
        organisation=SelfAttribute("..organisation"),
        campaign=SelfAttribute("..campaign"),
    )
    phone_number = Sequence(lambda n: f"+234701000{n:04d}")
    status = CampaignContact.Status.PENDING


class ContactPreferenceFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = ContactPreference

    organisation = SubFactory(OrganisationFactory)
    phone_number = Sequence(lambda n: f"+234702000{n:04d}")
    allow_calls = True


class SuppressionEntryFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = SuppressionEntry

    organisation = SubFactory(OrganisationFactory)
    phone_number = Sequence(lambda n: f"+234703000{n:04d}")
    reason = "legal"
    is_active = True


class CallbackRequestFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = CallbackRequest

    organisation = SubFactory(OrganisationFactory)
    contact_centre = SubFactory(
        ContactCentreFactory, organisation=SelfAttribute("..organisation")
    )
    channel_connection = SubFactory(
        ChannelConnectionFactory,
        organisation=SelfAttribute("..organisation"),
        contact_centre=SelfAttribute("..contact_centre"),
    )
    phone_number = Sequence(lambda n: f"+234704000{n:04d}")
    status = CallbackRequest.Status.REQUESTED


class DialAttemptFactory(AsyncFactory):
    class Meta:  # type: ignore[misc]
        model = DialAttempt

    organisation = SubFactory(OrganisationFactory)
    provider_call_id = Sequence(lambda n: f"dial-{n}")
    status = DialAttempt.Status.REQUESTED
