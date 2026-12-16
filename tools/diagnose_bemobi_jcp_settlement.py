"""Issues #928 and #1233: read-only Q3 and Q4 2026 JCP audit, not bank confirmation."""
from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation

EX = "2026-11-18"
PAID = "2026-11-30"
PRE = "2026-11-27"
CENT = Decimal("0.01")
GROSS = Decimal("0.19178292")
NET = Decimal("0.15822091")


def num(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Nonfinite amount")
    return result


def near(a, b):
    return abs(num(a) - num(b)) <= CENT


def evaluate(action, holding, fx, movements, cash, ona, nav, interval, full):
    """All conditions must be supported by observed rows; no inferred payment."""
    checks = {}
    try:
        checks["source_terms"] = (
            action["id"] == 20 and action["source_document_id"] is not None
            and action["ex_date"] == EX and action["payment_date"] == PAID
            and action["record_date"] == "2026-11-17"
            and num(action["gross_per_share"]) == GROSS
            and num(action["net_amount_per_share"]) == NET
            and num(action["withholding_rate"]) == Decimal("0.175")
            and action["tax_treatment"] == "PUBLISHED_NET"
        )
        shares = num(holding["shares"])
        rate = num(fx["rate"])
        checks["holding_fx"] = shares > 0 and shares == shares.to_integral_value() and rate > 0
        gross = GROSS * shares
        tax = -(GROSS - NET) * shares
        receipt = [m for m in movements if m["corporate_action_id"] == action["id"]]
        withholding = [m for m in movements if m["external_movement_id"] == "bemobi-withholding:" + action["external_action_id"]]
        checks["exactly_two_cash_rows"] = len(movements) == 2 and len(receipt) == len(withholding) == 1
        if checks["exactly_two_cash_rows"]:
            for name, row, amount, kind in (
                ("gross_receipt", receipt[0], gross, "BEMOBI_JCP"),
                ("withholding", withholding[0], tax, "TAX"),
            ):
                checks[name] = (
                    row["movement_date"] == PAID and row["movement_type"] == kind
                    and row["currency"] == "BRL"
                    and row["source_document_id"] == action["source_document_id"]
                    and row["confidence"] == "ESTIMATED"
                    and num(row["amount_original"]) == amount
                    and num(row["fx_rate_to_nok"]) == rate
                    and near(row["amount_nok"], amount * rate)
                )
        else:
            checks["gross_receipt"] = checks["withholding"] = False
        checks["prior_receivable"] = (
            PRE in ona and sum(c.get("corporate_action_id") == action["id"]
            for c in json.loads(ona[PRE]["receivable_components_json"] or "[]")) == 1
            and num(ona[PRE]["associated_receivable_nok"]) > 0
        )
        checks["receivable_removed"] = (
            PAID in ona and not any(c.get("corporate_action_id") == action["id"]
            for c in json.loads(ona[PAID]["receivable_components_json"] or "[]"))
            and num(ona[PAID]["associated_receivable_nok"]) == 0
            and ona[PAID]["receivable_quality"] == "NONE"
        )
        before, after = cash[PRE], cash[PAID]
        checks["cash_rollforward"] = (
            before["period_start_date"] == after["period_start_date"]
            and before["period_start_date"] is not None
            and before["quality"] == after["quality"] == "FORECAST_PARTIAL"
            and near(num(after["cash_nok"]) - num(before["cash_nok"]), interval)
            and near(num(after["cumulative_known_movements_nok"])
                     - num(before["cumulative_known_movements_nok"]), interval)
        )
        # FULL can legitimately be DEGRADED when base ONA is carried forward
        # after the last report. Quality is not an arithmetic reconciliation.
        # Preserve the status and check all three amounts independently.
        checks["full_nav_reconciled"] = (
            nav["nav_scope"] == "FULL"
            and nav["status"] in {"DEGRADED", "ESTIMATED", "BACKFILLED"}
            and near(nav["cash_estimate_nok"], after["cash_nok"])
            and near(nav["other_net_assets_nok"], ona[PAID]["amount_nok"])
            and near(nav["nav_total_nok"], num(nav["bemobi_value_nok"])
                     + num(nav["cash_estimate_nok"]) + num(nav["other_net_assets_nok"]))
        )
        checks["full_refresh_target"] = full["target_date"] >= PAID and full["status"] == "SUCCESS"
        amounts = {
            "holding_shares": str(shares), "payment_fx": str(rate), "payment_fx_date": fx.get("rate_date"),
            "gross_brl": str(gross), "withholding_brl": str(tax), "net_brl": str(gross + tax),
            "gross_nok": str(gross * rate), "withholding_nok": str(tax * rate),
            "net_nok": str((gross + tax) * rate),
            "prior_receivable_nok": str(ona[PRE]["associated_receivable_nok"]),
            "payment_receivable_nok": str(ona[PAID]["associated_receivable_nok"]),
            "cash_before_nok": str(before["cash_nok"]), "cash_after_nok": str(after["cash_nok"]),
            "all_interval_cash_movements_nok": str(interval),
            "full_job_id": full["id"],
            "full_nav_status": nav["status"] if nav["status"] in {"DEGRADED", "ESTIMATED", "BACKFILLED"} else "UNKNOWN",
            "full_nav_cash_nok": str(num(nav["cash_estimate_nok"])),
            "full_nav_ona_nok": str(num(nav["other_net_assets_nok"])),
            "ona_daily_nok": str(num(ona[PAID]["amount_nok"])),
            "full_nav_total_nok": str(num(nav["nav_total_nok"])),
            "full_nav_expected_nok": str(num(nav["bemobi_value_nok"])
                     + num(nav["cash_estimate_nok"]) + num(nav["other_net_assets_nok"])),
        }
    except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError):
        return {"verified": False, "checks": checks, "reason": "missing_or_invalid_evidence"}
    return {"verified": all(checks.values()), "checks": checks, "amounts": amounts}



