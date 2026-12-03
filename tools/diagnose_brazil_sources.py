"""Bounded read-only comparison of stored Worker evidence and official BCB APIs."""
from __future__ import annotations

import argparse
import json
import re
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

SERIES = {"selic":432, "ipca_12m":13522, "ibc_br":24364, "ibc_services":29606}
SGS = "https://api.bcb.gov.br/dados/serie/bcdata.sgs."
FOCUS = "https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/ExpectativasMercadoAnuais"
MAX_BYTES = 2 * 1024 * 1024
SQL = """
SELECT rs.key, rs.updated_at, j.key AS source,
       json_extract(j.value,'$.ready') AS ready,
       json_extract(j.value,'$.live_ready') AS live_ready,
       json_extract(j.value,'$.fallback') AS fallback,
       json_extract(j.value,'$.error_kind') AS error_kind,
       json_extract(j.value,'$.http_status') AS http_status,
       json_extract(j.value,'$.response_kind') AS response_kind,
       json_extract(j.value,'$.response_bytes') AS response_bytes,
       json_extract(j.value,'$.date') AS observation_date,
       json_extract(j.value,'$.survey_date') AS survey_date,
       json_extract(j.value,'$.last_success_at') AS last_success_at,
       json_extract(j.value,'$.fallback_source') AS fallback_source,
       CASE WHEN rs.key='brazil_dashboard_snapshot_v1'
            THEN json_extract(rs.value,'$.generated_at') END AS generated_at,
       CASE WHEN rs.key='brazil_dashboard_snapshot_v1'
            THEN json_extract(rs.value,'$.as_of_date') END AS as_of_date,
       CASE WHEN rs.key='brazil_dashboard_snapshot_v1' AND j.key='focus'
            THEN json_extract(rs.value,'$.focus.data_source') END AS focus_data_source,
       CASE WHEN rs.key='brazil_dashboard_snapshot_v1' AND j.key='focus_trend'
            THEN json_extract(rs.value,'$.focus_trend.comparisons.7d.ref_date') END AS focus_7d_ref,
       CASE WHEN rs.key='brazil_dashboard_snapshot_v1' AND j.key='focus_trend'
            THEN json_extract(rs.value,'$.focus_trend.comparisons.30d.ref_date') END AS focus_30d_ref
FROM runtime_state rs, json_each(CASE WHEN json_valid(rs.value) THEN rs.value ELSE '{}' END,
    CASE WHEN rs.key='brazil_sgs_http_diagnostics_v1' THEN '$.sources' ELSE '$.source_status' END) j
WHERE rs.key IN ('brazil_sgs_http_diagnostics_v1','brazil_dashboard_snapshot_v1')
  AND j.key IN ('selic','ipca_12m','ibc_br','ibc_services','focus','focus_trend')
LIMIT 10
"""


# Read only dates/provenance from the separately published reserve. Never log
# the full D1 payload, response bodies, source URLs or credentials.
MIRROR_SQL = """
SELECT rs.key, rs.updated_at,
       json_extract(rs.value,'$.fetched_at') AS fetched_at,
       json_extract(rs.value,'$.as_of_date') AS as_of_date,
       json_extract(rs.value,'$.metrics.selic.date') AS selic_date,
       json_extract(rs.value,'$.metrics.ipca_12m.date') AS ipca_12m_date,
       json_extract(rs.value,'$.metrics.ibc_br.date') AS ibc_br_date,
       json_extract(rs.value,'$.metrics.ibc_services.date') AS ibc_services_date,
       json_extract(rs.value,'$.focus.focus_meta.ref_date') AS survey_date
FROM runtime_state rs
WHERE rs.key='brazil_official_bcb_mirror_v1' AND json_valid(rs.value)
LIMIT 1
"""
KNOWN_PROVENANCE = frozenset({
    "BCB_GITHUB_MIRROR", "BCB_OLINDA_LIVE", "LAST_GOOD_D1_CACHE",
    "PUBLISHED_FOCUS_BOOTSTRAP",
})


