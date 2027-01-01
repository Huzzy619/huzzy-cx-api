"""Write tools on conversations (AK08): transfer, disposition, callbacks.

Supervisors and admins act on any conversation in the organisation. Agents
act only on their own current conversation: one they handled that hasn't
finished (01-scope.md §2). As with every write tool, the model's call only
proposes a plan step; the change runs after the user approves the plan.
"""

from datetime import datetime
from uuid import UUID

from django.http import Http404
from ninja.errors import HttpError
from pydantic import BaseModel, Field, field_validator

from apps.assistant.tools import effects
from apps.assistant.tools.domains.interactions import visible_interaction
from apps.assistant.tools.registry import register_write_tool
from apps.assistant.tools.spec import (
    Preview,
    Redaction,
    StepBlocked,
    ToolContext,
    WriteContract,
)
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.interactions.models import Interaction


async def _conversation(ctx: ToolContext, interaction_id: UUID) -> dict:
    """The conversation's names for previews, if the user may act on it."""

    try:
        interaction = await visible_interaction(ctx, interaction_id)
    except Http404, KoraError:
        raise StepBlocked("You can't act on that conversation.") from None

    if ctx.own and interaction.is_terminal:
        raise StepBlocked("That conversation has finished.")

    row = (
        await Interaction.objects.filter(pk=interaction.id)
        .values("channel", "disposition_code", "queue__name", "customer__display_name")
        .afirst()
    ) or {}

    return {
        "interaction": interaction,
        "customer": row.get("customer__display_name") or "the customer",
        "queue": row.get("queue__name") or "no queue",
        "channel": row.get("channel") or "",
        "disposition": row.get("disposition_code") or "",
    }


def _plain(error: Exception) -> str:
    message = getattr(error, "message", "") or str(error)
    return message or "That change isn't possible right now."


# transfer_interaction -----------------------------------------------------------------


class TransferArgs(BaseModel):
    interaction_id: UUID = Field(description="The conversation to transfer.")
    queue_id: UUID = Field(description="Where to: a queue id from resolve_queue.")
    handover_note: str = Field(
        default="",
        max_length=500,
        title="Handover note",
        description="What the next person should know.",
    )


async def _queue_name(ctx: ToolContext, queue_id: UUID) -> str:
    from apps.contact_centres.models import Queue

    name = (
        await Queue.objects.filter(
            organisation_id=ctx.organisation_id, pk=queue_id, is_active=True
        )
        .values_list("name", flat=True)
        .afirst()
    )
    if name is None:
        raise StepBlocked("That queue isn't available.")

    return name


async def transfer_preview(ctx: ToolContext, args: TransferArgs) -> Preview:
    found = await _conversation(ctx, args.interaction_id)
    if found["interaction"].is_terminal:
        raise StepBlocked("That conversation has finished.")

    destination = await _queue_name(ctx, args.queue_id)
    return Preview(
        description=f"Transfer {found['customer']}'s conversation to {destination}",
        before=found["queue"],
        after=destination,
    )


async def transfer_observe(ctx: ToolContext, args: TransferArgs, key: str):
    return await effects.recorded(ctx, key)


async def transfer_execute(ctx: ToolContext, args: TransferArgs, key: str) -> dict:
    from apps.interactions.services.reading.access import RequestTransferService

    await _conversation(ctx, args.interaction_id)

    try:
        result = await RequestTransferService(
            organisation_id=ctx.organisation_id,
            interaction_id=args.interaction_id,
            queue_id=args.queue_id,
            mode="warm" if args.handover_note.strip() else "cold",
            handover_note=args.handover_note,
            actor=ctx.principal,
        ).process()
    except (HttpError, KoraError, Http404) as error:
        raise StepBlocked(_plain(error)) from None

    return await effects.record(ctx, key, "transfer_interaction", result)


