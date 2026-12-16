"""Chỉ báo kỹ thuật nhân quả: giá trị tại phiên t chỉ dùng dữ liệu đến hết phiên t."""

from __future__ import annotations

import numpy as np
import pandas as pd


def ema(series: pd.Series, period: int) -> pd.Series:
    """EMA chuẩn (adjust=False); NaN cho tới khi đủ `period` phiên."""
    result = series.ewm(span=period, adjust=False).mean()
    result.iloc[: period - 1] = np.nan
    return result


def _wilder(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(alpha=1.0 / period, adjust=False).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """RSI Wilder; NaN cho `period` phiên đầu."""
    delta = close.diff()
    gain = _wilder(delta.clip(lower=0).fillna(0.0), period)
    loss = _wilder((-delta).clip(lower=0).fillna(0.0), period)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = gain / loss
        value = 100.0 - 100.0 / (1.0 + rs)
    value = value.where(loss != 0, np.where(gain > 0, 100.0, 50.0))
    value.iloc[:period] = np.nan
    return value


def macd(
    close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Trả về (macd, signal, histogram)."""
    line = close.ewm(span=fast, adjust=False).mean() - close.ewm(span=slow, adjust=False).mean()
    sig = line.ewm(span=signal, adjust=False).mean()
    hist = line - sig
    warmup = slow + signal - 2
    for item in (line, sig, hist):
        item.iloc[:warmup] = np.nan
    return line, sig, hist


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """ATR Wilder; NaN cho `period` phiên đầu."""
    prev_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    value = _wilder(true_range, period)
    value.iloc[:period] = np.nan
    return value
