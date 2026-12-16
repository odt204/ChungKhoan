"""Configuration, ingestion, and data-health checks."""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

from vnsignal.backtest import MarketRules
from vnsignal.datasource import DataSource
from vnsignal.storage import FileStore


class PipelineError(RuntimeError):
    pass


def load_config(path: Path | str = "config.yaml") -> dict[str, Any]:
    load_dotenv()
    with Path(path).open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    if not isinstance(config, dict) or not isinstance(config.get("symbols"), list):
        raise PipelineError("config.yaml thiếu danh sách symbols hợp lệ")
    return config


def data_store(config: dict[str, Any]) -> FileStore:
    root = os.getenv("VNSIGNAL_DATA_DIR", config.get("storage", {}).get("data_dir", "data"))
    return FileStore(root)


def fetch_symbol(
    ticker: str,
    source: DataSource,
    store: FileStore,
    config: dict[str, Any],
    backfill: bool = False,
    today: date | None = None,
) -> dict[str, int]:
    now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    if today is None:
        today = now.date()
        close_time = datetime.strptime(config["market"]["close_time"], "%H:%M").time()
        if now.time() < close_time:
            today -= timedelta(days=1)
    price_file = store.price_path(ticker)
    if backfill or not price_file.exists():
        start = date.fromisoformat(config["storage"]["backfill_start"])
    else:
        existing = store.read_prices(ticker)
        start = (
            date.fromisoformat(str(existing["date"].max())) - timedelta(days=7)
            if not existing.empty
            else date.fromisoformat(config["storage"]["backfill_start"])
        )
    bars = source.get_ohlcv(ticker, start, today)
    store.merge_prices(ticker, bars)
    prices = store.trim_prices(ticker, today.isoformat())

    details = source.get_company_details(ticker)
    store.write_company(ticker, details)
    fundamentals = source.get_fundamentals(ticker, limit=8)
    store.write_fundamentals(ticker, fundamentals)

    news_start = today - timedelta(days=int(config["storage"]["news_lookback_days"]))
    news = source.get_news(
        ticker,
        news_start,
        today,
        page_size=int(config["storage"]["news_page_size"]),
        max_pages=int(config["storage"]["news_max_pages"]),
    )
    news_count = store.merge_news(ticker, news)
    return {
        "price_rows": len(prices),
        "fundamental_rows": len(fundamentals),
        "news_rows": news_count,
    }


EXCHANGE_BY_GROUP = {"VNINDEX": "HOSE", "HNXINDEX": "HNX", "UPCOMINDEX": "UPCOM"}


def exchange_of(ticker: str, store: FileStore) -> str:
    """Sàn niêm yết suy ra từ `comGroupCode` trong data/company/{TICKER}.json."""
    path = store.company_path(ticker)
    if not path.exists():
        raise PipelineError(f"{ticker}: chưa có dữ liệu doanh nghiệp để xác định sàn")
    group = str(json.loads(path.read_text(encoding="utf-8")).get("comGroupCode", "")).upper()
    if group not in EXCHANGE_BY_GROUP:
        raise PipelineError(f"{ticker}: không nhận diện được sàn từ comGroupCode={group!r}")
    return EXCHANGE_BY_GROUP[group]


def market_rules(ticker: str, store: FileStore, config: dict[str, Any]) -> MarketRules:
    market = config["market"]
    exchange = exchange_of(ticker, store)
    return MarketRules(
        price_limit=float(market["price_limits"][exchange]),
        commission_rate=float(market["fees"]["commission_rate"]),
        sell_tax_rate=float(market["fees"]["sell_tax_rate"]),
        lot_size=int(market["lot_size"]),
        settlement_days=int(market["settlement_trading_days"]),
    )


def backtest_capital() -> float:
    """Vốn giả định cho backtest chỉ lấy từ env; không bao giờ được in ra."""
    raw = os.getenv("VNSIGNAL_BACKTEST_CAPITAL", "").strip()
    try:
        value = float(raw)
    except ValueError:
        value = 0.0
    if not raw or not value > 0:
        raise PipelineError(
            "thiếu hoặc sai biến môi trường VNSIGNAL_BACKTEST_CAPITAL (số dương, đặt trong .env)"
        )
    return value


def check_freshness(
    tickers: list[str], store: FileStore, max_age_days: int, today: date | None = None
) -> list[str]:
    today = today or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    problems: list[str] = []
    for ticker in tickers:
        frame = store.read_prices(ticker)
        if frame.empty:
            problems.append(f"{ticker}: chưa có dữ liệu giá")
            continue
        try:
            latest = date.fromisoformat(str(frame["date"].max()))
        except ValueError:
            problems.append(f"{ticker}: ngày cuối không hợp lệ")
            continue
        age = (today - latest).days
        if age > max_age_days:
            problems.append(f"{ticker}: dữ liệu giá cũ {age} ngày (cuối {latest.isoformat()})")
    return problems
