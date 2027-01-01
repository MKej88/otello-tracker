import sqlite3
from pathlib import Path

from app.history_events import CASH_HISTORY_QUERY


def test_report_revisions_and_historical_shares():
    worker = Path(__file__).resolve().parents[2] / "cloudflare/src/history_events.py"
    assert CASH_HISTORY_QUERY in worker.read_text()
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE cash_anchors(id, as_of_date, amount_nok, anchor_type);
        CREATE TABLE otello_share_counts(id, effective_from, effective_to, outstanding_shares);
        INSERT INTO cash_anchors VALUES
            (1,'2024-06-30','100','REPORTED'),
            (2,'2024-06-30','105','REPORTED'),
            (3,'2024-06-30','999','MANUAL_ADJUSTMENT'),
            (4,'2025-06-30','110','REPORTED'),
            (5,'2023-06-30','90','REPORTED');
        INSERT INTO otello_share_counts VALUES
            (1,'2024-01-01','2024-06-30',10),
            (2,'2024-07-01',NULL,9);
    """)
    assert db.execute(CASH_HISTORY_QUERY).fetchall() == [
        ("2023-06-30", "90", None),
        ("2024-06-30", "105", 10),
        ("2025-06-30", "110", 9),
    ]
