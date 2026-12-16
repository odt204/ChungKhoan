"""Single command-line entry point for VNSignal."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from typing import Any, Callable

from vnsignal import alerts, telegram
from vnsignal.backtest import ASSUMPTIONS, walk_forward
from vnsignal.datasource import DataSourceError, VCIDataSource
from vnsignal.pipeline import (
    PipelineError,
    backtest_capital,
    check_freshness,
    data_store,
    fetch_symbol,
    load_config,
    market_rules,
)
from vnsignal.sentiment import run_sentiment
from vnsignal.signals import compute_signals, latest_signal
from vnsignal.site import write_site
from vnsignal.storage import FileStore, _atomic_text_write
from vnsignal.summary import build_summary, vn_now, write_summary
from vnsignal.track import append_log, build_track


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m vnsignal.cli")
    parser.add_argument("--config", default="config.yaml", help="Cấu hình YAML")
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser("fetch", help="Tải/cập nhật dữ liệu VCI (phiên đã đóng)")
    fetch.add_argument("--backfill", action="store_true", help="Nạp lại từ ngày bắt đầu cấu hình")
    sub.add_parser("check", help="Kiểm tra độ tươi dữ liệu")
    proof = sub.add_parser("proof", help="In số phiên và 5 dòng giá cuối")
    proof.add_argument("--compare", metavar="YYYY-MM-DD", help="So khớp giá đóng cửa trực tiếp với VCI")
    sub.add_parser("signals", help="Tín hiệu phiên đã đóng mới nhất kèm giải thích")
    sub.add_parser("backtest", help="Walk-forward: in-sample 2020–2023, out-of-sample từ 2024")
    sub.add_parser("news", help="Chấm sentiment tin mới (Claude); lỗi → 'chưa chấm' + cảnh báo")
    sub.add_parser("build", help="Dựng data/summary.json và site tĩnh")
    sub.add_parser("alert", help="Gửi Telegram: đổi tín hiệu + digest cuối ngày (chống trùng)")
    intraday = sub.add_parser("intraday", help="Giá tạm tính trong phiên + cảnh báo chạm SL/TP")
    intraday.add_argument("--force", action="store_true", help="Chạy cả ngoài giờ giao dịch (kiểm thử)")
    sub.add_parser("daily", help="EOD: fetch → check → news → build → alert (mỗi bước lỗi đều báo Telegram)")
    notify = sub.add_parser("notify-failure", help="Báo Telegram khi một job GitHub Actions lỗi")
    notify.add_argument("--workflow", required=True)
    notify.add_argument("--run-url", default="")
    return parser


PERIODS = {
    "In-sample 2020–2023": ("2020-01-01", "2023-12-31"),
    "Out-of-sample 2024–nay": ("2024-01-01", None),
}


def _pct(x: float | None) -> str:
    return "chưa có dữ liệu" if x is None else f"{x * 100:+.2f}%"


def _rate(x: float | None) -> str:
    return "chưa có dữ liệu" if x is None else f"{x:.1%}"


def optional_capital() -> float | None:
    try:
        return backtest_capital()
    except PipelineError:
        return None


def _print_backtest(tickers, store, config) -> None:
    capital = backtest_capital()
    for ticker in tickers:
        prices = store.read_prices(ticker)
        if prices.empty:
            print(f"\n{ticker}: chưa có dữ liệu")
            continue
        frame = compute_signals(prices, config)
        rules = market_rules(ticker, store, config)
        print(f"\n=== {ticker} (biên độ ±{rules.price_limit:.0%}) ===")
        for name, block in walk_forward(frame, rules, capital, PERIODS).items():
            s, b = block["strategy"], block["buy_and_hold"]
            print(f"{name}: {s['start']} → {s['end']}")
            print(f"  Chiến lược : CAGR {_pct(s['cagr'])}, tổng {_pct(s['total_return'])}, "
                  f"MDD {_pct(s['max_drawdown'])}, win rate {_rate(s['win_rate'])}, "
                  f"{s['closed_trades']} lệnh đóng, {s['open_trades']} lệnh mở, "
                  f"thời gian nắm giữ {s['exposure']:.0%}")
            print(f"  Buy & hold : CAGR {_pct(b['cagr'])}, tổng {_pct(b['total_return'])}, "
                  f"MDD {_pct(b['max_drawdown'])}")
            print(f"  Kết luận   : so với buy-and-hold (theo CAGR): {block['verdict']}")
    print("\nGiả định và giới hạn:")
    for line in ASSUMPTIONS:
        print(f"- {line}")


def notify(text: str) -> bool:
    """Gửi Telegram; lỗi gửi chỉ in ra stderr (đã che secret), không che mất lỗi gốc."""
    try:
        telegram.send(text)
        return True
    except telegram.TelegramError as exc:
        print(f"CẢNH BÁO: không gửi được Telegram: {telegram.scrub(str(exc))}", file=sys.stderr)
        return False


def cmd_news(tickers: list[str], store: FileStore, config: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    for ticker in tickers:
        prices = store.read_prices(ticker)
        if prices.empty:
            warnings.append(f"{ticker}: chưa có dữ liệu giá nên chưa chấm sentiment")
            continue
        as_of = date.fromisoformat(str(prices["date"].max()))
        result = run_sentiment(ticker, store, config, as_of)
        print(f"{ticker}: sentiment {result['status']}" + (f" (điểm {result['score']:+.2f})" if result.get("score") is not None else ""))
        if result.get("warning"):
            warnings.append(result["warning"])
    for w in warnings:
        print(f"CẢNH BÁO: {w}", file=sys.stderr)
    if warnings:
        notify("⚠ VNSignal sentiment chưa chấm:\n" + "\n".join(f"• {w}" for w in warnings))
    return warnings


def cmd_build(tickers, store, config) -> dict[str, Any]:
    capital = optional_capital()
    frames: dict[str, Any] = {}
    summary, charts = build_summary(store, config, tickers, capital, frames_out=frames)
    text = write_summary(store, summary)
    added = append_log(store, summary)
    prices = {t: store.read_prices(t) for t in frames}
    track = build_track(store, frames, prices)
    out = config.get("site", {}).get("output_dir", "site")
    index = write_site(out, summary, charts, text, track)
    print(f"Đã dựng {index}, kiem-chung.html và data/summary.json — phiên {summary['session_date']}"
          f" (nhật ký tín hiệu +{added} dòng)")
    if capital is None:
        print("CẢNH BÁO: thiếu VNSIGNAL_BACKTEST_CAPITAL nên phần backtest hiện 'chưa có dữ liệu'", file=sys.stderr)
    return summary


def _write_output(name: str, value: str) -> None:
    path = os.getenv("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")


def cmd_intraday(tickers, store, config, force: bool) -> bool:
    now = vn_now()
    if not force and not alerts.in_session(now, config):
        print(f"Ngoài giờ giao dịch ({now:%Y-%m-%d %H:%M} giờ VN) — bỏ qua.")
        return False
    today = now.date()
    source = VCIDataSource(chart_page_size=5)
    quotes: dict[str, dict[str, Any]] = {}
    for ticker in tickers:
        bars = source.get_ohlcv(ticker, today, today)
        bar = next((b for b in bars if b["date"] == today.isoformat()), None)
        if bar is None:
            print(f"{ticker}: chưa có dữ liệu trong phiên hôm nay")
            continue
        quotes[ticker] = {
            "price": bar["close"], "high": bar["high"], "low": bar["low"],
            "volume": bar["volume"], "time": f"{now:%H:%M}",
        }
        print(f"{ticker}: tạm tính {bar['close']:,.0f} (cao {bar['high']:,.0f}, thấp {bar['low']:,.0f})")
    if quotes:
        # Luôn lưu giá tạm tính (bot /gia đọc file này qua raw.githubusercontent.com); không deploy.
        payload = {"date": today.isoformat(), "updated_at": now.isoformat(timespec="seconds"), "tickers": quotes}
        _atomic_text_write(store.root / "intraday.json", json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    summary, _ = build_summary(store, config, tickers, None, now)
    sent = alerts.run_intraday_alerts(summary, quotes, store, today.isoformat(), telegram.send)
    if sent:
        print(f"Đã gửi cảnh báo trong phiên: {', '.join(sent)}")
    else:
        print("Không có cảnh báo mới.")
    return bool(sent)


def run_steps(steps: list[tuple[str, Callable[[], Any]]]) -> list[str]:
    """Chạy tuần tự; bước lỗi → báo Telegram, các bước phụ thuộc bị bỏ qua và cũng được báo."""
    failed: list[str] = []
    for name, fn in steps:
        if failed and name in DEPENDS_ON_PREVIOUS:
            blocked = [f for f in failed if f in DEPENDS_ON_PREVIOUS[name]]
            if blocked:
                msg = f"❌ VNSignal bỏ qua bước {name} vì bước {', '.join(blocked)} lỗi"
                print(msg, file=sys.stderr)
                notify(msg)
                failed.append(name)
                continue
        print(f"\n== {name} ==")
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 — mọi lỗi bước đều phải được báo
            msg = alerts.error_message(name, exc)
            print(msg, file=sys.stderr)
            notify(msg)
            failed.append(name)
    return failed


DEPENDS_ON_PREVIOUS = {"alert": {"build"}}


def _utf8_console() -> None:
    """Console Windows mặc định cp1252 → in tiếng Việt sẽ lỗi; ép UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None and (getattr(stream, "encoding", "") or "").lower().replace("-", "") != "utf8":
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    args = _parser().parse_args(argv)
    try:
        config = load_config(args.config)
        store = data_store(config)
        tickers = [item["ticker"].upper() for item in config["symbols"]]
        if args.command == "fetch":
            source = VCIDataSource(chart_page_size=int(config["storage"]["chart_page_size"]))
            for ticker in tickers:
                result = fetch_symbol(ticker, source, store, config, backfill=args.backfill)
                print(
                    f"{ticker}: giá={result['price_rows']} phiên, "
                    f"tài chính={result['fundamental_rows']} quý, tin={result['news_rows']} bản ghi"
                )
        elif args.command == "check":
            problems = check_freshness(tickers, store, int(config["storage"]["freshness_max_age_days"]))
            if problems:
                for problem in problems:
                    print(f"CẢNH BÁO: {problem}")
                return 1
            for ticker in tickers:
                frame = store.read_prices(ticker)
                print(f"{ticker}: OK, phiên cuối {frame['date'].max()}")
        elif args.command == "signals":
            for ticker in tickers:
                prices = store.read_prices(ticker)
                if prices.empty:
                    print(f"\n{ticker}: chưa có dữ liệu")
                    continue
                sig = latest_signal(prices, config)
                print(f"\n{ticker} — phiên {sig['date']}: {sig['action']}")
                for reason in sig["reasons"]:
                    print(f"  • {reason}")
                if sig["stop_loss"] is not None:
                    sl = f"{sig['stop_loss']:,.0f}".replace(",", ".")
                    tp = f"{sig['take_profit']:,.0f}".replace(",", ".")
                    print(f"  SL {sl} | TP {tp} | tỷ trọng tối đa {sig['weight']:.1%}")
        elif args.command == "backtest":
            _print_backtest(tickers, store, config)
        elif args.command == "news":
            cmd_news(tickers, store, config)
        elif args.command == "build":
            cmd_build(tickers, store, config)
        elif args.command == "alert":
            summary, _ = build_summary(store, config, tickers, None)
            print(alerts.run_eod_alerts(summary, store, telegram.send))
        elif args.command == "intraday":
            new = False
            try:
                new = cmd_intraday(tickers, store, config, args.force)
            finally:
                _write_output("new_alerts", "true" if new else "false")
        elif args.command == "daily":
            def fetch() -> None:
                source = VCIDataSource(chart_page_size=int(config["storage"]["chart_page_size"]))
                for ticker in tickers:
                    r = fetch_symbol(ticker, source, store, config)
                    print(f"{ticker}: {r['price_rows']} phiên, tin={r['news_rows']}")

            def check() -> None:
                problems = check_freshness(tickers, store, int(config["storage"]["freshness_max_age_days"]))
                if problems:
                    raise PipelineError("; ".join(problems))
                print("Dữ liệu giá còn mới.")

            state: dict[str, Any] = {}
            steps = [
                ("fetch", fetch),
                ("check", check),
                ("news", lambda: cmd_news(tickers, store, config)),
                ("build", lambda: state.update(summary=cmd_build(tickers, store, config))),
                ("alert", lambda: print(alerts.run_eod_alerts(state["summary"], store, telegram.send))),
            ]
            failed = run_steps(steps)
            if failed:
                print(f"\nDaily kết thúc với lỗi ở: {', '.join(failed)}", file=sys.stderr)
                return 1
            print("\nDaily hoàn tất.")
        elif args.command == "notify-failure":
            text = f"❌ VNSignal: workflow '{args.workflow}' thất bại."
            if args.run_url:
                text += f"\nXem log: {args.run_url}"
            return 0 if notify(text) else 1
        elif args.command == "proof":
            for ticker in tickers:
                frame = store.read_prices(ticker)
                print(f"\n{ticker}: {len(frame)} phiên")
                print(frame.tail(5).to_string(index=False))
            if args.compare:
                compare_date = date.fromisoformat(args.compare)
                source = VCIDataSource(chart_page_size=10)
                for ticker in tickers:
                    bars = source.get_ohlcv(ticker, compare_date, compare_date)
                    local = store.read_prices(ticker)
                    matched = local[local["date"] == args.compare]
                    if not bars or matched.empty:
                        print(f"{ticker} {args.compare}: chưa có dữ liệu để so khớp")
                        continue
                    remote_close = bars[-1]["close"]
                    local_close = float(matched.iloc[-1]["close"])
                    print(
                        f"{ticker} {args.compare}: local close={local_close:g}, "
                        f"VCI close={remote_close:g}, khớp={local_close == remote_close}"
                    )
        return 0
    except (OSError, ValueError, KeyError, DataSourceError, PipelineError, telegram.TelegramError) as exc:
        msg = telegram.scrub(f"LỖI: {exc}")
        print(msg, file=sys.stderr)
        if args.command in ("intraday", "alert", "news", "build"):
            notify(alerts.error_message(args.command, exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
