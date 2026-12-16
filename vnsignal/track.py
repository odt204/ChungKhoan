"""Kiểm chứng độ thực tế: chất lượng dữ liệu, lịch sử tín hiệu và nhật ký tín hiệu thật.

- Lịch sử tín hiệu: tính lại bằng engine hiện tại trên dữ liệu đã lưu (nhân quả, không nhìn tương lai),
  vào lệnh giả định ở giá mở cửa phiên sau tín hiệu, đo kết quả sau 5/10/20 phiên.
- Nhật ký tín hiệu thật (data/signal_log.jsonl): ghi lại đúng điều hệ thống đã nói tại thời điểm chạy,
  không bao giờ ghi đè; được chấm điểm khi có đủ phiên sau đó. Đây là phép thử forward thật sự.
"""

from __future__ import annotations

import json
from typing import Any

import pandas as pd

from vnsignal.signals import BUY, SELL
from vnsignal.storage import FileStore, _atomic_text_write

HORIZONS = (5, 10, 20)
OOS_START = "2024-01-01"


def _r(x: float | None, d: int = 4) -> float | None:
    return None if x is None or pd.isna(x) else round(float(x), d)


def data_quality(prices: pd.DataFrame) -> dict[str, Any]:
    if prices.empty:
        return {"status": "chưa có dữ liệu"}
    p = prices
    dates = pd.to_datetime(p["date"])
    gaps = dates.diff().dt.days
    bad_ohlc = (p["high"] < p[["open", "close"]].max(axis=1)) | (p["low"] > p[["open", "close"]].min(axis=1))
    return {
        "status": "ok",
        "sessions": int(len(p)),
        "first": str(p["date"].iloc[0]),
        "last": str(p["date"].iloc[-1]),
        "zero_volume": int((p["volume"] == 0).sum()),
        "bad_ohlc": int(bad_ohlc.sum()),
        "bad_ohlc_dates": [str(d) for d in p.loc[bad_ohlc, "date"].tolist()[:10]],
        "long_gaps": int((gaps > 10).sum()),
        "duplicates": int(p["date"].duplicated().sum()),
    }


def evaluate_from(frame: pd.DataFrame, idx: int, action: str, sl: float | None, tp: float | None) -> dict[str, Any]:
    """Kết quả của tín hiệu phát ra cuối phiên idx; vào lệnh giá mở cửa phiên idx+1."""
    n = len(frame)
    out: dict[str, Any] = {f"ret_{h}": None for h in HORIZONS}
    out.update(entry=None, first_hit=None, hit_session=None, outcome="chưa đủ dữ liệu")
    if idx + 1 >= n:
        return out
    entry = float(frame.at[idx + 1, "open"])
    out["entry"] = entry
    for h in HORIZONS:
        j = idx + h
        if j < n:
            out[f"ret_{h}"] = _r(float(frame.at[j, "close"]) / entry - 1)
    if action == BUY and sl is not None and tp is not None:
        for k in range(idx + 1, min(n, idx + 1 + max(HORIZONS))):
            lo, hi = float(frame.at[k, "low"]), float(frame.at[k, "high"])
            if lo <= sl:  # thận trọng: cùng phiên chạm cả hai thì tính SL trước
                out.update(first_hit="SL", hit_session=k - idx)
                break
            if hi >= tp:
                out.update(first_hit="TP", hit_session=k - idx)
                break
    final = out[f"ret_{max(HORIZONS)}"]
    if out["first_hit"] == "TP":
        out["outcome"] = "đúng"
    elif out["first_hit"] == "SL":
        out["outcome"] = "sai"
    elif final is not None:
        good = final > 0 if action == BUY else final < 0
        out["outcome"] = "đúng" if good else "sai"
    return out


def signal_events(frame: pd.DataFrame, start: str = OOS_START) -> list[dict[str, Any]]:
    """Các lần tín hiệu chuyển sang MUA hoặc BÁN (từ trạng thái khác) kể từ `start`."""
    events = []
    prev = None
    for i in range(len(frame)):
        action = frame.at[i, "action"]
        if str(frame.at[i, "date"]) >= start and action in (BUY, SELL) and action != prev and frame.at[i, "valid"]:
            sl = _r(frame.at[i, "stop_loss"], 2)
            tp = _r(frame.at[i, "take_profit"], 2)
            row = {
                "date": str(frame.at[i, "date"]), "action": action, "close": _r(frame.at[i, "close"], 2),
                "composite": _r(frame.at[i, "composite"], 3), "stop_loss": sl, "take_profit": tp,
            }
            row.update(evaluate_from(frame, i, action, sl, tp))
            events.append(row)
        prev = action
    return events


