"""Idempotent schema for the Seats.aero integration.

Core domain tables remain in :mod:`app.db`.  These tables are either transport
state (cache/quota/jobs) or ingest-maintained award read models.
"""

import sqlite3


SCHEMA = """
CREATE TABLE IF NOT EXISTS seatsaero_api_cache (
  cache_key TEXT PRIMARY KEY,
  endpoint TEXT NOT NULL,
  params_json TEXT NOT NULL,
  response_json TEXT NOT NULL,
  response_headers_json TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_seatsaero_cache_expiry
  ON seatsaero_api_cache(expires_at);

CREATE TABLE IF NOT EXISTS seatsaero_quota_state (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  remaining INTEGER,
  observed_at TEXT,
  backoff_until TEXT
);

-- §3 quota meter: per-UTC-day local network-call counter.  Also declared in
-- app.db for full-app databases; repeated here so a bare SeatsAeroClient
-- (tests, scripts) can count without the core schema.
CREATE TABLE IF NOT EXISTS seatsaero_daily_usage (
  day TEXT PRIMARY KEY,
  calls INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS award_snapshot_programs (
  snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  source TEXT NOT NULL,
  PRIMARY KEY (snapshot_id, source)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS award_snapshot_scopes (
  snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  source TEXT NOT NULL,
  origin TEXT NOT NULL DEFAULT '*',
  destination TEXT NOT NULL DEFAULT '*',
  cabin TEXT NOT NULL DEFAULT '*',
  date_from TEXT NOT NULL DEFAULT '*',
  date_to TEXT NOT NULL DEFAULT '*',
  scope_kind TEXT NOT NULL,
  PRIMARY KEY (
    snapshot_id, source, origin, destination, cabin, date_from, date_to, scope_kind
  )
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS latest_awards (
  source TEXT NOT NULL,
  departure_date TEXT NOT NULL,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  cabin TEXT NOT NULL,
  mileage_cost INTEGER,
  total_taxes REAL,
  taxes_known INTEGER NOT NULL,
  remaining_seats INTEGER,
  direct INTEGER,
  airlines TEXT,
  seatsaero_id TEXT,
  raw_available INTEGER,
  flight_numbers TEXT,
  carriers TEXT,
  departs_at TEXT,
  arrives_at TEXT,
  snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  PRIMARY KEY (source, departure_date, origin, destination, cabin)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_latest_awards_route
  ON latest_awards(origin, destination, departure_date, cabin, mileage_cost);
CREATE INDEX IF NOT EXISTS idx_latest_awards_source
  ON latest_awards(source, cabin, departure_date);

-- Trip-granular companion to latest_awards.  The summary table is the fast
-- F5/F6 read model (one cheapest row per program); this table deliberately
-- retains every itinerary needed by exact-flight fallbacks and F15.
CREATE TABLE IF NOT EXISTS latest_award_itineraries (
  source TEXT NOT NULL,
  departure_date TEXT NOT NULL,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  cabin TEXT NOT NULL,
  itinerary_key TEXT NOT NULL,
  flight_key TEXT NOT NULL,
  flight_numbers TEXT,
  carriers TEXT,
  stops INTEGER,
  aircraft TEXT,
  departs_at TEXT,
  arrives_at TEXT,
  fare_class TEXT,
  mileage_cost INTEGER,
  total_taxes REAL,
  taxes_known INTEGER NOT NULL,
  remaining_seats INTEGER,
  raw_available INTEGER NOT NULL,
  seatsaero_id TEXT,
  snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  PRIMARY KEY (
    source, departure_date, origin, destination, cabin, itinerary_key
  )
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_latest_award_itinerary_route
  ON latest_award_itineraries(
    origin, destination, departure_date, cabin, source, mileage_cost
  );
CREATE INDEX IF NOT EXISTS idx_latest_award_itinerary_flight
  ON latest_award_itineraries(flight_key, departure_date, cabin, source);

-- A regional sweep only tracks routes it has actually returned at least
-- once.  Reusing this set on later identical sweeps lets an absence become a
-- real zero without claiming that '*' covered every possible airport pair.
CREATE TABLE IF NOT EXISTS award_sweep_routes (
  source TEXT NOT NULL,
  origin_region TEXT NOT NULL,
  destination_region TEXT NOT NULL,
  cabin TEXT NOT NULL,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  PRIMARY KEY (
    source, origin_region, destination_region, cabin, origin, destination
  )
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS award_nightly_snapshots (
  snapshot_id INTEGER PRIMARY KEY REFERENCES snapshots(id),
  scope_fingerprint TEXT NOT NULL,
  completed_at TEXT NOT NULL,
  state TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_award_nightly_scope
  ON award_nightly_snapshots(scope_fingerprint, snapshot_id);

CREATE TABLE IF NOT EXISTS award_reverse_reachability (
  destination TEXT NOT NULL,
  origin TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '',
  business_miles INTEGER,
  payload_json TEXT NOT NULL,
  refreshed_at TEXT NOT NULL,
  PRIMARY KEY (destination, origin, source)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS award_cash_fares (
  flight_number TEXT NOT NULL,
  departure_date TEXT NOT NULL,
  cabin TEXT NOT NULL,
  cash_fare REAL NOT NULL,
  currency TEXT NOT NULL DEFAULT 'USD',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (flight_number, departure_date, cabin)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS award_job_runs (
  id INTEGER PRIMARY KEY,
  job_name TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  state TEXT NOT NULL,
  calls INTEGER NOT NULL DEFAULT 0,
  rows_written INTEGER NOT NULL DEFAULT 0,
  snapshot_id INTEGER REFERENCES snapshots(id),
  detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_award_jobs_name_time
  ON award_job_runs(job_name, started_at DESC);

CREATE TABLE IF NOT EXISTS award_mispricing (
  id INTEGER PRIMARY KEY,
  detected_at TEXT NOT NULL,
  snapshot_id INTEGER,
  source TEXT NOT NULL,
  departure_date TEXT NOT NULL,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  cabin TEXT NOT NULL,
  flight_key TEXT NOT NULL,
  flight_numbers TEXT,
  mileage_cost INTEGER NOT NULL,
  median_mileage REAL NOT NULL,
  programs_sampled INTEGER NOT NULL,
  discount_pct REAL NOT NULL,
  UNIQUE (
    snapshot_id, source, departure_date, origin, destination, cabin, flight_key
  )
);

CREATE TABLE IF NOT EXISTS award_devaluations (
  id INTEGER PRIMARY KEY,
  detected_at TEXT NOT NULL,
  source TEXT NOT NULL,
  cabin TEXT NOT NULL,
  previous_snapshot_id INTEGER NOT NULL,
  current_snapshot_id INTEGER NOT NULL,
  route_dates_affected INTEGER NOT NULL,
  route_dates_tracked INTEGER NOT NULL,
  routes_affected INTEGER NOT NULL,
  routes_tracked INTEGER NOT NULL,
  median_shift_pct REAL NOT NULL,
  UNIQUE (source, cabin, current_snapshot_id)
);

CREATE INDEX IF NOT EXISTS idx_award_obs_route_source
  ON award_observations(origin, destination, departure_date, cabin, source, snapshot_id);
CREATE INDEX IF NOT EXISTS idx_award_trips_observation
  ON award_trips(award_observation_id);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create all integration-owned tables and indexes, idempotently."""

    # The first development schema keyed mispricing only at route/cabin
    # granularity.  Preserve any detections while upgrading it to exact
    # itinerary identity; ALTER cannot change a UNIQUE constraint in SQLite.
    scope_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(award_snapshot_scopes)")
    }
    if scope_columns and "date_from" not in scope_columns:
        conn.executescript("""
        ALTER TABLE award_snapshot_scopes RENAME TO award_snapshot_scopes_legacy;
        CREATE TABLE award_snapshot_scopes (
          snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
          source TEXT NOT NULL,
          origin TEXT NOT NULL DEFAULT '*',
          destination TEXT NOT NULL DEFAULT '*',
          cabin TEXT NOT NULL DEFAULT '*',
          date_from TEXT NOT NULL DEFAULT '*',
          date_to TEXT NOT NULL DEFAULT '*',
          scope_kind TEXT NOT NULL,
          PRIMARY KEY (
            snapshot_id,source,origin,destination,cabin,date_from,date_to,scope_kind
          )
        ) WITHOUT ROWID;
        INSERT INTO award_snapshot_scopes (
          snapshot_id,source,origin,destination,cabin,date_from,date_to,scope_kind
        )
        SELECT snapshot_id,source,origin,destination,cabin,'*','*',scope_kind
        FROM award_snapshot_scopes_legacy;
        DROP TABLE award_snapshot_scopes_legacy;
        """)
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(award_mispricing)")
    }
    if columns and "flight_key" not in columns:
        conn.executescript("""
        ALTER TABLE award_mispricing RENAME TO award_mispricing_legacy;
        CREATE TABLE award_mispricing (
          id INTEGER PRIMARY KEY,
          detected_at TEXT NOT NULL,
          snapshot_id INTEGER,
          source TEXT NOT NULL,
          departure_date TEXT NOT NULL,
          origin TEXT NOT NULL,
          destination TEXT NOT NULL,
          cabin TEXT NOT NULL,
          flight_key TEXT NOT NULL,
          flight_numbers TEXT,
          mileage_cost INTEGER NOT NULL,
          median_mileage REAL NOT NULL,
          programs_sampled INTEGER NOT NULL,
          discount_pct REAL NOT NULL,
          UNIQUE (
            snapshot_id, source, departure_date, origin, destination, cabin, flight_key
          )
        );
        INSERT INTO award_mispricing (
          id,detected_at,snapshot_id,source,departure_date,origin,destination,cabin,
          flight_key,flight_numbers,mileage_cost,median_mileage,programs_sampled,discount_pct
        )
        SELECT id,detected_at,snapshot_id,source,departure_date,origin,destination,cabin,
               '',NULL,mileage_cost,median_mileage,programs_sampled,discount_pct
        FROM award_mispricing_legacy;
        DROP TABLE award_mispricing_legacy;
        """)
    conn.executescript(SCHEMA)
    job_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(award_job_runs)")
    }
    if "snapshot_id" not in job_columns:
        conn.execute(
            "ALTER TABLE award_job_runs ADD COLUMN snapshot_id INTEGER REFERENCES snapshots(id)"
        )
    conn.commit()
