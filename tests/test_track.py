"""Kiểm chứng thực tế (track.py) + trang kiem-chung.html. Dữ liệu giả, không gọi mạng."""

import json
import re

import numpy as np
import pandas as pd

from vnsignal.signals import BUY, HOLD, SELL
from vnsignal.site import render_track, write_site
from vnsignal.storage import FileStore
from vnsignal.track import (
    aggregate,
    append_log,
    build_track,
    data_quality,
    evaluate_from,
    evaluate_log,
    read_log,
    signal_events,
)


def _frame(rows):
    """rows: (open, high, low, close); ngày làm việc liên tiếp từ 2024-01-01."""
    dates = pd.bdate_range("2024-01-01", periods=len(rows)).strftime("%Y-%m-%d")
    return pd.DataFrame(
        [{"date": d, "open": o, "high": h, "low": lo, "close": c, "volume": 1000} for d, (o, h, lo, c) in zip(dates, rows)]
    )


def flat(n, price=100.0):
    return [(price, price + 1, price - 1, price)] * n


# ---------- evaluate_from ----------

def test_entry_is_next_open_and_returns_measured_from_entry():
    rows = flat(25)
    rows[1] = (102.0, 103.0, 101.0, 102.0)
    rows[5] = (100.0, 111.0, 109.0, 110.0)
    r = evaluate_from(_frame(rows), 0, HOLD, None, None)
    assert r["entry"] == 102.0  # giá mở cửa phiên sau tín hiệu, không phải giá đóng cửa phiên tín hiệu
    assert r["ret_5"] == round(110.0 / 102.0 - 1, 4)
    assert r["ret_20"] == round(100.0 / 102.0 - 1, 4)


def test_buy_tp_first_is_correct():
    rows = flat(25)
    rows[3] = (100.0, 121.0, 99.5, 120.0)
    r = evaluate_from(_frame(rows), 0, BUY, sl=90.0, tp=120.0)
    assert (r["first_hit"], r["hit_session"], r["outcome"]) == ("TP", 3, "đúng")


def test_buy_sl_first_is_wrong_and_sl_checked_before_tp_same_session():
    rows = flat(25)
    rows[2] = (100.0, 125.0, 85.0, 100.0)  # cùng phiên chạm cả SL và TP → tính SL (thận trọng)
    r = evaluate_from(_frame(rows), 0, BUY, sl=90.0, tp=120.0)
    assert (r["first_hit"], r["outcome"]) == ("SL", "sai")


def test_signal_day_itself_is_not_counted_no_lookahead():
    rows = flat(25)
    rows[0] = (100.0, 200.0, 10.0, 100.0)  # phiên phát tín hiệu chạm cả SL/TP — không được tính
    r = evaluate_from(_frame(rows), 0, BUY, sl=90.0, tp=120.0)
    assert r["first_hit"] is None
    assert r["outcome"] == "sai"  # ret_20 = 0 → không > 0


def test_sell_outcome_by_20_session_return_and_insufficient_data():
    down = flat(22)
    down[20] = (90.0, 91.0, 89.0, 90.0)
    assert evaluate_from(_frame(down), 0, SELL, None, None)["outcome"] == "đúng"
    short = _frame(flat(10))
    r = evaluate_from(short, 0, BUY, sl=90.0, tp=120.0)
    assert r["outcome"] == "chưa đủ dữ liệu" and r["ret_5"] is not None and r["ret_20"] is None
    last = evaluate_from(short, 9, BUY, sl=90.0, tp=120.0)
    assert last["entry"] is None and last["outcome"] == "chưa đủ dữ liệu"


# ---------- signal_events / aggregate ----------

def _signal_frame(actions, start="2024-01-01"):
    n = len(actions)
    f = _frame(flat(n))
    f["date"] = pd.bdate_range(start, periods=n).strftime("%Y-%m-%d")
    f["action"] = actions
    f["valid"] = True
    f["composite"] = 0.5
    f["stop_loss"] = 90.0
    f["take_profit"] = 120.0
    return f


