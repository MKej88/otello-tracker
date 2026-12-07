from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from app.db.d1_bootstrap_package import (
    DATA_TABLES,
    OPERATIONAL_TABLES,
    build_manifest,
    compare_manifest,
    load_manifest_file,
    verify_database,
    write_bootstrap_package,
)

ROOT = Path(__file__).resolve().parents[2]
D1_SCHEMA = ROOT / "cloudflare" / "migrations" / "0001_initial_schema.sql"
D1_REFERENCE_DATA = ROOT / "cloudflare" / "migrations" / "0002_reference_data.sql"
D1_OPTION_LIABILITY = ROOT / "cloudflare" / "migrations" / "0004_option_liability.sql"
D1_BEMOBI_FACTS = ROOT / "cloudflare" / "migrations" / "0009_bemobi_investor_facts.sql"
D1_BEMOBI_WEB_PROVENANCE = ROOT / "cloudflare" / "migrations" / "0010_bemobi_web_provenance.sql"
D1_NORGES_BANK = ROOT / "cloudflare" / "migrations" / "0011_norges_bank_fx_source.sql"
D1_BEMOBI_CONSENSUS = ROOT / "cloudflare" / "migrations" / "0012_bemobi_consensus_history.sql"
D1_LIFE360 = ROOT / "cloudflare" / "migrations" / "0013_life360_market_data.sql"
D1_LIFE360_IR_LSEG = ROOT / "cloudflare" / "migrations" / "0015_life360_ir_lseg_source.sql"
D1_OTHER_SHARES = ROOT / "cloudflare" / "migrations" / "0016_other_shares_and_life360_report_anchor.sql"
D1_LIFE360_HOLDINGS = ROOT / "cloudflare" / "migrations" / "0017_life360_holding_anchors.sql"
D1_OTEC_ACTIVITY_SOURCE = ROOT / "cloudflare" / "migrations" / "0018_otec_market_activity_source.sql"
D1_LIFE360_PRICE_BACKFILL = ROOT / "cloudflare" / "migrations" / "0020_life360_price_backfill.sql"
D1_BEMOBI_REPORTED_NET_INCOME = (
    ROOT / "cloudflare" / "migrations" / "0023_bemobi_reported_net_income_seed.sql"
)
D1_BEMOBI_HARMONIZED_REVENUE = (
    ROOT / "cloudflare" / "migrations" / "0024_bemobi_harmonized_revenue_seed.sql"
)
D1_BROKER_MODEL = (
    ROOT / "cloudflare" / "migrations" / "0028_replace_aggregator_with_btg_model.sql"
)
D1_NAV_SNAPSHOT_UPDATED_AT = (
    ROOT / "cloudflare" / "migrations" / "0029_nav_snapshot_updated_at.sql"
)
D1_PATENT_PROCEEDS = ROOT / "cloudflare" / "migrations" / "0030_patent_proceeds.sql"
D1_ESTIMATED_NAV_HISTORY = (
    ROOT / "cloudflare" / "migrations" / "0031_materialized_estimated_nav_history.sql"
)
D1_BEMOBI_TRANSLATIONS = (
    ROOT / "cloudflare" / "migrations" / "0033_bemobi_norwegian_translations.sql"
)
D1_XP_MODEL = ROOT / "cloudflare" / "migrations" / "0034_replace_btg_with_xp_model.sql"
D1_BTG_Q3_PREVIEW = ROOT / "cloudflare" / "migrations" / "0035_btg_q3_preview.sql"
D1_BTG_Q3_AMOUNTS = ROOT / "cloudflare" / "migrations" / "0036_btg_q3_amounts.sql"
D1_QUARTER_ACTUALS = ROOT / "cloudflare" / "migrations" / "0037_bemobi_quarter_actuals.sql"
D1_XP_Q3_AMOUNTS = ROOT / "cloudflare" / "migrations" / "0038_xp_q3_amounts.sql"
D1_EXR_SOURCE = ROOT / "cloudflare" / "migrations" / "0040_exchangerate_dev_fx_source.sql"
D1_ITAU_SAFRA_PREVIEWS = ROOT / "cloudflare" / "migrations" / "0041_itau_safra_q3_previews.sql"
D1_BEMOBI_TRANSLATION_ATTEMPTS = ROOT / "cloudflare" / "migrations" / "0044_bemobi_translation_attempts.sql"
D1_BOOTSTRAP_TOOL = ROOT / "cloudflare" / "tools" / "d1_bootstrap.py"
FIXTURE_BUILDER = ROOT / "cloudflare" / "tools" / "build_d1_bootstrap_fixture.py"


