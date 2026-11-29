import asyncio
import json
import sqlite3
from bemobi_ir_news import BOOTSTRAP_ROWS, official_ir_news
from bemobi_ir_translation_intake import official_identity, stage_ir_translations


def test_intake_preserves_identity_and_status_and_excludes_old_or_unsafe():
    class Repo:
        def __init__(self):
            self.db = sqlite3.connect(":memory:")
            self.db.row_factory = sqlite3.Row
            self.db.executescript("""
                CREATE TABLE sources(id INTEGER PRIMARY KEY,code TEXT);
                INSERT INTO sources VALUES(1,'BEMOBI_IR'),(2,'CVM');
                CREATE TABLE runtime_state(key TEXT PRIMARY KEY,value TEXT);
                CREATE TABLE source_documents(id INTEGER PRIMARY KEY,source_id INTEGER,external_id TEXT,
                    document_type TEXT,title TEXT,published_at TEXT,url TEXT,metadata_json TEXT,
                    translation_status TEXT,extraction_status TEXT,summary_status TEXT,
                    translation_attempts INTEGER DEFAULT 0, original_language TEXT,
                    norwegian_title TEXT,norwegian_summary TEXT,translated_pdf_key TEXT);
            """)
        async def first(self,sql,args=()):
            row=self.db.execute(sql,args).fetchone()
            return dict(row) if row else None
        async def all(self,sql,args=()):
            return [dict(row) for row in self.db.execute(sql,args)]
        async def run(self,sql,args=()):
            self.db.execute(sql,args)
    repo=Repo()
    doc=dict(BOOTSTRAP_ROWS[0])
    unsafe=dict(doc,id="evil",url="https://evil.test/"+doc["url"])
    old=dict(doc,id="old",date="2023-10-14")
    snapshot={"checked_date":"2026-11-29","rows":[doc,unsafe,old]}
    repo.db.execute("INSERT INTO runtime_state VALUES(?,?)",("bemobi_official_news_v1",json.dumps(snapshot)))
    assert official_identity(unsafe) is None
    assert asyncio.run(stage_ir_translations(repo,target_date="2026-11-29"))["ir_staged"] == 1
    assert asyncio.run(stage_ir_translations(repo,target_date="2026-11-29"))["ir_staged"] == 0
    repo.db.execute("UPDATE source_documents SET translation_status='READY',summary_status='READY',norwegian_title='Norsk',norwegian_summary='Sammendrag',translated_pdf_key=?,translation_attempts=1",("translated/bemobi/"+"a"*64+"/bemobi-norsk.pdf",))
    assert asyncio.run(stage_ir_translations(repo,target_date="2026-11-29"))["ir_staged"] == 0
    items,_=asyncio.run(official_ir_news(repo,target_date="2026-11-29"))
    item=next(x for x in items if x["id"]=="bemobi-ir-"+doc["id"])
    assert item["headline"]=="Norsk" and item["translated_pdf_url"]=="/api/bemobi-ir-translations/1.pdf"
    assert repo.db.execute("SELECT translation_attempts FROM source_documents").fetchone()[0]==1
