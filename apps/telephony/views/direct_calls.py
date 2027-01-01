"""Direct calls: a person calls a customer or contact themselves."""

from uuid import UUID

from ninja import Router

from apps.common.security import UniversalAuthBearer
from apps.telephony.schemas import (
    ActiveDirectCallOut,
    DirectCallOptionsOut,
    DirectCallOut,
    DirectCallStart,
    DirectCallWrapUp,
)
from apps.telephony.services.direct_calls.calls import (
    ActiveDirectCallService,
    CallOptionsService,
    EndDirectCallService,
    GetDirectCallService,
    StartDirectCallService,
    WrapUpDirectCallService,
)
from apps.telephony.utils import direct_caller

router = Router(tags=["direct-calls"], auth=UniversalAuthBearer(allow_api_keys=False))


@router.get("/options", response=DirectCallOptionsOut)
async def get_options(
    request, customer_id: UUID | None = None, contact_id: UUID | None = None
):
    """Which numbers this person can call from and call, for one customer or campaign
    contact.

    Used by: web customer page and campaign page, Call dialog.
    """

    return await CallOptionsService(
        caller=direct_caller(request), customer_id=customer_id, contact_id=contact_id
    ).process()


@router.get("/active", response=ActiveDirectCallOut)
async def get_active(request):
    """The call this person already has open, so it survives a page reload.

    Used by: web call dock on every /app page.
    """

    return await ActiveDirectCallService(caller=direct_caller(request)).process()


@router.post("", response={201: DirectCallOut})
async def start_call(request, payload: DirectCallStart):
    """Start a call a person makes themselves, without an AI agent.

    Used by: web customer page and campaign page, Call dialog.
    """

    call = await StartDirectCallService(
        caller=direct_caller(request), **payload.dict()
    ).process()
    return 201, call


@router.get("/{call_id}", response=DirectCallOut)
async def get_call(request, call_id: UUID):
    """The current state of a direct call.

    Used by: web call dock on every /app page.
    """

    return await GetDirectCallService(
        caller=direct_caller(request), call_id=call_id
    ).process()


@router.post("/{call_id}/end", response=DirectCallOut)
async def end_call(request, call_id: UUID):
    """Hang up a direct call.

    Used by: web call dock on every /app page.
    """

    return await EndDirectCallService(
        caller=direct_caller(request), call_id=call_id
    ).process()


@router.post("/{call_id}/wrap-up", response=DirectCallOut)
async def wrap_up_call(request, call_id: UUID, payload: DirectCallWrapUp):
    """Save the outcome and notes after a direct call.

    Used by: web call dock, after hanging up.
    """

    return await WrapUpDirectCallService(
        caller=direct_caller(request),
        call_id=call_id,
        code=payload.code,
        notes=payload.notes,
    ).process()
