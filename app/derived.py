"""Derived (materialized) read state.

Every view used to re-derive the same thing at request time: "the latest
observation per natural key". That is a full pass over `observations` —
637k rows and growing — for a page of 50 flight-dates, and it happened on
the dashboard, the inventory table, the history table and the band alike.

This module computes that state once per ingest and stores it:

  latest_observations
                  the literal PRD §3.2 read model, advanced inside the same
                  transaction as each snapshot.  Missing keys become zero
                  only when their fare class was present in the snapshot.

  flight_current  one row per flight-date, the six classes pivoted inline
                  with their previous seat counts (the exact shape the
                  inventory table renders)
  class_totals    per-snapshot, per-class seat totals (the band)
  meta            small precomputed scalars/blobs: row counts, the aircraft
                  suggestion list, the cached "changed since last ingest"
                  payload

Nothing here mutates an append-only source row. `advance_latest` maintains the
literal read model incrementally; `rebuild` refreshes optional support caches
from that read model, never by finding a latest row in `observations`.
"""

import json
import logging
import sqlite3
import threading
import time
from datetime import date

from app.ingest.seatsaero_csv import KNOWN_CLASSES

log = logging.getLogger("cleared.derived")

# Only one rebuild at a time, whatever thread asks for it.
_rebuild_lock = threading.Lock()

# Column list of flight_current, in table order. The pivot SELECT below must
# produce exactly these, in this order.
FLIGHT_CURRENT_COLUMNS = (
    ["departure_date", "flight_number", "origin", "destination", "aircraft"]
    + [f"{p}_{c.lower()}" for c in KNOWN_CLASSES for p in ("c", "p")]
    + ["last_seen_at", "last_seen_raw"]
)

# Support-cache pivot.  The public inventory query performs the same pivot in
# SQL directly against latest_observations; this table remains for secondary
# routes such as command search and can never disagree with the literal model.
_CLS_COLS = ",\n           ".join(
    f"MAX(CASE WHEN fare_class='{c}' THEN seats END) AS c_{c.lower()},"
    f" MAX(CASE WHEN fare_class='{c}' THEN prev_seats END) AS p_{c.lower()}"
    for c in KNOWN_CLASSES
)

PIVOT_SQL = f"""
    SELECT departure_date, flight_number, origin, destination,
           MAX(aircraft) AS aircraft,
           {_CLS_COLS},
           MAX(last_seen_at) AS last_seen_at,
           MAX(last_seen_raw) AS last_seen_raw
    FROM latest_observations
    GROUP BY departure_date, flight_number, origin, destination
"""


# -------------------------------------------------------- literal read model

