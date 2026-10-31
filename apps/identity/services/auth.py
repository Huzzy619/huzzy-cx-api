"""Auth application services (BaseService wrappers over procedural flows)."""

from __future__ import annotations

from typing import Any

from asgiref.sync import sync_to_async

from apps.common.base_service import BaseService
from apps.identity import services as identity_services


class LoginService(BaseService):
    def __init__(self, request, *, email: str, password: str):
        self.request = request
        self.email = email
        self.password = password

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(identity_services.login_with_password)(
            self.request, email=self.email, password=self.password
        )


class VerifyMfaService(BaseService):
    def __init__(self, request, *, temp_token: str, totp_code: str):
        self.request = request
        self.temp_token = temp_token
        self.totp_code = totp_code

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(identity_services.verify_mfa)(
            self.request, temp_token=self.temp_token, totp_code=self.totp_code
        )


class RefreshSessionService(BaseService):
    def __init__(self, request, *, refresh_token: str):
        self.request = request
        self.refresh_token = refresh_token

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        return await sync_to_async(identity_services.refresh_session)(
            self.request, refresh_token=self.refresh_token
        )


class LogoutService(BaseService):
    def __init__(self, request, *, user_id: str | None):
        self.request = request
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any) -> None:
        await sync_to_async(identity_services.logout_user)(
            self.request, user_id=self.user_id
        )