def _build_fixture(tmp_path: Path) -> Path:
    source = tmp_path / "source.db"
    subprocess.run(
        [sys.executable, str(FIXTURE_BUILDER), "--database", str(source)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return source


def _import_into_d1_shape(sql_text: str, target: Path) -> None:
    connection = sqlite3.connect(target)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        connection.executescript(D1_SCHEMA.read_text(encoding="utf-8"))
        connection.executescript(D1_REFERENCE_DATA.read_text(encoding="utf-8"))
        connection.executescript(D1_OPTION_LIABILITY.read_text(encoding="utf-8"))
        connection.executescript(D1_BEMOBI_FACTS.read_text(encoding="utf-8"))
        connection.executescript(D1_BEMOBI_WEB_PROVENANCE.read_text(encoding="utf-8"))
        connection.executescript(D1_NORGES_BANK.read_text(encoding="utf-8"))
        connection.executescript(D1_BEMOBI_CONSENSUS.read_text(encoding="utf-8"))
        connection.executescript(D1_LIFE360.read_text(encoding="utf-8"))
        connection.executescript(D1_LIFE360_IR_LSEG.read_text(encoding="utf-8"))
        connection.executescript(D1_OTHER_SHARES.read_text(encoding="utf-8"))
        connection.executescript(D1_LIFE360_HOLDINGS.read_text(encoding="utf-8"))
        connection.executescript(D1_OTEC_ACTIVITY_SOURCE.read_text(encoding="utf-8"))
        connection.executescript(D1_LIFE360_PRICE_BACKFILL.read_text(encoding="utf-8"))
        connection.executescript(D1_BEMOBI_REPORTED_NET_INCOME.read_text(encoding="utf-8"))
        connection.executescript(D1_BEMOBI_HARMONIZED_REVENUE.read_text(encoding="utf-8"))
        connection.executescript(D1_BROKER_MODEL.read_text(encoding="utf-8"))
        connection.executescript(D1_NAV_SNAPSHOT_UPDATED_AT.read_text(encoding="utf-8"))
        connection.executescript(D1_PATENT_PROCEEDS.read_text(encoding="utf-8"))
        connection.executescript(D1_ESTIMATED_NAV_HISTORY.read_text(encoding="utf-8"))
        connection.executescript(D1_BEMOBI_TRANSLATIONS.read_text(encoding="utf-8"))
        connection.executescript(D1_XP_MODEL.read_text(encoding="utf-8"))
        connection.executescript(D1_BTG_Q3_PREVIEW.read_text(encoding="utf-8"))
        connection.executescript(D1_BTG_Q3_AMOUNTS.read_text(encoding="utf-8"))
        connection.executescript(D1_XP_Q3_AMOUNTS.read_text(encoding="utf-8"))
        connection.executescript(D1_QUARTER_ACTUALS.read_text(encoding="utf-8"))
        connection.executescript(D1_EXR_SOURCE.read_text(encoding="utf-8"))
        connection.executescript(D1_ITAU_SAFRA_PREVIEWS.read_text(encoding="utf-8"))
        connection.executescript(D1_BEMOBI_TRANSLATION_ATTEMPTS.read_text(encoding="utf-8"))
        connection.executescript((ROOT / "cloudflare/migrations/0046_buyback_forecast_archive.sql").read_text(encoding="utf-8"))
        connection.executescript((ROOT / "cloudflare/migrations/0047_bemobi_reviewed_broker_models.sql").read_text(encoding="utf-8"))
        connection.executescript(sql_text)
        connection.commit()
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        connection.close()


def test_historical_bootstrap_round_trip_has_exact_logical_parity(tmp_path: Path) -> None:
    source = _build_fixture(tmp_path)
    sql_path = tmp_path / "bootstrap.sql"
    manifest_path = tmp_path / "manifest.json"

    expected = write_bootstrap_package(source, sql_path, manifest_path)
    target = tmp_path / "d1.db"
    _import_into_d1_shape(sql_path.read_text(encoding="utf-8"), target)

    result = verify_database(target, expected)
    assert result["ok"] is True
    assert result["foreign_key_violations"] == 0
    assert result["logical_hash_match"] is True
    assert result["key_metrics_match"] is True
    assert result["table_mismatches"] == []

    connection = sqlite3.connect(target)
    try:
        for table in OPERATIONAL_TABLES:
            assert connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] == 0
    finally:
        connection.close()


def test_verify_cli_accepts_wrangler_state_directory(tmp_path: Path) -> None:
    source = _build_fixture(tmp_path)
    sql_path = tmp_path / "bootstrap.sql"
    manifest_path = tmp_path / "manifest.json"
    write_bootstrap_package(source, sql_path, manifest_path)

    state_directory = tmp_path / "wrangler" / "state" / "v3" / "d1"
    target = state_directory / "miniflare-D1DatabaseObject" / "fixture.sqlite"
    target.parent.mkdir(parents=True)
    _import_into_d1_shape(sql_path.read_text(encoding="utf-8"), target)

    completed = subprocess.run(
        [
            sys.executable,
            str(D1_BOOTSTRAP_TOOL),
            "verify",
            "--database",
            str(state_directory),
            "--manifest",
            str(manifest_path),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr or completed.stdout
    result = json.loads(completed.stdout)
    assert result["ok"] is True
    assert result["foreign_key_violations"] == 0


def test_bootstrap_export_is_deterministic_for_same_snapshot(tmp_path: Path) -> None:
    source = _build_fixture(tmp_path)
    first_sql = tmp_path / "first.sql"
    first_manifest = tmp_path / "first.json"
    second_sql = tmp_path / "second.sql"
    second_manifest = tmp_path / "second.json"

    manifest_a = write_bootstrap_package(source, first_sql, first_manifest)
    manifest_b = write_bootstrap_package(source, second_sql, second_manifest)

    assert manifest_a == manifest_b
    assert first_sql.read_bytes() == second_sql.read_bytes()
    assert first_manifest.read_bytes() == second_manifest.read_bytes()


def test_bootstrap_sql_uses_reference_seed_instead_of_reinserting_identities(tmp_path: Path) -> None:
    source = _build_fixture(tmp_path)
    sql_path = tmp_path / "bootstrap.sql"
    manifest_path = tmp_path / "manifest.json"
    manifest = write_bootstrap_package(source, sql_path, manifest_path)
    sql = sql_path.read_text(encoding="utf-8")

    assert 'INSERT INTO "sources"' not in sql
    assert 'INSERT INTO "instruments"' not in sql
    assert 'INSERT INTO "bemobi_investor_facts"' not in sql
    assert 'UPDATE "sources"' in sql
    assert 'UPDATE "instruments"' in sql
    assert 'UPDATE "bemobi_investor_facts"' in sql
    for table in DATA_TABLES:
        expected_rows = manifest["tables"][table]["row_count"]
        actual_inserts = sql.count(f'INSERT INTO "{table}"')
        assert actual_inserts == expected_rows, table


def test_manifest_detects_target_tampering(tmp_path: Path) -> None:
    source = _build_fixture(tmp_path)
    sql_path = tmp_path / "bootstrap.sql"
    manifest_path = tmp_path / "manifest.json"
    expected = write_bootstrap_package(source, sql_path, manifest_path)
    target = tmp_path / "d1.db"
    _import_into_d1_shape(sql_path.read_text(encoding="utf-8"), target)

    connection = sqlite3.connect(target)
    try:
        connection.execute(
            "UPDATE nav_snapshots SET nav_per_share_nok = '999.99' WHERE nav_scope = 'FULL'"
        )
        connection.commit()
        connection.row_factory = sqlite3.Row
        actual = build_manifest(connection)
    finally:
        connection.close()

    comparison = compare_manifest(expected, actual)
    assert comparison["ok"] is False
    assert comparison["logical_hash_match"] is False
    assert comparison["key_metrics_match"] is False
    assert any(item["table"] == "nav_snapshots" for item in comparison["table_mismatches"])


def test_manifest_file_is_portable_json(tmp_path: Path) -> None:
    source = _build_fixture(tmp_path)
    sql_path = tmp_path / "bootstrap.sql"
    manifest_path = tmp_path / "manifest.json"
    expected = write_bootstrap_package(source, sql_path, manifest_path)

    loaded = load_manifest_file(manifest_path)
    assert loaded == expected
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["format_version"] == "d1-bootstrap-v1"
