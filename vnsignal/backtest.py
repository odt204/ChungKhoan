"""Backtest một mã theo luật thị trường Việt Nam, chỉ báo cáo tỷ lệ phần trăm.

Giả định (ghi rõ trong báo cáo):
- Tín hiệu tính sau khi phiên t đóng cửa; lệnh MUA khớp giá mở cửa phiên t+1.
- Không mua được nếu giá mở cửa ở mức trần; không bán được nếu cả phiên nằm ở giá sàn
  (high ≤ sàn) hoặc phiên có khối lượng 0. Lệnh không khớp được dời sang phiên sau.
- Mua phiên T (chỉ số i): chỉ bán được từ chiều phiên T+2 (giá đóng cửa phiên i+2);
  từ phiên i+3 bán được cả phiên.
- SL/TP cố định theo phiên phát tín hiệu: SL = close − 2×ATR14, TP = close + 3×ATR14.
  Chạm SL/TP trong phiên bán được cả ngày → khớp tại SL/TP (hoặc giá mở cửa nếu gap qua).
  Nếu chạm cùng ngày cả SL và TP → giả định SL trước (thận trọng).
  Chạm SL trước khi về hàng → bán chiều T+2 (giá đóng cửa phiên i+2), dù giá đã hồi hay giảm sâu hơn.
- Tín hiệu BÁN khi đang giữ → bán giá mở cửa phiên sau (hoặc chiều T+2 nếu chưa về hàng).
- Phí giao dịch 0,15% mỗi chiều, thuế bán 0,1%, lô 100 cổ phiếu, mỗi mã tối đa 1 vị thế.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from vnsignal.signals import BUY, SELL

EPS = 1e-3

ASSUMPTIONS = [
    "Tham số cố định theo đặc tả (config.yaml), KHÔNG tối ưu trên in-sample hay out-of-sample.",
    "Giá là giá điều chỉnh của VCI; trần/sàn tính theo đóng cửa điều chỉnh phiên trước (sai lệch nhỏ ở ngày GDKHQ).",
    "Lệnh khớp giá mở cửa phiên sau tín hiệu; không mô phỏng trượt giá, bước giá, thanh khoản sổ lệnh.",
    "Mua ở giá trần coi như không khớp; phiên nằm sàn (high ≤ sàn) hoặc KL = 0 coi như không bán được.",
    "Hàng mua phiên T bán được từ chiều T+2 (giá đóng cửa); SL chạm trước đó → bán chiều T+2.",
    "Mỗi mã backtest độc lập trên vốn giả định từ env; chỉ báo cáo %; cổ tức tiền mặt chỉ phản ánh qua giá điều chỉnh.",
    "Chiến lược giải ngân tối đa 35% vốn mỗi lệnh, buy-and-hold giải ngân ~100%: CAGR và drawdown "
    "phản ánh cả khác biệt mức giải ngân, không chỉ chất lượng tín hiệu.",
    "Giai đoạn bắt đầu từ phiên đầu tiên có đủ chỉ báo (EMA200); buy-and-hold dùng cùng ngày bắt đầu/kết thúc.",
    "ACV có 6 phiên 22–29/07/2021 KL = 0 và open > high trong dữ liệu VCI (giữ nguyên, coi là không giao dịch).",
]


@dataclass
class MarketRules:
    price_limit: float
    commission_rate: float = 0.0015
    sell_tax_rate: float = 0.001
    lot_size: int = 100
    settlement_days: int = 2


@dataclass
class Trade:
    entry_date: str
    entry_price: float
    shares: int
    exit_date: str | None = None
    exit_price: float | None = None
    exit_reason: str | None = None
    cost: float = 0.0
    proceeds: float = 0.0

    @property
    def return_pct(self) -> float | None:
        if self.exit_price is None:
            return None
        return self.proceeds / self.cost - 1.0


@dataclass
class Result:
    start: str
    end: str
    equity: pd.Series
    trades: list[Trade] = field(default_factory=list)
    exposure: float = 0.0


def _lots(cash: float, price: float, rules: MarketRules, weight: float = 1.0) -> int:
    budget = cash * weight
    per_share = price * (1.0 + rules.commission_rate)
    lots = math.floor(budget / per_share / rules.lot_size + 1e-9)
    shares = lots * rules.lot_size
    while shares > 0 and shares * per_share > cash + 1e-6:
        shares -= rules.lot_size
    return max(shares, 0)


def _limits(prev_close: float, rules: MarketRules) -> tuple[float, float]:
    return prev_close * (1 + rules.price_limit), prev_close * (1 - rules.price_limit)


def _period_slice(frame: pd.DataFrame, start: str, end: str | None) -> tuple[int, int]:
    mask = (frame["date"] >= start) & (frame["valid"])
    if end:
        mask &= frame["date"] <= end
    if not mask.any():
        raise ValueError(f"chưa có dữ liệu hợp lệ trong giai đoạn {start}–{end or 'nay'}")
    first = int(mask.idxmax())
    last = int(mask[::-1].idxmax())
    if first < 1:
        raise ValueError("cần ít nhất một phiên trước giai đoạn để tính trần/sàn")
    return first, last


def run_strategy(frame: pd.DataFrame, rules: MarketRules, capital: float, start: str, end: str | None) -> Result:
    """`frame` là output của compute_signals (toàn bộ lịch sử, đã tính nhân quả)."""
    first, last = _period_slice(frame, start, end)
    cash = capital
    shares = 0
    trade: Trade | None = None
    entry_idx = -1
    sl = tp = math.nan
    pending_exit: str | None = None
    pending_buy: dict[str, float] | None = None
    trades: list[Trade] = []
    equity: list[float] = []
    held_days = 0
    fee, tax = rules.commission_rate, rules.sell_tax_rate

    def sell(i: int, price: float, reason: str) -> None:
        nonlocal cash, shares, trade, pending_exit, entry_idx
        assert trade is not None
        proceeds = shares * price * (1 - fee - tax)
        cash += proceeds
        trade.exit_date = str(frame.at[i, "date"])
        trade.exit_price = price
        trade.exit_reason = reason
        trade.proceeds = proceeds
        trades.append(trade)
        shares, trade, pending_exit, entry_idx = 0, None, None, -1

    for i in range(first, last + 1):
        o, h, lo, c, v = (float(frame.at[i, k]) for k in ("open", "high", "low", "close", "volume"))
        ceil, floor = _limits(float(frame.at[i - 1, "close"]), rules)
        tradable = v > 0
        can_sell = tradable and h > floor * (1 + EPS)

        # Lệnh MUA chờ từ tín hiệu phiên trước → khớp giá mở cửa.
        if pending_buy is not None and shares == 0:
            if tradable and o < ceil * (1 - EPS):
                qty = _lots(cash, o, rules, pending_buy["weight"])
                if qty > 0:
                    cost = qty * o * (1 + fee)
                    cash -= cost
                    shares = qty
                    trade = Trade(str(frame.at[i, "date"]), o, qty, cost=cost)
                    entry_idx = i
                    sl, tp = pending_buy["sl"], pending_buy["tp"]
            pending_buy = None

        if shares > 0:
            age = i - entry_idx
            full_day = age >= rules.settlement_days + 1
            afternoon = age == rules.settlement_days
            # a) Lệnh bán chờ từ trước → bán ngay khi được phép.
            if pending_exit and full_day and can_sell:
                sell(i, min(max(o, floor), ceil), pending_exit)
            if shares > 0:
                hit_sl = lo <= sl
                hit_tp = h >= tp
                if full_day:
                    if hit_sl and can_sell:
                        sell(i, max(min(o, sl), floor), "Chạm cắt lỗ (SL)")
                    elif hit_sl:
                        pending_exit = "Chạm SL nhưng kẹt sàn, bán phiên sau"
                    elif hit_tp and can_sell:
                        sell(i, min(max(o, tp), ceil), "Chạm chốt lời (TP)")
                else:
                    if hit_sl and not pending_exit:
                        pending_exit = "Chạm SL trước khi về hàng, bán chiều T+2"
                    if afternoon and can_sell:
                        if pending_exit:
                            sell(i, c, pending_exit)
                        elif c >= tp:
                            sell(i, c, "Đạt TP, bán chiều T+2")

        if shares > 0:
            held_days += 1
        equity.append(cash + shares * c)

        # Tín hiệu cuối phiên i (áp dụng từ phiên i+1).
        action = frame.at[i, "action"]
        if i < last:
            if shares > 0 and action == SELL and not pending_exit:
                pending_exit = "Tín hiệu BÁN"
            elif shares == 0 and action == BUY:
                w = float(frame.at[i, "weight"])
                if w > 0:
                    pending_buy = {
                        "weight": w,
                        "sl": float(frame.at[i, "stop_loss"]),
                        "tp": float(frame.at[i, "take_profit"]),
                    }

    if shares > 0 and trade is not None:
        # Vị thế còn mở: định giá thanh lý (trừ phí + thuế), không tính vào win rate.
        equity[-1] = cash + shares * float(frame.at[last, "close"]) * (1 - fee - tax)
        trades.append(trade)
    dates = frame.loc[first:last, "date"].astype(str).tolist()
    return Result(dates[0], dates[-1], pd.Series(equity, index=dates), trades, held_days / len(dates))


def run_buy_and_hold(frame: pd.DataFrame, rules: MarketRules, capital: float, start: str, end: str | None) -> Result:
    first, last = _period_slice(frame, start, end)
    cash, shares = capital, 0
    equity: list[float] = []
    trade: Trade | None = None
    for i in range(first, last + 1):
        o, v, c = (float(frame.at[i, k]) for k in ("open", "volume", "close"))
        ceil, _ = _limits(float(frame.at[i - 1, "close"]), rules)
        if shares == 0 and v > 0 and o < ceil * (1 - EPS):
            shares = _lots(cash, o, rules)
            cost = shares * o * (1 + rules.commission_rate)
            cash -= cost
            trade = Trade(str(frame.at[i, "date"]), o, shares, cost=cost)
        equity.append(cash + shares * c)
    if shares > 0:
        equity[-1] = cash + shares * float(frame.at[last, "close"]) * (
            1 - rules.commission_rate - rules.sell_tax_rate
        )
    dates = frame.loc[first:last, "date"].astype(str).tolist()
    return Result(dates[0], dates[-1], pd.Series(equity, index=dates), [trade] if trade else [], 1.0)


def metrics(result: Result) -> dict[str, Any]:
    eq = result.equity
    days = (pd.Timestamp(result.end) - pd.Timestamp(result.start)).days
    closed = [t for t in result.trades if t.exit_price is not None]
    wins = [t for t in closed if (t.return_pct or 0) > 0]
    running_max = eq.cummax()
    drawdown = (eq / running_max - 1.0).min()
    return {
        "start": result.start,
        "end": result.end,
        "final_value": float(eq.iloc[-1]),
        "days": days,
        "max_drawdown": float(drawdown),
        "closed_trades": len(closed),
        "open_trades": len(result.trades) - len(closed),
        "win_rate": (len(wins) / len(closed)) if closed else None,
        "exposure": result.exposure,
    }


def summarize(result: Result, capital: float) -> dict[str, Any]:
    m = metrics(result)
    total = m["final_value"] / capital - 1.0
    years = m["days"] / 365.25
    m["total_return"] = total
    m["cagr"] = (m["final_value"] / capital) ** (1 / years) - 1.0 if years > 0 and m["final_value"] > 0 else None
    del m["final_value"]  # không xuất số tiền tuyệt đối
    return m


def compare(strategy: dict[str, Any], benchmark: dict[str, Any]) -> str:
    sc, bc = strategy["cagr"], benchmark["cagr"]
    if sc is None or bc is None:
        return "chưa có dữ liệu"
    verdict = "TỐT HƠN" if sc > bc else "KÉM HƠN"
    note = ""
    if sc < bc and strategy["max_drawdown"] > benchmark["max_drawdown"]:
        note = " (CAGR thấp hơn nhưng drawdown nhỏ hơn)"
    elif sc > bc and strategy["max_drawdown"] < benchmark["max_drawdown"]:
        note = " (CAGR cao hơn nhưng drawdown lớn hơn)"
    return verdict + note


def walk_forward(
    frame: pd.DataFrame, rules: MarketRules, capital: float, periods: dict[str, tuple[str, str | None]]
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name, (start, end) in periods.items():
        strat = summarize(run_strategy(frame, rules, capital, start, end), capital)
        bench = summarize(run_buy_and_hold(frame, rules, capital, start, end), capital)
        out[name] = {"strategy": strat, "buy_and_hold": bench, "verdict": compare(strat, bench)}
    return out
