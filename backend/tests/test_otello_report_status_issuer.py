from __future__ import annotations

import asyncio
import sqlite3
import sys
from pathlib import Path

import pytest

CLOUDFLARE = Path(__file__).resolve().parents[2] / "cloudflare"
if str(CLOUDFLARE) not in sys.path:
    sys.path.insert(0, str(CLOUDFLARE))

from src.report_status import report_status_summary  # noqa: E402


@pytest.mark.parametrize("with_otello_notice", [False, True])
def test_waiting_report_status_only_uses_otello_results(with_otello_notice):
    class Repository:
        def __init__(self, database):
            self.database = database

        async def first(self, sql, params=()):
            row = self.database.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    with sqlite3.connect(":memory:") as database:
        database.row_factory = sqlite3.Row
        database.execute("PRAGMA foreign_keys=ON")
        database.executescript((CLOUDFLARE / "migrations/0001_initial_schema.sql").read_text())
        database.executescript(
            """
            INSERT INTO instruments (id,symbol,name,asset_type,currency)
            VALUES (1,'OTEC','Otello','EQUITY','NOK'),(2,'BMOB3','Bemobi','EQUITY','BRL');
            INSERT INTO sources (id,code,name,source_type)
            VALUES (1,'NEWSWEB','Oslo Børs','EXCHANGE'),(2,'CVM','CVM','REGULATOR');
            INSERT INTO source_documents (id,source_id,document_type,title,url)
            VALUES (2,2,'CVM_IPE_METADATA','Bemobi 3Q26','https://example.test/bemobi');
            INSERT INTO company_news
                (issuer_instrument_id,source_document_id,headline,published_at,category,processing_status)
            VALUES (2,2,'Bemobi 3Q26','2026-11-12','RESULTS','PARSED');
            """
        )
        if with_otello_notice:
            database.executescript(
                """
                INSERT INTO source_documents (id,source_id,document_type,title,url)
                VALUES (1,1,'REGULATORY_NEWS','Otello 1H26','https://example.test/otello');
                INSERT INTO company_news
                    (issuer_instrument_id,source_document_id,headline,published_at,category,processing_status)
                VALUES (1,1,'Otello 1H26','2026-08-21','RESULTS','REVIEW_REQUIRED');
                """
            )
        result = asyncio.run(report_status_summary(Repository(database)))

    assert result["ready"] is False
    assert result["status"] == ("REVIEW_REQUIRED" if with_otello_notice else "WAITING")
    assert result["headline"] == ("Otello 1H26" if with_otello_notice else None)
