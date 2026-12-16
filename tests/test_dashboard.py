import json
import re
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from vnsignal.site import render_site, verdict_text, write_site
from vnsignal.storage import FileStore
from vnsignal.summary import (
    VN_TZ,
    build_summary,
    confidence_label,
    technical_confidence,
    write_summary,
)

CONFIG = {
    "symbols": [{"ticker": "FPT"}, {"ticker": "ACV"}],
    "market": {
        "price_limits": {"HOSE": 0.07, "HNX": 0.10, "UPCOM": 0.15},
        "fees": {"commission_rate": 0.0015, "sell_tax_rate": 0.001},
        "lot_size": 100,
        "settlement_trading_days": 2,
    },
    "sentiment": {"lookback_days": 7, "max_adjustment": 10},
    "site": {"chart_sessions": 50},
}
NOW = datetime(2026, 12, 15, 16, 0, tzinfo=VN_TZ)
CAPITAL = 100.0 * 100 * 1000  # đơn vị giả cho test


def _seed(tmp_path):
    store = FileStore(tmp_path)
    rng = np.random.default_rng(3)
    dates = pd.bdate_range(end="2026-12-14", periods=1100).strftime("%Y-%m-%d")
    for ticker, group in (("FPT", "VNINDEX"), ("ACV", "UpcomIndex")):
        closes = 100 * np.cumprod(1 + rng.normal(0.0005, 0.015, len(dates)))
        opens = np.concatenate([[closes[0]], closes[:-1]])
        bars = [
            {"date": d, "open": o, "high": max(o, c) * 1.01, "low": min(o, c) * 0.99, "close": c, "volume": 1000}
            for d, o, c in zip(dates, opens, closes)
        ]
        store.merge_prices(ticker, bars)
        store.write_company(ticker, {"comGroupCode": group, "viOrganName": f"Công ty {ticker}"})
    store.merge_news("FPT", [{"id": "x", "newsTitle": "FPT </script><b>tin</b>", "publicDate": "2026-12-13T09:00:00"}])
    return store


@pytest.fixture()
def built(tmp_path):
    store = _seed(tmp_path)
    summary, charts = build_summary(store, CONFIG, ["FPT", "ACV"], CAPITAL, NOW)
    return store, summary, charts


def test_summary_schema_and_latest_closed_session(built):
    _, summary, _ = built
    assert summary["schema_version"] == 1
    assert summary["session_date"] == "2026-12-14"
    assert summary["timezone"] == "Asia/Ho_Chi_Minh"
    for code, s in summary["tickers"].items():
        assert s["session_date"] == "2026-12-14"
        assert s["action"] in {"MUA", "BÁN", "GIỮ"}
        assert s["confidence"] is None or 0 <= s["confidence"] <= 100
        assert {"advice", "reasons", "stop_loss", "take_profit", "weight", "sentiment", "backtest"} <= set(s)
        assert s["backtest"]["status"] == "ok"
    assert summary["tickers"]["ACV"]["exchange"] == "UPCOM"
    assert summary["tickers"]["FPT"]["sentiment"]["status"] == "chưa chấm"
    assert any("FPT" in w for w in summary["warnings"])


def test_summary_json_has_no_money_or_secrets(built, monkeypatch):
    store, summary, _ = built
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-secret-value")
    text = write_summary(store, summary)
    data = json.loads(text)
    flat = json.dumps(data, ensure_ascii=False)
    for forbidden in ("final_value", "start_value", "capital", "sk-test-secret-value", str(int(CAPITAL))):
        assert forbidden not in flat
    bt = data["tickers"]["FPT"]["backtest"]["periods"]["out_of_sample"]["strategy"]
    assert set(bt) <= {"start", "end", "days", "max_drawdown", "closed_trades", "open_trades", "win_rate",
                       "exposure", "total_return", "cagr"}


