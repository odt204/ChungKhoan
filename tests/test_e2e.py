"""QC end-to-end: chạy đúng lệnh CLI như GitHub Actions, với nguồn VCI giả + Telegram giả. Không gọi mạng."""

import json
import re
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest
import yaml

from vnsignal import cli, pipeline, telegram
from vnsignal.datasource import DataSourceError
from vnsignal.summary import vn_now

GROUPS = {"FPT": "VNINDEX", "ACV": "UpcomIndex", "HVN": "VNINDEX"}


class FakeVCI:
    """Giả lập VCI: nến ngày tất định cho mọi khoảng ngày; nến 1 ngày (intraday) có thể chạm SL/TP."""

    calls: list = []
    intraday_bar: dict | None = None
    fail: bool = False

    def __init__(self, chart_page_size=500):
        pass

    @staticmethod
    def _series(ticker):
        dates = pd.bdate_range("2020-01-01", vn_now().date() + timedelta(days=7)).strftime("%Y-%m-%d")
        rng = np.random.default_rng(sum(map(ord, ticker)))
        closes = np.round(30000 * np.cumprod(1 + rng.normal(0.0004, 0.014, len(dates))), -1)
        return dates, closes

    def get_ohlcv(self, ticker, start, end):
        FakeVCI.calls.append(("ohlcv", ticker, start, end))
        if FakeVCI.fail:
            raise DataSourceError("VCI trả HTTP 503")
        if start == end and FakeVCI.intraday_bar is not None:
            return [{"date": end.isoformat(), **FakeVCI.intraday_bar}]
        dates, closes = self._series(ticker)
        out, prev = [], closes[0]
        for d, c in zip(dates, closes):
            if start.isoformat() <= d <= end.isoformat():
                out.append({"date": d, "open": prev, "high": max(prev, c) * 1.01, "low": min(prev, c) * 0.99,
                            "close": c, "volume": 100000})
            prev = c
        return out

    def get_company_details(self, ticker):
        return {"ticker": ticker, "comGroupCode": GROUPS[ticker], "viOrganName": f"Công ty {ticker}"}

    def get_fundamentals(self, ticker, limit=8):
        return [{"year": 2026, "quarter": 3}]

    def get_news(self, ticker, start, end, page_size=50, max_pages=5):
        return [{"id": f"{ticker}-1", "newsTitle": f"{ticker} công bố thông tin <b>quan trọng</b>",
                 "publicDate": f"{end.isoformat()}T09:00:00"}]


