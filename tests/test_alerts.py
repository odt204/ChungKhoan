import json
from datetime import datetime

import pytest
import requests

from vnsignal import alerts, cli, telegram
from vnsignal.storage import FileStore
from vnsignal.summary import VN_TZ

FAKE_TOKEN = "123456:FAKE-token-for-tests"


def _summary(action="GIỮ", date="2026-12-14", sl=90.0, tp=120.0):
    return {
        "session_date": date,
        "warnings": [],
        "tickers": {
            "FPT": {
                "ticker": "FPT", "action": action, "session_date": date, "close": 100.0, "change_pct": 0.01,
                "confidence": 60, "confidence_label": "Trung bình", "advice": "Gợi ý", "reasons": ["lý do"],
                "stop_loss": sl, "take_profit": tp, "sentiment": {"status": "chưa chấm"},
            }
        },
    }


class Outbox(list):
    def __call__(self, text):
        self.append(text)


def test_first_run_initializes_then_digest_once(tmp_path):
    store, out = FileStore(tmp_path), Outbox()
    assert alerts.run_eod_alerts(_summary(), store, out) == {"changes": 0, "digest": 1}
    assert len(out) == 1 and "tổng kết phiên 2026-12-14" in out[0] and "Sentiment chưa chấm" in out[0]
    assert alerts.run_eod_alerts(_summary(), store, out) == {"changes": 0, "digest": 0}
    assert len(out) == 1  # không gửi trùng
    state = json.loads((tmp_path / "alert_state.json").read_text(encoding="utf-8"))
    assert state["digest_sent"] == "2026-12-14"


def test_signal_change_alert(tmp_path):
    store, out = FileStore(tmp_path), Outbox()
    alerts.run_eod_alerts(_summary("GIỮ"), store, out)
    result = alerts.run_eod_alerts(_summary("MUA", "2026-12-15"), store, out)
    assert result == {"changes": 1, "digest": 1}
    assert "GIỮ → MUA" in out[1]
    alerts.run_eod_alerts(_summary("MUA", "2026-12-15"), store, out)
    assert len(out) == 3


def test_failed_send_does_not_mark_digest_sent(tmp_path):
    store = FileStore(tmp_path)

    def broken(_):
        raise telegram.TelegramError("down")

    with pytest.raises(telegram.TelegramError):
        alerts.run_eod_alerts(_summary(), store, broken)
    assert alerts.load_state(store)["digest_sent"] is None


def test_intraday_sl_tp_once_per_day_and_skip_sell(tmp_path):
    store, out = FileStore(tmp_path), Outbox()
    quote = {"FPT": {"price": 89.0, "high": 101.0, "low": 88.0, "volume": 1, "time": "10:15"}}
    assert alerts.run_intraday_alerts(_summary(), quote, store, "2026-12-15", out) == ["FPT"]
    assert "chạm cắt lỗ SL" in out[0] and "không đặt lệnh" in out[0]
    assert alerts.run_intraday_alerts(_summary(), quote, store, "2026-12-15", out) == []
    assert alerts.run_intraday_alerts(_summary(), quote, store, "2026-12-16", out) == ["FPT"]
    store2, out2 = FileStore(tmp_path / "b"), Outbox()
    assert alerts.run_intraday_alerts(_summary("BÁN"), quote, store2, "2026-12-15", out2) == []
    no_hit = {"FPT": {"price": 100.0, "high": 101.0, "low": 99.0, "volume": 1}}
    assert alerts.run_intraday_alerts(_summary(), no_hit, store2, "2026-12-15", out2) == []


def test_in_session_uses_vietnam_clock():
    cfg = {"intraday": {"session_start": "09:00", "session_end": "15:00"}}
    assert alerts.in_session(datetime(2026, 12, 15, 10, 0, tzinfo=VN_TZ), cfg)
    assert not alerts.in_session(datetime(2026, 12, 15, 15, 30, tzinfo=VN_TZ), cfg)
    assert not alerts.in_session(datetime(2026, 12, 19, 10, 0, tzinfo=VN_TZ), cfg)  # thứ Bảy


def test_mask_and_scrub(monkeypatch):
    url = f"https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage"
    assert FAKE_TOKEN not in telegram.mask(url)
    assert "/bot***/sendMessage" in telegram.mask(url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic-key-xyz")
    msg = alerts.error_message("news", RuntimeError("key fake-anthropic-key-xyz lộ"))
    assert "fake-anthropic-key-xyz" not in msg and "***" in msg


def test_send_errors_are_masked(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")

    class Boom:
        def post(self, url, **kwargs):
            raise requests.ConnectionError(f"failed to reach {url}")

    with pytest.raises(telegram.TelegramError) as info:
        telegram.send("hi", session=Boom())
    assert FAKE_TOKEN not in str(info.value)

    class Ok:
        def __init__(self):
            self.calls = []

        def post(self, url, data, **kwargs):
            self.calls.append(data)
            return type("R", (), {"status_code": 200, "json": lambda self: {"ok": True}})()

    ok = Ok()
    assert telegram.send("a\n" * 3000, session=ok) == 2
    assert all(c["chat_id"] == "42" and len(c["text"]) <= telegram.MAX_LEN for c in ok.calls)


def test_send_without_credentials(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    with pytest.raises(telegram.TelegramError, match="chưa cấu hình"):
        telegram.send("x")


def test_failed_step_notifies_and_skips_dependents(monkeypatch):
    sent = []
    monkeypatch.setattr(cli, "notify", lambda text: sent.append(text) or True)
    ran = []

    def bad():
        raise ValueError("hỏng")

    failed = cli.run_steps([("fetch", lambda: ran.append("fetch")), ("build", bad), ("alert", lambda: ran.append("alert"))])
    assert failed == ["build", "alert"]
    assert ran == ["fetch"]
    assert "bước build" in sent[0] and "ValueError" in sent[0]
    assert "bỏ qua bước alert" in sent[1]


def test_notify_failure_does_not_mask_original(monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert cli.notify("x") is False
    assert "không gửi được Telegram" in capsys.readouterr().err


def test_intraday_outside_session_writes_output(tmp_path, monkeypatch):
    out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("VNSIGNAL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cli, "vn_now", lambda: datetime(2026, 12, 19, 10, 0, tzinfo=VN_TZ))
    assert cli.main(["intraday"]) == 0
    assert out.read_text(encoding="utf-8") == "new_alerts=false\n"