register_write_tool(
    name="transfer_interaction",
    domain="interactions_write",
    label="Transferring the conversation",
    description=(
        "Transfer a live conversation to another queue, with an optional "
        "handover note. Proposes a plan step; nothing moves until the user "
        "approves. Agents can transfer only their own current conversation."
    ),
    permission=Permission.INTERACTIONS_TRANSFER,
    own_permission=Permission.INTERACTIONS_TRANSFER,
    redaction=Redaction.RECORDS,
    args_model=TransferArgs,
    examples=(
        "Transfer this call to Billing",
        "Send this chat to the complaints queue with a note",
    ),
    mirrors="apps.interactions.views.interactions.post_transfer",
    write=WriteContract(
        dry_run=transfer_preview,
        execute=transfer_execute,
        observe=transfer_observe,
        editable_fields=("handover_note",),
    ),
)


# set_disposition ----------------------------------------------------------------------


class DispositionArgs(BaseModel):
    interaction_id: UUID = Field(description="The conversation.")
    code: str = Field(
        min_length=1,
        max_length=80,
        title="Disposition",
        description="The outcome code, e.g. resolved, callback_needed.",
    )


async def disposition_preview(ctx: ToolContext, args: DispositionArgs) -> Preview:
    found = await _conversation(ctx, args.interaction_id)
    return Preview(
        description=f"Set {found['customer']}'s conversation outcome to {args.code}",
        before=found["disposition"] or "none",
        after=args.code,
    )


async def disposition_observe(ctx: ToolContext, args: DispositionArgs, key: str):
    return await effects.recorded(ctx, key)


async def disposition_execute(
    ctx: ToolContext, args: DispositionArgs, key: str
) -> dict:
    from apps.interactions.services.reading.access import SubmitDispositionService

    found = await _conversation(ctx, args.interaction_id)

    await SubmitDispositionService(
        interaction_id=args.interaction_id,
        code=args.code,
        notes="Set via Ask Kora",
        actor=ctx.principal,
    ).process()

    result = {
        "interaction_id": str(args.interaction_id),
        "before": found["disposition"],
        "after": args.code,
    }

    return await effects.record(ctx, key, "set_disposition", result)


def disposition_inverse(args: DispositionArgs, result: dict):
    if not result.get("before"):
        return None  # there was no outcome to put back
    return {
        "tool": "set_disposition",
        "args": {"interaction_id": str(args.interaction_id), "code": result["before"]},
    }


register_write_tool(
    name="set_disposition",
    domain="interactions_write",
    label="Setting the outcome",
    description=(
        "Set a conversation's outcome (disposition) code. Proposes a plan step. "
        "Agents can set it only on their own conversations."
    ),
    permission=Permission.INTERACTIONS_DISPOSITION,
    own_permission=Permission.INTERACTIONS_DISPOSITION,
    redaction=Redaction.RECORDS,
    args_model=DispositionArgs,
    examples=("Mark this call as resolved", "Set the outcome to callback needed"),
    mirrors="apps.interactions.views.interactions.post_disposition",
    write=WriteContract(
        dry_run=disposition_preview,
        execute=disposition_execute,
        observe=disposition_observe,
        editable_fields=("code",),
        inverse=disposition_inverse,
    ),
)


# create_callback / cancel_callback ----------------------------------------------------


class CallbackArgs(BaseModel):
    interaction_id: UUID = Field(
        description="The conversation whose customer to call back."
    )
    preferred_at: datetime | None = Field(
        default=None,
        title="When",
        description="When to call, as an ISO time with the UTC offset. Empty: soon.",
    )
    reason: str = Field(
        default="",
        max_length=200,
        title="Reason",
        description="Why we're calling back.",
    )

    @field_validator("preferred_at")
    @classmethod
    def has_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("preferred_at needs a UTC offset, e.g. 15:00+01:00.")
        return value


async def callback_preview(ctx: ToolContext, args: CallbackArgs) -> Preview:
    found = await _conversation(ctx, args.interaction_id)

    when = (
        f"at {effects.local_time(ctx, args.preferred_at)}"
        if args.preferred_at
        else "as soon as possible"
    )
    return Preview(
        description=f"Call {found['customer']} back {when}",
        after=args.reason,
    )


async def callback_observe(ctx: ToolContext, args: CallbackArgs, key: str):
    return await effects.recorded(ctx, key)


