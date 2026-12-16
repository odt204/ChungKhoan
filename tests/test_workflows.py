import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows"
PINNED = {
    "actions/checkout": "v7.0.1",
    "actions/setup-python": "v7.1.0",
    "actions/upload-pages-artifact": "v5.0.0",
    "actions/deploy-pages": "v5.0.1",
}


def _load(name):
    text = (WF / f"{name}.yml").read_text(encoding="utf-8")
    return text, yaml.safe_load(text)


def _triggers(doc):
    return doc.get("on", doc.get(True))  # PyYAML đọc khóa `on` thành True


@pytest.mark.parametrize("name", ["daily", "intraday", "smoke"])
def test_workflow_basics(name):
    text, doc = _load(name)
    assert "workflow_dispatch" in _triggers(doc)
    for action, version in re.findall(r"uses:\s*([\w./-]+)@(\S+)", text):
        assert PINNED.get(action) == version, (action, version)
    assert "gh secret" not in text
    assert "failure()" in text and "notify-failure" in text


@pytest.mark.parametrize("name", ["daily", "intraday"])
def test_deploy_shares_pages_concurrency_and_secrets_from_env(name):
    text, doc = _load(name)
    deploy = doc["jobs"]["deploy"]
    assert deploy["concurrency"]["group"] == "pages"
    assert deploy["concurrency"]["cancel-in-progress"] is False
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}
    first = next(iter(doc["jobs"].values()))
    assert first["concurrency"]["group"] == "vnsignal-data"
    assert "${{ secrets.TELEGRAM_BOT_TOKEN }}" in text
    assert not re.search(r"(?i)(token|key|capital)\s*:\s*['\"]?[A-Za-z0-9:_-]{12,}", text.replace("${{", ""))


def test_intraday_deploys_only_on_new_alerts():
    _, doc = _load("intraday")
    assert doc["jobs"]["deploy"]["if"] == "${{ needs.check.outputs.new_alerts == 'true' }}"
    steps = doc["jobs"]["check"]["steps"]
    upload = next(s for s in steps if "upload-pages-artifact" in str(s.get("uses", "")))
    assert "new_alerts == 'true'" in upload["if"]


def test_schedule_is_only_fallback_comment():
    text, _ = _load("daily")
    assert "fallback" in text and "cron-job.org" in text
