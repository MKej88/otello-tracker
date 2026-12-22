from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from diagnose_bemobi_five_documents import IDS, IR_IDS, PDF_PROBE_IDS, SQL, classify_error, source_metrics, pdf_shape, compare_pdf_sources


def test_source_252_workflow_modes_fail_closed_and_only_report_counts(tmp_path, monkeypatch, capsys):
    import hashlib
    import json

    import pytest
    import diagnose_bemobi_five_documents as diag
    from bemobi_translation_mirror import manifest_key, official_urls, pdf_key

    identity = ("1413515", "938227", "1")
    url = official_urls(identity)[0]
    raw = b"%PDF-synthetic\n%%EOF"
    digest = hashlib.sha256(raw).hexdigest()
    document = {"url": url, "delivery": "2025-08-14", "digest": digest}
    fields = ["BEMOBI MOBILE TECH S.A.", "025500", "Comunicado", "Aviso", "Documento",
              "14/08/2025", "14/08/2025", "Ativo", "", "PT",
              "OpenDownloadDocumentos('938227','1','1413515','IPE')", "Documento"]
    key = pdf_key(identity, digest)
    manifest = {
        "schema": 1, "cvm_code": "25500", "identity": list(identity), "delivery": "2025-08-14",
        "listing": {"d": {"temErro": False, "dados": "$&".join(fields)}},
        "artifact": {"url": url, "sha256": digest, "bytes": len(raw), "key": key},
    }
    sent = []

    def query(sql, params):
        assert sql.lstrip().startswith("SELECT") and "sd.id=252" in sql and params == ()
        return {"results": [document]}

    def download(object_key, path):
        sent.append(object_key)
        content = {manifest_key(identity): json.dumps(manifest).encode(), key: raw}
        path.write_bytes(content[object_key])

    monkeypatch.setattr(diag, "d1_client", lambda _: query)
    monkeypatch.setattr(diag, "r2_downloader", lambda: download)
    diag.main(["collect-252", str(tmp_path)])
    diag.main(["read-r2-252", str(tmp_path)])
    assert sent == [manifest_key(identity), key]

    for second_suffix, expected in (("\u00a0:", 1), (" ;", 0), (":", 1)):
        part = f"Receita :  -100  18,50\nReceita{second_suffix}  (100)  25,00\n"
        chunks = ["z" * 3500] * 56
        chunks[29] = part + "z" * (3500 - len(part))
        chunks[-1] += "z" * (196350 - len("\n\n".join(chunks)))
        source = "\n\n".join(chunks)
        assert len(source) == 196350 and len(diag.stable_chunks(source)) == 56
        monkeypatch.setattr(diag, "extract_pdf_text", lambda _: source)
        diag.main(["diagnose-252", str(tmp_path)])
        assert json.loads(capsys.readouterr().out) == {
            "document_id": 252, "slot": 30, "parser_branch_possible": expected > 0,
            "matching_fragment_groups": expected,
        }

    monkeypatch.setattr(diag, "extract_pdf_text", lambda _: "Receita 100")
    with pytest.raises(SystemExit, match="unexpected_split"):
        diag.diagnose_252(tmp_path)

    manifest["identity"] = ["1413515", "938227", "2"]
    with pytest.raises(SystemExit, match="mirror_unverified"):
        diag.read_r2_252(tmp_path)
    manifest["identity"] = list(identity)
    document["digest"] = "a" * 64
    diag.collect_252(tmp_path)
    with pytest.raises(SystemExit, match="attempt_hash_mismatch"):
        diag.read_r2_252(tmp_path)
    with pytest.raises(SystemExit, match="attempt_hash_mismatch"):
        diag.diagnose_252(tmp_path)

    document["url"] = official_urls(("1413515", "938227", "2"))[0]
    with pytest.raises(SystemExit, match="identity_or_delivery_mismatch"):
        diag.collect_252(tmp_path)
    assert capsys.readouterr().out == ""


def test_source_252_workflow_change_only_routes_live_checks_manually():
    from select_bemobi_diagnostics import SOURCE_252_SCOPE, select

    assert not any(select("push", changed=SOURCE_252_SCOPE).values())
    assert select("pull_request", changed=SOURCE_252_SCOPE)["five"]
    assert select("workflow_dispatch", "fem-dokumenter")["five"]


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
    # Legacy split crosses a financial number; repaired split must preserve it.
    metrics = source_metrics("a" * 3996 + " 1234567")
    assert metrics["legacy_values_lost_by_chunking"] == 1
    assert metrics["values_lost_by_chunking"] == 0
    assert metrics["ordered_source_values_preserved"]
    assert metrics["chunk_repair_used"]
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
    monkeypatch.setattr(diag, "collect_failure_queue", lambda *_: None)
    diag.collect(tmp_path)
    assert ("BEMOBI_IR", 8702) in calls and ("BEMOBI_IR", 8703) in calls
    assert ("CVM", 298) in calls and ("CVM", 7536) in calls
    rows = json.loads((tmp_path / "rows.json").read_text())
    assert {row["document_id"] for row in rows} == set(IDS) - IR_IDS
    output = capsys.readouterr().out
    assert "ir_metadata_only" in output and "missing_count" in output
    assert "private-source-url" not in output and "secret" not in output


def test_ir_record_requires_exact_validated_feed_identity():
    from diagnose_bemobi_five_documents import ir_record, IR_SNAPSHOT_SQL
    from bemobi_ir_translation_intake import official_identity, DOCUMENT_TYPE
    from bemobi_ir_news import COMPANY_ID, STATE_KEY
    record = {"id": "test-official-id", "date": "2026-11-12",
              "url": f"https://filemanager-cdn.mziq.com/published/{COMPANY_ID}/07bc1843-1482-4adb-835a-8e435eb25c44"}
    row = {"document_id": 8702, "delivery": record["date"], "url": record["url"],
           "external_id": official_identity(record), "document_type": DOCUMENT_TYPE}
    def query(sql, params):
        assert sql == IR_SNAPSHOT_SQL
        assert params == (STATE_KEY, record["date"], record["url"])
        return {"results": [record]}
    item = ir_record(row, query)
    assert item == {"document_id": 8702, "record": record, "external_id": official_identity(record)}
    assert ir_record({**row, "external_id": "wrong"}, query) is None
    assert ir_record({**row, "document_type": "CVM_IPE_METADATA"}, query) is None
    assert ir_record(row, lambda *_: {"results": [record, record]}) is None
    assert ir_record(row, lambda *_: {"results": []}) is None
    foreign = {**record, "url": "https://example.com/a.pdf"}
    assert ir_record({**row, "url": foreign["url"]}, lambda *_: {"results": [foreign]}) is None


def test_ir_pdf_download_is_bounded_and_identity_checked():
    import io
    import pytest
    from diagnose_bemobi_five_documents import diagnose_ir
    from bemobi_document_translation import render_norwegian_pdf
    from bemobi_ir_translation_intake import official_identity
    from bemobi_ir_news import COMPANY_ID
    record = {"id": "test-official-id", "date": "2026-11-12",
              "url": f"https://filemanager-cdn.mziq.com/published/{COMPANY_ID}/07bc1843-1482-4adb-835a-8e435eb25c44"}
    item = {"document_id": 8702, "record": record, "external_id": official_identity(record)}
    raw = render_norwegian_pdf("Test", "2026-11-12", "A companhia tem 123 ações.")
    class Response(io.BytesIO):
        status = 200
        def __init__(self, content, url):
            super().__init__(content)
            self.url = url
        def geturl(self):
            return self.url
    class Opener:
        def __init__(self, redirected=False):
            self.calls = []
            self.redirected = redirected
        def open(self, req, timeout):
            self.calls.append(req.full_url)
            return Response(raw, "https://example.com/a.pdf" if self.redirected else req.full_url)
    opener = Opener()
    result = diagnose_ir(item, opener)
    assert result["original"] == "verified_ir_snapshot_pdf"
    assert result["pages"] >= 1
    assert result["values_lost_by_chunking"] == 0
    assert opener.calls == [record["url"]]
    assert diagnose_ir(item, Opener(redirected=True)) == {"original": "ir_pdf_not_verified"}
    with pytest.raises(ValueError, match="Ubekreftet IR-identitet"):
        diagnose_ir({**item, "external_id": "wrong"}, opener)


