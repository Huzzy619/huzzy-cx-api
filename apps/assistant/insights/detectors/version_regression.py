"""An AI agent version published in the last week doing worse than the
version before it, on escalation or AI resolution."""

from datetime import timedelta

from apps.assistant.insights.candidate import MIN_VOLUME, Candidate, Window
from apps.assistant.insights.detectors.common import pct
from apps.interactions.analytics import metrics
from apps.voice_agents.models import VoiceAgentVersion

# Points of change that matter at Balanced; scaled by the threshold.
MIN_POINTS = 5.0


async def detect(window: Window) -> list[Candidate]:
    since = window.frm - timedelta(days=6)
    published = VoiceAgentVersion.objects.filter(
        voice_agent__organisation_id=window.organisation_id,
        status=VoiceAgentVersion.Status.PUBLISHED,
        published_at__gte=since,
        published_at__lt=window.to,
    ).select_related("voice_agent")

    found = []
    async for version in published:
        candidate = await _compare(window, version)
        if candidate is not None:
            found.append(candidate)

    return found


async def _compare(window: Window, version) -> Candidate | None:
    """Whether a newly published agent version does worse than the one before.

    Compares the time since publishing with the seven days before it. Both need
    enough conversations. Only the measure that got worse the most is reported.
    """

    assert version.published_at is not None
    agent = version.voice_agent
    after = await metrics.by_version(
        window.organisation_id,
        version.published_at,
        window.to,
        voice_agent_id=agent.id,
    )

    before = await metrics.by_version(
        window.organisation_id,
        version.published_at - timedelta(days=7),
        version.published_at,
        voice_agent_id=agent.id,
    )

    new = next((row for row in after if row["version_id"] == str(version.id)), None)
    old = next((row for row in before if row["version_id"] != str(version.id)), None)
    if new is None or old is None:
        return None
    if min(new["conversations"], old["conversations"]) < MIN_VOLUME:
        return None

    needed = MIN_POINTS * window.threshold("version_regression") / 2.5
    worse = []
    for key, label, bad_when in (
        ("escalated_rate", "escalation", "up"),
        ("ai_resolved_rate", "AI resolution", "down"),
    ):
        if new[key] is None or old[key] is None:
            continue

        change = new[key] - old[key]
        if abs(change) >= needed and (change > 0) == (bad_when == "up"):
            worse.append((key, label, change))

    if not worse:
        return None

    key, label, change = max(worse, key=lambda item: abs(item[2]))
    published = f"{version.published_at:%a %d %b %H:%M}"

    return Candidate(
        kind="version_regression",
        key=f"{agent.id}:{version.version}",
        severity="high" if abs(change) >= 2 * needed else "medium",
        headline=f"{agent.name} v{version.version}: {label} worse since publish",
        summary=(
            f"Since v{version.version} was published ({published}), {label} is "
            f"{pct(new[key])} against {pct(old[key])} for v{old['version']}, over "
            f"{new['conversations']:,} and {old['conversations']:,} conversations."
        ),
        figures={
            "metric": key,
            "label": label,
            "current": new[key],
            "usual": old[key],
            "change": round(change, 1),
            "unit": "pts",
            "version": version.version,
            "previous_version": old["version"],
            "conversations": new["conversations"],
        },
        drivers=[
            {
                "text": f"v{version.version} was published {published}.",
                "evidence": {
                    "voice_agent_id": str(agent.id),
                    "version": version.version,
                },
            }
        ],
        actions=[
            {
                "text": f"Compare v{version.version} with v{old['version']}",
                "question": (
                    f"Why is {agent.name} v{version.version} doing worse than "
                    f"v{old['version']}?"
                ),
            },
            {
                "text": "Draft a prompt fix for review in Agent Studio",
                "question": (
                    f"Draft a prompt change for {agent.name} to fix what got worse "
                    f"in v{version.version}"
                ),
                "plan": True,
            },
        ],
        impact=new["conversations"] * abs(change) / 100,
        z=round(abs(change) / MIN_POINTS * 2.5, 2),
    )
