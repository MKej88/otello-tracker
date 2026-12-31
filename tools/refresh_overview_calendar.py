"""Daily public calendars. Collect without credentials, then patch D1 by source."""

from __future__ import annotations

import calendar
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from overview_market_expectations import SERIES, parse_expectations

OSLO = ZoneInfo("Europe/Oslo")
BRASILIA = ZoneInfo("America/Sao_Paulo")
US_EASTERN = ZoneInfo("America/New_York")
BCB = "https://www.bcb.gov.br/api/exportarics/sitebcb/agendaics?lista="
BCB_PAGE = "https://www.bcb.gov.br/acessoinformacao/calendariobc_ics"
FEEDS = {
    "cam": (
        "Brasil",
        "Câmara dos Deputados",
        "https://dadosabertos.camara.leg.br/api/v2/eventos?dataInicio={start}&dataFim={end}&itens=100&ordem=ASC&ordenarPor=dataHoraInicio",
    ),
    "nb": ("Norge", "Norges Bank", "https://www.norges-bank.no/aktuelt/kalender/"),
    "ssb": ("Norge", "SSB", "https://www.ssb.no/kalender"),
    "ot": ("Otello", "Otello IR", "https://www.otellocorp.com/ir/calendar"),
    "ibge": (
        "Brasil",
        "IBGE",
        "https://servicodados.ibge.gov.br/api/v3/calendario/?de=01-01-{year}&ate=31-12-{year}",
    ),
    "meet": ("Brasil", "BCB", BCB + "Reuni%c3%b5es%20do%20Copom"),
    "copom": ("Brasil", "BCB", BCB + "Atas%20e%20Comunicados%20do%20Copom"),
    "rpm": (
        "Brasil",
        "BCB",
        BCB + "Relat%C3%B3rio%20de%20Pol%C3%ADtica%20Monet%C3%A1ria",
    ),
    "fiscal": ("Brasil", "BCB", BCB + "Estat%c3%adsticas%20fiscais"),
    "cmn": ("Brasil", "BCB", BCB + "Reuni%c3%b5es%20do%20CMN%20e%20COMOC"),
    "bls": ("USA", "BLS", "https://www.bls.gov/schedule/news_release/bls.ics"),
    "beaics": (
        "USA",
        "BEA",
        "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics",
    ),
    "fed": (
        "USA",
        "Federal Reserve",
        "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    ),
}
ICS = {
    "meet": {"Reunião do Copom": ("copom", "Copom rentebeslutning")},
    "copom": {"Ata da Reunião do Copom": ("minutes", "Rentemøtereferat (Copom)")},
    "rpm": {"Relatório de Política Monetária": ("report", "Pengepolitisk rapport")},
    "fiscal": {"Estatísticas fiscais": ("fiscal", "Offentlige finanser")},
    "cmn": {"Reunião do CMN": ("policy", "Møte i pengepolitisk råd (CMN)")},
    "bls": {
        "Consumer Price Index": ("cpi", "Inflasjon (CPI)"),
        "Employment Situation": ("jobs", "Arbeidsmarkedsrapport (Nonfarm Payrolls)"),
    },
    "beaics": {"Personal Income and Outlays": ("pce", "Inflasjon (PCE)")},
}
IBGE = {
    9256: ("inflation", "IPCA"),
    9260: ("inflation", "IPCA-15"),
    9171: ("labor", "Arbeidsledighet (PNAD)"),
    9300: ("gdp", "BNP"),
}


def releases(key, body, today):
    if key in ICS:
        yield from ical(key, body)
    elif key == "cam":
        data = json.loads(body)
        for event in data["dados"]:
            if event["situacao"] != "Convocada":
                continue
            title = event["descricao"] or ""
            if re.search(r"posse (?:ao|do) presidente .{0,50}república", title, re.I):
                name = "Presidentinnsettelse"
            elif (
                "Deliberativa" in event["descricaoTipo"]
                and "Não Deliberativa" not in event["descricaoTipo"]
            ):
                if re.search(
                    r"orçamento da união|lei orçamentária anual|diretrizes orçamentárias",
                    title,
                    re.I,
                ):
                    name = "Budsjettbehandling i Kongressen"
                elif re.search(
                    r"arcabouço fiscal|meta fiscal|reforma tributária", title, re.I
                ):
                    name = "Behandling av skatte- og finanspolitikk"
                else:
                    continue
            else:
                continue
            local = datetime.fromisoformat(event["dataHoraInicio"]).replace(
                tzinfo=ZoneInfo("America/Sao_Paulo")
            )
            yield "politics", name, local, True
    elif key == "nb":
        data = json.JSONDecoder().raw_decode(
            body.split('"initialResponse":', 1)[1].lstrip()
        )[0]
        for item in data["hits"]:
            title = item["title"]
            if "årstale" in title.lower():
                kind, title = "speech", "Sentralbanksjefens årstale"
            elif title.startswith("Regionalt nettverk"):
                kind = "regional"
            elif title.startswith("Rentebeslutning"):
                kind = "rate"
            elif title.lower().startswith("pengepolitisk rapport"):
                kind = "report"
            else:
                continue
            instant = datetime.fromisoformat(item["date"])
            yield (
                kind,
                title,
                instant if item.get("eventTime") else instant.date(),
                True,
            )
    elif key == "ssb":
        schedule = re.search(r"publiserer mandag-fredag kl\. (\d\d)[.:](\d\d)", body)
        for part in body.split('class="calendar-day ')[1:]:
            day = date.fromisoformat(re.search(r'dateTime="([\d-]+)T', part)[1])
            start = (
                datetime(
                    day.year,
                    day.month,
                    day.day,
                    int(schedule[1]),
                    int(schedule[2]),
                    tzinfo=OSLO,
                )
                if schedule
                else day
            )
            for title in re.findall(r'<h2 class="link-text">([^<]+)', part):
                if title.strip() == "Konsumprisindeksen":
                    yield "cpi", "Inflasjon (KPI og KPI-JAE)", start, True
                elif title.strip() == "Arbeidskraftundersøkelsen":
                    yield "labor", "Arbeidsledighet (AKU)", start, True
                elif title.strip() == "Nasjonalregnskap" or title.startswith(
                    "Nasjonalregnskap – foreløpig"
                ):
                    yield "gdp", "BNP", start, True
    elif key == "ibge":
        data = json.loads(body)
        if data["totalPages"] != 1 or data["count"] != len(data["items"]):
            raise ValueError("Incomplete IBGE calendar")
        for item in data["items"]:
            if item["produto_id"] in IBGE:
                published = datetime.strptime(
                    item["data_divulgacao"], "%d/%m/%Y %H:%M:%S"
                )
                # For these indicators, the calendar's noon matches 09:00
                # Brasília in IBGE's press releases and noon UTC in Investing.
                # Leave other offset-free times unresolved until corroborated.
                start = (
                    published.replace(tzinfo=UTC)
                    if published.time() == time(12)
                    else published.date()
                )
                yield *IBGE[item["produto_id"]], start, True
    elif key == "ot":
        for day, raw in re.findall(
            r'"date":\{"type":"Date","value":"([\d-]+)"\},"name":\{"type":"Text","value":("(?:[^"\\]|\\.)*")',
            body,
        ):
            title = json.loads(raw)
            kind = "CORPORATE"
            if "presentation" in title.lower():
                kind, title = (
                    "CONFERENCE_CALL",
                    re.sub("(?i).*presentation", "Resultatpresentasjon", title),
                )
            elif "general meeting" in title.lower():
                kind, title = (
                    "AGM",
                    "Ekstraordinær generalforsamling"
                    if "extraordinary" in title.lower()
                    else "Generalforsamling",
                )
            elif "report" in title.lower():
                kind = "RESULTS"
                title = (
                    title.replace("Quarterly Report - ", "Kvartalsrapport ")
                    .replace("Annual Report", "Årsrapport")
                    .replace("Half-yearly Report", "Halvårsrapport")
                )
            yield kind, title, date.fromisoformat(day), True
    elif key == "fed":
        meetings = set()
        sections = re.split(r"(\d{4}) FOMC Meetings</a>", body)
        for year, section in zip(sections[1::2], sections[2::2]):
            for month, last in re.findall(
                r'fomc-meeting__month[^>]*><strong>([^<]+)</strong></div>\s*<div class="fomc-meeting__date[^>]*>\d+-(\d+)',
                section,
            ):
                number = list(calendar.month_abbr).index(
                    month.split("/")[-1].strip()[:3]
                )
                meetings.add(date(int(year), number, int(last)))
        # Fed confirms at the preceding meeting. Minutes normally follow three
        # weeks later. Never mark this calculated date as confirmed.
        ordered = sorted(meetings)
        for i, day in enumerate(ordered):
            yield (
                "rate",
                "Rentebeslutning (Fed)",
                datetime.combine(day, time(14), US_EASTERN),
                i > 0 and ordered[i - 1] < today,
            )
            yield (
                "minutes",
                "Rentemøtereferat (FOMC)",
                datetime.combine(day + timedelta(weeks=3), time(14), US_EASTERN),
                False,
            )


def ical(key, body):
    body = re.sub(r"\r?\n[ \t]", "", body).replace("\r", "")
    if "END:VCALENDAR" not in body or body.count("BEGIN:VEVENT") != body.count(
        "END:VEVENT"
    ):
        raise ValueError("Incomplete iCalendar")
    meetings = set()
    for block in body.split("BEGIN:VEVENT")[1:]:
        if "STATUS:CANCELLED" in block:
            continue
        title = (
            re.search(r"^SUMMARY:(.*)", block, re.M)[1]
            .strip()
            .strip("\u200b")
            .split("\\,")[0]
        )
        if title not in ICS[key]:
            continue
        zone, stamp = re.search(
            r"^DTSTART(?:;VALUE=DATE-TIME)?(?:;TZID=([^:]+))?:(\d{8}T\d{6}Z?)$",
            block,
            re.M,
        ).groups()
        tz = (
            UTC
            if stamp.endswith("Z")
            else ZoneInfo("America/New_York" if zone == "US-Eastern" else zone)
        )
        instant = datetime.strptime(stamp.rstrip("Z"), "%Y%m%dT%H%M%S").replace(
            tzinfo=tz
        )
        if key == "meet":
            meetings.add(instant.date())
        else:
            yield (
                *ICS[key][title],
                instant.date() if instant.time().isoformat() == "00:00:00" else instant,
                True,
            )
    # BCB publishes one all-day entry per session. Only the second is a decision.
    for day in sorted(meetings):
        if (
            day - timedelta(days=1) in meetings
            and day + timedelta(days=1) not in meetings
        ):
            # Meeting times are not release times. The BCB publishes the
            # decision after the meeting, usually from 18:30 Brasília time.
            yield (
                "copom",
                "Copom rentebeslutning",
                datetime.combine(day, time(18, 30), BRASILIA),
                True,
            )


def parse(key, body, today):
    scope, source, url = FEEDS[key]
    url = (
        BCB_PAGE
        if source == "BCB"
        else url.format(year=today.year, start=today, end=today + timedelta(days=90))
    )
    rows = {}
    for kind, title, start, confirmed in releases(key, body, today):
        timed = isinstance(start, datetime)
        if timed and not start.tzinfo:
            raise ValueError("Missing timezone")
        day = start.astimezone(OSLO).date() if timed else start
        if not today - timedelta(days=31) <= day <= today + timedelta(days=365):
            continue
        if not title or len(title) > 180:
            raise ValueError("Unexpected event name")
        rows[day, kind, title] = dict(
            date=day.isoformat(),
            name=title,
            kind=kind,
            starts_at_utc=start.astimezone(UTC).isoformat() if timed else None,
            time_status=("ESTIMATED" if key in {"meet", "fed"} else "CONFIRMED")
            if timed
            else "NOT_PUBLISHED",
            scope=scope,
            source=source,
            source_url=url,
            date_status="confirmed" if confirmed else "estimated",
            importance="Middels"
            if kind in {"regional", "policy", "fiscal", "labor", "minutes"}
            else "Høy",
        )
    if key == "cam" and not rows and json.loads(body)["dados"]:
        return []  # A populated agenda can legitimately have no relevant sessions.
    if not any(day >= today for day, _, _ in rows) or len(rows) > 120:
        raise ValueError("No usable upcoming calendar")
    return list(rows.values())


def collect(today):
    patch = {}
    for key, (_, _, url) in FEEDS.items():
        try:
            request = urllib.request.Request(
                url.format(
                    year=today.year, start=today, end=today + timedelta(days=90)
                ),
                headers={
                    "User-Agent": "OtelloTracker/1.0 (+https://github.com/MKej88/otello-tracker)",
                    "Accept": "*/*",
                },
            )
            with urllib.request.urlopen(request, timeout=18) as response:
                raw = response.read(5_000_001)
                if len(raw) > 5_000_000 or response.status != 200:
                    raise ValueError("Invalid response")
            rows = parse(key, raw.decode("utf-8-sig"), today)
            patch[key] = {"observed": today.isoformat(), "rows": rows}
            print(key, len(rows))
        except Exception as exc:
            print(f"::warning::{key}: {type(exc).__name__}, retaining last good dates")
    if not patch:
        raise ValueError("All calendars unavailable")

    # Independent series failures leave the previous cache untouched.
    def collect_series(item):
        key, series = item
        try:
            request = urllib.request.Request(
                series.url,
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; OtelloTracker/1.0; +https://otellotracker.com)",
                    "Accept-Language": "en-US,en;q=0.8",
                },
            )
            with urllib.request.urlopen(request, timeout=15) as response:
                raw = response.read(2_097_153)
            if len(raw) > 2_097_152:
                raise ValueError("Oversized Investing.com response")
            return key, parse_expectations(series, raw.decode("utf-8"), today)
        except Exception as exc:
            print(
                f"::warning::{key}: {type(exc).__name__}, retaining last good consensus"
            )
            return key, None

    with ThreadPoolExecutor(max_workers=4) as executor:
        for key, snapshot in executor.map(collect_series, SERIES.items()):
            if snapshot is not None:
                patch[key] = snapshot
                print(key, len(snapshot["expectations"]))
    return patch


def publish(query, patch):
    # Each source is an atomic replacement (including rescheduled dates).
    # Absent keys survive a partial outage.
    if (
        not patch
        or not patch.keys() <= (FEEDS.keys() | SERIES.keys())
        or any(not v["rows"] and k != "cam" for k, v in patch.items() if k in FEEDS)
    ):
        raise ValueError("Invalid calendar patch")
    query(
        """INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
             ON CONFLICT(key) DO UPDATE SET value=json_patch(runtime_state.value,excluded.value),
             updated_at=excluded.updated_at""",
        (
            "overview_calendar_v1",
            json.dumps(patch, separators=(",", ":")),
            datetime.now(UTC).isoformat(),
        ),
    )


if __name__ == "__main__":
    path = Path(sys.argv[2])
    if sys.argv[1] == "collect":
        path.write_text(json.dumps(collect(datetime.now(OSLO).date())))
    elif sys.argv[1] == "publish":
        from reactivate_bemobi_translation_documents import d1_client

        publish(d1_client("CLOUDFLARE_API_TOKEN"), json.loads(path.read_text()))
