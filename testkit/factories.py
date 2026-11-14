"""Factory Boy factories for Kora CX domain models."""

from __future__ import annotations

import factory
from django.contrib.auth import get_user_model

from apps.agents.models import AgentQueueMembership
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
from apps.voice_agents.models import (
    VoiceAgent,
    VoiceAgentVersion,
    VoiceSession,
)
from apps.workforce.models import AgentProfile, Team
from testkit.async_factory import AsyncFactory

DEFAULT_VOICE_CONFIG = {
    "greeting": "Hello, thanks for calling Kora CX. How can I help?",
    "language": "en-NG",
    "model": "test-model",
    "temperature": 0.0,
    "tools": [
        "search_approved_knowledge",
        "verify_caller_identity",
        "get_transaction_status",
        "request_human_handoff",
    ],
    "max_call_seconds": 600,
}

User = get_user_model()


class OrganisationFactory(AsyncFactory):
    class Meta:
        model = Organisation

    name = factory.Sequence(lambda n: f"Organisation {n}")
    slug = factory.Sequence(lambda n: f"organisation-{n}")


class UserFactory(AsyncFactory):
    class Meta:
        model = User
        django_get_or_create = ("email",)

    email = factory.Sequence(lambda n: f"user-{n}@example.com")
    full_name = factory.Sequence(lambda n: f"User {n}")

    @classmethod
    async def _create(cls, model_class, *args, **kwargs):
        password = kwargs.pop("password", "password123")
        return await model_class.objects.acreate_user(password=password, **kwargs)


class MembershipFactory(AsyncFactory):
    """Factory for OrganisationMembership (historical name kept for tests)."""

    class Meta:
        model = OrganisationMembership

    organisation = factory.SubFactory(OrganisationFactory)
    user = factory.SubFactory(UserFactory)
    role = OrganisationMembership.Role.AGENT
    status = OrganisationMembership.Status.ACTIVE


class ContactCentreFactory(AsyncFactory):
    class Meta:
        model = ContactCentre

    organisation = factory.SubFactory(OrganisationFactory)
    name = factory.Sequence(lambda n: f"Contact Centre {n}")


class TeamFactory(AsyncFactory):
    class Meta:
        model = Team

    organisation = factory.SubFactory(OrganisationFactory)
    name = factory.Sequence(lambda n: f"Team {n}")


class QueueFactory(AsyncFactory):
    class Meta:
        model = Queue

    organisation = factory.SubFactory(OrganisationFactory)
    contact_centre = factory.SubFactory(
        ContactCentreFactory, organisation=factory.SelfAttribute("..organisation")
    )
    name = factory.Sequence(lambda n: f"Queue {n}")


class ChannelConnectionFactory(AsyncFactory):
    class Meta:
        model = ChannelConnection

    organisation = factory.SubFactory(OrganisationFactory)
    contact_centre = factory.SubFactory(
        ContactCentreFactory, organisation=factory.SelfAttribute("..organisation")
    )
    channel = ChannelConnection.Channel.VOICE
    provider = "mock"
    provider_account_id = factory.Sequence(lambda n: f"account-{n}")
    inbound_number = factory.Sequence(lambda n: f"+234800000{n:04d}")
    credential_reference = "secret://kora/telephony/mock"
    status = ChannelConnection.Status.ACTIVE


class AgentProfileFactory(AsyncFactory):
    class Meta:
        model = AgentProfile

    organisation = factory.SubFactory(OrganisationFactory)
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
    class Meta:
        model = AgentQueueMembership

    organisation = factory.SubFactory(OrganisationFactory)
    agent = factory.SubFactory(
        AgentProfileFactory, organisation=factory.SelfAttribute("..organisation")
    )
    queue = factory.SubFactory(
        QueueFactory, organisation=factory.SelfAttribute("..organisation")
    )


class CustomerFactory(AsyncFactory):
    class Meta:
        model = Customer

    organisation = factory.SubFactory(OrganisationFactory)
    display_name = factory.Sequence(lambda n: f"Customer {n}")


class CustomerIdentifierFactory(AsyncFactory):
    class Meta:
        model = CustomerIdentifier

    organisation = factory.SubFactory(OrganisationFactory)
    customer = factory.SubFactory(
        CustomerFactory, organisation=factory.SelfAttribute("..organisation")
    )
    identifier_type = CustomerIdentifier.Type.PHONE
    normalized_value = factory.Sequence(lambda n: f"+23490000{n:04d}")


class VoiceAgentFactory(AsyncFactory):
    class Meta:
        model = VoiceAgent

    organisation = factory.SubFactory(OrganisationFactory)
    contact_centre = factory.SubFactory(
        ContactCentreFactory, organisation=factory.SelfAttribute("..organisation")
    )
    name = factory.Sequence(lambda n: f"Voice Agent {n}")
    status = VoiceAgent.Status.DRAFT