def advance_latest(conn: sqlite3.Connection, snapshot_id: int,
                   classes_present: list[str] | tuple[str, ...] | set[str]) -> None:
    """Advance `latest_observations` to one newly inserted snapshot.

    The caller must already have inserted the snapshot and its observations
    and must own the surrounding transaction.  First, every known key in a
    tracked class advances to an observed zero.  Actual rows then overwrite
    those zeros.  A class absent from the batch is not touched at all, which
    preserves the PRD's missing-class-vs-observed-zero distinction.
    """
    classes = [c for c in KNOWN_CLASSES if c in set(classes_present)]
    if not classes:
        return
    marks = ",".join("?" for _ in classes)
    snapshot = conn.execute(
        "SELECT ingested_at FROM snapshots WHERE id=?", (snapshot_id,)
    ).fetchone()
    if not snapshot:
        raise ValueError(f"snapshot {snapshot_id} not found")
    snapshot_day = str(snapshot["ingested_at"])[:10]
    snapshot_dow = date.fromisoformat(snapshot_day).weekday()

    # Advancing all existing keys first is what turns a disappeared row into
    # zero without inserting a synthetic observation into the source table.
    conn.execute(
        f"UPDATE latest_observations SET "
        "prev_seats=seats, seats=0, delta=-seats, snapshot_id=?, "
        "tracked_count=COALESCE(tracked_count, 0)+1, "
        "zero_streak=COALESCE(zero_streak, 0)+1, "
        "days_tracked=COALESCE(days_tracked, 0)"
        " + CASE WHEN last_tracked_day IS NULL OR last_tracked_day<>? THEN 1 ELSE 0 END, "
        "last_tracked_day=? "
        f"WHERE fare_class IN ({marks})",
        (snapshot_id, snapshot_day, snapshot_day, *classes),
    )

    dow_values = ", ".join(
        f"CASE WHEN seats>0 AND {snapshot_dow}={index} THEN 1 ELSE 0 END"
        for index in range(7)
    )
    dow_updates = ",".join(
        f" dow_{index}=COALESCE(latest_observations.dow_{index},0)+excluded.dow_{index}"
        for index in range(7)
    )
    conn.execute(
        "INSERT INTO latest_observations ("
        " departure_date, flight_number, origin, destination, fare_class,"
        " aircraft, seats, prev_seats, delta, last_seen_raw, last_seen_at,"
        " snapshot_id, first_seen_snapshot_id, first_available_snapshot_id,"
        " observed_count, tracked_count, peak_seats, peak_snapshot_id, zero_streak,"
        " days_tracked, days_with_inventory, last_tracked_day, last_inventory_day,"
        " dow_0,dow_1,dow_2,dow_3,dow_4,dow_5,dow_6)"
        " SELECT departure_date, flight_number, origin, destination, fare_class,"
        " aircraft, seats, NULL, NULL, last_seen_raw, last_seen_at, snapshot_id,"
        " snapshot_id, CASE WHEN seats>0 THEN snapshot_id END,"
        " CASE WHEN seats>0 THEN 1 ELSE 0 END, 1, seats, snapshot_id,"
        " CASE WHEN seats>0 THEN 0 ELSE 1 END, 1,"
        " CASE WHEN seats>0 THEN 1 ELSE 0 END, ?,"
        " CASE WHEN seats>0 THEN ? END, " + dow_values +
        " FROM observations WHERE snapshot_id = ?"
        " ON CONFLICT(departure_date, flight_number, origin, destination, fare_class)"
        " DO UPDATE SET"
        " aircraft=COALESCE(excluded.aircraft, latest_observations.aircraft),"
        " seats=excluded.seats,"
        " delta=CASE WHEN latest_observations.prev_seats IS NULL THEN NULL"
        "            ELSE excluded.seats-latest_observations.prev_seats END,"
        " last_seen_raw=excluded.last_seen_raw,"
        " last_seen_at=excluded.last_seen_at,"
        " snapshot_id=excluded.snapshot_id,"
        " first_available_snapshot_id="
        "   COALESCE(latest_observations.first_available_snapshot_id,"
        "            excluded.first_available_snapshot_id),"
        " observed_count=COALESCE(latest_observations.observed_count, 0)"
        "                + CASE WHEN excluded.seats > 0 THEN 1 ELSE 0 END,"
        " peak_snapshot_id=CASE"
        "   WHEN excluded.seats>COALESCE(latest_observations.peak_seats,-1)"
        "   THEN excluded.snapshot_id"
        "   ELSE COALESCE(latest_observations.peak_snapshot_id,excluded.snapshot_id) END,"
        " peak_seats=MAX(COALESCE(latest_observations.peak_seats,0),excluded.seats),"
        " zero_streak=CASE WHEN excluded.seats>0 THEN 0"
        "                  ELSE latest_observations.zero_streak END,"
        " days_with_inventory=COALESCE(latest_observations.days_with_inventory,0)"
        "   + CASE WHEN excluded.seats>0"
        "               AND (latest_observations.last_inventory_day IS NULL"
        "                    OR latest_observations.last_inventory_day<>excluded.last_inventory_day)"
        "          THEN 1 ELSE 0 END,"
        " last_inventory_day=CASE WHEN excluded.seats>0 THEN excluded.last_inventory_day"
        "                         ELSE latest_observations.last_inventory_day END,"
        + dow_updates,
        (snapshot_day, snapshot_day, snapshot_id),
    )