def cash_bridge_evidence(cash, anchor, movements):
    """Reproduce the documented known-flows-only cash timing policy, with evidence."""
    anchor_date = anchor["as_of_date"]
    if len(movements) > 500:
        raise ValueError("Too many cash movements for bounded audit")
    if not anchor_date <= PRE:
        raise ValueError("Unexpected reported cash anchor")
    modeled = {PRE: Decimal("0"), PAID: Decimal("0")}
    raw_interval = Decimal("0")
    interval_rows = []
    exclusions = []
    for row in movements:
        day = row["movement_date"]
        if not anchor_date < day <= PAID:
            raise ValueError("Movement outside audit interval")
        raw = num(row["amount_nok"])
        amount = raw
        match = re.search(r"during\s+(20\d{2}-\d{2}-\d{2})[–-](20\d{2}-\d{2}-\d{2})",
                          str(row.get("description") or ""), re.I)
        if row["movement_type"] == "OTELLO_BUYBACK" and match and match.group(1) <= anchor_date < day:
            amount = Decimal("0")
            exclusions.append(dict(id=row["id"], movement_date=day,
                period_start=match.group(1), period_end=match.group(2), amount_nok=str(raw)))
        for target in modeled:
            if day <= target:
                modeled[target] += amount
        if day > PRE:
            raw_interval += raw
            interval_rows.append(dict(id=row["id"], movement_date=day,
                movement_type=row["movement_type"], source_document_id=row["source_document_id"],
                raw_nok=str(raw), modeled_nok=str(amount),
                period=list(match.groups()) if match else None))
    dates = {}
    for target, expected in modeled.items():
        stored = cash[target]
        cumulative = num(stored["cumulative_known_movements_nok"])
        dates[target] = {
            "stored_cash_nok": str(num(stored["cash_nok"])),
            "stored_cumulative_nok": str(cumulative),
            "expected_cumulative_nok": str(expected),
            "cumulative_difference_nok": str(cumulative - expected),
            "implied_anchor_cash_nok": str(num(stored["cash_nok"]) - cumulative),
            "stored_anchor_date": stored["period_start_date"],
            "matches": stored["period_start_date"] == anchor_date and near(cumulative, expected),
        }
    interval = modeled[PAID] - modeled[PRE]
    return {"anchor": anchor, "dates": dates, "interval_rows": interval_rows,
            "cross_anchor_exclusions": exclusions, "raw_interval_nok": str(raw_interval),
            "modeled_interval_nok": str(interval),
            "verified": all(d["matches"] for d in dates.values())}