class VoiceAgentVersionFactory(AsyncFactory):
    class Meta:
        model = VoiceAgentVersion

    voice_agent = factory.SubFactory(VoiceAgentFactory)
    version = factory.Sequence(lambda n: n + 1)
    status = VoiceAgentVersion.Status.DRAFT
    config = factory.LazyFunction(lambda: dict(DEFAULT_VOICE_CONFIG))


class SupportCaseFactory(AsyncFactory):
    class Meta:
        model = SupportCase

    organisation = factory.SubFactory(OrganisationFactory)
    customer = factory.SubFactory(
        CustomerFactory, organisation=factory.SelfAttribute("..organisation")
    )
    reference = factory.Sequence(lambda n: f"CASE-{n:05d}")
    subject = "Test case"


class InteractionFactory(AsyncFactory):
    class Meta:
        model = Interaction

    organisation = factory.SubFactory(OrganisationFactory)
    contact_centre = factory.SubFactory(
        ContactCentreFactory, organisation=factory.SelfAttribute("..organisation")
    )
    channel_connection = factory.SubFactory(
        ChannelConnectionFactory,
        organisation=factory.SelfAttribute("..organisation"),
        contact_centre=factory.SelfAttribute("..contact_centre"),
    )
    channel = Interaction.Channel.VOICE
    direction = Interaction.Direction.INBOUND
    provider_call_id = factory.Sequence(lambda n: f"call-{n}")
    status = Interaction.Status.CREATED


class VoiceSessionFactory(AsyncFactory):
    class Meta:
        model = VoiceSession

    organisation = factory.SubFactory(OrganisationFactory)
    interaction = factory.SubFactory(
        InteractionFactory, organisation=factory.SelfAttribute("..organisation")
    )
    voice_agent_version = factory.SubFactory(VoiceAgentVersionFactory)
    status = VoiceSession.Status.INITIALIZING
    engine_provider = "livekit"
    room_name = factory.Sequence(lambda n: f"room-{n}")
    language = "en-NG"


class OutboundCampaignFactory(AsyncFactory):
    class Meta:
        model = OutboundCampaign

    organisation = factory.SubFactory(OrganisationFactory)
    contact_centre = factory.SubFactory(
        ContactCentreFactory, organisation=factory.SelfAttribute("..organisation")
    )
    channel_connection = factory.SubFactory(
        ChannelConnectionFactory,
        organisation=factory.SelfAttribute("..organisation"),
        contact_centre=factory.SelfAttribute("..contact_centre"),
    )
    name = factory.Sequence(lambda n: f"Campaign {n}")
    status = OutboundCampaign.Status.DRAFT


class CampaignAudienceFactory(AsyncFactory):
    class Meta:
        model = CampaignAudience

    organisation = factory.SubFactory(OrganisationFactory)
    campaign = factory.SubFactory(
        OutboundCampaignFactory,
        organisation=factory.SelfAttribute("..organisation"),
    )
    name = factory.Sequence(lambda n: f"Audience {n}")
    status = CampaignAudience.Status.READY


class CampaignContactFactory(AsyncFactory):
    class Meta:
        model = CampaignContact

    organisation = factory.SubFactory(OrganisationFactory)
    campaign = factory.SubFactory(
        OutboundCampaignFactory,
        organisation=factory.SelfAttribute("..organisation"),
    )
    audience = factory.SubFactory(
        CampaignAudienceFactory,
        organisation=factory.SelfAttribute("..organisation"),
        campaign=factory.SelfAttribute("..campaign"),
    )
    phone_number = factory.Sequence(lambda n: f"+234701000{n:04d}")
    status = CampaignContact.Status.PENDING


class ContactPreferenceFactory(AsyncFactory):
    class Meta:
        model = ContactPreference

    organisation = factory.SubFactory(OrganisationFactory)
    phone_number = factory.Sequence(lambda n: f"+234702000{n:04d}")
    allow_calls = True


class SuppressionEntryFactory(AsyncFactory):
    class Meta:
        model = SuppressionEntry

    organisation = factory.SubFactory(OrganisationFactory)
    phone_number = factory.Sequence(lambda n: f"+234703000{n:04d}")
    reason = "legal"
    is_active = True


class CallbackRequestFactory(AsyncFactory):
    class Meta:
        model = CallbackRequest

    organisation = factory.SubFactory(OrganisationFactory)
    contact_centre = factory.SubFactory(
        ContactCentreFactory, organisation=factory.SelfAttribute("..organisation")
    )
    channel_connection = factory.SubFactory(
        ChannelConnectionFactory,
        organisation=factory.SelfAttribute("..organisation"),
        contact_centre=factory.SelfAttribute("..contact_centre"),
    )
    phone_number = factory.Sequence(lambda n: f"+234704000{n:04d}")
    status = CallbackRequest.Status.REQUESTED


class DialAttemptFactory(AsyncFactory):
    class Meta:
        model = DialAttempt

    organisation = factory.SubFactory(OrganisationFactory)
    provider_call_id = factory.Sequence(lambda n: f"dial-{n}")
    status = DialAttempt.Status.REQUESTED
