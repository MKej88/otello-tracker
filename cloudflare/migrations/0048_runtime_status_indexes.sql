-- Bound runtime-status history lookups without changing the selected rows.
-- D1-only indexes: preserve status semantics, cache policy and financial data.
CREATE INDEX IF NOT EXISTS idx_runtime_job_name_id
    ON job_runs(job_name, id);

CREATE INDEX IF NOT EXISTS idx_runtime_source_health_source_id
    ON source_health(source_id, id);

CREATE INDEX IF NOT EXISTS idx_runtime_fx_observed_jd
    ON fx_rates(source_id, base_currency, quote_currency, julianday(observed_at));