async def callback_execute(ctx: ToolContext, args: CallbackArgs, key: str) -> dict:
    from apps.campaigns.schemas import CallbackCreate
    from apps.campaigns.services.board import CreateCallbackService

    await _conversation(ctx, args.interaction_id)

    try:
        callback = await CreateCallbackService(
            organisation_id=ctx.organisation_id,
            payload=CallbackCreate(
                interaction_id=args.interaction_id,
                callback_reason=args.reason,
                preferred_at=args.preferred_at,
            ),
            actor=ctx.principal,
        ).process()
    except (HttpError, KoraError, Http404) as error:
        raise StepBlocked(_plain(error)) from None

    result = {"callback_id": str(callback.id), "status": callback.status}
    return await effects.record(ctx, key, "create_callback", result)


def callback_inverse(args: CallbackArgs, result: dict):
    return {"tool": "cancel_callback", "args": {"callback_id": result["callback_id"]}}


register_write_tool(
    name="create_callback",
    domain="interactions_write",
    label="Booking a callback",
    description=(
        "Book a callback to the customer of a conversation, now or at a time. "
        "Proposes a plan step. Agents can book only for their own conversations."
    ),
    permission=Permission.CALLBACKS_CREATE,
    own_permission=Permission.CALLBACKS_CREATE,
    also_requires=(Permission.INTERACTIONS_READ,),
    redaction=Redaction.RECORDS,
    args_model=CallbackArgs,
    examples=(
        "Call this customer back at 4pm",
        "Book a callback for tomorrow morning about the refund",
    ),
    mirrors="apps.campaigns.views.campaigns.create_callback",
    write=WriteContract(
        dry_run=callback_preview,
        execute=callback_execute,
        observe=callback_observe,
        editable_fields=("preferred_at", "reason"),
        inverse=callback_inverse,
    ),
)


class CancelCallbackArgs(BaseModel):
    callback_id: UUID = Field(description="The callback to cancel.")


async def _callback(ctx: ToolContext, callback_id: UUID):
    from apps.campaigns.repositories import callback_request_repository

    callback = await callback_request_repository.in_organisation(
        organisation_id=ctx.organisation_id, callback_id=callback_id
    )
    if callback is None:
        raise StepBlocked("That callback isn't there any more.")

    booked_by = getattr(callback, "requested_by_id", None)
    if ctx.own and str(booked_by) != str(ctx.user_id):
        raise StepBlocked("You can cancel only callbacks you booked.")

    return callback


async def cancel_callback_preview(
    ctx: ToolContext, args: CancelCallbackArgs
) -> Preview:
    callback = await _callback(ctx, args.callback_id)
    return Preview(
        description="Cancel the callback",
        before=callback.status,
        after="cancelled",
    )


async def cancel_callback_observe(ctx: ToolContext, args: CancelCallbackArgs, key):
    return await effects.recorded(ctx, key)


async def cancel_callback_execute(
    ctx: ToolContext, args: CancelCallbackArgs, key: str
) -> dict:
    from apps.campaigns.services.board import CancelCallbackService

    await _callback(ctx, args.callback_id)

    try:
        callback = await CancelCallbackService(
            organisation_id=ctx.organisation_id,
            callback_id=args.callback_id,
            reason="Cancelled via Ask Kora",
            actor=ctx.principal,
        ).process()
    except (HttpError, KoraError, Http404) as error:
        raise StepBlocked(_plain(error)) from None

    result = {"callback_id": str(callback.id), "status": callback.status}
    return await effects.record(ctx, key, "cancel_callback", result)


register_write_tool(
    name="cancel_callback",
    domain="interactions_write",
    label="Cancelling a callback",
    description=(
        "Cancel a booked callback. Proposes a plan step. Agents can cancel "
        "only callbacks they booked."
    ),
    permission=Permission.CALLBACKS_CREATE,
    own_permission=Permission.CALLBACKS_CREATE,
    args_model=CancelCallbackArgs,
    examples=("Cancel that callback", "Don't call the customer back after all"),
    mirrors="apps.campaigns.views.campaigns.cancel_callback",
    write=WriteContract(
        dry_run=cancel_callback_preview,
        execute=cancel_callback_execute,
        observe=cancel_callback_observe,
    ),
)
