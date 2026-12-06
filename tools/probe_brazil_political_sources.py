"""Read-only source qualification: official Brazilian political publications."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

FEEDS = {
    "fazenda": "https://www.gov.br/fazenda/pt-br/assuntos/noticias/RSS",
    "planalto": "https://www.gov.br/planalto/pt-br/acompanhe-o-planalto/noticias/RSS",
}
CAMARA = "https://dadosabertos.camara.leg.br/api/v2/"
MAX_BYTES = 512 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def get(url):
    request = urllib.request.Request(url, headers={"Accept": "application/json,application/rss+xml,application/xml,text/xml", "User-Agent": "otello-tracker/1.0"})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
        if response.status != 200:
            raise ValueError("unexpected HTTP status")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("response too large")
    return raw


def parse_feed(raw, key, today):
    # Reject DTD/entity definitions; no external entity resolution.
    if b"<!doctype" in raw.lower() or b"<!entity" in raw.lower():
        raise ValueError("unexpected document type")
    root = ET.fromstring(raw)
    if root.tag != "rss":
        raise ValueError("not RSS")
    items = root.findall("./channel/item")
    if not 1 <= len(items) <= 100:
        raise ValueError("unexpected RSS coverage")
    dates, links = [], set()
    for item in items:
        title = item.findtext("title", "").strip()
        link = urllib.parse.urlsplit(item.findtext("link", "").strip())
        if not title or link.scheme != "https" or link.netloc != "www.gov.br" or not link.path.startswith(f"/{key}/pt-br/"):
            raise ValueError("untrusted RSS record")
        stamp = parsedate_to_datetime(item.findtext("pubDate", ""))
        if stamp.tzinfo is None:
            raise ValueError("missing timezone")
        day = stamp.astimezone(ZoneInfo("America/Sao_Paulo")).date()
        if day > today or link.geturl() in links:
            raise ValueError("future or duplicate RSS item")
        dates.append(day)
        links.add(link.geturl())
    if (today - max(dates)).days > 14:
        raise ValueError("stale feed")
    return {"records": len(dates), "latest_date": max(dates).isoformat()}


def json_rows(raw):
    payload = json.loads(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get("dados"), list):
        raise ValueError("unexpected Camara response")
    return payload["dados"]


def parse_themes(raw):
    rows = json_rows(raw)
    if not 1 <= len(rows) <= 200:
        raise ValueError("unexpected theme coverage")
    # Discover the exact official topic names and IDs before choosing a filter.
    result = []
    for row in rows:
        code, name = row["cod"], row["nome"]
        if type(code) not in (int, str) or not str(code).isdigit() or not isinstance(name, str) or not 1 <= len(name) <= 120:
            raise ValueError("invalid topic")
        result.append({"code": str(code), "name": name})
    return result


def parse_votes(raw, start, end):
    rows = json_rows(raw)
    if not 1 <= len(rows) <= 100:
        raise ValueError("unexpected vote coverage")
    seen, dates = set(), []
    for row in rows:
        identifier = row["id"]
        day = date.fromisoformat(row["data"])
        uri = urllib.parse.urlsplit(row["uri"])
        if (not isinstance(identifier, str) or not identifier or identifier in seen
                or not start <= day <= end or uri.scheme != "https"
                or uri.netloc != "dadosabertos.camara.leg.br" or uri.path != "/api/v2/votacoes/" + identifier):
            raise ValueError("invalid official vote record")
        seen.add(identifier)
        dates.append(day)
    return {"records_on_first_page": len(rows), "latest_date": max(dates).isoformat()}


def attempt(label, fetch, parse):
    try:
        report = parse(fetch())
        print(json.dumps({"source": label, "status": "OK", **report}, ensure_ascii=False))
        return True
    except urllib.error.HTTPError as exc:
        print(json.dumps({"source": label, "status": "HTTP_ERROR", "http_status": exc.code}))
    except (OSError, ValueError, TypeError, KeyError, ET.ParseError, AttributeError, OverflowError):
        print(json.dumps({"source": label, "status": "UNAVAILABLE_OR_INVALID"}))
    return False


def main():
    today = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    start = today - timedelta(days=30)
    qualified = []
    for key, url in FEEDS.items():
        qualified.append(attempt(key, lambda: get(url), lambda raw: parse_feed(raw, key, today)))
    themes = attempt("camara_themes", lambda: get(CAMARA + "referencias/proposicoes/codTema"),
                     lambda raw: {"themes": parse_themes(raw)})
    params = urllib.parse.urlencode({"dataInicio": start.isoformat(), "dataFim": today.isoformat(),
                                    "itens": 100, "ordem": "DESC", "ordenarPor": "data"})
    votes = attempt("camara_votes", lambda: get(CAMARA + "votacoes?" + params),
                    lambda raw: parse_votes(raw, start, today))
    print("Qualification only: no event classification, production writes, CAPTCHA bypass or publication.")
    return 0 if any(qualified) or (themes and votes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
