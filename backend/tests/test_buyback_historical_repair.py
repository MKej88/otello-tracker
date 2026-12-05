import json
from app.buybacks.historical_validation import merge_repair_evidence,merge_market_seed
from src.buyback_historical_validation import merge_repair_evidence as worker_merge

def test_evidence_repairs_only_missing_fields_and_does_not_rewrite_conflicting_ledger():
    p=[{"id":1,"start_date":"2025-01-06"}]
    purchase={"id":2,"program_id":1,"trade_date":"2025-01-10","period_start":None,"shares":100,"cumulative_program_shares":100}
    f={"kind":"WEEKLY","program_start":"2025-01-06","period_start":"2025-01-06","period_end":"2025-01-10","shares":100,"cumulative_program_shares":100,"max_program_shares":1000,"max_price_nok":"20"}
    doc={"id":9,"url":"https://newsweb.oslobors.no/message/9","published_at":"2025-01-12","metadata_json":json.dumps({"historical_buyback_evidence":f})}
    result=merge_repair_evidence(p,[purchase],[],[doc])
    assert result==worker_merge(p,[purchase],[],[doc])
    assert result[1][0]["period_start"]=="2025-01-06"
    assert purchase["period_start"] is None
    assert result[2][0]["effective_at"]=="2025-01-12"
    assert result[3][1][0]["metadata_json"]==json.dumps({"max_program_shares":1000})
    bad={**doc,"metadata_json":json.dumps({"historical_buyback_evidence":{**f,"shares":90}})}
    conflict=merge_repair_evidence(p,[purchase],[],[bad])
    assert conflict[-1]["conflicting_reports"]==1
    assert conflict[1][0]["period_start"] is None
    assert not conflict[2] and not conflict[3]

def test_market_seed_only_fills_missing_dates():
    existing=[{"trading_date":"2025-01-06","volume_shares":1}]
    seed=[{"trading_date":"2025-01-06","volume_shares":9},{"trading_date":"2025-01-07","volume_shares":2}]
    rows,filled=merge_market_seed(existing,seed)
    assert filled==1 and rows[-1]==existing[0]
