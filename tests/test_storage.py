import json

import pandas as pd

from vnsignal.storage import FileStore


def test_price_merge_is_sorted_unique_and_uses_fixed_schema(tmp_path):
    store = FileStore(tmp_path)
    store.merge_prices(
        "FPT",
        [
            {"date": "2024-01-02", "open": 2, "high": 3, "low": 1, "close": 2, "volume": 20},
            {"date": "2024-01-01", "open": 1, "high": 2, "low": 0, "close": 1, "volume": 10},
        ],
    )
    result = store.merge_prices(
        "FPT",
        [{"date": "2024-01-02", "open": 2, "high": 4, "low": 1, "close": 3, "volume": 25}],
    )

    assert list(result.columns) == ["date", "open", "high", "low", "close", "volume"]
    assert result["date"].tolist() == ["2024-01-01", "2024-01-02"]
    assert result.iloc[-1]["close"] == 3
    assert pd.read_csv(store.price_path("FPT")).shape[0] == 2
    assert "\r\n" not in store.price_path("FPT").read_text(encoding="utf-8")


def test_news_merge_is_idempotent_and_preserves_vietnamese(tmp_path):
    store = FileStore(tmp_path)
    item = {"id": "abc", "newsTitle": "Cổ tức tiền mặt"}

    assert store.merge_news("FPT", [item, item]) == 1
    assert store.merge_news("FPT", [item]) == 1
    saved = json.loads(store.news_path("FPT").read_text(encoding="utf-8").splitlines()[0])
    assert saved["newsTitle"] == "Cổ tức tiền mặt"
    assert "\\u" not in store.news_path("FPT").read_text(encoding="utf-8")


def test_company_and_fundamentals_json_are_utf8(tmp_path):
    store = FileStore(tmp_path)
    store.write_company("FPT", {"name": "Công ty FPT"})
    quarter_data = [{"quarter": 4}]
    store.write_fundamentals("FPT", quarter_data)
    original = store.fundamentals_path("FPT").read_text(encoding="utf-8")
    store.write_fundamentals("FPT", quarter_data)

    assert "Công ty" in store.company_path("FPT").read_text(encoding="utf-8")
    assert store.fundamentals_path("FPT").read_text(encoding="utf-8") == original
    fundamentals = json.loads(store.fundamentals_path("FPT").read_text(encoding="utf-8"))
    assert len(fundamentals["quarters"]) == 1
    assert fundamentals["ticker"] == "FPT"
