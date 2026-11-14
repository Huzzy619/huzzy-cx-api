"""AST guard for the async-first conventions in docs/architecture.md.

Fails (exit 1) when:

- a Ninja handler is a sync ``def``;
- ``transaction.atomic`` or ``on_commit`` appears inside an ``async def``;
- ``sync_to_async`` wraps anything not in ``SYNC_TO_ASYNC_ALLOWED``;
- a blocking HTTP call or ``time.sleep`` appears inside an ``async def``;
- a test imports ``django.test.Client`` outside ``TEST_CLIENT_ALLOWED``.

Usage: ``uv run python scripts/check_async_conventions.py [paths...]``
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("apps", "config", "workers", "testkit", "tests", "temporal_worker")

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "api_operation"}

# (file, wrapped callable) pairs: blocking third-party clients with no async API.
SYNC_TO_ASYNC_ALLOWED = {
    ("apps/common/db.py", "atomic_fn"),
    ("apps/interactions/services/artifacts.py", "_object_exists"),  # boto3
    ("apps/interactions/services/artifacts.py", "_put_transcript_json"),  # boto3
    ("apps/interactions/services/artifacts.py", "_read_transcript_text"),  # boto3
    ("apps/interactions/services/artifacts.py", "_presign"),  # boto3
    ("apps/messaging/services/media.py", "_upload"),  # boto3
    ("apps/developer/services/dispatch.py", "provider.ensure_application"),  # Svix
    ("apps/developer/views/portal.py", "provider.portal_session"),  # Svix
    ("apps/integrations/knowledge.py", "self._search"),  # pymilvus gRPC
    ("apps/identity/services/registration.py", "make_password"),  # CPU-bound hash
    ("apps/notifications/messaging/email/handlers/base_sender.py", "render_email"),
    # Celery publishes to the broker synchronously.
    ("apps/billing/views/webhooks.py", "process_lago_webhook.delay"),
    ("apps/billing/views/paystack_webhooks.py", "process_paystack_webhook.delay"),
    ("apps/notifications/services/starter.py", "dispatch_notification.delay"),
    ("apps/notifications/messaging/notifications/manager.py", "deliver_message.delay"),
    ("apps/voice_agents/services/sessions.py", "verify_recording_object.apply_async"),
}

# Plain Django views (dj-control-room panels), not Ninja operations.
TEST_CLIENT_ALLOWED = {"tests/test_dcr_panels.py", "tests/test_backoffice.py"}
TEST_CLIENT_HINT = "use testkit.client.AuthenticatedTestAsyncClient"

BLOCKING_CALLS = {
    ("httpx", "get"),
    ("httpx", "post"),
    ("httpx", "put"),
    ("httpx", "patch"),
    ("httpx", "delete"),
    ("httpx", "head"),
    ("httpx", "options"),
    ("httpx", "request"),
    ("httpx", "stream"),
    ("httpx", "Client"),
    ("time", "sleep"),
}


def is_test_file(rel: str) -> bool:
    parts = Path(rel).parts
    return (
        "tests" in parts
        or parts[0] == "testkit"
        or Path(rel).name.startswith("test_")
        or Path(rel).name == "conftest.py"
    )


def dotted(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # pragma: no cover - defensive
        return ""


def async_body_nodes(fn: ast.AsyncFunctionDef) -> Iterator[ast.AST]:
    """Nodes executed on the event loop: skips nested sync defs and classes."""
    skipped = ast.FunctionDef | ast.Lambda | ast.ClassDef
    stack: list[ast.AST] = [node for node in fn.body if not isinstance(node, skipped)]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(
            child
            for child in ast.iter_child_nodes(node)
            if not isinstance(child, skipped)
        )


def is_atomic_ref(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr == "on_commit" or (
            node.attr == "atomic" and dotted(node.value) == "transaction"
        )
    if isinstance(node, ast.Name):
        return node.id in {"atomic", "on_commit"}
    return False


def is_handler_decorator(decorator: ast.AST) -> bool:
    if not isinstance(decorator, ast.Call):
        return False
    func = decorator.func
    if not isinstance(func, ast.Attribute) or func.attr not in HTTP_METHODS:
        return False
    owner = dotted(func.value)
    return owner == "api" or owner.endswith("router")


def check_file(path: Path) -> list[str]:
    return check_source(path.relative_to(ROOT).as_posix(), path.read_text())


def check_source(rel: str, source: str) -> list[str]:
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError as exc:
        return [f"{rel}:{exc.lineno}: [syntax] {exc.msg}"]
    test_file = is_test_file(rel)
    errors: list[str] = []

    def report(node: ast.AST, rule: str, message: str) -> None:
        errors.append(f"{rel}:{getattr(node, 'lineno', 0)}: [{rule}] {message}")

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and not test_file:
            if any(is_handler_decorator(d) for d in node.decorator_list):
                report(node, "sync-handler", f"Ninja handler {node.name} is sync")

        if isinstance(node, ast.AsyncFunctionDef):
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Call):
                    decorator = decorator.func
                if is_atomic_ref(decorator):
                    report(node, "atomic-in-async", f"{node.name} is atomic")
            for inner in async_body_nodes(node):
                if is_atomic_ref(inner) and not isinstance(
                    getattr(inner, "ctx", None), ast.Store
                ):
                    report(
                        inner,
                        "atomic-in-async",
                        f"{dotted(inner)} inside async {node.name}; "
                        "move it into an @atomic_core function",
                    )
                if isinstance(inner, ast.Call) and isinstance(
                    inner.func, ast.Attribute
                ):
                    key = (dotted(inner.func.value), inner.func.attr)
                    if key in BLOCKING_CALLS:
                        report(
                            inner,
                            "blocking-in-async",
                            f"{dotted(inner.func)} blocks the event loop "
                            f"in {node.name}",
                        )

        if (
            isinstance(node, ast.Call)
            and dotted(node.func).split(".")[-1] == "sync_to_async"
            and not test_file
        ):
            wrapped = dotted(node.args[0]) if node.args else ""
            if (rel, wrapped) not in SYNC_TO_ASYNC_ALLOWED:
                report(
                    node,
                    "sync-to-async",
                    f"sync_to_async({wrapped}): use the async ORM/client, "
                    "an @atomic_core function, or add a justified allowlist entry",
                )

        if test_file and rel not in TEST_CLIENT_ALLOWED:
            if isinstance(node, ast.ImportFrom) and node.module == "django.test":
                if any(alias.name == "Client" for alias in node.names):
                    report(node, "test-client", TEST_CLIENT_HINT)
            if isinstance(node, ast.Attribute) and dotted(node) == "django.test.Client":
                report(node, "test-client", TEST_CLIENT_HINT)
    return errors


def iter_files(args: list[str]) -> Iterator[Path]:
    roots = [ROOT / arg for arg in args] if args else [ROOT / d for d in SCAN_DIRS]
    for root in roots:
        if root.is_file():
            yield root
            continue
        for path in sorted(root.rglob("*.py")):
            if "migrations" in path.parts or ".venv" in path.parts:
                continue
            yield path


def main(argv: list[str]) -> int:
    errors = [error for path in iter_files(argv) for error in check_file(path)]
    for error in errors:
        print(error)
    if errors:
        print(f"\n{len(errors)} async convention violation(s).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