def report(query):
    def rows(sql, params=()):
        if not sql.lstrip().upper().startswith("SELECT "):
            raise ValueError("Only SELECT is allowed")
        return query(sql, params)["results"]

    def one(sql, params=()):
        data = rows(sql, params)
        if len(data) != 1:
            raise ValueError("Expected one row")
        return data[0]

    action = one("""SELECT ca.id, ca.external_action_id, ca.source_document_id, ca.record_date,
        ca.ex_date, ca.payment_date, COALESCE(ca.gross_amount_per_share,ca.amount_per_share) AS gross_per_share,
        ca.net_amount_per_share, ca.withholding_rate, ca.tax_treatment
        FROM corporate_actions ca JOIN instruments i ON i.id=ca.issuer_instrument_id
        WHERE i.symbol='BMOB3' AND ca.action_type='JCP' AND ca.ex_date=? AND ca.payment_date=?
        LIMIT 2""", (EX, PAID))
    holding = one("""SELECT shares FROM bemobi_holdings
        WHERE effective_from<=? AND (effective_to IS NULL OR effective_to>=?)
        ORDER BY effective_from DESC,id DESC LIMIT 1""", (EX, EX))
    fx = one("""SELECT fr.rate, substr(fr.observed_at,1,10) AS rate_date
        FROM fx_rates fr JOIN sources s ON s.id=fr.source_id
        WHERE fr.base_currency='BRL' AND fr.quote_currency='NOK'
        AND substr(fr.observed_at,1,10) BETWEEN date(?,'-7 days') AND ?
        ORDER BY substr(fr.observed_at,1,10) DESC,
        CASE s.code WHEN 'NORGES_BANK' THEN 0 WHEN 'ECB' THEN 1 ELSE 5 END,
        fr.observed_at DESC,fr.id DESC LIMIT 1""", (PAID, PAID))
    movements = rows("""SELECT id,movement_date,movement_type,amount_nok,amount_original,
        currency,fx_rate_to_nok,source_document_id,confidence,corporate_action_id,external_movement_id
        FROM cash_movements WHERE corporate_action_id=? OR external_movement_id=?
        OR (source_document_id=? AND movement_type IN ('BEMOBI_JCP','TAX'))
        ORDER BY id LIMIT 20""", (action["id"], "bemobi-withholding:" + action["external_action_id"], action["source_document_id"]))
    cash = {r["estimate_date"]: r for r in rows("""SELECT estimate_date,cash_nok,quality,period_start_date,
        cumulative_known_movements_nok FROM cash_daily_estimates WHERE estimate_date IN (?,?)""", (PRE, PAID))}
    ona = {r["estimate_date"]: r for r in rows("""SELECT estimate_date,amount_nok,associated_receivable_nok,
        receivable_quality,receivable_components_json FROM other_net_assets_daily_estimates
        WHERE estimate_date IN (?,?)""", (PRE, PAID))}
    nav = one("""SELECT nav_scope,status,cash_estimate_nok,other_net_assets_nok,bemobi_value_nok,nav_total_nok
        FROM nav_snapshots WHERE nav_scope='FULL' AND calculation_version='full-market-nav-daily-v2'
        AND substr(as_of_at,1,10)=? ORDER BY as_of_at DESC,id DESC LIMIT 1""", (PAID,))
    anchor = one("""SELECT id,as_of_date,amount_nok,reported_amount,reported_currency,source_document_id
        FROM cash_anchors WHERE anchor_type='REPORTED' AND as_of_date<=?
        ORDER BY as_of_date DESC,id DESC LIMIT 1""", (PAID,))
    bridge_rows = rows("""SELECT id,movement_date,movement_type,amount_nok,source_document_id,description
        FROM cash_movements WHERE movement_date>? AND movement_date<=?
        ORDER BY movement_date,id LIMIT 501""", (anchor["as_of_date"], PAID))
    bridge = cash_bridge_evidence(cash, anchor, bridge_rows)
    print("CASH_BRIDGE_1235", json.dumps(bridge, ensure_ascii=False, sort_keys=True))
    interval = bridge["modeled_interval_nok"]
    full = one("""SELECT id,status,json_extract(metadata_json,'$.target_date') AS target_date
        FROM job_runs WHERE job_name='cloudflare_full_refresh' AND json_valid(metadata_json)
        AND json_extract(metadata_json,'$.target_date')>=? ORDER BY id DESC LIMIT 1""", (PAID,))
    result = evaluate(action, holding, fx, movements, cash, ona, nav, interval, full)
    result["checks"]["cash_cumulative_reconciled"] = bridge["verified"]
    result["verified"] = result["verified"] and bridge["verified"]
    return result



