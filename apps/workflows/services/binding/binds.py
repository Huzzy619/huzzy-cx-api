"""Optional workflow binds for DID / messaging / campaign (dual mode)."""

from uuid import UUID

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.workflows.models import WorkflowDefinition

_CHANNEL_EVENTS = {
    "voice": frozenset({"inbound.voice", "campaign.dial"}),
    "digital": frozenset({"inbound.message"}),
}


def _load_definition(
    *,
    organisation_id,
    definition_id: UUID | None,
    expected_channel: str | None = None,
):
    """The workflow to bind, after checking it is published and fits the channel.

    The trigger is checked as well as the workflow's channel setting.
    """

    if definition_id is None:
        return None

    row = (
        WorkflowDefinition.objects.filter(
            pk=definition_id, organisation_id=organisation_id
        )
        .select_related("active_version")
        .first()
    )
    if row is None:
        raise NotFoundError("Workflow not found.")
    if not row.active_version_id:
        raise ValidationError("Publish the workflow before binding it.")

    scope = (row.channel_scope or "any").strip() or "any"
    if expected_channel and scope not in {"any", expected_channel}:
        raise ValidationError(
            f"Workflow channel_scope is '{scope}', but this bind expects '{expected_channel}'."  # noqa
        )

    if expected_channel and row.active_version_id:
        from apps.workflows.models import WorkflowTriggerBinding

        trigger = WorkflowTriggerBinding.objects.filter(definition=row).first()
        allowed = _CHANNEL_EVENTS.get(expected_channel) or frozenset()
        event = (trigger.event_type if trigger else "") or ""
        if (
            event in {"inbound.voice", "inbound.message", "campaign.dial"}
            and event not in allowed
        ):
            raise ValidationError(
                f"Trigger '{event}' does not match {expected_channel} binds."
            )

    return row


@atomic_core
def patch_inbound_did(
    *,
    organisation_id,
    did_id: UUID,
    voice_agent_version_id: UUID | None = None,
    workflow_definition_id: UUID | None = None,
    clear_workflow: bool = False,
):
    from apps.telephony.models import InboundDid
    from apps.voice_agents.models import VoiceAgentVersion

    did = (
        InboundDid.objects.select_for_update()
        .filter(pk=did_id, organisation_id=organisation_id)
        .first()
    )
    if did is None:
        raise NotFoundError("DID not found.")

    fields = ["updated_at"]

    if clear_workflow:
        did.workflow_definition_id = None
        fields.append("workflow_definition")
    elif workflow_definition_id is not None:
        definition = _load_definition(
            organisation_id=organisation_id,
            definition_id=workflow_definition_id,
            expected_channel="voice",
        )
        if definition is None:
            raise NotFoundError("Workflow not found.")

        did.workflow_definition_id = definition.id
        fields.append("workflow_definition")

    if voice_agent_version_id is not None:
        version = VoiceAgentVersion.objects.filter(
            pk=voice_agent_version_id,
            voice_agent__organisation_id=organisation_id,
        ).first()
        if version is None:
            raise NotFoundError("Voice agent version not found.")

        did.voice_agent_version_id = version.id
        fields.append("voice_agent_version")

    did.save(update_fields=fields)
    return did


@atomic_core
def patch_messaging_channel(
    *,
    organisation_id,
    channel_id: UUID,
    workflow_definition_id: UUID | None = None,
    clear_workflow: bool = False,
    voice_agent_id: UUID | None = None,
    clear_agent: bool = False,
):
    """Choose what answers a channel: a workflow or an agent.

    Choosing an agent takes the workflow off, because a workflow would win.
    """

    from apps.messaging.models import MessagingChannel

    channel = (
        MessagingChannel.objects.select_for_update()
        .filter(pk=channel_id, organisation_id=organisation_id)
        .first()
    )
    if channel is None:
        raise NotFoundError("Messaging channel not found.")

    if clear_agent:
        channel.voice_agent_id = None
    elif voice_agent_id is not None:
        channel.voice_agent_id = _live_agent(organisation_id, voice_agent_id).pk
        channel.workflow_definition_id = None

    if clear_workflow:
        channel.workflow_definition_id = None
    elif workflow_definition_id is not None:
        definition = _load_definition(
            organisation_id=organisation_id,
            definition_id=workflow_definition_id,
            expected_channel="digital",
        )
        if definition is None:
            raise NotFoundError("Workflow not found.")

        channel.workflow_definition_id = definition.id

    channel.save(update_fields=["workflow_definition", "voice_agent", "updated_at"])
    return channel


def _live_agent(organisation_id, voice_agent_id: UUID):
    from apps.voice_agents.models import VoiceAgent

    agent = VoiceAgent.objects.filter(
        pk=voice_agent_id, organisation_id=organisation_id
    ).first()
    if agent is None:
        raise NotFoundError("Agent not found.")
    if agent.active_version_id is None or agent.status != VoiceAgent.Status.ACTIVE:
        raise ValidationError("Publish the agent before it can answer messages.")

    return agent


@atomic_core
def patch_campaign_workflow(
    *,
    organisation_id,
    campaign_id: UUID,
    workflow_definition_id: UUID | None = None,
    clear_workflow: bool = False,
):
    from apps.campaigns.models import OutboundCampaign

    campaign = (
        OutboundCampaign.objects.select_for_update()
        .filter(pk=campaign_id, organisation_id=organisation_id)
        .first()
    )
    if campaign is None:
        raise NotFoundError("Campaign not found.")

    if clear_workflow:
        campaign.workflow_definition_id = None
    elif workflow_definition_id is not None:
        definition = _load_definition(
            organisation_id=organisation_id,
            definition_id=workflow_definition_id,
            expected_channel="voice",
        )
        if definition is None:
            raise NotFoundError("Workflow not found.")

        campaign.workflow_definition_id = definition.id
    else:
        return campaign

    campaign.save(update_fields=["workflow_definition", "updated_at"])
    return campaign
