"""Twilio Elastic SIP Trunking REST client (Account SID + Auth Token)."""

from typing import Any

import httpx

from apps.common.db import release_db_connection
from apps.common.exceptions import ValidationError

TRUNKING_BASE = "https://trunking.twilio.com/v1"
API_BASE = "https://api.twilio.com/2010-04-01"


class TwilioTrunkingClient:
    def __init__(self, *, account_sid: str, auth_token: str) -> None:
        self.account_sid = account_sid.strip()
        self.auth_token = auth_token.strip()
        if not self.account_sid or not self.auth_token:
            raise ValidationError("Twilio Account SID and Auth Token are required.")

    @property
    def _auth(self) -> tuple[str, str]:
        return (self.account_sid, self.auth_token)

    async def list_incoming_numbers(self) -> list[dict[str, str]]:
        url = f"{API_BASE}/Accounts/{self.account_sid}/IncomingPhoneNumbers.json"
        data = await self._get(url)
        rows = data.get("incoming_phone_numbers") or []

        return [
            {
                "sid": str(row.get("sid") or ""),
                "e164": str(row.get("phone_number") or ""),
                "friendly_name": str(row.get("friendly_name") or ""),
            }
            for row in rows
            if row.get("phone_number")
        ]

    async def create_trunk(
        self, *, friendly_name: str, domain_name: str
    ) -> dict[str, Any]:
        return await self._post(
            f"{TRUNKING_BASE}/Trunks",
            data={
                "FriendlyName": friendly_name,
                "DomainName": domain_name,
            },
        )

    async def create_origination_url(
        self,
        *,
        trunk_sid: str,
        sip_url: str,
        friendly_name: str = "Kora SIP",
    ) -> dict[str, Any]:
        return await self._post(
            f"{TRUNKING_BASE}/Trunks/{trunk_sid}/OriginationUrls",
            data={
                "FriendlyName": friendly_name,
                "SipUrl": sip_url,
                "Weight": "1",
                "Priority": "1",
                "Enabled": "true",
            },
        )

    async def create_credential_list(self, *, friendly_name: str) -> dict[str, Any]:
        return await self._post(
            f"{API_BASE}/Accounts/{self.account_sid}/SIP/CredentialLists.json",
            data={"FriendlyName": friendly_name},
        )

    async def create_credential(
        self,
        *,
        credential_list_sid: str,
        username: str,
        password: str,
    ) -> dict[str, Any]:
        return await self._post(
            f"{API_BASE}/Accounts/{self.account_sid}/SIP/CredentialLists/"
            f"{credential_list_sid}/Credentials.json",
            data={"Username": username, "Password": password},
        )

    async def associate_credential_list(
        self, *, trunk_sid: str, credential_list_sid: str
    ) -> dict[str, Any]:
        return await self._post(
            f"{TRUNKING_BASE}/Trunks/{trunk_sid}/CredentialLists",
            data={"CredentialListSid": credential_list_sid},
        )

    async def associate_phone_number(
        self, *, trunk_sid: str, phone_number_sid: str
    ) -> dict[str, Any]:
        return await self._post(
            f"{TRUNKING_BASE}/Trunks/{trunk_sid}/PhoneNumbers",
            data={"PhoneNumberSid": phone_number_sid},
        )

    async def delete_trunk(self, *, trunk_sid: str) -> None:
        await self._delete(f"{TRUNKING_BASE}/Trunks/{trunk_sid}")

    async def delete_credential_list(self, *, credential_list_sid: str) -> None:
        await self._delete(
            f"{API_BASE}/Accounts/{self.account_sid}/SIP/CredentialLists/"
            f"{credential_list_sid}.json"
        )

    async def _delete(self, url: str) -> None:
        try:
            await release_db_connection()
            async with httpx.AsyncClient(auth=self._auth, timeout=30.0) as client:
                response = await client.delete(url)
        except httpx.HTTPError as exc:
            raise ValidationError(f"Twilio request failed: {exc}") from exc

        # Already gone counts as deleted.
        if response.status_code >= 400 and response.status_code != 404:
            raise ValidationError(
                f"Twilio rejected the request ({response.status_code})."
            )

    async def _get(self, url: str) -> dict[str, Any]:
        try:
            await release_db_connection()
            async with httpx.AsyncClient(auth=self._auth, timeout=30.0) as client:
                response = await client.get(url)
        except httpx.HTTPError as exc:
            raise ValidationError(f"Twilio request failed: {exc}") from exc

        return self._parse(response)

    async def _post(self, url: str, *, data: dict[str, str]) -> dict[str, Any]:
        try:
            await release_db_connection()
            async with httpx.AsyncClient(auth=self._auth, timeout=30.0) as client:
                response = await client.post(url, data=data)
        except httpx.HTTPError as exc:
            raise ValidationError(f"Twilio request failed: {exc}") from exc

        return self._parse(response)

    def _parse(self, response: httpx.Response) -> dict[str, Any]:
        if response.status_code >= 400:
            detail = response.text[:400]
            raise ValidationError(
                f"Twilio rejected the request ({response.status_code}): {detail}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ValidationError("Twilio returned a non-JSON response.") from exc

        if not isinstance(payload, dict):
            raise ValidationError("Twilio returned an unexpected payload.")

        return payload
