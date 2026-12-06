import asyncio
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cloudflare" / "src"))
from brazil_b3_indices import (parse_matrix, collect_snapshot, compare_returns,
                               validate_snapshot, load_snapshot, save_snapshot,
                               cutoff_date, fetch_year, STATE_KEY)

NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)
CUTOFF = cutoff_date(NOW)


def matrix(year, cutoff):
    rows = [{"day": d, **{f"rateValue{m}": None for m in range(1,13)}} for d in range(1,32)]
    day = date(year, 1, 1)
    while day.year == year and day <= cutoff:
        if day.weekday() < 5:
            rows[day.day-1][f"rateValue{day.month}"] = "123.456,78"
        day += timedelta(days=1)
    return {"results": rows}


def test_date_cutoff_and_exact_numeric_values():
    day = date(2026, 12, 3)
    result = parse_matrix(matrix(2026, day + timedelta(days=1)), 2026, day)
    assert result[day.isoformat()] == 123456.78
    assert "2026-12-04" not in result
    invalid = matrix(2026, day)
    invalid["results"][0]["rateValue1"] = "0,00"
    with pytest.raises(ValueError):
        parse_matrix(invalid, 2026, day)


class Response:
    status = 200
    headers = {"content-type": "application/json"}
    def __init__(self, value):
        self.value = value
    async def text(self):
        return json.dumps(self.value)


def test_six_bounded_requests_and_strict_cache_validation():
    import base64
    calls = []
    async def fetch(url, **kwargs):
        calls.append(url)
        assert kwargs["redirect"] == "manual"
        params = json.loads(base64.b64decode(url.rsplit("/", 1)[-1]))
        return Response(matrix(int(params["year"]), CUTOFF))
    snapshot = asyncio.run(collect_snapshot(now=NOW, fetcher=fetch))
    assert len(calls) == 6
    dates = validate_snapshot(snapshot, CUTOFF)
    assert dates[-1] == "2026-12-04"
    assert len(dates) > 700
    snapshot["series"]["SMLL"].pop(dates[-1])
    with pytest.raises(ValueError):
        validate_snapshot(snapshot, CUTOFF)


def test_http_error_is_not_treated_as_valid_json():
    async def fetch(*args, **kwargs):
        response = Response(matrix(2026, CUTOFF))
        response.status = 403
        return response
    with pytest.raises(ValueError):
        asyncio.run(fetch_year("IBOV", 2026, CUTOFF, fetcher=fetch))


def test_exact_endpoint_returns_and_missing_values():
    start, end = "2026-12-03", "2026-12-04"
    snapshot = {"series": {"IBOV": {start: 100, end: 102}, "SMLL": {start:100, end:103}}}
    result = compare_returns(snapshot, {start: 10, end: 11}, {start: 2, end: 1.8}, start, end)
    assert result["BMOB3"] == pytest.approx(10)
    assert result["BMOB3_NOK"] == pytest.approx(-1)
    assert result["BMOB3_minus_IBOV_pp"] == pytest.approx(8)
    missing = compare_returns(snapshot, {start:10, end:11}, {start:2}, start, end)
    assert missing["BMOB3_NOK"] is None
    assert missing["BMOB3"] == pytest.approx(10)


def test_independent_snapshot_row_and_bounded_read():
    class Repo:
        raw = None
        async def run(self, sql, args):
            assert "last_trade_date" in sql and args[0] == STATE_KEY
            self.raw = args[1]
        async def first(self, sql, args):
            assert args[0] == STATE_KEY and "length(CAST" in sql
            return {"value": self.raw} if self.raw else None
    series = {code: {} for code in ("IBOV","SMLL")}
    for year in (2024,2025,2026):
        points = parse_matrix(matrix(year, CUTOFF), year, CUTOFF)
        for values in series.values():
            values.update(points)
    snapshot = {"schema":1,"source":"B3","as_of_date":CUTOFF.isoformat(),"fetched_at":NOW.isoformat(),"series":series}
    repo = Repo()
    asyncio.run(save_snapshot(repo, snapshot, now=NOW))
    loaded = asyncio.run(load_snapshot(repo, now=NOW))
    assert loaded["last_trade_date"] == "2026-12-04"
    assert asyncio.run(load_snapshot(repo, now=NOW + timedelta(days=8))) is None


def test_periods_and_separate_market_read_model():
    from brazil_b3_indices import market_summary, period_starts, refresh_slot
    assert refresh_slot(NOW)
    assert not refresh_slot(NOW.replace(minute=30))
    assert refresh_slot(NOW.replace(hour=16))
    series = {code: {} for code in ("IBOV", "SMLL")}
    for year in (2024, 2025, 2026):
        points = parse_matrix(matrix(year, CUTOFF), year, CUTOFF)
        for values in series.values():
            values.update(points)
    snapshot = {"schema": 1, "source": "B3", "as_of_date": CUTOFF.isoformat(),
                "fetched_at": NOW.isoformat(), "series": series}
    dates = sorted(series["IBOV"])
    starts = period_starts(dates)
    assert starts["1d"] == dates[-2]
    assert starts["5d"] == dates[-6]
    assert starts["20d"] == dates[-21]
    assert starts["ytd"] < "2026-01-01"
    assert "1y" in starts

    class Repo:
        async def first(self, sql, args):
            assert args[0] == STATE_KEY
            return {"value": json.dumps(snapshot)}
        async def all(self, sql, args):
            assert args == (min(starts.values()), dates[-1])
            if "market_prices" in sql:
                assert "mp.price_type='CLOSE'" in sql and "s.code='B3'" in sql
                return [{"day": starts["1d"], "price": 10}, {"day": dates[-1], "price": 11}]
            assert "NORGES_BANK" in sql and "ECB" in sql
            return [{"day": starts["1d"], "rate": 2}, {"day": dates[-1], "rate": 1.8}]

    result = asyncio.run(market_summary(Repo(), now=NOW))
    assert result["ready"]
    assert result["end_date"] == dates[-1]
    assert result["periods"]["1d"]["BMOB3"] == pytest.approx(10)
    assert result["periods"]["1d"]["BMOB3_NOK"] == pytest.approx(-1)
    assert result["periods"]["20d"]["BMOB3"] is None


def test_optional_refresh_does_not_retry_outside_slots_or_raise_on_failure():
    from brazil_b3_indices import refresh_optional
    class Repo:
        async def first(self, sql, args):
            return None
    calls = []
    async def fetch(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("private upstream response")
    assert asyncio.run(refresh_optional(Repo(), now=NOW.replace(minute=30), fetcher=fetch)) == {"status": "skipped"}
    assert not calls
    assert asyncio.run(refresh_optional(Repo(), now=NOW, fetcher=fetch)) == {"status": "unavailable"}
    assert len(calls) == 1