def test_value_history_is_bounded_and_redacted(capsys):
    import json
    from diagnose_bemobi_five_documents import VALUE_FAILURE_IDS, VALUE_HISTORY_SQL, collect_value_history
    calls = []
    def query(sql, params):
        calls.append(params)
        assert sql == VALUE_HISTORY_SQL
        document_id = params[0]
        return {"results": [{"run_id": 123, "started_at": "2026-11-30T08:30:00Z",
                            "trace": json.dumps({"document_id": document_id, "outcome": "error",
                                "value_failed_chunk": "chunk-0002-1-2", "value_missing_count": 2,
                                "value_missing_kinds": {"currency": 1, "other": 1, "secret": "private"},
                                "protected_value_leaf_attempts": 1, "raw_response": "private",
                                "ai_error": "private"})}]}
    collect_value_history(query)
    assert calls == [(i,) for i in VALUE_FAILURE_IDS]
    output = capsys.readouterr().out
    assert "private" not in output
    assert "chunk-0002-1-2" in output and "protected_value_leaf_attempts" in output
    assert len(output.splitlines()) == 3


def test_value_history_rejects_arbitrary_chunk_and_counts():
    from diagnose_bemobi_five_documents import safe_failure_trace
    row = {"run_id": 10, "trace": {"document_id": 292, "outcome": "error",
                                  "value_failed_chunk": "secret URL", "value_missing_count": -1,
                                  "ai_provider_calls": True, "value_missing_kinds": {"date": "private"}}}
    result = safe_failure_trace(row, 292)
    assert result == {"document_id": 292, "history": "failed_attempt", "run_id": 10,
                      "value_missing_kinds": {}}
    assert safe_failure_trace(row, 287) is None


def test_marker_diagnostic_distinguishes_order_rows_and_unmasked_values():
    from diagnose_bemobi_five_documents import marker_diagnostic
    from bemobi_document_translation import _protected_value_input
    original = "Receita R$ 123,45 e 12,5 %\nCustos 99"
    masked, _ = _protected_value_input(original)
    good = marker_diagnostic(original, masked)
    assert good["marker_rows_equal"] and good["restored_values_equal"]
    assert good["markers_expected"] == 3 and good["markers_missing"] == 0
    collapsed = marker_diagnostic(original, masked.replace("\n", " "))
    assert collapsed["marker_order_equal"] and not collapsed["marker_rows_equal"]
    missing = marker_diagnostic(original, masked.replace("ZXQVALUEAAAAQXZ", "999"))
    assert missing["markers_missing"] == 1 and missing["unmasked_values"] == 1
    assert not missing["restoration_possible"]


def test_replay_leaf_follows_exact_split_path(monkeypatch):
    import bemobi_native_value_replay as diag
    original = "Receita R$ 123,45 e 12,5 %. " * 120
    chunks = diag.stable_chunks(original)
    first = diag._split_for_value_recovery(chunks[0][1])[0]
    second = diag._split_for_value_recovery(first)[0]
    monkeypatch.setattr(diag, "REPLAY_PARTS", {292: ("chunk-0001-1-1", len(original), len(chunks))})
    assert diag.replay_leaf(292, original) == second
    assert diag.replay_leaf(292, original + "x") is None


def test_replay_one_uses_single_model_call_and_redacts_response():
    import asyncio
    from diagnose_bemobi_five_documents import replay_one
    class Provider:
        calls = 0
        async def complete(self, instruction, text):
            self.calls += 1
            assert "123,45" not in text
            return text.replace("Receita", "Inntekt")
    provider = Provider()
    result = asyncio.run(replay_one(provider, "Receita R$ 123,45"))
    assert provider.calls == 1 and result["accepted"]
    assert "123,45" not in str(result)


def test_native_replay_results_are_read_only_and_redacted(capsys):
    import json
    from diagnose_bemobi_five_documents import collect_native_replay
    from bemobi_native_value_replay import PREFIX
    calls = []
    def query(sql, params):
        assert sql == "SELECT value FROM runtime_state WHERE key=?"
        calls.append(params[0])
        return {"results": [{"value": json.dumps({"replay": "model_response", "accepted": False,
                "markers_missing": 2, "raw_response": "private secret", "http": "secret"})}]}
    collect_native_replay(query)
    assert calls == [PREFIX + str(i) for i in (292, 287, 7536)]
    output = capsys.readouterr().out
    assert "private" not in output and "secret" not in output
    assert output.count('"markers_missing": 2') == 3


def test_immutable_diagnostics_allowlist_and_r2_credential_isolation():
    from diagnose_bemobi_five_documents import safe_failure_trace, r2_download_env
    import pytest

    trace = {"document_id": 292, "outcome": "error", "immutable_row_attempts": 1,
             "immutable_row_recovered": 0, "immutable_row_rejection": "key_mismatch"}
    result = safe_failure_trace({"trace": trace}, 292)
    assert result["immutable_row_attempts"] == 1
    assert result["immutable_row_recovered"] == 0
    assert result["immutable_row_rejection"] == "key_mismatch"
    trace["immutable_row_rejection"] = "private provider output"
    assert "immutable_row_rejection" not in safe_failure_trace({"trace": trace}, 292)
    env = {"CLOUDFLARE_READ_TOKEN": "d1", "CLOUDFLARE_R2_READ_TOKEN": "r2", "PATH": "/bin"}
    assert r2_download_env(env) == {"CLOUDFLARE_API_TOKEN": "r2", "PATH": "/bin"}
    assert env["CLOUDFLARE_READ_TOKEN"] == "d1"
    assert r2_download_env({"CLOUDFLARE_API_TOKEN": "existing-read", "CLOUDFLARE_R2_READ_TOKEN": ""}) == {
        "CLOUDFLARE_API_TOKEN": "existing-read",
    }
    with pytest.raises(ValueError):
        r2_download_env({})


def test_collect_immutable_replay_uses_separate_keys_and_redacts(capsys):
    import json
    from diagnose_bemobi_five_documents import collect_immutable_replay
    from bemobi_native_value_replay import IMMUTABLE_PREFIX
    keys = []
    def query(sql, params):
        keys.append(params[0])
        return {"results": [{"value": json.dumps({"replay": "immutable_row_result",
            "accepted": False, "calls": 1, "immutable_row_rejection": "invalid_json",
            "raw_response": "private"})}]}
    collect_immutable_replay(query)
    assert keys == [IMMUTABLE_PREFIX + str(i) for i in (292, 287, 7536)]
    out = capsys.readouterr().out
    assert '"immutable_replay"' in out and '"invalid_json"' in out
    assert "private" not in out


def test_collect_previous_immutable_replay_preserves_versioned_evidence(capsys):
    import json
    from diagnose_bemobi_five_documents import collect_immutable_replay
    from bemobi_native_value_replay import IMMUTABLE_PREVIOUS_PREFIX
    keys = []
    def query(sql, params):
        assert sql == "SELECT value FROM runtime_state WHERE key=?"
        keys.append(params[0])
        return {"results": [{"value": json.dumps({"replay": "immutable_row_result",
            "accepted": False, "immutable_row_rejection": "invalid_json"})}]}
    collect_immutable_replay(query, prefix=IMMUTABLE_PREVIOUS_PREFIX, label="immutable_replay_previous")
    assert keys == [IMMUTABLE_PREVIOUS_PREFIX + str(i) for i in (292, 287, 7536)]
    assert capsys.readouterr().out.count('"immutable_replay_previous"') == 3


