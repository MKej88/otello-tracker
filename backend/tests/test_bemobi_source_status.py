from __future__ import annotations

import json
from pathlib import Path

from app.bemobi.source_status import (
    _display_status,
    _operational_source_items,
    _result_release_status,
    bemobi_source_status,
)
from app.db.connection import get_connection
from app.db.migration_runner import init_database


def _database(tmp_path: Path) -> str:
    database = str(tmp_path / "source-status.db")
    init_database(database)
    return database


def _insert_source_document(
    connection,
    source_code: str,
    *,
    external_id: str,
    published_at: str = "2026-08-20T07:00:00Z",
    fetched_at: str = "2026-08-20T08:00:00Z",
) -> None:
    source_id = connection.execute(
        "SELECT id FROM sources WHERE code = ?",
        (source_code,),
    ).fetchone()[0]
    connection.execute(
        """
        INSERT INTO source_documents(
            source_id, external_id, document_type, title,
            published_at, url, fetched_at
        )
        VALUES (?, ?, 'REPORT', 'Test report', ?, ?, ?)
        """,
        (
            source_id,
            external_id,
            published_at,
            f"https://example.com/{external_id}.pdf",
            fetched_at,
        ),
    )


def test_source_status_exposes_source_specific_broker_model_status(tmp_path: Path) -> None:
    database = _database(tmp_path)
    metadata = {
        "phase": "16.3",
        "target_date": "2026-08-20",
        "result": {
            "ir": {"status": "ok", "rows_written": 5},
            "result_release": {
                "status": "skipped",
                "reason": "latest_result_already_ingested",
                "rows_written": 0,
            },
            "consensus": {
                "status": "skipped",
                "reason": "source_specific_public_broker_models",
                "rows_written": 0,
            },
            "xp_preview": {
                "status": "not_available",
                "reason": "no_public_preview_for_next_quarter",
                "rows_written": 0,
            },
        },
    }
    with get_connection(database) as connection:
        connection.execute(
            """
            INSERT INTO source_health(source_id, checked_at, status, metadata_json)
            SELECT id, '2026-08-20T17:00:00Z', 'OK', '{}'
            FROM sources
            WHERE code IN (
                'NORGES_BANK', 'B3', 'EURONEXT', 'YAHOO_FINANCE',
                'NEWSWEB', 'OTELLO_IR', 'LIFE360_IR_LSEG'
            )
            """
        )
        source_id = connection.execute("SELECT id FROM sources WHERE code='BEMOBI_IR'").fetchone()[0]
        connection.execute(
            """
            INSERT INTO source_health(source_id, checked_at, status, metadata_json)
            VALUES (?, ?, ?, ?)
            """,
            (source_id, "2026-08-20T17:00:00Z", "OK", json.dumps(metadata)),
        )
        connection.commit()

    result = bemobi_source_status(database)
    by_key = {item["key"]: item for item in result["items"]}

    assert result["overall_status"] == "OK"
    assert result["checked_at"] == "2026-08-20T17:00:00Z"
    assert by_key["ir"]["status"] == "OK"
    assert by_key["result_release"]["status"] == "OK"
    assert by_key["consensus"]["status"] == "OK"
    assert by_key["consensus"]["source"] == "XP"
    assert by_key["consensus"]["uses_last_good"] is False
    assert "Kildeverifiserte meglermodeller" in by_key["consensus"]["detail"]
    assert by_key["xp_preview"]["status"] == "WAITING"


def test_optional_xp_access_error_is_waiting_not_data_degradation() -> None:
    status, detail, uses_last_good = _display_status(
        "xp_preview",
        {
            "status": "not_available",
            "error": "XP BMOB3 reports feilet med HTTP 403",
        },
    )

    assert status == "BLOCKED"
    assert "XP avviste automatisk tilgang" in detail
    assert "HTTP 403" not in detail
    assert "Ingen nye XP-estimater er bekreftet" in detail
    assert uses_last_good is True


def test_result_release_parse_gap_is_ok_when_latest_result_exists() -> None:
    status, detail, uses_last_good = _result_release_status(
        {
            "status": "not_available",
            "reason": "result_documents_not_parseable",
        },
        {"fact_type": "RESULT", "fact_key": "2Q26"},
        "DEGRADED",
        "result documents not parseable",
        True,
    )

    assert status == "OK"
    assert "Ingen ny kvartalsrapport" in detail
    assert uses_last_good is False


