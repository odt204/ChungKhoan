import json

import pandas as pd
import pytest

from vnsignal.backtest import (
    MarketRules,
    compare,
    run_buy_and_hold,
    run_strategy,
    summarize,
    walk_forward,
)
from vnsignal.pipeline import PipelineError, backtest_capital, exchange_of
from vnsignal.signals import BUY, HOLD, SELL
from vnsignal.storage import FileStore

RULES = MarketRules(price_limit=0.07)
CAPITAL = 100.0 * RULES.lot_size * 100  # đơn vị giả: đủ 100 lô ở giá 100


def _frame(bars, actions=None, sl=90.0, tp=120.0, weight=0.35):
    """bars: list (open, high, low, close[, volume]). Dòng 0 là phiên tham chiếu (invalid)."""
    rows = []
    dates = pd.bdate_range("2024-01-01", periods=len(bars)).strftime("%Y-%m-%d")
    for i, bar in enumerate(bars):
        o, h, l, c = bar[:4]
        v = bar[4] if len(bar) > 4 else 1000
        rows.append(
            {
                "date": dates[i], "open": o, "high": h, "low": l, "close": c, "volume": v,
                "valid": i > 0, "action": (actions or {}).get(i, HOLD),
                "stop_loss": sl, "take_profit": tp, "weight": weight,
            }
        )
    return pd.DataFrame(rows)


FLAT = (100, 101, 99, 100)


def _run(frame):
    return run_strategy(frame, RULES, CAPITAL, "2024-01-01", None)


def test_buy_fills_next_open_in_lots_with_fee():
    frame = _frame([FLAT, FLAT, (100.5, 101, 99, 100), FLAT, FLAT], {1: BUY})
    result = _run(frame)
    trade = result.trades[0]
    assert trade.entry_date == frame.at[2, "date"]
    assert trade.entry_price == 100.5
    assert trade.shares % 100 == 0 and trade.shares > 0
    assert trade.cost == pytest.approx(trade.shares * 100.5 * 1.0015)
    assert trade.cost <= CAPITAL * 0.35


def test_round_trip_costs_fee_and_tax():
    bars = [FLAT, FLAT, FLAT, FLAT, FLAT, FLAT, FLAT]
    frame = _frame(bars, {1: BUY, 4: SELL})
    trade = _run(frame).trades[0]
    assert trade.exit_date == frame.at[5, "date"]
    assert trade.exit_reason == "Tín hiệu BÁN"
    assert trade.return_pct == pytest.approx((1 - 0.0015 - 0.001) / 1.0015 - 1)


def test_sell_signal_on_entry_day_waits_for_t_plus_2_afternoon():
    bars = [FLAT, FLAT, FLAT, FLAT, (100, 101, 99, 98.5), FLAT]
    frame = _frame(bars, {1: BUY, 2: SELL})
    trade = _run(frame).trades[0]
    assert trade.entry_date == frame.at[2, "date"]
    assert trade.exit_date == frame.at[4, "date"]  # T+2
    assert trade.exit_price == 98.5  # giá đóng cửa chiều T+2


def test_stop_loss_hit_before_settlement_sells_t_plus_2_close():
    # Vào lệnh phiên 2 (T), chạm SL 95 ngay phiên T, chưa bán được tới chiều T+2.
    bars = [FLAT, FLAT, (100, 100, 94, 96), (96, 97, 94, 95), (95, 97, 94.5, 96.5), FLAT]
    frame = _frame(bars, {1: BUY}, sl=95)
    trade = _run(frame).trades[0]
    assert trade.exit_date == frame.at[4, "date"]
    assert trade.exit_price == 96.5  # giá đóng cửa chiều T+2, không phải SL 95
    assert "T+2" in trade.exit_reason


def test_stop_loss_after_settlement_fills_at_stop_or_gap_open():
    base = [FLAT, FLAT, FLAT, FLAT, FLAT]
    hit = _run(_frame(base + [(97, 98, 94, 96), FLAT], {1: BUY}, sl=95)).trades[0]
    assert hit.exit_price == 95 and hit.exit_reason == "Chạm cắt lỗ (SL)"
    gap = _run(_frame(base + [(94, 99, 94, 98), FLAT], {1: BUY}, sl=95)).trades[0]
    # Mở cửa 94 đã thấp hơn SL 95 → khớp giá mở cửa.
    assert gap.exit_price == 94


def test_sl_checked_before_tp_on_same_day():
    bars = [FLAT, FLAT, FLAT, FLAT, FLAT, (100, 106.5, 94, 100), FLAT]
    trade = _run(_frame(bars, {1: BUY}, sl=95, tp=106)).trades[0]
    assert trade.exit_price == 95


