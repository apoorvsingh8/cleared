"""SQLite schema and connections.

The schema is created idempotently on startup. There is no migration
framework; new columns/tables should be added with `CREATE ... IF NOT EXISTS`
or guarded ALTERs in init_db.
"""

import sqlite3
import threading
from queue import Empty, LifoQueue
from pathlib import Path

SCHEMA = """
-- One row per EXPORT SESSION, not per file
CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY,
  ingested_at TEXT NOT NULL,       -- ISO8601 UTC
  source TEXT NOT NULL DEFAULT 'seatsaero_csv',
  classes_present TEXT NOT NULL,   -- comma-separated, e.g. "IN,PN,PZ,RN,XN,ZN"
  file_count INTEGER NOT NULL,
  row_count INTEGER,
  skipped_count INTEGER
);

-- One row per file within a snapshot, for the ingest log
CREATE TABLE IF NOT EXISTS snapshot_files (
  id INTEGER PRIMARY KEY,
  snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  source_filename TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  fare_class TEXT NOT NULL,
  file_mtime TEXT NOT NULL,        -- basis for resolving relative last_seen
  row_count INTEGER,
  skipped_count INTEGER
);

CREATE TABLE IF NOT EXISTS observations (
  id INTEGER PRIMARY KEY,
  snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  departure_date TEXT NOT NULL,    -- YYYY-MM-DD
  flight_number TEXT NOT NULL,
  aircraft TEXT,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  fare_class TEXT NOT NULL,        -- PZ, PN, RN, IN, XN, ZN
  seats INTEGER NOT NULL,
  last_seen_raw TEXT,              -- "4 hours ago"
  last_seen_at TEXT,               -- resolved ISO8601, coarse
  UNIQUE (snapshot_id, departure_date, flight_number, origin, destination, fare_class)
);

CREATE INDEX IF NOT EXISTS idx_obs_route ON observations (origin, destination, departure_date);
CREATE INDEX IF NOT EXISTS idx_obs_flight ON observations (flight_number, departure_date);
CREATE INDEX IF NOT EXISTS idx_obs_class ON observations (fare_class);
CREATE INDEX IF NOT EXISTS idx_obs_snapshot ON observations (snapshot_id);
CREATE INDEX IF NOT EXISTS idx_obs_key ON observations
  (departure_date, flight_number, origin, destination, fare_class, snapshot_id);
CREATE INDEX IF NOT EXISTS idx_files_hash ON snapshot_files (content_hash);

-- Literal ingest-maintained read model from PRD §3.2.  A row is advanced to
-- every snapshot that tracked its fare class, including a zero when the key
-- disappeared.  Inventory requests never derive "latest per key" from the
-- append-only observations table.
CREATE TABLE IF NOT EXISTS latest_observations (
  departure_date TEXT NOT NULL,
  flight_number TEXT NOT NULL,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  fare_class TEXT NOT NULL,
  aircraft TEXT,
  seats INTEGER NOT NULL,
  prev_seats INTEGER,
  delta INTEGER,
  last_seen_raw TEXT,
  last_seen_at TEXT,
  snapshot_id INTEGER NOT NULL,
  first_seen_snapshot_id INTEGER,
  first_available_snapshot_id INTEGER,
  observed_count INTEGER,
  tracked_count INTEGER,
  peak_seats INTEGER,
  peak_snapshot_id INTEGER,
  zero_streak INTEGER NOT NULL DEFAULT 0,
  days_tracked INTEGER NOT NULL DEFAULT 0,
  days_with_inventory INTEGER NOT NULL DEFAULT 0,
  last_tracked_day TEXT,
  last_inventory_day TEXT,
  dow_0 INTEGER NOT NULL DEFAULT 0,
  dow_1 INTEGER NOT NULL DEFAULT 0,
  dow_2 INTEGER NOT NULL DEFAULT 0,
  dow_3 INTEGER NOT NULL DEFAULT 0,
  dow_4 INTEGER NOT NULL DEFAULT 0,
  dow_5 INTEGER NOT NULL DEFAULT 0,
  dow_6 INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (departure_date, flight_number, origin, destination, fare_class)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_latest_date ON latest_observations (departure_date);
CREATE INDEX IF NOT EXISTS idx_latest_route ON latest_observations
  (origin, destination, departure_date);
CREATE INDEX IF NOT EXISTS idx_latest_class ON latest_observations (fare_class, seats);
CREATE INDEX IF NOT EXISTS idx_latest_flight ON latest_observations
  (flight_number, departure_date);

CREATE TABLE IF NOT EXISTS watchlist (
  id INTEGER PRIMARY KEY,
  origin TEXT,                     -- nullable = wildcard
  destination TEXT,                -- nullable = wildcard
  flight_number TEXT,              -- nullable
  date_from TEXT,                  -- nullable
  date_to TEXT,                    -- nullable
  fare_classes TEXT,               -- comma-separated, nullable = all
  label TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT
);

-- ---------------------------------------------------------------- v2: trips

CREATE TABLE IF NOT EXISTS trips (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,              -- "Europe Sept 2026"
  start_date TEXT,
  end_date TEXT,
  party_size INTEGER DEFAULT 1,
  notes TEXT
);

-- RouteMaxx / Trips lifecycle: an unconfirmed trip holds candidate options
-- (journey snapshots at capture time — never live data). Confirming one
-- promotes it to the itinerary and archives, not deletes, the rest.
-- source is open on purpose: normal Search becomes a producer later.
CREATE TABLE IF NOT EXISTS trip_options (
  id INTEGER PRIMARY KEY,
  trip_id INTEGER NOT NULL REFERENCES trips(id),
  source TEXT NOT NULL DEFAULT 'routemaxx',   -- routemaxx | search | manual
  direction TEXT NOT NULL DEFAULT 'outbound', -- outbound | return | oneway
  status TEXT NOT NULL DEFAULT 'candidate',   -- candidate | confirmed | archived
  created_at TEXT NOT NULL,
  captured_at TEXT NOT NULL,                  -- snapshot freshness marker
  summary TEXT NOT NULL,                      -- JSON: denormalised list row
  journey TEXT NOT NULL                       -- JSON: the full Journey snapshot
);

CREATE INDEX IF NOT EXISTS idx_trip_options_trip ON trip_options (trip_id, status);

-- Saved-object history for trip options (Bundle 1 §3): one row per option per
-- axis per re-price, mirroring watch_checks. Options are LIVE objects with a
-- time series — this supersedes the "frozen snapshot" comment above.
-- axis 'total' carries a journey's blended out-of-pocket; cash/award/upgrade
-- carry the same units as watch_checks (cash USD, award miles, upgrade seats).
CREATE TABLE IF NOT EXISTS trip_option_checks (
  id INTEGER PRIMARY KEY,
  option_id INTEGER NOT NULL REFERENCES trip_options(id),
  axis TEXT NOT NULL,              -- cash | award | upgrade | total
  value REAL,
  detail TEXT,                     -- JSON: program, taxes, cpp, price_level…
  note TEXT,                       -- 'created', 'refresh', 'cash axis added'…
  checked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_option_checks
  ON trip_option_checks (option_id, axis, checked_at);

CREATE TABLE IF NOT EXISTS bookings (
  id INTEGER PRIMARY KEY,
  trip_id INTEGER REFERENCES trips(id),
  confirmation TEXT,               -- PNR, e.g. N5MLZE
  partner_confirmation TEXT,       -- operating carrier's own record locator
  ticket_number TEXT,
  booked_at TEXT,
  total_paid REAL,
  currency TEXT DEFAULT 'USD',
  notes TEXT
);

CREATE TABLE IF NOT EXISTS segments (
  id INTEGER PRIMARY KEY,
  booking_id INTEGER NOT NULL REFERENCES bookings(id),
  seq INTEGER NOT NULL,            -- order within the booking
  departure_date TEXT NOT NULL,
  flight_number TEXT NOT NULL,     -- marketing flight, e.g. UA58
  operating_carrier TEXT,          -- e.g. LH, AZ. Null = UA metal
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  depart_time TEXT,
  arrive_time TEXT,
  aircraft TEXT,
  cabin TEXT,                      -- economy | premium_plus | business | first
  fare_class TEXT,                 -- booked revenue class, e.g. R, S, D
  seat TEXT,
  upgrade_status TEXT,             -- none | waitlisted | cleared | requested
  upgrade_instrument TEXT,         -- pluspoints | miles | cpu
  upgrade_target_class TEXT,       -- PZ | RN | PN
  upgrade_eligible INTEGER,
  upgrade_pluspoints_cost INTEGER
);

CREATE INDEX IF NOT EXISTS idx_segments_booking ON segments (booking_id, seq);
CREATE INDEX IF NOT EXISTS idx_segments_flight ON segments (flight_number, departure_date);

-- --------------------------------------------------------------- v2: assets

CREATE TABLE IF NOT EXISTS assets (
  id INTEGER PRIMARY KEY,
  program_code TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL,              -- pluspoints | ffc | etc | miles | points | pqp | pqf
  label TEXT NOT NULL,             -- "PlusPoints", "FFC N5MLZE", "United miles"
  program TEXT,                    -- UA | LH | Amex MR | Chase UR | Bonvoy
  amount REAL NOT NULL,
  unit TEXT NOT NULL,              -- points | usd | miles | pqp | segments
  expires_on TEXT,                 -- nullable
  last_activity TEXT,
  reference TEXT,                  -- PNR the credit came from
  spend_down INTEGER DEFAULT 0,
  non_replenishable INTEGER DEFAULT 0,
  account_last4 TEXT,
  updated_at TEXT NOT NULL,
  notes TEXT
);

CREATE TABLE IF NOT EXISTS asset_history (
  id INTEGER PRIMARY KEY,
  asset_id INTEGER NOT NULL REFERENCES assets(id),
  amount REAL NOT NULL,
  delta REAL,
  reason TEXT,
  related_redemption_id INTEGER,
  recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cards (
  id INTEGER PRIMARY KEY,
  issuer TEXT NOT NULL,
  name TEXT NOT NULL,
  earns_program_code TEXT,
  opened_on TEXT,
  annual_fee REAL,
  renews_on TEXT,
  status TEXT DEFAULT 'open',
  welcome_bonus_amount REAL,
  welcome_bonus_spend REAL,
  welcome_bonus_deadline TEXT,
  welcome_bonus_progress REAL,
  notes TEXT
);

CREATE TABLE IF NOT EXISTS card_credits (
  id INTEGER PRIMARY KEY,
  card_id INTEGER NOT NULL REFERENCES cards(id),
  label TEXT NOT NULL,
  amount REAL NOT NULL,
  period TEXT NOT NULL,
  period_start TEXT NOT NULL,
  used_amount REAL DEFAULT 0,
  auto_reset INTEGER DEFAULT 1
);

-- Automatic credit resets retain the closed period rather than replacing a
-- fact with zero.  The source credit may later be edited or deleted, so the
-- archive intentionally stores the identifying fields needed to render it.
CREATE TABLE IF NOT EXISTS card_credit_history (
  id INTEGER PRIMARY KEY,
  card_credit_id INTEGER NOT NULL,
  card_id INTEGER NOT NULL,
  label TEXT NOT NULL,
  amount REAL NOT NULL,
  period TEXT NOT NULL,
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  used_amount REAL NOT NULL,
  archived_at TEXT NOT NULL,
  UNIQUE (card_credit_id, period_start)
);

CREATE TABLE IF NOT EXISTS transfer_partners (
  id INTEGER PRIMARY KEY,
  from_program TEXT NOT NULL,
  to_program TEXT NOT NULL,
  ratio REAL NOT NULL,
  transfer_time TEXT,
  minimum INTEGER,
  active INTEGER DEFAULT 1,
  updated_at TEXT NOT NULL,
  UNIQUE (from_program, to_program)
);

CREATE TABLE IF NOT EXISTS transfer_bonuses (
  id INTEGER PRIMARY KEY,
  from_program TEXT NOT NULL,
  to_program TEXT NOT NULL,
  bonus_pct REAL NOT NULL,
  starts_on TEXT,
  ends_on TEXT NOT NULL,
  is_targeted INTEGER DEFAULT 0,
  verified_on_my_account INTEGER DEFAULT 0,
  source TEXT,
  added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS redemptions (
  id INTEGER PRIMARY KEY,
  redeemed_on TEXT NOT NULL,
  program_code TEXT NOT NULL,
  miles_spent REAL NOT NULL,
  cash_paid REAL DEFAULT 0,
  cash_alternative REAL,
  cpp REAL,
  balance_deducted INTEGER NOT NULL DEFAULT 1,
  description TEXT NOT NULL,
  booking_id INTEGER REFERENCES bookings(id),
  transfer_id INTEGER,
  notes TEXT
);

-- A redemption can consume more than one same-program balance.  Recording
-- the exact allocation makes edits/deletes reversible without guessing which
-- asset was originally debited.
CREATE TABLE IF NOT EXISTS redemption_asset_allocations (
  redemption_id INTEGER NOT NULL REFERENCES redemptions(id),
  asset_id INTEGER NOT NULL REFERENCES assets(id),
  amount REAL NOT NULL,
  PRIMARY KEY (redemption_id, asset_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS transfers (
  id INTEGER PRIMARY KEY,
  transferred_on TEXT NOT NULL,
  from_program TEXT NOT NULL,
  to_program TEXT NOT NULL,
  points_sent REAL NOT NULL,
  miles_received REAL NOT NULL,
  bonus_pct REAL DEFAULT 0,
  from_asset_id INTEGER REFERENCES assets(id),
  to_asset_id INTEGER REFERENCES assets(id),
  notes TEXT
);

-- United qualification has two paths: PQP + PQF together (path A), or a
-- higher PQP total on its own (path B). One pair of columns cannot express
-- that, so path B and the current balances live here too.
CREATE TABLE IF NOT EXISTS status_targets (
  id INTEGER PRIMARY KEY,
  program TEXT NOT NULL,           -- UA MileagePlus
  tier TEXT NOT NULL,              -- 1K
  pqp_required INTEGER,            -- path A points
  pqf_required INTEGER,            -- path A flights
  qualification_year INTEGER,
  qualification_ends TEXT,
  pqp_only_required INTEGER,       -- path B points, no flight requirement
  current_pqp INTEGER,             -- entered in Settings; falls back to assets
  current_pqf INTEGER
);

-- F4 eligibility is time-varying.  A new row is appended only when the
-- derived state changes, allowing the UI to explain an overnight flip.
CREATE TABLE IF NOT EXISTS upgrade_state_history (
  id INTEGER PRIMARY KEY,
  segment_id INTEGER NOT NULL REFERENCES segments(id),
  state TEXT NOT NULL,
  target_class TEXT,
  pluspoints_cost INTEGER,
  seats INTEGER,
  balance REAL,
  recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_asset_history_asset_time
  ON asset_history (asset_id, recorded_at);
CREATE INDEX IF NOT EXISTS idx_redemptions_program_date
  ON redemptions (program_code, redeemed_on);
CREATE INDEX IF NOT EXISTS idx_card_credit_history_card_period
  ON card_credit_history (card_id, period_start);
CREATE INDEX IF NOT EXISTS idx_upgrade_state_segment_time
  ON upgrade_state_history (segment_id, recorded_at);

-- ----------------------------------------------------- v2: reference data

-- Read-only after first boot; loaded from config/airports.csv
CREATE TABLE IF NOT EXISTS ref_airports (
  iata TEXT PRIMARY KEY,
  icao TEXT,
  name TEXT, city TEXT, country TEXT,
  latitude REAL, longitude REAL,
  tz_offset REAL, tz TEXT, tz_name TEXT
);

-- User corrections/additions; always win over ref_* and observations
CREATE TABLE IF NOT EXISTS user_airports (
  iata TEXT PRIMARY KEY,
  name TEXT, city TEXT, country TEXT,
  latitude REAL, longitude REAL, tz TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_flights (
  flight_number TEXT PRIMARY KEY,
  origin TEXT, destination TEXT,
  aircraft TEXT, operating_carrier TEXT,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS positioning_costs (
  id INTEGER PRIMARY KEY,
  from_airport TEXT NOT NULL,
  to_airport TEXT NOT NULL,
  cost_usd REAL NOT NULL,
  mode TEXT NOT NULL,
  hours REAL,
  updated_at TEXT NOT NULL
);

-- --------------------------------------------------------- award inventory

CREATE TABLE IF NOT EXISTS award_observations (
  id INTEGER PRIMARY KEY,
  snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  source TEXT NOT NULL,
  departure_date TEXT NOT NULL,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  cabin TEXT NOT NULL,
  mileage_cost INTEGER,
  total_taxes REAL,                -- normalized USD; raw API cents divided once
  taxes_known INTEGER NOT NULL,
  remaining_seats INTEGER,
  direct INTEGER,
  airlines TEXT,
  seatsaero_id TEXT,
  raw_available INTEGER,
  UNIQUE (snapshot_id, source, departure_date, origin, destination, cabin)
);

CREATE INDEX IF NOT EXISTS idx_award_route ON award_observations
  (origin, destination, departure_date);
CREATE INDEX IF NOT EXISTS idx_award_source ON award_observations (source, cabin);

CREATE TABLE IF NOT EXISTS award_trips (
  id INTEGER PRIMARY KEY,
  award_observation_id INTEGER NOT NULL REFERENCES award_observations(id),
  flight_numbers TEXT,
  carriers TEXT,
  stops INTEGER,
  aircraft TEXT,
  departs_at TEXT,
  arrives_at TEXT,
  fare_class TEXT,
  mileage_cost INTEGER,
  total_taxes REAL,
  remaining_seats INTEGER
);

CREATE TABLE IF NOT EXISTS program_routes (
  source TEXT NOT NULL,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  refreshed_at TEXT NOT NULL,
  PRIMARY KEY (source, origin, destination)
);

-- ------------------------------------------------- derived read state (perf)
--
-- These tables hold nothing that is not computable from `observations`. They
-- exist because every view needs "the latest observation per natural key",
-- which costs a full pass over the whole history table; computing it once per
-- ingest instead of once per request is what keeps the views fast as history
-- grows. app/derived.py owns them; ingest rebuilds them. Source rows are only
-- ever read.

-- One row per flight-date, six classes pivoted inline (c_ = current seats,
-- p_ = previous observation's seats). Exactly the shape the inventory table
-- renders. WITHOUT ROWID so the primary key is the clustered, covering index
-- that serves both the default ordering and pagination.
CREATE TABLE IF NOT EXISTS flight_current (
  departure_date TEXT NOT NULL,
  flight_number  TEXT NOT NULL,
  origin         TEXT NOT NULL,
  destination    TEXT NOT NULL,
  aircraft       TEXT,
  c_in INTEGER, p_in INTEGER,
  c_pn INTEGER, p_pn INTEGER,
  c_pz INTEGER, p_pz INTEGER,
  c_rn INTEGER, p_rn INTEGER,
  c_xn INTEGER, p_xn INTEGER,
  c_zn INTEGER, p_zn INTEGER,
  last_seen_at  TEXT,
  last_seen_raw TEXT,
  PRIMARY KEY (departure_date, flight_number, origin, destination)
) WITHOUT ROWID;

-- origin/dest filters: Inventory chips, History's Load, band-cell drill-in,
-- the watchlist route cards and ⌘K route search.
-- Per-snapshot, per-class seat totals: the band, on every view, every 30s.
CREATE TABLE IF NOT EXISTS class_totals (
  snapshot_id INTEGER NOT NULL,
  fare_class  TEXT NOT NULL,
  total_seats INTEGER NOT NULL,
  PRIMARY KEY (snapshot_id, fare_class)
) WITHOUT ROWID;

-- Precomputed scalars and small blobs (row counts, aircraft suggestions, the
-- cached changed-since-last-ingest payload).
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT
);

-- ----------------------------------------------------- SerpApi cash + deals
--
-- SerpApi prices are DOLLARS as returned (2095 means $2,095). They are stored
-- verbatim in price_usd. Seats.aero taxes arrive in CENTS and are divided by
-- 100 exactly once, in taxes_from_api. The two conventions are opposite and
-- both live in this schema; never apply one table's rule to the other.

CREATE TABLE IF NOT EXISTS cash_observations (
  id INTEGER PRIMARY KEY,
  origin TEXT NOT NULL, destination TEXT NOT NULL,
  departure_date TEXT NOT NULL, cabin TEXT NOT NULL,
  flight_numbers TEXT, operating_carriers TEXT,
  price_usd REAL, booking_method TEXT, fare_brand TEXT, seats_remaining INTEGER,
  price_level TEXT, typical_low REAL, typical_high REAL,
  fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cash_route ON cash_observations
  (origin, destination, departure_date, cabin);

-- §4.4 cash quality: the free Google price_history series that arrives with
-- price_insights on every Flights call, one row per search that carried one.
CREATE TABLE IF NOT EXISTS cash_price_history (
  id INTEGER PRIMARY KEY,
  origin TEXT NOT NULL, destination TEXT NOT NULL, cabin TEXT NOT NULL,
  departure_date TEXT NOT NULL,
  series_json TEXT NOT NULL,       -- [[unix_ts, dollars], ...] verbatim
  price_level TEXT, typical_low REAL, typical_high REAL,
  fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cash_history_route ON cash_price_history
  (origin, destination, cabin, fetched_at);

-- §3 quota meter: local per-UTC-day Seats.aero network-call counter, so
-- awards_used/limit is knowable even when rate-limit headers are absent.
CREATE TABLE IF NOT EXISTS seatsaero_daily_usage (
  day TEXT PRIMARY KEY,            -- YYYY-MM-DD UTC
  calls INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS deal_observations (
  id INTEGER PRIMARY KEY,
  origin TEXT NOT NULL, destination TEXT NOT NULL, destination_city TEXT,
  price_usd REAL, average_price_usd REAL, discount_pct INTEGER,
  airline TEXT, start_date TEXT, end_date TEXT, stops INTEGER,
  serpapi_flight_link TEXT, fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_deal_origin ON deal_observations (origin, fetched_at);

CREATE TABLE IF NOT EXISTS watches (
  id INTEGER PRIMARY KEY,
  origin TEXT, destination TEXT, departure_date TEXT, date_range_end TEXT,
  cabin TEXT, programs TEXT, label TEXT,
  cash_alert_below REAL, award_alert_below INTEGER, upgrade_alert_any INTEGER DEFAULT 0,
  created_at TEXT NOT NULL, last_checked TEXT
);
CREATE TABLE IF NOT EXISTS watch_pins (
  id INTEGER PRIMARY KEY,
  watch_id INTEGER NOT NULL REFERENCES watches(id),
  kind TEXT NOT NULL, detail TEXT NOT NULL, baseline_value REAL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_watch_pins_watch ON watch_pins (watch_id);

-- One row per watch per axis per re-price run. Deltas and sparklines on the
-- Watching page come from this history, never from mixed sources, so a delta
-- is always against the watch's own prior value.
CREATE TABLE IF NOT EXISTS watch_checks (
  id INTEGER PRIMARY KEY,
  watch_id INTEGER NOT NULL REFERENCES watches(id),
  axis TEXT NOT NULL,              -- cash | award | upgrade
  value REAL,                      -- cash USD | award miles | upgrade seats
  detail TEXT,                     -- JSON: program, taxes, flight, price_level
  checked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_watch_checks ON watch_checks (watch_id, axis, checked_at);

-- Alerts fire once per threshold crossing. A row opens when the value first
-- crosses the threshold and closes (cleared_at set) when it returns; a new
-- alert can only be inserted while no open row exists for that watch+kind.
CREATE TABLE IF NOT EXISTS watch_alerts (
  id INTEGER PRIMARY KEY,
  watch_id INTEGER NOT NULL REFERENCES watches(id),
  kind TEXT NOT NULL,              -- cash_below | award_below | upgrade_open
  threshold REAL,
  value REAL,
  fired_at TEXT NOT NULL,
  cleared_at TEXT,
  acknowledged INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_watch_alerts_open ON watch_alerts (watch_id, kind, cleared_at);

CREATE TABLE IF NOT EXISTS ref_places (
  kgmid TEXT PRIMARY KEY, name TEXT, type TEXT, primary_iata TEXT
);

-- SerpApi response cache. Autocomplete responses hold for 1 hour per §C;
-- flights/deals entries are short-lived request coalescing, not a price cache.
CREATE TABLE IF NOT EXISTS serpapi_cache (
  cache_key TEXT PRIMARY KEY,
  engine TEXT NOT NULL,
  params_json TEXT NOT NULL,
  response_json TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_serp_expiry ON serpapi_cache(expires_at);

-- F16 first-release facts are immutable once observed. Keeping one row per
-- departure lets the route-level release window be rebuilt without touching
-- the append-only observations table on a request.
CREATE TABLE IF NOT EXISTS inventory_first_releases (
  departure_date TEXT NOT NULL,
  flight_number TEXT NOT NULL,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  fare_class TEXT NOT NULL,
  first_snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  released_at TEXT NOT NULL,
  days_before_departure INTEGER NOT NULL,
  release_dow INTEGER NOT NULL,
  PRIMARY KEY (departure_date, flight_number, origin, destination, fare_class)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_first_releases_route
  ON inventory_first_releases
  (flight_number, origin, destination, fare_class, days_before_departure);

-- RouteMaxx solve history (History tab + same-day re-search cache). One row
-- per COMPLETED solve; result_payload is the exact solve2 response the
-- client rendered live, so a re-view reuses the live render path verbatim.
-- award_status is a solve-time copy of the payload's own integrity verdict
-- (searched|partial|skipped|failed|not_requested) for index badges — it is
-- never re-derived from payload emptiness (v1.6 contract).
CREATE TABLE IF NOT EXISTS solve_history (
  id INTEGER PRIMARY KEY,
  request_hash TEXT NOT NULL,      -- sha256 of the canonical request; cache key
  request_params TEXT NOT NULL,    -- canonical request JSON (re-runnable by Refresh)
  result_payload TEXT NOT NULL,    -- assembled solve2 response, verbatim
  award_status TEXT NOT NULL,      -- integrity badge, captured at solve time
  journey_count INTEGER NOT NULL DEFAULT 0,
  solved_at TEXT NOT NULL,
  spend_json TEXT NOT NULL,        -- the solve's fired summary (calls by provider)
  source TEXT NOT NULL DEFAULT 'fresh'  -- fresh | refresh
);
CREATE INDEX IF NOT EXISTS idx_solve_history_hash
  ON solve_history (request_hash, solved_at);
CREATE INDEX IF NOT EXISTS idx_solve_history_at ON solve_history (solved_at);

-- Route-level F16 distribution, refreshed in the ingest transaction. The
-- endpoint performs only primary-key lookups against this and the latest model.
CREATE TABLE IF NOT EXISTS release_pattern_stats (
  flight_number TEXT NOT NULL,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  fare_class TEXT NOT NULL,
  departure_samples INTEGER NOT NULL,
  median_days_before_departure REAL,
  dow_0 INTEGER NOT NULL DEFAULT 0,
  dow_1 INTEGER NOT NULL DEFAULT 0,
  dow_2 INTEGER NOT NULL DEFAULT 0,
  dow_3 INTEGER NOT NULL DEFAULT 0,
  dow_4 INTEGER NOT NULL DEFAULT 0,
  dow_5 INTEGER NOT NULL DEFAULT 0,
  dow_6 INTEGER NOT NULL DEFAULT 0,
  updated_snapshot_id INTEGER NOT NULL,
  PRIMARY KEY (flight_number, origin, destination, fare_class)
) WITHOUT ROWID;

"""


