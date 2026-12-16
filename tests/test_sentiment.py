"""Sentiment test chỉ dùng client giả — tuyệt đối không gọi API thật."""

import json
from datetime import date
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from vnsignal.sentiment import (
    NO_NEWS,
    SCORED,
    UNSCORED,
    OUTPUT_SCHEMA,
    SentimentError,
    confidence_adjustment,
    make_client,
    run_sentiment,
    summarize_sentiment,
    validate_output,
)
from vnsignal.storage import FileStore

CONFIG = {"sentiment": {"model": "claude-haiku-5-5", "effort": "low", "lookback_days": 7, "max_items_per_call": 20}}
AS_OF = date(2026, 12, 14)
FAKE_KEY = "sk-test-không-phải-key-thật"


def _store(tmp_path, n=2):
    store = FileStore(tmp_path)
    news = [{"id": f"n{i}", "newsTitle": f"FPT tin {i}", "publicDate": f"2026-12-1{i}T09:00:00"} for i in range(n)]
    news.append({"id": "old", "newsTitle": "tin cũ", "publicDate": "2026-10-01T09:00:00"})
    store.merge_news("FPT", news)
    return store


class FakeMessages:
    def __init__(self, text=None, exc=None, stop_reason="end_turn"):
        self.text, self.exc, self.stop_reason, self.calls = text, exc, stop_reason, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc:
            raise self.exc
        ids = [row["id"] for row in json.loads(kwargs["messages"][0]["content"].split("\n", 2)[2])]
        text = self.text if self.text is not None else json.dumps(
            {"items": [{"id": i, "score": 0.5, "label": "tích cực", "reason": "lợi nhuận tăng"} for i in ids]}
        )
        return SimpleNamespace(stop_reason=self.stop_reason, content=[SimpleNamespace(type="text", text=text)])


def _factory(messages):
    return lambda: SimpleNamespace(messages=messages)


def _status_error(cls, code):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("boom", response=httpx2.Response(code, request=request), body=None)


def test_request_uses_pinned_model_effort_low_and_json_schema(tmp_path):
    fake = FakeMessages()
    result = run_sentiment("FPT", _store(tmp_path), CONFIG, AS_OF, _factory(fake))
    call = fake.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["output_config"]["effort"] == "low"
    assert call["output_config"]["format"] == {"type": "json_schema", "schema": OUTPUT_SCHEMA}
    assert "old" not in call["messages"][0]["content"]  # ngoài cửa sổ 7 ngày
    assert result["status"] == SCORED and result["score"] == 0.5


def test_scored_items_are_not_rescored(tmp_path):
    store = _store(tmp_path)
    run_sentiment("FPT", store, CONFIG, AS_OF, _factory(FakeMessages()))
    again = FakeMessages()
    run_sentiment("FPT", store, CONFIG, AS_OF, _factory(again))
    assert again.calls == []


def test_missing_key_marks_unscored_with_warning(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(SentimentError):
        make_client()
    result = run_sentiment("FPT", _store(tmp_path), CONFIG, AS_OF)  # factory thật → thiếu key
    assert result["status"] == UNSCORED
    assert "thiếu ANTHROPIC_API_KEY" in result["warning"]


@pytest.mark.parametrize(
    "exc, phrase",
    [
        (_status_error(anthropic.RateLimitError, 429), "hết hạn mức"),
        (_status_error(anthropic.AuthenticationError, 401), "hết hạn (HTTP 401)"),
        (_status_error(anthropic.InternalServerError, 500), "HTTP 500"),
        (anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x.invalid")), "kết nối"),
    ],
)
def test_api_errors_mark_unscored(tmp_path, exc, phrase):
    result = run_sentiment("FPT", _store(tmp_path), CONFIG, AS_OF, _factory(FakeMessages(exc=exc)))
    assert result["status"] == UNSCORED
    assert phrase in result["warning"]
    assert "boom" not in result["warning"]


@pytest.mark.parametrize(
    "text, stop, phrase",
    [
        ("không phải json", "end_turn", "JSON trả về không hợp lệ"),
        (json.dumps({"items": [{"id": "n0", "score": 5, "label": "tích cực", "reason": ""}]}), "end_turn", "ngoài khoảng"),
        (json.dumps({"x": 1}), "end_turn", "sai cấu trúc"),
        ("{}", "refusal", "refusal"),
        ("{", "max_tokens", "max_tokens"),
    ],
)
def test_invalid_output_marks_unscored(tmp_path, text, stop, phrase):
    store = _store(tmp_path)
    result = run_sentiment("FPT", store, CONFIG, AS_OF, _factory(FakeMessages(text=text, stop_reason=stop)))
    assert result["status"] == UNSCORED and phrase in result["warning"]
    saved = summarize_sentiment("FPT", store, CONFIG, AS_OF)
    assert saved["status"] == UNSCORED and saved["warning"]


def test_unexpected_exception_does_not_crash(tmp_path):
    result = run_sentiment("FPT", _store(tmp_path), CONFIG, AS_OF, _factory(FakeMessages(exc=KeyError("x"))))
    assert result["status"] == UNSCORED and "KeyError" in result["warning"]


def test_secret_never_written_or_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    store = _store(tmp_path)
    exc = _status_error(anthropic.AuthenticationError, 401)
    result = run_sentiment("FPT", store, CONFIG, AS_OF, _factory(FakeMessages(exc=exc)))
    files = "".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.json"))
    assert FAKE_KEY not in files and FAKE_KEY not in json.dumps(result, ensure_ascii=False)


def test_no_news_status(tmp_path):
    store = FileStore(tmp_path)
    fake = FakeMessages()
    assert run_sentiment("FPT", store, CONFIG, AS_OF, _factory(fake))["status"] == NO_NEWS
    assert fake.calls == []


def test_validate_rejects_missing_ids():
    with pytest.raises(SentimentError, match="thiếu kết quả"):
        validate_output({"items": []}, {"a"})


def test_adjustment_bounded_and_never_changes_direction():
    scored = {"status": SCORED, "score": 1.0}
    assert confidence_adjustment("MUA", scored) == 10
    assert confidence_adjustment("BÁN", scored) == -10
    assert confidence_adjustment("BÁN", {"status": SCORED, "score": -0.8}) == 8
    assert confidence_adjustment("GIỮ", {"status": SCORED, "score": -0.5}, composite=-0.2) == 5
    assert confidence_adjustment("GIỮ", {"status": SCORED, "score": -0.5}, composite=0.2) == -5
    assert confidence_adjustment("GIỮ", {"status": SCORED, "score": -0.5}, composite=0.0) == 0
    assert confidence_adjustment("MUA", {"status": UNSCORED, "score": None}) == 0
    for s in (-1, -0.3, 0, 0.3, 1):
        for action in ("MUA", "BÁN", "GIỮ"):
            assert -10 <= confidence_adjustment(action, {"status": SCORED, "score": s}) <= 10