def _record_first_releases(conn: sqlite3.Connection, snapshot_id: int) -> None:
    """Persist first-positive facts for keys that flipped in this snapshot."""
    snapshot = conn.execute(
        "SELECT ingested_at FROM snapshots WHERE id=?", (snapshot_id,)
    ).fetchone()
    if not snapshot:
        raise ValueError(f"snapshot {snapshot_id} not found")
    released_at = str(snapshot["ingested_at"])
    released_day = released_at[:10]
    release_dow = date.fromisoformat(released_day).weekday()
    conn.execute(
        "INSERT OR IGNORE INTO inventory_first_releases ("
        " departure_date,flight_number,origin,destination,fare_class,"
        " first_snapshot_id,released_at,days_before_departure,release_dow)"
        " SELECT departure_date,flight_number,origin,destination,fare_class,"
        " ?,?,CAST(julianday(departure_date)-julianday(?) AS INTEGER),?"
        " FROM latest_observations"
        " WHERE first_available_snapshot_id=? AND seats>0",
        (snapshot_id, released_at, released_day, release_dow, snapshot_id),
    )


def _rebuild_release_pattern_stats(conn: sqlite3.Connection, snapshot_id: int,
                                   *, affected_only: bool) -> None:
    """Aggregate release distributions, optionally only for touched routes."""
    if affected_only:
        conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS affected_release_routes ("
            " flight_number TEXT NOT NULL,origin TEXT NOT NULL,destination TEXT NOT NULL,"
            " fare_class TEXT NOT NULL,"
            " PRIMARY KEY(flight_number,origin,destination,fare_class)) WITHOUT ROWID"
        )
        conn.execute("DELETE FROM affected_release_routes")
        conn.execute(
            "INSERT INTO affected_release_routes"
            " SELECT DISTINCT flight_number,origin,destination,fare_class"
            " FROM inventory_first_releases WHERE first_snapshot_id=?",
            (snapshot_id,),
        )
        if not conn.execute("SELECT 1 FROM affected_release_routes LIMIT 1").fetchone():
            return
        conn.execute(
            "DELETE FROM release_pattern_stats AS p"
            " WHERE EXISTS (SELECT 1 FROM affected_release_routes AS a"
            " WHERE a.flight_number=p.flight_number AND a.origin=p.origin"
            " AND a.destination=p.destination AND a.fare_class=p.fare_class)"
        )
        source = (
            " FROM inventory_first_releases AS f"
            " JOIN affected_release_routes AS a USING"
            " (flight_number,origin,destination,fare_class)"
        )
    else:
        conn.execute("DELETE FROM release_pattern_stats")
        source = " FROM inventory_first_releases AS f"

    conn.execute(
        "WITH ranked AS ("
        " SELECT f.flight_number,f.origin,f.destination,f.fare_class,"
        " f.days_before_departure,f.release_dow,"
        " ROW_NUMBER() OVER (PARTITION BY f.flight_number,f.origin,f.destination,f.fare_class"
        "                    ORDER BY f.days_before_departure) AS rn,"
        " COUNT(*) OVER (PARTITION BY f.flight_number,f.origin,f.destination,f.fare_class) AS n"
        + source +
        "), grouped AS ("
        " SELECT flight_number,origin,destination,fare_class,MAX(n) AS samples,"
        " AVG(CASE WHEN rn IN ((n+1)/2,(n+2)/2) THEN days_before_departure END) AS median_days,"
        " SUM(release_dow=0) AS d0,SUM(release_dow=1) AS d1,SUM(release_dow=2) AS d2,"
        " SUM(release_dow=3) AS d3,SUM(release_dow=4) AS d4,SUM(release_dow=5) AS d5,"
        " SUM(release_dow=6) AS d6"
        " FROM ranked GROUP BY flight_number,origin,destination,fare_class)"
        " INSERT INTO release_pattern_stats ("
        " flight_number,origin,destination,fare_class,departure_samples,"
        " median_days_before_departure,dow_0,dow_1,dow_2,dow_3,dow_4,dow_5,dow_6,"
        " updated_snapshot_id)"
        " SELECT flight_number,origin,destination,fare_class,samples,median_days,"
        " d0,d1,d2,d3,d4,d5,d6,? FROM grouped",
        (snapshot_id,),
    )


