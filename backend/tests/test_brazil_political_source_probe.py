import json
import sys
from datetime import date
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from probe_brazil_political_sources import parse_feed, parse_themes, parse_votes

DAY = date(2026, 12, 6)
RSS = b"""<rss><channel><item><title>Example</title>
<link>https://www.gov.br/fazenda/pt-br/assuntos/noticias/example</link>
<pubDate>Fri, 04 Dec 2026 12:00:00 -0300</pubDate></item></channel></rss>"""

def test_feed_requires_verified_origin():
    assert parse_feed(RSS, "fazenda", DAY)["latest_date"] == "2026-12-04"
    with pytest.raises(ValueError):
        parse_feed(RSS.replace(b"www.gov.br", b"other.example"), "fazenda", DAY)
    with pytest.raises(ValueError):
        parse_feed(b"<!DOCTYPE rss>" + RSS, "fazenda", DAY)
    with pytest.raises(ValueError):
        parse_feed(RSS, "planalto", DAY)

def test_official_api_metadata():
    raw = json.dumps({"dados":[{"cod":40,"nome":"Economia"}]})
    assert parse_themes(raw)[0]["code"] == "40"
    raw = json.dumps({"dados":[{"id":"123-1","data":"2026-12-04",
                                "uri":"https://dadosabertos.camara.leg.br/api/v2/votacoes/123-1"}]})
    assert parse_votes(raw,date(2026,11,6),DAY)["records_on_first_page"] == 1
    with pytest.raises(ValueError):
        parse_votes(raw.replace("2026-12-04","2026-12-07"),date(2026,11,6),DAY)
