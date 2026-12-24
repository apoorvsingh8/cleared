"""v1.1 C4 — one-time FX backfill of pre-patch `latest_awards` rows to USD.

Bundle 4 moved FX conversion to the write edge (awards.normalise_*), so rows
written BEFORE that patch keep face (billed-currency) values until their
route's next refresh. This re-normalises them now, so the FX fix applies
everywhere immediately instead of lazily.

Which rows are still at face? The billed currency was never stored, so the
scope was established empirically (v1.1, 2026-07-22) from award_observations
history — same seatsaero_id observed across the patch boundary:

- snapshots ingested through 2026-07-22T06:11Z wrote FACE values
  (aeroplan later-vs-earlier tax ratio 1.0);
- snapshots from 2026-07-22T16:31Z (id 82) on wrote CONVERTED values
  (ratio 0.7106 = the CAD rate in config/fx_rates.json);
- aeroplan is the only source that both bills non-USD (CAD — confirmed in
  ROUTEMAXX-EVIDENCE and by the observed ratio) and has pre-patch rows.
  united and lufthansa measured ratio 1.0 across the boundary (USD-billed);
  turkish/singapore never report taxes; every other source has no
  pre-boundary rows.
- the 06:11–16:31 gap contains exactly one ambiguous write (snapshot 78,
  SFO→YYZ aeroplan): value-indistinguishable, so it is NOT backfilled here —
  refresh that route through the app's write edge instead (documented in the
  v1.1 report).

Idempotent: converted rows are recorded in `fx_backfill_log` (with the old
and new values, so the run is auditable and reversible) and skipped on any
re-run.

Run:  .venv/bin/python scripts/fx_backfill.py [--db data/cleared.db] [--dry-run]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, fx  # noqa: E402

# Proven-face boundary: every snapshot at or before this instant wrote face
# values; the first proven-converted snapshot is 2026-07-22T16:31:07Z.
FACE_BOUNDARY = "2026-07-22T06:12"

# Source -> billed currency, for sources with pre-boundary rows only.
# Established empirically (see module docstring); extend ONLY with evidence.
BILLED_CURRENCY = {"aeroplan": "CAD"}

LOG_TABLE = """
CREATE TABLE IF NOT EXISTS fx_backfill_log (
  source TEXT NOT NULL, departure_date TEXT NOT NULL, origin TEXT NOT NULL,
  destination TEXT NOT NULL, cabin TEXT NOT NULL,
  currency TEXT NOT NULL, rate REAL NOT NULL,
  face_value REAL NOT NULL, usd_value REAL NOT NULL,
  backfilled_at TEXT NOT NULL,
  PRIMARY KEY (source, departure_date, origin, destination, cabin)
)
"""


def backfill(conn: sqlite3.Connection, *, dry_run: bool = False) -> dict:
    conn.row_factory = sqlite3.Row
    conn.execute(LOG_TABLE)
    stamp = datetime.now(timezone.utc).isoformat()
    converted = 0
    skipped_logged = 0
    no_rate = 0
    for source, currency in BILLED_CURRENCY.items():
        rate = fx.rates().get(currency)
        if rate is None:
            # never invent a rate — leave at face, it stays labelled lazily
            no_rate += 1
            continue
        rows = conn.execute(
            "SELECT a.source, a.departure_date, a.origin, a.destination,"
            " a.cabin, a.total_taxes FROM latest_awards a"
            " JOIN snapshots s ON s.id = a.snapshot_id"
            " WHERE a.source = ? AND a.taxes_known = 1 AND a.total_taxes > 0"
            " AND s.ingested_at <= ?", (source, FACE_BOUNDARY)).fetchall()
        for row in rows:
            key = (row["source"], row["departure_date"], row["origin"],
                   row["destination"], row["cabin"])
            already = conn.execute(
                "SELECT 1 FROM fx_backfill_log WHERE source=? AND"
                " departure_date=? AND origin=? AND destination=? AND cabin=?",
                key).fetchone()
            if already:
                skipped_logged += 1
                continue
            face = float(row["total_taxes"])
            usd = round(face * rate, 2)
            if not dry_run:
                conn.execute(
                    "UPDATE latest_awards SET total_taxes=? WHERE source=?"
                    " AND departure_date=? AND origin=? AND destination=?"
                    " AND cabin=?", (usd, *key))
                conn.execute(
                    "INSERT INTO fx_backfill_log (source, departure_date,"
                    " origin, destination, cabin, currency, rate, face_value,"
                    " usd_value, backfilled_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (*key, currency, rate, face, usd, stamp))
            converted += 1
    if not dry_run:
        conn.commit()
    return {"converted": converted, "skipped_already_logged": skipped_logged,
            "sources_missing_rate": no_rate, "dry_run": dry_run}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=None, help="database path override")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    db_path = Path(args.db) if args.db else config.db_path()
    conn = sqlite3.connect(db_path)
    try:
        result = backfill(conn, dry_run=args.dry_run)
    finally:
        conn.close()
    print(f"db: {db_path}")
    for key, value in result.items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()