def test_newer_result_parse_failure_remains_degraded() -> None:
    status, detail, uses_last_good = _result_release_status(
        {
            "status": "not_available",
            "reason": "newer_result_documents_not_parseable",
        },
        {"fact_type": "RESULT", "fact_key": "2Q26"},
        "DEGRADED",
        "newer result documents not parseable",
        True,
    )

    assert status == "DEGRADED"
    assert detail == "newer result documents not parseable"
    assert uses_last_good is True


def test_source_status_is_unknown_before_first_new_full_refresh(tmp_path: Path) -> None:
    database = _database(tmp_path)
    result = bemobi_source_status(database)
    assert result["overall_status"] == "UNKNOWN"
    assert result["checked_at"] is None
    assert len(result["items"]) == 11
    assert all(item["status"] == "UNKNOWN" for item in result["items"])
    assert any(item["last_good_at"] is not None for item in result["items"])


def test_source_status_has_stable_source_order_and_labels(tmp_path: Path) -> None:
    database = _database(tmp_path)
    result = bemobi_source_status(database)
    assert [(item["key"], item["label"]) for item in result["items"]] == [
        ("norges_bank", "Valutakurser (BRL/NOK og USD/NOK)"),
        ("b3", "Bemobi-kurs og markedsdata"),
        ("euronext", "OTEC-kurs og handler"),
        ("yahoo_finance", "Life360-kurs"),
        ("newsweb", "Børsmeldinger og tilbakekjøp"),
        ("otello_ir", "Rapporter og selskapsinformasjon"),
        ("life360_ir", "Reservekilde for Life360-kurs"),
        ("ir", "Eierandel og analytikerdekning"),
        ("result_release", "Resultater"),
        ("consensus", "Årsestimater / meglermodeller"),
        ("xp_preview", "Forhåndsestimat neste kvartal"),
    ]


def test_source_status_does_not_turn_green_when_health_row_lacks_subresults(tmp_path: Path) -> None:
    database = _database(tmp_path)
    with get_connection(database) as connection:
        source_id = connection.execute("SELECT id FROM sources WHERE code='BEMOBI_IR'").fetchone()[0]
        connection.execute(
            """
            INSERT INTO source_health(source_id, checked_at, status, metadata_json)
            VALUES (?, ?, ?, ?)
            """,
            (source_id, "2026-08-20T18:00:00Z", "OK", json.dumps({"result": {}})),
        )
        connection.commit()

    result = bemobi_source_status(database)
    assert result["overall_status"] == "UNKNOWN"
    assert all(
        item["status"] == "UNKNOWN"
        for item in result["items"]
        if item["key"] in {"ir", "result_release", "consensus", "xp_preview"}
    )


def test_source_status_includes_health_for_operational_sources(tmp_path: Path) -> None:
    database = _database(tmp_path)
    with get_connection(database) as connection:
        source_id = connection.execute("SELECT id FROM sources WHERE code='NORGES_BANK'").fetchone()[0]
        connection.execute(
            """
            INSERT INTO source_health(source_id, checked_at, status, metadata_json)
            VALUES (?, ?, ?, '{}')
            """,
            (source_id, "2026-08-20T18:00:00Z", "OK"),
        )
        connection.commit()

    result = bemobi_source_status(database)
    by_key = {item["key"]: item for item in result["items"]}
    assert by_key["norges_bank"]["source"] == "Norges Bank"
    assert by_key["norges_bank"]["status"] == "OK"
    assert by_key["norges_bank"]["checked_at"] == "2026-08-20T18:00:00Z"


def test_otello_report_data_is_ok_without_health_row(tmp_path: Path) -> None:
    database = _database(tmp_path)
    with get_connection(database) as connection:
        _insert_source_document(
            connection,
            "OTELLO_IR",
            external_id="otello-1h26",
        )
        connection.commit()

    result = bemobi_source_status(database)
    by_key = {item["key"]: item for item in result["items"]}
    otello = by_key["otello_ir"]

    assert otello["status"] == "OK"
    assert otello["checked_at"] is None
    assert otello["last_good_at"] == "2026-08-20T08:00:00Z"
    assert otello["uses_last_good"] is False
    assert "ingen aktiv kildefeil" in otello["detail"]


def test_other_operational_source_stays_unknown_without_health_row(tmp_path: Path) -> None:
    database = _database(tmp_path)
    with get_connection(database) as connection:
        _insert_source_document(
            connection,
            "NORGES_BANK",
            external_id="norges-bank-test",
        )
        connection.commit()

    result = bemobi_source_status(database)
    by_key = {item["key"]: item for item in result["items"]}

    assert by_key["norges_bank"]["status"] == "UNKNOWN"