def report_q4(query):
    """Issue #1233: read-only announcement check, independent of future settlement."""
    def rows(sql, params=()):
        if not sql.lstrip().upper().startswith("SELECT "):
            raise ValueError("Only SELECT is allowed")
        return query(sql, params)["results"]

    actions = rows("""SELECT ca.id, ca.external_action_id, ca.source_document_id,
        ca.announcement_date, ca.record_date, ca.ex_date, ca.payment_date,
        ca.gross_total_amount, ca.net_total_amount, ca.currency, s.code AS source_code,
        length(d.content_sha256) AS digest_length,
        COALESCE(ca.gross_amount_per_share,ca.amount_per_share) AS gross_per_share,
        ca.net_amount_per_share, ca.withholding_rate, ca.tax_treatment
        FROM corporate_actions ca JOIN instruments i ON i.id=ca.issuer_instrument_id
        LEFT JOIN source_documents d ON d.id=ca.source_document_id
        LEFT JOIN sources s ON s.id=d.source_id
        WHERE i.symbol='BMOB3' AND ca.action_type='JCP'
        AND (ca.record_date=? OR ca.ex_date=? OR ca.payment_date=?)
        ORDER BY ca.id LIMIT 20""", ("2026-12-16", "2026-12-17", "2026-12-30"))
    matching = [a for a in actions if a["record_date"] == "2026-12-16"
        or a["ex_date"] == "2026-12-17" or a["payment_date"] == "2026-12-30"]
    checks = {"unique_action": len(actions) == len(matching) == 1}
    result = {"checks": checks, "actions": actions, "verified": False}
    if not checks["unique_action"]:
        return result
    action = matching[0]
    try:
        checks["terms"] = (
            action["source_document_id"] is not None
            and action["source_code"] in {"CVM", "BEMOBI_IR"}
            and action["digest_length"] == 64 and action["currency"] == "BRL"
            and action["announcement_date"] == "2026-12-11"
            and num(action["gross_total_amount"]) == 24_000_000
            and num(action["net_total_amount"]) == 19_800_000
            and action["record_date"] == "2026-12-16"
            and action["ex_date"] == "2026-12-17"
            and action["payment_date"] == "2026-12-30"
            and num(action["gross_per_share"]) == Decimal("0.28767439")
            and num(action["net_amount_per_share"]) == Decimal("0.23733137")
            and num(action["withholding_rate"]) == Decimal("0.175")
            and action["tax_treatment"] == "PUBLISHED_NET")
    except (KeyError, TypeError, ValueError, InvalidOperation):
        checks["terms"] = False
    pre = rows("""SELECT estimate_date, receivable_components_json
        FROM other_net_assets_daily_estimates
        WHERE estimate_date>=? AND estimate_date<?
        ORDER BY estimate_date DESC LIMIT 6""", ("2026-12-11","2026-12-17"))
    components = [json.loads(row["receivable_components_json"] or "null") for row in pre]
    checks["no_pre_ex_receivable"] = bool(pre) and all(
        isinstance(items, list) and all(isinstance(c, dict) and c.get("corporate_action_id") is not None
            and str(c["corporate_action_id"]) != str(action["id"]) for c in items)
        for items in components)
    result["pre_ex_date_checked"] = pre[0]["estimate_date"] if pre else None
    early_cash = rows("""SELECT id,movement_date,movement_type FROM cash_movements
        WHERE (corporate_action_id=? OR external_movement_id=?
            OR (source_document_id=? AND movement_type IN ('BEMOBI_JCP','TAX')))
        AND movement_date<? ORDER BY id LIMIT 20""",
        (action["id"], "bemobi-withholding:" + action["external_action_id"], action["source_document_id"], "2026-12-30"))
    checks["no_early_cash"] = not early_cash
    result["early_cash"] = early_cash
    result["verified"] = all(checks.values())
    return result


