"""Unit tests for messaging adapters (no DB)."""

import httpx
import pytest
import respx

from apps.common.exceptions import ValidationError
from apps.messaging.adapters.generic_webhook import GenericWebhookMessagingAdapter
from apps.messaging.adapters.meta_cloud import MetaCloudMessagingAdapter
from apps.messaging.ports import CanonicalOutboundMessage
from apps.messaging.services.conversation.outbound import _never_accepted


def test_meta_parse_messages_not_calls():
    adapter = MetaCloudMessagingAdapter()

    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "m1",
                                    "from": "234",
                                    "type": "text",
                                    "text": {"body": "hi"},
                                    "timestamp": "1",
                                }
                            ],
                            "calls": [{"id": "should-ignore"}],
                        }
                    }
                ]
            }
        ]
    }

    messages = adapter.parse_inbound(payload=payload)
    assert len(messages) == 1
    assert messages[0].body == "hi"


@respx.mock
async def test_generic_send_posts_outbound():
    route = respx.post("https://example.com/hook").mock(
        return_value=httpx.Response(200, json={"id": "out"})
    )

    result = await GenericWebhookMessagingAdapter().send_outbound(
        message=CanonicalOutboundMessage(to="u1", body="hello", idempotency_key="k1"),
        channel_config={"outbound_url": "https://example.com/hook"},
        access_token="tok",
    )

    assert result.provider_message_id == "out"
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer tok"
    assert request.headers["X-Idempotency-Key"] == "k1"


@respx.mock
async def test_meta_send_uses_graph_message_id():
    route = respx.post("https://graph.facebook.com/v21.0/pn_1/messages").mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.OUT"}]})
    )

    result = await MetaCloudMessagingAdapter().send_outbound(
        message=CanonicalOutboundMessage(to="234", body="hi", idempotency_key="k2"),
        channel_config={"phone_number_id": "pn_1", "api_version": "v21.0"},
        access_token="meta-token",
    )

    assert result.provider_message_id == "wamid.OUT"
    assert route.calls.last.request.headers["Authorization"] == "Bearer meta-token"


@respx.mock
async def test_meta_fetch_media_downloads_bytes():
    respx.get("https://graph.facebook.com/v21.0/media-1").mock(
        return_value=httpx.Response(
            200, json={"url": "https://cdn.example/m1", "mime_type": "image/png"}
        )
    )

    respx.get("https://cdn.example/m1").mock(
        return_value=httpx.Response(200, content=b"PNG")
    )
    content, mime = await MetaCloudMessagingAdapter().fetch_media(
        media_id="media-1", access_token="meta-token"
    )
    assert content == b"PNG"
    assert mime == "image/png"
    assert mime == "image/png"
    assert mime == "image/png"


async def test_generic_send_without_an_address_says_so_and_can_be_retried():
    with pytest.raises(ValidationError) as refused:
        await GenericWebhookMessagingAdapter().send_outbound(
            message=CanonicalOutboundMessage(to="u1", body="hello"),
            channel_config={},
            access_token="",
        )

    assert _never_accepted(refused.value)
