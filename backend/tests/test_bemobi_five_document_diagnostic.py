from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from diagnose_bemobi_five_documents import IDS, IR_IDS, PDF_PROBE_IDS, SQL, classify_error, source_metrics, pdf_shape, compare_pdf_sources


def test_fixed_scope_and_redaction():
    assert IDS == (7538, 7537, 5282, 1475, 292, 306, 8624, 287, 301, 7536, 298, 311, 297, 8702, 8703)
    assert IR_IDS == {8702, 8703}
    assert PDF_PROBE_IDS == {306, 8624}
    assert SQL.lstrip().startswith("SELECT")
    assert classify_error("translation:ValueError: Dokumentet overskrider sikker behandlingsgrense") == {"reason": "max_document_chunks"}
    assert classify_error("value_validation:ValuePreservationError: verdikontroll feilet (8 mangler) secret") == {"reason": "missing_values", "missing_count": 8}
    assert classify_error("translation:WorkersAIError: ai_code=3036; secret") == {"reason": "ai_error", "ai_code": 3036}
    assert classify_error("translation:WorkersAIError: ai_code=9999; secret") == {"reason": "ai_error", "ai_code": None}
    assert classify_error("secret URL") == {"reason": "unknown"}
    assert classify_error("value_validation:ValueError: Finansielle tabellrader kunne ikke verifiseres") == {"reason": "financial_rows_unverified"}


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


def test_comparison_distinguishes_metadata_and_content():
    from bemobi_document_translation import render_norwegian_pdf
    original = render_norwegian_pdf("Tittel", "2026-11-13", "A companhia tem 123 ações.")
    changed = render_norwegian_pdf("Tittel", "2026-11-13", "A companhia tem 999 ações.")
    equal = compare_pdf_sources(original+b"\0"*3000, original+b"\0"*3000+b"meta", render=False)
    assert equal["strict_parse"] and equal["page_text_equal"]
    assert equal["decoded_page_streams_equal"]
    assert equal["values_missing_left_to_right"] == 0
    assert equal["rendered_pages_equal"] is None
    different = compare_pdf_sources(original, changed, render=False)
    assert different["strict_parse"] and not different["page_text_equal"]
    assert not different["decoded_page_streams_equal"]
    assert different["values_missing_left_to_right"] > 0
    assert different["values_missing_right_to_left"] > 0


def test_trailer_id_only_is_strictly_bounded():
    from diagnose_bemobi_five_documents import _trailer_id_spans
    a = b"%PDF-1.4\ntrailer\n<< /ID [<1234><5678>] >>\n%%EOF"
    b = a.replace(b"1234", b"abcd")
    assert _trailer_id_spans(a)
    assert compare_pdf_sources(a, b, render=False)["differences_only_in_trailer_id"]
    assert not compare_pdf_sources(a, b.replace(b"1.4", b"1.5"), render=False)["differences_only_in_trailer_id"]


def test_empty_mapping_content_stream_still_hashes_decoded_bytes():
    from diagnose_bemobi_five_documents import _pdf_content
    from bemobi_document_translation import render_norwegian_pdf
    import hashlib
    import io
    from pypdf import PdfReader

    raw = render_norwegian_pdf("Tittel", "2026-11-13", "A companhia tem 123 ações.")
    stream = PdfReader(io.BytesIO(raw), strict=True).pages[0].get_contents()
    assert stream is not None
    decoded = stream.get_data()
    assert decoded
    assert _pdf_content(raw)["contents"] == [hashlib.sha256(decoded).hexdigest()]


def test_attribution_does_not_confuse_page_content_with_metadata():
    import io
    from pypdf import PdfWriter
    from diagnose_bemobi_five_documents import byte_diff_attribution
    from bemobi_document_translation import render_norwegian_pdf
    from pypdf import PdfReader

    original = render_norwegian_pdf("Tittel", "2026-11-13", "A companhia tem 123 ações.")
    writer = PdfWriter()
    writer.append_pages_from_reader(PdfReader(io.BytesIO(original)))
    writer.add_metadata({"/CreationDate": "D:20261113000000Z"})
    buffer = io.BytesIO()
    writer.write(buffer)
    left = buffer.getvalue()
    # pypdf serializes ":" as the legal PDF octal escape \072.
    assert PdfReader(io.BytesIO(left)).metadata["/CreationDate"] == "D:20261113000000Z"
    assert left.count(b"20261113000000Z") == 1
    right = left.replace(b"20261113000000Z", b"20261114000000Z")
    assert PdfReader(io.BytesIO(right)).metadata["/CreationDate"] == "D:20261114000000Z"
    result = byte_diff_attribution(left, right)
    assert result["available"]
    assert result["counts"]["info_date"] == 1
    assert result["only_literal_dates_and_trailer_ids"]
    assert b"/Producer (pypdf)" in right
    altered = right.replace(b"/Producer (pypdf)", b"/Producer (qypdf)", 1)
    result = byte_diff_attribution(left, altered)
    assert result["available"] and result["counts"]["info_other"] == 1
    assert not result["only_literal_dates_and_trailer_ids"]


def test_metrics_report_recognized_financial_rows_without_content():
    metrics = source_metrics("Receita 100 200\nCustos (30) (40)\nTexto da companhia")
    assert metrics["financial_table_parts"] == 1
    assert metrics["financial_table_rows"] == 2
    assert metrics["values_lost_by_chunking"] == 0


def test_collect_includes_exhausted_ir_metadata_without_persisting_ir_url(tmp_path, monkeypatch, capsys):
    import json
    import diagnose_bemobi_five_documents as diag

    calls = []
    def query(sql, params):
        calls.append(params)
        source, document_id = params
        return {"results": [{"document_id": document_id, "source": source,
                             "delivery": "2026-11-20", "status": "FAILED", "attempts": 3,
                             "url": "private-source-url",
                             "error": "value_validation:ValuePreservationError: verdikontroll feilet (2 mangler) secret"}]}

    monkeypatch.setattr(diag, "d1_client", lambda _: query)
    diag.collect(tmp_path)
    assert ("BEMOBI_IR", 8702) in calls and ("BEMOBI_IR", 8703) in calls
    assert ("CVM", 298) in calls and ("CVM", 7536) in calls
    rows = json.loads((tmp_path / "rows.json").read_text())
    assert {row["document_id"] for row in rows} == set(IDS) - IR_IDS
    output = capsys.readouterr().out
    assert "ir_metadata_only" in output and "missing_count" in output
    assert "private-source-url" not in output and "secret" not in output