def test_collect_fragment_replay_only_two_ids_and_safe_reason(capsys):
    import json
    from diagnose_bemobi_five_documents import collect_immutable_replay
    from bemobi_native_value_replay import FRAGMENT_PREFIX
    keys = []
    def query(sql, params):
        keys.append(params[0])
        return {"results":[{"value":json.dumps({"replay":"immutable_row_result",
            "accepted":False,"immutable_row_rejection":"fragment_nonalpha_edge",
            "raw_response":"private"})}]}
    collect_immutable_replay(query,prefix=FRAGMENT_PREFIX,label="fragment_replay",ids=(287,7536))
    assert keys == [FRAGMENT_PREFIX+str(i) for i in (287,7536)]
    output = capsys.readouterr().out
    assert output.count('"fragment_nonalpha_edge"') == 2 and "private" not in output


def test_whole_failure_queue_has_complete_counts_and_safe_history(tmp_path,capsys):
    import json
    import sqlite3
    import diagnose_bemobi_five_documents as diag

    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.executescript("""
    CREATE TABLE sources(id INTEGER,code TEXT);
    INSERT INTO sources VALUES(1,'CVM'),(2,'BEMOBI_IR'),(3,'OTHER');
    CREATE TABLE source_documents(id INTEGER,source_id INTEGER,translation_status TEXT,
      translation_attempts INTEGER,translation_error TEXT,translation_processed_at TEXT,
      published_at TEXT,url TEXT,document_type TEXT,metadata_json TEXT);
    CREATE TABLE job_runs(id INTEGER,job_name TEXT,started_at TEXT,metadata_json TEXT);
    """)
    url=("https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?"
         "CodigoInstituicao=1&descTipo=IPE&numProtocolo=1&numSequencia=2&numVersao=1")
    def add(doc,source,status,attempts,error,metadata='{"is_latest_version":1}'):
        db.execute("INSERT INTO source_documents VALUES(?,?,?,?,?,NULL,date('now'),?,'CVM_IPE_METADATA',?)",
                   (doc,source,status,attempts,error,url,metadata))
    add(292,1,"FAILED",3,"verdikontroll feilet (2 mangler) private error")
    add(294,1,"FAILED",3,"Finansielle tabellrader kunne ikke verifiseres")
    add(296,1,"FAILED",4,"Maksimalt antall behandlingsforsøk etter avbrutt kjøring")
    add(8702,2,"FAILED",2,"verdikontroll feilet (1 mangler)")
    add(250,1,"PENDING",2,"private error")
    add(251,1,"PROCESSING",1,None)
    add(252,1,"READY",1,None)
    add(253,1,"PENDING",0,None)
    add(254,3,"FAILED",3,"excluded")
    meta={"steps":{"bemobi_translation":{"diagnostics":[{"document_id":294,"outcome":"error",
        "immutable_row_rejection":"fragment_digit","raw_response":"private trace"}]}}}
    db.execute("INSERT INTO job_runs VALUES(1,'cloudflare_fast_refresh',strftime('%Y-%m-%dT%H:%M:%fZ','now'),?)",
               (json.dumps(meta),))
    def query(sql,params):
        assert sql.lstrip().startswith(("SELECT","WITH"))
        return {"results":[dict(row) for row in db.execute(sql,params)]}
    details=diag.collect_failure_queue(tmp_path,query)
    records=[json.loads(line) for line in capsys.readouterr().out.splitlines()]
    summary=records[0]
    assert summary["complete"] is True and summary["detail_rows"]==6
    assert summary["failure_queue_summary"]["failed"]==4
    assert summary["failure_queue_summary"]["exhausted"]==3
    assert summary["failure_queue_summary"]["pending"]==2
    assert summary["failure_queue_summary"]["retry_pending"]==1
    assert summary["failure_queue_summary"]["stale_processing"]==1
    assert summary["failed_by_next_review"]=={"financial_rows":1,"investigate_interruption":1,
        "ordinary_queue":1,"value_preservation":1}
    assert {row["document_id"] for row in details}=={292,294,296,8702,250,251}
    assert any(row.get("failure_queue_history",{}).get("immutable_row_rejection")=="fragment_digit"
               for row in records if isinstance(row.get("failure_queue_history"),dict))
    assert "private" not in json.dumps(records) and url not in json.dumps(records)
    assert {row["document_id"] for row in diag.load_queue_originals(tmp_path)}=={294,296}
    db.close()


def test_whole_queue_marks_truncation_and_rejects_extra_foreign_original(tmp_path,monkeypatch,capsys):
    import json
    import pytest
    import diagnose_bemobi_five_documents as diag
    monkeypatch.setattr(diag,"MAX_QUEUE_DETAILS",1)
    def query(sql,params):
        if sql==diag.QUEUE_TOTALS_SQL:
            return {"results":[{"source":"CVM","status":"FAILED","total":2,"exhausted":2,
                                "retry_pending":0,"stale_processing":0}]}
        if sql==diag.QUEUE_DETAILS_SQL:
            return {"results":[{"document_id":999,"source":"CVM","status":"FAILED","queue_total":2,
                "attempts":3,"error":"private","version":"latest","retry_state":"exhausted",
                "delivery":"2026-09-01","url":"https://example.invalid/private","document_type":"CVM_IPE_METADATA"}]}
        raise RuntimeError("history unavailable")
    diag.collect_failure_queue(tmp_path,query)
    output=capsys.readouterr().out
    assert '"complete": false' in output and '"failure_queue_history": "unavailable"' in output
    assert "private" not in output
    assert diag.load_queue_originals(tmp_path)==[]
    (tmp_path/"queue-originals.json").write_text(json.dumps([{"document_id":999,
        "delivery":"2026-09-01","url":"https://example.invalid/private"}]))
    with pytest.raises(ValueError):
        diag.load_queue_originals(tmp_path)


