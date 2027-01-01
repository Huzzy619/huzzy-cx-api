"""Zoho CRM. People are contacts and leads; conversations are calls and notes."""

import math
import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlparse

from django.conf import settings
from django.utils import timezone

from apps.common.outside import (
    RefusedError,
    SignInRefusedError,
    UnavailableError,
    UnclearError,
    ask,
    check_sign_in_and_limits,
    json_of,
)
from apps.connections.providers.base import Conversation, PeoplePage, Person, SignIn

_SCOPES = (
    "ZohoCRM.modules.contacts.READ",
    "ZohoCRM.modules.contacts.CREATE",
    "ZohoCRM.modules.leads.READ",
    "ZohoCRM.modules.leads.CREATE",
    "ZohoCRM.modules.calls.READ",
    "ZohoCRM.modules.calls.CREATE",
    "ZohoCRM.modules.notes.READ",
    "ZohoCRM.modules.notes.CREATE",
    "ZohoCRM.org.READ",
)
_MODULES = ("Contacts", "Leads")
_FIELDS = "Full_Name,Email,Phone,Mobile,Owner"
_AGAIN = "Sign in to Zoho CRM again."

# Each region has its own addresses. Kora's secret only ever goes to these.
_REGIONS = {
    "accounts.zoho.com",
    "accounts.zoho.eu",
    "accounts.zoho.in",
    "accounts.zoho.com.au",
    "accounts.zoho.com.cn",
    "accounts.zoho.jp",
    "accounts.zoho.sa",
    "accounts.zohocloud.ca",
}
_API_ADDRESS = re.compile(
    r"https://www\.zohoapis\.(com|eu|in|com\.au|com\.cn|jp|sa|ca)"
)


