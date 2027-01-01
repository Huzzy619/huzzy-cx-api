"""Meta Cloud API adapter for WhatsApp messaging (not voice calls)."""

import hashlib
import hmac
import json
from typing import Any

import httpx
from django.conf import settings

from apps.common.db import release_db_connection
from apps.messaging.ports import (
    CanonicalInboundMessage,
    CanonicalOutboundMessage,
    OutboundResult,
)


def graph_base_url() -> str:
    return settings.META_GRAPH_BASE_URL.rstrip("/")


def graph_api_version() -> str:
    return settings.META_GRAPH_API_VERSION


def _other_text(kind: str, data: Any) -> str:
    """What a tapped button, a list choice or a shared location says."""

    if not isinstance(data, dict):
        return ""
    if kind == "button":
        return str(data.get("text") or "")

    if kind == "interactive":
        chosen = data.get("button_reply") or data.get("list_reply") or {}
        return str(chosen.get("title") or "")

    if kind == "location":
        place = [str(data[key]) for key in ("name", "address") if data.get(key)]
        point = f"{data.get('latitude')}, {data.get('longitude')}"
        return f"[Shared location] {', '.join([*place, point])}"

    return ""


class MetaCloudMessagingAdapter:
    provider_type = "meta_cloud"

    def verify_handshake(
        self,
        *,
        mode: str,
        token: str,
        challenge: str,
        expected_token: str,
    ) -> str | None:
        if mode != "subscribe" or not token or token != expected_token:
            return None
        return challenge

    def verify_signature(
        self,
        *,
        body: bytes,
        signature_header: str | None,
        secret: str,
    ) -> bool:
        if not secret:
            # Nothing to check against: only local development accepts that.
            return settings.DEBUG
        if not signature_header:
            return False

        expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        provided = signature_header.removeprefix("sha256=")

        return hmac.compare_digest(provided, expected)

    def parse_inbound(
        self,
        *,
        payload: dict[str, Any],
        path_map: dict[str, str] | None = None,
    ) -> list[CanonicalInboundMessage]:
        """Read WhatsApp messages from Meta's nested webhook.

        Media arrives as an id and is downloaded later. Kinds with no plain text, such
        as a location or a button, are put into words so the agent can read them.
        """

        del path_map  # Meta uses a fixed envelope.
        out: list[CanonicalInboundMessage] = []
        for entry in payload.get("entry") or []:
            for change in entry.get("changes") or []:
                value = change.get("value") or {}
                for msg in value.get("messages") or []:
                    mid = str(msg.get("id") or "")
                    if not mid:
                        continue

                    body = ""
                    media: list[dict[str, Any]] = []
                    mtype = str(msg.get("type") or "text")
                    if mtype == "text":
                        body = str((msg.get("text") or {}).get("body") or "")
                    elif mtype in {"image", "audio", "video", "document", "sticker"}:
                        blob = msg.get(mtype) or {}
                        media.append(
                            {
                                "type": mtype,
                                "id": str(blob.get("id") or ""),
                                "mime_type": str(blob.get("mime_type") or ""),
                                "caption": str(blob.get("caption") or ""),
                            }
                        )

                        body = str(blob.get("caption") or "")
                    else:
                        body = _other_text(mtype, msg.get(mtype) or {})

                    ts = msg.get("timestamp")

                    try:
                        timestamp_ms = int(ts) * 1000 if ts else None
                    except TypeError, ValueError:
                        timestamp_ms = None

                    out.append(
                        CanonicalInboundMessage(
                            provider_message_id=mid,
                            customer_key=str(msg.get("from") or ""),
                            body=body,
                            timestamp_ms=timestamp_ms,
                            media=media,
                            raw=msg,
                        )
                    )

        return out

    async def send_outbound(
        self,
        *,
        message: CanonicalOutboundMessage,
        channel_config: dict[str, Any],
        access_token: str,
    ) -> OutboundResult:
        """Send a WhatsApp message as a template, a file or text.

        A template is used first when there is one, since it is the only kind Meta
        allows after 24 hours.
        """

        phone_number_id = str(channel_config.get("phone_number_id") or "")
        version = str(channel_config.get("api_version") or graph_api_version())
        url = f"{graph_base_url()}/{version}/{phone_number_id}/messages"

        if message.template_name:
            payload: dict[str, Any] = {
                "messaging_product": "whatsapp",
                "to": message.to,
                "type": "template",
                "template": {
                    "name": message.template_name,
                    "language": {"code": message.template_locale or "en"},
                    "components": message.template_components or [],
                },
            }
        elif message.media_kind and (message.media_id or message.media_url):
            media: dict[str, Any] = (
                {"id": message.media_id}
                if message.media_id
                else {"link": message.media_url}
            )

            if message.body:
                media["caption"] = message.body
            if message.media_kind == "document" and message.media_filename:
                media["filename"] = message.media_filename

            payload = {
                "messaging_product": "whatsapp",
                "to": message.to,
                "type": message.media_kind,
                message.media_kind: media,
            }
        else:
            payload = {
                "messaging_product": "whatsapp",
                "to": message.to,
                "type": "text",
                "text": {"body": message.body},
            }

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }

        if message.idempotency_key:
            headers["X-Idempotency-Key"] = message.idempotency_key

        await release_db_connection()

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                url, headers=headers, content=json.dumps(payload)
            )

        response.raise_for_status()
        data = response.json()
        messages = data.get("messages") or []
        provider_id = ""

        if messages:
            provider_id = str(messages[0].get("id") or "")

        return OutboundResult(
            provider_message_id=provider_id or message.idempotency_key,
            status="sent",
            raw=data if isinstance(data, dict) else {},
        )

    async def fetch_media(
        self,
        *,
        media_id: str,
        access_token: str,
        api_version: str = "",
    ) -> tuple[bytes, str]:
        meta_url = f"{graph_base_url()}/{api_version or graph_api_version()}/{media_id}"
        headers = {"Authorization": f"Bearer {access_token}"}
        await release_db_connection()

        async with httpx.AsyncClient(timeout=60.0) as client:
            meta = await client.get(meta_url, headers=headers)
            meta.raise_for_status()
            info = meta.json()
            download_url = str(info.get("url") or "")
            mime = str(info.get("mime_type") or "application/octet-stream")

            if not download_url:
                return b"", mime

            blob = await client.get(download_url, headers=headers)
            blob.raise_for_status()

            return blob.content, mime

    async def upload_media(
        self,
        *,
        content: bytes,
        mime_type: str,
        filename: str,
        channel_config: dict[str, Any],
        access_token: str,
    ) -> str:
        """Upload to WhatsApp; returns the media id to send by (no public URL)."""

        phone_number_id = str(channel_config.get("phone_number_id") or "")
        version = str(channel_config.get("api_version") or graph_api_version())
        url = f"{graph_base_url()}/{version}/{phone_number_id}/media"
        await release_db_connection()

        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                data={"messaging_product": "whatsapp", "type": mime_type},
                files={"file": (filename, content, mime_type)},
            )

        response.raise_for_status()
        return str(response.json().get("id") or "")