def report_q4_ex_date(query, announcement):
    """Read the dated FULL snapshot even before the next nightly reconciliation."""
    missing = {"status": "unverified"}
    if not announcement.get("verified"):
        return missing
    action, = announcement["actions"]
    ex = action["ex_date"]
    rows = query("""SELECT substr(n.as_of_at,1,10) AS day, n.status, n.other_net_assets_nok,
        n.nav_total_nok, n.bemobi_value_nok, n.cash_estimate_nok,
        json_extract(n.components_json,'$.other_net_assets.receivable_components') AS nav_receivables,
        o.receivable_components_json, o.associated_receivable_nok, o.base_amount_nok,
        o.option_liability_nok, o.amount_nok, c.cash_nok,
        (SELECT shares FROM bemobi_holdings WHERE effective_from<=?
          AND (effective_to IS NULL OR effective_to>=?) ORDER BY effective_from DESC,id DESC LIMIT 1) AS shares
        FROM nav_snapshots n
        LEFT JOIN other_net_assets_daily_estimates o ON o.estimate_date=substr(n.as_of_at,1,10)
        LEFT JOIN cash_daily_estimates c ON c.estimate_date=substr(n.as_of_at,1,10)
        WHERE n.nav_scope='FULL' AND n.calculation_version='full-market-nav-daily-v2'
          AND substr(n.as_of_at,1,10)>=?
        ORDER BY substr(n.as_of_at,1,10),n.as_of_at DESC,n.id DESC LIMIT 1""", (ex, ex, ex))["results"]
    if not rows:
        return {"status": "pending"}
    row, = rows
    if row["day"] != ex or row["status"] not in {"ESTIMATED", "DEGRADED", "BACKFILLED"}:
        return missing
    try:
        items = json.loads(row["receivable_components_json"])
        if not isinstance(items, list) or items != json.loads(row["nav_receivables"]):
            return missing
        component, = [c for c in items if str(c["corporate_action_id"]) == str(action["id"])]
        shares = num(row["shares"])
        gross = shares * num(action["gross_per_share"])
        net = shares * num(action["net_amount_per_share"])
        rate = num(component["brl_nok"])
        fx_day = date.fromisoformat(component["brl_nok_date"])
        total = sum(num(c["amount_nok"]) for c in items)
        calibration = component["calibration"]
        if not (shares > 0 and shares == shares.to_integral_value() and num(component["holding_shares"]) == shares
                and component["action_type"] == "JCP" and component["ex_date"] == ex
                and component["payment_date"] == action["payment_date"] and component["quality"] == "ESTIMATED_NET"
                and calibration["source_document_id"] == action["source_document_id"]
                and calibration["basis"] == "PUBLISHED_NET" and calibration["shareholder_specific_tax_confirmed"] is False
                and rate > 0 and 0 <= (date.fromisoformat(ex) - fx_day).days <= 7
                and near(component["gross_brl"], gross) and near(component["amount_nok"], net * rate)
                and near(row["associated_receivable_nok"], total)
                and near(row["amount_nok"], num(row["base_amount_nok"]) + total - num(row["option_liability_nok"]))
                and near(row["other_net_assets_nok"], row["amount_nok"]) and near(row["cash_nok"], row["cash_estimate_nok"])
                and near(row["nav_total_nok"], num(row["bemobi_value_nok"]) + num(row["cash_nok"]) + num(row["amount_nok"]))):
            return missing
        return {"status": "verified", "date": ex, "nav_status": row["status"], "shares": int(shares),
                "gross_brl": str(gross), "net_brl": str(net), "brl_nok": str(rate), "fx_date": fx_day.isoformat(),
                "receivable_nok": str(num(component["amount_nok"]))}
    except (ArithmeticError, KeyError, ValueError, TypeError):
        return missing


