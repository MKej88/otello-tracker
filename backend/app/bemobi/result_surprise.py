"""Compact comparison with dated pre-report broker estimates only."""
from datetime import date
from math import isfinite
from urllib.parse import urlsplit

METRICS = (
    ("revenue_mbrl", "adjusted_net_revenue_mbrl", "Nettoomsetning", "mbrl"),
    ("adjusted_ebitda_mbrl", "adjusted_ebitda_mbrl", "Justert EBITDA", "mbrl"),
    ("ebitda_margin_pct", "adjusted_ebitda_margin_pct", "EBITDA-margin", "pct"),
    ("adjusted_net_income_mbrl", "adjusted_net_income_mbrl", "Justert nettoresultat", "mbrl"),
)


def _day(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if isfinite(n) else None


def _url(value):
    try:
        parsed = urlsplit(str(value or ""))
        return str(value) if parsed.scheme == "https" and parsed.hostname else None
    except ValueError:
        return None


def _metric(value):
    return {"adjusted_net_revenue_mbrl": "revenue_mbrl",
            "adjusted_ebitda_margin_pct": "ebitda_margin_pct"}.get(value, value)


def build_result_surprise(latest, previews, beat_facts):
    """Use the latest report only; one latest eligible publication per broker.

    Dated archives are preferred. A source-published date strictly before the
    report also qualifies for retained previews, even if discovered later.
    A date of observation is not labelled a publication date.
    """
    period = latest.get("period")
    report_day = _day(latest.get("published_date"))
    result_url = _url(latest.get("source_url"))
    result = {"period": period, "report_date": latest.get("published_date"),
              "result_source_url": result_url, "rows": [], "status": "MISSING_REPORT"}
    if not period or report_day is None or not result_url:
        return result
    result["status"] = "NO_VERIFIED_PREVIEW"
    groups = {}
    actuals = {metric: _number(latest.get(field)) for metric, field, _, _ in METRICS}
    units = {metric: unit for metric, _, _, unit in METRICS}

    def add(item, observed=None, *, fallback=False):
        broker = str(item.get("broker") or "").strip()
        source = _url(item.get("source_url"))
        published = _day(item.get("published_date"))
        observed_day = _day(observed)
        if not broker or not source:
            return
        if published is not None:
            if published >= report_day or (observed_day is not None and published > observed_day):
                return
            cutoff = published
        elif observed_day is not None and observed_day < report_day:
            cutoff = observed_day
        else:
            return
        key = broker.casefold()
        # Publication replaces the entire older set; never backfill omitted metrics.
        rank = (cutoff, 0 if fallback else 1, observed_day or cutoff)
        old = groups.get(key)
        if old is None or rank > old["rank"]:
            groups[key] = {"rank": rank, "broker": broker, "items": {}}
        elif rank < old["rank"]:
            return
        metric = _metric(item.get("metric"))
        if metric not in units:
            return
        label = str(item.get("label") or "").casefold()
        if any(term in label for term in ("ex-swap", "ex swap", "cash profit", "lucro caixa")):
            return
        field = "value_pct" if units[metric] == "pct" else "value_mbrl"
        other = "value_mbrl" if field == "value_pct" else "value_pct"
        n = _number(item.get(field))
        if n is None or _number(item.get(other)) is not None:
            return
        value = {"broker": broker, "estimate": n, "source_url": source,
                 "published_date": published.isoformat() if published else None,
                 "observed_date": observed_day.isoformat() if observed_day else None}
        items = groups[key]["items"]
        if metric not in items:
            items[metric] = value
        elif items[metric] is not None and items[metric]["estimate"] != n:
            items[metric] = None  # conflicting same-publication values: fail closed

    for fact in previews:
        if fact.get("period") != period:
            continue
        for snapshot in fact.get("estimate_history") or []:
            observed = _day(snapshot.get("date"))
            if observed is None or observed >= report_day:
                continue
            for item in snapshot.get("estimates") or []:
                add(item, snapshot["date"])
        for item in fact.get("estimates") or []:
            add(item, fact.get("_as_of_date"))
    for fact in beat_facts:
        if fact.get("period") != period:
            continue
        for item in fact.get("metrics") or []:
            metric = _metric(item.get("metric"))
            if metric not in units:
                continue
            actual = _number(item.get("actual"))
            if actual is None or actuals.get(metric) is None or abs(actual - actuals[metric]) > .11:
                continue
            published = item.get("estimate_published_date")
            if not published and fact.get("_quality") == "PUBLIC_BROKER_PREVIEW":
                published = fact.get("published_date")
            # Auto-generated fact-level publication date is the result date,
            # and fact-level source is the result, not the broker preview.
            legacy = fact.get("_quality") == "PUBLIC_BROKER_PREVIEW"
            broker = item.get("broker") or (fact.get("broker") if legacy else None)
            source = item.get("source_url") or ((fact.get("source_url") or fact.get("_source_url")) if legacy else None)
            field = "value_pct" if units[metric] == "pct" else "value_mbrl"
            add({"metric": metric, "label": item.get("label"), "broker": broker,
                 "source_url": source, "published_date": published, field: item.get("estimate")},
                fallback=True)

    for metric, _, label, unit in METRICS:
        actual = actuals[metric]
        inputs = [group["items"][metric] for group in groups.values() if group["items"].get(metric) is not None]
        inputs.sort(key=lambda item: item["broker"].casefold())
        expected = sum(item["estimate"] for item in inputs) / len(inputs) if inputs else None
        delta = None
        if actual is not None and expected is not None:
            delta = actual - expected if unit == "pct" else ((actual - expected) / abs(expected) * 100 if expected != 0 else None)
        result["rows"].append({"metric": metric, "label": label, "unit": unit,
            "actual": actual, "estimate": expected, "broker_count": len(inputs),
            "deviation": delta, "deviation_unit": "pp" if unit == "pct" else "pct",
            "brokers": inputs})
    if any(row["deviation"] is not None for row in result["rows"]):
        result["status"] = "READY"
    return result
