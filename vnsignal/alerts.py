"""Cảnh báo Telegram: đổi tín hiệu, digest cuối ngày, chạm SL/TP trong phiên. Chống trùng qua alert_state.json."""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Callable

from vnsignal.storage import FileStore, _atomic_text_write

Sender = Callable[[str], Any]
SELL = "BÁN"


def _vnd(x: float | None) -> str:
    return "chưa có dữ liệu" if x is None else f"{x:,.0f}".replace(",", ".")


def _pct(x: float | None) -> str:
    return "chưa có dữ liệu" if x is None else f"{x * 100:+.2f}%".replace(".", ",")


def state_path(store: FileStore):
    return store.root / "alert_state.json"


def load_state(store: FileStore) -> dict[str, Any]:
    path = state_path(store)
    if not path.exists():
        return {"last_action": {}, "digest_sent": None, "intraday": {"date": None, "sent": {}}}
    state = json.loads(path.read_text(encoding="utf-8"))
    state.setdefault("last_action", {})
    state.setdefault("digest_sent", None)
    state.setdefault("intraday", {"date": None, "sent": {}})
    return state


def save_state(store: FileStore, state: dict[str, Any]) -> None:
    _atomic_text_write(state_path(store), json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _pages_line() -> str:
    url = os.getenv("VNSIGNAL_PAGES_URL", "").strip()
    return f"\nChi tiết: {url}" if url else ""


def ticker_line(s: dict[str, Any]) -> str:
    conf = "chưa có dữ liệu" if s.get("confidence") is None else f"{s['confidence']}/100 ({s['confidence_label']})"
    return (
        f"{s['ticker']}: {s['action']} · đóng cửa {_vnd(s.get('close'))} ({_pct(s.get('change_pct'))}) · "
        f"tin cậy {conf}"
    )


def change_message(s: dict[str, Any], previous: str) -> str:
    lines = [
        f"🔔 VNSignal: {s['ticker']} đổi tín hiệu {previous} → {s['action']} (phiên {s['session_date']})",
        ticker_line(s),
        s.get("advice", ""),
        "Vì sao?",
        *[f"• {r}" for r in s.get("reasons", [])],
    ]
    if s.get("sentiment", {}).get("status") == "chưa chấm":
        lines.append("⚠ Sentiment chưa chấm — độ tin cậy chỉ dựa trên kỹ thuật.")
    return "\n".join(lines) + _pages_line()


def digest_text(summary: dict[str, Any]) -> str:
    lines = [f"📊 VNSignal — tổng kết phiên {summary.get('session_date') or 'chưa có dữ liệu'}"]
    for s in summary["tickers"].values():
        if not s.get("session_date"):
            lines.append(f"{s['ticker']}: chưa có dữ liệu")
            continue
        lines.append(ticker_line(s))
        lines.append(f"  → {s.get('advice', '')}")
        if s.get("sentiment", {}).get("status") == "chưa chấm":
            lines.append("  ⚠ Sentiment chưa chấm")
    for warning in summary.get("warnings", []):
        lines.append(f"⚠ {warning}")
    lines.append("Không phải khuyến nghị đầu tư; hệ thống không đặt lệnh.")
    return "\n".join(lines) + _pages_line()


def run_eod_alerts(summary: dict[str, Any], store: FileStore, sender: Sender) -> dict[str, int]:
    """Gửi cảnh báo đổi tín hiệu + digest (mỗi phiên 1 lần). State chỉ cập nhật sau khi gửi thành công."""
    state = load_state(store)
    changes = 0
    try:
        for ticker, s in summary["tickers"].items():
            if not s.get("session_date"):
                continue
            prev = state["last_action"].get(ticker)
            if prev and prev.get("date") == s["session_date"] and prev.get("action") == s["action"]:
                continue
            if prev and prev.get("action") != s["action"]:
                sender(change_message(s, prev["action"]))
                changes += 1
            state["last_action"][ticker] = {"action": s["action"], "date": s["session_date"]}
        digest = 0
        session = summary.get("session_date")
        if session and state.get("digest_sent") != session:
            sender(digest_text(summary))
            state["digest_sent"] = session
            digest = 1
    finally:
        save_state(store, state)
    return {"changes": changes, "digest": digest}


def in_session(now: datetime, config: dict[str, Any]) -> bool:
    cfg = config.get("intraday", {})
    start = datetime.strptime(cfg.get("session_start", "09:00"), "%H:%M").time()
    end = datetime.strptime(cfg.get("session_end", "15:00"), "%H:%M").time()
    return now.weekday() < 5 and start <= now.time() <= end


def run_intraday_alerts(
    summary: dict[str, Any], quotes: dict[str, dict[str, Any]], store: FileStore, today: str, sender: Sender
) -> list[str]:
    """Mỗi mã tối đa 1 cảnh báo SL/TP mỗi ngày; bỏ qua mã đang có tín hiệu BÁN. Trả danh sách mã đã cảnh báo."""
    state = load_state(store)
    if state["intraday"].get("date") != today:
        state["intraday"] = {"date": today, "sent": {}}
    alerted: list[str] = []
    try:
        for ticker, s in summary["tickers"].items():
            quote = quotes.get(ticker)
            if not quote or s.get("action") == SELL or ticker in state["intraday"]["sent"]:
                continue
            sl, tp = s.get("stop_loss"), s.get("take_profit")
            hits = []
            if sl is not None and quote["low"] <= sl:
                hits.append(f"chạm cắt lỗ SL {_vnd(sl)} (thấp nhất {_vnd(quote['low'])})")
            if tp is not None and quote["high"] >= tp:
                hits.append(f"chạm chốt lời TP {_vnd(tp)} (cao nhất {_vnd(quote['high'])})")
            if not hits:
                continue
            sender(
                f"⏱ VNSignal trong phiên {today} {quote.get('time', '')}: {ticker} " + "; ".join(hits)
                + f".\nGiá tạm tính {_vnd(quote['price'])}. Tín hiệu hiện tại: {s['action']}."
                + "\nHệ thống không đặt lệnh — bạn tự quyết định." + _pages_line()
            )
            state["intraday"]["sent"][ticker] = ["SL" if "SL" in h else "TP" for h in hits]
            alerted.append(ticker)
    finally:
        save_state(store, state)
    return alerted


def error_message(step: str, exc: BaseException, context: str = "") -> str:
    from vnsignal.telegram import scrub

    detail = scrub(f"{type(exc).__name__}: {exc}")
    return f"❌ VNSignal lỗi ở bước {step}{f' ({context})' if context else ''}:\n{detail}"