# Bulk CSV exports can contain hundreds of thousands of rows. Maintaining
# every secondary B-tree row-by-row is much slower than SQLite's sorted index
# build. These are dropped and recreated inside the same ingest transaction,
# so concurrent WAL readers continue to see the previous committed schema.
OBSERVATION_INDEX_SQL = {
    "idx_obs_route": "CREATE INDEX idx_obs_route ON observations (origin, destination, departure_date)",
    "idx_obs_flight": "CREATE INDEX idx_obs_flight ON observations (flight_number, departure_date)",
    "idx_obs_class": "CREATE INDEX idx_obs_class ON observations (fare_class)",
    "idx_obs_snapshot": "CREATE INDEX idx_obs_snapshot ON observations (snapshot_id)",
    "idx_obs_key": "CREATE INDEX idx_obs_key ON observations (departure_date, flight_number, origin, destination, fare_class, snapshot_id)",
}

LATEST_INDEX_SQL = {
    "idx_latest_date": "CREATE INDEX idx_latest_date ON latest_observations (departure_date)",
    "idx_latest_route": "CREATE INDEX idx_latest_route ON latest_observations (origin, destination, departure_date)",
    "idx_latest_class": "CREATE INDEX idx_latest_class ON latest_observations (fare_class, seats)",
    "idx_latest_flight": "CREATE INDEX idx_latest_flight ON latest_observations (flight_number, departure_date)",
}