def advance_patterns(conn: sqlite3.Connection, snapshot_id: int) -> None:
    """Advance F16 materializations inside the source snapshot transaction."""
    _record_first_releases(conn, snapshot_id)
    _rebuild_release_pattern_stats(conn, snapshot_id, affected_only=True)
    meta_set(conn, "pattern_snapshot_id", snapshot_id)


def backfill_patterns_if_needed(conn: sqlite3.Connection) -> bool:
    """One-time, additive migration for the F16 release-pattern tables.

    Unlike the live path this reads `observations` rather than replaying
    `_record_first_releases` per snapshot.  Replay would test `seats>0`
    against the *final* state of `latest_observations`, so any key that was
    released and later went to zero would be dropped from its own release
    history — the opposite of what a release record means.  The earliest
    snapshot in which a key was ever positive is the first release, and that
    is a single grouped read of the source table.
    """
    if not conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]:
        return False
    if conn.execute("SELECT 1 FROM inventory_first_releases LIMIT 1").fetchone():
        return False

    own_transaction = not conn.in_transaction
    if own_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT OR IGNORE INTO inventory_first_releases ("
            " departure_date,flight_number,origin,destination,fare_class,"
            " first_snapshot_id,released_at,days_before_departure,release_dow)"
            " SELECT o.departure_date,o.flight_number,o.origin,o.destination,"
            " o.fare_class,o.snapshot_id,s.ingested_at,"
            " CAST(julianday(o.departure_date)"
            "      - julianday(substr(s.ingested_at,1,10)) AS INTEGER),"
            # strftime('%w') is Sunday=0; date.weekday() on the live path is
            # Monday=0. Without this shift every weekday column is off by one.
            " (CAST(strftime('%w', substr(s.ingested_at,1,10)) AS INTEGER) + 6) % 7"
            " FROM (SELECT departure_date,flight_number,origin,destination,"
            "       fare_class,MIN(snapshot_id) AS snapshot_id"
            "       FROM observations WHERE seats>0"
            "       GROUP BY departure_date,flight_number,origin,destination,"
            "       fare_class) AS o"
            " JOIN snapshots AS s ON s.id=o.snapshot_id"
        )
        latest = latest_snapshot_id(conn)
        if latest:
            _rebuild_release_pattern_stats(conn, latest, affected_only=False)
            meta_set(conn, "pattern_snapshot_id", latest)
        if own_transaction:
            conn.commit()
    except Exception:
        if own_transaction:
            conn.rollback()
        raise
    count = conn.execute(
        "SELECT COUNT(*) FROM inventory_first_releases").fetchone()[0]
    log.info("backfilled %d first-release rows", count)
    return True


def backfill_latest_if_needed(conn: sqlite3.Connection) -> bool:
    """One-time, additive migration for databases created before PRD §3.2.

    Source observations are never changed.  Replaying snapshots through the
    same function used by live ingest guarantees identical disappearance and
    missing-class semantics.  The transaction makes the new table appear
    either complete or empty after a crash.
    """
    obs_count = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    latest_count = conn.execute("SELECT COUNT(*) FROM latest_observations").fetchone()[0]
    if not obs_count or latest_count:
        return False

    own_transaction = not conn.in_transaction
    if own_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        for snap in conn.execute(
                "SELECT id, classes_present FROM snapshots"
                " WHERE source='seatsaero_csv' ORDER BY id").fetchall():
            classes = [c for c in (snap["classes_present"] or "").split(",") if c]
            advance_latest(conn, snap["id"], classes)
        # The optional pivot cache may have been built with the old semantics.
        conn.execute("DELETE FROM meta WHERE key = 'derived_snapshot_id'")
        meta_set(conn, "latest_backfill_observation_count", obs_count)
        if own_transaction:
            conn.commit()
    except Exception:
        if own_transaction:
            conn.rollback()
        raise
    log.info("backfilled latest_observations from %d source rows", obs_count)
    return True


# ------------------------------------------------------------------- meta

def meta_get(conn: sqlite3.Connection, key: str, default=None):
    try:
        r = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:      # table not created yet
        return default
    return r[0] if r else default


def meta_set(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)"
                 " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, str(value)))


