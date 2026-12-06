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


def test_timeout_retries_once_but_http_error_does_not():
    from urllib.error import URLError, HTTPError
    from refresh_brazil_treasury_yield import download
    calls=[]
    waits=[]
    def transient():
        calls.append(1)
        if len(calls)==1:
            raise URLError(TimeoutError("timed out"))
        return b"valid"
    assert download(fetch=transient,sleep=waits.append)==b"valid"
    assert len(calls)==2 and waits==[15]
    calls.clear()
    waits.clear()
    def denied():
        calls.append(1)
        raise HTTPError("https://example.invalid",429,"rate limit",{},None)
    with pytest.raises(HTTPError):
        download(fetch=denied,sleep=waits.append)
    assert len(calls)==1 and waits==[]
    calls.clear()
    def timeout():
        calls.append(1)
        raise TimeoutError()
    with pytest.raises(TimeoutError):
        download(fetch=timeout,sleep=waits.append)
    assert len(calls)==2 and waits==[15]


def test_recent_cache_gate_validates_and_preserves_age():
    from refresh_brazil_treasury_yield import recent_cache
    data=payload()
    def query(sql,args):
        assert sql.startswith("SELECT") and args[0]==STATE_KEY
        return {"results":[{"value":json.dumps(data)}]}
    assert recent_cache(query,NOW+timedelta(hours=5,minutes=59))
    assert not recent_cache(query,NOW+timedelta(hours=6))
    data["rows"][0]["value"]+=1
    assert not recent_cache(query,NOW)
    assert not recent_cache(lambda *args:{"results":[]},NOW)


def test_treasury_live_job_is_scoped_and_cache_gated():
    workflow=(ROOT/".github/workflows/brazil-official-mirror.yml").read_text()
    job=workflow.split("  validate-treasury-yield:",1)[1]
    assert "steps.scope.outputs.needed == 'true'" in job
    assert "secrets.CLOUDFLARE_READ_TOKEN" in job
    assert job.count("steps.gate.outputs.needed == 'true'")==2
    assert 'check "$GITHUB_OUTPUT"' in job