def drop_observation_indexes_for_bulk(conn: sqlite3.Connection) -> None:
    for name in OBSERVATION_INDEX_SQL:
        conn.execute(f"DROP INDEX IF EXISTS {name}")
    # Removed legacy cache index: latest_observations now owns that read path.
    conn.execute("DROP INDEX IF EXISTS idx_obs_pivot")


def create_observation_indexes(conn: sqlite3.Connection) -> None:
    for sql in OBSERVATION_INDEX_SQL.values():
        conn.execute(sql.replace("CREATE INDEX", "CREATE INDEX IF NOT EXISTS", 1))


def drop_read_model_indexes_for_bulk(conn: sqlite3.Connection) -> None:
    """Drop only rebuildable secondary indexes during a large ingest.

    The primary keys remain in force, so uniqueness and the natural-key read
    contract are never relaxed. Sorted bulk index builds are substantially
    cheaper than maintaining seven secondary B-trees row by row.
    """
    for name in (*LATEST_INDEX_SQL, "idx_fc_route", "idx_fc_flight", "idx_fc_seen"):
        conn.execute(f"DROP INDEX IF EXISTS {name}")


def create_read_model_indexes(conn: sqlite3.Connection) -> None:
    for sql in LATEST_INDEX_SQL.values():
        conn.execute(sql.replace("CREATE INDEX", "CREATE INDEX IF NOT EXISTS", 1))


