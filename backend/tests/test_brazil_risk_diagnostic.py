import sys
from pathlib import Path
from datetime import UTC,datetime
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"tools"))
from diagnose_brazil_risk import report
from brazil_fiscal import CODES,CHANNEL,summarize
from brazil_parliament import THEMES,LIMIT

NOW=datetime(2026,12,6,12,tzinfo=UTC)

def test_fiscal_calculation_and_source():
    series={}
    for key,code in CODES.items():
        rows=[{"date":f"{2024+i//12:04d}-{i%12+1:02d}-01","value":60+i/10 if key=="gross_debt" else -1+i/10} for i in range(34)][-26:]
        series[key]={"sgs":code,"rows":rows}
    payload=summarize({"schema":1,"channel":CHANNEL,"fetched_at":NOW.isoformat(),"as_of_date":"2026-12-06","series":series},NOW)
    assert report("fiscal",payload,NOW)["status"]=="OK"
    payload["metrics"]["gross_debt"]["change_12m_pp"]+=1
    with pytest.raises(ValueError):
        report("fiscal",payload,NOW)

def test_parliament_empty_is_not_missing():
    payload={"ready":True,"schema":1,"source":"CAMARA_GITHUB","fetched_at":NOW.isoformat(),"as_of_date":"2026-12-06",
        "theme_codes":list(THEMES),"sample_limit":LIMIT,"proposals":[],"votes":[],"stale":False}
    assert report("parliament",payload,NOW)=={"status":"OK","as_of_date":"2026-12-06","proposals":0,"related_votes":0}
    assert report("treasury",{"ready":False},NOW)=={"status":"PENDING"}
