import numpy as np
import pandas as pd
import pytest

from vnsignal.indicators import atr, ema, rsi
from vnsignal.signals import BUY, HOLD, SELL, compute_signals, explain, latest_signal


def _prices(closes, volumes=None, spread=0.01):
    closes = np.asarray(closes, dtype=float)
    n = len(closes)
    dates = pd.bdate_range("2020-01-01", periods=n).strftime("%Y-%m-%d")
    opens = np.concatenate([[closes[0]], closes[:-1]])
    return pd.DataFrame(
        {
            "date": dates,
            "open": opens,
            "high": np.maximum(opens, closes) * (1 + spread),
            "low": np.minimum(opens, closes) * (1 - spread),
            "close": closes,
            "volume": volumes if volumes is not None else np.full(n, 1000.0),
        }
    )


def test_basic_indicators():
    flat = pd.Series([10.0] * 30)
    assert ema(flat, 20).iloc[-1] == pytest.approx(10.0)
    assert ema(flat, 20).iloc[:19].isna().all()
    rising = pd.Series(np.arange(1.0, 40.0))
    assert rsi(rising, 14).iloc[-1] == pytest.approx(100.0)
    falling = pd.Series(np.arange(40.0, 1.0, -1))
    assert rsi(falling, 14).iloc[-1] == pytest.approx(0.0)
    h, l, c = pd.Series([11.0] * 40), pd.Series([9.0] * 40), pd.Series([10.0] * 40)
    assert atr(h, l, c, 14).iloc[-1] == pytest.approx(2.0)


def test_warmup_rows_are_hold_and_invalid():
    frame = compute_signals(_prices(np.linspace(100, 200, 150)))
    assert not frame["valid"].any()
    assert (frame["action"] == HOLD).all()
    assert explain(frame.iloc[-1])[0].startswith("Chưa đủ dữ liệu")


def test_uptrend_breakout_with_volume_is_buy():
    closes = np.linspace(100, 160, 260)
    volumes = np.full(260, 1000.0)
    volumes[-1] = 5000.0
    closes[-1] = closes[-2] * 1.03
    frame = compute_signals(_prices(closes, volumes))
    last = frame.iloc[-1]
    assert last["valid"]
    assert last["score_trend"] == 1.0
    assert last["score_breakout"] == 1.0
    assert last["score_volume"] == 1.0
    assert last["action"] == BUY
    assert len(explain(last)) == 5


def test_downtrend_breakdown_is_sell():
    closes = np.linspace(200, 100, 260)
    volumes = np.full(260, 1000.0)
    volumes[-1] = 5000.0
    closes[-1] = closes[-2] * 0.97
    last = compute_signals(_prices(closes, volumes)).iloc[-1]
    assert last["score_trend"] == -1.0
    assert last["score_breakout"] == -1.0
    assert last["action"] == SELL


def test_composite_threshold_boundaries():
    frame = compute_signals(_prices(np.linspace(100, 160, 260)))
    valid = frame[frame["valid"]]
    assert (valid.loc[valid["composite"] >= 0.4, "action"] == BUY).all()
    assert (valid.loc[valid["composite"] <= -0.4, "action"] == SELL).all()
    mid = valid[(valid["composite"] > -0.4) & (valid["composite"] < 0.4)]
    assert (mid["action"] == HOLD).all()


def test_stop_take_profit_and_weight_formula():
    rng = np.random.default_rng(1)
    closes = 100 * np.cumprod(1 + rng.normal(0, 0.02, 300))
    frame = compute_signals(_prices(closes, spread=0.02))
    row = frame.iloc[-1]
    assert row["stop_loss"] == pytest.approx(row["close"] - 2 * row["atr"])
    assert row["take_profit"] == pytest.approx(row["close"] + 3 * row["atr"])
    expected = min(0.35, 0.02 * row["close"] / (row["close"] - row["stop_loss"]))
    assert row["weight"] == pytest.approx(expected)
    assert 0 < row["weight"] <= 0.35


def test_signals_do_not_use_future_data():
    rng = np.random.default_rng(7)
    closes = 100 * np.cumprod(1 + rng.normal(0, 0.02, 320))
    volumes = rng.integers(500, 5000, 320).astype(float)
    full = compute_signals(_prices(closes, volumes))
    columns = ["composite", "action", "stop_loss", "take_profit", "weight"]
    for k in (210, 250, 300):
        truncated = compute_signals(_prices(closes[: k + 1], volumes[: k + 1]))
        a, b = full.loc[k, columns], truncated.iloc[-1][columns]
        assert a["action"] == b["action"]
        for name in ("composite", "stop_loss", "take_profit", "weight"):
            assert a[name] == pytest.approx(b[name], nan_ok=True)


def test_latest_signal_uses_last_closed_session():
    prices = _prices(np.linspace(100, 160, 260))
    sig = latest_signal(prices)
    assert sig["date"] == prices["date"].iloc[-1]
    assert sig["action"] in {BUY, SELL, HOLD}
    assert set(sig["scores"]) == {"trend", "momentum", "volume", "breakout"}
