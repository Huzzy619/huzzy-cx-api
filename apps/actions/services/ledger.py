"""One ledger post per attempt index. Reconcile reads; it does not post again."""

import logging

import httpx
from django.conf import settings

from apps.actions.models import ActionRequest, ExecutionAttempt
from apps.common.db import atomic_core, release_db_connection
from apps.common.exceptions import NotFoundError
from apps.common.outbox import OutboxEvent, write_outbox_event
from apps.common.redaction import redact

logger = logging.getLogger(__name__)

_TERMINAL = {
    ExecutionAttempt.Outcome.SUCCEEDED,
    ExecutionAttempt.Outcome.FAILED,
    ExecutionAttempt.Outcome.UNKNOWN,
}


def _requests():
    return ActionRequest.objects.select_related(
        "definition", "interaction", "interaction__customer", "organisation"
    )


async def load_request(*, request_id, organisation_id) -> ActionRequest:
    row = await (
        _requests().filter(pk=request_id, organisation_id=organisation_id).afirst()
    )
    if row is None:
        raise NotFoundError("Action request not found.")

    return row


def _locked_request(*, request_id, organisation_id) -> ActionRequest:
    row = (
        _requests()
        .select_for_update(of=("self",))
        .filter(pk=request_id, organisation_id=organisation_id)
        .first()
    )
    if row is None:
        raise NotFoundError("Action request not found.")

    return row


async def validate_request(*, request_id, organisation_id) -> dict:
    """Check the caller's identity and return the approval rules.

    The rules come from the snapshot taken at submission, so changing a policy does
    not change requests already waiting.
    """

    request = await load_request(request_id=request_id, organisation_id=organisation_id)
    definition = request.definition
    # Ask Kora plan steps have no conversation, so no customer to verify.
    verified = request.interaction is None or request.interaction.customer_verified
    if definition.requires_verified_customer and not verified:
        await reject_request(
            request_id=request.id,
            organisation_id=organisation_id,
            reason="idv",
        )
        return {"ok": False}

    roles = list((request.policy_snapshot or {}).get("roles") or [])
    return {
        "ok": True,
        "roles": roles,
        "sla_hours": int((request.policy_snapshot or {}).get("sla_hours") or 24),
    }


@atomic_core
def open_approvals(*, request_id, organisation_id) -> dict:
    request = _locked_request(request_id=request_id, organisation_id=organisation_id)
    exists = OutboxEvent.objects.filter(
        aggregate_id=request.id,
        event_type="high_risk_action.pending_approval",
    ).exists()
    if not exists:
        write_outbox_event(
            organisation=request.organisation,
            aggregate_type="action_request",
            aggregate_id=request.id,
            event_type="high_risk_action.pending_approval",
            payload={
                "request_id": str(request.id),
                "amount": str(request.amount),
                "roles": list((request.policy_snapshot or {}).get("roles") or []),
            },
            correlation_id=request.correlation_id,
        )

    return {"ok": True}


async def execute_action(*, request_id, organisation_id) -> dict:
    request, stored = await _begin_execution(
        request_id=request_id, organisation_id=organisation_id
    )
    if stored is not None:
        return stored

    key = _attempt_key(request)
    outcome, http_status = await _post(request, key)

    return await _record_attempt(
        request_id=request.id, key=key, outcome=outcome, http_status=http_status
    )


def _attempt_key(request: ActionRequest) -> str:
    return f"{request.id}:1"


@atomic_core
def _begin_execution(
    *, request_id, organisation_id
) -> tuple[ActionRequest, dict | None]:
    request = _locked_request(request_id=request_id, organisation_id=organisation_id)
    if request.status == ActionRequest.Status.REJECTED:
        return request, {"outcome": "rejected"}

    existing = request.attempts.filter(index=1).first()
    if existing is not None and existing.outcome in _TERMINAL:
        return request, _stored(existing)

    request.status = ActionRequest.Status.EXECUTING
    request.save(update_fields=["status", "updated_at"])

    return request, None


@atomic_core
def _record_attempt(*, request_id, key: str, outcome: str, http_status) -> dict:
    request = ActionRequest.objects.select_for_update().get(pk=request_id)
    attempt = ExecutionAttempt.objects.create(
        request=request,
        index=1,
        idempotency_key=key,
        http_status=http_status,
        outcome=outcome,
        summary={"http_status": http_status} if http_status else {},
    )

    request.status = _request_status(outcome)
    request.save(update_fields=["status", "updated_at"])

    from apps.actions.services.events import emit_terminal

    emit_terminal(request)

    if outcome == ExecutionAttempt.Outcome.UNKNOWN:
        logger.error("high risk unknown request=%s key=%s", request.id, key)

    return _stored(attempt)


