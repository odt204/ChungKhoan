"""Deterministic UTF-8 text persistence for Phase 1."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

PRICE_COLUMNS = ["date", "open", "high", "low", "close", "volume"]


def _atomic_text_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(path)


class FileStore:
    def __init__(self, root: Path | str = "data") -> None:
        self.root = Path(root)

    def price_path(self, ticker: str) -> Path:
        return self.root / "prices" / f"{ticker.upper()}.csv"

    def company_path(self, ticker: str) -> Path:
        return self.root / "company" / f"{ticker.upper()}.json"

    def fundamentals_path(self, ticker: str) -> Path:
        return self.root / "fundamentals" / f"{ticker.upper()}.json"

    def news_path(self, ticker: str) -> Path:
        return self.root / "news" / f"{ticker.upper()}.jsonl"

    def read_prices(self, ticker: str) -> pd.DataFrame:
        path = self.price_path(ticker)
        if not path.exists():
            return pd.DataFrame(columns=PRICE_COLUMNS)
        frame = pd.read_csv(path, dtype={"date": str})
        if list(frame.columns) != PRICE_COLUMNS:
            raise ValueError(f"Sai schema CSV: {path}")
        return frame

    def merge_prices(self, ticker: str, bars: list[dict[str, Any]]) -> pd.DataFrame:
        existing = self.read_prices(ticker)
        incoming = pd.DataFrame(bars, columns=PRICE_COLUMNS)
        combined = (
            incoming.copy()
            if existing.empty
            else pd.concat([existing, incoming], ignore_index=True)
        )
        if combined.empty:
            return combined.reindex(columns=PRICE_COLUMNS)
        combined["date"] = combined["date"].astype(str)
        combined = combined.drop_duplicates(subset=["date"], keep="last")
        combined = combined.sort_values("date").reset_index(drop=True)
        output = combined.to_csv(index=False, columns=PRICE_COLUMNS, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
        _atomic_text_write(self.price_path(ticker), output)
        return combined

    def trim_prices(self, ticker: str, through_date: str) -> pd.DataFrame:
        frame = self.read_prices(ticker)
        if frame.empty:
            return frame
        frame = frame[frame["date"] <= through_date].reset_index(drop=True)
        output = frame.to_csv(index=False, columns=PRICE_COLUMNS, lineterminator="\n")
        _atomic_text_write(self.price_path(ticker), output)
        return frame

    def write_company(self, ticker: str, details: dict[str, Any]) -> None:
        _atomic_text_write(
            self.company_path(ticker),
            json.dumps(details, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )

    def write_fundamentals(self, ticker: str, records: list[dict[str, Any]]) -> None:
        path = self.fundamentals_path(ticker)
        quarters = records[-8:]
        fetched_at = datetime.now(timezone.utc).isoformat()
        if path.exists():
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
                if previous.get("quarters") == quarters:
                    fetched_at = previous.get("fetched_at", fetched_at)
            except (json.JSONDecodeError, OSError):
                pass
        payload = {
            "ticker": ticker.upper(),
            "fetched_at": fetched_at,
            "quarters": quarters,
        }
        _atomic_text_write(
            path,
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )

    def merge_news(self, ticker: str, items: list[dict[str, Any]]) -> int:
        path = self.news_path(ticker)
        by_key: dict[str, dict[str, Any]] = {}
        if path.exists():
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    item = json.loads(line)
                    key = item.get("id") or item.get("newsId")
                    if key is not None:
                        by_key[str(key)] = item
        for item in items:
            key = item.get("id") or item.get("newsId")
            if key is not None:
                by_key[str(key)] = item
        ordered = sorted(
            by_key.values(),
            key=lambda row: (str(row.get("publicDate") or ""), str(row.get("id") or row.get("newsId"))),
        )
        content = "".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n" for item in ordered)
        _atomic_text_write(path, content)
        return len(by_key)
