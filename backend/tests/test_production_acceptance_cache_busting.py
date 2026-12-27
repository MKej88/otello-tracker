from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY_WORKFLOW = ROOT / ".github" / "workflows" / "deploy-cloudflare.yml"


def _acceptance_step() -> str:
    source = DEPLOY_WORKFLOW.read_text(encoding="utf-8")
    return source.split("      - name: Production HTTP acceptance\n", 1)[1].split(
        "\n      - name: Roll back Worker after failed production acceptance", 1
    )[0]


def test_production_acceptance_uses_unique_cache_buster_for_worker_api() -> None:
    step = _acceptance_step()

    assert "EXPECTED_SHA: ${{ github.sha }}" in step
    assert 'acceptance_token="${EXPECTED_SHA}-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"' in step
    assert 'q="acceptance=${acceptance_token}"' in step

    assert '"$base/api/dashboard/bootstrap?${q}"' in step
    assert '"$base/api/dashboard/summary?${q}"' in step
    assert '"$base/api/dashboard/economic?${q}"' in step
    assert '"$base/api/market/quotes?${q}"' in step
    assert '"$base/api/dashboard/history?days=365&max_points=300&${q}"' in step


def test_production_acceptance_waits_for_exact_worker_revision() -> None:
    step = _acceptance_step()

    assert "revision_ready=0" in step
    assert "for attempt in $(seq 1 60)" in step
    assert "revision_probe=${attempt}" in step
    assert "payload.get('revision') or ''" in step
    assert 'if [ "$active_revision" = "$EXPECTED_SHA" ]' in step
    assert "Custom domain did not serve expected Worker revision" in step
    assert "health.get('revision') == os.environ['EXPECTED_SHA']" in step


def test_production_acceptance_retries_all_temporary_cloudflare_errors() -> None:
    step = _acceptance_step()

    assert "curl_retry=(" in step
    assert "--retry 5 --retry-all-errors --retry-delay 3 --retry-max-time 360" in step
    # Brasil-endepunktet henter flere eksterne BCB-kilder og kan derfor bruke
    # lenger tid enn selve utrullingen. Det overvåkes separat og skal ikke kunne
    # rulle tilbake en frisk Worker når en tredjepart er treg.
    assert '"$base/api/brazil/dashboard?${q}"' not in step
    assert '"$base/api/dashboard/nav-pair?${q}"' in step
    assert step.count('curl "${curl_retry[@]}"') == 19


def test_production_acceptance_validates_bootstrap_payload() -> None:
    step = _acceptance_step()

    assert "/tmp/otello-bootstrap.json" in step
    assert "bootstrap = json.loads(Path('/tmp/otello-bootstrap.json').read_text())" in step
    assert "bootstrap_summary.get('ready') is True" in step
    assert "bootstrap_economic.get('ready') is True" in step
    assert "bootstrap_economic['conservative_nav_per_share'] <= bootstrap_economic['nav_per_share']" in step
    assert "bootstrap_quotes.get('ready') is True" in step
    assert "snapshot_version = bootstrap_meta.get('snapshot_version')" in step
    assert "isinstance(snapshot_version, int) and snapshot_version > 0" in step


def test_production_acceptance_allows_history_materialization_to_finish() -> None:
    step = _acceptance_step()

    assert "estimated_ready = estimated.get('ready') is True" in step
    assert "if estimated_ready:" in step
    assert "estimated.get('reason') == 'materialized_history_not_ready'" in step
    assert "estimated.get('points') == []" in step
    assert "estimated_statistics.get('count') == 0" in step


def test_production_acceptance_requires_source_backed_life360_holding() -> None:
    step = _acceptance_step()

    assert "life360_details = life360.get('details') or {}" in step
    assert "isinstance(life360_shares, int) and life360_shares >= 0" in step
    assert "life360_details.get('holding_effective_from')" in step
    assert "life360_details.get('holding_quality')" in step
    assert "life360_details.get('holding_basis')" in step
    assert "life360_details.get('holding_source_document_id')" in step
    assert "life360_details.get('report_holding_source_document_id')" in step
    assert "float(life360.get('amount_mnok') or 0) > 0" not in step


def _execute_history_acceptance(estimated: dict) -> dict:
    step = _acceptance_step()
    begin = step.index("          estimated_ready = estimated.get('ready') is True")
    end = step.index("          assert economic.get('ready')", begin)
    namespace = {"estimated": estimated}
    exec(compile(dedent(step[begin:end]), "<production-history-acceptance>", "exec"), namespace)
    return namespace


