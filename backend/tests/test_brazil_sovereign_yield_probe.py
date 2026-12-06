import sys
from pathlib import Path
from datetime import date
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"tools"))
from probe_brazil_sovereign_yield import parse

HEADER="Tipo Título;Data Vencimento;Data Base;Taxa Compra Manhã;Taxa Venda Manhã\n"
DAY=date(2026,12,6)
def row(family,maturity,day="04/12/2026",buy="13,01",sell="13,10"):
    return f"{family};{maturity};{day};{buy};{sell}\n"
def test_same_family_only_and_no_extrapolation():
    raw=HEADER+row("Tesouro Prefixado","01/01/2035")+row("Tesouro Prefixado com Juros Semestrais","01/01/2038")
    report=parse(raw.encode(),DAY)
    assert all(v["bracket_10y_days"]==0 for v in report["families"].values())
    raw+=row("Tesouro Prefixado","01/01/2038")
    assert parse(raw.encode(),DAY)["families"]["tesouro prefixado"]["bracket_10y_days"]==1
def test_invalid_schema_and_future():
    with pytest.raises(ValueError):
        parse(b"not csv",DAY)
    with pytest.raises(ValueError):
        parse((HEADER+row("Tesouro Prefixado","01/01/2038","07/12/2026")).encode(),DAY)
def test_conflicting_duplicate():
    raw=HEADER+row("Tesouro Prefixado","01/01/2035")+row("Tesouro Prefixado","01/01/2035",buy="14,00")
    with pytest.raises(ValueError):
        parse(raw.encode(),DAY)
