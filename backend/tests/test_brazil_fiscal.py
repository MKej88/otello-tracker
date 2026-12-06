import asyncio
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "cloudflare" / "src"), str(ROOT / "tools")]
from brazil_fiscal import summarize, validate, fiscal_summary, STATE_KEY, CODES, CHANNEL
from refresh_brazil_fiscal import publish

NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)

def sample():
    rows = [{"date": date(year, month, 1).isoformat(), "value": 80.0}
            for year in (2024, 2025, 2026) for month in range(1,13)
            if date(2024, 9, 1) <= date(year,month,1) <= date(2026,10,1)]
    debt = [dict(row) for row in rows]
    debt[-1]["value"] = 83.7
    primary = [dict(row, value=-0.5) for row in rows]
    primary[-1]["value"] = 0.4
    return {"schema":1, "channel":CHANNEL, "fetched_at":NOW.isoformat(),
            "as_of_date":"2026-12-06", "series":{
                "gross_debt":{"sgs":CODES["gross_debt"],"rows":debt},
                "primary_financing_need":{"sgs":CODES["primary_financing_need"],"rows":primary}}}

def test_monthly_change_and_sign():
    result = summarize(sample(), NOW)
    assert result["ready"]
    assert result["metrics"]["gross_debt"]["change_12m_pp"] == pytest.approx(3.7)
    assert result["metrics"]["primary_financing_need"]["value"] == 0.4
    assert result["metrics"]["primary_financing_need"]["change_12m_pp"] == pytest.approx(0.9)
    assert summarize(sample(), NOW + timedelta(days=4))["metrics"]["gross_debt"]["stale"]

def test_bad_cache():
    bad = sample()
    bad["series"]["gross_debt"]["rows"][5]["date"] = bad["series"]["gross_debt"]["rows"][4]["date"]
    with pytest.raises(ValueError):
        validate(bad, NOW)
    with pytest.raises(ValueError):
        validate(sample(), NOW + timedelta(days=36))

def test_independent_read_and_publish():
    class Repo:
        async def first(self, sql, args):
            assert args[0] == STATE_KEY
            return {"value": json.dumps(sample())}
    assert asyncio.run(fiscal_summary(Repo(), now=NOW))["ready"]
    calls = []
    def query(sql,args):
        assert args[0] == STATE_KEY
        assert "gross_debt.rows[#-1].date" in sql and "primary_financing_need.rows[#-1].date" in sql
        calls.append(args)
        return {"meta":{"changes":1}}
    publish(query, sample(), NOW)
    assert len(calls) == 1
