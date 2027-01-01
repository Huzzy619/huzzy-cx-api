"""Service-account token route."""

from ninja import Router

from apps.identity.schemas import WorkerTokenInput, WorkerTokenOut
from apps.identity.services.worker import MintWorkerTokenService

router = Router(tags=["internal-auth"])


@router.post("/token", auth=None, response=WorkerTokenOut)
async def mint_worker_token(request, payload: WorkerTokenInput):
    """Exchange a worker's client id and secret for a short-lived service token.

    Used by: the voice worker and Temporal worker, before any other internal call.
    """

    data = await MintWorkerTokenService(
        client_id=payload.client_id,
        client_secret=payload.client_secret,
    ).process()
    return WorkerTokenOut(**data)
