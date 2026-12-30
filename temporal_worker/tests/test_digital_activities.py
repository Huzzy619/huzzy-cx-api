"""Text agent activities call the right API route (offline, no Django)."""

import asyncio

import pytest

from temporal_worker.digital import activities


@pytest.mark.parametrize(
    ("activity", "path"),
    [
        (activities.run_text_turn, "/internal/messaging/turn"),
        (activities.give_up_turn, "/internal/messaging/turn-failed"),
        (activities.offer_to_people, "/internal/messaging/offer"),
        (activities.close_conversation, "/internal/messaging/close"),
    ],
)
def test_activity_posts_to_its_route(monkeypatch, activity, path):
    calls = []

    async def post(route: str, body: dict, *, timeout: float = 20.0) -> dict:
        calls.append((route, body))
        return {"ok": True}

    monkeypatch.setattr(activities, "activity_post", post)
    assert asyncio.run(activity({"interaction_id": "ix"})) == {"ok": True}
    assert calls == [(path, {"interaction_id": "ix"})]
