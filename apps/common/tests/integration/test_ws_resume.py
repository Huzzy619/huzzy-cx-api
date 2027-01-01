"""Workspace frame buffer and the ``resume`` frame (MOB-BE-21, MOB-RT-11)."""

import uuid
from unittest.mock import patch

import pytest
from django.test import override_settings

from apps.agents.consumers_workspace import WorkspaceConsumer
from apps.common.ws import buffer
from apps.common.ws.publish import apublish, publish
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.tokens import aissue_hs256_token
from testkit.ws import open_socket

SECRET = "ws-resume-test-secret"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


def _group() -> str:
    return f"test.{uuid.uuid4().hex}.workspace"


# --- Buffer -----------------------------------------------------------------


def test_replay_returns_frames_after_since_in_order():
    group = _group()
    first = buffer.stamp("a", {"n": 1}, ts=1_000)
    second = buffer.stamp("b", {"n": 2}, ts=2_000)
    third = buffer.stamp("c", {"n": 3}, ts=3_000)
    for wire in (second, first, third):
        buffer.append(group, wire)

    frames = buffer.replay([group], since=1_000, now=4_000, last_id=first["id"])
    assert [f["type"] for f in frames] == ["b", "c"]
    # since is inclusive: without last_id the frame at since is resent.
    frames = buffer.replay([group], since=1_000, now=4_000)
    assert [f["type"] for f in frames] == ["a", "b", "c"]
    assert buffer.replay([group], since=3_000, now=4_000, last_id=third["id"]) == []


def test_since_older_than_the_window_is_a_gap():
    group = _group()
    buffer.append(group, buffer.stamp("a", {}, ts=buffer.WINDOW_MS + 10))
    assert buffer.replay([group], since=0, now=buffer.WINDOW_MS + 20) is None


def test_count_trim_after_since_is_a_gap():
    group = _group()

    with patch.object(buffer, "MAX_FRAMES", 3):
        for ts in range(1, 6):  # 5 frames, keep 3 → ts 1 and 2 trimmed
            buffer.append(group, buffer.stamp("f", {"ts": ts}, ts=ts))

    assert buffer.replay([group], since=1, now=10) is None  # frame 2 was lost
    kept = buffer.replay([group], since=2, now=10)
    assert [f["payload"]["ts"] for f in kept] == [3, 4, 5]


def test_frames_merge_across_groups_without_duplicates():
    org, user = _group(), _group()
    shared = buffer.stamp("x", {}, ts=5)
    buffer.append(org, shared)
    buffer.append(user, shared)
    buffer.append(user, buffer.stamp("y", {}, ts=6))
    assert [f["type"] for f in buffer.replay([org, user], since=0, now=10)] == [
        "x",
        "y",
    ]


def test_redis_failure_never_blocks_publish(caplog):
    with patch.object(buffer, "_client", side_effect=ConnectionError("down")):
        publish(_group(), "x", {})  # no exception
        assert buffer.replay([_group()], since=buffer.now_ms()) is None  # unknown = gap


# --- Socket -----------------------------------------------------------------


async def _token(organisation, role=OrganisationMembership.Role.OWNER):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    return await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )


@pytest.mark.django_db(transaction=True)
@override_settings(**AUTH)
async def test_reconnecting_socket_resumes_missed_frames(db, organisation):
    token = await _token(organisation)
    group = f"org.{organisation.id}.workspace"

    live = await open_socket(WorkspaceConsumer.as_asgi(), "/ws/v1/workspace", token)
    await live.receive_json_from()  # presence
    await apublish(group, "interaction.updated", {"interaction_id": "1"})
    seen = await live.receive_json_from()
    assert seen["type"] == "interaction.updated"
    assert seen["id"] and isinstance(seen["ts"], int)
    await live.disconnect()

    # While the phone was away:
    await apublish(group, "interaction.updated", {"interaction_id": "2"})
    await apublish(group, "campaign.updated", {"campaign_id": "c"})

    back = await open_socket(WorkspaceConsumer.as_asgi(), "/ws/v1/workspace", token)
    await back.receive_json_from()  # presence
    await back.send_json_to(
        {"type": "resume", "payload": {"since": seen["ts"], "last_id": seen["id"]}}
    )
    replayed = [await back.receive_json_from() for _ in range(2)]
    assert [f["payload"] for f in replayed] == [
        {"interaction_id": "2"},
        {"campaign_id": "c"},
    ]
    assert await back.receive_json_from() == {
        "type": "resume.ok",
        "payload": {"replayed": 2},
    }

    await back.send_json_to({"type": "resume", "payload": {"since": 0}})
    assert (await back.receive_json_from())["type"] == "resume.gap"

    await back.send_json_to({"type": "resume", "payload": {"since": "yesterday"}})
    error = await back.receive_json_from()
    assert error["type"] == "error"
    assert error["payload"]["code"] == "invalid_frame"
    await back.disconnect()


def test_frames_in_the_same_millisecond_are_neither_lost_nor_reordered(db):
    group = f"org.{uuid.uuid4()}.workspace"
    frames = [buffer.stamp("interaction.updated", {"n": n}, ts=1_000) for n in range(5)]
    for wire in frames:
        buffer.append(group, wire)

    replayed = buffer.replay([group], 1_000, now=2_000, last_id=frames[1]["id"])
    assert [f["payload"]["n"] for f in replayed] == [2, 3, 4]
    everything = buffer.replay([group], 1_000, now=2_000)
    assert [f["payload"]["n"] for f in everything] == [0, 1, 2, 3, 4]