async def reconcile_action(*, request_id, organisation_id) -> dict:
    request = await load_request(request_id=request_id, organisation_id=organisation_id)
    attempt = await request.attempts.filter(index=1).afirst()
    if attempt is None:
        return {"outcome": request.status}
    if attempt.outcome != ExecutionAttempt.Outcome.UNKNOWN:
        return _stored(attempt)

    result, outcome = await _read(attempt.idempotency_key)
    return await _record_reconcile(
        attempt_id=attempt.id, result=result, outcome=outcome
    )


@atomic_core
def _record_reconcile(*, attempt_id, result: str, outcome: str) -> dict:
    attempt = (
        ExecutionAttempt.objects.select_for_update()
        .select_related("request")
        .get(pk=attempt_id)
    )
    if attempt.outcome != ExecutionAttempt.Outcome.UNKNOWN:
        return _stored(attempt)

    attempt.reconcile_result = result
    attempt.outcome = outcome
    attempt.save(update_fields=["reconcile_result", "outcome", "updated_at"])
    request = attempt.request
    request.status = _request_status(outcome)
    request.save(update_fields=["status", "updated_at"])

    from apps.actions.services.events import emit_terminal

    emit_terminal(request)

    return _stored(attempt)


@atomic_core
def reject_request(*, request_id, organisation_id, reason: str = "signal") -> dict:
    request = _locked_request(request_id=request_id, organisation_id=organisation_id)
    if request.status != ActionRequest.Status.REJECTED:
        request.status = ActionRequest.Status.REJECTED
        request.save(update_fields=["status", "updated_at"])

        from apps.actions.services.events import emit_terminal

        emit_terminal(request)

    if reason == "sla":
        logger.error("approval wait exceeded request=%s", request.id)

    return {"ok": True, "status": request.status}


async def _post(request: ActionRequest, key: str) -> tuple[str, int | None]:
    url = str(getattr(settings, "HRA_LEDGER_BASE_URL", "") or "")
    if not url:
        logger.error("HRA_LEDGER_BASE_URL is not set; request=%s not sent", request.id)
        return ExecutionAttempt.Outcome.FAILED, None

    try:
        await release_db_connection()
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                url,
                json={
                    "request_id": str(request.id),
                    "amount": str(request.amount),
                    "currency": request.currency,
                    "payload": redact(request.payload),
                },
                headers={"X-Idempotency-Key": key},
            )
    except httpx.HTTPError:
        return ExecutionAttempt.Outcome.UNKNOWN, None

    if response.status_code >= 500:
        return ExecutionAttempt.Outcome.UNKNOWN, response.status_code
    if response.status_code >= 400:
        return ExecutionAttempt.Outcome.FAILED, response.status_code

    return ExecutionAttempt.Outcome.SUCCEEDED, response.status_code


async def _read(key: str) -> tuple[str, str]:
    """Ask the outside ledger what became of an attempt, by its idempotency key.

    Only the words ``COMMITTED`` and ``ABSENT`` settle it. A timeout, an error
    status or an unreadable answer stays ``UNKNOWN``, because treating "no answer"
    as "not done" could pay someone twice.
    """

    url = str(getattr(settings, "HRA_RECONCILE_URL", "") or "")
    if not url:
        logger.error("HRA_RECONCILE_URL is not set; the outcome stays unknown")
        return "UNKNOWN", ExecutionAttempt.Outcome.UNKNOWN

    try:
        await release_db_connection()
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(
                url,
                params={"idempotency_key": key},
                headers={"X-Idempotency-Key": key},
            )
    except httpx.HTTPError:
        return "UNKNOWN", ExecutionAttempt.Outcome.UNKNOWN

    if response.status_code >= 400:
        return "UNKNOWN", ExecutionAttempt.Outcome.UNKNOWN

    try:
        word = str(response.json().get("status") or "")
    except ValueError:
        word = ""

    if word == "COMMITTED":
        return word, ExecutionAttempt.Outcome.SUCCEEDED
    if word == "ABSENT":
        return word, ExecutionAttempt.Outcome.FAILED

    return word or "UNKNOWN", ExecutionAttempt.Outcome.UNKNOWN


def _request_status(outcome: str) -> str:
    if outcome == ExecutionAttempt.Outcome.SUCCEEDED:
        return ActionRequest.Status.SUCCEEDED
    if outcome == ExecutionAttempt.Outcome.FAILED:
        return ActionRequest.Status.FAILED

    return ActionRequest.Status.UNKNOWN


def _stored(attempt: ExecutionAttempt) -> dict:
    return {
        "outcome": attempt.outcome,
        "idempotency_key": attempt.idempotency_key,
        "reconcile_result": attempt.reconcile_result,
    }