def _legacy_history_fallback(reason: str = "life360_adjustment_does_not_reconcile") -> dict:
    return {
        "ready": True,
        "composition_display_policy": "LEGACY_COMPOSITION_FAIL_CLOSED",
        "current": {
            "ready": True,
            "date": "2026-10-28",
            "nav_total_mnok": 150.0,
            "reconciliation_residual_mnok": 0.0,
            "composition_split_status": {"ready": False, "reason": reason},
            "composition": [
                {"key": key, "amount_mnok": amount}
                for key, amount in [
                    ("bemobi", 40.0),
                    ("cash", 30.0),
                    ("ona", 70.0),
                    ("life360", 10.0),
                    ("options", 0.0),
                ]
            ],
        },
    }


def test_acceptance_allows_only_reconciled_intraday_life360_snapshot_fallback() -> None:
    scope = _execute_history_acceptance(_legacy_history_fallback())
    assert scope["estimated_ready"] is True
    assert scope["composition_keys"] == {"bemobi", "cash", "ona", "life360", "options"}

    for reason in ("missing_current_life360_holding", "display_composition_does_not_reconcile"):
        with pytest.raises(AssertionError):
            _execute_history_acceptance(_legacy_history_fallback(reason))

    bad_total = _legacy_history_fallback()
    bad_total["current"]["nav_total_mnok"] += 1.0
    with pytest.raises(AssertionError):
        _execute_history_acceptance(bad_total)

    bad_residual = _legacy_history_fallback()
    bad_residual["current"]["reconciliation_residual_mnok"] = 0.1
    with pytest.raises(AssertionError):
        _execute_history_acceptance(bad_residual)

    bad_policy = _legacy_history_fallback()
    bad_policy["composition_display_policy"] = "UNKNOWN"
    with pytest.raises(AssertionError):
        _execute_history_acceptance(bad_policy)


def _execute_buyback_archive_acceptance(archive: dict) -> None:
    step = _acceptance_step()
    begin = step.index("          # The permanent forecast archive replaces")
    end = step.index("          assert bemobi_dashboard.get('ready')", begin)
    exec(compile(dedent(step[begin:end]), "<production-buyback-archive-acceptance>", "exec"),
         {"buyback_archive": archive})


def test_production_acceptance_uses_archive_instead_of_removed_backtest() -> None:
    step = _acceptance_step()
    assert '"$base/api/buybacks/forecast-archive?${q}"' in step
    assert "buyback_archive = json.loads(Path('/tmp/otello-buyback-archive.json').read_text())" in step
    assert "buyback_dashboard.get('backtest')" not in step
    archived = {"captured_at": "2026-12-05T12:00:00Z", "state": "MATCHED",
                "actual_shares": 80, "base_shares": 100, "low_shares": 50,
                "high_shares": 150, "error_shares": 20, "within_range": True,
                "actual_url": "https://newsweb.oslobors.no/message/1"}
    reconstructed = {"state": "RECONSTRUCTED", "captured_at": None,
                     "low_shares": None, "high_shares": None, "within_range": None,
                     "actual_shares": 200, "base_shares": 100, "error_shares": -100}
    metrics = {"archived_weeks": 1, "matched_weeks": 1, "wmape_pct": 25,
               "within_range_pct": 100}
    payload = {"ready": True, "weeks": [archived], "reconstructed_weeks": [reconstructed],
               "metrics": metrics}
    _execute_buyback_archive_acceptance(payload)
    _execute_buyback_archive_acceptance({"ready": True, "weeks": [], "reconstructed_weeks": [],
        "metrics": {"archived_weeks": 0, "matched_weeks": 0, "wmape_pct": None, "within_range_pct": None}})
    with pytest.raises(AssertionError):
        _execute_buyback_archive_acceptance({**payload, "metrics": {**metrics, "matched_weeks": 2}})
    with pytest.raises(AssertionError):
        _execute_buyback_archive_acceptance({**payload, "metrics": {**metrics, "wmape_pct": 42.86}})
    with pytest.raises(AssertionError):
        _execute_buyback_archive_acceptance({**payload, "reconstructed_weeks": [{**reconstructed, "captured_at": "2026-12-01"}]})
    with pytest.raises(AssertionError):
        _execute_buyback_archive_acceptance({**payload, "weeks": [{**archived, "state": "RECONSTRUCTED"}]})
