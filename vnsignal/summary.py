"""Dựng data/summary.json: dữ liệu công khai cho dashboard, bot và client khác.

Không chứa secret, vốn hay số tiền tuyệt đối của tài khoản: chỉ giá cổ phiếu công khai, %, điểm.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from vnsignal.backtest import walk_forward
from vnsignal.pipeline import PipelineError, exchange_of, market_rules
from vnsignal.sentiment import NO_NEWS, UNSCORED, confidence_adjustment, summarize_sentiment
from vnsignal.signals import BUY, HOLD, SELL, compute_signals, explain
from vnsignal.storage import FileStore, _atomic_text_write

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SCHEMA_VERSION = 1
PERIODS = {
    "in_sample": ("2020-01-01", "2023-12-31"),
    "out_of_sample": ("2024-01-01", None),
}
PERIOD_LABELS = {"in_sample": "In-sample 2020–2023", "out_of_sample": "Out-of-sample 2024–nay"}
DISCLAIMER = (
    "Thông tin chỉ mang tính tham khảo, không phải khuyến nghị đầu tư. Hệ thống không đặt lệnh "
    "và không kết nối tài khoản chứng khoán. Kết quả quá khứ không đảm bảo tương lai."
)


def vn_now() -> datetime:
    return datetime.now(VN_TZ)


def technical_confidence(action: str, composite: float | None, threshold: float = 0.4) -> int | None:
    """100×|điểm tổng hợp| cho mọi hành động: mức đồng thuận của 4 luật.

    GIỮ thường có độ tin cậy thấp (< 40) — nghĩa là chưa có tín hiệu rõ, không phải "chắc chắn nên giữ".
    """
    if composite is None or pd.isna(composite):
        return None
    return int(round(min(100.0, 100 * abs(float(composite)))))


def confidence_label(value: int | None) -> str:
    if value is None:
        return "chưa có dữ liệu"
    if value >= 70:
        return "Cao"
    if value >= 40:
        return "Trung bình"
    return "Thấp"


def _vnd(x: float | None) -> str:
    return "chưa có dữ liệu" if x is None else f"{x:,.0f}".replace(",", ".")


def advice(action: str, valid: bool, weight: float | None, sl: float | None, tp: float | None) -> str:
    if not valid:
        return "Chưa có dữ liệu đủ để đưa ra gợi ý."
    if action == BUY:
        return (
            f"Có thể cân nhắc MUA. Nếu mua, chỉ dùng tối đa {weight:.0%} vốn cho mã này, "
            f"đặt cắt lỗ ở {_vnd(sl)} và chốt lời dự kiến ở {_vnd(tp)}."
        )
    if action == SELL:
        return "Tín hiệu BÁN: không nên mua mới. Nếu đang nắm giữ, cân nhắc giảm hoặc thoát vị thế."
    return (
        "Chưa có tín hiệu rõ ràng (GIỮ). Đang có cổ phiếu thì tiếp tục giữ và theo dõi mức cắt lỗ "
        f"{_vnd(sl)}; chưa có thì chưa nên mua."
    )


def _num(x: Any, digits: int | None = None) -> float | None:
    if x is None or pd.isna(x):
        return None
    return round(float(x), digits) if digits is not None else float(x)


def _company_name(store: FileStore, ticker: str) -> str:
    path = store.company_path(ticker)
    if not path.exists():
        return ticker
    data = json.loads(path.read_text(encoding="utf-8"))
    return str(data.get("viOrganName") or data.get("viOrganShortName") or ticker)


def read_intraday(store: FileStore) -> dict[str, Any]:
    path = store.root / "intraday.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def chart_series(frame: pd.DataFrame, sessions: int) -> dict[str, list]:
    tail = frame.tail(sessions)
    candles = [
        {"time": r.date, "open": r.open, "high": r.high, "low": r.low, "close": r.close}
        for r in tail.itertuples()
    ]

    def line(col: str) -> list[dict[str, Any]]:
        return [{"time": d, "value": round(float(v), 2)} for d, v in zip(tail["date"], tail[col]) if not pd.isna(v)]

    return {"candles": candles, "ema20": line("ema_fast"), "ema50": line("ema_mid"), "ema200": line("ema_slow")}


def ticker_summary(
    ticker: str, store: FileStore, config: dict[str, Any], intraday: dict[str, Any], today: date
) -> dict[str, Any]:
    prices = store.read_prices(ticker)
    if prices.empty:
        return {
            "ticker": ticker, "name": _company_name(store, ticker), "exchange": None,
            "status": "chưa có dữ liệu", "session_date": None, "close": None, "change_pct": None,
            "action": HOLD, "composite": None,
            "scores": {"trend": None, "momentum": None, "volume": None, "breakout": None},
            "confidence": None, "confidence_label": confidence_label(None), "technical_confidence": None,
            "sentiment_adjustment": 0,
            "sentiment": {"status": NO_NEWS, "score": None, "warning": None, "news": []},
            "advice": advice(HOLD, False, None, None, None), "reasons": ["Chưa có dữ liệu giá."],
            "stop_loss": None, "take_profit": None, "weight": None, "intraday": None,
        }
    frame = compute_signals(prices, config)
    row = frame.iloc[-1]
    prev_close = float(frame.iloc[-2]["close"]) if len(frame) > 1 else None
    action = str(row["action"])
    valid = bool(row["valid"])
    composite = _num(row["composite"], 3)
    threshold = float(config.get("signals", {}).get("composite_threshold", 0.4))
    tech = technical_confidence(action, composite, threshold)
    session_date = date.fromisoformat(str(row["date"]))
    sentiment = summarize_sentiment(ticker, store, config, session_date)
    max_adj = int(config.get("sentiment", {}).get("max_adjustment", 10))
    adj = confidence_adjustment(action, sentiment, max_adj, composite)
    final = None if tech is None else max(0, min(100, tech + adj))
    try:
        exchange = exchange_of(ticker, store)
    except PipelineError:
        exchange = None
    live = (intraday.get("tickers") or {}).get(ticker) if intraday.get("date") == today.isoformat() else None
    weight = _num(row["weight"], 4)
    sl, tp = _num(row["stop_loss"], 0), _num(row["take_profit"], 0)
    return {
        "ticker": ticker,
        "name": _company_name(store, ticker),
        "exchange": exchange,
        "status": "ok" if valid else "chưa đủ dữ liệu",
        "session_date": session_date.isoformat(),
        "close": _num(row["close"]),
        "change_pct": None if prev_close is None else round(float(row["close"]) / prev_close - 1, 4),
        "action": action,
        "composite": composite,
        "scores": {
            "trend": _num(row["score_trend"], 3),
            "momentum": _num(row["score_momentum"], 3),
            "volume": _num(row["score_volume"], 3),
            "breakout": _num(row["score_breakout"], 3),
        },
        "confidence": final,
        "confidence_label": confidence_label(final),
        "technical_confidence": tech,
        "sentiment_adjustment": adj,
        "sentiment": {
            "status": sentiment["status"],
            "score": sentiment["score"],
            "warning": sentiment.get("warning"),
            "news": sentiment["news"][:10],
        },
        "advice": advice(action, valid, weight, sl, tp),
        "reasons": explain(row),
        "stop_loss": sl,
        "take_profit": tp,
        "weight": weight,
        "intraday": live,
        "_frame": frame,  # nội bộ, bị bỏ trước khi ghi JSON
    }


def backtest_block(frame: pd.DataFrame, ticker: str, store: FileStore, config: dict[str, Any], capital: float | None):
    if capital is None:
        return {"status": "chưa có dữ liệu", "reason": "thiếu VNSIGNAL_BACKTEST_CAPITAL nên chưa chạy backtest"}
    try:
        rules = market_rules(ticker, store, config)
        result = walk_forward(frame, rules, capital, PERIODS)
    except (PipelineError, ValueError, KeyError) as exc:
        return {"status": "chưa có dữ liệu", "reason": str(exc)}
    for name, block in result.items():
        block["label"] = PERIOD_LABELS[name]
    return {"status": "ok", "periods": result}


def build_summary(
    store: FileStore, config: dict[str, Any], tickers: list[str], capital: float | None = None,
    now: datetime | None = None, frames_out: dict[str, pd.DataFrame] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Trả (summary công khai, dữ liệu biểu đồ). `frames_out` (nếu có) nhận frame tín hiệu từng mã."""
    now = now or vn_now()
    intraday = read_intraday(store)
    sessions = int(config.get("site", {}).get("chart_sessions", 250))
    out: dict[str, Any] = {}
    charts: dict[str, Any] = {}
    warnings: list[str] = []
    for ticker in tickers:
        info = ticker_summary(ticker, store, config, intraday, now.date())
        frame = info.pop("_frame", None)
        if frame is not None:
            if frames_out is not None:
                frames_out[ticker] = frame
            charts[ticker] = chart_series(frame, sessions)
            info["backtest"] = backtest_block(frame, ticker, store, config, capital)
        else:
            info["backtest"] = {"status": "chưa có dữ liệu", "reason": "chưa có dữ liệu giá"}
        if info.get("sentiment", {}).get("status") == UNSCORED:
            warnings.append(f"{ticker}: {info['sentiment'].get('warning') or 'sentiment chưa chấm'}")
        out[ticker] = info
    dates = [v["session_date"] for v in out.values() if v.get("session_date")]
    summary = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now.isoformat(timespec="seconds"),
        "timezone": "Asia/Ho_Chi_Minh",
        "session_date": max(dates) if dates else None,
        "tickers": out,
        "warnings": warnings,
        "intraday_updated_at": intraday.get("updated_at") if intraday.get("date") == now.date().isoformat() else None,
        "disclaimer": DISCLAIMER,
    }
    return summary, charts


def write_summary(store: FileStore, summary: dict[str, Any]) -> str:
    text = json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _atomic_text_write(store.root / "summary.json", text)
    return text
