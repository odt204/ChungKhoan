"""Public market-data source interface and VCI implementation."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime, time, timezone
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


class DataSource(ABC):
    """Interface consumed by the ingestion pipeline."""

    @abstractmethod
    def get_ohlcv(self, ticker: str, start: date, end: date) -> list[dict[str, Any]]:
        """Return normalized daily bars in the inclusive date range."""

    @abstractmethod
    def get_company_details(self, ticker: str) -> dict[str, Any]:
        """Return the provider's company-details data object."""

    @abstractmethod
    def get_fundamentals(self, ticker: str, limit: int = 8) -> list[dict[str, Any]]:
        """Return up to `limit` most recent quarterly records."""

    @abstractmethod
    def get_news(
        self, ticker: str, start: date, end: date, page_size: int = 50, max_pages: int = 5
    ) -> list[dict[str, Any]]:
        """Return original news objects in a date window."""


class DataSourceError(RuntimeError):
    """A sanitized upstream error safe to display in logs."""


class VCIDataSource(DataSource):
    CHART_URL = "https://trading.vietcap.com.vn/api/chart/OHLCChart/gap-chart"
    IQ_BASE_URL = "https://iq.vietcap.com.vn/api/iq-insight-service/v1"

    def __init__(
        self,
        chart_page_size: int = 500,
        timeout: tuple[float, float] = (5.0, 30.0),
        session: requests.Session | None = None,
    ) -> None:
        self.chart_page_size = chart_page_size
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
                "Origin": "https://trading.vietcap.com.vn",
                "Referer": "https://trading.vietcap.com.vn/",
            }
        )
        retry = Retry(
            total=4,
            connect=4,
            read=4,
            status=4,
            backoff_factor=0.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET", "POST"}),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        self.session.mount("https://", adapter)

    @staticmethod
    def _unwrap(payload: Any, endpoint: str) -> Any:
        if not isinstance(payload, dict):
            raise DataSourceError(f"VCI {endpoint}: response không phải JSON object hợp lệ")
        if payload.get("successful") is False or payload.get("code", 0) not in (0, "0", None):
            raise DataSourceError(f"VCI {endpoint}: upstream từ chối yêu cầu")
        if "data" not in payload:
            raise DataSourceError(f"VCI {endpoint}: thiếu trường data")
        return payload["data"]

    def _get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = self.session.get(url, params=params, timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            detail = f"HTTP {status}" if status else type(exc).__name__
            raise DataSourceError(f"VCI GET thất bại ({detail})") from None
        except ValueError:
            raise DataSourceError("VCI GET trả về JSON không hợp lệ") from None

    def _post_json(self, url: str, payload: dict[str, Any]) -> Any:
        try:
            response = self.session.post(url, json=payload, timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            detail = f"HTTP {status}" if status else type(exc).__name__
            raise DataSourceError(f"VCI POST thất bại ({detail})") from None
        except ValueError:
            raise DataSourceError("VCI POST trả về JSON không hợp lệ") from None

    def _chart_page(self, ticker: str, to_epoch: int, count_back: int) -> list[dict[str, Any]]:
        result = self._post_json(
            self.CHART_URL,
            {"timeFrame": "ONE_DAY", "symbols": [ticker], "to": to_epoch, "countBack": count_back},
        )
        if isinstance(result, dict):
            result = [result]
        if not isinstance(result, list):
            raise DataSourceError(f"VCI OHLC {ticker}: cấu trúc response không hợp lệ")
        symbol_data = next(
            (item for item in result if isinstance(item, dict) and item.get("symbol") == ticker), None
        )
        if symbol_data is None:
            return []

        keys = ("t", "o", "h", "l", "c", "v")
        if any(not isinstance(symbol_data.get(key), list) for key in keys):
            raise DataSourceError(f"VCI OHLC {ticker}: thiếu mảng t/o/h/l/c/v")
        lengths = {len(symbol_data[key]) for key in keys}
        if len(lengths) != 1:
            raise DataSourceError(f"VCI OHLC {ticker}: độ dài mảng không đồng nhất")

        bars: list[dict[str, Any]] = []
        for timestamp, open_, high, low, close, volume in zip(
            *(symbol_data[key] for key in keys)
        ):
            try:
                session_date = datetime.fromtimestamp(int(timestamp), timezone.utc).date().isoformat()
                values = [float(open_), float(high), float(low), float(close), float(volume)]
            except (TypeError, ValueError, OverflowError):
                raise DataSourceError(f"VCI OHLC {ticker}: giá hoặc timestamp không hợp lệ") from None
            bars.append(
                {
                    "date": session_date,
                    "open": values[0],
                    "high": values[1],
                    "low": values[2],
                    "close": values[3],
                    "volume": int(values[4]),
                }
            )
        return bars

    def get_ohlcv(self, ticker: str, start: date, end: date) -> list[dict[str, Any]]:
        if start > end:
            return []
        end_epoch = int(datetime.combine(end, time.min, tzinfo=timezone.utc).timestamp())
        cursor = end_epoch
        fetched: dict[str, dict[str, Any]] = {}
        previous_oldest: int | None = None

        while True:
            page = self._chart_page(ticker, cursor, self.chart_page_size)
            if not page:
                break
            for bar in page:
                if start.isoformat() <= bar["date"] <= end.isoformat():
                    fetched[bar["date"]] = bar
            oldest_epoch = min(
                int(datetime.fromisoformat(bar["date"]).replace(tzinfo=timezone.utc).timestamp())
                for bar in page
            )
            oldest_date = min(bar["date"] for bar in page)
            if oldest_date <= start.isoformat() or len(page) < self.chart_page_size:
                break
            if previous_oldest is not None and oldest_epoch >= previous_oldest:
                raise DataSourceError(f"VCI OHLC {ticker}: phân trang không tiến triển")
            previous_oldest = oldest_epoch
            cursor = oldest_epoch - 86400

        return [fetched[key] for key in sorted(fetched)]

    def get_company_details(self, ticker: str) -> dict[str, Any]:
        payload = self._get_json(f"{self.IQ_BASE_URL}/company/details", {"ticker": ticker})
        data = self._unwrap(payload, "company/details")
        if not isinstance(data, dict):
            raise DataSourceError(f"VCI company/details {ticker}: data không hợp lệ")
        return data

    def get_fundamentals(self, ticker: str, limit: int = 8) -> list[dict[str, Any]]:
        payload = self._get_json(f"{self.IQ_BASE_URL}/company/{ticker}/statistics-financial")
        data = self._unwrap(payload, "statistics-financial")
        if not isinstance(data, list):
            raise DataSourceError(f"VCI fundamentals {ticker}: data không phải danh sách")
        keyed: dict[tuple[int, int], dict[str, Any]] = {}
        for row in data:
            if not isinstance(row, dict):
                continue
            try:
                year = int(row.get("yearReport", row.get("year")))
                quarter = int(row["quarter"])
            except (KeyError, TypeError, ValueError):
                continue
            keyed[(year, quarter)] = row
        ordered = [keyed[key] for key in sorted(keyed)]
        return ordered[-limit:]

    def get_news(
        self, ticker: str, start: date, end: date, page_size: int = 50, max_pages: int = 5
    ) -> list[dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        for page in range(max_pages):
            payload = self._get_json(
                f"{self.IQ_BASE_URL}/news",
                {
                    "ticker": ticker,
                    "fromDate": start.isoformat(),
                    "toDate": end.isoformat(),
                    "languageId": 1,
                    "page": page,
                    "size": page_size,
                },
            )
            data = self._unwrap(payload, "news")
            content = data.get("content", []) if isinstance(data, dict) else None
            if not isinstance(content, list):
                raise DataSourceError(f"VCI news {ticker}: content không hợp lệ")
            for item in content:
                if not isinstance(item, dict):
                    continue
                key = item.get("id") or item.get("newsId")
                if key is not None:
                    results[str(key)] = item
            if len(content) < page_size:
                break
        return sorted(
            results.values(),
            key=lambda row: (str(row.get("publicDate") or ""), str(row.get("id") or row.get("newsId"))),
        )