def aggregate(events: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for action in (BUY, SELL):
        rows = [e for e in events if e["action"] == action]
        done = [e for e in rows if e["outcome"] != "chưa đủ dữ liệu"]
        stats: dict[str, Any] = {"count": len(rows), "evaluated": len(done)}
        stats["hit_rate"] = _r(sum(e["outcome"] == "đúng" for e in done) / len(done)) if done else None
        for h in HORIZONS:
            vals = [e[f"ret_{h}"] for e in rows if e[f"ret_{h}"] is not None]
            stats[f"avg_ret_{h}"] = _r(sum(vals) / len(vals)) if vals else None
        if action == BUY:
            stats["tp_first"] = sum(e["first_hit"] == "TP" for e in rows)
            stats["sl_first"] = sum(e["first_hit"] == "SL" for e in rows)
        out[action] = stats
    return out


# ---------- Nhật ký tín hiệu thật (forward) ----------

def log_path(store: FileStore):
    return store.root / "signal_log.jsonl"


def read_log(store: FileStore) -> list[dict[str, Any]]:
    path = log_path(store)
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def append_log(store: FileStore, summary: dict[str, Any]) -> int:
    """Ghi tín hiệu của phiên đã đóng; mỗi (ngày, mã) chỉ ghi một lần, không bao giờ ghi đè."""
    rows = read_log(store)
    seen = {(r["date"], r["ticker"]) for r in rows}
    added = 0
    for ticker, s in summary["tickers"].items():
        if not s.get("session_date") or s.get("status") != "ok":
            continue
        key = (s["session_date"], ticker)
        if key in seen:
            continue
        rows.append({
            "date": s["session_date"], "ticker": ticker, "action": s["action"], "close": s["close"],
            "composite": s["composite"], "confidence": s["confidence"], "stop_loss": s["stop_loss"],
            "take_profit": s["take_profit"], "logged_at": summary["generated_at"],
        })
        seen.add(key)
        added += 1
    if added:
        rows.sort(key=lambda r: (r["date"], r["ticker"]))
        _atomic_text_write(log_path(store), "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows))
    return added


def evaluate_log(store: FileStore, frames: dict[str, pd.DataFrame]) -> list[dict[str, Any]]:
    out = []
    for row in read_log(store):
        frame = frames.get(row["ticker"])
        result: dict[str, Any] = dict(row)
        result["ret_5"] = None
        if frame is None:
            result.update(outcome="chưa có dữ liệu")
        else:
            idx = frame.index[frame["date"] == row["date"]]
            if len(idx) == 0:
                result.update(outcome="chưa có dữ liệu")
            elif row["action"] in (BUY, SELL):
                result.update(evaluate_from(frame, int(idx[0]), row["action"], row.get("stop_loss"), row.get("take_profit")))
            else:
                i = int(idx[0])
                j = i + 5
                result["ret_5"] = _r(float(frame.at[j, "close"]) / float(frame.at[i, "close"]) - 1) if j < len(frame) else None
                result["outcome"] = "không áp dụng (GIỮ)"
        out.append(result)
    return sorted(out, key=lambda r: (r["date"], r["ticker"]), reverse=True)


def build_track(store: FileStore, frames: dict[str, pd.DataFrame], prices: dict[str, pd.DataFrame]) -> dict[str, Any]:
    tickers = {}
    all_events: list[dict[str, Any]] = []
    for ticker, frame in frames.items():
        events = signal_events(frame)
        all_events.extend(events)
        tickers[ticker] = {
            "quality": data_quality(prices[ticker]),
            "events": list(reversed(events)),
            "stats": aggregate(events),
            "markers": [{"time": e["date"], "action": e["action"]} for e in events],
        }
    log = evaluate_log(store, frames)
    first = min((r["date"] for r in log), default=None)
    return {
        "since": OOS_START,
        "horizons": list(HORIZONS),
        "tickers": tickers,
        "overall": aggregate(all_events),
        "log": log,
        "log_since": first,
    }
