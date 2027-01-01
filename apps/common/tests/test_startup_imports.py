"""Heavy libraries load when first used, not when the API starts."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
LAZY = ["langchain", "langchain_core", "langsmith", "torch", "docling", "pymilvus"]

_STARTUP = f"""
import json, sys
import django
django.setup()
from config.asgi import application
import config.urls
print(json.dumps([name for name in {LAZY!r} if name in sys.modules]))
"""


def test_starting_the_api_loads_none_of_the_lazy_libraries():
    # A fresh interpreter: the test process has already imported everything.
    completed = subprocess.run(
        [sys.executable, "-c", _STARTUP],
        cwd=ROOT,
        env={**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.test"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr[-2000:]
    assert json.loads(completed.stdout.strip().splitlines()[-1]) == []
