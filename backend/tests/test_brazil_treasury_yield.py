import asyncio
import json
import sys
from pathlib import Path
from datetime import UTC,date,datetime,timedelta
import pytest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/"cloudflare"/"src"),str(ROOT/"tools")]
from brazil_treasury_yield import FAMILY,METHOD,STATE_KEY,estimate,summarize,validate,yield_summary
from refresh_brazil_treasury_yield import derive,publish

NOW=datetime(2026,12,6,12,tzinfo=UTC)
DAY=date(2026,12,4)
def points():
    return {(DAY,FAMILY,date(2035,12,4)):(12.,14.),
            (DAY,FAMILY,date(2037,12,4)):(14.,16.)}

def payload():
    return {"schema":1,"method":METHOD,"fetched_at":NOW.isoformat(),
            "as_of_date":"2026-12-06","rows":derive(points())}

def test_interpolation_and_no_extrapolation():
    rows=derive(points())
    assert len(rows)==1 and rows[0]["value"]==pytest.approx(14.,abs=.002)
    data=points()
    data.pop((DAY,FAMILY,date(2037,12,4)))
    data[(DAY,"tesouro prefixado",date(2037,12,4))]=(14.,16.)
    assert derive(data)==[]
    with pytest.raises(ValueError):
        estimate(DAY,rows[0]["lower"],rows[0]["lower"])

def test_staleness_and_missing_comparisons():
    result=summarize(payload(),NOW)
    assert result["license"]=="ODbL-1.0"
    assert result["comparisons"]=={"7":None,"30":None,"90":None}
    assert summarize(payload(),NOW+timedelta(days=4))["stale"]
    with pytest.raises(ValueError):
        validate(payload(),NOW+timedelta(days=15))

def test_validation_and_public_dataset():
    data=payload()
    data["rows"][0]["value"]+=1
    with pytest.raises(ValueError):
        validate(data,NOW)
    class Repo:
        async def first(self,sql,args):
            assert args[0]==STATE_KEY
            return {"value":json.dumps(payload())}
    result=asyncio.run(yield_summary(Repo(),now=NOW))
    assert result["ready"] and result["rows"][0]["lower"]["buy"]==12
    def query(sql,args):
        assert args[0]==STATE_KEY and "rows[#-1].date" in sql
        return {"meta":{"changes":1}}
    publish(query,payload(),NOW)