def test_take_profit_after_settlement():
    bars = [FLAT, FLAT, FLAT, FLAT, FLAT, (101, 106.5, 100, 105), FLAT]
    trade = _run(_frame(bars, {1: BUY}, sl=90, tp=106)).trades[0]
    assert trade.exit_price == 106 and "TP" in trade.exit_reason


def test_cannot_buy_at_ceiling_open():
    bars = [FLAT, FLAT, (107, 107, 107, 107), (107, 108, 106, 107)]
    result = _run(_frame(bars, {1: BUY}))
    assert result.trades == []


def test_cannot_sell_when_locked_at_floor():
    floor_day = (93, 93, 93, 93)  # sàn 7% từ 100
    bars = [FLAT, FLAT, FLAT, FLAT, FLAT, floor_day, (92, 95, 90, 94), FLAT]
    trade = _run(_frame(bars, {1: BUY}, sl=95)).trades[0]
    frame = _frame(bars, {1: BUY}, sl=95)
    assert trade.exit_date == frame.at[6, "date"]  # dời sang phiên sau
    assert trade.exit_price == 92  # bán giá mở cửa phiên mở khoá


def test_zero_volume_day_blocks_fills():
    bars = [FLAT, FLAT, (100, 100, 100, 100, 0), FLAT, FLAT]
    result = _run(_frame(bars, {1: BUY}))
    assert result.trades == []


def test_open_position_not_counted_in_win_rate_and_no_absolute_money():
    bars = [FLAT, FLAT, FLAT, (100, 104, 100, 104)]
    summary = summarize(_run(_frame(bars, {1: BUY})), CAPITAL)
    assert summary["closed_trades"] == 0 and summary["open_trades"] == 1
    assert summary["win_rate"] is None
    assert "final_value" not in summary and "start_value" not in summary


def test_buy_and_hold_metrics_and_drawdown():
    bars = [FLAT, FLAT, (100, 110, 100, 107), (107, 107, 80, 80), (80, 90, 80, 90)]
    frame = _frame(bars)
    result = run_buy_and_hold(frame, RULES, CAPITAL, "2024-01-01", None)
    s = summarize(result, CAPITAL)
    equity = result.equity
    assert s["max_drawdown"] == pytest.approx((equity / equity.cummax() - 1).min())
    assert s["max_drawdown"] < -0.2
    assert s["start"] == frame.at[1, "date"]


def test_walk_forward_and_verdict():
    frame = _frame([FLAT] * 10, {2: BUY, 6: SELL})
    out = walk_forward(frame, RULES, CAPITAL, {"OOS": ("2024-01-01", None)})
    assert out["OOS"]["verdict"].startswith(("TỐT HƠN", "KÉM HƠN"))
    assert set(out["OOS"]) == {"strategy", "buy_and_hold", "verdict"}
    assert compare({"cagr": 0.05, "max_drawdown": -0.1}, {"cagr": 0.1, "max_drawdown": -0.3}) == (
        "KÉM HƠN (CAGR thấp hơn nhưng drawdown nhỏ hơn)"
    )
    assert compare({"cagr": None, "max_drawdown": 0}, {"cagr": 0.1, "max_drawdown": 0}) == "chưa có dữ liệu"


def test_period_without_valid_data_reports_missing():
    with pytest.raises(ValueError, match="chưa có dữ liệu"):
        run_strategy(_frame([FLAT] * 3), RULES, CAPITAL, "2030-01-01", None)


def test_capital_only_from_env(monkeypatch):
    monkeypatch.delenv("VNSIGNAL_BACKTEST_CAPITAL", raising=False)
    with pytest.raises(PipelineError):
        backtest_capital()
    monkeypatch.setenv("VNSIGNAL_BACKTEST_CAPITAL", "abc")
    with pytest.raises(PipelineError):
        backtest_capital()
    monkeypatch.setenv("VNSIGNAL_BACKTEST_CAPITAL", "2.5e3")
    assert backtest_capital() == 2.5e3


def test_exchange_from_company_group(tmp_path):
    store = FileStore(tmp_path)
    store.write_company("ACV", {"comGroupCode": "UpcomIndex"})
    store.write_company("FPT", {"comGroupCode": "VNINDEX"})
    assert exchange_of("ACV", store) == "UPCOM"
    assert exchange_of("FPT", store) == "HOSE"
    store.write_company("XYZ", {"comGroupCode": "???"})
    with pytest.raises(PipelineError):
        exchange_of("XYZ", store)
    assert json.loads(store.company_path("ACV").read_text(encoding="utf-8"))["comGroupCode"] == "UpcomIndex"