class ZohoCrm:
    name = "Zoho CRM"

    def is_ready(self) -> bool:
        return bool(settings.ZOHO_CLIENT_ID and settings.ZOHO_CLIENT_SECRET)

    # --- Signing in ---------------------------------------------------------

    def sign_in_url(self, *, state: str, return_to: str) -> str:
        query = {
            "client_id": settings.ZOHO_CLIENT_ID,
            "redirect_uri": return_to,
            "scope": ",".join(_SCOPES),
            "response_type": "code",
            # Without these two, Zoho gives a sign-in that can't be renewed.
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        return f"https://accounts.zoho.com/oauth/v2/auth?{urlencode(query)}"

    async def finish_sign_in(self, *, answer: dict, return_to: str) -> SignIn:
        """Swap Zoho's code for a sign-in we can keep.

        Zoho names the regional server to use in the answer. It must be one of the
        known addresses, or our client secret could be sent to a stranger.
        """

        accounts = str(answer.get("accounts-server") or "https://accounts.zoho.com")
        address = urlparse(accounts)
        if address.scheme != "https" or address.netloc not in _REGIONS:
            raise SignInRefusedError(f"That isn't a Zoho address. {_AGAIN}")

        accounts = f"https://{address.netloc}"
        signed_in = await self._token(
            accounts,
            {
                "grant_type": "authorization_code",
                "code": str(answer.get("code") or ""),
                "redirect_uri": return_to,
            },
        )
        if not signed_in.secret["refresh_token"]:
            raise SignInRefusedError(f"Zoho gave a sign-in that won't last. {_AGAIN}")

        body = await self._call(signed_in.secret, "GET", "org")
        org = (body.get("org") or [{}])[0]
        account_id = str(org.get("zgid") or "")
        if not account_id:
            raise SignInRefusedError(f"Zoho didn't say which account. {_AGAIN}")

        return SignIn(
            secret={**signed_in.secret, "org_id": account_id},
            expires_at=signed_in.expires_at,
            account_id=account_id,
            account_name=str(org.get("company_name") or ""),
        )

    async def renew(self, secret: dict) -> SignIn:
        renewed = await self._token(
            secret["accounts"],
            {
                "grant_type": "refresh_token",
                "refresh_token": secret.get("refresh_token", ""),
            },
        )

        kept = {key: value for key, value in renewed.secret.items() if value}
        return SignIn(secret={**secret, **kept}, expires_at=renewed.expires_at)

    async def _token(self, accounts: str, form: dict) -> SignIn:
        response = await ask(
            self.name,
            "POST",
            f"{accounts}/oauth/v2/token",
            data={
                **form,
                "client_id": settings.ZOHO_CLIENT_ID,
                "client_secret": settings.ZOHO_CLIENT_SECRET,
            },
        )

        body = json_of(response)
        # Zoho says "Access Denied" when asked for too many tokens at once.
        busy = body.get("error") == "Access Denied"
        if response.status_code >= 500 or response.status_code == 429 or busy:
            raise UnavailableError("Zoho CRM isn't available right now.")

        # Zoho reports a refused sign-in with a 200.
        token = body.get("access_token")
        api = str(body.get("api_domain") or "")
        if not token or not _API_ADDRESS.fullmatch(api):
            raise SignInRefusedError(f"Zoho CRM refused the sign-in. {_AGAIN}")

        return SignIn(
            secret={
                "access_token": token,
                "refresh_token": body.get("refresh_token", ""),
                "api": api,
                "accounts": accounts,
            },
            expires_at=timezone.now()
            + timedelta(seconds=int(body.get("expires_in") or 3600)),
        )

    # --- People -------------------------------------------------------------

    async def people(
        self, secret: dict, *, since: datetime | None, cursor: str
    ) -> PeoplePage:
        """One page of people, reading each Zoho module in turn.

        The cursor holds the module and Zoho's page token as ``module|token``. The
        first module must exist; a later one the account lacks is treated as empty.
        """

        module, _, token = (cursor or _MODULES[0]).partition("|")

        params = {
            "fields": _FIELDS,
            "per_page": 200,
            "sort_by": "Modified_Time",
            "sort_order": "asc",
        }

        if token:
            params["page_token"] = token

        headers = (
            {"If-Modified-Since": since.isoformat(timespec="seconds")} if since else {}
        )

        try:
            body = await self._call(
                secret, "GET", module, params=params, headers=headers
            )
        except _NotOfferedError:
            if module == _MODULES[0]:
                raise
            body = {}  # This business doesn't use leads.

        info = body.get("info") or {}
        following = _MODULES.index(module) + 1

        if info.get("more_records") and info.get("next_page_token"):
            next_cursor = f"{module}|{info['next_page_token']}"
        elif following < len(_MODULES):
            next_cursor = _MODULES[following]
        else:
            next_cursor = ""

        return PeoplePage(
            people=[
                self._person(secret, module, row) for row in body.get("data") or []
            ],
            next_cursor=next_cursor,
        )

    def _person(self, secret: dict, module: str, row: dict) -> Person:
        site = urlparse(secret["accounts"]).netloc.replace("accounts.", "crm.", 1)
        return Person(
            outside_id=f"{module}:{row['id']}",
            name=row.get("Full_Name") or "",
            email=row.get("Email") or "",
            phones=[row[key] for key in ("Phone", "Mobile") if row.get(key)],
            owner_name=(row.get("Owner") or {}).get("name") or "",
            url=f"https://{site}/crm/org{secret.get('org_id')}/tab/{module}/{row['id']}",
        )

    async def add_person(self, secret: dict, *, name: str, phone: str) -> Person:
        first, _, last = name.rpartition(" ")
        values = {"Last_Name": last, "Phone": phone}

        if first:
            values["First_Name"] = first

        new_id = await self._save(secret, "Contacts", values)
        return self._person(
            secret, "Contacts", {"id": new_id, "Full_Name": name, "Phone": phone}
        )

    # --- Conversations ------------------------------------------------------

    async def find_conversation(
        self, secret: dict, *, person_id: str, conversation: Conversation
    ) -> str:
        module, _, record_id = person_id.partition(":")

        kind, text = (
            ("Calls", "Description")
            if self._as_call(conversation)
            else ("Notes", "Note_Content")
        )

        params = {"fields": text, "per_page": 200}

        if kind == "Calls":
            params |= {"sort_by": "Created_Time", "sort_order": "desc"}

        body = await self._call(
            secret, "GET", f"{module}/{record_id}/{kind}", params=params
        )
        for row in body.get("data") or []:
            if conversation.link in (row.get(text) or ""):
                return str(row["id"])

        return ""

    async def add_conversation(
        self, secret: dict, *, person_id: str, conversation: Conversation
    ) -> str:
        module, _, record_id = person_id.partition(":")

        if not self._as_call(conversation):
            return await self._save(
                secret,
                f"{module}/{record_id}/Notes",
                {"Note_Title": conversation.title, "Note_Content": conversation.body},
            )

        kind = "Inbound" if conversation.inbound else "Outbound"
        values: dict[str, Any] = {
            "Subject": conversation.title,
            "Call_Type": kind if conversation.answered else "Missed",
            "Call_Start_Time": conversation.started_at.isoformat(timespec="seconds"),
            "Description": conversation.body,
        }

        if conversation.answered:
            # Hours and minutes; Zoho refuses zero.
            minutes = max(1, math.ceil(conversation.seconds / 60))
            values["Call_Duration"] = f"{minutes // 60:02d}:{minutes % 60:02d}"

            if not conversation.inbound:
                values["Outbound_Call_Status"] = "Completed"

        if module == "Contacts":
            values["Who_Id"] = {"id": record_id}
        else:
            values |= {"What_Id": {"id": record_id}, "$se_module": module}

        return await self._save(secret, "Calls", values)

    @staticmethod
    def _as_call(conversation: Conversation) -> bool:
        # Zoho has no call type for one you made that nobody answered.
        return conversation.is_call and (conversation.answered or conversation.inbound)

    # --- Asking -------------------------------------------------------------

    async def _save(self, secret: dict, path: str, values: dict) -> str:
        body = await self._call(
            secret, "POST", path, json={"data": [values]}, saves=True
        )
        result = (body.get("data") or [{}])[0]
        new_id = (result.get("details") or {}).get("id")
        if result.get("code") != "SUCCESS" or not new_id:
            raise RefusedError("Zoho CRM didn't accept this.")

        return str(new_id)

    async def _call(
        self,
        secret: dict,
        method: str,
        path: str,
        *,
        saves: bool = False,
        headers: dict | None = None,
        **kwargs,
    ) -> dict:
        """Call Zoho and turn its errors into ours.

        When saving, a server error is unclear, since the record may have been written.
        When reading, it only means trying again later.
        """

        response = await ask(
            self.name,
            method,
            f"{secret['api']}/crm/v8/{path}",
            headers={
                "Authorization": f"Zoho-oauthtoken {secret['access_token']}",
                **(headers or {}),
            },
            **kwargs,
        )

        status = response.status_code
        if status in {204, 304}:
            return {}  # Nothing there, or nothing changed.

        body = json_of(response)
        code = body.get("code") if isinstance(body, dict) else ""
        if code in {"NO_PERMISSION", "INVALID_MODULE"}:
            raise _NotOfferedError(
                "The person who connected Zoho CRM isn't allowed to do this there."
            )

        check_sign_in_and_limits(
            status,
            self.name,
            sign_in_help=_AGAIN,
            retry_after=response.headers.get("Retry-After", ""),
        )

        if status >= 500:
            if saves:
                raise UnclearError("Zoho CRM had a problem and gave no clear answer.")
            raise UnavailableError("Zoho CRM isn't available right now.")

        if status >= 400:
            raise RefusedError("Zoho CRM didn't accept this.")

        return body


class _NotOfferedError(RefusedError):
    """The account has no such list, or this person can't see it."""
