import asyncio
import json
import sys
from pathlib import Path
from datetime import UTC, datetime
import pytest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/"cloudflare"/"src"),str(ROOT/"tools")]
from brazil_parliament import BASE,THEMES,STATE_KEY,validate,parliament_summary
from refresh_brazil_parliament import collect,publish

NOW=datetime(2026,12,6,12,tzinfo=UTC)

def mock(path,params=None):
    prop={"id":123,"uri":BASE+"proposicoes/123","siglaTipo":"PL","numero":12,"ano":2026}
    if path=="proposicoes":
        assert params["itens"]==3 and params["codTema"] in THEMES
        return {"dados":[prop]}
    if path=="proposicoes/123":
        return {"dados":{**prop,"dataApresentacao":"2026-11-07T12:00:00","ementa":"Texto oficial",
                         "statusProposicao":{"dataHora":"2026-12-04T14:00:00","descricaoTramitacao":"Parecer"}}}
    assert path=="votacoes" and params["idProposicao"]=="123"
    return {"dados":[{"id":"123-1","uri":BASE+"votacoes/123-1","data":"2026-12-04","descricao":"Votação do parecer"}]}

def test_sample_deduplicates_and_retains_actual_event():
    payload=collect(NOW,fetch=mock)
    assert len(payload["proposals"])==1 and payload["proposals"][0]["themes"]==list(THEMES)
    assert payload["proposals"][0]["kind"]=="procedure"
    assert payload["votes"][0]["id"]=="123-1"
    class Repo:
        async def first(self,sql,args):
            assert args[0]==STATE_KEY
            return {"value":json.dumps(payload)}
    assert asyncio.run(parliament_summary(Repo(),now=NOW))["ready"]
    def query(sql,args):
        assert args[0]==STATE_KEY
        return {"meta":{"changes":1}}
    publish(query,payload,NOW)

def test_untrusted_link_rejected():
    payload=collect(NOW,fetch=mock)
    payload["votes"][0]["url"]="https://other.example/"
    with pytest.raises(ValueError):
        validate(payload,NOW)

def test_empty_sample_and_source_failure():
    payload=collect(NOW,fetch=lambda *args:{"dados":[]})
    assert payload["proposals"]==[] and payload["votes"]==[]
    def fail(*args):
        raise RuntimeError("unavailable")
    with pytest.raises(RuntimeError):
        collect(NOW,fetch=fail)
