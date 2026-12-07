"""Bounded discovery of public broker research; never imports numeric estimates."""
from __future__ import annotations

import json
import re
from datetime import date
from urllib.parse import urljoin, urlsplit, urlunsplit

from bemobi_web_refresh import MAX_HTML_BYTES, _decode_html, _fetch_bytes, _html_parser

PREFIX = "bemobi_research_discovery:"
SOURCES = (
    ("XP", "https://conteudos.xpi.com.br/acoes/bmob3/relatorios/", "conteudos.xpi.com.br", "/acoes/relatorios/", "official", (
        "https://conteudos.xpi.com.br/acoes/relatorios/bemobi-bmob3-crescimento-organico-se-mantem-com-margens-acima-das-expectativas/",
    )),
    ("BTG Pactual", "https://content.btgpactual.com/research/ativo/BMOB3", "content.btgpactual.com", "/research/home/relatorio/", "official", ()),
    ("Safra", "https://oespecialista.safra.com.br/?s=Bemobi", "oespecialista.safra.com.br", "/", "official", (
        "https://oespecialista.safra.com.br/analise/bemobi-crescimento-2027-investimentos-paytime/",
    )),
    ("Itaú BBA", "https://www.itau.com.br/investimentos/analises/", "www.itau.com.br", "/investimentos/analises/", "official", ()),
    ("Citi", "https://www.moneytimes.com.br/?s=Bemobi", "www.moneytimes.com.br", "/", "secondary", (
        "https://www.moneytimes.com.br/a-acao-de-tecnologia-que-pode-subir-32-e-ainda-remunerar-o-investidor-segundo-o-citi-jcav/",
    )),
)
COMPANY = re.compile(r"\b(?:bemobi|bmob3)\b", re.I)
CITI = re.compile(r"\bciti\b", re.I)
MAX_ARTICLES = 4
MAX_STORED = 12


def _candidate(url, host, prefix):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != host or not parsed.path.startswith(prefix):
        return None
    if parsed.path.rstrip("/") == prefix.rstrip("/"):
        return None
    return urlunsplit(("https", host, parsed.path, "", ""))


def discover_links(html, index, host, prefix, broker):
    links = []
    for href, label in _html_parser(html).links:
        if not COMPANY.search(f"{href} {label}"):
            continue
        if broker == "Citi" and not CITI.search(f"{href} {label}"):
            continue
        url = _candidate(urljoin(index, href), host, prefix)
        if url and url not in links:
            links.append(url)
    return links[:MAX_ARTICLES]


def parse_article(html, url, broker, kind, target_date):
    meta = _html_parser(html).meta
    title = meta.get("og:title") or meta.get("twitter:title")
    published = meta.get("article:published_time") or meta.get("datePublished".lower())
    if not title or not published or not COMPANY.search(title + " " + url):
        # Citi coverage often has a generic headline, but its article URL is
        # also generic. Require Bemobi in the article description or body.
        if broker != "Citi" or not title or not published or not COMPANY.search(html):
            return None
    if broker == "Citi" and not CITI.search(title + " " + url):
        return None
    try:
        published_date = date.fromisoformat(published[:10]).isoformat()
    except (ValueError, TypeError):
        return None
    if published_date > target_date:
        return None
    return {"broker": broker, "title": title[:240], "published_date": published_date,
            "source_url": url, "source_kind": kind, "status": "REVIEW_REQUIRED"}


async def sync_research_discovery(repository, *, target_date, fetcher=None):
    """Rotate one catalogue per night; preserve prior discoveries on failure."""
    broker, index, host, prefix, kind, seeds = SOURCES[date.fromisoformat(target_date).toordinal() % len(SOURCES)]
    key = PREFIX + broker
    previous = await repository.first("SELECT value FROM runtime_state WHERE key=? LIMIT 1", (key,))
    old = json.loads(previous["value"]) if previous else {}
    # Same-day replays do not repeat successful network reads.
    if old.get("checked_date") == target_date and old.get("status") == "ok":
        return {"status": "ok", "broker": broker, "rows_written": 0, "reason": "already_checked"}
    if str(old.get("checked_date") or "") > target_date:
        return {"status": "skipped", "broker": broker, "rows_written": 0, "reason": "older_replay"}

    async def fetch_html(url):
        async def bounded_fetch(address, **kwargs):
            if fetcher is None:
                from workers import fetch
                response = await fetch(address, redirect="error", **kwargs)
            else:
                response = await fetcher(address, **kwargs)
            final_url = getattr(response, "url", None)
            if final_url and urlsplit(str(final_url)).netloc != host:
                raise ValueError("Unexpected research redirect")
            return response
        raw = await _fetch_bytes(url, label=broker + " research", max_bytes=MAX_HTML_BYTES, fetcher=bounded_fetch)
        return _decode_html(raw)

    errors = []
    links = []
    try:
        links = discover_links(await fetch_html(index), index, host, prefix, broker)
    except Exception as exc:
        errors.append("Catalogue: " + str(exc)[:220])
    if not links:
        errors.append("Ingen relevante artikkellenker i katalogens HTML; dekning ikke bekreftet.")
    existing = {item["source_url"]: item for item in old.get("items", [])}
    discovered = 0
    for url in list(dict.fromkeys([*links, *seeds]))[:MAX_ARTICLES]:
        if url in existing:
            continue
        try:
            item = parse_article(await fetch_html(url), url, broker, kind, target_date)
            if item:
                existing[url] = item
                discovered += 1
            else:
                errors.append("Manglende eksplisitt dato eller Bemobi-identitet: " + url[:180])
        except Exception as exc:
            errors.append(str(exc)[:220])
    items = sorted(existing.values(), key=lambda item: (item["published_date"], item["source_url"]), reverse=True)[:MAX_STORED]
    status = "degraded" if errors else "ok"
    payload = {"broker": broker, "checked_date": target_date, "status": status, "errors": errors[:5], "items": items}
    await repository.run(
        """INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at
        WHERE runtime_state.updated_at <= excluded.updated_at""",
        (key, json.dumps(payload, ensure_ascii=False, sort_keys=True), target_date + "T00:00:00Z"),
    )
    return {"status": status, "broker": broker, "rows_written": 1, "new_articles": discovered, "errors": errors[:5]}