class Outbox(list):
    def __call__(self, text, session=None):
        self.append(text)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))
    cfg["storage"]["data_dir"] = str(tmp_path / "data")
    cfg["site"]["output_dir"] = str(tmp_path / "site")
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    monkeypatch.setattr(pipeline, "load_dotenv", lambda *a, **k: None)  # không đọc .env thật
    for k in ("ANTHROPIC_API_KEY", "VNSIGNAL_DATA_DIR", "VNSIGNAL_PAGES_URL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("VNSIGNAL_BACKTEST_CAPITAL", str(100 * 100 * 1000))
    gh_out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    monkeypatch.setattr(cli, "VCIDataSource", FakeVCI)
    FakeVCI.calls, FakeVCI.intraday_bar, FakeVCI.fail = [], None, False
    box = Outbox()
    monkeypatch.setattr(telegram, "send", box)
    run = lambda *args: cli.main(["--config", str(path), *args])  # noqa: E731
    return {"run": run, "tmp": tmp_path, "box": box, "gh_out": gh_out}


def _data(env, name):
    return json.loads((env["tmp"] / "data" / name).read_text(encoding="utf-8"))


def _log_lines(env):
    return (env["tmp"] / "data" / "signal_log.jsonl").read_text(encoding="utf-8").splitlines()


def _closed_today():
    now = vn_now()
    return now.date() if now.strftime("%H:%M") >= "15:05" else now.date() - timedelta(days=1)


def test_daily_full_flow_then_rerun_is_idempotent(env, capsys):
    assert env["run"]("daily") == 0
    box = env["box"]
    # sentiment thiếu key: pipeline vẫn chạy, nhưng phải cảnh báo 'chưa chấm' qua Telegram
    assert any(m.startswith("⚠ VNSignal sentiment chưa chấm") and "ANTHROPIC_API_KEY" in m for m in box)
    assert sum("tổng kết phiên" in m for m in box) == 1
    summary = _data(env, "summary.json")
    expected = max(d for d in FakeVCI._series("FPT")[0] if d <= _closed_today().isoformat())
    assert summary["session_date"] == expected  # phiên đã đóng mới nhất, không lấy nến tạm tính
    assert set(summary["tickers"]) == {"FPT", "ACV", "HVN"}
    for s in summary["tickers"].values():
        assert s["sentiment"]["status"] == "chưa chấm" and s["sentiment"]["warning"]
        assert s["session_date"] == expected
    site = env["tmp"] / "site"
    for f in ("index.html", "kiem-chung.html", "data/summary.json", ".nojekyll"):
        assert (site / f).exists(), f
    assert json.loads((site / "data/summary.json").read_text(encoding="utf-8")) == summary
    index = (site / "index.html").read_text(encoding="utf-8")
    assert f"Phiên {expected}" in index and "<b>quan trọng</b>" not in index  # tiêu đề tin được escape
    assert len(_log_lines(env)) == 3
    state = _data(env, "alert_state.json")
    assert state["digest_sent"] == expected

    # chạy lại cùng ngày: không gửi digest trùng, nhật ký không thêm dòng, không ghi đè
    before_log = _log_lines(env)
    n = len(box)
    assert env["run"]("daily") == 0
    assert not any("tổng kết phiên" in m for m in box[n:])
    assert _log_lines(env) == before_log
    capsys.readouterr()


def test_intraday_alert_once_per_ticker_per_day_and_quotes_always_saved(env, monkeypatch):
    assert env["run"]("daily") == 0
    actions = {t: s["action"] for t, s in _data(env, "summary.json")["tickers"].items()}
    FakeVCI.intraday_bar = {"open": 30000, "high": 10**9, "low": 1, "close": 30000, "volume": 5}
    n = len(env["box"])
    assert env["run"]("intraday", "--force") == 0
    sent = env["box"][n:]
    expected = sorted(t for t, a in actions.items() if a != "BÁN")  # mã đang BÁN không cảnh báo
    assert sorted(re.search(r": (\w{3}) chạm", m).group(1) for m in sent) == expected
    assert all("Hệ thống không đặt lệnh" in m for m in sent)
    assert env["gh_out"].read_text(encoding="utf-8").strip().endswith("new_alerts=" + ("true" if expected else "false"))
    intraday = _data(env, "intraday.json")
    assert intraday["date"] == vn_now().date().isoformat() and set(intraday["tickers"]) == {"FPT", "ACV", "HVN"}

    # lần 2 cùng ngày: không cảnh báo lại, new_alerts=false, nhưng giá tạm tính vẫn được cập nhật cho /gia
    FakeVCI.intraday_bar = {"open": 30000, "high": 10**9, "low": 1, "close": 31000, "volume": 9}
    n = len(env["box"])
    assert env["run"]("intraday", "--force") == 0
    assert env["box"][n:] == []
    assert env["gh_out"].read_text(encoding="utf-8").strip().endswith("new_alerts=false")
    assert _data(env, "intraday.json")["tickers"]["FPT"]["price"] == 31000
    # /gia trong summary đọc đúng giá tạm tính hôm nay
    from vnsignal.pipeline import data_store, load_config
    from vnsignal.summary import build_summary

    cfg = load_config(env["tmp"] / "config.yaml")
    s, _ = build_summary(data_store(cfg), cfg, ["FPT"], None)
    assert s["tickers"]["FPT"]["intraday"]["price"] == 31000


def test_intraday_outside_session_is_skipped(env, monkeypatch):
    from vnsignal import alerts

    monkeypatch.setattr(alerts, "in_session", lambda now, config: False)
    assert env["run"]("intraday") == 0
    assert FakeVCI.calls == [] and env["box"] == []
    assert env["gh_out"].read_text(encoding="utf-8").strip() == "new_alerts=false"


def test_fetch_failure_is_reported_and_daily_exits_nonzero(env, capsys):
    assert env["run"]("daily") == 0
    FakeVCI.fail = True
    n = len(env["box"])
    assert env["run"]("daily") == 1
    msgs = env["box"][n:]
    assert any("lỗi ở bước fetch" in m and "HTTP 503" in m for m in msgs)
    err = capsys.readouterr().err
    assert "Daily kết thúc với lỗi ở: fetch" in err


def test_build_failure_blocks_alert_and_both_are_reported(env, monkeypatch, capsys):
    assert env["run"]("daily") == 0

    def boom(*a, **k):
        raise ValueError("template hỏng")

    monkeypatch.setattr(cli, "write_site", boom)
    n = len(env["box"])
    assert env["run"]("daily") == 1
    msgs = env["box"][n:]
    assert any("lỗi ở bước build" in m and "template hỏng" in m for m in msgs)
    assert any("bỏ qua bước alert vì bước build lỗi" in m for m in msgs)
    assert "build, alert" in capsys.readouterr().err


def test_telegram_failure_does_not_leak_token(env, monkeypatch, capsys):
    token = "123456:SECRET-token-must-not-leak"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", token)

    def broken(text, session=None):
        raise telegram.TelegramError(f"HTTP 401 tại https://api.telegram.org/bot{token}/sendMessage")

    monkeypatch.setattr(telegram, "send", broken)
    assert env["run"]("daily") == 1  # bước alert lỗi vì không gửi được
    out = capsys.readouterr()
    assert token not in out.out and token not in out.err
    assert "SECRET-token" not in out.err and "không gửi được Telegram" in out.err


def test_notify_failure_command(env):
    assert env["run"]("notify-failure", "--workflow", "daily", "--run-url", "https://github.com/x/y/actions/runs/1") == 0
    assert env["box"] == ["❌ VNSignal: workflow 'daily' thất bại.\nXem log: https://github.com/x/y/actions/runs/1"]


def test_missing_capital_still_builds_without_backtest(env, monkeypatch):
    monkeypatch.delenv("VNSIGNAL_BACKTEST_CAPITAL")
    assert env["run"]("daily") == 0
    summary = _data(env, "summary.json")
    assert all(s["status"] == "ok" for s in summary["tickers"].values())
    assert "Chưa có dữ liệu: thiếu VNSIGNAL_BACKTEST_CAPITAL" in (env["tmp"] / "site" / "index.html").read_text(encoding="utf-8")
