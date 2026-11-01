"""Service-account token route."""

from __future__ import annotations

from ninja import Router

from apps.identity.schemas import WorkerTokenInput, WorkerTokenOut
from apps.identity.services.worker import MintWorkerTokenService

router = Router(tags=["internal-auth"])


@router.post("/token", auth=None, response=WorkerTokenOut)
async def mint_worker_token(request, payload: WorkerTokenInput):
    data = await MintWorkerTokenService(
        client_id=payload.client_id,
        client_secret=payload.client_secret,
    ).process()
    return WorkerTokenOut(**data)
