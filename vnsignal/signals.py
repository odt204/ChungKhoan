"""Engine tín hiệu: 4 luật có giải thích, gộp composite, SL/TP và tỷ trọng.

Mọi cột tại phiên t chỉ dùng dữ liệu đến hết phiên t (không nhìn tương lai).
Tín hiệu được tính sau khi phiên đóng cửa; lệnh (nếu có) chỉ khớp từ phiên kế tiếp.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from vnsignal.indicators import atr, ema, macd, rsi

BUY = "MUA"
SELL = "BÁN"
HOLD = "GIỮ"

DEFAULTS: dict[str, Any] = {
    "composite_threshold": 0.4,
    "stop_loss_atr_multiple": 2.0,
    "take_profit_atr_multiple": 3.0,
    "max_weight": 0.35,
    "risk_fraction": 0.02,
    "trend_ema_periods": [20, 50, 200],
    "rsi_period": 14,
    "atr_period": 14,
    "breakout_period": 20,
    "volume_spike_period": 20,
    "volume_spike_multiple": 2.0,
    "macd_fast": 12,
    "macd_slow": 26,
    "macd_signal": 9,
}


def _params(config: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(DEFAULTS)
    if config:
        params.update(config.get("signals", {}))
    return params


def _sign(series: pd.Series) -> pd.Series:
    return np.sign(series)


def compute_signals(prices: pd.DataFrame, config: dict[str, Any] | None = None) -> pd.DataFrame:
    """Nhận DataFrame giá theo schema Phase 1, trả thêm cột chỉ báo, điểm và hành động."""
    p = _params(config)
    frame = prices.copy().reset_index(drop=True)
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = frame[column].astype(float)
    close, high, low, volume = frame["close"], frame["high"], frame["low"], frame["volume"]

    e_fast, e_mid, e_slow = (int(x) for x in p["trend_ema_periods"])
    frame["ema_fast"] = ema(close, e_fast)
    frame["ema_mid"] = ema(close, e_mid)
    frame["ema_slow"] = ema(close, e_slow)
    frame["rsi"] = rsi(close, int(p["rsi_period"]))
    _, _, frame["macd_hist"] = macd(
        close, int(p["macd_fast"]), int(p["macd_slow"]), int(p["macd_signal"])
    )
    frame["atr"] = atr(high, low, close, int(p["atr_period"]))
    vp = int(p["volume_spike_period"])
    frame["volume_avg"] = volume.rolling(vp, min_periods=vp).mean().shift(1)
    bp = int(p["breakout_period"])
    frame["prior_high"] = high.rolling(bp, min_periods=bp).max().shift(1)
    frame["prior_low"] = low.rolling(bp, min_periods=bp).min().shift(1)

    # 1) Xu hướng: trung bình dấu của close>EMA20, EMA20>EMA50, EMA50>EMA200.
    frame["score_trend"] = (
        _sign(close - frame["ema_fast"])
        + _sign(frame["ema_fast"] - frame["ema_mid"])
        + _sign(frame["ema_mid"] - frame["ema_slow"])
    ) / 3.0

    # 2) Động lượng: RSI 50–70 → +1; 30–50 → -1; quá mua (>70)/quá bán (<30) → 0. MACD hist dấu.
    r = frame["rsi"]
    rsi_component = pd.Series(0.0, index=frame.index)
    rsi_component[(r > 50) & (r <= 70)] = 1.0
    rsi_component[(r >= 30) & (r < 50)] = -1.0
    macd_component = _sign(frame["macd_hist"]).fillna(0.0)
    frame["score_momentum"] = (rsi_component + macd_component) / 2.0

    # 3) Volume đột biến: KL ≥ k × TB 20 phiên trước; hướng theo phiên tăng/giảm.
    spike = volume >= float(p["volume_spike_multiple"]) * frame["volume_avg"]
    direction = _sign(close - close.shift(1)).fillna(0.0)
    frame["volume_spike"] = spike
    frame["score_volume"] = np.where(spike, direction, 0.0)

    # 4) Breakout 20 phiên: đóng cửa vượt đỉnh / thủng đáy 20 phiên trước đó.
    frame["score_breakout"] = np.select(
        [close > frame["prior_high"], close < frame["prior_low"]], [1.0, -1.0], 0.0
    )

    required = ["ema_slow", "rsi", "macd_hist", "atr", "volume_avg", "prior_high", "prior_low"]
    frame["valid"] = frame[required].notna().all(axis=1) & (frame["atr"] > 0)
    frame["composite"] = (
        frame["score_trend"] + frame["score_momentum"] + frame["score_volume"] + frame["score_breakout"]
    ) / 4.0
    threshold = float(p["composite_threshold"])
    frame["action"] = np.select(
        [~frame["valid"], frame["composite"] >= threshold - 1e-12, frame["composite"] <= -threshold + 1e-12],
        [HOLD, BUY, SELL],
        HOLD,
    )
    frame.loc[~frame["valid"], "composite"] = np.nan

    frame["stop_loss"] = close - float(p["stop_loss_atr_multiple"]) * frame["atr"]
    frame["take_profit"] = close + float(p["take_profit_atr_multiple"]) * frame["atr"]
    risk = (close - frame["stop_loss"]).where(lambda s: s > 0)
    frame["weight"] = np.minimum(float(p["max_weight"]), float(p["risk_fraction"]) * close / risk)
    frame.loc[~frame["valid"], ["stop_loss", "take_profit", "weight"]] = np.nan
    return frame


def explain(row: pd.Series) -> list[str]:
    """Giải thích bằng tiếng Việt cho một phiên đã tính tín hiệu."""
    if not bool(row.get("valid", False)):
        return ["Chưa đủ dữ liệu để tính đủ chỉ báo (cần tối thiểu ~200 phiên)."]

    def fmt(x: float) -> str:
        return f"{x:,.0f}".replace(",", ".")

    lines: list[str] = []
    st = row["score_trend"]
    trend_word = "tăng" if st > 0 else "giảm" if st < 0 else "trung tính"
    lines.append(
        f"Xu hướng {trend_word} ({st:+.2f}): giá {fmt(row['close'])}, EMA20 {fmt(row['ema_fast'])}, "
        f"EMA50 {fmt(row['ema_mid'])}, EMA200 {fmt(row['ema_slow'])}."
    )
    r = row["rsi"]
    rsi_note = "quá mua" if r > 70 else "quá bán" if r < 30 else "vùng mạnh" if r > 50 else "vùng yếu"
    macd_word = "dương" if row["macd_hist"] > 0 else "âm" if row["macd_hist"] < 0 else "bằng 0"
    lines.append(
        f"Động lượng ({row['score_momentum']:+.2f}): RSI14 = {r:.1f} ({rsi_note}), MACD histogram {macd_word}."
    )
    ratio = row["volume"] / row["volume_avg"] if row["volume_avg"] else math.nan
    if row["volume_spike"]:
        lines.append(f"Khối lượng đột biến ({row['score_volume']:+.0f}): gấp {ratio:.1f} lần TB 20 phiên.")
    else:
        lines.append(f"Khối lượng bình thường (0): bằng {ratio:.1f} lần TB 20 phiên.")
    sb = row["score_breakout"]
    if sb > 0:
        lines.append(f"Breakout (+1): đóng cửa vượt đỉnh 20 phiên {fmt(row['prior_high'])}.")
    elif sb < 0:
        lines.append(f"Breakdown (-1): đóng cửa thủng đáy 20 phiên {fmt(row['prior_low'])}.")
    else:
        lines.append(
            f"Chưa breakout (0): giá nằm trong vùng {fmt(row['prior_low'])}–{fmt(row['prior_high'])}."
        )
    lines.append(
        f"Điểm tổng hợp {row['composite']:+.2f} (MUA nếu ≥ +0,40; BÁN nếu ≤ -0,40) → {row['action']}."
    )
    return lines


def latest_signal(prices: pd.DataFrame, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Tín hiệu của phiên đã đóng mới nhất có trong dữ liệu."""
    frame = compute_signals(prices, config)
    if frame.empty:
        return {"date": None, "action": HOLD, "reasons": ["Chưa có dữ liệu."]}
    row = frame.iloc[-1]

    def num(x: Any) -> float | None:
        return None if pd.isna(x) else float(x)

    return {
        "date": str(row["date"]),
        "action": str(row["action"]),
        "close": num(row["close"]),
        "composite": num(row["composite"]),
        "scores": {
            "trend": num(row["score_trend"]),
            "momentum": num(row["score_momentum"]),
            "volume": num(row["score_volume"]),
            "breakout": num(row["score_breakout"]),
        },
        "stop_loss": num(row["stop_loss"]),
        "take_profit": num(row["take_profit"]),
        "weight": num(row["weight"]),
        "reasons": explain(row),
    }
