"""HubSpot. People are contacts; conversations are calls and WhatsApp messages."""

import html
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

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

_API = "https://api.hubapi.com"
_OBJECTS = f"{_API}/crm/objects/2026-09"
_TOKEN = "https://api.hubspot.com/oauth/v3/token"  # noqa: S105 - an address
_SCOPES = (
    "oauth",
    "crm.objects.contacts.read",
    "crm.objects.contacts.write",
    "crm.objects.owners.read",
)
_FIELDS = ["firstname", "lastname", "email", "phone", "mobilephone", "hubspot_owner_id"]
# HubSpot's search stops here.
_SEARCH_LIMIT = 10_000
# How HubSpot numbers the link from each kind of entry to a contact.
_CALL_TO_CONTACT = 194
_MESSAGE_TO_CONTACT = 81
_AGAIN = "Sign in to HubSpot again."


class HubSpot:
    name = "HubSpot"

    def is_ready(self) -> bool:
        return bool(settings.HUBSPOT_CLIENT_ID and settings.HUBSPOT_CLIENT_SECRET)

    # --- Signing in ---------------------------------------------------------

    def sign_in_url(self, *, state: str, return_to: str) -> str:
        query = {
            "client_id": settings.HUBSPOT_CLIENT_ID,
            "redirect_uri": return_to,
            "scope": " ".join(_SCOPES),
            "state": state,
        }
        return f"https://app.hubspot.com/oauth/authorize?{urlencode(query)}"

    async def finish_sign_in(self, *, answer: dict, return_to: str) -> SignIn:
        signed_in = await self._token(
            {
                "grant_type": "authorization_code",
                "code": str(answer.get("code") or ""),
                "redirect_uri": return_to,
            }
        )

        hub_id = str(signed_in.secret.get("hub_id") or "")
        if not hub_id:
            raise SignInRefusedError(f"HubSpot didn't say which account. {_AGAIN}")

        return SignIn(
            secret=signed_in.secret,
            expires_at=signed_in.expires_at,
            account_id=hub_id,
            account_name=f"Account {hub_id}",
        )

    async def renew(self, secret: dict) -> SignIn:
        renewed = await self._token(
            {
                "grant_type": "refresh_token",
                "refresh_token": secret.get("refresh_token", ""),
            }
        )

        # Keep what a renewal doesn't repeat.
        kept = {key: value for key, value in renewed.secret.items() if value}
        return SignIn(secret={**secret, **kept}, expires_at=renewed.expires_at)

    async def _token(self, form: dict) -> SignIn:
        response = await ask(
            self.name,
            "POST",
            _TOKEN,
            data={
                **form,
                "client_id": settings.HUBSPOT_CLIENT_ID,
                "client_secret": settings.HUBSPOT_CLIENT_SECRET,
            },
        )
        if response.status_code >= 500 or response.status_code == 429:
            raise UnavailableError("HubSpot isn't available right now.")

        body = json_of(response)
        if response.status_code >= 400 or not body.get("access_token"):
            raise SignInRefusedError(f"HubSpot refused the sign-in. {_AGAIN}")

        return SignIn(
            secret={
                "access_token": body["access_token"],
                "refresh_token": body.get("refresh_token", ""),
                "hub_id": str(body.get("hub_id") or ""),
            },
            expires_at=timezone.now()
            + timedelta(seconds=int(body.get("expires_in") or 1800)),
        )

    # --- People -------------------------------------------------------------

    async def people(
        self, secret: dict, *, since: datetime | None, cursor: str
    ) -> PeoplePage:
        """One page of contacts, all of them or only those changed since a time.

        HubSpot's search stops at a fixed number of results. When a change set reaches
        that, ``read_everyone`` asks the caller to start a full read instead of
        silently missing people.
        """

        if since is None:
            params = {"limit": 100, "properties": ",".join(_FIELDS)}

            if cursor:
                params["after"] = cursor

            body = await self._call(
                secret, "GET", f"{_OBJECTS}/contacts", params=params
            )
        else:
            changed = {
                "propertyName": "lastmodifieddate",
                "operator": "GT",
                "value": str(int(since.timestamp() * 1000)),
            }

            search = {
                "filterGroups": [{"filters": [changed]}],
                "sorts": [
                    {"propertyName": "lastmodifieddate", "direction": "ASCENDING"}
                ],
                "properties": _FIELDS,
                "limit": 200,
            }

            if cursor:
                search["after"] = cursor

            body = await self._call(
                secret, "POST", f"{_OBJECTS}/contacts/search", json=search
            )
            if int(body.get("total") or 0) >= _SEARCH_LIMIT:
                return PeoplePage(people=[], read_everyone=True)

        rows = body.get("results") or []
        owners = await self._owners(secret) if rows else {}
        after = ((body.get("paging") or {}).get("next") or {}).get("after") or ""

        return PeoplePage(
            people=[self._person(secret, row, owners) for row in rows],
            next_cursor=str(after),
        )

    async def _owners(self, secret: dict) -> dict[str, str]:
        """Owner names by id. The loop is limited in case paging never ends."""

        owners: dict[str, str] = {}
        after = ""
        for _ in range(20):
            params = {"limit": 500, **({"after": after} if after else {})}
            body = await self._call(
                secret, "GET", f"{_API}/crm/owners/2026-09", params=params
            )
            for row in body.get("results") or []:
                name = f"{row.get('firstName') or ''} {row.get('lastName') or ''}"
                owners[str(row["id"])] = name.strip() or str(row.get("email") or "")

            after = ((body.get("paging") or {}).get("next") or {}).get("after") or ""
            if not after:
                break

        return owners

    def _person(self, secret: dict, row: dict, owners: dict[str, str]) -> Person:
        values = row.get("properties") or {}
        name = f"{values.get('firstname') or ''} {values.get('lastname') or ''}"
        page = f"{secret.get('hub_id')}/record/0-1/{row['id']}"

        return Person(
            outside_id=str(row["id"]),
            name=name.strip(),
            email=values.get("email") or "",
            phones=[values[key] for key in ("phone", "mobilephone") if values.get(key)],
            owner_name=owners.get(str(values.get("hubspot_owner_id") or ""), ""),
            url=f"https://app.hubspot.com/contacts/{page}",
        )

    async def add_person(self, secret: dict, *, name: str, phone: str) -> Person:
        first, _, last = name.partition(" ")
        row = await self._call(
            secret,
            "POST",
            f"{_OBJECTS}/contacts",
            json={"properties": {"firstname": first, "lastname": last, "phone": phone}},
            saves=True,
        )

        row.setdefault("properties", {}).update(
            {"firstname": first, "lastname": last, "phone": phone}
        )

        return self._person(secret, row, {})

    # --- Conversations ------------------------------------------------------

    async def find_conversation(
        self, secret: dict, *, person_id: str, conversation: Conversation
    ) -> str:
        """Find a conversation already written to HubSpot, so it is not added twice.

        It is recognised by our link in the text, among the hundred linked records with
        the highest ids. Ids are sorted by length first, because they are numbers kept
        as text.
        """

        kind, body_field, _ = self._kind(conversation)
        linked = await self._call(
            secret,
            "GET",
            f"{_OBJECTS}/contacts/{person_id}/associations/{kind}",
            params={"limit": 500},
        )

        ids = [
            str(row.get("toObjectId") or row.get("id"))
            for row in linked.get("results") or []
        ]
        # The newest are the ones that could be ours.
        ids = sorted(ids, key=lambda value: (len(value), value))[-100:]
        if not ids:
            return ""

        found = await self._call(
            secret,
            "POST",
            f"{_OBJECTS}/{kind}/batch/read",
            json={
                "properties": [body_field],
                "inputs": [{"id": outside_id} for outside_id in ids],
            },
        )

        for row in found.get("results") or []:
            text = (row.get("properties") or {}).get(body_field) or ""
            if conversation.link in html.unescape(text):
                return str(row["id"])

        return ""

    async def add_conversation(
        self, secret: dict, *, person_id: str, conversation: Conversation
    ) -> str:
        kind, body_field, link_type = self._kind(conversation)
        text = html.escape(conversation.body, quote=False).replace("\n", "<br>")
        values = {
            "hs_timestamp": conversation.started_at.astimezone(UTC).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            body_field: text,
        }

        if conversation.is_call:
            values |= {
                "hs_call_title": conversation.title,
                "hs_call_direction": "INBOUND" if conversation.inbound else "OUTBOUND",
                "hs_call_status": "COMPLETED" if conversation.answered else "NO_ANSWER",
                "hs_call_duration": str(conversation.seconds * 1000),
                "hs_call_from_number": conversation.from_number,
                "hs_call_to_number": conversation.to_number,
            }
        else:
            values |= {
                "hs_communication_channel_type": "WHATS_APP",
                "hs_communication_logged_from": "CRM",
            }

        link = {
            "to": {"id": person_id},
            "types": [
                {
                    "associationCategory": "HUBSPOT_DEFINED",
                    "associationTypeId": link_type,
                }
            ],
        }

        row = await self._call(
            secret,
            "POST",
            f"{_OBJECTS}/{kind}",
            json={"properties": values, "associations": [link]},
            saves=True,
        )

        return str(row["id"])

    @staticmethod
    def _kind(conversation: Conversation) -> tuple[str, str, int]:
        if conversation.is_call:
            return "calls", "hs_call_body", _CALL_TO_CONTACT
        return "communications", "hs_communication_body", _MESSAGE_TO_CONTACT

    # --- Asking -------------------------------------------------------------

    async def _call(
        self, secret: dict, method: str, url: str, *, saves: bool = False, **kwargs
    ) -> dict:
        response = await ask(
            self.name,
            method,
            url,
            headers={"Authorization": f"Bearer {secret['access_token']}"},
            **kwargs,
        )

        status = response.status_code
        check_sign_in_and_limits(
            status,
            self.name,
            sign_in_help=_AGAIN,
            retry_after=response.headers.get("Retry-After", ""),
        )

        if status >= 500:
            if saves:
                raise UnclearError("HubSpot had a problem and gave no clear answer.")
            raise UnavailableError("HubSpot isn't available right now.")

        body = json_of(response)

        if status >= 400:
            raise RefusedError("HubSpot didn't accept this.")
        if saves and not body.get("id"):
            raise UnclearError("HubSpot gave no clear answer.")

        return body