def test_events_only_on_transition_into_buy_or_sell():
    actions = [HOLD, BUY, BUY, BUY, HOLD, SELL, SELL, BUY] + [HOLD] * 25
    events = signal_events(_signal_frame(actions))
    assert [(e["date"], e["action"]) for e in events] == [
        ("2024-01-02", BUY), ("2024-01-08", SELL), ("2024-01-10", BUY),
    ]


def test_events_respect_start_date_and_validity():
    f = _signal_frame([BUY, HOLD, BUY] + [HOLD] * 25, start="2023-12-28")
    f.loc[2, "valid"] = False
    assert signal_events(f, start="2024-01-01") == []


def test_aggregate_hit_rate_ignores_unevaluated():
    ev = [
        {"action": BUY, "outcome": "đúng", "first_hit": "TP", "ret_5": 0.02, "ret_10": 0.03, "ret_20": 0.05},
        {"action": BUY, "outcome": "sai", "first_hit": "SL", "ret_5": -0.04, "ret_10": None, "ret_20": None},
        {"action": BUY, "outcome": "chưa đủ dữ liệu", "first_hit": None, "ret_5": None, "ret_10": None, "ret_20": None},
    ]
    s = aggregate(ev)
    assert s[BUY]["count"] == 3 and s[BUY]["evaluated"] == 2 and s[BUY]["hit_rate"] == 0.5
    assert s[BUY]["avg_ret_5"] == -0.01 and s[BUY]["avg_ret_20"] == 0.05
    assert (s[BUY]["tp_first"], s[BUY]["sl_first"]) == (1, 1)
    assert s[SELL] == {"count": 0, "evaluated": 0, "hit_rate": None, "avg_ret_5": None, "avg_ret_10": None, "avg_ret_20": None}


# ---------- data_quality ----------

def test_data_quality_flags_problems():
    f = _frame(flat(5))
    f.loc[2, "high"] = 50.0  # high < close → lỗi OHLC
    f.loc[3, "volume"] = 0
    f = pd.concat([f, f.iloc[[4]]], ignore_index=True)  # trùng ngày
    q = data_quality(f)
    assert q["bad_ohlc"] == 1 and q["bad_ohlc_dates"] == [f.loc[2, "date"]]
    assert q["zero_volume"] == 1 and q["duplicates"] == 1
    assert data_quality(pd.DataFrame())["status"] == "chưa có dữ liệu"


# ---------- nhật ký tín hiệu thật ----------

def _summary(date, action=BUY, close=100.0, status="ok"):
    return {
        "generated_at": f"{date}T16:00:00+07:00",
        "tickers": {
            "FPT": {"session_date": date, "status": status, "action": action, "close": close, "composite": 0.5,
                    "confidence": 50, "stop_loss": 90.0, "take_profit": 120.0},
        },
    }


def test_append_log_never_overwrites_same_session(tmp_path):
    store = FileStore(tmp_path)
    assert append_log(store, _summary("2024-01-01", BUY, 100.0)) == 1
    # chạy lại cùng phiên với kết quả khác (vd sau khi sửa engine) → giữ bản ghi gốc
    assert append_log(store, _summary("2024-01-01", SELL, 999.0)) == 0
    assert append_log(store, _summary("2024-01-02", HOLD)) == 1
    log = read_log(store)
    assert [(r["date"], r["action"], r["close"]) for r in log] == [("2024-01-01", BUY, 100.0), ("2024-01-02", HOLD, 100.0)]
    assert append_log(store, _summary("2024-01-03", status="chưa có dữ liệu")) == 0


