"""Connected apps: the settings page, the /connect page, and the token endpoint
our MCP server calls."""

from uuid import UUID

from django.http import HttpResponse
from ninja import Form, Router

from apps.common.security import UniversalAuthBearer
from apps.connected_apps.schemas import (
    ConnectedAppsIn,
    ConnectedAppsOut,
    SignInApprovedOut,
    SignInCheckOut,
    SignInRequestIn,
)
from apps.connected_apps.services import tokens
from apps.connected_apps.services.connecting import (
    ApproveSignInService,
    CheckSignInService,
    SignInRequest,
)
from apps.connected_apps.services.managing import (
    DisconnectAppService,
    ListConnectedAppsService,
    SwitchConnectedAppsService,
)
from apps.connected_apps.utils import is_our_server, oauth_error, tokens_response

router = Router(tags=["connected-apps"], auth=UniversalAuthBearer(allow_api_keys=False))
token_router = Router(tags=["connected-apps"], auth=None)


@router.get("", response=ConnectedAppsOut)
async def list_connected_apps(request):
    """The AI apps connected to this account, and whether connecting is allowed.

    Used by: web Profile and Settings > Connected apps.
    """

    return await ListConnectedAppsService(principal=request.auth).process()


@router.patch("", response=ConnectedAppsOut)
async def switch_connected_apps(request, payload: ConnectedAppsIn):
    """Allow or stop connected apps for the whole organisation.

    Used by: web Settings > Connected apps.
    """

    await SwitchConnectedAppsService(
        principal=request.auth, enabled=payload.enabled
    ).process()
    return await ListConnectedAppsService(principal=request.auth).process()


@router.delete("/{app_id}", response={204: None})
async def disconnect_app(request, app_id: UUID):
    """Disconnect one app and stop its access.

    Used by: web Profile and Settings > Connected apps.
    """

    await DisconnectAppService(principal=request.auth, app_id=app_id).process()
    return 204, None


@router.post("/connect/check", response=SignInCheckOut)
async def check_sign_in(request, payload: SignInRequestIn):
    """Check an app's sign-in request before showing the person what it wants.

    Used by: web Connect an app (/connect), when it opens.
    """

    return await CheckSignInService(
        principal=request.auth, request=SignInRequest(**payload.dict())
    ).process()


@router.post("/connect/approve", response=SignInApprovedOut)
async def approve_sign_in(request, payload: SignInRequestIn):
    """Approve an app's sign-in and return the address to send the browser back to.

    Used by: web Connect an app (/connect), Approve.
    """

    redirect_to = await ApproveSignInService(
        principal=request.auth, request=SignInRequest(**payload.dict())
    ).process()
    return {"redirect_to": redirect_to}


@token_router.post("/token", include_in_schema=False)
async def exchange_token(
    request,
    grant_type: Form[str] = "",
    code: Form[str] = "",
    redirect_uri: Form[str] = "",
    code_verifier: Form[str] = "",
    refresh_token: Form[str] = "",
):
    """OAuth token step for connected apps: swaps a sign-in code or refresh token for
    access. Only our own MCP server may call it.

    Used by: the MCP server, after someone approves an app at /connect.
    """

    if not is_our_server(request):
        return oauth_error("invalid_client", 401)

    if grant_type == "authorization_code":
        issued = await tokens.redeem_code(
            code=code, redirect_uri=redirect_uri, verifier=code_verifier
        )
    elif grant_type == "refresh_token":
        issued = await tokens.rotate_refresh_token(token=refresh_token)
    else:
        return oauth_error("unsupported_grant_type")

    return tokens_response(issued) if issued else oauth_error("invalid_grant")


@token_router.post("/revoke", include_in_schema=False)
async def revoke_token(request, token: Form[str] = ""):
    """OAuth revoke step: stop a connected app's token working.

    Only our own MCP server may call it.

    Used by: the MCP server, when an app disconnects itself.
    """

    if not is_our_server(request):
        return oauth_error("invalid_client", 401)

    await tokens.revoke_by_token(token)
    return HttpResponse(status=200)
