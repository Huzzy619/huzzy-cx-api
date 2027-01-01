"""Voice agent config lifecycle and session initialisation."""

from django.conf import settings
from django.utils import timezone

from apps.audit.models import record_audit_event
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.outbox import write_outbox_event
from apps.common.phone import normalise_phone
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import ChannelConnection, Queue
from apps.customers.services.memory import LOOK_UP_TOOL, remembers
from apps.interactions.models import Interaction
from apps.telephony.services.ingress.events import (
    get_or_create_interaction,
    resolve_active_voice_connection,
)
from apps.voice_agents.models import (
    VoiceAgent,
    VoiceAgentVersion,
    VoiceSession,
)
from apps.voice_agents.schemas import VERIFICATION_REQUIRED_TOOLS, VoiceAgentConfig
from apps.voice_agents.services.sessions.identity_methods import (
    VERIFY_TOOL,
    never_asks,
)

# ---------------------------------------------------------------------------
# Configuration lifecycle
# ---------------------------------------------------------------------------


async def create_voice_agent(*, organisation, contact_centre, name: str) -> VoiceAgent:
    assert_same_organisation(
        organisation=organisation,
        objects=[("contact_centre", contact_centre)],
    )
    return await VoiceAgent.objects.acreate(
        organisation=organisation,
        contact_centre=contact_centre,
        name=name,
    )


def _parse_config(config: dict) -> VoiceAgentConfig:
    try:
        from apps.voice_agents.config_normalize import normalize_voice_agent_config

        normalized = normalize_voice_agent_config(config)
        parsed = VoiceAgentConfig.model_validate(normalized)
        parsed.validate_tools()
    except ValueError as exc:
        raise ValidationError(f"Invalid voice agent config: {exc}") from exc

    return parsed


def _require_publishable_config(config: dict) -> None:
    """Registered endpoints, live models and a language they accept.

    Checked at publish only, so a running agent never fails on this.
    """

    from apps.voice_agents.config_normalize import normalize_voice_agent_config

    try:
        normalize_voice_agent_config(
            config,
            known_custom_endpoint_ids=set(settings.VOICE_CUSTOM_ENDPOINT_IDS),
            check_compatibility=True,
        )
    except ValueError as exc:
        raise ValidationError(f"Invalid voice agent config: {exc}") from exc


@atomic_core
def create_voice_agent_version(
    *, voice_agent: VoiceAgent, config: dict
) -> VoiceAgentVersion:
    from apps.voice_agents.config_normalize import normalize_voice_agent_config

    try:
        normalized = normalize_voice_agent_config(config)
    except ValueError as exc:
        raise ValidationError(f"Invalid voice agent config: {exc}") from exc

    agent = VoiceAgent.objects.select_for_update().get(pk=voice_agent.pk)
    next_version = (
        agent.versions.order_by("-version").values_list("version", flat=True).first()
        or 0
    ) + 1

    return VoiceAgentVersion.objects.create(
        voice_agent=agent,
        version=next_version,
        config=normalized,
        status=VoiceAgentVersion.Status.DRAFT,
    )


def validate_voice_agent_version(version: VoiceAgentVersion) -> VoiceAgentConfig:
    return _parse_config(version.config)


@atomic_core
def publish_voice_agent_version(
    *, version: VoiceAgentVersion, actor=None
) -> VoiceAgentVersion:
    locked = VoiceAgentVersion.objects.select_for_update().get(pk=version.pk)
    agent = VoiceAgent.objects.select_for_update().get(pk=locked.voice_agent_id)

    if locked.status == VoiceAgentVersion.Status.PUBLISHED:
        # Publishing is idempotent; do not create a second active version.
        return locked

    _parse_config(locked.config)
    _require_publishable_config(locked.config)

    locked.status = VoiceAgentVersion.Status.PUBLISHED
    locked.published_at = timezone.now()

    if actor is not None:
        locked.published_by_id = getattr(actor, "user_id", None) or getattr(
            actor, "id", None
        )

    locked.save(update_fields=["status", "published_at", "published_by", "updated_at"])

    agent.active_version_id = locked.id
    agent.status = VoiceAgent.Status.ACTIVE
    agent.save(update_fields=["active_version", "status", "updated_at"])

    write_outbox_event(
        organisation=agent.organisation,
        aggregate_type="voice_agent",
        aggregate_id=agent.id,
        event_type="voice_agent.published",
        payload={"version": locked.version},
    )

    return locked


@atomic_core
def archive_voice_agent(*, voice_agent: VoiceAgent) -> VoiceAgent:
    agent = VoiceAgent.objects.select_for_update().get(pk=voice_agent.pk)
    agent.status = VoiceAgent.Status.ARCHIVED
    agent.save(update_fields=["status", "updated_at"])

    return agent


def get_active_voice_agent(*, organisation, contact_centre) -> VoiceAgent | None:
    return (
        VoiceAgent.objects.select_related("active_version")
        .filter(
            organisation=organisation,
            contact_centre=contact_centre,
            status=VoiceAgent.Status.ACTIVE,
            active_version__isnull=False,
        )
        .first()
    )