def test_evaluate_log_scores_buy_and_marks_hold(tmp_path):
    store = FileStore(tmp_path)
    append_log(store, _summary("2024-01-01", BUY))
    append_log(store, _summary("2024-01-02", HOLD))
    rows = flat(25)
    rows[3] = (100.0, 121.0, 99.0, 120.0)
    rows[6] = (100.0, 101.0, 99.0, 105.0)  # GIỮ ghi ở phiên 1 → +5 phiên = 6
    frames = {"FPT": _frame(rows)}
    out = evaluate_log(store, frames)
    assert [r["date"] for r in out] == ["2024-01-02", "2024-01-01"]  # mới nhất trước
    hold, buy = out
    assert buy["outcome"] == "đúng" and buy["first_hit"] == "TP"
    assert hold["outcome"] == "không áp dụng (GIỮ)" and hold["ret_5"] == round(105.0 / 100.0 - 1, 4)
    assert evaluate_log(store, {})[0]["outcome"] == "chưa có dữ liệu"


# ---------- build_track + trang kiem-chung ----------

def _real_like(tmp_path):
    from vnsignal.summary import build_summary

    from tests.test_dashboard import CONFIG, NOW, _seed

    store = _seed(tmp_path)
    frames = {}
    summary, charts = build_summary(store, CONFIG, ["FPT", "ACV"], None, NOW, frames_out=frames)
    append_log(store, summary)
    track = build_track(store, frames, {t: store.read_prices(t) for t in frames})
    return store, summary, charts, track


def test_build_track_shape(tmp_path):
    _, summary, _, track = _real_like(tmp_path)
    assert set(track["tickers"]) == {"FPT", "ACV"}
    assert track["since"] == "2024-01-01" and track["horizons"] == [5, 10, 20]
    for t in track["tickers"].values():
        assert t["quality"]["status"] == "ok"
        dates = [e["date"] for e in t["events"]]
        assert dates == sorted(dates, reverse=True) and all(d >= "2024-01-01" for d in dates)
        assert len(t["markers"]) == len(t["events"])
    total = sum(t["stats"][BUY]["count"] for t in track["tickers"].values())
    assert track["overall"][BUY]["count"] == total
    assert track["log_since"] == summary["session_date"] and len(track["log"]) == 2


def test_kiem_chung_page_renders_filters_and_escapes(tmp_path):
    store, summary, charts, track = _real_like(tmp_path)
    summary["tickers"]["FPT"]["name"] = "</script><img src=x onerror=alert(1)>"
    html = render_track(summary, track)
    assert "<img src=x" not in html
    assert re.search(r"<script[^>]+src=", html) is None  # không tải script ngoài
    assert 'name="viewport"' in html
    for i in ("f-ticker", "f-action", "f-outcome", "events", "nhat-ky", "lich-su", "du-lieu"):
        assert f'id="{i}"' in html
    rows = re.findall(r'<tr data-ticker="(\w+)" data-action="([^"]+)" data-outcome="([^"]+)"', html)
    n_events = sum(len(t["events"]) for t in track["tickers"].values())
    assert len(rows) == n_events > 0
    assert {a for _, a, _ in rows} <= {BUY, SELL}


def test_write_site_outputs_both_pages_with_nav(tmp_path):
    store, summary, charts, track = _real_like(tmp_path)
    out = tmp_path / "site"
    write_site(out, summary, charts, json.dumps(summary, ensure_ascii=False), track)
    index = (out / "index.html").read_text(encoding="utf-8")
    kc = (out / "kiem-chung.html").read_text(encoding="utf-8")
    assert 'href="kiem-chung.html"' in index and 'href="index.html' in kc
    # markers chỉ gồm MUA/BÁN và nằm trong dữ liệu nhúng của biểu đồ
    payload = json.loads(re.search(r'<script id="vnsignal-data" type="application/json">(.*?)</script>', index, re.S).group(1))
    for ms in payload["markers"].values():
        assert len(ms) <= 60 and all(m["action"] in (BUY, SELL) for m in ms)


def test_no_absolute_money_or_capital_in_track_page(tmp_path):
    _, summary, _, track = _real_like(tmp_path)
    html = render_track(summary, track)
    assert "VNSIGNAL_BACKTEST_CAPITAL" not in html and "final_value" not in html
