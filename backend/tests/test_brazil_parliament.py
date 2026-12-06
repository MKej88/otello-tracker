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


def test_paced_retry_respects_server_and_stops():
    from urllib.error import HTTPError
    from refresh_brazil_parliament import PacedRequester
    times=[]
    waits=[]
    elapsed=[0.0]
    def sleep(seconds):
        waits.append(seconds)
        elapsed[0]+=seconds
    def getter(url):
        times.append(elapsed[0])
        if len(times)==2:
            raise HTTPError(url,429,"rate limited",{"Retry-After":"45"},None)
        if len(times)==4:
            raise HTTPError(url,429,"rate limited",{"Retry-After":"30"},None)
        return b'{"dados":[]}'
    fetch=PacedRequester(getter=getter,sleep=sleep,clock=lambda:elapsed[0],wall_clock=lambda:NOW)
    fetch("proposicoes")
    fetch("proposicoes/123")
    with pytest.raises(HTTPError):
        fetch("votacoes")
    assert times==[0.0,2.0,47.0,49.0]


def test_retry_after_long_delay_is_not_shortened():
    from urllib.error import HTTPError
    from refresh_brazil_parliament import PacedRequester,retry_delay
    calls=[]
    def getter(url):
        calls.append(url)
        raise HTTPError(url,429,"rate limited",{"Retry-After":"120"},None)
    fetch=PacedRequester(getter=getter,sleep=lambda _:None,clock=lambda:0.0,wall_clock=lambda:NOW)
    with pytest.raises(HTTPError):
        fetch("proposicoes")
    assert len(calls)==1
    assert retry_delay("Sun, 06 Dec 2026 12:00:45 GMT",NOW)==45
    assert retry_delay(None,NOW)==30


def test_recent_cache_gate_checks_validated_payload_and_age():
    from datetime import timedelta
    from refresh_brazil_parliament import recent_cache
    data=collect(NOW,fetch=mock)
    def query(sql,args):
        assert sql.startswith("SELECT") and args[0]==STATE_KEY
        return {"results":[{"value":json.dumps(data)}]}
    assert recent_cache(query,NOW+timedelta(hours=5,minutes=59))
    assert not recent_cache(query,NOW+timedelta(hours=6))
    data["proposals"][0]["url"]="https://invalid.example"
    assert not recent_cache(query,NOW)
    assert not recent_cache(lambda *args:{"results":[]},NOW)


def test_workflow_keeps_read_gate_and_scoped_live_check():
    workflow=(ROOT/".github/workflows/brazil-official-mirror.yml").read_text()
    job=workflow.split("  collect-parliament:",1)[1].split("  validate-treasury-yield:",1)[0]
    assert "steps.scope.outputs.needed == 'true'" in job
    assert "secrets.CLOUDFLARE_READ_TOKEN" in job
    assert job.count("steps.gate.outputs.needed == 'true'")==2
    assert 'check "$GITHUB_OUTPUT"' in job