# ---------------------------------------------------------------------------
# Session lifecycle
# ---------------------------------------------------------------------------


def _resolve_version_for_session(
    *,
    connection,
    voice_agent_version_id: str | None = None,
    voice_agent_id: str | None = None,
) -> VoiceAgentVersion:
    """Pick a draft or published version for initialize.

    Production SIP paths omit version ids and use the centre's active agent.
    Simulation / preview paths pass an explicit version (often draft).
    """

    if voice_agent_version_id:
        version = (
            VoiceAgentVersion.objects.select_related("voice_agent")
            .filter(
                id=voice_agent_version_id,
                voice_agent__organisation_id=connection.organisation_id,
            )
            .first()
        )
        if version is None:
            raise NotFoundError("Voice agent version not found.")
        if voice_agent_id and str(version.voice_agent_id) != str(voice_agent_id):
            raise ValidationError("Version does not belong to this voice agent.")

        return version

    agent = None

    if voice_agent_id:
        agent = (
            VoiceAgent.objects.select_related("active_version")
            .filter(
                id=voice_agent_id,
                organisation_id=connection.organisation_id,
            )
            .first()
        )
        if agent is None:
            raise NotFoundError("Voice agent not found.")
        if agent.active_version is not None:
            return agent.active_version

        draft = (
            agent.versions.exclude(status=VoiceAgentVersion.Status.ARCHIVED)
            .order_by("-version")
            .first()
        )
        if draft is None:
            raise ValidationError("Voice agent has no version to run.")

        return draft

    agent = get_active_voice_agent(
        organisation=connection.organisation,
        contact_centre=connection.contact_centre,
    )
    if agent is None or agent.active_version is None:
        raise ValidationError("No active voice agent for this contact centre.")

    return agent.active_version


# What the worker sends for a `lk agent simulate` job, which has no call.
CLI_SIMULATION_CONNECTION = "cli-simulation"


def _cli_simulation_connection(voice_agent_id: str):
    from apps.voice_agents.services.sessions.simulation import (
        _simulation_channel_connection,
    )

    agent = VoiceAgent.objects.filter(pk=voice_agent_id).first()
    return _simulation_channel_connection(voice_agent=agent) if agent else None


def _find_connection(
    *,
    provider_connection_id: str,
    connection_id,
    simulation: bool,
    voice_agent_id: str | None,
) -> ChannelConnection:
    if connection_id is not None:
        connection = (
            ChannelConnection.objects.select_related("organisation", "contact_centre")
            .filter(pk=connection_id, status=ChannelConnection.Status.ACTIVE)
            .first()
        )
    else:
        connection = resolve_active_voice_connection(
            provider_connection_id=provider_connection_id
        )

    if (
        connection is None
        and simulation
        and voice_agent_id
        and provider_connection_id == CLI_SIMULATION_CONNECTION
    ):
        connection = _cli_simulation_connection(voice_agent_id)

    if connection is None:
        raise NotFoundError(
            "No active voice connection for this provider account.",
            provider_connection_id=provider_connection_id,
        )

    return connection


def _simulation_call_details(version: VoiceAgentVersion, caller_number: str) -> dict:
    # A simulation may stand in for a real caller so verification can match
    # their customer record; a real call's number comes from SIP.
    return {
        "metadata": {
            "simulation": True,
            "voice_agent_id": str(version.voice_agent_id),
            "voice_agent_version_id": str(version.id),
        },
        "from_number": normalise_phone(caller_number) or "simulation",
        "to_number": "simulation",
    }


def _open_interaction(
    *,
    connection: ChannelConnection,
    version: VoiceAgentVersion,
    provider_call_id: str,
    simulation: bool,
    caller_number: str,
) -> Interaction:
    details = _simulation_call_details(version, caller_number) if simulation else {}
    interaction, _ = get_or_create_interaction(
        connection=connection,
        provider_call_id=provider_call_id,
        is_simulation=simulation,
        **details,
    )
    if simulation and not interaction.is_simulation:
        interaction.is_simulation = True
        meta = dict(interaction.metadata or {})
        meta["simulation"] = True
        interaction.metadata = meta
        interaction.save(update_fields=["is_simulation", "metadata", "updated_at"])

    return interaction


def _assign_simulation_queue(
    *, interaction: Interaction, contact_centre_id, default_queue_id
) -> None:
    """Give a test call the agent's queue, or else the centre's oldest one."""

    if interaction.queue_id is not None:
        return

    active = Queue.objects.filter(contact_centre_id=contact_centre_id, is_active=True)
    queue = None

    if default_queue_id is not None:
        queue = active.filter(id=default_queue_id).first()
    if queue is None:
        queue = active.order_by("created_at").first()

    if queue is not None:
        interaction.queue_id = queue.id
        interaction.save(update_fields=["queue", "updated_at"])


