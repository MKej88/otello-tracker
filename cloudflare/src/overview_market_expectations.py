"""Match Investing.com consensus to independently published release dates."""

import json
import re
from datetime import date, timedelta
from typing import NamedTuple

from brazil_investing_consensus import _parse_rows


class Series(NamedTuple):
    country_id: int
    scope: str
    kind: str
    slug: str
    label: str
    unit: str

    @property
    def url(self) -> str:
        return f"https://www.investing.com/economic-calendar/{self.slug}"


SERIES = {
    "investing-no-cpi": Series(
        60, "Norge", "cpi", "norwegian-cpi-1179", "KPI, år", "%"
    ),
    "investing-no-core": Series(
        60,
        "Norge",
        "cpi",
        "norwegian-core-inflation-636",
        "Kjerneinflasjon, måned",
        "%",
    ),
    "investing-no-labor": Series(
        60, "Norge", "labor", "norwegian-unemployment-rate-638", "AKU", "%"
    ),
    "investing-no-gdp": Series(
        60,
        "Norge",
        "gdp",
        "norwegian-mainland-gdp-growth-1257",
        "BNP Fastlands-Norge, kvartal",
        "%",
    ),
    "investing-no-rate": Series(
        60,
        "Norge",
        "rate",
        "norwegian-interest-rate-decision-444",
        "Styringsrente",
        "%",
    ),
    "investing-us-cpi": Series(5, "USA", "cpi", "cpi-733", "CPI, år", "%"),
    "investing-us-pce": Series(
        5, "USA", "pce", "pce-price-index-904", "PCE, måned", "%"
    ),
    "investing-us-jobs": Series(
        5, "USA", "jobs", "nonfarm-payrolls-227", "Nonfarm Payrolls", "K"
    ),
    "investing-us-rate": Series(
        5, "USA", "rate", "interest-rate-decision-168", "Styringsrente", "%"
    ),
}


def parse_expectations(series: Series, html: str, today: date) -> dict:
    # Investing routes by ID even when the slug names another indicator.
    # Verify identity before interpreting forecast and previous columns.
    metadata = re.search(
        r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.DOTALL
    )
    if metadata is None:
        raise ValueError("Missing economic series metadata")
    state = json.loads(metadata[1])["props"]["pageProps"]["state"]
    event = state["economicCalendarEventStore"]["event"]
    if (
        event["country_id"] != series.country_id
        or event["page_link"] != f"/economic-calendar/{series.slug}"
    ):
        raise ValueError("Unexpected economic series")
    rows = _parse_rows(html)
    if not rows:
        raise ValueError("Missing calendar table")
    expectations = []
    numeric = re.compile(r"[+-]?\d+(?:\.\d+)?" + re.escape(series.unit))
    for row in rows:
        if row["date"] < today.isoformat() or row["actual"]:
            continue
        forecast = (row["forecast"] or "").replace("−", "-").replace(",", "")
        previous = (row["previous"] or "").replace("−", "-").replace(",", "")
        value = float(forecast[:-1]) if numeric.fullmatch(forecast) else None
        previous = row["previous"] if numeric.fullmatch(previous) else None
        if value is not None or previous is not None:
            expectations.append(
                {
                    "date": row["date"],
                    "label": series.label,
                    "value": value,
                    "unit": series.unit,
                    "previous": previous,
                    "event_consensus": value is not None,
                    "source_url": series.url,
                }
            )
    return {"observed": today.isoformat(), "expectations": expectations}


def apply_market_expectations(events: list[dict], state: dict, today: date) -> None:
    oldest = (today - timedelta(days=7)).isoformat()
    for key, series in SERIES.items():
        snapshot = state.get(key)
        if (
            not isinstance(snapshot, dict)
            or not oldest <= str(snapshot.get("observed")) <= today.isoformat()
        ):
            continue
        expectations = snapshot.get("expectations")
        if not isinstance(expectations, list):
            continue
        by_date = {
            row.get("date"): row for row in expectations if isinstance(row, dict)
        }
        for event in events:
            if event.get("scope") == series.scope and event.get("kind") == series.kind:
                expectation = by_date.get(event["date"])
                if isinstance(expectation, dict):
                    event.setdefault("market_expectations", []).append(expectation)