def connect(path: Path | str, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open a configured SQLite connection.

    Ingest and migrations use this directly.  Request handlers borrow from
    the small pool below so they do not open a new database connection on
    every HTTP request.
    """
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # Set only affects a brand-new database (existing databases retain their
    # established page size). Larger pages keep the million-row B-trees
    # shallower and make the required post-ingest index builds substantially
    # cheaper without changing SQLite semantics.
    conn.execute("PRAGMA page_size = 8192")
    # WAL: readers are never blocked by the ingest writer. NORMAL is the
    # correct partner pragma — with WAL it still cannot corrupt the database,
    # it only risks losing the last commits on an OS crash, and the source
    # CSVs are archived in _ingested/ so a lost snapshot is re-ingestable.
    conn.execute("PRAGMA journal_mode = WAL")
    from app.storage import configure
    configure(conn)
    conn.execute("PRAGMA synchronous = NORMAL")
    # The default 2 MB page cache is far too small for a 160 MB database; the
    # memory map lets scans read pages without a copy through the heap.
    conn.execute("PRAGMA cache_size = -64000")     # 64 MB, PRD §11.1
    conn.execute("PRAGMA mmap_size = 268435456")   # 256 MB
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA threads = 4")             # parallel bulk index sorts
    return conn


class _ConnectionPool:
    def __init__(self, path: Path | str, max_size: int = 8):
        self.path = str(Path(path).resolve())
        self.max_size = max_size
        self.available: LifoQueue[sqlite3.Connection] = LifoQueue(max_size)
        self.created = 0
        self.lock = threading.Lock()

    def acquire(self) -> "_PooledConnection":
        try:
            conn = self.available.get_nowait()
        except Empty:
            with self.lock:
                if self.created < self.max_size:
                    conn = connect(self.path, check_same_thread=False)
                    self.created += 1
                else:
                    conn = None
            if conn is None:
                conn = self.available.get(timeout=30)
        return _PooledConnection(self, conn)

    def release(self, conn: sqlite3.Connection) -> None:
        # Closing a sqlite3 connection used to roll back an exception path.
        # Preserve that behavior before making the connection reusable.
        if conn.in_transaction:
            conn.rollback()
        self.available.put(conn)

    def close(self) -> None:
        while True:
            try:
                self.available.get_nowait().close()
            except Empty:
                break


class _PooledConnection:
    """Connection proxy whose close() returns it to the bounded pool."""
    def __init__(self, pool: _ConnectionPool, conn: sqlite3.Connection):
        self._pool = pool
        self._conn = conn
        self._released = False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self) -> None:
        if not self._released:
            self._released = True
            self._pool.release(self._conn)


_pools: dict[str, _ConnectionPool] = {}
_pools_lock = threading.Lock()


def pooled_connection(path: Path | str) -> _PooledConnection:
    key = str(Path(path).resolve())
    with _pools_lock:
        pool = _pools.get(key)
        if pool is None:
            pool = _pools[key] = _ConnectionPool(key)
    return pool.acquire()


def close_pools() -> None:
    with _pools_lock:
        pools = list(_pools.values())
        _pools.clear()
    for pool in pools:
        pool.close()


# Columns added after the first release. CREATE TABLE IF NOT EXISTS will not
# add them to a database that already exists, so they are applied by hand.
ADDED_COLUMNS = [
    # Multi-city codes (EUR, QBA, …): a saved search must re-run with the
    # exact expansion it warned about, so the set is stored, not re-derived.
    ("watches", "is_multicity", "INTEGER NOT NULL DEFAULT 0"),
    ("watches", "expanded_airports", "TEXT"),
    # Saved-object model (Bundle 1 §3): a watch keeps the exact query that
    # created it (Refresh re-runs it), the FULL detail payload Search rendered
    # (nothing flattens on save), and the set of axes it actively re-prices.
    # tracked_axes NULL = legacy watch = all three axes.
    ("watches", "original_query", "TEXT"),
    ("watches", "detail", "TEXT"),
    ("watches", "tracked_axes", "TEXT"),
    ("watch_checks", "note", "TEXT"),
    ("trip_options", "original_query", "TEXT"),
    ("trip_options", "detail", "TEXT"),
    ("trip_options", "watch_id", "INTEGER REFERENCES watches(id)"),
    ("trip_options", "last_repriced_at", "TEXT"),
    ("trips", "party_size", "INTEGER DEFAULT 1"),
    # Trips lifecycle (RouteMaxx bundle): every pre-existing trip is a real
    # booked itinerary, so the backfill default is 'confirmed'.
    ("trips", "status", "TEXT NOT NULL DEFAULT 'confirmed'"),
    ("trips", "confirmed_option_id", "INTEGER"),
    ("trips", "created_at", "TEXT"),
    ("segments", "upgrade_eligible", "INTEGER"),
    ("segments", "upgrade_pluspoints_cost", "INTEGER"),
    ("assets", "program_code", "TEXT"),
    ("assets", "last_activity", "TEXT"),
    ("assets", "spend_down", "INTEGER DEFAULT 0"),
    ("assets", "non_replenishable", "INTEGER DEFAULT 0"),
    ("assets", "account_last4", "TEXT"),
    ("asset_history", "delta", "REAL"),
    ("asset_history", "reason", "TEXT"),
    ("asset_history", "related_redemption_id", "INTEGER"),
    ("redemptions", "balance_deducted", "INTEGER NOT NULL DEFAULT 1"),
    ("status_targets", "pqp_only_required", "INTEGER"),
    ("status_targets", "qualification_ends", "TEXT"),
    ("status_targets", "current_pqp", "INTEGER"),
    ("status_targets", "current_pqf", "INTEGER"),
    ("transfers", "from_asset_id", "INTEGER REFERENCES assets(id)"),
    ("transfers", "to_asset_id", "INTEGER REFERENCES assets(id)"),
    ("ref_airports", "tz_name", "TEXT"),
    ("latest_observations", "first_available_snapshot_id", "INTEGER"),
    ("latest_observations", "observed_count", "INTEGER"),
    ("latest_observations", "tracked_count", "INTEGER"),
    ("latest_observations", "peak_seats", "INTEGER"),
    ("latest_observations", "peak_snapshot_id", "INTEGER"),
    ("latest_observations", "zero_streak", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_observations", "days_tracked", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_observations", "days_with_inventory", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_observations", "last_tracked_day", "TEXT"),
    ("latest_observations", "last_inventory_day", "TEXT"),
    ("latest_observations", "dow_0", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_observations", "dow_1", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_observations", "dow_2", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_observations", "dow_3", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_observations", "dow_4", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_observations", "dow_5", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_observations", "dow_6", "INTEGER NOT NULL DEFAULT 0"),
    # Bundle 2 §1: cash_observations holds one row PER FLIGHT (not one per
    # search), so each row carries its own itinerary facts and the §4.6
    # on-time flags. batch_key groups the rows of one search write.
    ("cash_observations", "departs_at", "TEXT"),
    ("cash_observations", "arrives_at", "TEXT"),
    ("cash_observations", "stops", "INTEGER"),
    ("cash_observations", "duration_minutes", "INTEGER"),
    ("cash_observations", "often_delayed", "INTEGER"),
    ("cash_observations", "overnight", "INTEGER"),
    ("cash_observations", "is_best", "INTEGER"),
    ("cash_observations", "batch_key", "TEXT"),
]

POST_MIGRATION_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_assets_program_expiry "
    "ON assets (program_code, expires_on, id)",
)


def _add_missing_columns(conn) -> None:
    for table, column, decl in ADDED_COLUMNS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    for sql in POST_MIGRATION_INDEX_SQL:
        conn.execute(sql)


def _backfill_renamed_columns(conn) -> None:
    """Populate PRD column names retained alongside legacy compatibility."""
    asset_cols = {r[1] for r in conn.execute("PRAGMA table_info(assets)")}
    if {"program", "program_code"} <= asset_cols:
        conn.execute(
            "UPDATE assets SET program_code=COALESCE(NULLIF(program_code,''), program,"
            " CASE WHEN kind IN ('pluspoints','pqp','pqf') THEN 'united' ELSE '' END)"
            " WHERE program_code IS NULL OR program_code=''"
        )
    airport_cols = {r[1] for r in conn.execute("PRAGMA table_info(ref_airports)")}
    if {"tz", "tz_name"} <= airport_cols:
        conn.execute("UPDATE ref_airports SET tz_name=tz"
                     " WHERE tz_name IS NULL AND tz IS NOT NULL")


def init_db(path: Path | str) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        _add_missing_columns(conn)
        _backfill_renamed_columns(conn)
        conn.commit()
        # Additive migration only: preserve every source observation and build
        # the PRD §3.2 read model if this database predates it.
        from app import derived
        derived.backfill_latest_if_needed(conn)
        derived.backfill_patterns_if_needed(conn)
    finally:
        conn.close()
