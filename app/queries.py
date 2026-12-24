"""Read-side helpers: current state, history series, deltas, dashboard.

History semantics: an observation is unique per snapshot; the same flight in
three exports is three rows. "Current" always means the latest snapshot in
which a natural key appeared. Disappearance (present in snapshot N, absent in
N+1) is computed here at read time as seats = 0 — no synthetic rows are ever
inserted, so the raw data stays faithful.
"""

import sqlite3

NATURAL_KEY = ("departure_date", "flight_number", "origin", "destination", "fare_class")

# Whitelist for the ?sort= parameter -> actual ORDER BY fragments.
SORT_COLUMNS = {
    "departure_date": "departure_date",
    "flight_number": "flight_number",
    "origin": "origin",
    "destination": "destination",
    "fare_class": "fare_class",
    "seats": "seats",
    "last_seen_at": "last_seen_at",
    "delta": "(seats - COALESCE(prev_seats, 0))",
}


def _class_in_snapshot(fare_class: str) -> str:
    """SQL fragment: does snapshots.classes_present contain this class?"""
    return "(',' || s.classes_present || ',') LIKE '%,' || ? || ',%'"


def latest_observations(conn: sqlite3.Connection, *, fare_classes=None, origin=None,
                        dest=None, date_from=None, date_to=None, min_seats=None,
                        flight=None, fresh_hours=None, sort="departure_date",
                        descending=False, page=1, page_size=50):
    """Compatibility wrapper over the ingest-maintained literal read model."""
    from app import queries_v2

    return queries_v2.latest_rows(
        conn, fare_classes=fare_classes, origin=origin, dest=dest,
        date_from=date_from, date_to=date_to, min_seats=min_seats,
        flight=flight, fresh_hours=fresh_hours, sort=sort,
        descending=descending, page=page, page_size=page_size,
    )


def key_history(conn: sqlite3.Connection, departure_date, flight_number, origin,
                destination, fare_class) -> dict | None:
    """Full seat-count series for one natural key, oldest snapshot first.

    The series covers every snapshot that *included this fare class* from the
    key's first appearance onward. Snapshots where the key is absent count as
    seats = 0 (computed here, never stored). Snapshots that didn't contain the
    class's file at all are excluded — absence there proves nothing.
    """
    obs = conn.execute(
        "SELECT o.snapshot_id, o.seats, o.aircraft, o.last_seen_raw, o.last_seen_at,"
        " s.ingested_at FROM observations o JOIN snapshots s ON s.id = o.snapshot_id"
        " WHERE departure_date = ? AND flight_number = ? AND origin = ?"
        " AND destination = ? AND fare_class = ? ORDER BY o.snapshot_id",
        (departure_date, flight_number, origin, destination, fare_class),
    ).fetchall()
    if not obs:
        return None
    by_snapshot = {r["snapshot_id"]: r for r in obs}
    first_id = obs[0]["snapshot_id"]

    snaps = conn.execute(
        f"SELECT s.id, s.ingested_at FROM snapshots s"
        f" WHERE s.source='seatsaero_csv' AND s.id >= ?"
        f" AND {_class_in_snapshot(fare_class)} ORDER BY s.id",
        (first_id, fare_class),
    ).fetchall()

    series = []
    for s in snaps:
        r = by_snapshot.get(s["id"])
        series.append({
            "snapshot_id": s["id"],
            "ingested_at": s["ingested_at"],
            "seats": r["seats"] if r else 0,
            "observed": r is not None,
        })
    seats_series = [p["seats"] for p in series]
    latest = obs[-1]
    return {
        "key": {"departure_date": departure_date, "flight_number": flight_number,
                "origin": origin, "destination": destination, "fare_class": fare_class},
        "aircraft": latest["aircraft"],
        "first_seen_at": obs[0]["ingested_at"],
        "last_observed_at": latest["ingested_at"],
        "last_seen_raw": latest["last_seen_raw"],
        "last_seen_at": latest["last_seen_at"],
        "current_seats": seats_series[-1] if seats_series else 0,
        "previous_seats": seats_series[-2] if len(seats_series) > 1 else None,
        "delta": (seats_series[-1] - seats_series[-2]) if len(seats_series) > 1 else None,
        "peak_seats": max(seats_series) if seats_series else 0,
        "series": series,
    }


