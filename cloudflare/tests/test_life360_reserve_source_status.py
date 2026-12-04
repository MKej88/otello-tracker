from datetime import UTC, datetime
import json

from bemobi_source_status import _life360_reserve_status


def test_reserve_status_requires_provenance_and_keeps_failures_visible():
    now = datetime(2026, 12, 4, 8, tzinfo=UTC)
    reserve = {"code": "LIFE360_IR_LSEG", "fetched_at": "2026-08-26T16:36:08Z"}
    primary = {
        "status": "OK",
        "checked_at": "2026-12-04T03:45:14Z",
        "metadata_json": json.dumps({"result": {
            "status": "ok", "provider": "Yahoo Finance", "fallback_used": False,
            "series": {"LIF": {"status": "ok"}},
        }}),
        "lif_source": "YAHOO_FINANCE",
        "lif_date": "2026-12-03",
    }
    assert _life360_reserve_status(reserve, primary, now=now)[0] == "NOT_REQUIRED"
    for change in ({"status": "DOWN"}, {"status": "DEGRADED"}, {"status": "UNKNOWN"},
                   {"code": None}, {"fetched_at": "2026-12-04T07:00:00Z"}):
        assert _life360_reserve_status({**reserve, **change}, primary, now=now) is None
    for change in ({"status": "DOWN"}, {"checked_at": "2026-12-01T03:45:14Z"},
                   {"metadata_json": "{}"}, {"lif_date": "2026-11-01"},
                   {"lif_source": "UNVERIFIED"}):
        assert _life360_reserve_status(reserve, {**primary, **change}, now=now) is None
    assert _life360_reserve_status(reserve, {**primary, "lif_source": "LIFE360_IR_LSEG"}, now=now)[0] == "DEGRADED"
