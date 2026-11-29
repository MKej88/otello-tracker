from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from diagnose_bemobi_five_documents import IDS, PDF_PROBE_IDS, SQL, classify_error, source_metrics, pdf_shape


def test_fixed_scope_and_redaction():
    assert IDS == (7538, 7537, 5282, 1475, 292, 306, 8624)
    assert PDF_PROBE_IDS == {306, 8624}
    assert SQL.lstrip().startswith("SELECT")
    assert classify_error("translation:ValueError: Dokumentet overskrider sikker behandlingsgrense") == {"reason": "max_document_chunks"}
    assert classify_error("value_validation:ValuePreservationError: verdikontroll feilet (8 mangler) secret") == {"reason": "missing_values", "missing_count": 8}
    assert classify_error("translation:WorkersAIError: ai_code=3036; secret") == {"reason": "ai_error", "ai_code": 3036}
    assert classify_error("translation:WorkersAIError: ai_code=9999; secret") == {"reason": "ai_error", "ai_code": None}
    assert classify_error("secret URL") == {"reason": "unknown"}


def test_metrics_detect_document_limit_and_preexisting_chunk_split():
    from bemobi_document_translation import MAX_DOCUMENT_CHUNKS, MAX_CHUNK_CHARACTERS

    # Test the exact current boundary, rather than the retired 40-part limit.
    at_limit = source_metrics("a" * (MAX_DOCUMENT_CHUNKS * MAX_CHUNK_CHARACTERS))
    assert at_limit["chunks"] == MAX_DOCUMENT_CHUNKS
    assert at_limit["chunk_limit"] == MAX_DOCUMENT_CHUNKS
    assert not at_limit["exceeds_limit"]
    over_limit = source_metrics("a" * (MAX_DOCUMENT_CHUNKS * MAX_CHUNK_CHARACTERS + 1))
    assert over_limit["chunks"] == MAX_DOCUMENT_CHUNKS + 1
    assert over_limit["exceeds_limit"]
    # Previously oversized documents must now be within the total safety limit.
    historical = source_metrics("de da do " + "a" * 170000)
    assert historical["chunks"] > 40
    assert not historical["exceeds_limit"]
    # Boundary crosses a financial number even before AI has translated it.
    metrics = source_metrics("a" * 3996 + " 1234567")
    assert metrics["values_lost_by_chunking"] == 1
    assert not metrics["exceeds_limit"]


def test_pdf_shape_distinguishes_padding_nonpadding_and_missing_eof():
    prefix = b"%PDF-1.7\n%%EOF"
    shape = pdf_shape(prefix + b"\x00" * 4096)
    assert shape["pdf_header"] and shape["has_eof"]
    assert shape["tail_bytes"] == 4096
    assert shape["tail_only_padding"] and shape["padding_length_allowed"]
    assert not shape["eof_in_last_2048"]
    assert pdf_shape(prefix + b"x" * 4096)["tail_only_padding"] is False
    assert not pdf_shape(b"html")["has_eof"]
    assert pdf_shape(prefix + b" " * 3000)["prefix_sha256"] == shape["prefix_sha256"]
    assert pdf_shape(b"%PDF-1.7 /AcroForm \n%%EOF")["possible_signature_or_form"]


def test_safe_ai_category_and_http():
    assert classify_error("translation:WorkersAIError: ai_category=timeout; ai_code=0; ai_http=503") == {
        "reason": "ai_error", "ai_code": None, "ai_category": "timeout", "ai_http": 503}
    assert classify_error("translation:WorkersAIError: ai_category=private_text; ai_code=0; ai_http=0") == {
        "reason": "ai_error", "ai_code": None}