def _watchlist_where(entry: dict) -> tuple[list[str], list]:
    """Build observation-filter fragments for one watchlist entry."""
    where, params = [], []
    if entry.get("origin"):
        where.append("origin = ?")
        params.append(entry["origin"])
    if entry.get("destination"):
        where.append("destination = ?")
        params.append(entry["destination"])
    if entry.get("flight_number"):
        where.append("flight_number = ?")
        params.append(entry["flight_number"])
    if entry.get("date_from"):
        where.append("departure_date >= ?")
        params.append(entry["date_from"])
    if entry.get("date_to"):
        where.append("departure_date <= ?")
        params.append(entry["date_to"])
    if entry.get("fare_classes"):
        classes = [c.strip() for c in entry["fare_classes"].split(",") if c.strip()]
        if classes:
            where.append(f"fare_class IN ({','.join('?' * len(classes))})")
            params.extend(classes)
    return where, params


def watchlist_summaries(conn: sqlite3.Connection) -> list[dict]:
    """Dashboard cards: one per watchlist entry, with a 14-snapshot sparkline.

    The sparkline is the total matching seats per snapshot (sum over matching
    keys), which shows inventory movement for the whole route at a glance.
    """
    entries = [dict(r) for r in conn.execute(
        "SELECT * FROM watchlist ORDER BY created_at").fetchall()]
    snaps = conn.execute(
        "SELECT id, ingested_at FROM snapshots WHERE source='seatsaero_csv'"
        " ORDER BY id DESC LIMIT 14").fetchall()
    snap_ids = [s["id"] for s in reversed(snaps)]
    snap_times = {s["id"]: s["ingested_at"] for s in snaps}

    out = []
    for entry in entries:
        where, params = _watchlist_where(entry)
        cond = (" AND " + " AND ".join(where)) if where else ""

        current, _, _ = latest_observations_for(conn, where, params)
        with_seats = [r for r in current if r["seats"] > 0]
        next_date = min((r["departure_date"] for r in with_seats), default=None)
        current_seats = sum(r["seats"] for r in with_seats)

        spark = []
        if snap_ids:
            rows = conn.execute(
                f"SELECT snapshot_id, SUM(seats) AS total FROM observations"
                f" WHERE snapshot_id IN ({','.join('?' * len(snap_ids))}){cond}"
                f" GROUP BY snapshot_id",
                snap_ids + params,
            ).fetchall()
            totals = {r["snapshot_id"]: r["total"] for r in rows}
            spark = [{"snapshot_id": sid, "ingested_at": snap_times[sid],
                      "seats": totals.get(sid, 0)} for sid in snap_ids]

        out.append({**entry, "match_count": len(current), "next_date": next_date,
                    "current_seats": current_seats, "sparkline": spark})
    return out


def latest_observations_for(conn, where_fragments, params):
    """Current rows constrained by prebuilt WHERE fragments."""
    where = (" WHERE " + " AND ".join(where_fragments)) if where_fragments else ""
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM latest_observations" + where +
        " ORDER BY departure_date, flight_number, fare_class",
        list(params),
    ).fetchall()]
    return rows, len(rows), 0


DEFAULT_SAMPLE_FLIGHTS = 15