def report_lifecycle(query, *, q4_window=False):
    """Read the persisted general lifecycle control, including failure reasons."""
    rows = query("""SELECT id,status,finished_at,
        json_extract(metadata_json,'$.target_date') AS target_date,
        json_extract(metadata_json,'$.sources.bemobi_web.distribution_ingestion.status') AS ingestion_status,
        json_extract(metadata_json,'$.sources.bemobi_web.distribution_ingestion.review_required') AS review_required,
        json_extract(metadata_json,'$.sources.bemobi_web.distribution_ingestion.notices_checked') AS notices_checked,
        json_extract(metadata_json,'$.nav.distribution_reconciliation') AS lifecycle,
        json_extract(metadata_json,'$.critical_errors') AS critical_errors,
        json_extract(metadata_json,'$.nav.cash_history_repair') AS cash_repair,
        json_extract(metadata_json,'$.nav.receivable_history_repair') AS receivable_repair
        FROM job_runs WHERE job_name='cloudflare_full_refresh'
        AND json_valid(metadata_json)
        AND (?=0 OR json_extract(metadata_json,'$.target_date')<=?)
        ORDER BY id DESC LIMIT 1""", (int(q4_window), "2027-01-21"))["results"]
    if len(rows) != 1:
        raise ValueError("Missing full refresh")
    row = rows[0]
    for key in ("lifecycle", "critical_errors", "cash_repair", "receivable_repair"):
        if isinstance(row.get(key), str):
            row[key] = json.loads(row[key])
    return row


def q4_progress(job, announcement):
    """Tie the persisted full NAV audit to this announcement and actual checked dates."""
    lifecycle = job.get("lifecycle") or {}
    days = lifecycle.get("checked_days") or []
    target = lifecycle.get("target_date") or ""
    result = {"through": lifecycle.get("nav_date"), "ex_date": "pending", "payment": "pending"}
    if not announcement["verified"]:
        return dict(result, verified=False)
    action = announcement["actions"][0]
    ex, paid = action["ex_date"], action["payment_date"]
    matches = [row for row in lifecycle.get("actions", [])
               if row.get("id") == action["id"] and row.get("source_document_id") == action["source_document_id"]
               and row.get("type") == "JCP" and row.get("ex_date") == ex and row.get("payment_date") == paid]
    stage = "announced" if target < ex else "receivable" if target < paid else "settlement_due"
    ok = (job.get("status") == "SUCCESS" and job.get("ingestion_status") == "ok"
          and job.get("review_required") == 0 and (job.get("notices_checked") or 0) > 0
          and lifecycle.get("status") == "ok" and lifecycle.get("failure_count") == 0
          and target == job.get("target_date") and target >= action["announcement_date"]
          and lifecycle.get("nav_date") in days
          and len(matches) == 1 and matches[0].get("stage") == stage)
    for label, day in (("ex_date", ex), ("payment", paid)):
        if target >= day:
            result[label] = "verified" if ok and day in days else "unverified"
    result["verified"] = ok and "unverified" not in result.values()
    result["all_dates_verified"] = result["verified"] and result["payment"] == "verified"
    return result


