from datetime import date,timedelta
import json
from app.buybacks.historical_validation import replay
from app.marketdata.oslo_calendar import oslo_bors_trading_days
from src.buyback_historical_validation import replay as worker_replay

def fixture():
    url="https://newsweb.oslobors.no/message/example"
    p={"id":1,"start_date":"2025-10-06","published_at":"2025-10-03","url":url,"max_shares":1000000,
       "metadata_json":json.dumps({"max_shares":1000000})}
    report={"id":1,"program_id":1,"period_start":"2025-10-06","trade_date":"2025-10-10","published_at":"2025-10-13",
            "shares":5000,"cumulative_program_shares":5000,"url":url}
    cap={"program_id":1,"effective_at":"2025-10-03","published_at":"2025-10-03","max_price_nok":"20","url":url}
    activity=[{"trading_date":d.isoformat(),"volume_shares":10000,"last_price_nok":"18"} for d in oslo_bors_trading_days(date(2025,8,1),date(2025,10,3))]
    return [p],[report],[cap],activity

def test_historical_replay_is_separate_and_does_not_use_future_cap_or_volume():
    p,r,c,a=fixture()
    result=replay(p,r,c,a,as_of="2025-10-14")
    assert result==worker_replay(p,r,c,a,as_of="2025-10-14")
    assert result["total"]["weeks"]==1
    assert result["total"]["predicted_shares"]==12500
    assert result["years"][0]["year"]==2024
    assert result["years"][0]["wmape_pct"] is None
    assert replay(p,r,[{**c[0],"published_at":"2025-10-07"}],a,as_of="2025-10-14")["reasons"]["MISSING_HISTORICAL_PRICE_CAP"]==1
    assert replay(p,r,c,a[:-1],as_of="2025-10-14")["reasons"]["MISSING_ADV20"]==1
    assert replay(p,r,c,[{**x,"last_price_nok":"21"} for x in a],as_of="2025-10-14")["total"]["predicted_shares"]==0
    assert replay([{**p[0],"metadata_json":"{}"}],r,c,a,as_of="2025-10-14")["reasons"]["MISSING_HISTORICAL_SHARE_LIMIT"]==1
    assert replay(p,[{**r[0],"trade_date":"2025-10-09"}],c,a,as_of="2025-10-14")["reasons"]["NO_UNAMBIGUOUS_FULL_WEEK"]==1


def test_replay_omits_programs_and_market_before_verified_coverage():
    p,r,c,a=fixture()
    early_program={**p[0],"id":2,"start_date":"2023-06-20"}
    early_report={**r[0],"program_id":2,"trade_date":"2023-06-30","period_start":"2023-06-26","published_at":"2023-07-03"}
    result=replay([early_program,*p],[early_report,*r],c,[{"trading_date":"2023-06-20","volume_shares":10000,"last_price_nok":"8"},*a],as_of="2025-10-14")
    assert result["requested_from"]=="2024-06-20"
    assert all(y["year"]>=2024 for y in result["years"])
    assert len(result["programs"])==1
    assert result["market_from"]>="2024-06-20"
    assert result["total"]["weeks"]==1