def meta_int(conn: sqlite3.Connection, key: str, default=None):
    v = meta_get(conn, key)
    if v is None:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def meta_json(conn: sqlite3.Connection, key: str, default=None):
    v = meta_get(conn, key)
    if v is None:
        return default
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- staleness

def latest_snapshot_id(conn: sqlite3.Connection) -> int:
    r = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM snapshots WHERE source='seatsaero_csv'"
    ).fetchone()
    return r[0] or 0


def is_stale(conn: sqlite3.Connection) -> bool:
    """True when the derived tables do not reflect the newest snapshot."""
    return meta_int(conn, "derived_snapshot_id", -1) != latest_snapshot_id(conn)


# ------------------------------------------------------------------ rebuild

def rebuild(conn: sqlite3.Connection, *, manage_transaction: bool = True,
            observation_count: int | None = None,
            aircraft_values: list[str] | None = None,
            snapshot_class_totals: dict[str, int] | None = None) -> None:
    """Recompute support caches from the literal read model.

    Safe to call repeatedly. Runs in one transaction so readers on other
    connections either see the whole previous state or the whole new one —
    with WAL they are never blocked by it.
    """
    snap_id = latest_snapshot_id(conn)
    log.info("rebuilding derived state for snapshot %s", snap_id)

    if manage_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        cols = ", ".join(FLIGHT_CURRENT_COLUMNS)
        conn.execute("DELETE FROM flight_current")
        conn.execute(f"INSERT INTO flight_current ({cols}) {PIVOT_SQL}")

        if snapshot_class_totals is None:
            conn.execute("DELETE FROM class_totals")
            conn.execute(
                "INSERT INTO class_totals (snapshot_id, fare_class, total_seats)"
                " SELECT snapshot_id, fare_class, COALESCE(SUM(seats), 0)"
                " FROM observations GROUP BY snapshot_id, fare_class")
        else:
            conn.execute("DELETE FROM class_totals WHERE snapshot_id = ?", (snap_id,))
            conn.executemany(
                "INSERT INTO class_totals (snapshot_id, fare_class, total_seats)"
                " VALUES (?, ?, ?)",
                [(snap_id, fare_class, total)
                 for fare_class, total in snapshot_class_totals.items()],
            )

        obs = (observation_count if observation_count is not None else
               conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0])
        fc = conn.execute("SELECT COUNT(*) FROM flight_current").fetchone()[0]
        aircraft = (aircraft_values if aircraft_values is not None else
                    [r[0] for r in conn.execute(
                        "SELECT DISTINCT aircraft FROM observations WHERE aircraft IS NOT NULL"
                        " ORDER BY aircraft")])

        meta_set(conn, "observation_count", obs)
        meta_set(conn, "flight_current_count", fc)
        meta_set(conn, "aircraft_json", json.dumps(aircraft))
        # Mark current before computing the cached changes payload, so the
        # helper below reads the fresh tables rather than recursing.
        meta_set(conn, "derived_snapshot_id", snap_id)
        # The "changed since last ingest" payload is allowed to inspect raw
        # snapshot pairs here because this runs at ingest, never on a request.
        from app import queries
        payload = queries.changes_since_previous(conn, _live=True)
        meta_set(conn, "changes_json", json.dumps(payload))
        conn.execute("DELETE FROM meta WHERE key = 'changes_top_json'")
        if manage_transaction:
            conn.commit()
    except Exception:
        if manage_transaction:
            conn.rollback()
        raise
    log.info("derived state rebuilt: %d flight-dates, %d observations", fc, obs)


def ensure_fresh(conn: sqlite3.Connection) -> bool:
    """Rebuild if stale. Returns True when a rebuild ran.

    Called at startup and by the read paths that depend on derived state. The
    staleness test is two indexed lookups (~0.02 ms), so the normal case — the
    ingest already rebuilt it — costs nothing. It matters when a snapshot was
    committed but the rebuild that follows it did not finish: serving one slow
    request that repairs the state is right, serving fast wrong numbers is not.
    """
    if not is_stale(conn):
        return False
    with _rebuild_lock:
        if not is_stale(conn):     # another thread got there first
            return False
        log.warning("derived state is stale — rebuilding before serving")
        rebuild(conn)
    return True