def test_otello_explicit_degraded_status_is_preserved(tmp_path: Path) -> None:
    database = _database(tmp_path)
    with get_connection(database) as connection:
        _insert_source_document(
            connection,
            "OTELLO_IR",
            external_id="otello-degraded",
        )
        source_id = connection.execute("SELECT id FROM sources WHERE code='OTELLO_IR'").fetchone()[0]
        connection.execute(
            """
            INSERT INTO source_health(source_id, checked_at, status, error_message)
            VALUES (?, ?, 'DEGRADED', ?)
            """,
            (source_id, "2026-08-20T09:00:00Z", "Ufullstendig respons fra Otello IR"),
        )
        connection.commit()

    result = bemobi_source_status(database)
    by_key = {item["key"]: item for item in result["items"]}
    otello = by_key["otello_ir"]

    assert otello["status"] == "DEGRADED"
    assert otello["uses_last_good"] is True
    assert otello["detail"] == "Otello IR leverte et ufullstendig svar."


def test_otello_explicit_error_status_is_preserved(tmp_path: Path) -> None:
    database = _database(tmp_path)
    with get_connection(database) as connection:
        _insert_source_document(
            connection,
            "OTELLO_IR",
            external_id="otello-down",
        )
        source_id = connection.execute("SELECT id FROM sources WHERE code='OTELLO_IR'").fetchone()[0]
        connection.execute(
            """
            INSERT INTO source_health(source_id, checked_at, status, error_message)
            VALUES (?, ?, 'DOWN', ?)
            """,
            (source_id, "2026-08-20T09:00:00Z", "Otello IR svarte ikke"),
        )
        connection.commit()

    result = bemobi_source_status(database)
    by_key = {item["key"]: item for item in result["items"]}
    otello = by_key["otello_ir"]

    assert otello["status"] == "ERROR"
    assert otello["uses_last_good"] is True
    assert otello["detail"] == "Otello IR svarte ikke."


def test_operational_source_status_uses_one_database_query(tmp_path: Path) -> None:
    database = _database(tmp_path)
    with get_connection(database) as connection:
        queries: list[str] = []
        connection.set_trace_callback(queries.append)
        items = _operational_source_items(connection)

    select_queries = [query for query in queries if query.lstrip().upper().startswith("SELECT")]
    assert len(items) == 7
    assert len(select_queries) == 1

def test_unchecked_life360_reserve_requires_fresh_positive_provenance():
    from datetime import UTC, datetime
    from app.bemobi.source_status import _life360_reserve_status

    now = datetime(2026, 12, 4, 8, tzinfo=UTC)
    reserve = {"code": "LIFE360_IR_LSEG", "fetched_at": "2026-08-26T16:36:08Z"}
    result = {"status": "ok", "provider": "Yahoo Finance", "fallback_used": False,
              "series": {"LIF": {"status": "ok"}}}
    primary = {"status": "OK", "checked_at": "2026-12-04T03:45:14Z",
               "metadata_json": json.dumps({"result": result}),
               "lif_source": "YAHOO_FINANCE", "lif_date": "2026-12-03"}
    assert _life360_reserve_status(reserve, primary, now=now)[0] == "NOT_REQUIRED"
    for update in ({"code": None}, {"status": "DOWN"}, {"status": "DEGRADED"}, {"status": "UNKNOWN"},
                   {"checked_at": "2026-12-04T04:00:00Z"},
                   {"fetched_at": "2026-12-04T07:00:00Z"}):
        assert _life360_reserve_status({**reserve, **update}, primary, now=now) is None
    for update in ({"status": "DOWN"}, {"checked_at": "2026-12-01T03:45:14Z"},
                   {"metadata_json": "{}"}, {"lif_source": "UNVERIFIED"},
                   {"lif_date": "2026-11-01"}, {"lif_date": None}):
        assert _life360_reserve_status(reserve, {**primary, **update}, now=now) is None
    active = {**primary, "lif_source": "LIFE360_IR_LSEG",
              "metadata_json": json.dumps({"result": {**result, "fallback_used": True}})}
    assert _life360_reserve_status(reserve, active, now=now)[0] == "DEGRADED"
    assert _life360_reserve_status(reserve, {**active, "status": "DOWN"}, now=now)[0] == "DEGRADED"
