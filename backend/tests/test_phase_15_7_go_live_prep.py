from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RENDERER = ROOT / "cloudflare" / "tools" / "render_production_config.py"


def _load_renderer():
    spec = importlib.util.spec_from_file_location("render_production_config", RENDERER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _base_config() -> dict:
    return {
        "name": "otello-tracker-local",
        "main": "src/entry.py",
        "compatibility_date": "2026-08-18",
        "compatibility_flags": ["python_workers", "python_workflows"],
        "triggers": {"crons": ["*/30 * * * *"]},
        "workflows": [
            {
                "name": "otello-full-refresh",
                "binding": "FULL_REFRESH",
                "class_name": "FullRefreshWorkflow",
                "schedules": ["30 3 * * *"],
            }
        ],
        "assets": {"directory": "../frontend/dist", "binding": "ASSETS"},
        "d1_databases": [
            {
                "binding": "DB",
                "database_name": "otello-nav-local",
                "database_id": "00000000-0000-0000-0000-000000000001",
                "migrations_dir": "migrations",
            }
        ],
        "r2_buckets": [
            {"binding": "SOURCE_ARCHIVE", "bucket_name": "otello-source-archive-local"}
        ],
    }


def test_renderer_produces_paid_guardrails_and_workers_dev_bootstrap() -> None:
    renderer = _load_renderer()
    config = renderer.render_config(
        _base_config(),
        worker_name="otello-tracker",
        d1_database_id="11111111-2222-3333-4444-555555555555",
        d1_database_name="otello-nav",
        r2_bucket_name="otello-source-archive",
    )
    assert config["name"] == "otello-tracker"
    assert config["d1_databases"][0]["database_id"].startswith("11111111")
    assert config["d1_databases"][0]["database_name"] == "otello-nav"
    assert config["r2_buckets"][0]["bucket_name"] == "otello-source-archive"
    assert config["workers_dev"] is True
    assert "routes" not in config
    assert "cache" not in config
    assert config["exports"]["default"]["type"] == "worker"
    assert config["exports"]["default"]["cache"]["enabled"] is True
    assert config["observability"]["enabled"] is True
    assert config["observability"]["logs"]["enabled"] is True
    assert config["observability"]["logs"]["invocation_logs"] is True
    assert config["observability"]["logs"]["head_sampling_rate"] == 0.05
    assert config["observability"]["traces"]["enabled"] is True
    assert config["observability"]["traces"]["head_sampling_rate"] == 0.01
    assert config["limits"] == {"cpu_ms": 60000, "subrequests": 50000}
    assert config["triggers"]["crons"] == ["*/30 * * * *"]
    assert config["workflows"][0]["class_name"] == "FullRefreshWorkflow"


def test_renderer_uses_custom_domain_without_workers_dev() -> None:
    renderer = _load_renderer()
    revision = "0123456789abcdef0123456789abcdef01234567"
    config = renderer.render_config(
        _base_config(),
        worker_name="otello-tracker",
        d1_database_id="11111111-2222-3333-4444-555555555555",
        d1_database_name="otello-nav",
        r2_bucket_name="otello-source-archive",
        custom_domain="NAV.Example.com",
        status_email_to="owner@example.net",
        status_email_from="status@example.com",
        public_url="https://nav.example.com/",
        deployment_revision=revision,
    )
    assert config["workers_dev"] is False
    assert config["routes"] == [
        {"pattern": "nav.example.com", "custom_domain": True}
    ]
    assert config["send_email"][0]["name"] == "STATUS_EMAIL"
    assert config["vars"]["DEPLOYMENT_REVISION"] == revision


def test_renderer_rejects_custom_domain_without_deployment_revision() -> None:
    renderer = _load_renderer()
    try:
        renderer.render_config(
            _base_config(),
            worker_name="otello-tracker",
            d1_database_id="11111111-2222-3333-4444-555555555555",
            d1_database_name="otello-nav",
            r2_bucket_name="otello-source-archive",
            custom_domain="nav.example.com",
            status_email_to="owner@example.net",
            status_email_from="status@example.com",
            public_url="https://nav.example.com/",
        )
    except ValueError as exc:
        assert "deployment_revision" in str(exc)
    else:
        raise AssertionError("Custom-domain production config must require deployment_revision")


def test_deploy_workflow_is_guarded_and_runs_remote_acceptance() -> None:
    workflow = (ROOT / ".github" / "workflows" / "deploy-cloudflare.yml").read_text(
        encoding="utf-8"
    )
    assert "workflow_dispatch:" in workflow
    assert "CLOUDFLARE_DEPLOY_ENABLED" in workflow
    assert "environment: production" in workflow
    assert "CLOUDFLARE_API_TOKEN" in workflow
    assert "CLOUDFLARE_ACCOUNT_ID" in workflow
    assert "CLOUDFLARE_D1_DATABASE_ID" in workflow
    assert "CLOUDFLARE_WORKER_NAME" in workflow
    assert "CLOUDFLARE_D1_DATABASE_NAME" in workflow
    assert "CLOUDFLARE_R2_BUCKET_NAME" in workflow
    assert "CLOUDFLARE_CUSTOM_DOMAIN" in workflow
    assert "CLOUDFLARE_PUBLIC_URL" in workflow
    assert "OTELLO_DEPLOYMENT_REVISION" in workflow
    assert "CLOUDFLARE_PUBLIC_URL is required so every production deploy runs HTTP acceptance" in workflow
    assert "does not match" in workflow
    assert "CLOUDFLARE_WAF_COST_GUARD_READY" in workflow
    assert "WAF can protect /api/* before Worker invocation" in workflow
    assert "render_production_config.py" in workflow
    assert "d1 migrations apply DB --remote" in workflow
    assert "pywrangler deploy --config wrangler.production.jsonc" in workflow
    assert "Production HTTP acceptance" in workflow
    assert "/api/health" in workflow
    assert "revision_probe" in workflow
    assert "health.get('revision') == os.environ['EXPECTED_SHA']" in workflow
    assert "/api/dashboard/summary" in workflow
    assert "/api/dashboard/history?days=365&max_points=300" in workflow
    assert "/api/dashboard/economic" in workflow
    assert "/api/dashboard/fx-backtest" in workflow
    assert "/api/buybacks/forecast" in workflow
    assert "<title>Otello NAV-oversikt</title>" in workflow
    assert "summary.get('ready') is True" in workflow
    assert "history.get('ready') is True and history.get('points')" in workflow
    assert "economic.get('ready') is True" in workflow
    assert "economic.get('as_of_date') == summary.get('as_of_date')" in workflow
    assert "fx_backtest.get('ready') is True" in workflow
    assert "periods_ready') or 0) >= 2" in workflow
    assert "config['limits']['subrequests'] == 50000" in workflow
    assert "Warn when public URL acceptance is skipped" not in workflow


def test_rendered_production_config_is_gitignored() -> None:
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "cloudflare/wrangler.production.jsonc" in ignore


def test_production_deploy_validator_accepts_traffic_cron(tmp_path, monkeypatch) -> None:
    import json
    import textwrap

    env = {
        "CLOUDFLARE_WORKER_NAME": "otello-tracker",
        "CLOUDFLARE_D1_DATABASE_ID": "11111111-2222-3333-4444-555555555555",
        "CLOUDFLARE_D1_DATABASE_NAME": "otello-nav",
        "CLOUDFLARE_R2_BUCKET_NAME": "otello-source-archive",
        "CLOUDFLARE_CUSTOM_DOMAIN": "nav.example.com",
        "CLOUDFLARE_PUBLIC_URL": "https://nav.example.com",
        "CLOUDFLARE_STATUS_EMAIL_TO": "owner@example.net",
        "CLOUDFLARE_STATUS_EMAIL_FROM": "status@nav.example.com",
        "OTELLO_DEPLOYMENT_REVISION": "a" * 40,
        "CLOUDFLARE_ACCOUNT_ID": "a" * 32,
        "CLOUDFLARE_RUM_SITE_TAG": "b" * 32,
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    config_dir = tmp_path / "cloudflare"
    config_dir.mkdir()
    base_path = config_dir / "wrangler.jsonc"
    output_path = config_dir / "wrangler.production.jsonc"
    base_path.write_text((ROOT / "cloudflare" / "wrangler.jsonc").read_text())
    monkeypatch.setattr(
        "sys.argv", ["render_production_config", "--base", str(base_path), "--output", str(output_path)]
    )
    _load_renderer().main()

    rendered = json.loads(output_path.read_text())
    assert "0 4,5 * * *" in rendered["triggers"]["crons"]
    assert rendered["vars"]["TRAFFIC_ANALYTICS_SITE_TAG"] == env["CLOUDFLARE_RUM_SITE_TAG"]
    workflow = (ROOT / ".github/workflows/deploy-cloudflare.yml").read_text()
    validator = workflow.split("Validate rendered production config before remote changes", 1)[1]
    validator = validator.split("python - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
    monkeypatch.chdir(tmp_path)
    exec(compile(textwrap.dedent(validator), "production deploy config validator", "exec"), {})