def test_source_metrics_report_repair_before_translation():
    from bemobi_document_translation import MAX_CHUNK_CHARACTERS
    prefix = "A " * ((MAX_CHUNK_CHARACTERS - 4)//2)
    original = prefix + "R$ 123,45 e receita."
    metrics = source_metrics(original)
    assert metrics["legacy_values_lost_by_chunking"] == 1
    assert metrics["values_lost_by_chunking"] == 0
    assert metrics["ordered_source_values_preserved"]
    assert metrics["chunk_repair_used"]


def test_campaign_evidence_uses_actual_guard_and_redacts(capsys):
    import json
    import sqlite3
    import diagnose_bemobi_five_documents as diag

    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.executescript("""
      CREATE TABLE sources(id INTEGER,code TEXT);
      INSERT INTO sources VALUES(1,'CVM');
      CREATE TABLE source_documents(id INTEGER,source_id INTEGER,document_type TEXT,
        translation_status TEXT,translation_attempts INTEGER,translation_processed_at TEXT,
        translation_error TEXT,published_at TEXT,metadata_json TEXT,
        url TEXT,external_id TEXT,content_sha256 TEXT,translated_pdf_key TEXT);
      CREATE TABLE job_runs(id INTEGER,job_name TEXT,started_at TEXT,metadata_json TEXT);
    """)
    for doc,meta in [(230,{"is_latest_version":1,"translation_attempt_policy":diag.TRANSLATION_ATTEMPT_POLICY}),
                     (250,{"is_latest_version":1}),
                     (254,{"is_latest_version":1,"translation_numeric_recovery_v1":{"private":"secret"}})]:
        db.execute("INSERT INTO source_documents VALUES(?,1,'CVM_IPE_METADATA','FAILED',3,"
                   "strftime('%Y-%m-%dT%H:%M:%fZ','now'),'verdikontroll feilet (1 mangler)',date('now'),?,"
                   "'https://example.invalid/private','private',NULL,NULL)",
                   (doc,json.dumps(meta)))
    for run,campaign in [(1,{"status":"no_verified_candidate","secret":"private"}),
                         (2,{"status":"requeued","document_id":250}),
                         (3,{"status":"secret arbitrary raw output"})]:
        meta={"steps":{"bemobi_translation":{"selected":0,"failed":0,"ai_probe":{"status":"not_run"},
              "numeric_recovery_campaign":campaign}}}
        db.execute("INSERT INTO job_runs VALUES(?,'cloudflare_fast_refresh',"
                   "strftime('%Y-%m-%dT%H:%M:%fZ','now'),?)",(run,json.dumps(meta)))
    def query(sql,params):
        assert sql.lstrip().startswith(("SELECT","WITH"))
        return {"results":[dict(row) for row in db.execute(sql,params)]}
    diag.collect_campaign_evidence(query)
    out=capsys.readouterr().out
    records=[json.loads(line) for line in out.splitlines()]
    eligibility=next(r["campaign_eligibility"] for r in records if "campaign_eligibility" in r)
    assert records[0]["campaign_exact_select"]=={"count":1,"document_ids":[250]}
    assert records[1]["campaign_idle"]=={"idle":True}
    assert eligibility["eligible_count"]==1
    assert eligibility["idle"] is True and eligibility["marked_count"]==1
    assert [x["document_id"] for x in eligibility["documents"] if x["eligible"]]==[250]
    assert records[-1]["campaign_run_summary"]=={
        "no_verified_candidate":1,"requeued":1,"not_reported":1}
    assert "secret" not in out and "private" not in out
    db.close()


def test_audit_mirror_authenticates_both_files_before_using_normalized_pdf(tmp_path):
    import json
    import pytest
    import diagnose_bemobi_five_documents as diag
    from bemobi_cvm_padding_normalization import build_manifest
    from bemobi_translation_mirror import manifest_key, official_urls
    from test_bemobi_7540_normalization import sample_pdf
    from test_bemobi_translation_mirror import IDENTITY, DELIVERY, fixture

    padded = sample_pdf() + b"\0" * 31167
    manifest, processing = build_manifest(
        IDENTITY, DELIVERY, fixture()["listing"], padded + b"canonical", padded)
    key = manifest_key(IDENTITY)
    files = {key: json.dumps(manifest).encode(),
             manifest["original"]["key"]: padded, manifest["processing"]["key"]: processing}
    reads = []

    def download(name, path):
        reads.append(name)
        path.write_bytes(files[name])

    assert PDF_PROBE_IDS <= set(diag.READY_AUDIT_IDS)
    for doc in PDF_PROBE_IDS:
        row = {"document_id": doc, "url": official_urls(IDENTITY)[0], "delivery": DELIVERY}
        diag.verify_audit_mirror(row, tmp_path, download)
        local = tmp_path / str(doc)
        assert (local / "original.pdf").read_bytes() == padded
        assert diag.audit_source_bytes(local, doc) == processing != padded
        for role in ("original", "processing"):
            name = manifest[role]["key"]
            original = files[name]
            files[name] = original[:-1] + b"X"
            with pytest.raises(ValueError):
                diag.verify_audit_mirror(row, tmp_path, download)
            files[name] = original
        reads.clear()
        with pytest.raises(ValueError):
            diag.verify_audit_mirror({**row, "delivery": "2025-01-01"}, tmp_path, download)
        assert reads == [key]

    manifest["processing"]["key"] = "other.pdf"
    files[key] = json.dumps(manifest).encode()
    reads.clear()
    with pytest.raises(ValueError):
        diag.verify_audit_mirror(row, tmp_path, download)
    assert reads == [key]


def test_official_probe_checks_both_archived_files_before_pdf_audit(tmp_path, monkeypatch, capsys):
    import json
    import diagnose_bemobi_five_documents as diag
    from test_bemobi_7540_normalization import sample_pdf

    processing = sample_pdf()
    padded = processing + b"\0" * 31167
    local = tmp_path / "306"
    local.mkdir()
    (local / "verified").touch()
    (tmp_path / "rows.json").write_text(json.dumps([{"document_id": 306}]))
    monkeypatch.setattr(diag, "build_document", lambda *a, **kw: ({"schema": 2}, padded))
    monkeypatch.setattr("bemobi_cvm_padding_normalization.processing_copy", lambda *a: processing)
    seen = []
    monkeypatch.setattr(diag, "audit_ready_original", lambda *args: seen.append(args[-1]))
    for bad in ("original", "processing", None):
        (local / "original.pdf").write_bytes(b"changed" if bad == "original" else padded)
        (local / "processing.pdf").write_bytes(b"changed" if bad == "processing" else processing)
        diag.diagnose(tmp_path)
        result = json.loads(capsys.readouterr().out.splitlines()[0])
        assert result["r2_matches_official_original"] is (bad != "original")
        assert result["r2_matches_official_processing"] is (bad != "processing")
        assert seen == ([] if bad else [processing])


def test_ready_pdf_readback_checks_body_numbers_and_original_digest():
    import hashlib
    from bemobi_document_translation import render_norwegian_pdf, translated_object_key
    from diagnose_bemobi_five_documents import verify_ready_pdf
    # Use the simple renderer for the fixture and treat all of its text as the source.
    original = render_norwegian_pdf("Original", "2026-11-12", "A companhia tem 100 ações e 100 ações.")
    from bemobi_document_translation import extract_pdf_text
    source = extract_pdf_text(original)
    body = source.replace("A companhia tem", "Selskapet har").replace("ações", "aksjer")
    row={"document_id":292,"key":translated_object_key(hashlib.sha256(original).hexdigest()),
         "title":"Norsk tittel","summary":"Selskapet har 100 aksjer og 100 aksjer.","summary_ready":True,
         "delivery":"2026-11-12"}
    translated=render_norwegian_pdf(row["title"],row["delivery"],body)
    result=verify_ready_pdf(row,original,translated)
    assert result["status"]=="structural_and_numeric_verified"
    assert result["numeric_occurrences_match"] is True
    bad=render_norwegian_pdf(row["title"],row["delivery"],body.replace("100", "999",1))
    assert verify_ready_pdf(row,original,bad)["numeric_occurrences_match"] is False
    assert verify_ready_pdf({**row,"key":translated_object_key("b"*64)},original,translated)["source_identity"] is False
    assert verify_ready_pdf(row,original,b"not PDF")["pdf_opened"] is False


def test_quarter_ordinal_evidence_is_supplementary_and_requires_every_other_value():
    from diagnose_bemobi_five_documents import quarter_ordinal_evidence, numeric_occurrences_match

    for quarter in (1, 3, 4):
        source = f"100 {quarter}º Trimestre 2026 30/11/2026"
        body = f"100 {quarter}. kvartal\n2026 30/11/2026"
        assert not numeric_occurrences_match(source, body)
        assert quarter_ordinal_evidence(source, body)
        for changed in (body.replace("100", "101"), body.replace("2026", "2025"),
                        body.replace(f"{quarter}.", "2."), body + " 100", body[4:],
                        body.replace("kvartal", "måned")):
            assert not quarter_ordinal_evidence(source, changed)
        assert not quarter_ordinal_evidence("0," + source[4:], body[4:])


def test_checkpoint_attribution_distinguishes_translation_and_rendering():
    import hashlib
    import json
    from bemobi_document_translation import render_norwegian_pdf, translated_object_key
    from diagnose_bemobi_five_documents import ready_checkpoint_identity, checkpoint_attribution
    source="Receita 100 100 200"
    row={"key":translated_object_key("a"*64),"checkpoint_supported":True,
         "title":"Norsk tittel","delivery":"2026-11-12"}
    translated="Inntekter 100 100 200"
    def record(value):
        return json.dumps({"identity":ready_checkpoint_identity(row,source),
                          "translation":value,
                          "translation_sha256":hashlib.sha256(value.encode()).hexdigest()}).encode()
    pdf=render_norwegian_pdf(row["title"],row["delivery"],translated)
    good=checkpoint_attribution(row,source,translated,pdf,record(translated))
    assert good["numeric_discrepancy_stage"]=="none"
    assert good["pdf_matches_checkpoint_render"]
    renderer=checkpoint_attribution(row,source,"Inntekter 100 200",pdf,record(translated))
    assert renderer["numeric_discrepancy_stage"]=="pdf_renderer"
    old="Inntekter 100 200"
    bad=checkpoint_attribution(row,source,old,render_norwegian_pdf(row["title"],row["delivery"],old),record(old))
    assert bad["numeric_discrepancy_stage"]=="checkpoint_translation"
    assert bad["checkpoint_numeric_match"] is False
    assert checkpoint_attribution(row,source,translated,pdf,b"broken")["checkpoint_status"]=="identity_or_integrity_mismatch"
    assert checkpoint_attribution(row,source,translated,pdf,None)["checkpoint_status"]=="unavailable"


def test_unicode_recovery_diagnostic_checks_real_splitter_without_source_output():
    from diagnose_bemobi_five_documents import unicode_recovery_diagnostic
    source = "Receita² margem 12,5 %\nCustos₁ 100  200\nNota³ 100"
    result = unicode_recovery_diagnostic(source)
    assert result["nondecimal_digit_count"] == 3
    assert result["candidate_chunks"] == result["chunks_checked"] == 1
    assert result["identity_roundtrips"] == 1
    assert result["all_candidates_verified"]
    assert "Receita" not in str(result)
    assert not unicode_recovery_diagnostic("Receita 100")["all_candidates_verified"]


def test_targeted_retry_reports_marker_and_ready_without_raw_metadata(capsys):
    import json
    from diagnose_bemobi_five_documents import (
        collect_targeted_retry_evidence, TARGETED_RETRY_SQL,
        TARGETED_RETRY_IDS, READY_AUDIT_IDS, READY_AUDIT_SQL,
    )

    def query(sql, params):
        assert sql == TARGETED_RETRY_SQL
        assert params == TARGETED_RETRY_IDS
        return {"results": [
            {"document_id":1475,"status":"FAILED","attempts":3,"eligible":1,"marked":0},
            {"document_id":7536,"status":"READY","attempts":3,"eligible":0,"marked":1,
             "raw_metadata":"private string"},
        ]}

    collect_targeted_retry_evidence(query)
    output = capsys.readouterr().out
    assert "private string" not in output
    result = json.loads(output)["targeted_retry_1207"]
    assert result["missing"] == [7537]
    assert result["complete"] is False
    assert result["documents"][0]["eligible"] is True
    assert result["documents"][1]["marked"] == 1
    assert result["documents"][1]["status"] == "READY"
    assert set(TARGETED_RETRY_IDS) <= set(READY_AUDIT_IDS)
    assert READY_AUDIT_SQL.count("?") == len(READY_AUDIT_IDS)


def test_failure_stage_and_exception_class_are_allowlisted_without_message():
    from diagnose_bemobi_five_documents import safe_failure_location, safe_failure_trace
    assert safe_failure_location("archive:RuntimeError: private URL") == {
        "error_stage":"archive","error_type":"RuntimeError"}
    assert safe_failure_location("summary:SecretClass: private") == {
        "error_stage":"summary","error_type":"other"}
    assert safe_failure_location("private:RuntimeError: message") == {}
    row = {"trace":{"document_id":1475,"outcome":"error","stage":"archive",
                   "translation_checkpoint":"reused","pdf_readback":"private"}}
    result = safe_failure_trace(row,1475)
    assert result["stage"] == "archive"
    assert result["translation_checkpoint"] == "reused"
    assert "pdf_readback" not in result


def test_recovery_source_comparison_is_read_only_and_redacted(tmp_path):
    import hashlib
    import json
    from diagnose_bemobi_five_documents import (
        collect_recovery_source_evidence, recovery_source_comparison,
        RECOVERY_SOURCE_SQL, TARGETED_RETRY_IDS,
    )
    original = b"%PDF-new"
    new_digest = hashlib.sha256(original).hexdigest()
    old_digest = hashlib.sha256(b"%PDF-old").hexdigest()
    metadata = {
        "translation_ready_repair_v1": {
            "verified_pdf_sha256": old_digest, "queued_at": "2026-12-06T12:00:00.000Z"},
        "translation_numeric_retry_1207": {
            "verified_pdf_sha256": new_digest, "queued_at": "2026-12-09T12:00:00.000Z"},
        "unrelated": "private",
    }

    def query(sql, params):
        assert sql == RECOVERY_SOURCE_SQL
        assert params == TARGETED_RETRY_IDS
        return {"results": [{"document_id": 1475, "metadata_json": json.dumps(metadata)}]}

    collect_recovery_source_evidence(tmp_path, query)
    saved = (tmp_path / "recovery-source.json").read_text(encoding="utf-8")
    assert "private" not in saved
    result = recovery_source_comparison(json.loads(saved)["1475"], original)
    assert result["legacy_matches_verified_mirror"] is False
    assert result["selected_matches_verified_mirror"] is True
    assert result["selected_marker"] == "translation_numeric_retry_1207"
    assert new_digest not in str(result) and old_digest not in str(result)


def test_hash_retry_diagnostic_reports_exact_guard_and_marker_without_private_data(capsys):
    import json
    from unittest.mock import patch
    from diagnose_bemobi_five_documents import collect_hash_retry_evidence, HASH_RETRY_SQL
    row = {"document_id": 1475, "status": "FAILED", "attempts": 3,
           "eligible": 1, "idle": 1, "marked": 0, "private": "never_log"}
    def query(sql, params):
        assert sql == HASH_RETRY_SQL and params == (1475,)
        assert "translation_hash_retry_1475" in sql
        assert "2026-12-09T20:31:55.329Z" in sql
        return {"results": [row]}
    with patch("diagnose_bemobi_five_documents.hash_1475_retry_open", return_value=True):
        collect_hash_retry_evidence(query)
        output = capsys.readouterr().out
        assert "never_log" not in output
        result = json.loads(output)["targeted_hash_retry_1475"]
        assert result["eligible_before_source_and_ai_checks"] is True
        row.update(status="READY", eligible=0, marked=1)
        collect_hash_retry_evidence(query)
        result = json.loads(capsys.readouterr().out)["targeted_hash_retry_1475"]
        assert result["status"] == "READY" and result["marked"] == 1
        assert result["eligible_before_source_and_ai_checks"] is False
    row["document_id"] = 999
    collect_hash_retry_evidence(query)
    assert json.loads(capsys.readouterr().out)["targeted_hash_retry_1475"] == "unavailable"


def test_summary_numeric_evidence_distinguishes_missing_and_lexical_mismatch():
    from diagnose_bemobi_five_documents import summary_numeric_evidence
    source = "Receita 100 ações. Custos 200 ações."
    assert summary_numeric_evidence("", source)["summary_numeric_status"] == "missing"
    assert summary_numeric_evidence("Selskapet rapporterte.", source)["summary_numeric_status"] == "no_numeric_values"
    result = summary_numeric_evidence("Inntekter 100 aksjer.", source)
    assert result["summary_values_subset"] is True
    assert result["summary_numeric_status"] == "lexical_subset"
    result = summary_numeric_evidence("Inntekter 999 aksjer.", source)
    assert result["summary_values_subset"] is False
    assert result["summary_unmatched_values"] == 1
    assert "999" not in str(result)


def test_summary_magnitude_check_is_separate_from_strict_currency_and_grouping():
    from diagnose_bemobi_five_documents import summary_numeric_evidence
    source = "Até R$25.000.000,00, além de R$ 4,6 bilhões. Participação 49%."
    for space in (" ", "\u00a0", "\u202f"):
        summary = f"Opptil R$ 25{space}000{space}000,00. I tillegg 4,6 milliarder R$, andel 49 %."
        result = summary_numeric_evidence(summary, source)
        assert result["summary_numeric_status"] == "unmatched_lexical_values"
        assert result["summary_values_subset"] is False
        assert result["summary_distinct_magnitudes"] == 3
        assert result["summary_unmatched_magnitudes"] == 0
        assert "25" not in str(result)


def test_summary_magnitudes_never_merge_source_cells_or_round():
    from diagnose_bemobi_five_documents import summary_numeric_evidence
    result = summary_numeric_evidence(
        "Inntekter 239 567 og 4,6. Andel 49 %. Dato 12.03.2025.",
        "239 567\n4,59 49 12.04.2025",
    )
    assert result["summary_distinct_magnitudes"] == result["summary_unmatched_magnitudes"] == 4
    assert "239" not in str(result)


def test_numeric_batch_replay_is_local_and_does_not_emit_source():
    from diagnose_bemobi_five_documents import numeric_batch_replay
    result = numeric_batch_replay("Receita 100\nCustos 200\nMargem 300")
    assert result["synthetic_missing_fields"]
    assert result["chunks_checked"] == result["identity_roundtrips"] == 1
    assert result["details"][0]["partial_fields"] == 2
    assert "Receita" not in str(result)


def test_batch_retry_diagnostic_uses_actual_guard_and_separate_marker(capsys):
    import json
    from unittest.mock import patch
    from diagnose_bemobi_five_documents import collect_batch_retry_evidence, BATCH_RETRY_SQL
    row = {"document_id": 1475, "status": "FAILED", "attempts": 3,
           "eligible": 1, "idle": 1, "marked": 0, "private": "never_log"}

    def query(sql, params):
        assert sql == BATCH_RETRY_SQL and params == (1475,)
        assert "translation_batch_retry_1475" in sql
        assert "translation_hash_retry_1475" in sql
        assert "2026-12-11T13:34:44.893Z" in sql
        return {"results": [row]}

    def result():
        collect_batch_retry_evidence(query)
        output = capsys.readouterr().out
        assert "never_log" not in output
        return json.loads(output)["targeted_batch_retry_1475"]

    with patch("diagnose_bemobi_five_documents.batch_1475_retry_open", return_value=True):
        assert result()["eligible_before_source_and_ai_checks"] is True
        row["idle"] = 0
        assert result()["eligible_before_source_and_ai_checks"] is False
        row.update(status="FAILED", idle=1, eligible=0, marked=1)
        assert result()["marked"] == 1
        assert result()["eligible_before_source_and_ai_checks"] is False
        row["status"] = "READY"
        assert result()["status"] == "READY"
    row.update(eligible=1, marked=0)
    with patch("diagnose_bemobi_five_documents.batch_1475_retry_open", return_value=False):
        assert result()["eligible_before_source_and_ai_checks"] is False
    row["document_id"] = 999
    assert result() == "unavailable"


def test_numeric_edge_replay_exercises_strict_json_wrapper_without_source_logging():
    from diagnose_bemobi_five_documents import numeric_batch_replay
    result = numeric_batch_replay("Receita 100\nCustos 200\nMargem 300", wrap_single=True)
    assert result["synthetic_wrapped_single_fields"]
    assert result["chunks_checked"] == result["identity_roundtrips"] == 1
    assert result["details"][0]["edge_recovered"] == 1
    assert "Receita" not in str(result)


def test_edge_retry_diagnostic_uses_actual_guard_and_separate_marker(capsys):
    import json
    from unittest.mock import patch
    from diagnose_bemobi_five_documents import collect_edge_retry_evidence, EDGE_RETRY_SQL
    row = {"document_id": 1475, "status": "FAILED", "attempts": 3,
           "eligible": 1, "idle": 1, "marked": 0, "private": "never_log"}

    def query(sql, params):
        assert sql == EDGE_RETRY_SQL and params == (1475,)
        assert "translation_edge_retry_1475" in sql
        assert "translation_batch_retry_1475" in sql
        assert "2026-12-12T08:01:25.064Z" in sql
        return {"results": [row]}

    def result():
        collect_edge_retry_evidence(query)
        output = capsys.readouterr().out
        assert "never_log" not in output
        return json.loads(output)["targeted_edge_retry_1475"]

    with patch("diagnose_bemobi_five_documents.edge_1475_retry_open", return_value=True):
        assert result()["eligible_before_source_and_ai_checks"] is True
        row["idle"] = 0
        assert result()["eligible_before_source_and_ai_checks"] is False
        row.update(status="FAILED", idle=1, eligible=0, marked=1)
        assert result()["marked"] == 1
        assert result()["eligible_before_source_and_ai_checks"] is False
        row["status"] = "READY"
        assert result()["status"] == "READY"
    row.update(eligible=1, marked=0)
    with patch("diagnose_bemobi_five_documents.edge_1475_retry_open", return_value=False):
        assert result()["eligible_before_source_and_ai_checks"] is False
    row["document_id"] = 999
    assert result() == "unavailable"



def test_format_retry_diagnostic_uses_actual_guard_and_separate_marker(capsys):
    import json
    from unittest.mock import patch
    from diagnose_bemobi_five_documents import collect_format_retry_evidence, FORMAT_RETRY_SQL
    row = {"document_id": 1475, "status": "FAILED", "attempts": 3,
           "eligible": 1, "idle": 1, "marked": 0, "private": "never_log"}

    def query(sql, params):
        assert sql == FORMAT_RETRY_SQL and params == (1475,)
        assert "translation_edge_retry_1475" in sql
        assert "translation_format_retry_1475" in sql
        assert "bemobi_1475_edge_probe_punctuation_v2" in sql
        assert "2026-12-12T14:32:31.431Z" in sql
        return {"results": [row]}

    def result():
        collect_format_retry_evidence(query)
        output = capsys.readouterr().out
        assert "never_log" not in output
        return json.loads(output)["targeted_format_retry_1475"]

    with patch("diagnose_bemobi_five_documents.format_1475_retry_open", return_value=True):
        assert result()["eligible_before_source_and_ai_checks"] is True
        row["idle"] = 0
        assert result()["eligible_before_source_and_ai_checks"] is False
        row.update(status="FAILED", idle=1, eligible=0, marked=1)
        assert result()["marked"] == 1
        assert result()["eligible_before_source_and_ai_checks"] is False
        row["status"] = "READY"
        assert result()["status"] == "READY"
    row.update(eligible=1, marked=0)
    with patch("diagnose_bemobi_five_documents.format_1475_retry_open", return_value=False):
        assert result()["eligible_before_source_and_ai_checks"] is False
    row["document_id"] = 999
    assert result() == "unavailable"



def test_failure_trace_only_reports_allowlisted_edge_categories():
    from diagnose_bemobi_five_documents import safe_failure_trace
    trace = {"document_id": 250, "outcome": "error",
             "numeric_edge_first_class": "letter", "numeric_edge_last_class": "punctuation"}
    result = safe_failure_trace({"trace": trace}, 250)
    assert result["numeric_edge_first_class"] == "letter"
    assert result["numeric_edge_last_class"] == "punctuation"
    trace["numeric_edge_last_class"] = "private raw response"
    trace["numeric_edge_first_class"] = ["letter"]
    result = safe_failure_trace({"trace": trace}, 250)
    assert "numeric_edge_first_class" not in result
    assert "numeric_edge_last_class" not in result
    assert "private" not in str(result)


def test_saved_checkpoint_audit_is_bounded_and_does_not_trust_a_bad_digest(tmp_path, monkeypatch):
    import hashlib
    import json
    import diagnose_bemobi_five_documents as diag

    assert diag.inspect_saved_part(tmp_path, None) == {"status": "unverified_source"}
    (tmp_path / "verified").touch()
    (tmp_path / "original.pdf").write_bytes(b"source")
    chunks = [(f"chunk-{n:04d}", f"parte {n}") for n in range(1, 67)]
    monkeypatch.setattr(diag, "extract_pdf_text", lambda raw: "source text")
    monkeypatch.setattr(diag, "stable_chunks", lambda source: chunks)
    root = diag._checkpoint_identity(hashlib.sha256(b"source").hexdigest(), "source text", diag.DEFAULT_WORKERS_AI_MODEL)
    calls = []

    def download(key, path):
        n = 19 + len(calls)
        identity = diag._part_identity(root, *chunks[n - 1])
        assert key == diag._checkpoint_key(identity)
        calls.append(n)
        text = f"privat tekst {n}"
        path.write_text(json.dumps({"identity": identity, "translation": text,
            "translation_sha256": hashlib.sha256(text.encode()).hexdigest() if n == 19 else "bad"}))

    assert diag.inspect_saved_part(tmp_path, download) == {
        "status": "checked", "terms_source_match": False, "chunk-0019": "verified", "chunk-0020": "invalid"}
    assert calls == [19, 20]


def test_format_progress_redacts_untrusted_metadata(capsys):
    import json
    import sqlite3
    import diagnose_bemobi_five_documents as diag

    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE sources(id INTEGER,code TEXT);
            INSERT INTO sources VALUES(1,'CVM');
            CREATE TABLE source_documents(id INTEGER,source_id INTEGER,document_type TEXT,
                translation_status TEXT,translation_attempts INTEGER,metadata_json TEXT,
                translation_processed_at TEXT,translation_error TEXT,published_at TEXT);
        """)
        def query(sql, params):
            assert sql.strip().startswith("SELECT")
            return {"results": [dict(r) for r in db.execute(sql, params)]}
        diag.collect_format_progress(query)
        assert json.loads(capsys.readouterr().out)["format_progress"] == "unavailable"
        for doc in (250,251,252,253,296):
            meta = {"translation_format_retry_1612":{"secret":"private"}}
            if doc == 250:
                meta["translation_resume_250"] = {}
            db.execute("INSERT INTO source_documents VALUES(?,1,'CVM_IPE_METADATA','PENDING',2,?,NULL,NULL,'2025-03-20')",
                       (doc, json.dumps(meta)))
        diag.collect_format_progress(query)
        output = capsys.readouterr().out
        assert "secret" not in output and "private" not in output
        rows = json.loads(output)["format_progress"]
        assert [r["id"] for r in rows if r["resumed"]] == [250]
        assert len(rows) == 5 and all(r["staged"] for r in rows)
        assert not rows[0]["interrupted_claim"]
        assert not rows[0]["terms_failure"] and not rows[0]["queue_idle"] and not rows[0]["terms_queued"]
        db.execute("""UPDATE source_documents SET translation_status='PROCESSING',translation_attempts=3,
            translation_processed_at='2026-12-16T15:32:57.263Z',metadata_json=? WHERE id=250""",
            (json.dumps({"translation_format_retry_1612":{"previous_processed_at":"2026-12-13T18:31:12.546Z"}}),))
        diag.collect_format_progress(query)
        rows = json.loads(capsys.readouterr().out)["format_progress"]
        assert rows[0]["interrupted_claim"] and not rows[0]["resumed"]


def test_percentage_revision_requires_original_digest_and_reproduces_rendering():
    import hashlib
    import json
    from bemobi_document_translation import render_norwegian_pdf, translated_object_key, extract_pdf_text
    from diagnose_bemobi_five_documents import verify_ready_pdf, ready_checkpoint_identity
    date = "2026-08-27"
    original = render_norwegian_pdf("Proposta", date, "49% (quarenta e nove por cento) da 7AZ.")
    source = extract_pdf_text(original)
    digest = hashlib.sha256(original).hexdigest()
    row = {"document_id": 1475, "key": translated_object_key(digest, percent_revision=True),
           "title": "Forslag", "summary": "Bemobi kjøpte 49 %.", "summary_ready": True,
           "delivery": date, "checkpoint_supported": True}
    wrong = source.replace("quarenta e nove por cento)", "førtifem prosent")
    correct = wrong.replace("førtifem prosent", "førtini prosent)")
    checkpoint = json.dumps({"identity": ready_checkpoint_identity(row, source), "translation": wrong,
                             "translation_sha256": hashlib.sha256(wrong.encode()).hexdigest()}).encode()
    for text, expected in ((wrong, False), (correct, True)):
        pdf = render_norwegian_pdf("Forslag", date, text)
        audit = verify_ready_pdf(row, original, pdf, checkpoint=checkpoint)
        assert audit["source_identity"] and audit["numeric_occurrences_match"]
        assert audit["percentage_words_consistent"] is expected
        assert audit["pdf_matches_checkpoint_render"] is expected
        assert (audit["status"] == "structural_and_numeric_verified") is expected


def test_percentage_revision_readback_only_reports_allowlisted_status(capsys):
    import json
    from diagnose_bemobi_five_documents import collect_percentage_revision
    for value, status in (("published", "published"), ("secret", "unavailable"), (None, "not_observed")):
        def query(sql, args):
            assert sql.startswith("SELECT ") and not args
            return {"results": [{"outcome":value}] if value else []}
        collect_percentage_revision(query)
        assert json.loads(capsys.readouterr().out) == {"percentage_revision_1475": status}


def test_finished_recovery_enters_bounded_audit_without_dropping_queue_rows(tmp_path, capsys):
    import json
    import diagnose_bemobi_five_documents as diag
    from bemobi_translation_mirror import official_urls

    url = official_urls(("123", "456", "1"))[0]
    old = {"url": url, "delivery": "2025-03-20", "document_id": 250}
    (tmp_path / "queue-originals.json").write_text(json.dumps([old]))
    finished = {"document_id": 251, "url": url, "delivery": "2025-05-13", "source": "CVM",
                "status": "READY", "document_type": "CVM_IPE_METADATA", "norwegian_summary": "private text",
                "translated_pdf_key": diag.translated_object_key("c" * 64)}
    pending = {**finished, "document_id": 252, "delivery": "2025-08-14", "status": "PENDING"}

    def query(sql, params):
        assert sql.lstrip().startswith("SELECT") and tuple(params) == diag.READY_AUDIT_IDS
        return {"results": [finished, pending]}

    for wrong in ({"delivery": "2025-05-14"}, {"url": "https://example.org"},
                  {"document_type": "OTHER"}):
        correct = finished.copy()
        finished.update(wrong)
        diag.collect_ready_audit(tmp_path, query)
        assert diag.load_queue_originals(tmp_path) == [old]
        assert not diag.load_ready_audit(tmp_path)
        finished.update(correct)
    for _ in range(2):
        diag.collect_ready_audit(tmp_path, query)
        assert list(diag.load_ready_audit(tmp_path)) == [251]
        assert diag.load_queue_originals(tmp_path) == [
            old, {"document_id": 251, "url": url, "delivery": "2025-05-13"}]
    output = capsys.readouterr().out
    assert url not in output and "private text" not in output


def test_interrupted_checkpoint_history_is_bounded_and_redacted(tmp_path, capsys):
    import json
    import sqlite3
    import diagnose_bemobi_five_documents as diag

    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE job_runs(id INTEGER, started_at TEXT, job_name TEXT, metadata_json TEXT)")
        for n in range(1, 9):
            traces = []
            for doc in (253, 296, 999):
                traces.append({"document_id": doc, "outcome": "progress", "translation_checkpoint": "progress",
                               "parts_saved": 1, "parts_reused": n, "parts_total": 62 if doc == 253 else 87,
                               "secret": "private"})
            traces.append({"document_id": 253, "outcome": "error", "stage": "translation",
                           "parts_saved": 80, "secret": "private"})
            traces.append({"document_id": 296, "outcome": "READY", "secret": "private"})
            db.execute("INSERT INTO job_runs VALUES (?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),'cloudflare_fast_refresh',?)",
                       (n, json.dumps({"steps": {"bemobi_translation": {"diagnostics": traces}}})))

        def query(sql, params):
            return {"results": [dict(r) for r in db.execute(sql, params)]}

        diag.collect_checkpoint_history(tmp_path, query)
        raw = capsys.readouterr().out
        history = json.loads(raw)["interrupted_checkpoint_history"]
        assert len(history) == 8
        assert {r["document_id"] for r in history} == {253, 296}
        assert "private" not in raw and "secret" not in raw
        targets = json.loads((tmp_path/"checkpoint-targets.json").read_text())
        assert targets == [{"document_id":253,"slot":9,"total":62}, {"document_id":296,"slot":9,"total":87}]
        old = query(diag.QUEUE_HISTORY_SQL, (json.dumps([253,296]),))["results"]
        assert len(old) == 1 and old[0]["document_id"] == 253

        def malformed(sql, params):
            return {"results": [{"document_id": 296, "trace": {"document_id": 296, "outcome": "progress",
                       "translation_checkpoint": "progress", "parts_saved": True, "parts_reused": 1, "parts_total": 87}}]}

        diag.collect_checkpoint_history(tmp_path, malformed)
        assert json.loads((tmp_path/"checkpoint-targets.json").read_text()) == []


def test_interrupted_checkpoint_reads_only_exact_validated_part(tmp_path, monkeypatch):
    import hashlib
    import json
    import diagnose_bemobi_five_documents as diag

    target = {"document_id": 253, "slot": 31, "total": 62}
    assert diag.inspect_interrupted_part(tmp_path, None, target) == {"status":"unverified_source"}
    (tmp_path/"verified").touch()
    (tmp_path/"original.pdf").write_bytes(b"source")
    chunks = [(f"chunk-{n:04d}", f"part {n}") for n in range(1,63)]
    monkeypatch.setattr(diag, "extract_pdf_text", lambda _: "source text")
    monkeypatch.setattr(diag, "stable_chunks", lambda _: chunks)
    root = diag._checkpoint_identity(hashlib.sha256(b"source").hexdigest(), "source text", diag.DEFAULT_WORKERS_AI_MODEL)
    identity = diag._part_identity(root, *chunks[30])
    calls = []
    digest = hashlib.sha256(b"part 31").hexdigest()

    def download(key, path):
        assert key == diag._checkpoint_key(identity)
        calls.append(key)
        path.write_text(json.dumps({"identity": identity, "translation": "part 31", "translation_sha256": digest}))

    assert diag.inspect_interrupted_part(tmp_path, download, target) == {"status":"verified","slot":31,"total":62}
    assert len(calls) == 1
    digest = "bad"
    assert diag.inspect_interrupted_part(tmp_path, download, target)["status"] == "invalid"
    assert len(calls) == 2
    assert diag.inspect_interrupted_part(tmp_path, download, dict(target,total=87))["status"] == "unexpected_source"
    assert diag.inspect_interrupted_part(tmp_path, download, dict(target,document_id=252))["status"] == "invalid_target"
    assert len(calls) == 2


def test_local_253_request_profile_only_reports_bounded_shape():
    from diagnose_bemobi_five_documents import numeric_request_profile_253

    source = " ".join(f"Sensitiv unik tekst {chr(65 + i)} {100 + i}" for i in range(20))
    profile = numeric_request_profile_253(source)
    assert len(profile["complete_first"]) == len(profile["partial_first"]) == 2
    assert profile["complete_first"][0] == profile["partial_first"][0]
    assert profile["complete_first"][0]["fields"] == 16
    assert profile["complete_first"][1]["fields"] == 4
    assert profile["partial_first"][1]["fields"] == 1
    assert all(set(item) == {"payload_bytes", "fields", "largest_field_chars"}
               for path in profile.values() for item in path)
    assert "Sensitiv" not in str(profile)


def test_interrupted_refresh_window_is_read_only_bounded_and_redacted(capsys):
    import json
    import sqlite3
    from diagnose_bemobi_five_documents import collect_interrupted_refresh_window

    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE job_runs (id INTEGER PRIMARY KEY, job_name TEXT,
                    status TEXT, finished_at TEXT, error_message TEXT, metadata_json TEXT)""")
        fast = "cloudflare_fast_refresh"
        full = "cloudflare_full_refresh"
        orphaned = ("Refresh ended without finalizing job_run; reconciled as FAILED "
                    "when the writer lock became available")
        db.executemany("INSERT INTO job_runs VALUES (?,?,?,?,?,?)", [
            (6431, fast, "PARTIAL", "prior", None, None),
            (6432, fast, "FAILED", "reconciled", orphaned, "malformed raw payload"),
            (6434, fast, "PARTIAL", "finished", "private error",
             '{"steps":{"bemobi_translation":{"diagnostics":"private content"}}}'),
            (6435, full, "RUNNING", None, None, "{}"),
            (6436, "irrelevant_job", "FAILED", None, "private error", "{}"),
            (6444, fast, "PARTIAL", "terminal", None, None),
        ])
        db.execute("PRAGMA query_only=ON")
        collect_interrupted_refresh_window(
            lambda sql, args: {"results": [dict(row) for row in db.execute(sql, args)]},
        )

    output = json.loads(capsys.readouterr().out)["interrupted_refresh_window_296"]
    assert output == {"attribution": "refresh_only", "runs": [
        {"run_id": 6432, "job": "fast", "status": "FAILED", "finished": 1,
         "end_kind": "orphaned_writer", "translation_recorded": 0},
        {"run_id": 6434, "job": "fast", "status": "PARTIAL", "finished": 1,
         "end_kind": "other", "translation_recorded": 1},
        {"run_id": 6435, "job": "full", "status": "RUNNING", "finished": 0,
         "end_kind": "none", "translation_recorded": 0},
    ]}


def test_interrupted_refresh_window_rejects_unexpected_metadata(capsys):
    import json
    from diagnose_bemobi_five_documents import collect_interrupted_refresh_window

    collect_interrupted_refresh_window(lambda *_: {"results": [{"run_id": 6432, "job": "private"}]})
    assert json.loads(capsys.readouterr().out) == {"interrupted_refresh_window_296": "unavailable"}


def test_summary_difference_types_do_not_override_numeric_checks():
    from diagnose_bemobi_five_documents import summary_numeric_evidence
    result = summary_numeric_evidence("Andel 49 %. Beløp 4,60. Dato 12.03.2025.", "49 4,6 12/03/2025")
    assert result["summary_difference_kinds"] == ["date_separator", "decimal_padding", "percentage_marker"]
    assert result["summary_unmatched_magnitudes"] == 3
    assert not result["summary_values_subset"]