def test_backtest_missing_capital_says_no_data(tmp_path):
    store = _seed(tmp_path)
    summary, _ = build_summary(store, CONFIG, ["FPT"], None, NOW)
    assert summary["tickers"]["FPT"]["backtest"]["status"] == "chưa có dữ liệu"
    html = render_site(summary, {})
    assert "Chưa có dữ liệu" in html


def test_missing_prices_reports_no_data(tmp_path):
    summary, charts = build_summary(FileStore(tmp_path), CONFIG, ["FPT"], None, NOW)
    assert summary["tickers"]["FPT"]["status"] == "chưa có dữ liệu"
    assert summary["session_date"] is None
    assert "Chưa có dữ liệu" in render_site(summary, charts)


def test_confidence_rules():
    assert technical_confidence("MUA", 0.5) == 50
    assert technical_confidence("BÁN", -1.0) == 100
    assert technical_confidence("GIỮ", 0.0) == 0
    assert technical_confidence("GIỮ", -0.08) == 8
    assert technical_confidence("GIỮ", None) is None
    assert [confidence_label(v) for v in (80, 50, 10, None)] == ["Cao", "Trung bình", "Thấp", "chưa có dữ liệu"]


def test_rendered_page_content_and_file_protocol(built, tmp_path):
    store, summary, charts = built
    text = write_summary(store, summary)
    index = write_site(tmp_path / "site", summary, charts, text)
    html = index.read_text(encoding="utf-8")
    assert "Phiên 2026-12-14" in html
    assert 'name="vnsignal:session-date" content="2026-12-14"' in html
    for phrase in ("Nên làm gì", "Vì sao?", "Độ tin cậy", "Hướng dẫn sử dụng", "Sentiment chưa chấm"):
        assert phrase in html
    assert re.search(r"Chiến lược (TỐT HƠN|KÉM HƠN) buy-and-hold: CAGR", html)
    assert "TradingView" in html and "Lightweight Charts" in html
    # Mở bằng file://: không có <script src>, thư viện và dữ liệu đều nhúng.
    assert "<script src" not in html
    assert "LightweightCharts" in html and "createChart" in html
    assert (tmp_path / "site" / "data" / "summary.json").read_text(encoding="utf-8") == text


def test_untrusted_text_is_escaped(built):
    _, summary, charts = built
    html = render_site(summary, charts)
    assert "<b>tin</b>" not in html
    assert "&lt;/script&gt;&lt;b&gt;tin&lt;/b&gt;" in html
    data = re.search(r'<script id="vnsignal-data" type="application/json">(.*?)</script>', html, re.S).group(1)
    json.loads(data)


def test_mobile_375_static_checks(built):
    _, summary, charts = built
    html = render_site(summary, charts)
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html
    css = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
    no_media = re.sub(r"@media\([^)]*\)", "", css)
    widths = [int(w) for w in re.findall(r"(?<![-\w])(?:min-)?width:\s*(\d+)px", no_media)]
    assert all(w <= 375 for w in widths), widths
    assert "overflow-x:clip" in css and "box-sizing:border-box" in css and "min-width:0" in css
    assert "minmax(min(100%," in css  # ô tile co về 100% ở màn hẹp
    assert "grid-template-columns:minmax(0,1fr)" in css  # 1 cột dưới 860px
    for table in re.findall(r"(.{40})<table", html, re.S):
        assert 'class="scroll"' in table
    assert "autoSize: true" in html  # biểu đồ co theo khung


def test_verdict_text_honest():
    worse = {"strategy": {"cagr": 0.03, "max_drawdown": -0.07}, "buy_and_hold": {"cagr": 0.4, "max_drawdown": -0.3}}
    text = verdict_text(worse)
    assert "KÉM HƠN" in text and "CAGR thấp hơn nhưng drawdown nhỏ hơn" in text
    assert "+3,00%" in text and "+40,00%" in text
    better = {"strategy": {"cagr": 0.08, "max_drawdown": -0.09}, "buy_and_hold": {"cagr": -0.03, "max_drawdown": -0.5}}
    assert verdict_text(better).startswith("Chiến lược TỐT HƠN")
