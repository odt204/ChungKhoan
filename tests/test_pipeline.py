from datetime import date

from vnsignal.pipeline import check_freshness, fetch_symbol
from vnsignal.storage import FileStore


class FakeSource:
    def get_ohlcv(self, ticker, start, end):
        return [
            {"date": "2024-01-02", "open": 1, "high": 2, "low": 1, "close": 2, "volume": 100}
        ]

    def get_company_details(self, ticker):
        return {"ticker": ticker}

    def get_fundamentals(self, ticker, limit=8):
        return [{"year": 2024, "quarter": 1}]

    def get_news(self, ticker, start, end, page_size=50, max_pages=5):
        return [{"id": "n1", "publicDate": "2024-01-01"}]


def test_fetch_symbol_persists_all_four_datasets(tmp_path):
    store = FileStore(tmp_path)
    config = {
        "storage": {
            "backfill_start": "2020-01-01",
            "news_lookback_days": 90,
            "news_page_size": 50,
            "news_max_pages": 5,
        }
    }

    result = fetch_symbol("FPT", FakeSource(), store, config, backfill=True, today=date(2024, 1, 5))

    assert result == {"price_rows": 1, "fundamental_rows": 1, "news_rows": 1}
    assert store.price_path("FPT").exists()
    assert store.company_path("FPT").exists()
    assert store.fundamentals_path("FPT").exists()
    assert store.news_path("FPT").exists()


def test_freshness_reports_missing_or_old_data(tmp_path):
    store = FileStore(tmp_path)
    assert check_freshness(["FPT"], store, 5, today=date(2024, 1, 10)) == [
        "FPT: chưa có dữ liệu giá"
    ]
    store.merge_prices(
        "FPT", [{"date": "2024-01-01", "open": 1, "high": 2, "low": 1, "close": 2, "volume": 1}]
    )
    assert "cũ 9 ngày" in check_freshness(["FPT"], store, 5, today=date(2024, 1, 10))[0]
