"""What the production image installs. Conversion and dev tools stay out."""

import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

LOCK = Path(__file__).resolve().parents[3] / "uv.lock"
PROJECT = "huzzy-cx-api"
BANNED = {
    "torch",
    "torchvision",
    "triton",
    "transformers",
    "pyright",
    "pre-commit",
    "testcontainers",
    "django-types",
}
BANNED_PREFIXES = ("nvidia-", "cuda-", "docling")


def runtime_packages() -> set[str]:
    """Everything ``uv sync --no-dev`` can install, following extras."""

    packages = {row["name"]: row for row in tomllib.loads(LOCK.read_text())["package"]}
    pending: list[tuple[str, frozenset[str]]] = [(PROJECT, frozenset())]
    visited: set[tuple[str, frozenset[str]]] = set()

    while pending:
        name, extras = pending.pop()
        if (name, extras) in visited:
            continue

        visited.add((name, extras))
        row = packages[name]
        dependencies = list(row.get("dependencies", []))
        for extra in extras:
            dependencies += row.get("optional-dependencies", {}).get(extra, [])

        pending += [
            (item["name"], frozenset(item.get("extra", []))) for item in dependencies
        ]

    return {name for name, _ in visited}


def test_the_walk_sees_real_dependencies():
    assert {"django", "psycopg-pool", "celery"} <= runtime_packages()


def test_no_conversion_gpu_or_developer_packages_ship():
    unwanted = {
        name
        for name in runtime_packages()
        if name in BANNED or name.startswith(BANNED_PREFIXES)
    }
    assert unwanted == set()