def changes_since_previous(conn: sqlite3.Connection,
                           sample_flights: int = DEFAULT_SAMPLE_FLIGHTS,
                           _live: bool = False) -> dict:
    """Compare the two most recent snapshots on the natural key.

    Returns the true count of changed flight-dates plus the change rows for
    only the first `sample_flights` of them — the diff between two large
    exports can be hundreds of thousands of rows, and the Today view shows a
    handful, so the full set must never be serialized (it was a 158 MB payload
    at real scale). Only fare classes present in BOTH snapshots are compared;
    disappearances render as seats -> 0.

    The diff itself only changes when a snapshot lands, so the default-sample
    result is computed once per ingest and cached verbatim (app/derived.py);
    computing it live meant four full scans of the observation table on every
    dashboard load. `_live` forces the computation — it is what fills the
    cache. A non-default `sample_flights` also computes live, since the cache
    holds only the shape the dashboard asks for.
    """
    if not _live and sample_flights == DEFAULT_SAMPLE_FLIGHTS:
        from app import derived
        if not derived.is_stale(conn):
            cached = derived.meta_json(conn, "changes_json")
            if cached is not None:
                return cached

    snaps = conn.execute(
        "SELECT * FROM snapshots WHERE source='seatsaero_csv' ORDER BY id DESC LIMIT 2"
    ).fetchall()
    if not snaps:
        return {"latest_snapshot": None, "total_changed_flights": 0, "changes": []}
    latest = snaps[0]
    if len(snaps) == 1:
        # There is no prior export to compare. Calling every row "new" is
        # technically true but not a change and wastes a whole-dataset group
        # pass during first boot.
        return {"latest_snapshot": dict(latest), "previous_snapshot": None,
                "total_changed_flights": 0, "changes": []}

    prev = snaps[1]
    latest_classes = latest["classes_present"] or ""
    previous_classes = prev["classes_present"] or ""
    latest_rows = latest["row_count"] or 0
    previous_rows = prev["row_count"] or 0
    biggest = max(latest_rows, previous_rows)
    # A radically different export (more than tenfold change in covered rows)
    # cannot support a useful Changed feed. Smaller shape differences still
    # have exact per-key transitions and remain valuable (including additions).
    if latest_classes != previous_classes or (
            biggest and abs(latest_rows - previous_rows) / biggest >= 0.90):
        return {
            "latest_snapshot": dict(latest),
            "previous_snapshot": dict(prev),
            "total_changed_flights": 0,
            "changes": [],
            "comparison_unavailable": "exports differ in scope",
        }
    shared = sorted(set(latest_classes.split(","))
                    & set(previous_classes.split(",")))
    if not shared:
        return {"latest_snapshot": dict(latest),
                "previous_snapshot": dict(prev) if prev else None,
                "total_changed_flights": 0, "changes": []}
    ph = ",".join("?" * len(shared))

    # `advance_latest` already records the exact transition for each key in
    # the newest snapshot, including observed disappearances as zero and
    # leaving classes absent from the snapshot untouched. Reusing that ingest-
    # maintained fact avoids joining two 600k-row source snapshots here.
    changed = (
        f"snapshot_id = ? AND fare_class IN ({ph}) AND "
        "(first_seen_snapshot_id = ? OR "
        "(prev_seats IS NOT NULL AND seats <> prev_seats))"
    )
    args = [latest["id"], *shared, latest["id"]]
    total = conn.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM latest_observations WHERE " + changed +
        " GROUP BY departure_date, flight_number, origin, destination)",
        args,
    ).fetchone()[0]
    rows = conn.execute(
        "WITH keys AS (SELECT departure_date, flight_number, origin, destination "
        "FROM latest_observations WHERE " + changed +
        " GROUP BY departure_date, flight_number, origin, destination "
        "ORDER BY departure_date, flight_number, origin, destination LIMIT ?) "
        "SELECT l.*, CASE WHEN l.first_seen_snapshot_id = ? THEN 'new' ELSE 'changed' END change "
        "FROM latest_observations l JOIN keys USING "
        "(departure_date, flight_number, origin, destination) "
        "WHERE l.snapshot_id = ? AND l.fare_class IN (" + ph + ") AND "
        "(l.first_seen_snapshot_id = ? OR "
        "(l.prev_seats IS NOT NULL AND l.seats <> l.prev_seats)) "
        "ORDER BY l.departure_date, l.flight_number, l.origin, l.destination, l.fare_class",
        [*args, int(sample_flights), latest["id"], latest["id"], *shared, latest["id"]],
    ).fetchall()

    return {"latest_snapshot": dict(latest),
            "previous_snapshot": dict(prev) if prev else None,
            "total_changed_flights": total, "changes": [dict(r) for r in rows]}


def snapshot_log(conn: sqlite3.Connection) -> list[dict]:
    """The ingest log: every snapshot with its files, newest first."""
    snaps = [dict(r) for r in conn.execute(
        "SELECT * FROM snapshots ORDER BY id DESC LIMIT 200").fetchall()]
    for s in snaps:
        s["files"] = [dict(r) for r in conn.execute(
            "SELECT source_filename, fare_class, file_mtime, row_count, skipped_count"
            " FROM snapshot_files WHERE snapshot_id = ? ORDER BY source_filename",
            (s["id"],)).fetchall()]
    return snaps
