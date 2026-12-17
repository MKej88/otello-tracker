from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
import zipfile
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, urljoin, urlparse

from bemobi_cvm_rad import discover_live_releases, filing_identity
from bemobi_cvm_mirror import discover_mirrored_releases, read_mirrored_pdf
from bemobi_ir_news import COMPANY_ID as BEMOBI_IR_COMPANY_ID, STATE_KEY as BEMOBI_IR_STATE_KEY
from bemobi_verified_mirror import PINNED_Q3_DOCUMENTS, Q3_RELEASE_URL, read_verified_q3_document

try:
    from .bounded_response import read_response_bytes
    from .r2_archive import archive_bytes
except ImportError:
    from bounded_response import read_response_bytes
    from r2_archive import archive_bytes

BEMOBI_OWNERSHIP_URL = "https://ri.bemobi.com.br/governanca/composicao-acionaria/"
BEMOBI_ANALYST_URL = "https://ri.bemobi.com.br/nossas-acoes/cobertura-de-analistas-2/"
BEMOBI_CALENDAR_URL = "https://ri.bemobi.com.br/nossas-acoes/calendario-de-eventos/"
MARKETSCREENER_FINANCES_URL = (
    "https://www.marketscreener.com/quote/stock/"
    "BEMOBI-MOBILE-TECH-S-A-119084218/finances/"
)
XP_BMOB3_REPORTS_URL = "https://conteudos.xpi.com.br/acoes/bmob3/relatorios/"

# CVM RAD/ENET is an independent official source for Bemobi's earnings release.
# This 3Q26 filing is linked from BMOB3's public CVM disclosures (12 Nov 2026).
# Never substitute this document for another quarter, presentations or notices.
CVM_3Q26_RELEASE_URL = (
    "https://www.rad.cvm.gov.br/ENETCONSULTA/frmDownloadDocumento.aspx"
    "?CodigoInstituicao=1&Tela=99&descTipo=IPE"
    "&numProtocolo=1588745&numSequencia=1113451&numVersao=1"
)


def _official_cvm_q3_release_fallback(candidate: dict[str, Any]) -> str | None:
    """Use only the exact source-verified 12 Nov 2026 Q3 release.

    Both MZiQ and CVM list this release. The CVM original has a different
    query string/order from its independently verified ENETCONSULTA copy.
    Match its unique CVM filing numbers, not just a results category.
    """
    title = unicodedata.normalize(
        "NFKD", str(candidate.get("title") or "")
    ).encode("ascii", "ignore").decode()
    date_value = str(candidate.get("published_at") or "")[:10]
    if (
        not re.search(
            r"\b(?:earnings release|release(?: de resultados)?|relatorio de resultados)\b",
            title, re.IGNORECASE,
        )
        or re.search(r"\b(?:presentation|apresentacao|slides)\b", title, re.IGNORECASE)
        or not re.search(r"\b(?:3Q26|3T26)\b", title, re.IGNORECASE)
        or date_value != "2026-11-12"
    ):
        return None

    original_url = str(candidate.get("url") or "")
    parsed = urlparse(original_url)
    if parsed.scheme != "https":
        return None
    source = str(candidate.get("source_code") or "")
    if source == "BEMOBI_IR":
        if (
            parsed.hostname in {"api.mziq.com", "filemanager-cdn.mziq.com"}
            and BEMOBI_IR_COMPANY_ID in parsed.path
        ):
            return CVM_3Q26_RELEASE_URL
        return None
    if source == "CVM":
        if parsed.hostname != "www.rad.cvm.gov.br" or parsed.path not in {
            "/ENET/frmDownloadDocumento.aspx",
            "/ENETCONSULTA/frmDownloadDocumento.aspx",
        }:
            return None
        query = parse_qs(parsed.query, keep_blank_values=True)
        expected = {
            "CodigoInstituicao": "1",
            "descTipo": "IPE",
            "numProtocolo": "1588745",
            "numSequencia": "1113451",
            "numVersao": "1",
        }
        if all(query.get(key) == [value] for key, value in expected.items()):
            return CVM_3Q26_RELEASE_URL
    return None


def _is_official_earnings_release_candidate(candidate: dict[str, Any]) -> bool:
    """CVM's RESULTS category also includes slide presentations, not earnings."""
    title = unicodedata.normalize(
        "NFKD", str(candidate.get("title") or "")
    ).encode("ascii", "ignore").decode().lower()
    return not re.search(r"\b(?:apresentacao|presentation|slides)\b", title)


MAX_HTML_BYTES = 3 * 1024 * 1024
# Verified CVM 3Q26 release is 18,291,776 bytes (sha256 c65b40a6...);
# align network cap with existing validated decompressed PDF limit.
MAX_RESULT_BYTES = 24 * 1024 * 1024
MAX_RESULT_UNCOMPRESSED_BYTES = 24 * 1024 * 1024
MAX_RESULT_PAGES = 120
MAX_RESULT_TEXT_CHARS = 2_000_000
OWNERSHIP_PCT_TOLERANCE = 0.0005
RESULT_ALLOWED_HOST_SUFFIXES = (
    "cvm.gov.br",
    "bemobi.com.br",
    "mziq.com",
    "mzweb.com.br",
)
USER_AGENT = "otello-tracker/1.0 private-investor-dashboard"


