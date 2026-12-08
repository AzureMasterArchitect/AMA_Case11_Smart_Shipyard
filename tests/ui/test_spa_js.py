"""The SPA's JavaScript unit tests (tests/ui/js/*.test.mjs, node:test); skipped when Node.js is not installed."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

JS_TESTS = sorted((Path(__file__).parent / "js").glob("*.test.mjs"))
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
@pytest.mark.parametrize("script", JS_TESTS, ids=[path.name for path in JS_TESTS])
def test_spa_javascript_unit_tests(script: Path) -> None:
    """Covers: FR-14, NFR-03 (VAL-U15)."""
    result = subprocess.run(
        [str(NODE), "--test", str(script)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        cwd=script.parent,
    )

    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-2000:]


def test_javascript_tests_are_collected() -> None:
    """Covers: NFR-09 (VAL-U15)."""
    assert {path.name for path in JS_TESTS} >= {"sse.test.mjs", "format.test.mjs"}