def safe_row(row):
    result = {}
    for field in ("key", "source", "error_kind", "response_kind"):
        value = row.get(field)
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", value):
            result[field] = value
    for field in ("fallback_source", "focus_data_source"):
        value = row.get(field)
        if isinstance(value, str) and value in KNOWN_PROVENANCE:
            result[field] = value
    for field in ("updated_at", "observation_date", "survey_date", "last_success_at",
                  "generated_at", "as_of_date", "fetched_at", "selic_date", "ipca_12m_date",
                  "ibc_br_date", "ibc_services_date", "focus_7d_ref", "focus_30d_ref"):
        value = row.get(field)
        if isinstance(value, str) and re.fullmatch(r"[0-9T:Z+.-]{10,35}", value):
            result[field] = value
    for field in ("ready", "live_ready", "fallback", "http_status", "response_bytes"):
        value = row.get(field)
        if type(value) is int and 0 <= value <= MAX_BYTES:
            result[field] = value
    return result


def requests_for(day):
    start = day - timedelta(days=570)
    date_params = urllib.parse.urlencode({
        "formato":"json", "dataInicial":start.strftime("%d/%m/%Y"),
        "dataFinal":day.strftime("%d/%m/%Y"),
    })
    for key, code in SERIES.items():
        root = f"{SGS}{code}/dados"
        yield key + ":window", root + "?" + date_params
        yield key + ":last18", root + "/ultimos/18?formato=json"
    focus_start = (day - timedelta(days=60)).isoformat()
    for indicator in ("IPCA", "Selic", "PIB Total", "Câmbio"):
        years = f"DataReferencia eq '{day.year}' or DataReferencia eq '{day.year+1}'"
        params = {
            "$format":"json", "$top":"150",
            "$select":"Indicador,DataReferencia,Data,Mediana,Media,Minimo,Maximo,numeroRespondentes",
            "$orderby":"Data desc",
            "$filter":f"Indicador eq '{indicator}' and ({years}) and baseCalculo eq 0 and Data ge '{focus_start}' and Data le '{day.isoformat()}'",
        }
        yield "focus:" + indicator, FOCUS + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def probe(label, url, opener=urllib.request.urlopen):
    request = urllib.request.Request(url, headers={
        "Accept":"application/json,*/*;q=0.8",
        "User-Agent":"otello-tracker/1.0 private-investor-dashboard",
    })
    result = {"source":label}
    try:
        with opener(request, timeout=12) as response:
            result["http_status"] = response.status
            raw = response.read(MAX_BYTES+1)
    except urllib.error.HTTPError as exc:
        result.update(http_status=exc.code, outcome="http_error")
        return result
    except (TimeoutError, OSError):
        result["outcome"] = "transport_error"
        return result
    result["response_bytes"] = len(raw)
    if len(raw) > MAX_BYTES:
        result["outcome"] = "too_large"
        return result
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        result["outcome"] = "empty" if not raw else "invalid_json"
        return result
    rows = payload.get("value") if label.startswith("focus:") and isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        result["outcome"] = "wrong_shape"
        return result
    result.update(outcome="rows" if rows else "empty_rows", rows=len(rows))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("stored", "upstream"))
    mode = parser.parse_args().mode
    if mode == "stored":
        from reactivate_bemobi_translation_documents import d1_client
        query = d1_client("CLOUDFLARE_READ_TOKEN")
        rows = query(SQL, ())["results"]
        print(f"Lagrede kilder: {len(rows)}")
        for row in rows:
            print(json.dumps(safe_row(row), ensure_ascii=False))
        mirror_rows = query(MIRROR_SQL, ())["results"]
        print(f"Lagret offisiell reserve: {len(mirror_rows)}")
        for row in mirror_rows:
            print(json.dumps(safe_row(row), ensure_ascii=False))
    else:
        day = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
        print("Kontrolldato Brasil: " + day.isoformat())
        for label, url in requests_for(day):
            print(json.dumps(probe(label, url), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
