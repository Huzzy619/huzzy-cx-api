"""Daily insights (AK10).

Planted anomalies show up with their figures and a 2-call day shows
nothing; ranking keeps good news under half; a model's card with a figure
it wasn't given falls back to the plain words; each viewer sees only the
cards their role allows; building a day twice does nothing the second time;
feedback tunes thresholds; only owners and admins change the settings.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.assistant.insights import dispatch, feedback, narrative, pipeline, scoring
from apps.assistant.insights.candidate import Candidate
from apps.assistant.models import DailyInsight, InsightConfig, InsightItem
from apps.audit.models import AuditEvent
from apps.billing.models import CreditLedgerEntry, OrgCreditWallet
from apps.identity.models import OrganisationMembership
from apps.interactions.models import Interaction
from apps.notifications.models import NotificationInboxItem
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Role = OrganisationMembership.Role
ZONE = "Africa/Lagos"


async def _client(member) -> AuthenticatedTestAsyncClient:
    token = await aissue_hs256_token(
        subject=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
    )
    return AuthenticatedTestAsyncClient(token=token)


def _url(member, path: str) -> str:
    return f"/api/v1/{member.organisation_id}/assistant{path}"


def _day() -> date:
    """A day well inside the past, so baselines are complete."""

    return timezone.now().astimezone(ZoneInfo(ZONE)).date() - timedelta(days=2)


def _at(day: date, hour: int = 10) -> datetime:
    return datetime.combine(day, time(hour), tzinfo=ZoneInfo(ZONE))


async def _calls(template: Interaction, day: date, total: int, abandoned: int):
    """``total`` finished calls on ``day``; ``abandoned`` of them abandoned."""

    def create():
        rows = [
            Interaction(
                organisation_id=template.organisation_id,
                contact_centre_id=template.contact_centre_id,
                channel_connection_id=template.channel_connection_id,
                channel=Interaction.Channel.VOICE,
                direction=Interaction.Direction.INBOUND,
                provider_call_id=f"{day}-{n}-{total}-{abandoned}",
                status=(
                    Interaction.Status.ABANDONED
                    if n < abandoned
                    else Interaction.Status.COMPLETED
                ),
                started_at=_at(day) + timedelta(minutes=n),
                ended_at=_at(day) + timedelta(minutes=n, seconds=90),
            )
            for n in range(total)
        ]
        Interaction.objects.bulk_create(rows)

    await sync_to_async(create)()


async def _organisation(**config):
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    organisation_id = owner.organisation_id
    await InsightConfig.objects.acreate(
        organisation_id=organisation_id,
        enabled=True,
        timezone=ZONE,
        delivery={"inbox": ["owner", "supervisor", "finance"], "push": [], "email": []},
        **config,
    )

    template = await factories.InteractionFactory.create(
        organisation_id=organisation_id,
        status=Interaction.Status.CREATED,
        started_at=_at(_day()) - timedelta(days=60),
    )

    return owner, template


async def _plant_abandonment(template, day: date) -> None:
    for weeks, abandoned in ((1, 2), (2, 3), (3, 2), (4, 4)):
        await _calls(template, day - timedelta(days=7 * weeks), 40, abandoned)
    await _calls(template, day, 40, 16)


async def _plant_cost_jump(organisation_id, day: date) -> None:
    await OrgCreditWallet.objects.acreate(organisation_id=organisation_id, balance=5000)
    for n in range(0, 15):
        spent = 1000 if n == 0 else 100
        entry = await CreditLedgerEntry.objects.acreate(
            organisation_id=organisation_id,
            delta=-spent,
            balance_after=5000,
            reason=CreditLedgerEntry.Reason.CLOUD_SIM_SETTLE,
            idempotency_key=f"spend-{n}",
        )

        await CreditLedgerEntry.objects.filter(id=entry.id).aupdate(
            created_at=_at(day - timedelta(days=n), 12)
        )


def _no_model():
    raise RuntimeError("no model in tests")


# Detection ------------------------------------------------------------------------


async def test_planted_abandonment_and_cost_jump_make_cards():
    owner, template = await _organisation()
    day = _day()
    await _plant_abandonment(template, day)
    await _plant_cost_jump(owner.organisation_id, day)

    digest = await pipeline.build_digest(
        owner.organisation_id, day, model_factory=_no_model
    )

    assert digest is not None and digest.status == DailyInsight.Status.READY
    items = [item async for item in InsightItem.objects.filter(insight=digest)]
    keys = {item.fingerprint for item in items}
    assert "metric_shift:abandoned_rate" in keys
    assert "cost_trend:credits" in keys
    abandonment = next(
        i for i in items if i.fingerprint == "metric_shift:abandoned_rate"
    )
    assert abandonment.figures["current"] == 40.0
    assert abandonment.severity in {"high", "medium"}
    cost = next(i for i in items if i.kind == "cost_trend")
    assert cost.figures["current"] == 1000
    assert cost.required_permissions == ["billing:read"]
    # No model: the detector's own words, and the digest says so.
    assert digest.explained is False


async def test_a_two_call_day_makes_no_metric_card():
    owner, template = await _organisation()
    day = _day()
    for weeks in (1, 2, 3, 4):
        await _calls(template, day - timedelta(days=7 * weeks), 2, 0)

    await _calls(template, day, 2, 2)

    digest = await pipeline.build_digest(
        owner.organisation_id, day, model_factory=_no_model
    )

    assert digest is not None
    kinds = [i.kind async for i in InsightItem.objects.filter(insight=digest)]
    assert "metric_shift" not in kinds
    assert digest.headline.startswith("A steady day")


# Ranking ------------------------------------------------------------------------


def _candidate(kind, key, severity="medium", positive=False, impact=10.0):
    return Candidate(
        kind=kind,
        key=key,
        severity=severity,
        headline=f"{kind} {key}",
        summary="",
        figures={"label": key, "current": 20, "usual": 5, "reason": key},
        positive=positive,
        impact=impact,
    )


def test_ranking_caps_good_news_and_folds_reason_spikes_into_escalation():
    found = [
        _candidate("metric_shift", "escalated_rate", "high"),
        _candidate("reason_spike", "billing"),
        _candidate("best_day", "ai_resolved_rate", "info", positive=True),
        _candidate("best_day", "volume", "info", positive=True),
        _candidate("cost_trend", "credits"),
    ]

    picked = scoring.rank(found, max_items=6, yesterday=set())

    kinds = [c.kind for c in picked]
    assert "reason_spike" not in kinds
    escalation = next(c for c in picked if c.key == "escalated_rate")
    assert any("billing" in d["text"] for d in escalation.drivers)
    assert sum(c.positive for c in picked) <= len(picked) // 2
    assert picked[0].key == "escalated_rate"


def test_a_repeat_from_yesterday_ranks_lower():
    first = _candidate("metric_shift", "abandoned_rate")
    second = _candidate("metric_shift", "avg_handle_seconds")

    picked = scoring.rank(
        [first, second], max_items=6, yesterday={"metric_shift:abandoned_rate"}
    )

    assert picked[0].key == "avg_handle_seconds"


# Explanations ---------------------------------------------------------------------


class _FakeModel:
    def __init__(self, card):
        self.card = card

    def with_structured_output(self, *_args, **_kwargs):
        return self

    async def ainvoke(self, _messages):
        return {"raw": None, "parsed": self.card}


async def test_a_card_with_a_figure_it_was_not_given_keeps_the_plain_words():
    candidate = _candidate("metric_shift", "abandoned_rate")
    candidate.summary = "Abandonment 20% against a usual 5%."
    made_up = narrative.CardText(headline="Abandonment hit 37%", summary="Up a lot.")
    grounded = narrative.CardText(
        headline="Abandonment up to 20%", summary="20% against a usual 5%."
    )

    bad = await narrative.explain(candidate, model_factory=lambda: _FakeModel(made_up))
    good = await narrative.explain(
        candidate, model_factory=lambda: _FakeModel(grounded)
    )

    assert bad.explained is False
    assert bad.text["summary"] == "Abandonment 20% against a usual 5%."
    assert good.explained is True
    assert good.text["headline"] == "Abandonment up to 20%"


# Viewers, delivery and idempotency ------------------------------------------------


async def _built_digest():
    owner, template = await _organisation()
    day = _day()
    await _plant_abandonment(template, day)
    await _plant_cost_jump(owner.organisation_id, day)
    digest = await pipeline.build_digest(
        owner.organisation_id, day, model_factory=_no_model
    )
    assert digest is not None

    return owner, digest


async def test_each_viewer_sees_only_the_cards_their_role_allows():
    owner, digest = await _built_digest()
    org = await owner.organisation.__class__.objects.aget(id=owner.organisation_id)
    supervisor = await factories.MembershipFactory.create(
        organisation=org, role=Role.SUPERVISOR
    )
    finance = await factories.MembershipFactory.create(
        organisation=org, role=Role.FINANCE_APPROVER
    )
    query = f"/insights/daily?date={digest.date.isoformat()}"

    seen = {}
    for member in (owner, supervisor, finance):
        response = await (await _client(member)).get(_url(member, query))
        assert response.status_code == 200, response.content
        seen[member.role] = {item["kind"] for item in response.json()["items"]}

    assert "cost_trend" in seen["owner"] and "metric_shift" in seen["owner"]
    assert "cost_trend" not in seen["supervisor"]
    assert "metric_shift" in seen["supervisor"]
    assert seen["finance"] == {"cost_trend"}


async def test_delivery_sends_each_person_their_cards_once():
    owner, digest = await _built_digest()
    org = await owner.organisation.__class__.objects.aget(id=owner.organisation_id)
    supervisor = await factories.MembershipFactory.create(
        organisation=org, role=Role.SUPERVISOR
    )
    # An agent isn't in the audience.
    agent = await factories.MembershipFactory.create(organisation=org, role=Role.AGENT)

    from apps.assistant.insights import delivery

    first = await delivery.deliver(digest)
    second = await delivery.deliver(digest)

    assert first == 2 and second == 0
    inbox = NotificationInboxItem.objects.filter(organisation_id=org.id)
    users = {row.user_id async for row in inbox}
    assert users == {owner.user_id, supervisor.user_id}
    assert agent.user_id not in users
    item = await inbox.afirst()
    assert item is not None and item.payload["event_type"] == "assistant.insight.ready"


async def test_building_the_same_day_twice_does_nothing_the_second_time():
    owner, digest = await _built_digest()
    count = await InsightItem.objects.filter(insight=digest).acount()

    again = await pipeline.build_digest(
        owner.organisation_id, digest.date, model_factory=_no_model
    )

    assert again is None
    assert await InsightItem.objects.filter(insight=digest).acount() == count

    assert (
        await DailyInsight.objects.filter(
            organisation_id=owner.organisation_id
        ).acount()
        == 1
    )


async def test_dispatch_runs_due_organisations_once():
    owner, template = await _organisation(run_at_local=time(0, 0))

    first = await dispatch.dispatch_due()
    second = await dispatch.dispatch_due()

    assert first == 1 and second == 0
    digest = await DailyInsight.objects.aget(organisation_id=owner.organisation_id)
    assert digest.status == DailyInsight.Status.READY
    assert digest.delivered_at is not None


# Feedback -----------------------------------------------------------------------


def test_feedback_steps():
    assert feedback.next_steps(0, shown=10, useful=1, not_useful=4) == 1
    assert feedback.next_steps(2, shown=10, useful=0, not_useful=5) == 2
    assert feedback.next_steps(0, shown=2, useful=4, not_useful=0) == -1
    assert feedback.next_steps(0, shown=10, useful=4, not_useful=0) == 0
    assert feedback.next_steps(0, shown=10, useful=0, not_useful=2) == 0


async def test_not_useful_votes_make_a_detector_stricter_with_a_note():
    owner, digest = await _built_digest()
    item = await InsightItem.objects.filter(
        insight=digest, kind="metric_shift"
    ).afirst()
    assert item is not None
    org = await owner.organisation.__class__.objects.aget(id=owner.organisation_id)
    voters = [owner] + [
        await factories.MembershipFactory.create(organisation=org, role=Role.ADMIN)
        for _ in range(2)
    ]
    for voter in voters:
        response = await (await _client(voter)).post(
            _url(voter, f"/insights/items/{item.id}/feedback"),
            json={"useful": False, "reason": "already_knew"},
        )
        assert response.status_code == 200, response.content

    config = await InsightConfig.objects.aget(organisation_id=owner.organisation_id)
    adjustments = await feedback.adjust(config)

    assert adjustments["metric_shift"]["steps"] == 1
    assert "fewer" in adjustments["metric_shift"]["note"]
    await item.arefresh_from_db()
    assert item.not_useful_count == 3
    response = await (await _client(owner)).get(_url(owner, "/insights/config"))
    assert response.json()["notes"][0]["kind"] == "metric_shift"


# Settings -----------------------------------------------------------------------


async def test_only_owners_and_admins_change_the_settings_and_changes_are_audited():
    owner, _template = await _organisation()
    org = await owner.organisation.__class__.objects.aget(id=owner.organisation_id)
    supervisor = await factories.MembershipFactory.create(
        organisation=org, role=Role.SUPERVISOR
    )
    admin = await factories.MembershipFactory.create(organisation=org, role=Role.ADMIN)

    body = {
        "enabled": True,
        "run_at_local": "07:15",
        "timezone": ZONE,
        "days": "weekdays",
        "focus": ["metric_shift", "cost_trend"],
        "sensitivity": "quieter",
        "max_items": 4,
        "audience_roles": ["owner", "admin"],
        "delivery": {"inbox": ["owner"], "email": [], "push": ["owner"]},
    }

    denied = await (await _client(supervisor)).get(_url(supervisor, "/insights/config"))
    denied_put = await (await _client(supervisor)).put(
        _url(supervisor, "/insights/config"), json=body
    )
    saved = await (await _client(admin)).put(_url(admin, "/insights/config"), json=body)

    assert denied.status_code == 403 and denied_put.status_code == 403
    assert saved.status_code == 200, saved.content
    assert saved.json()["run_at_local"] == "07:15"
    assert saved.json()["focus"] == ["metric_shift", "cost_trend"]
    assert await AuditEvent.objects.filter(
        organisation_id=org.id, action="assistant.insights.config_updated"
    ).aexists()
    bad_zone = await (await _client(admin)).put(
        _url(admin, "/insights/config"), json=body | {"timezone": "Mars/Base"}
    )
    assert bad_zone.status_code in (400, 422)


async def test_previews_are_limited_to_three_a_day_and_never_sent():
    owner, template = await _organisation()
    await _plant_abandonment(template, _day())
    client = await _client(owner)

    answers = [await client.post(_url(owner, "/insights/preview")) for _ in range(4)]

    assert [a.status_code for a in answers[:3]] == [200, 200, 200]
    assert answers[3].status_code == 400
    assert answers[0].json()["preview"] is True
    assert not await NotificationInboxItem.objects.filter(
        organisation_id=owner.organisation_id
    ).aexists()
