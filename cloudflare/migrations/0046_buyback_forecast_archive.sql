-- First observed eligible forecast per calendar trading week. No historical backfill.
CREATE TABLE buyback_forecast_archive (
    week_start TEXT PRIMARY KEY NOT NULL,
    week_end TEXT NOT NULL,
    program_external_id TEXT NOT NULL,
    forecast_as_of_date TEXT NOT NULL,
    methodology_version TEXT NOT NULL,
    captured_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    cutoff_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    CHECK (week_start <= week_end),
    CHECK (forecast_as_of_date < week_start),
    CHECK (julianday(captured_at) < julianday(cutoff_at))
);