def _reattach_live_session(
    *,
    interaction: Interaction,
    version: VoiceAgentVersion,
    room_name: str,
    language: str,
) -> VoiceSession | None:
    """The unfinished session for this call, brought up to date, if there is one.

    An in-flight call keeps its original agent version. An ingress stub has no
    version until this worker attaches one.
    """

    session = (
        VoiceSession.objects.select_for_update(of=("self",))
        .select_related("organisation", "interaction", "voice_agent_version")
        .filter(interaction=interaction)
        .exclude(status__in=[VoiceSession.Status.ENDED, VoiceSession.Status.FAILED])
        .first()
    )
    if session is None:
        return None

    update_fields: list[str] = []

    if room_name and session.room_name != room_name:
        session.room_name = room_name
        update_fields.append("room_name")

    if session.voice_agent_version_id is None:
        session.voice_agent_version = version
        session.language = language
        update_fields.extend(["voice_agent_version", "language"])

    if update_fields:
        update_fields.append("updated_at")
        session.save(update_fields=update_fields)

    return session


def _create_session(
    *,
    connection: ChannelConnection,
    interaction: Interaction,
    version: VoiceAgentVersion,
    room_name: str,
    language: str,
    needs_verification: bool,
    simulation: bool,
) -> VoiceSession:
    session = VoiceSession.objects.create(
        organisation=connection.organisation,
        interaction=interaction,
        voice_agent_version=version,
        status=VoiceSession.Status.INITIALIZING,
        engine_provider="livekit",
        room_name=room_name,
        language=language,
        authentication_status=(
            VoiceSession.AuthenticationStatus.PENDING
            if needs_verification
            else VoiceSession.AuthenticationStatus.NOT_REQUIRED
        ),
        started_at=timezone.now(),
    )

    # Real calls get started_at from the telephony "call started" event. A
    # simulation has none, so it starts when its voice session does.
    if simulation and interaction.started_at is None:
        interaction.started_at = session.started_at
        interaction.save(update_fields=["started_at", "updated_at"])

    record_audit_event(
        organisation=connection.organisation,
        actor_type="system",
        action="voice_session.initialized",
        resource_type="voice_session",
        resource_id=str(session.id),
        metadata={
            "voice_agent_version_id": str(version.id),
            "simulation": simulation,
        },
    )

    return session


@atomic_core
def initialize_voice_session(
    *,
    provider_connection_id: str,
    provider_call_id: str,
    room_name: str,
    language: str | None = None,
    voice_agent_version_id: str | None = None,
    voice_agent_id: str | None = None,
    simulation: bool = False,
    connection_id=None,
    caller_number: str = "",
) -> VoiceSession:
    """Create or reconcile the session for a provider call.

    Tenant context is resolved server-side from the provider connection; the
    caller cannot select an organisation.
    """

    connection = _find_connection(
        provider_connection_id=provider_connection_id,
        connection_id=connection_id,
        simulation=simulation,
        voice_agent_id=voice_agent_id,
    )

    version = _resolve_version_for_session(
        connection=connection,
        voice_agent_version_id=voice_agent_version_id,
        voice_agent_id=voice_agent_id,
    )

    parsed = _parse_config(version.config)

    interaction = _open_interaction(
        connection=connection,
        version=version,
        provider_call_id=provider_call_id,
        simulation=simulation,
        caller_number=caller_number,
    )

    if simulation:
        _assign_simulation_queue(
            interaction=interaction,
            contact_centre_id=connection.contact_centre_id,
            default_queue_id=parsed.default_queue_id,
        )

    session_language = language or parsed.language
    existing = _reattach_live_session(
        interaction=interaction,
        version=version,
        room_name=room_name,
        language=session_language,
    )
    if existing is not None:
        return existing

    return _create_session(
        connection=connection,
        interaction=interaction,
        version=version,
        room_name=room_name,
        language=session_language,
        needs_verification=bool(set(parsed.tools) & VERIFICATION_REQUIRED_TOOLS),
        simulation=simulation,
    )


def allowed_tools_for_session(session: VoiceSession) -> list[str]:
    """Names of the tools this call may use.

    The move to a specialist is added only when the agent has specialists.
    """

    version = session.voice_agent_version
    config = (version.config if version is not None else None) or {}
    names = list(config.get("tools") or [])
    for name in config.get("integration_tools") or []:
        if name not in names:
            names.append(name)

    # Sub-agent transfer is available when sub_agents are configured.
    if config.get("sub_agents") and "transfer_to_subagent" not in names:
        names.append("transfer_to_subagent")

    return with_identity_choice(names, session=session, config=config)


def with_identity_choice(
    names: list[str], *, session: VoiceSession, config: dict
) -> list[str]:
    """Offer the check only when the business has one, and what it unlocks."""

    can_check = VERIFY_TOOL in names and not never_asks(session.identity_method)
    if VERIFY_TOOL in names and not can_check:
        names = [name for name in names if name != VERIFY_TOOL]
    # Hidden until the customer is known (VERIFICATION_REQUIRED_TOOLS).
    if (can_check or session.knows_customer()) and remembers(config):
        names = [*names, LOOK_UP_TOOL]

    return names
