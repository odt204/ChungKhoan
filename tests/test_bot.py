"""Chạy test Worker JS (node:test) từ pytest. Không gọi mạng; bỏ qua nếu máy không có Node."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="cần Node.js để chạy test bot Worker")
def test_worker_node_suite():
    result = subprocess.run(
        ["node", "--test", "--test-reporter=tap", str(ROOT / "tests" / "bot" / "worker.test.mjs")],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "# fail 0" in result.stdout
