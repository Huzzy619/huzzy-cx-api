"""Generic webhook adapter — any chat system with inbound HMAC + outbound HTTP."""

import hashlib
import hmac
import json
from typing import Any

from apps.common.db import release_db_connection
from apps.common.exceptions import ValidationError
from apps.integrations.services.security.egress import (
    assert_egress_allowed,
    guarded_client,
)
from apps.messaging.ports import (
    CanonicalInboundMessage,
    CanonicalOutboundMessage,
    OutboundResult,
)

DEFAULT_PATH_MAP = {
    "id": "id",
    "from": "from",
    "to": "to",
    "text": "text",
    "timestamp": "timestamp",
}


def _dig(payload: dict[str, Any], path: str) -> Any:
    cur: Any = payload
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)

    return cur


class GenericWebhookMessagingAdapter:
    provider_type = "generic_webhook"

    def verify_handshake(
        self,
        *,
        mode: str,
        token: str,
        challenge: str,
        expected_token: str,
    ) -> str | None:
        # Accept Meta-style or simple token=challenge handshake.
        if expected_token and token == expected_token:
            return challenge or "ok"
        if mode == "subscribe" and token == expected_token:
            return challenge

        return None

    def verify_signature(
        self,
        *,
        body: bytes,
        signature_header: str | None,
        secret: str,
    ) -> bool:
        # Without a secret nothing proves who sent the message.
        if not secret or not signature_header:
            return False

        expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        provided = signature_header
        for prefix in ("sha256=", "v1=", "hmac-sha256="):
            if provided.startswith(prefix):
                provided = provided[len(prefix) :]
                break

        return hmac.compare_digest(provided, expected)

    def parse_inbound(
        self,
        *,
        payload: dict[str, Any],
        path_map: dict[str, str] | None = None,
    ) -> list[CanonicalInboundMessage]:
        """Read messages from a customer's own system.

        Field names can be mapped per channel, and one message or a list is accepted. A
        message with no id gets one from its content, so a repeated delivery is still
        noticed.
        """

        mapping = {**DEFAULT_PATH_MAP, **(path_map or {})}
        # Support either a single message object or {"messages": [...]}
        raw_items = payload.get("messages")
        items: list[dict[str, Any]]

        if isinstance(raw_items, list):
            items = [i for i in raw_items if isinstance(i, dict)]
        else:
            items = [payload]

        out: list[CanonicalInboundMessage] = []
        for item in items:
            mid = str(_dig(item, mapping["id"]) or item.get("id") or "")
            customer = str(_dig(item, mapping["from"]) or item.get("from") or "")
            text = str(_dig(item, mapping["text"]) or item.get("text") or "")
            if not mid and not customer and not text:
                continue

            if not mid:
                mid = hashlib.sha256(
                    json.dumps(item, sort_keys=True).encode()
                ).hexdigest()[:32]

            ts_raw = _dig(item, mapping["timestamp"]) or item.get("timestamp")
            timestamp_ms: int | None

            try:
                timestamp_ms = int(ts_raw) if ts_raw is not None else None
            except TypeError, ValueError:
                timestamp_ms = None

            media_raw = item.get("media")
            media = (
                [entry for entry in media_raw if isinstance(entry, dict)]
                if isinstance(media_raw, list)
                else []
            )

            out.append(
                CanonicalInboundMessage(
                    provider_message_id=mid,
                    customer_key=customer,
                    body=text,
                    timestamp_ms=timestamp_ms,
                    media=media,
                    raw=item,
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
        """Post a message to the customer's own system.

        The address is checked against private networks. An answer that is not JSON
        still counts as sent, since the status code already said so.
        """

        url = str(channel_config.get("outbound_url") or "")
        if not url:
            raise ValidationError("This channel has no address to send replies to.")

        await assert_egress_allowed(url)
        headers = {
            "Content-Type": "application/json",
            "X-Idempotency-Key": message.idempotency_key or "",
        }
        auth_header = str(channel_config.get("outbound_auth_header") or "")

        if access_token:
            if auth_header:
                headers[auth_header] = access_token
            else:
                headers["Authorization"] = f"Bearer {access_token}"

        body: dict[str, Any] = {
            "to": message.to,
            "text": message.body,
            "idempotency_key": message.idempotency_key,
        }

        if message.media_kind and message.media_url:
            body["media"] = {
                "kind": message.media_kind,
                "url": message.media_url,
                "mime_type": message.media_mime or "",
                "filename": message.media_filename or "",
            }

        if message.template_name:
            body["template"] = {
                "name": message.template_name,
                "locale": message.template_locale,
                "components": message.template_components,
            }

        await release_db_connection()

        async with guarded_client(timeout=30.0) as client:
            response = await client.post(url, headers=headers, content=json.dumps(body))

        response.raise_for_status()

        try:
            data = response.json()
        except Exception:
            data = {"status_code": response.status_code}

        provider_id = ""

        if isinstance(data, dict):
            provider_id = str(data.get("id") or data.get("message_id") or "")

        return OutboundResult(
            provider_message_id=provider_id or message.idempotency_key,
            status="sent",
            raw=data if isinstance(data, dict) else {},
        )
