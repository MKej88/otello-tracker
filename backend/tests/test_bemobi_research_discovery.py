from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "cloudflare" / "src"))
import bemobi_research_discovery as research  # noqa: E402


def article(title="Bemobi BMOB3: revisão do modelo", day="2026-12-01"):
    return f'<meta property="og:title" content="{title}"><meta property="article:published_time" content="{day}T12:00:00Z">'


def test_links_are_bounded_and_same_host():
    index = "https://conteudos.xpi.com.br/acoes/bmob3/relatorios/"
    html = """
    <a href="/acoes/relatorios/bemobi-novo/?tracking=1">Bemobi</a>
    <a href="/acoes/relatorios/bemobi-novo/#a">BMOB3</a>
    <a href="https://evil.test/acoes/relatorios/bemobi/">BMOB3</a>
    <a href="/outro/bemobi/">Bemobi</a>
    <a href="/acoes/relatorios/peer/">Peer</a>
    """
    assert research.discover_links(html, index, "conteudos.xpi.com.br", "/acoes/relatorios/", "XP") == [
        "https://conteudos.xpi.com.br/acoes/relatorios/bemobi-novo/"
    ]


def test_article_must_have_explicit_date_and_company():
    url = "https://example.test/research"
    assert research.parse_article(article(), url, "XP", "official", "2026-12-07")["status"] == "REVIEW_REQUIRED"
    assert research.parse_article(article(day="2026-12-08"), url, "XP", "official", "2026-12-07") is None
    assert research.parse_article(article(day="2026-02-30"), url, "XP", "official", "2026-12-07") is None
    assert research.parse_article(article(title="Unrelated company"), url, "XP", "official", "2026-12-07") is None
    assert research.parse_article('<meta property="og:title" content="Bemobi">', url, "XP", "official", "2026-12-07") is None
    citi = article(title="Citi software research") + "<p>Bemobi BMOB3</p>"
    assert research.parse_article(citi, url, "Citi", "secondary", "2026-12-07")["source_kind"] == "secondary"


def test_rotation_preserves_last_good_and_skips_same_day(monkeypatch):
    index = "https://example.test/catalogue"
    url = "https://example.test/research/bemobi"
    monkeypatch.setattr(research, "SOURCES", (("XP", index, "example.test", "/research/", "official", ()),))
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE runtime_state(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    class Repo:
        async def first(self, sql, params=()):
            row = conn.execute(sql, params).fetchone()
            return dict(row) if row else None
        async def run(self, sql, params=()):
            conn.execute(sql, params)
    class Response:
        status = 200
        ok = True
        def __init__(self, html):
            self.raw = html.encode()
        async def arrayBuffer(self):
            return self.raw
    calls = []
    async def fetcher(address, **kwargs):
        calls.append(address)
        if address == index:
            return Response(f'<a href="{url}">Bemobi</a>')
        assert address == url
        return Response(article())
    repo = Repo()
    result = asyncio.run(research.sync_research_discovery(repo, target_date="2026-12-07", fetcher=fetcher))
    assert result["new_articles"] == 1
    assert result["status"] == "ok"
    assert calls == [index, url]
    result = asyncio.run(research.sync_research_discovery(repo, target_date="2026-12-07", fetcher=fetcher))
    assert result["reason"] == "already_checked"
    assert calls == [index, url]

    async def broken(address, **kwargs):
        raise RuntimeError("catalogue unavailable")
    result = asyncio.run(research.sync_research_discovery(repo, target_date="2026-12-08", fetcher=broken))
    assert result["status"] == "degraded"
    saved = json.loads(conn.execute("SELECT value FROM runtime_state").fetchone()[0])
    assert saved["items"][0]["source_url"] == url
    assert saved["checked_date"] == "2026-12-08"
    assert asyncio.run(research.sync_research_discovery(repo, target_date="2026-12-07", fetcher=fetcher))["reason"] == "older_replay"


def test_all_five_sources_rotate_once_in_five_nights():
    start = date(2026, 12, 7)
    assert len({research.SOURCES[(start + timedelta(days=i)).toordinal() % len(research.SOURCES)][0] for i in range(5)}) == 5