def evaluate_public_jcp(payload):
    """Kontroller API-grunnlaget for kontantsiden, ikke faktisk bankoppgjør."""
    checks = {"ready": isinstance(payload, dict) and payload.get("ready") is True}
    result = {"verified": False, "checks": checks}
    if not checks["ready"]:
        return result
    rows = payload.get("jcp_2026_distributions")
    checks["history_shape"] = isinstance(rows, list) and len(rows) <= 20 and all(
        isinstance(row, dict) for row in rows)
    if not checks["history_shape"]:
        return result
    amounts = {}
    for label, ex, paid, gross, per_share, net_share in (
        ("q3", EX, PAID, "16", "0.19178292", "0.15822091"),
        ("q4", "2026-12-17", "2026-12-30", "24", "0.28767439", "0.23733137"),
    ):
        matches = [row for row in rows if row.get("type") == "JCP" and row.get("ex_date") == ex]
        checks[label + "_unique"] = len(matches) == 1
        if len(matches) != 1:
            continue
        row = matches[0]
        try:
            checks[label + "_terms"] = (
                row.get("payment_date") == paid
                and num(row["gross_total_mbrl"]) == Decimal(gross)
                and num(row["gross_per_share_brl"]) == Decimal(per_share)
                and num(row["net_per_share_brl"]) == Decimal(net_share)
                and isinstance(row.get("source_url"), str)
                and row["source_url"].startswith("https://")
            )
            shares = num(payload["otello"]["shares"])
            rate = num(row["otello_withholding_rate_pct"])
            modeled = num(row["otello_treaty_net_mbrl"])
            checks[label + "_modeled_net"] = (
                shares > 0 and shares == shares.to_integral_value()
                and rate == Decimal("15")
                and abs(modeled - Decimal(per_share) * shares * (1-rate/100) / 1_000_000) < Decimal("0.000001")
            )
            amounts[label] = {"gross_mbrl": gross, "modeled_otello_net_mbrl": str(modeled),
                              "modeled_otello_tax_pct": str(rate)}
        except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError):
            checks[label + "_valid"] = False
    result["amounts"] = amounts
    result["verified"] = all(checks.values())
    return result


def report_public_jcp():
    import urllib.request
    import urllib.error

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    url = "https://otellotracker.com/api/bemobi/dashboard"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "OtelloTracker-Diagnostics/1.0"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=20) as response:
            data = response.read(4_000_001)
            if len(data) > 4_000_000:
                return {"verified": False, "reason": "response_too_large"}
            return evaluate_public_jcp(json.loads(data))
    except urllib.error.HTTPError as exc:
        return {"verified": False, "reason": "http_error", "http_status": exc.code}
    except (OSError, ValueError, TypeError):
        return {"verified": False, "reason": "transport_or_invalid_response"}


if __name__ == "__main__":
    from reactivate_bemobi_translation_documents import d1_client
    try:
        query = d1_client("CLOUDFLARE_READ_TOKEN")
        job = report_lifecycle(query)
        print("BEMOBI_LIFECYCLE", json.dumps(job, ensure_ascii=False, sort_keys=True))
        q4 = report_q4(query)
        print("JCP_4T26", json.dumps(q4, ensure_ascii=False, sort_keys=True))
        # The rolling audit only retains 35 days. Keep the ex-date in scope
        # even when the operator reruns this control months after settlement.
        evidence = report_lifecycle(query, q4_window=True) if (job.get("target_date") or "") > "2027-01-21" else job
        progress = q4_progress(evidence, q4)
        print("JCP_4T26_PROGRESS", json.dumps(progress, sort_keys=True))
        ex_date = report_q4_ex_date(query, q4)
        print("JCP_4T26_EX_DATE", json.dumps(ex_date, sort_keys=True))
        result = report(query)
    except Exception:
        raise SystemExit("Oppgjørsgrunnlag ikke tilgjengelig eller entydig; ikke verifisert.") from None
    public = report_public_jcp()
    print("JCP_PUBLIC_API", json.dumps(public, ensure_ascii=False, sort_keys=True))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    print("Modellert oppgjør; faktisk bankbetaling og Otello-spesifikk skatt er ikke bekreftet.")
    if (not q4["verified"] or not progress["verified"] or ex_date["status"] == "unverified"
            or (progress["ex_date"] == "verified" and ex_date["status"] != "verified")):
        raise SystemExit("JCP 4T26 ikke verifisert; behold #1233 åpen.")
    if not result["verified"]:
        raise SystemExit("Oppgjørsavstemming ikke bestått; behold #928 åpen.")

    if not public["verified"]:
        raise SystemExit("Offentlig API for Q3/Q4 ikke verifisert; behold #1233 åpen.")
