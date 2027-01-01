"""Guard: async ORM methods must be awaited.

`if not Model.objects.filter(...).aexists():` (no `await`) is always False because
a coroutine is truthy, which silently disabled a tenant-isolation check in the
Temporal bridge. This scans application code for any async ORM call that is
neither awaited, returned, nor handed to a scheduler.
"""

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
ASYNC_ORM = {
    "aexists",
    "acount",
    "afirst",
    "alast",
    "aget",
    "acreate",
    "aupdate",
    "adelete",
    "asave",
    "arefresh_from_db",
    "aget_or_create",
    "aupdate_or_create",
    "abulk_create",
    "aaggregate",
    "aearliest",
    "alatest",
    "ain_bulk",
    "acontains",
}
SCHEDULERS = {
    "gather",
    "create_task",
    "wait_for",
    "async_to_sync",
    "ensure_future",
    "shield",
}
SKIP_PARTS = {".venv", "migrations", "node_modules", "tests", "testkit", "__pycache__"}


def _unawaited(path: Path) -> list[str]:
    source = path.read_text()
    tree = ast.parse(source)
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in ASYNC_ORM:
            continue

        parent = parents.get(node)
        # A lambda's body is its return value (e.g. a thunk handed to a guard).
        if isinstance(parent, (ast.Await, ast.Return, ast.Lambda)):
            continue

        if (
            isinstance(parent, ast.Call)
            and getattr(parent.func, "attr", getattr(parent.func, "id", ""))
            in SCHEDULERS
        ):
            continue

        found.append(f"{path.relative_to(ROOT)}:{node.lineno}")

    return found


def test_async_orm_calls_are_awaited():
    offenders = []
    for path in ROOT.rglob("*.py"):
        if SKIP_PARTS & set(path.relative_to(ROOT).parts):
            continue
        try:
            offenders += _unawaited(path)
        except SyntaxError:
            continue

    assert not offenders, "Un-awaited async ORM calls:\n" + "\n".join(offenders)
