from datetime import date, datetime, timezone

from vnsignal.datasource import VCIDataSource


def test_ohlcv_dates_are_utc_and_sorted():
    source = VCIDataSource(chart_page_size=10)
    stamps = [
        str(int(datetime(2024, 1, day, tzinfo=timezone.utc).timestamp()))
        for day in (3, 2, 1)
    ]
    source._post_json = lambda *_args, **_kwargs: [
        {
            "symbol": "FPT",
            "t": stamps,
            "o": [3, 2, 1],
            "h": [4, 3, 2],
            "l": [2, 1, 0],
            "c": [3.5, 2.5, 1.5],
            "v": [30, 20, 10],
        }
    ]

    bars = source.get_ohlcv("FPT", date(2024, 1, 1), date(2024, 1, 3))

    assert [bar["date"] for bar in bars] == ["2024-01-01", "2024-01-02", "2024-01-03"]
    assert bars[0]["volume"] == 10
    assert bars[-1]["close"] == 3.5


def test_ohlcv_rejects_mismatched_arrays():
    source = VCIDataSource()
    source._post_json = lambda *_args, **_kwargs: [
        {"symbol": "FPT", "t": [1], "o": [], "h": [1], "l": [1], "c": [1], "v": [1]}
    ]

    try:
        source.get_ohlcv("FPT", date(1970, 1, 1), date(1970, 1, 2))
    except Exception as exc:
        assert "độ dài mảng" in str(exc)
    else:
        raise AssertionError("Expected malformed chart response to fail")


def test_fundamentals_returns_latest_eight_quarters():
    source = VCIDataSource()
    records = [{"yearReport": 2020 + i // 4, "quarter": i % 4 + 1} for i in range(12)]
    source._get_json = lambda *_args, **_kwargs: {
        "successful": True,
        "code": 0,
        "data": records,
    }

    quarters = source.get_fundamentals("FPT", limit=8)

    assert len(quarters) == 8
    assert (quarters[0]["yearReport"], quarters[0]["quarter"]) == (2021, 1)
    assert (quarters[-1]["yearReport"], quarters[-1]["quarter"]) == (2022, 4)


def test_news_pagination_deduplicates_by_id():
    source = VCIDataSource()
    calls = []

    def fake_get(_url, params=None):
        calls.append(params["page"])
        content = [{"id": "same", "publicDate": "2024-01-01"}]
        if params["page"] == 0:
            content *= 2
        else:
            content = []
        return {"successful": True, "code": 0, "data": {"content": content}}

    source._get_json = fake_get
    items = source.get_news("FPT", date(2024, 1, 1), date(2024, 1, 2), page_size=2, max_pages=3)

    assert calls == [0, 1]
    assert len(items) == 1