class _HTMLFactsParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self.links: list[tuple[str, str]] = []
        self.meta: dict[str, str] = {}
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._anchor_href: str | None = None
        self._anchor_text: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:
        attrs_map = {str(k).lower(): str(v) for k, v in attrs if v is not None}
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []
        elif tag == "a":
            self._anchor_href = attrs_map.get("href")
            self._anchor_text = []
        elif tag == "meta":
            key = attrs_map.get("property") or attrs_map.get("name")
            value = attrs_map.get("content")
            if key and value:
                self.meta[key.lower()] = value

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)
        if self._anchor_text is not None:
            self._anchor_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(_clean(" ".join(self._cell)))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(self._row):
                self.rows.append(self._row)
            self._row = None
            self._cell = None
        elif tag == "a" and self._anchor_text is not None:
            if self._anchor_href:
                self.links.append((self._anchor_href, _clean(" ".join(self._anchor_text))))
            self._anchor_href = None
            self._anchor_text = None


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def _decode_html(payload: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("Kunne ikke dekode HTML-kilde")


def _html_parser(html: str) -> _HTMLFactsParser:
    parser = _HTMLFactsParser()
    parser.feed(html)
    parser.close()
    return parser


def _number(value: str, *, million_scale: bool = False) -> float:
    raw = _clean(value).upper().replace("R$", "").replace("%", "").replace(" ", "")
    negative = raw.startswith("(") and raw.endswith(")")
    raw = raw.strip("()")
    suffix = raw[-1:] if raw[-1:] in {"K", "M", "B"} else ""
    if suffix:
        raw = raw[:-1]
    raw = re.sub(r"[^0-9,.-]", "", raw)
    if not raw or raw in {"-", ".", ","}:
        raise ValueError(f"Ugyldig tall: {value!r}")

    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        left, right = raw.rsplit(",", 1)
        raw = left.replace(",", "") + ("." + right if len(right) <= 2 else right)
    elif raw.count(".") > 1:
        raw = raw.replace(".", "")
    elif "." in raw:
        left, right = raw.rsplit(".", 1)
        if len(right) == 3 and len(left) >= 1:
            raw = left + right

    result = float(raw)
    if negative:
        result = -result
    if suffix == "B" and million_scale:
        result *= 1000
    elif suffix == "K" and million_scale:
        result /= 1000
    return result


def _percentage(value: str) -> float:
    raw = _clean(value).replace("%", "").replace(" ", "")
    raw = re.sub(r"[^0-9,.-]", "", raw)
    if not raw or raw in {"-", ".", ","}:
        raise ValueError(f"Ugyldig prosent: {value!r}")
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        raw = raw.replace(",", ".")
    return float(raw)


def _integer(value: str) -> int:
    digits = re.sub(r"\D", "", value)
    if not digits:
        raise ValueError(f"Ugyldig heltall: {value!r}")
    return int(digits)


def _parse_ir_date(value: str) -> str | None:
    raw = _clean(value).lower().replace(".", "")
    month_names = {
        "jan": 1, "fev": 2, "feb": 2, "mar": 3, "abr": 4, "apr": 4,
        "mai": 5, "may": 5, "jun": 6, "jul": 7, "ago": 8, "aug": 8,
        "set": 9, "sep": 9, "out": 10, "oct": 10, "nov": 11, "dez": 12, "dec": 12,
    }
    match = re.search(r"(\d{1,2})[-/ ]([a-z]{3})[-/ ](\d{2,4})", raw)
    if match:
        day = int(match.group(1))
        month = month_names.get(match.group(2))
        year = int(match.group(3))
        if year < 100:
            year += 2000
        if month:
            return date(year, month, day).isoformat()
    match = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", raw)
    if match:
        return date(int(match.group(3)), int(match.group(2)), int(match.group(1))).isoformat()
    return None


def _rating(value: str) -> str:
    norm = _clean(value).lower()
    if any(token in norm for token in ("compra", "buy", "outperform", "overweight")):
        return "BUY"
    if any(token in norm for token in ("manuten", "neutro", "neutral", "hold", "equal-weight")):
        return "HOLD"
    if any(token in norm for token in ("venda", "sell", "underperform", "underweight")):
        return "SELL"
    return "OTHER"


def parse_ownership_html(html: str, *, checked_date: str) -> dict[str, Any]:
    rows = _html_parser(html).rows
    otello = next((row for row in rows if row and "otello technology" in row[0].lower()), None)
    total = next((row for row in rows if row and row[0].strip().lower() in {"total", "total geral"}), None)
    if otello is None or total is None or len(otello) < 3 or len(total) < 2:
        raise ValueError("Bemobi IR eiertabell har ukjent struktur")
    shares = _integer(otello[1])
    ownership_pct = _percentage(otello[2])
    total_shares = _integer(total[1])
    implied = shares / total_shares * 100
    if not (10_000_000 <= shares <= total_shares <= 250_000_000):
        raise ValueError("Bemobi IR eiertall er utenfor forventet område")
    if abs(implied - ownership_pct) > 0.15:
        raise ValueError("Bemobi IR eierandel stemmer ikke med aksjetall")
    return {
        "shares": shares,
        "ownership_pct": round(ownership_pct, 6),
        "bemobi_total_shares": total_shares,
        "checked_date": checked_date,
        "quality": "OFFICIAL_IR_AUTO",
    }


def parse_analyst_coverage_html(html: str) -> list[dict[str, Any]]:
    rows = _html_parser(html).rows
    result: list[dict[str, Any]] = []
    for row in rows:
        if len(row) < 5 or "institui" in row[0].lower() or "institution" in row[0].lower():
            continue
        target_cell = row[-1]
        if "R$" not in target_cell and not re.search(r"\d+[,.]\d+", target_cell):
            continue
        last_update = _parse_ir_date(row[-2])
        if last_update is None:
            continue
        target = _number(target_cell)
        if not (1 <= target <= 200):
            continue
        analyst = {
            "institution": _clean(row[0]),
            "analyst": _clean(row[1]),
            "rating": _rating(row[-3]),
            "target_price_brl": round(target, 4),
            "last_update": last_update,
        }
        if analyst["institution"] and analyst["rating"] != "OTHER":
            result.append(analyst)
    if len(result) < 2:
        raise ValueError("Bemobi IR analytikertabell ga for få gyldige rader")
    institutions = [item["institution"] for item in result]
    if len(set(institutions)) != len(institutions):
        raise ValueError("Bemobi IR analytikertabell inneholder duplikater")
    return result


def _metric_key(label: str) -> str | None:
    norm = re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()
    aliases = {
        "revenue_mbrl": ("net sales", "sales", "revenue", "turnover"),
        "ebitda_mbrl": ("ebitda",),
        "ebit_mbrl": ("ebit", "operating profit"),
        "net_income_mbrl": ("net income", "net profit"),
        "eps_brl": ("eps", "earnings per share"),
        "net_debt_mbrl": ("net debt", "net cash"),
    }
    for key, names in aliases.items():
        if any(norm == name or norm.startswith(name + " ") for name in names):
            return key
    return None


def parse_marketscreener_finances_html(html: str) -> list[dict[str, Any]]:
    rows = _html_parser(html).rows
    year_positions: dict[int, int] = {}
    for row in rows:
        positions = {
            int(cell): idx
            for idx, cell in enumerate(row)
            if re.fullmatch(r"20\d{2}", _clean(cell)) and 2025 <= int(cell) <= 2030
        }
        if 2026 in positions and 2027 in positions and len(positions) >= 2:
            year_positions = positions
            break
    if not year_positions:
        raise ValueError("MarketScreener årskolonner ikke funnet")

    metrics: dict[str, dict[int, float]] = {}
    for row in rows:
        if not row:
            continue
        key = _metric_key(row[0])
        if key is None:
            continue
        values: dict[int, float] = {}
        for year, idx in year_positions.items():
            if idx >= len(row):
                continue
            try:
                values[year] = _number(row[idx], million_scale=key != "eps_brl")
            except ValueError:
                pass
        if values:
            metrics.setdefault(key, {}).update(values)

    required = {"revenue_mbrl", "ebitda_mbrl", "ebit_mbrl", "net_income_mbrl", "eps_brl", "net_debt_mbrl"}
    years: list[dict[str, Any]] = []
    for year in (2026, 2027):
        if not all(year in metrics.get(key, {}) for key in required):
            raise ValueError(f"MarketScreener mangler komplett konsensus for {year}")
        payload = {"year": year, **{key: metrics[key][year] for key in required}}
        if not (0 < payload["revenue_mbrl"] < 10_000 and 0 < payload["ebitda_mbrl"] < payload["revenue_mbrl"]):
            raise ValueError(f"MarketScreener {year} har ulogiske estimater")
        if not (-5_000 < payload["net_debt_mbrl"] < 5_000 and 0 < payload["eps_brl"] < 100):
            raise ValueError(f"MarketScreener {year} har estimater utenfor kontrollgrenser")
        years.append(payload)
    return years


def _period_from_text(text: str) -> str | None:
    match = re.search(r"\b([1-4])\s*[TQ]\s*([2-9]\d)\b", text, re.IGNORECASE)
    if not match:
        return None
    return f"{match.group(1)}Q{match.group(2)}"


def _period_end(period: str) -> str:
    quarter = int(period[0])
    year = 2000 + int(period[-2:])
    return {1: date(year, 3, 31), 2: date(year, 6, 30), 3: date(year, 9, 30), 4: date(year, 12, 31)}[quarter].isoformat()


def _next_period(period: str) -> str:
    quarter = int(period[0])
    year = 2000 + int(period[-2:])
    if quarter == 4:
        quarter, year = 1, year + 1
    else:
        quarter += 1
    return f"{quarter}Q{str(year)[-2:]}"


def _extract_metric(text: str, labels: tuple[str, ...], *, percent: bool = False) -> float | None:
    for label in labels:
        match = re.search(label + r".{0,100}?(-?\d{1,4}(?:[\.,]\d{1,2})?)\s*(%?)", text, re.IGNORECASE | re.DOTALL)
        if match:
            try:
                value = _number(match.group(1))
            except ValueError:
                continue
            if percent and match.group(2) != "%":
                continue
            return value
    return None


def _extract_result_amount(text: str, labels: tuple[str, ...]) -> float | None:
    """Prefer reported R$/BRL amounts over growth percentages in narrative PDFs.

    Example: 'Net Revenue grew 31% YoY to R$245.3 million' must yield 245.3,
    not 31. Keep the original numeric-table parser as a fallback.
    """
    for label in labels:
        for match in re.finditer(label, text, re.IGNORECASE):
            segment = text[match.end():match.end() + 125]
            monetary = re.search(
                r"(?:R\$|BRL)\s*([0-9]{1,4}(?:[.,][0-9]{1,2})?)\b",
                segment,
                re.IGNORECASE,
            )
            if monetary:
                try:
                    return _number(monetary.group(1))
                except ValueError:
                    continue
    return _extract_metric(text, labels)


def _extract_yoy_percentage(text: str, labels: tuple[str, ...]) -> float | None:
    number = r"-?\d{1,4}(?:[\.,]\d{1,2})?"
    for label in labels:
        match = re.search(
            label + rf".{{0,45}}?{number}.{{0,30}}?{number}.{{0,30}}?({number})\s*%",
            text,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            try:
                value = _percentage(match.group(1))
            except ValueError:
                continue
            if -500 <= value <= 1000:
                return value
    return None


def _extract_percentage_after_label(text: str, labels: tuple[str, ...]) -> float | None:
    for label in labels:
        match = re.search(
            label + r".{0,100}?(-?\d{1,4}(?:[\.,]\d{1,2})?)\s*%",
            text,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            try:
                value = _percentage(match.group(1))
            except ValueError:
                continue
            if -500 <= value <= 1000:
                return value
    return None


def _extract_reported_cash_mbrl(text: str, *, period: str) -> float | None:
    """Extract only issuer-reported quarter-end cash, never an adjacent year.

    Avoid generic metric extraction: in "cash position ... 2025" it silently
    interprets a year as R$ millions (a live 3Q26 failure). Prefer an explicit
    monetary amount connected to cash and the current reporting period.
    """
    labels = (
        r"cash (?:position|balance|and equivalents)",
        r"(?:ending|closing) cash",
        r"posi[cç][aã]o de caixa",
        r"saldo de caixa",
        r"caixa e equivalentes",
    )
    amount = r"R\$\s*(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:million|millions|milh[oõ]es|milh[aã]o|mi\b)"
    period_pattern = re.escape(period).replace("Q", "[QT]")
    for label in labels:
        for found in re.finditer(label, text, re.IGNORECASE):
            # A report may also compare previous quarters; the amount must
            # explicitly be connected to the current quarter when possible.
            nearby = text[found.start():found.start() + 270]
            for money in re.finditer(amount, nearby, re.IGNORECASE):
                snippet = nearby[money.start():money.end() + 90]
                before = nearby[:money.start()]
                if (re.search(period_pattern, snippet, re.IGNORECASE)
                    or re.search(r"\b(?:ending|closing|end-of-period|end of quarter)\b", before, re.IGNORECASE)
                    or re.search(r"\b(?:totaled|totalizou|encerrou|fechou)\b", before, re.IGNORECASE)):
                    try:
                        value = _number(money.group(1))
                    except ValueError:
                        continue
                    if 10 <= value <= 1500:
                        return value

    # Older Brazilian releases sometimes have compact tabular rows such as
    # "Posição de Caixa 328,0" with an R$ millions header elsewhere. Accept
    # only a one-/two-decimal value immediately following the cash label.
    for label in labels:
        for found in re.finditer(label, text, re.IGNORECASE):
            following = text[found.end():found.end() + 35]
            row = re.match(r"\s*:?\s*(?:R\$\s*)?(\d{2,3}[.,]\d{1,2})\b", following)
            if row:
                try:
                    value = _number(row.group(1))
                except ValueError:
                    continue
                if 10 <= value <= 1500:
                    return value
    return None


def _valuation_anchor_from_result(
    result: dict[str, Any],
    *,
    source_name: str,
    source_url: str,
) -> dict[str, Any] | None:
    ttm_ebit = result.get("ttm_ebit_mbrl")
    net_debt = result.get("net_debt_mbrl")
    if ttm_ebit is None or net_debt is None:
        return None
    return {
        "period": result["period"],
        "ttm_ebit_mbrl": float(ttm_ebit),
        "net_debt_mbrl": float(net_debt),
        "cash_position_mbrl": result.get("cash_mbrl"),
        "quality": "OFFICIAL_RESULT_AUTO",
        "source": source_name,
        "source_url": source_url,
    }


def _extract_organic_fx_pair(text: str) -> dict[str, Any] | None:
    """Only an explicit same-scope organic revenue YoY/FXN pair is admissible.

    Restrict to the report highlights, require both percentages in the same
    phrase, and reject conflicting matches. Never infer from total growth,
    payments, EBITDA, or non-comparable prior-year figures.
    """
    highlights = re.search(r"(?:DESTAQUES DO TRIMESTRE|QUARTER HIGHLIGHTS|HIGHLIGHTS OF THE QUARTER)", text, re.I)
    if highlights is None:
        return None
    section = text[highlights.end():highlights.end()+3500]
    boundary = re.search(r"Principais Indicadores Financeiros|Key Financial Indicators|Main Financial Indicators", section, re.I)
    if boundary:
        section = section[:boundary.start()]
    patterns = (
        r"Organicamente\s*(?:\((?P<scope>excluindo [^()]{1,60})\))?\s*,?\s*a receita l[ií]quida\s+(?:cresceu|caiu|recuou)\s+(?P<reported>[+-]?\d{1,3}(?:[.,]\d+)?)\s*%\s*a/a\s*\(\s*(?P<adjusted>[+-]?\d{1,3}(?:[.,]\d+)?)\s*%\s*a/a\s*FXN\s*\)",
        r"Organically\s*(?:\((?P<scope>excluding [^()]{1,60})\))?\s*,?\s*(?:the\s+)?net revenue\s+(?:grew|increased|declined|decreased)\s+(?P<reported>[+-]?\d{1,3}(?:[.,]\d+)?)\s*%\s*(?:y/y|YoY)\s*\(\s*(?P<adjusted>[+-]?\d{1,3}(?:[.,]\d+)?)\s*%\s*(?:y/y|YoY)\s*FXN\s*\)",
    )
    pairs = set()
    for pattern in patterns:
        for match in re.finditer(pattern, section, re.I):
            # Unsigned declines are ambiguous: do not infer the sign.
            if re.search(r"\b(?:caiu|recuou|declined|decreased)\b", match.group(0), re.I):
                continue
            reported = float(match["reported"].replace(",", "."))
            adjusted = float(match["adjusted"].replace(",", "."))
            if not (-100 <= reported <= 300 and -100 <= adjusted <= 300):
                continue
            scope = (match["scope"] or "").strip()
            pairs.add((reported, adjusted, scope))
    if len(pairs) != 1:
        return None
    reported, adjusted, scope = pairs.pop()
    return {"reported_yoy_pct": reported, "constant_currency_yoy_pct": adjusted,
            "scope": scope, "quality": "OFFICIAL_RESULT_EXPLICIT_PAIR"}


def parse_bemobi_result_text(text: str, *, published_date: str) -> dict[str, Any]:
    normalized = _clean(text)
    if "bemobi" not in normalized.lower():
        raise ValueError("Resultatdokument mangler Bemobi-signatur")
    period = _period_from_text(normalized)
    if period is None:
        raise ValueError("Fant ikke kvartalsperiode i Bemobi-resultat")

    revenue_labels = (r"Receita L[ií]quida(?: Ajustada)?", r"Net Revenue")
    ebitda_labels = (r"EBITDA Ajustad[oa]", r"Adjusted EBITDA")
    net_income_labels = (r"Lucro L[ií]quido Ajustad[oa]", r"Adjusted Net Income")
    revenue = _extract_result_amount(normalized, revenue_labels)
    ebitda = _extract_result_amount(normalized, ebitda_labels)
    net_income = _extract_result_amount(normalized, net_income_labels)
    cash_generation = _extract_result_amount(
        normalized,
        (r"EBITDA(?: Ajustad[oa])?\s*[-–−]\s*Capex", r"(?:Adjusted )?EBITDA\s*[-–−]\s*Capex"),
    )
    if None in {revenue, ebitda, net_income, cash_generation}:
        raise ValueError("Bemobi-resultatet mangler ett eller flere obligatoriske nøkkeltall")
    assert revenue is not None and ebitda is not None and net_income is not None and cash_generation is not None
    if not (50 < revenue < 2_000 and 0 < ebitda < revenue and -500 < net_income < 1_000 and 0 <= cash_generation <= ebitda * 1.5):
        raise ValueError("Bemobi-resultatet har nøkkeltall utenfor kontrollgrenser")

    margin = _extract_metric(
        normalized,
        (
            r"Margem(?: de)? EBITDA Ajustad[oa]",
            r"Adjusted EBITDA Margin",
            r"EBITDA Margin",
            # Q3 2026 uses prose such as "... margin expansion to 35.4%".
            # Anchor the sentence to adjusted EBITDA so the preceding growth
            # percentage (38%) is not misread as the margin.
            r"(?:Adjusted EBITDA|EBITDA Ajustad[oa]).{0,180}?\bmargin expansion to",
        ),
        percent=True,
    )
    if margin is not None and not (0 < margin < 100):
        margin = None
    cash_conversion = _extract_metric(normalized, (r"Cash Conversion", r"Convers[aã]o de Caixa"), percent=True)
    cash = _extract_reported_cash_mbrl(normalized, period=period)
    revenue_yoy = _extract_yoy_percentage(normalized, revenue_labels)
    ebitda_yoy = _extract_yoy_percentage(normalized, ebitda_labels)
    net_income_yoy = _extract_yoy_percentage(normalized, net_income_labels)
    payments_yoy = _extract_percentage_after_label(normalized, (r"Payments", r"Pagamentos"))
    saas_yoy = _extract_percentage_after_label(normalized, (r"SaaS",))
    ttm_ebit = _extract_metric(
        normalized,
        (
            r"EBIT\s*(?:TTM|LTM|12M|12\s*Meses|[UÚ]ltimos\s*12\s*Meses)",
            r"TTM\s*EBIT",
        ),
    )
    net_debt = _extract_metric(normalized, (r"D[ií]vida L[ií]quida", r"Net Debt"))
    if net_debt is None:
        net_cash = _extract_metric(normalized, (r"Caixa L[ií]quido", r"Net Cash"))
        if net_cash is not None:
            net_debt = -net_cash
    if ttm_ebit is not None and not (-1_000 < ttm_ebit < 5_000):
        ttm_ebit = None
    if net_debt is not None and not (-5_000 < net_debt < 5_000):
        net_debt = None

    organic_fx = _extract_organic_fx_pair(normalized)
    return {
        "period": period,
        "period_end": _period_end(period),
        "published_date": published_date,
        **({"organic_fx": organic_fx} if organic_fx is not None else {}),
        "adjusted_net_revenue_mbrl": round(revenue, 4),
        "adjusted_net_revenue_yoy_pct": None if revenue_yoy is None else round(revenue_yoy, 4),
        "adjusted_ebitda_mbrl": round(ebitda, 4),
        "adjusted_ebitda_yoy_pct": None if ebitda_yoy is None else round(ebitda_yoy, 4),
        "adjusted_net_income_mbrl": round(net_income, 4),
        "adjusted_net_income_yoy_pct": None if net_income_yoy is None else round(net_income_yoy, 4),
        "ebitda_less_capex_mbrl": round(cash_generation, 4),
        "adjusted_ebitda_margin_pct": None if margin is None else round(margin, 4),
        "cash_conversion_pct": None if cash_conversion is None else round(cash_conversion, 4),
        "cash_mbrl": None if cash is None else round(cash, 4),
        "cash_quality": "OFFICIAL_REPORTED" if cash is not None else "UNVERIFIED",
        "payments_yoy_pct": None if payments_yoy is None else round(payments_yoy, 4),
        "saas_yoy_pct": None if saas_yoy is None else round(saas_yoy, 4),
        "ttm_ebit_mbrl": None if ttm_ebit is None else round(ttm_ebit, 4),
        "net_debt_mbrl": None if net_debt is None else round(net_debt, 4),
        "quality": "OFFICIAL_RESULT_AUTO",
    }


def parse_xp_preview_html(html: str) -> dict[str, Any] | None:
    parser = _html_parser(html)
    from bemobi_public_previews import bemobi_preview_text

    text = _clean(re.sub(r"<[^>]+>", " ", html))
    period = _period_from_text(text)
    section = bemobi_preview_text(html)
    if period is None or section is None or not any(token in text.lower() for token in ("prévia", "previa", "preview")):
        return None
    text = section
    def amount(label: str) -> float | None:
        match = re.search(label + r"\s*(?:de|:)?\s*(?:R\$)?\s*(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:milh[õo]es|million|m\b)", text, re.I)
        return None if match is None else _number(match.group(1))

    ebitda = amount(r"(?:EBITDA ajustad[oa]|adjusted EBITDA)")
    net_income = amount(r"(?:lucro l[ií]quido ajustad[oa]|adjusted net income)")
    revenue = amount(r"(?:receita l[ií]quida|net revenue)")
    if ebitda is None or net_income is None or not (0 < ebitda < 2_000 and -500 < net_income < 1_000):
        return None
    if revenue is not None and not (ebitda < revenue < 10_000):
        return None
    published = parser.meta.get("article:published_time") or parser.meta.get("date")
    published_date = str(published)[:10] if published and re.match(r"20\d{2}-\d{2}-\d{2}", str(published)) else None
    estimates = [
        {"metric": "adjusted_ebitda_mbrl", "label": "Justert EBITDA", "value_mbrl": round(ebitda, 4)},
        {"metric": "adjusted_net_income_mbrl", "label": "Justert resultat", "value_mbrl": round(net_income, 4)},
    ]
    if revenue is not None:
        estimates.insert(0, {"metric": "adjusted_net_revenue_mbrl", "label": "Nettoomsetning", "value_mbrl": round(revenue, 4)})
    return {"period": period, "published_date": published_date, "estimates": estimates}


async def _fetch_bytes(
    url: str,
    *,
    label: str,
    max_bytes: int,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
    accept: str = "text/html,application/xhtml+xml,*/*;q=0.8",
) -> bytes:
    if fetcher is None:
        from workers import fetch
        fetcher = fetch
    response = await fetcher(url, headers={"Accept": accept, "User-Agent": USER_AGENT})
    status = int(getattr(response, "status", 0) or 0)
    if not bool(getattr(response, "ok", False)):
        raise RuntimeError(f"{label} feilet med HTTP {status or 'unknown'}")
    return await read_response_bytes(response, max_bytes=max_bytes, label=label)


def _result_url_allowed(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme.lower() != "https" or not host:
        return False
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in RESULT_ALLOWED_HOST_SUFFIXES)


def _looks_like_pdf_or_zip(payload: bytes) -> bool:
    if payload.startswith(b"%PDF"):
        return True
    try:
        return zipfile.is_zipfile(io.BytesIO(payload))
    except (OSError, ValueError):
        return False


def _result_link_candidate(url: str, label: str) -> bool:
    parsed = urlparse(url)
    haystack = f"{parsed.path} {parsed.query} {label}".lower()
    return parsed.path.lower().endswith(".pdf") or "pdf" in haystack or "download" in haystack


def _official_mziq_document_fallbacks(url: str) -> list[str]:
    """Alternative HTTPS routes to the *same* document in Bemobi's MZiQ.

    The file UUID, not the discovery/meta UUID, identifies the bytes. Never
    invent an alternate document or follow untrusted cross-domain redirects.
    This is transport failover only; source and PDF checks still apply.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return []
    company = re.escape(BEMOBI_IR_COMPANY_ID)
    file_id = r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    if parsed.hostname == "filemanager-cdn.mziq.com":
        match = re.fullmatch(rf"/published/{company}/{file_id}", parsed.path, re.IGNORECASE)
        if match:
            return [
                f"https://api.mziq.com/mzfilemanager/v2/d/"
                f"{BEMOBI_IR_COMPANY_ID}/{match.group(1)}?origin=2"
            ]
    elif parsed.hostname == "api.mziq.com":
        match = re.fullmatch(
            rf"/mzfilemanager/v2/d/{company}/{file_id}",
            parsed.path,
            re.IGNORECASE,
        )
        if match:
            return [
                f"https://filemanager-cdn.mziq.com/published/"
                f"{BEMOBI_IR_COMPANY_ID}/{match.group(1)}"
            ]
    return []


async def _fetch_result_payload(
    url: str,
    *,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> tuple[bytes, str, bool]:
    """Fetch a result PDF/ZIP, allowing exactly one controlled HTML -> document hop."""
    if not _result_url_allowed(url):
        raise ValueError("Resultat-URL er utenfor tillatte Bemobi/CVM-domener")
    accept = "application/pdf,application/zip,application/octet-stream,text/html,*/*;q=0.8"
    try:
        raw = await _fetch_bytes(
            url, label="Bemobi result release",
            max_bytes=MAX_RESULT_BYTES, fetcher=fetcher, accept=accept,
        )
    except RuntimeError as exc:
        if "HTTP 526" not in str(exc):
            raise
        errors = [f"{url}: {exc}"]
        for alternative in _official_mziq_document_fallbacks(url):
            if not _result_url_allowed(alternative):
                continue
            try:
                raw = await _fetch_bytes(
                    alternative, label="Bemobi result release official MZiQ fallback",
                    max_bytes=MAX_RESULT_BYTES, fetcher=fetcher, accept=accept,
                )
            except Exception as alternative_exc:
                errors.append(f"{alternative}: {alternative_exc}")
                continue
            if _looks_like_pdf_or_zip(raw):
                return raw, alternative, False
            errors.append(f"{alternative}: unverified PDF/ZIP bytes")
        raise RuntimeError(
            "Bemobi IR HTTP 526; official document fallback unavailable: "
            + "; ".join(errors[:3])
        ) from exc
    if _looks_like_pdf_or_zip(raw):
        return raw, url, False

    parser = _html_parser(_decode_html(raw))
    candidates: list[str] = []
    for href, label in parser.links:
        absolute = urljoin(url, href)
        if _result_url_allowed(absolute) and _result_link_candidate(absolute, label):
            candidates.append(absolute)

    errors: list[str] = []
    for candidate in list(dict.fromkeys(candidates))[:6]:
        try:
            payload = await _fetch_bytes(
                candidate,
                label="Bemobi result PDF",
                max_bytes=MAX_RESULT_BYTES,
                fetcher=fetcher,
                accept="application/pdf,application/zip,application/octet-stream,*/*;q=0.8",
            )
        except Exception as exc:
            errors.append(f"{candidate}: {exc}")
            continue
        if _looks_like_pdf_or_zip(payload):
            return payload, candidate, True
        errors.append(f"{candidate}: ikke PDF/ZIP")

    detail = "; ".join(errors[:3])
    suffix = f" ({detail})" if detail else ""
    raise ValueError(f"HTML-resultatsiden inneholdt ingen tillatt PDF/ZIP-lenke{suffix}")


async def _fetch_official_result_candidate(
    candidate: dict[str, Any],
    *,
    archive_bucket=None,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> tuple[bytes, str, bool]:
    """Try original, exact official CVM copy, then verified private R2 bytes.

    In particular, CVM RESULTS documents are not interchangeable: a Q3
    presentation must never resolve to the Q3 earnings release.
    """
    original = str(candidate["url"])
    if candidate.get("mirror_artifact"):
        try:
            raw = await read_mirrored_pdf(archive_bucket, candidate["mirror_artifact"], original)
            return raw, original, False
        except (ValueError, RuntimeError, KeyError, TypeError):
            # Preserve the existing official transport and pinned Q3 fallback.
            pass
    try:
        return await _fetch_result_payload(original, fetcher=fetcher)
    except RuntimeError as exc:
        fallback = _official_cvm_q3_release_fallback(candidate)
        if fallback is None or "526" not in str(exc):
            raise
        try:
            return await _fetch_result_payload(fallback, fetcher=fetcher)
        except RuntimeError as cvm_exc:
            if "526" not in str(cvm_exc) or fallback != Q3_RELEASE_URL:
                raise
            raw, resolved_url = await read_verified_q3_document(
                archive_bucket, "result",
            )
            return raw, resolved_url, False


async def _store_web_document(
    repository,
    archive_bucket,
    *,
    source_code: str,
    url: str,
    kind: str,
    title: str,
    target_date: str,
    payload: bytes,
) -> int:
    digest = hashlib.sha256(payload).hexdigest()
    archived = None
    if archive_bucket is not None:
        archived = await archive_bytes(
            archive_bucket,
            payload,
            source=source_code.lower(),
            kind=kind,
            logical_date=target_date,
            filename=f"{kind}-{digest[:12]}.html",
        )
    return await repository.create_source_document(
        source_code=source_code,
        external_id=f"web:{kind}:{digest[:24]}",
        document_type="WEB_SOURCE_SNAPSHOT",
        title=title,
        url=url,
        published_at=f"{target_date}T00:00:00Z",
        content_sha256=digest,
        metadata={
            "workflow": "cloudflare_full_refresh",
            "parser": "bemobi-web-v1",
            "r2_key": archived.get("r2_key") if archived else None,
        },
    )


def _quarter_estimate_history(previous: dict[str, Any], current: dict[str, Any], observation_date: str) -> list[dict[str, Any]]:
    """Retain actual dated observations, never reconstruct historical consensus."""
    history = list(previous.get("estimate_history") or [])
    estimates = current.get("estimates") or []
    if current.get("status") != "PUBLIC_ESTIMATES_AVAILABLE" or not estimates:
        return history
    # A refresh date is an observation date, not an inferred publication date.
    # Repeated unchanged observations do not create artificial revisions.
    if history and history[-1].get("date", "") > observation_date:
        return history
    if history and history[-1].get("estimates") == estimates:
        return history
    snapshot = {"date": observation_date, "estimates": estimates}
    if history and history[-1].get("date") == observation_date:
        history[-1] = snapshot
    else:
        history.append(snapshot)
    return history


async def _upsert_fact(
    repository,
    *,
    fact_type: str,
    fact_key: str,
    as_of_date: str | None,
    published_date: str | None,
    payload: dict[str, Any],
    source_name: str,
    source_url: str,
    source_document_id: int | None,
    quality: str,
    notes: str,
) -> None:
    if fact_type == "NEXT_QUARTER" and as_of_date:
        previous_row = await repository.first(
            "SELECT payload_json FROM bemobi_investor_facts WHERE fact_type='NEXT_QUARTER' AND fact_key=?",
            (fact_key,),
        )
        previous = json.loads(previous_row["payload_json"]) if previous_row else {}
        payload = {**payload, "estimate_history": _quarter_estimate_history(previous, payload, as_of_date)}
    await repository.run(
        """
        INSERT INTO bemobi_investor_facts(
            fact_type, fact_key, as_of_date, published_date, payload_json,
            source_name, source_url, quality, notes, source_document_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(fact_type, fact_key) DO UPDATE SET
            as_of_date=excluded.as_of_date,
            published_date=excluded.published_date,
            -- Keep CVM statutory accounts when a Bemobi results-release fact
            -- fills in adjusted KPIs. Other fact types retain replacement semantics.
            payload_json=CASE
                WHEN excluded.fact_type='TTM_QUARTER'
                THEN json_patch(bemobi_investor_facts.payload_json, excluded.payload_json)
                ELSE excluded.payload_json
            END,
            source_name=excluded.source_name,
            source_url=excluded.source_url,
            quality=excluded.quality,
            notes=excluded.notes,
            source_document_id=excluded.source_document_id,
            updated_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE bemobi_investor_facts.as_of_date IS NULL
           OR (
               excluded.as_of_date IS NOT NULL
               AND excluded.as_of_date >= bemobi_investor_facts.as_of_date
           )
        """,
        (
            fact_type, fact_key, as_of_date, published_date,
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            source_name, source_url, quality, notes, source_document_id,
        ),
    )


async def _sync_holding(repository, payload: dict[str, Any], document_id: int, target_date: str) -> int:
    current = await repository.first(
        """
        SELECT id, shares, ownership_pct, effective_from
        FROM bemobi_holdings
        WHERE effective_to IS NULL
        ORDER BY effective_from DESC, id DESC LIMIT 1
        """
    )
    shares = int(payload["shares"])
    pct = float(payload["ownership_pct"])
    pct_text = format(pct, ".6f").rstrip("0").rstrip(".")

    if current is not None:
        effective_from = str(current["effective_from"])
        if effective_from > target_date:
            raise ValueError("Aktiv Bemobi-beholdning starter etter kontrollens måldato")

        current_shares = int(current["shares"])
        current_pct = float(current["ownership_pct"])
        same_pct = abs(current_pct - pct) <= OWNERSHIP_PCT_TOLERANCE
        if current_shares == shares and same_pct:
            await repository.run(
                "UPDATE bemobi_holdings SET source_document_id=?, notes=? WHERE id=?",
                (document_id, "Automatisk kontrollert mot Bemobi IR.", current["id"]),
            )
            return 0

        if effective_from == target_date:
            await repository.run(
                """
                UPDATE bemobi_holdings
                SET shares=?, ownership_pct=?, source_document_id=?, notes=?
                WHERE id=?
                """,
                (shares, pct_text, document_id, "Automatisk oppdatert fra Bemobi IR samme dag.", current["id"]),
            )
            return 1

        close_date = (date.fromisoformat(target_date) - timedelta(days=1)).isoformat()
        await repository.run("UPDATE bemobi_holdings SET effective_to=? WHERE id=?", (close_date, current["id"]))

    await repository.run(
        """
        INSERT INTO bemobi_holdings(
            effective_from, effective_to, shares, ownership_pct, source_document_id, notes
        ) VALUES (?, NULL, ?, ?, ?, ?)
        """,
        (target_date, shares, pct_text, document_id, "Automatisk oppdatert fra Bemobi IR."),
    )
    return 1


def _analyst_prune_decision(
    existing_keys: set[str],
    observed_keys: set[str],
    previous_observed_keys: set[str] | None,
) -> tuple[bool, list[str]]:
    missing = sorted(existing_keys - observed_keys)
    if not missing:
        return True, []
    return previous_observed_keys == observed_keys, missing


async def _previous_ir_analyst_keys(repository) -> set[str] | None:
    row = await repository.first(
        """
        SELECT sh.metadata_json
        FROM source_health sh
        JOIN sources s ON s.id=sh.source_id
        WHERE s.code='BEMOBI_IR'
        ORDER BY sh.checked_at DESC, sh.id DESC
        LIMIT 1
        """
    )
    if row is None:
        return None
    try:
        metadata = json.loads(str(row.get("metadata_json") or "{}"))
        keys = (((metadata.get("result") or {}).get("ir") or {}).get("analyst_keys"))
        if not isinstance(keys, list):
            return None
        return {str(item) for item in keys if str(item)}
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


async def sync_bemobi_ir(
    repository,
    *,
    target_date: str,
    archive_bucket=None,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    ownership_raw = await _fetch_bytes(
        BEMOBI_OWNERSHIP_URL,
        label="Bemobi IR ownership",
        max_bytes=MAX_HTML_BYTES,
        fetcher=fetcher,
    )
    ownership = parse_ownership_html(_decode_html(ownership_raw), checked_date=target_date)
    ownership_doc = await _store_web_document(
        repository, archive_bucket, source_code="BEMOBI_IR", url=BEMOBI_OWNERSHIP_URL,
        kind="ownership", title="Bemobi ownership structure", target_date=target_date, payload=ownership_raw,
    )
    await _upsert_fact(
        repository,
        fact_type="OWNERSHIP", fact_key="current", as_of_date=target_date, published_date=None,
        payload=ownership, source_name="Bemobi IR", source_url=BEMOBI_OWNERSHIP_URL,
        source_document_id=ownership_doc, quality="OFFICIAL_IR_AUTO",
        notes="Automatisk kontrollert mot Bemobis offisielle aksjonærside.",
    )
    holding_changes = await _sync_holding(repository, ownership, ownership_doc, target_date)

    analyst_raw = await _fetch_bytes(
        BEMOBI_ANALYST_URL,
        label="Bemobi IR analyst coverage",
        max_bytes=MAX_HTML_BYTES,
        fetcher=fetcher,
    )
    analysts = parse_analyst_coverage_html(_decode_html(analyst_raw))
    analyst_doc = await _store_web_document(
        repository, archive_bucket, source_code="BEMOBI_IR", url=BEMOBI_ANALYST_URL,
        kind="analyst-coverage", title="Bemobi analyst coverage", target_date=target_date, payload=analyst_raw,
    )
    names = [item["institution"] for item in analysts]
    observed_keys = set(names)
    existing_rows = await repository.all(
        "SELECT fact_key FROM bemobi_investor_facts WHERE fact_type='ANALYST' ORDER BY fact_key"
    )
    existing_keys = {str(row["fact_key"]) for row in existing_rows}
    previous_observed_keys = await _previous_ir_analyst_keys(repository)
    allow_prune, missing_keys = _analyst_prune_decision(
        existing_keys,
        observed_keys,
        previous_observed_keys,
    )
    pruned: list[str] = []
    deferred: list[str] = []
    if missing_keys and allow_prune:
        placeholders = ",".join("?" for _ in names)
        await repository.run(
            f"DELETE FROM bemobi_investor_facts WHERE fact_type='ANALYST' AND fact_key NOT IN ({placeholders})",
            tuple(names),
        )
        pruned = missing_keys
    elif missing_keys:
        deferred = missing_keys

    for analyst in analysts:
        await _upsert_fact(
            repository,
            fact_type="ANALYST", fact_key=analyst["institution"], as_of_date=target_date,
            published_date=analyst["last_update"], payload=analyst, source_name="Bemobi IR",
            source_url=BEMOBI_ANALYST_URL, source_document_id=analyst_doc,
            quality="OFFICIAL_IR_AUTO", notes="Automatisk hentet fra Bemobi IR analytikerdekning.",
        )
    return {
        "status": "ok",
        "ownership": ownership,
        "analyst_count": len(analysts),
        "analyst_keys": sorted(observed_keys),
        "analyst_pruned": pruned,
        "analyst_prune_deferred": deferred,
        "holding_changes": holding_changes,
        "rows_written": 1 + len(analysts) + holding_changes,
    }


async def sync_marketscreener_consensus(
    repository,
    *,
    target_date: str,
    archive_bucket=None,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    try:
        raw = await _fetch_bytes(
            MARKETSCREENER_FINANCES_URL, label="MarketScreener Bemobi finances",
            max_bytes=MAX_HTML_BYTES, fetcher=fetcher,
        )
        years = parse_marketscreener_finances_html(_decode_html(raw))
    except Exception as exc:
        return {"status": "not_available", "error": str(exc)[:700], "rows_written": 0}
    document_id = await _store_web_document(
        repository, archive_bucket, source_code="MARKETSCREENER", url=MARKETSCREENER_FINANCES_URL,
        kind="forward-consensus", title="Bemobi MarketScreener finances", target_date=target_date, payload=raw,
    )
    for item in years:
        await _upsert_fact(
            repository, fact_type="FORWARD_CONSENSUS", fact_key=str(item["year"]),
            as_of_date=target_date, published_date=None, payload=item, source_name="MarketScreener",
            source_url=MARKETSCREENER_FINANCES_URL, source_document_id=document_id,
            quality="PUBLIC_AGGREGATE_AUTO",
            notes="Automatisk hentet offentlig aggregert konsensus; siste gode data beholdes ved kildefeil.",
        )
    return {"status": "ok", "years": [item["year"] for item in years], "rows_written": len(years)}


def _pdf_text(payload: bytes) -> str:
    candidate = payload
    if not candidate.startswith(b"%PDF"):
        try:
            with zipfile.ZipFile(io.BytesIO(candidate)) as archive:
                pdf_infos = [info for info in archive.infolist() if not info.is_dir() and info.filename.lower().endswith(".pdf")]
                if not pdf_infos:
                    raise ValueError("ZIP-resultatet inneholdt ingen PDF")
                info = pdf_infos[0]
                if info.file_size > MAX_RESULT_UNCOMPRESSED_BYTES:
                    raise ValueError("PDF i ZIP overstiger ukomprimert størrelsesgrense")
                candidate = archive.read(info)
        except zipfile.BadZipFile:
            pass
    if not candidate.startswith(b"%PDF"):
        raise ValueError("Kilden returnerte ikke PDF/ZIP med PDF")
    if len(candidate) > MAX_RESULT_UNCOMPRESSED_BYTES:
        raise ValueError("Resultat-PDF overstiger ukomprimert størrelsesgrense")

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(candidate))
    if len(reader.pages) > MAX_RESULT_PAGES:
        raise ValueError("Resultat-PDF har for mange sider")
    text_parts: list[str] = []
    text_chars = 0
    for page in reader.pages:
        text = page.extract_text() or ""
        text_chars += len(text)
        if text_chars > MAX_RESULT_TEXT_CHARS:
            raise ValueError("Resultat-PDF overskrider tekstgrensen")
        text_parts.append(text)
    return "\n".join(text_parts)


async def _store_resolved_result_document(
    repository,
    *,
    candidate: dict[str, Any],
    resolved_url: str,
    payload: bytes,
    published_date: str,
) -> int | None:
    if resolved_url == str(candidate["url"]):
        return None
    digest = hashlib.sha256(payload).hexdigest()
    host = urlparse(resolved_url).hostname
    is_cvm_fallback = host == "www.rad.cvm.gov.br"
    return await repository.create_source_document(
        source_code=(
            "CVM" if is_cvm_fallback
            else str(candidate.get("source_code") or "CVM")
        ),
        external_id=f"result-resolved:{candidate['id']}:{digest[:20]}",
        document_type="RESULT_RELEASE_PDF",
        title=f"{candidate.get('title') or 'Bemobi result'} – resolved document",
        url=resolved_url,
        published_at=f"{published_date}T00:00:00Z",
        content_sha256=digest,
        metadata={
            "workflow": "cloudflare_full_refresh",
            "parent_source_document_id": int(candidate["id"]),
            "resolution": (
                "OFFICIAL_CVM_3Q26_FALLBACK" if is_cvm_fallback
                else "OFFICIAL_MZIQ_SAME_FILE" if host in {
                    "api.mziq.com", "filemanager-cdn.mziq.com"
                } else "ONE_HOP_HTML_TO_PDF"
            ),
        },
    )


async def _official_ir_result_candidates(repository, *, target_date: str) -> list[dict[str, Any]]:
    """Use the same verified Bemobi IR documents as News, not the lagging CVM ZIP.

    Only earnings releases are fed to the adjusted-KPI parser; ITR statements
    and slide presentations are not equivalent documents. The MZiQ company ID,
    HTTPS host, publication date and document kind are checked again because
    the runtime snapshot may be stale or malformed.
    """
    state = await repository.first(
        "SELECT value FROM runtime_state WHERE key=? LIMIT 1",
        (BEMOBI_IR_STATE_KEY,),
    )
    if not state:
        return []
    try:
        snapshot = json.loads(str(state.get("value") or "{}"))
        checked = date.fromisoformat(str(snapshot["checked_date"]))
        target = date.fromisoformat(target_date)
        records = snapshot["rows"]
        if checked > target or not isinstance(records, list):
            return []
    except (ValueError, KeyError, TypeError, AttributeError):
        return []

    eligible = []
    for row in records:
        if not isinstance(row, dict) or row.get("document_kind") != "EARNINGS_RELEASE":
            continue
        url = str(row.get("url") or "")
        parsed = urlparse(url)
        identifier = str(row.get("id") or "")
        published = str(row.get("date") or "")
        try:
            if date.fromisoformat(published) > target:
                continue
        except ValueError:
            continue
        if (
            not identifier or not str(row.get("title") or "").strip()
            or parsed.scheme != "https"
            or parsed.hostname not in {"api.mziq.com", "filemanager-cdn.mziq.com"}
            or BEMOBI_IR_COMPANY_ID not in parsed.path
        ):
            continue
        eligible.append(row)

    # Keep only recent release candidates; older periods already have stored facts.
    eligible.sort(key=lambda item: (str(item["date"]), str(item["id"])), reverse=True)
    candidates = []
    for row in eligible[:3]:
        document_id = await repository.create_source_document(
            source_code="BEMOBI_IR",
            external_id=f"bemobi-ir-earnings-release:{row['id']}",
            document_type="RESULT_RELEASE_PDF",
            title=str(row["title"]),
            url=str(row["url"]),
            published_at=f"{row['date']}T00:00:00Z",
            metadata={
                "workflow": "cloudflare_full_refresh",
                "discovered_via": "bemobi_official_ir_news",
                "mziq_document_id": str(row["id"]),
                "document_kind": "EARNINGS_RELEASE",
            },
        )
        candidates.append({
            "id": document_id,
            "url": str(row["url"]),
            "title": str(row["title"]),
            "published_at": f"{row['date']}T00:00:00Z",
            "source_code": "BEMOBI_IR",
        })
    return candidates


async def _verified_existing_cvm_q3_result(repository, candidate: dict, existing: dict) -> bool:
    """Trust a cached Q3 RESULT only if its exact official CVM source is SHA-pinned.

    The separate MZiQ *result discovery feed* can be empty even after the
    newest quarterly earnings release has been successfully ingested via CVM.
    Never treat an arbitrary cached fact or older quarter as current proof.
    """
    if (
        candidate.get("source_code") != "CVM"
        or _official_cvm_q3_release_fallback(candidate) != Q3_RELEASE_URL
    ):
        return False
    try:
        payload = json.loads(str(existing.get("payload_json") or "{}"))
        if payload.get("period") != "3Q26":
            return False
        result_doc_id = int(candidate["id"])
    except (ValueError, TypeError, KeyError, AttributeError):
        return False
    pinned_digest = PINNED_Q3_DOCUMENTS["result"]["sha256"]
    pinned_identity = filing_identity(Q3_RELEASE_URL)
    # A live mirror has already verified the bytes and manifest in the Worker.
    # Do not accept the old pinned Q3 proof if today's mirror has other bytes.
    artifact = candidate.get("mirror_artifact")
    if artifact is not None and (
        not isinstance(artifact, dict)
        or artifact.get("sha256") != pinned_digest
        or artifact.get("period") != "3Q26"
        or filing_identity(artifact.get("url")) != pinned_identity
    ):
        return False

    # Legacy fallback: the parsed fact refers to the parent document, and
    # the verified PDF was stored as a resolved child with its own digest.
    verified = await repository.first(
        """
        SELECT sd.id, sd.url FROM source_documents sd
        JOIN sources s ON s.id=sd.source_id
        WHERE s.code='CVM' AND sd.document_type='RESULT_RELEASE_PDF'
          AND sd.content_sha256=?
          AND json_valid(sd.metadata_json)
          AND CAST(json_extract(sd.metadata_json, '$.parent_source_document_id') AS INTEGER)=?
          AND json_extract(sd.metadata_json, '$.resolution')='OFFICIAL_CVM_3Q26_FALLBACK'
        ORDER BY sd.id
        LIMIT 1
        """,
        (pinned_digest, result_doc_id),
    )
    if verified is not None and filing_identity(verified.get("url")) == pinned_identity:
        return True

    # Direct CVM/R2 transport: when resolved_url equals the candidate URL,
    # ingestion stores the digest on the exact source row referenced by RESULT,
    # not on a resolved child. Check that row, never an unrelated matching hash.
    direct = await repository.first(
        """
        SELECT sd.id, sd.url FROM source_documents sd
        JOIN sources s ON s.id=sd.source_id
        WHERE s.code='CVM' AND sd.id=? AND sd.content_sha256=?
        LIMIT 1
        """,
        (result_doc_id, pinned_digest),
    )
    return (
        direct is not None
        and filing_identity(direct.get("url")) == pinned_identity
    )


async def _verified_current_cvm_filing(repository, candidate: dict, period: str | None) -> bool:
    if (candidate.get("source_code") != "CVM" or candidate.get("live_cvm") is not True
        or period != candidate.get("expected_period") or not period):
        return False
    identity = filing_identity(candidate.get("url"))
    if not identity:
        return False
    row = await repository.first(
        """
        SELECT sd.id, sd.url, sd.content_sha256 FROM source_documents sd
        JOIN sources s ON s.id=sd.source_id
        WHERE s.code='CVM' AND sd.id=? LIMIT 1
        """,
        (candidate["id"],),
    )
    if not row or filing_identity(row.get("url")) != identity:
        return False
    digest = str(row.get("content_sha256") or "")
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        return False
    artifact = candidate.get("mirror_artifact")
    if artifact is not None and (
        artifact.get("sha256") != digest or artifact.get("period") != period
        or filing_identity(artifact.get("url")) != identity
    ):
        return False
    if identity == filing_identity(Q3_RELEASE_URL):
        return digest == PINNED_Q3_DOCUMENTS["result"]["sha256"]
    return True


async def _backfill_existing_result_margin(
    repository,
    *,
    candidate: dict[str, Any],
    existing: dict[str, Any],
    fetcher: Callable[..., Awaitable[Any]] | None = None,
    archive_bucket=None,
) -> dict[str, Any] | None:
    """Self-heal missing margin and invalid cash from the SAME issuer PDF.

    Never overwrite already-verified cash or numerical result amounts. This
    also fixes stored 3Q26 cash=2025 (a year parsed as R$ millions).
    """
    original_payload = existing.get("payload_json")
    if not isinstance(original_payload, str):
        return None
    try:
        saved = json.loads(original_payload)
        if not isinstance(saved, dict):
            return None
    except (ValueError, TypeError):
        return None

    old_cash = saved.get("cash_mbrl")
    missing_margin = saved.get("adjusted_ebitda_margin_pct") is None
    suspicious_cash = (
        isinstance(old_cash, (float, int))
        and (not 10 <= old_cash <= 1500)
    )
    if not (missing_margin or suspicious_cash):
        return None

    try:
        raw, _, _ = await _fetch_official_result_candidate(
            candidate, fetcher=fetcher, archive_bucket=archive_bucket,
        )
        published_date = str(candidate.get("published_at") or "")[:10]
        parsed = parse_bemobi_result_text(
            _pdf_text(raw), published_date=published_date,
        )
        if parsed["period"] != saved.get("period"):
            raise ValueError("Kvartalet i kilde og lagrede resultatdata er ulikt")

        # Reject a revised/incorrect document rather than silently mixing
        # numbers from different releases. Allows issuer rounding only.
        for metric in ("adjusted_net_revenue_mbrl", "adjusted_ebitda_mbrl"):
            stored = _number(str(saved[metric]))
            fresh = _number(str(parsed[metric]))
            if stored <= 0 or abs(stored - fresh) > max(0.5, stored * 0.01):
                raise ValueError(f"Resultatbeløp stemmer ikke for {metric}")

        changed = []
        if missing_margin and parsed.get("adjusted_ebitda_margin_pct") is not None:
            saved["adjusted_ebitda_margin_pct"] = parsed["adjusted_ebitda_margin_pct"]
            changed.append("margin")
        if suspicious_cash and parsed.get("cash_mbrl") is not None:
            saved["cash_mbrl"] = parsed["cash_mbrl"]
            saved["cash_quality"] = "OFFICIAL_REPORTED"
            changed.append("cash")
        if not changed:
            return {
                "status": "skipped",
                "reason": "official_result_financial_fields_not_found",
                "rows_written": 0,
            }

        await repository.run(
            """
            UPDATE bemobi_investor_facts
            SET payload_json=?, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE id=? AND payload_json=?
            """,
            (
                json.dumps(saved, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                existing["id"],
                original_payload,
            ),
        )
        return {
            "status": "ok",
            "reason": (
                "official_result_margin_backfilled"
                if changed == ["margin"] else
                "official_result_cash_backfilled"
                if changed == ["cash"] else
                "official_result_financial_fields_backfilled"
            ),
            "period": parsed["period"],
            "rows_written": 0,
            "rows_updated": 1,
            "fields_updated": changed,
            "adjusted_ebitda_margin_pct": saved.get("adjusted_ebitda_margin_pct"),
            "cash_mbrl": saved.get("cash_mbrl"),
        }
    except Exception as exc:
        # A missing or revised source must not corrupt the last good facts.
        return {
            "status": "skipped",
            "reason": "official_result_margin_backfill_unavailable",
            "error": f"{type(exc).__name__}: {str(exc)[:180]}",
            "rows_written": 0,
        }

async def sync_latest_result_release(
    repository,
    *,
    target_date: str,
    archive_bucket=None,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
    live_cvm: bool = False,
) -> dict[str, Any]:
    live_rows, coverage = ([], {"status": "not_checked"})
    if live_cvm:
        mirror_status = None
        if archive_bucket is not None:
            live_rows, mirror_status = await discover_mirrored_releases(
                archive_bucket, target_date=target_date,
            )
            coverage = mirror_status
        if not live_rows:
            live_rows, coverage = await discover_live_releases(target_date=target_date, fetcher=fetcher)
            if mirror_status is not None:
                coverage = {**coverage, "mirror_attempt": mirror_status}
    result = await _sync_latest_result_release(
        repository, target_date=target_date, archive_bucket=archive_bucket,
        fetcher=fetcher, live_rows=live_rows,
    )
    if live_cvm:
        # Discovery alone is not evidence of current verified report coverage.
        verified = (
            coverage.get("status") == "ok"
            and result.get("status") in {"ok", "skipped"}
            and result.get("period") == coverage.get("latest_period")
            and bool(live_rows)
            and result.get("verified_cvm_filing") == list(filing_identity(live_rows[0]["url"]) or ())
            and bool(result.get("verified_cvm_filing"))
        )
        result = {**result, "cvm_live_discovery": coverage,
                  "report_coverage": "verified" if verified else "unconfirmed"}
    return result


async def _sync_latest_result_release(
    repository,
    *,
    target_date: str,
    archive_bucket=None,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
    live_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    ir_candidates = await _official_ir_result_candidates(repository, target_date=target_date)
    cvm_candidates = await repository.all(
        """
        SELECT sd.id, sd.url, sd.title, sd.published_at, s.code AS source_code
        FROM company_news cn
        JOIN instruments i ON i.id=cn.issuer_instrument_id
        JOIN source_documents sd ON sd.id=cn.source_document_id
        JOIN sources s ON s.id=sd.source_id
        WHERE i.symbol='BMOB3' AND cn.category='RESULTS' AND sd.url IS NOT NULL
        ORDER BY COALESCE(cn.published_at, sd.published_at) DESC, cn.id DESC
        LIMIT 6
        """
    )
    # Match exact regulator identity before creating metadata; reuse the existing
    # document ID so already-ingested facts do not get rewritten each night.
    by_identity = {
        filing_identity(row.get("url")): row for row in cvm_candidates
        if row.get("source_code") == "CVM" and filing_identity(row.get("url"))
    }
    live_candidates = []
    for row in live_rows or []:
        identity = filing_identity(row["url"])
        if not identity:
            continue
        existing = await repository.first(
                """SELECT sd.id, sd.title, sd.url, sd.published_at, s.code AS source_code
                   FROM source_documents sd JOIN sources s ON s.id=sd.source_id
                   WHERE s.code='CVM' AND sd.url=?
                   ORDER BY EXISTS(SELECT 1 FROM bemobi_investor_facts f
                     WHERE f.source_document_id=sd.id AND f.fact_type='RESULT') DESC,
                     sd.id LIMIT 1""", (row["url"],),
            )
        if existing is None:
            existing = by_identity.get(identity)
        if existing is None:
            doc_id = await repository.create_source_document(
                source_code="CVM",
                external_id="cvm-rad-release:" + ":".join(identity),
                document_type="RESULT_RELEASE_PDF", title=row["title"],
                url=row["url"], published_at=row["delivery"] + "T00:00:00Z",
                metadata={"discovered_via": "CVM_RAD", "cvm_code": "25500",
                          "protocol": row["protocol"], "version": row["version"],
                          "expected_period": row["expected_period"]},
            )
            existing = {"id": doc_id, "source_code": "CVM"}
        live_candidates.append({**existing, "url": row["url"], "title": row["title"],
            "published_at": row["delivery"] + "T00:00:00Z",
            "expected_period": row["expected_period"], "live_cvm": True,
            **({"mirror_artifact": row["mirror_artifact"]} if row.get("mirror_artifact") else {})})
    # Newest date first. For equal dates prefer the validated live CVM listing,
    # then issuer IR, then delayed CVM archive. Preserve fallback on source errors.
    seen_ids = {int(row["id"]) for row in live_candidates + ir_candidates}
    candidates = sorted(
        live_candidates + ir_candidates + [
            row for row in cvm_candidates
            if int(row["id"]) not in seen_ids
            and _is_official_earnings_release_candidate(row)
        ],
        key=lambda row: (
            str(row.get("published_at") or "")[:10],
            bool(row.get("live_cvm")),
            row.get("source_code") == "BEMOBI_IR",
            str(row.get("published_at") or ""),
        ),
        reverse=True,
    )
    if not candidates:
        return {"status": "skipped", "reason": "no_official_result_document", "rows_written": 0}

    errors: list[str] = []
    for candidate in candidates:
        already = await repository.first(
            "SELECT id, payload_json FROM bemobi_investor_facts WHERE fact_type='RESULT' AND source_document_id=? LIMIT 1",
            (candidate["id"],),
        )
        if already is not None:
            if errors:
                return {
                    "status": "not_available",
                    "reason": "newer_result_documents_not_parseable",
                    "errors": errors[:6],
                    "older_result_already_ingested": True,
                    "rows_written": 0,
                }
            repaired = await _backfill_existing_result_margin(
                repository, candidate=candidate, existing=already, fetcher=fetcher,
                archive_bucket=archive_bucket,
            )
            # A legacy repair without current CVM discovery does not claim
            # current report coverage and needs no additional provenance reads.
            if repaired is not None and not candidate.get("live_cvm"):
                return repaired
            period = None
            try:
                period = json.loads(str(already.get("payload_json") or "{}")).get("period")
            except (ValueError, TypeError, AttributeError):
                pass
            if candidate.get("expected_period") and period != candidate["expected_period"]:
                return {"status": "not_available", "reason": "stored_cvm_period_mismatch", "rows_written": 0}
            verified_current = await _verified_existing_cvm_q3_result(
                repository, candidate, already,
            )
            verified_filing = (
                await _verified_current_cvm_filing(repository, candidate, period)
                if candidate.get("live_cvm") else False
            )
            # Legacy Q3 resolved-child evidence remains accepted only for the
            # current exact CVM filing; the generic direct-row path covers future quarters.
            identity = filing_identity(candidate.get("url"))
            evidence = {"verified_cvm_filing": list(identity)} if (
                identity and candidate.get("live_cvm")
                and (verified_filing or verified_current)
            ) else {}
            if repaired is not None:
                return {**repaired, **evidence}
            return {
                "status": "skipped",
                "reason": "latest_result_already_ingested",
                **evidence,
                "rows_written": 0,
                "verified_existing_official_q3": verified_current,
                **({"period": period} if candidate.get("live_cvm") and period else {}),
            }
        try:
            published_date = str(candidate.get("published_at") or target_date)[:10]
            raw, resolved_url, resolved_from_html = await _fetch_official_result_candidate(
                candidate, fetcher=fetcher, archive_bucket=archive_bucket,
            )
            text = _pdf_text(raw)
            result = parse_bemobi_result_text(text, published_date=published_date)
            # An alternate transport must never silently substitute another
            # period (particularly previous-year comparative/slide decks).
            if live_rows:
                latest_live = live_rows[0]["expected_period"]
                actual_period = (int(result["period"][2:]), int(result["period"][0]))
                latest_period = (int(latest_live[2:]), int(latest_live[0]))
                if actual_period < latest_period:
                    raise ValueError("Latest live CVM reporting period has not been verified")
            expected_period = candidate.get("expected_period")
            if expected_period and result["period"] != expected_period:
                raise ValueError("CVM filing title and parsed reporting period differ")
            expected_3q26 = resolved_url == CVM_3Q26_RELEASE_URL
            if expected_3q26 and result["period"] != "3Q26":
                raise ValueError(
                    f"Offisiell CVM-reserve inneholdt {result['period']}, forventet 3Q26"
                )
        except Exception as exc:
            errors.append(f"{candidate.get('title')}: {exc}")
            continue

        period = result["period"]
        digest = hashlib.sha256(raw).hexdigest()
        identity = filing_identity(candidate.get("url"))
        artifact = candidate.get("mirror_artifact")
        verified_filing = (
            candidate.get("live_cvm") is True and identity is not None
            and candidate.get("source_code") == "CVM"
            and result["period"] == candidate.get("expected_period")
            and filing_identity(resolved_url) == identity
            and (artifact is None or artifact.get("sha256") == digest)
            and (identity != filing_identity(Q3_RELEASE_URL)
                 or digest == PINNED_Q3_DOCUMENTS["result"]["sha256"])
        )
        resolved_document_id = await _store_resolved_result_document(
            repository,
            candidate=candidate,
            resolved_url=resolved_url,
            payload=raw,
            published_date=published_date,
        )
        if archive_bucket is not None:
            extension = "pdf" if raw.startswith(b"%PDF") else "zip"
            await archive_bytes(
                archive_bucket, raw, source=str(candidate.get("source_code") or "cvm").lower(),
                kind="bemobi-result-release", logical_date=published_date,
                filename=f"bemobi-{period.lower()}-{digest[:12]}.{extension}",
            )
        if not resolved_from_html and resolved_url == str(candidate["url"]):
            await repository.run(
                "UPDATE source_documents SET content_sha256=COALESCE(content_sha256, ?) WHERE id=?",
                (digest, candidate["id"]),
            )
        source_url = resolved_url
        source_name = (
            "CVM" if urlparse(resolved_url).hostname == "www.rad.cvm.gov.br"
            else str(candidate.get("source_code") or "CVM")
        )
        await _upsert_fact(
            repository, fact_type="RESULT", fact_key=period, as_of_date=result["period_end"],
            published_date=published_date, payload=result, source_name=source_name,
            source_url=source_url, source_document_id=int(candidate["id"]),
            quality="OFFICIAL_RESULT_AUTO", notes="Automatisk parsede nøkkeltall fra offentlig Bemobi-resultatdokument.",
        )
        ttm = {
            "period": period,
            "adjusted_net_income_mbrl": result["adjusted_net_income_mbrl"],
            "adjusted_ebitda_mbrl": result["adjusted_ebitda_mbrl"],
            "adjusted_cash_generation_mbrl": result["ebitda_less_capex_mbrl"],
            "source": source_name,
            "source_url": source_url,
        }
        await _upsert_fact(
            repository, fact_type="TTM_QUARTER", fact_key=period, as_of_date=result["period_end"],
            published_date=published_date, payload=ttm, source_name=source_name,
            source_url=source_url, source_document_id=int(candidate["id"]),
            quality="OFFICIAL_RESULT_AUTO", notes="Automatisk oppdatert TTM-kvartal fra offentlig resultatdokument.",
        )

        valuation_anchor = _valuation_anchor_from_result(
            result,
            source_name=source_name,
            source_url=source_url,
        )
        anchor_rows = 0
        if valuation_anchor is not None:
            await _upsert_fact(
                repository,
                fact_type="VALUATION_ANCHOR",
                fact_key=period,
                as_of_date=result["period_end"],
                published_date=published_date,
                payload=valuation_anchor,
                source_name=source_name,
                source_url=source_url,
                source_document_id=int(candidate["id"]),
                quality="OFFICIAL_RESULT_AUTO",
                notes=(
                    "Automatisk oppdatert EV-anker fordi resultatdokumentet eksplisitt oppga "
                    "både EBIT TTM og netto gjeld/netto kontant."
                ),
            )
            anchor_rows = 1

        previous = await repository.first(
            """
            SELECT fact_key, payload_json FROM bemobi_investor_facts
            WHERE fact_type='NEXT_QUARTER' AND fact_key=? LIMIT 1
            """,
            (period,),
        )
        beat_rows = 0
        if previous is not None:
            previous_payload = json.loads(str(previous.get("payload_json") or "{}"))
            estimates = previous_payload.get("estimates") or []
            metrics = []
            actual_by_metric = {
                "revenue_mbrl": result["adjusted_net_revenue_mbrl"],
                "adjusted_net_revenue_mbrl": result["adjusted_net_revenue_mbrl"],
                "adjusted_ebitda_mbrl": result["adjusted_ebitda_mbrl"],
                "adjusted_net_income_mbrl": result["adjusted_net_income_mbrl"],
            }
            for estimate in estimates:
                metric = str(estimate.get("metric") or "")
                if metric in actual_by_metric and estimate.get("value_mbrl") is not None:
                    metrics.append({
                        "metric": metric,
                        "label": estimate.get("label") or metric,
                        "broker": estimate.get("broker"),
                        "source_url": estimate.get("source_url"),
                        "estimate_published_date": estimate.get("published_date"),
                        "estimate": estimate["value_mbrl"],
                        "actual": actual_by_metric[metric],
                    })
            if metrics:
                await _upsert_fact(
                    repository, fact_type="BEAT_MISS", fact_key=period, as_of_date=result["period_end"],
                    published_date=published_date,
                    payload={"period": period, "broker": " / ".join(dict.fromkeys(str(item.get("broker") or "Meglerhus") for item in metrics)), "published_date": published_date, "metrics": metrics},
                    source_name="Offentlige meglerhus + Bemobi/CVM", source_url=source_url,
                    source_document_id=int(candidate["id"]), quality="AUTO_PREVIEW_VS_RESULT",
                    notes="Automatisk sammenligning av lagret offentlig forhåndsestimat mot rapportert resultat.",
                )
                beat_rows = 1

        next_period = _next_period(period)
        await _upsert_fact(
            repository, fact_type="NEXT_QUARTER", fact_key=next_period, as_of_date=target_date,
            published_date=None,
            payload={
                "period": next_period, "report_date": None, "date_quality": "NOT_CONFIRMED",
                "label": "Dato ikke bekreftet av Bemobi", "status": "WAITING_FOR_PUBLIC_ESTIMATES",
                "estimates": [],
                "tracked_metrics": ["Nettoomsetning", "Justert EBITDA", "EBITDA-margin", "Justert resultat", "EPS"],
                "note": "Opprettet automatisk etter siste rapport; rapportdato/estimater fylles fra offentlige kilder når de blir tilgjengelige.",
            },
            source_name="Bemobi IR", source_url=BEMOBI_CALENDAR_URL, source_document_id=None,
            quality="NOT_CONFIRMED", notes="Neste kvartal rulles automatisk etter nytt resultat.",
        )
        return {
            "status": "ok",
            "period": period,
            "next_period": next_period,
            "rows_written": 3 + beat_rows + anchor_rows,
            "valuation_anchor_updated": bool(anchor_rows),
            "resolved_from_html": resolved_from_html,
            "resolved_url": source_url,
            "resolved_source_document_id": resolved_document_id,
            **({"verified_cvm_filing": list(identity)} if verified_filing else {}),
        }

    return {"status": "not_available", "reason": ("live_cvm_result_not_parseable" if live_rows else "result_documents_not_parseable"), "errors": errors[:6], "rows_written": 0}


async def sync_xp_preview(
    repository,
    *,
    target_date: str,
    archive_bucket=None,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Try bounded official XP catalogues; never invent or replace unverified estimates."""
    latest = await repository.first(
        """
        SELECT fact_key, payload_json FROM bemobi_investor_facts
        WHERE fact_type='NEXT_QUARTER'
        ORDER BY COALESCE(as_of_date, published_date, '') DESC, id DESC LIMIT 1
        """
    )
    if latest is None:
        return {"status": "skipped", "reason": "next_quarter_not_initialized", "rows_written": 0}
    expected_period = str(latest["fact_key"])
    # The BMOB3 catalogue sometimes rejects Worker requests. The general,
    # publicly listed XP reports catalogue is a legitimate secondary discovery
    # route. A rejected catalogue must not prevent checking the other one.
    catalogues = (
        XP_BMOB3_REPORTS_URL,
        "https://conteudos.xpi.com.br/acoes/relatorios/",
    )
    errors: list[str] = []
    candidates: list[str] = []
    for catalogue in catalogues:
        try:
            index_raw = await _fetch_bytes(
                catalogue, label="XP reports", max_bytes=MAX_HTML_BYTES, fetcher=fetcher
            )
            parser = _html_parser(_decode_html(index_raw))
            for href, label in parser.links:
                absolute = urljoin(catalogue, href)
                parsed = urlparse(absolute)
                haystack = f"{absolute} {label}".lower()
                if (
                    parsed.scheme == "https"
                    and (parsed.hostname or "").lower() in {
                        "conteudos.xpi.com.br", "www.conteudos.xpi.com.br"
                    }
                    and any(token in haystack for token in ("previa", "prévia", "preview"))
                ):
                    candidates.append(absolute)
        except Exception as exc:  # noqa: BLE001 - optional publisher access
            errors.append(f"{catalogue}: {str(exc)[:180]}")

    for url in list(dict.fromkeys(candidates))[:8]:
        try:
            raw = await _fetch_bytes(
                url, label="XP Bemobi preview", max_bytes=MAX_HTML_BYTES, fetcher=fetcher
            )
            preview = parse_xp_preview_html(_decode_html(raw))
            if preview is None or preview["period"] != expected_period:
                continue
            document_id = await _store_web_document(
                repository, archive_bucket, source_code="XP", url=url, kind="bemobi-preview",
                title=f"XP Bemobi preview {expected_period}", target_date=target_date, payload=raw,
            )
            from bemobi_public_previews import store_public_preview

            written = await store_public_preview(
                repository, latest=latest, preview=preview, broker="XP", url=url,
                document_id=document_id, target_date=target_date,
            )
            return {
                "status": "ok", "period": expected_period,
                "rows_written": int(written), "source_url": url,
            }
        except Exception as exc:  # noqa: BLE001 - continue with other official XP publications
            errors.append(f"{url}: {str(exc)[:180]}")

    if errors:
        # Never report that XP has not published a preview when a publisher
        # access denial means that the catalogue could not be verified.
        reason = "xp_access_denied" if any("HTTP 403" in e for e in errors) else "xp_fetch_failed"
        return {
            "status": "not_available", "reason": reason,
            "error": "; ".join(errors)[:700], "rows_written": 0,
        }
    return {"status": "not_available", "reason": "no_public_preview_for_next_quarter", "rows_written": 0}


async def refresh_bemobi_web(
    repository,
    *,
    target_date: str,
    archive_bucket=None,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Refresh current Bemobi investor facts without destroying last-good data on source drift.

    Official IR ownership/analyst coverage is the critical path. Result documents are taken
    from the already-discovered CVM result feed. MarketScreener and XP are best-effort
    secondary sources; failures there degrade the result but do not remove existing facts.
    """
    ir = await sync_bemobi_ir(
        repository, target_date=target_date, archive_bucket=archive_bucket, fetcher=fetcher
    )
    result = await sync_latest_result_release(
        repository, target_date=target_date, archive_bucket=archive_bucket, fetcher=fetcher
    )
    consensus = await sync_marketscreener_consensus(
        repository, target_date=target_date, archive_bucket=archive_bucket, fetcher=fetcher
    )
    xp = await sync_xp_preview(
        repository, target_date=target_date, archive_bucket=archive_bucket, fetcher=fetcher
    )
    secondary = [result, consensus, xp]
    degraded = any(item.get("status") == "not_available" for item in secondary)
    rows_written = sum(int(item.get("rows_written") or 0) for item in [ir, *secondary])
    return {
        "status": "partial" if degraded else "ok",
        "rows_written": rows_written,
        "ir": ir,
        "result_release": result,
        "consensus": consensus,
        "xp_preview": xp,
        "policy": "official-first-last-good-preserved",
    }
