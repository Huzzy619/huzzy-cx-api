"""Submit a request and the outbox event in one transaction. No Temporal client here."""

from decimal import Decimal

from jsonschema import Draft202012Validator

from apps.actions.models import ActionRequest, HighRiskActionDefinition
from apps.actions.services.policy import snapshot_for
from apps.common.db import atomic_core
from apps.common.exceptions import (
    IdvRequiredError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from apps.common.outbox import write_outbox_event
from apps.interactions.models import Interaction


@atomic_core
def submit_action(
    *,
    organisation_id,
    interaction_id,
    code: str,
    amount: Decimal,
    payload: dict | None,
    user_id,
    initiated_by: str,
    is_service: bool,
    workflow_run_id=None,
) -> ActionRequest:
    """Record a high-risk action so people can approve it. Nothing is run here.

    The approval rules are copied onto the request, and later policy changes do not
    touch it. The event that starts the approval is written in the same
    transaction, so a request can never be saved without being asked about.
    """

    payload = payload or {}
    interaction = Interaction.objects.filter(
        pk=interaction_id,
        organisation_id=organisation_id,
    ).first()
    if interaction is None:
        raise NotFoundError("Interaction not found.")

    definition = HighRiskActionDefinition.objects.filter(
        organisation_id=organisation_id,
        code=code,
        is_active=True,
    ).first()
    if definition is None:
        raise NotFoundError("Action definition not found.")

    initiator_user_id, kind = _initiator(
        definition=definition,
        user_id=user_id,
        initiated_by=initiated_by,
        is_service=is_service,
    )

    if definition.requires_verified_customer and not interaction.customer_verified:
        raise IdvRequiredError("Identity verification is required.")
    if amount > definition.maximum_amount:
        raise ValidationError("Amount is above the definition maximum.")

    _validate(definition.input_schema or {"type": "object"}, payload)

    request = ActionRequest.objects.create(
        organisation_id=organisation_id,
        interaction=interaction,
        definition=definition,
        amount=amount,
        currency=definition.currency,
        payload=payload,
        initiator_user_id=initiator_user_id,
        initiated_by=kind,
        status=ActionRequest.Status.PENDING_APPROVAL,
        policy_snapshot=snapshot_for(definition, amount),
        correlation_id=interaction.correlation_id,
        workflow_run_id=workflow_run_id,
    )

    write_outbox_event(
        organisation=interaction.organisation,
        aggregate_type="action_request",
        aggregate_id=request.id,
        event_type="high_risk_action.submitted",
        payload={
            "request_id": str(request.id),
            "code": definition.code,
            "amount": str(amount),
        },
        correlation_id=interaction.correlation_id,
    )

    return request


def _initiator(*, definition, user_id, initiated_by: str, is_service: bool):
    if initiated_by == ActionRequest.Initiator.AI_AGENT and is_service:
        if not definition.allow_ai_initiation:
            raise PermissionDeniedError("AI initiation is not allowed.")
        return None, ActionRequest.Initiator.AI_AGENT

    if user_id is None:
        raise PermissionDeniedError("A user is required to submit this action.")

    return user_id, ActionRequest.Initiator.USER


def _validate(schema: dict, payload: dict) -> None:
    validator = Draft202012Validator(schema)
    if not validator.is_valid(payload):
        raise ValidationError("Payload does not match the action schema.")
