"""v2 read logic: upgrade-state matching, the flight-centric inventory pivot,
the band, pattern statistics, status projection, and global search.
"""

import json
import sqlite3
from datetime import date, datetime, timezone

from app import derived, refdata
from app.ingest.seatsaero_csv import KNOWN_CLASSES

UA_CODES = (None, "", "UA")

# Inventory page size (§8.12).
PAGE_SIZE = 100

# Two exports are only comparable if they cover the same ground. A batch of
# 40,099 rows and one of 597,040 are two different scrapes, and subtracting
# one from the other produces a number that looks like inventory movement and
# is not. Same classes, and row counts within this fraction of each other.
COMPARABLE_ROW_TOLERANCE = 0.40

# Sortable table columns -> ORDER BY fragment. Whitelisted: the value arrives
# from a query string. Every sort completes with the primary key so a page is
# stable across two loads of the same query.
SORT_COLUMNS = {
    "date": "departure_date",
    "flight": "flight_number",
    "route": "origin, destination",
    "seen": "last_seen_at",
}


# ------------------------------------------------------- export comparability

def latest_pair(conn):
    """The two most recent snapshots, newest first."""
    return conn.execute(
        "SELECT id, ingested_at, classes_present, row_count FROM snapshots"
        " WHERE source='seatsaero_csv' ORDER BY id DESC LIMIT 2").fetchall()


def pair_comparable(a, b) -> tuple[bool, str | None]:
    """Can a delta between these two snapshots mean anything?"""
    if a is None or b is None:
        return False, "only one export so far"
    if (a["classes_present"] or "") != (b["classes_present"] or ""):
        return False, "the two exports contain different fare classes"
    ra, rb = a["row_count"] or 0, b["row_count"] or 0
    biggest = max(ra, rb)
    if biggest and abs(ra - rb) / biggest >= COMPARABLE_ROW_TOLERANCE:
        return False, (f"the two exports differ in size by "
                       f"{round(abs(ra - rb) / biggest * 100)}%"
                       f" ({rb:,} rows then {ra:,} now)")
    return True, None


def comparability(conn) -> dict:
    """Whether the newest pair of exports supports deltas at all."""
    snaps = latest_pair(conn)
    a = snaps[0] if snaps else None
    b = snaps[1] if len(snaps) > 1 else None
    ok, why = pair_comparable(a, b)
    return {"comparable": ok, "reason": why,
            "latest_rows": a["row_count"] if a else None,
            "previous_rows": b["row_count"] if b else None}


# ------------------------------------------------------------ upgrade state

def latest_key_observation(conn, departure_date, flight_number, origin,
                           destination, fare_class):
    """Current tracked state for one natural key, or None if never observed."""
    return conn.execute(
        "SELECT o.*, s.ingested_at FROM latest_observations o"
        " JOIN snapshots s ON s.id = o.snapshot_id"
        " WHERE departure_date=? AND flight_number=? AND origin=? AND destination=?"
        " AND fare_class=?",
        (departure_date, flight_number, origin, destination, fare_class)).fetchone()


def tracking_days(conn) -> int:
    """Days between the first and latest snapshot (min 1 once any exist)."""
    r = conn.execute(
        "SELECT MIN(ingested_at), MAX(ingested_at) FROM snapshots"
        " WHERE source='seatsaero_csv'"
    ).fetchone()
    if not r or not r[0]:
        return 0
    first = datetime.fromisoformat(r[0])
    last = datetime.fromisoformat(r[1])
    return max(1, (last - first).days + 1)


def pluspoints_balance(conn) -> float:
    r = conn.execute("SELECT SUM(amount) FROM assets WHERE kind = 'pluspoints'").fetchone()
    return r[0] or 0


def segment_upgrade_state(conn, seg: dict) -> dict:
    """The §3.2 table: what this segment's upgrade situation is, right now."""
    carrier = (seg.get("operating_carrier") or "").strip().upper()
    if carrier and carrier != "UA":
        return {"state": "partner",
                "display": f"Not visible — operated by {carrier}",
                "carrier_name": refdata.carrier_name(carrier)}

    if seg.get("upgrade_status") == "cleared":
        return {"state": "cleared", "display": "Confirmed"}

    # Which inventory class clears this upgrade: explicit target wins, else
    # derive from the booked cabin + revenue class.
    rule = None
    target = seg.get("upgrade_target_class")
    derived = refdata.upgrade_rule(seg.get("cabin"), seg.get("fare_class"))
    if derived and derived.get("eligible") is False:
        return {"state": "ineligible", "display": derived.get("note", "Not upgrade-eligible")}
    if target:
        rules = refdata.upgrade_rules_all(seg.get("cabin"), seg.get("fare_class"))
        rule = next((r for r in rules if r.get("target_class") == target), None)
        rule = rule or {"target_class": target, "pluspoints": None}
    else:
        rule = derived
    if not rule:
        return {"state": "none", "display": "No upgrade path for this fare"}

    target_class = rule["target_class"]
    cost = rule.get("pluspoints")
    obs = latest_key_observation(conn, seg["departure_date"], seg["flight_number"],
                                 seg["origin"], seg["destination"], target_class)
    balance = pluspoints_balance(conn)
    covered = (cost is not None and balance >= cost)
    base = {"target_class": target_class, "pluspoints": cost,
            "balance": balance, "covered": covered}

    days_out = None
    try:
        days_out = (date.fromisoformat(seg["departure_date"]) - date.today()).days
    except ValueError:
        pass

    if obs is None:
        n = tracking_days(conn)
        return {**base, "state": "never_observed",
                "display": (f"{target_class} never observed · {n} day"
                            f"{'s' if n != 1 else ''} tracked"
                            if n else "No inventory data yet")}

    # The ingest-maintained model already advances disappeared keys to zero
    # for a class-present snapshot and leaves missing classes untouched.
    seats_now = obs["seats"]

    if seats_now > 0:
        # Space is open either way; whether it can be acted on depends on the
        # balance, and the headline has to say which (§8.6).
        head = "Confirmable now" if covered or cost is None else "Space open"
        cost_txt = f" · costs {cost:g} PlusPoints" if cost is not None else ""
        cover_txt = "" if cost is None else f", you hold {balance:g}"
        return {**base, "state": "confirmable", "seats": seats_now,
                "last_seen_raw": obs["last_seen_raw"], "last_seen_at": obs["last_seen_at"],
                "display": f"{head} · {seats_now} seat"
                           f"{'s' if seats_now != 1 else ''}{cost_txt}{cover_txt}"}
    return {**base, "state": "zero", "seats": 0, "days_out": days_out,
            "last_seen_raw": obs["last_seen_raw"], "last_seen_at": obs["last_seen_at"],
            "display": f"{target_class} 0 · last seen {obs['last_seen_raw'] or '—'}"
                       + (f" · departs in {days_out}d" if days_out is not None and days_out >= 0 else "")}


# ------------------------------------------------- flight-centric inventory

def flight_table(conn, *, origin=None, dest=None, flight=None, date_from=None,
                 date_to=None, must_have_class=None, fresh_hours=None,
                 min_seats=None, sort="date", desc=False, page=1,
                 page_size=PAGE_SIZE):
    """One row per flight-date with all six classes pivoted inline.

    Each class column holds the ingest-maintained current state for that key;
    a class the flight never showed is None (rendered as an em dash), distinct
    from an observed zero. `flight_current` is the indexed result of the SQL
    pivot over `latest_observations` performed in the ingest transaction; no
    request ranks or scans `observations`.
    """
    # Row filters. The pre/post split is preserved because `stale_hidden` is
    # defined as "rows the freshness filter removed", i.e. the difference
    # between the two counts.
    pre, params = [], []
    if origin:
        pre.append("origin = ?"); params.append(origin.upper())
    if dest:
        pre.append("destination = ?"); params.append(dest.upper())
    if flight:
        pre.append("flight_number LIKE ?"); params.append(f"%{flight.upper()}%")
    if date_from:
        pre.append("departure_date >= ?"); params.append(date_from)
    if date_to:
        pre.append("departure_date <= ?"); params.append(date_to)

    post, post_params = [], []
    if fresh_hours is not None:
        from datetime import timedelta
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=fresh_hours)).isoformat()
        post.append("last_seen_at >= ?"); post_params.append(cutoff)
    if must_have_class and must_have_class in KNOWN_CLASSES:
        post.append(f"c_{must_have_class.lower()} > 0")
    if min_seats:
        # A flight-date with every class absent or empty carries no
        # information; by default it is not worth a row.
        post.append("(" + " OR ".join(
            f"c_{c.lower()} >= {int(min_seats)}" for c in KNOWN_CLASSES) + ")")

    pre_where = ("WHERE " + " AND ".join(pre)) if pre else ""
    all_clauses = pre + post
    all_where = ("WHERE " + " AND ".join(all_clauses)) if all_clauses else ""
    all_params = params + post_params

    classes = [c for c in refdata.class_priority_order() if c in KNOWN_CLASSES]
    # Keep the unfiltered scalar cached for the common path; filtered counts
    # operate on the indexed materialized pivot, never observations.
    if pre:
        all_count = conn.execute(
            f"SELECT COUNT(*) FROM flight_current {pre_where}", params).fetchone()[0]
    else:
        all_count = derived.meta_int(conn, "flight_current_count")
        if all_count is None:
            all_count = conn.execute("SELECT COUNT(*) FROM flight_current").fetchone()[0]
    if post:
        total = conn.execute(
            f"SELECT COUNT(*) FROM flight_current {all_where}", all_params).fetchone()[0]
    else:
        total = all_count
    # Never hide stale rows silently — report how many the fresh filter cut.
    stale_hidden = all_count - total if fresh_hours is not None else 0
    # Ordering by (departure_date, flight_number) alone is not a total order —
    # a flight number flies more than one route on a date (UA2106 MIA→ORD and
    # MIA→SFO), so tied rows came back in whatever order the plan produced and
    # could shuffle between two loads of the same page. Completing the sort key
    # with the route makes the page stable, and it is exactly the primary-key
    # order, so the index satisfies the ORDER BY without a sort.
    sort_upper = sort.upper()
    key = (f"c_{sort_upper.lower()}" if sort_upper in classes
           else SORT_COLUMNS.get(sort, SORT_COLUMNS["date"]))
    direction = " DESC" if desc else ""
    order = ", ".join(f"{c}{direction}" for c in key.split(", "))
    page_rows = conn.execute(
        f"SELECT * FROM flight_current {all_where}"
        f" ORDER BY {order}, departure_date, flight_number, origin, destination"
        " LIMIT ? OFFSET ?",
        all_params + [page_size, (max(1, page) - 1) * page_size]).fetchall()

    comparable = comparability(conn)["comparable"]
    rows = []
    for r in page_rows:
        row = dict(r)
        for c in classes:
            current = row[f"c_{c.lower()}"]
            previous = row.pop(f"p_{c.lower()}")
            row[f"d_{c.lower()}"] = (current - previous) if (
                comparable and current is not None and previous is not None) else None
        rows.append(row)
    return rows, total, stale_hidden


LATEST_SORT_COLUMNS = {
    "departure_date": "l.departure_date",
    "flight_number": "l.flight_number",
    "origin": "l.origin",
    "destination": "l.destination",
    "fare_class": "l.fare_class",
    "seats": "l.seats",
    "last_seen_at": "l.last_seen_at",
    "delta": "l.delta",
}


def latest_rows(conn, *, fare_classes=None, origin=None, dest=None,
                date_from=None, date_to=None, min_seats=None, flight=None,
                fresh_hours=None, sort="departure_date", descending=False,
                page=1, page_size=PAGE_SIZE):
    """Class-centric JSON view backed literally by latest_observations."""
    where, params = [], []
    if fare_classes:
        allowed = [c for c in fare_classes if c in KNOWN_CLASSES]
        if allowed:
            where.append(f"l.fare_class IN ({','.join('?' for _ in allowed)})")
            params.extend(allowed)
    if origin:
        where.append("l.origin = ?"); params.append(origin.upper())
    if dest:
        where.append("l.destination = ?"); params.append(dest.upper())
    if date_from:
        where.append("l.departure_date >= ?"); params.append(date_from)
    if date_to:
        where.append("l.departure_date <= ?"); params.append(date_to)
    if min_seats is not None:
        where.append("l.seats >= ?"); params.append(min_seats)
    if flight:
        where.append("l.flight_number LIKE ?"); params.append(f"%{flight.upper()}%")

    base_where = (" WHERE " + " AND ".join(where)) if where else ""
    total_before_fresh = conn.execute(
        "SELECT COUNT(*) FROM latest_observations l" + base_where, params).fetchone()[0]

    final_where, final_params = list(where), list(params)
    if fresh_hours is not None:
        from datetime import timedelta
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=fresh_hours)).isoformat()
        final_where.append("l.last_seen_at >= ?")
        final_params.append(cutoff)
    where_sql = (" WHERE " + " AND ".join(final_where)) if final_where else ""
    total = conn.execute(
        "SELECT COUNT(*) FROM latest_observations l" + where_sql,
        final_params).fetchone()[0]
    stale_hidden = total_before_fresh - total if fresh_hours is not None else 0

    order = LATEST_SORT_COLUMNS.get(sort, LATEST_SORT_COLUMNS["departure_date"])
    direction = " DESC" if descending else " ASC"
    rows = conn.execute(
        "SELECT l.*, s.ingested_at, fs.ingested_at AS first_seen_at "
        "FROM latest_observations l "
        "JOIN snapshots s ON s.id=l.snapshot_id "
        "LEFT JOIN snapshots fs ON fs.id=l.first_seen_snapshot_id" + where_sql +
        f" ORDER BY {order}{direction}, l.departure_date, l.flight_number,"
        " l.origin, l.destination, l.fare_class LIMIT ? OFFSET ?",
        [*final_params, page_size, (max(1, page) - 1) * page_size],
    ).fetchall()
    return [dict(r) for r in rows], total, stale_hidden


def key_history(conn, departure_date, flight_number, origin,
                destination, fare_class) -> dict | None:
    """Full tracked series; class-absent snapshots are excluded, not zeroed."""
    obs = conn.execute(
        "SELECT o.snapshot_id, o.seats, o.aircraft, o.last_seen_raw, o.last_seen_at,"
        " s.ingested_at FROM observations o JOIN snapshots s ON s.id=o.snapshot_id"
        " WHERE o.departure_date=? AND o.flight_number=? AND o.origin=?"
        " AND o.destination=? AND o.fare_class=? ORDER BY o.snapshot_id",
        (departure_date, flight_number, origin, destination, fare_class),
    ).fetchall()
    if not obs:
        return None
    by_snapshot = {r["snapshot_id"]: r for r in obs}
    snaps = conn.execute(
        "SELECT id, ingested_at FROM snapshots WHERE source='seatsaero_csv' AND id >= ?"
        " AND (',' || classes_present || ',') LIKE '%,' || ? || ',%' ORDER BY id",
        (obs[0]["snapshot_id"], fare_class),
    ).fetchall()
    series = [{"snapshot_id": s["id"], "ingested_at": s["ingested_at"],
               "seats": by_snapshot[s["id"]]["seats"] if s["id"] in by_snapshot else 0,
               "observed": s["id"] in by_snapshot} for s in snaps]
    latest = conn.execute(
        "SELECT * FROM latest_observations WHERE departure_date=? AND flight_number=?"
        " AND origin=? AND destination=? AND fare_class=?",
        (departure_date, flight_number, origin, destination, fare_class),
    ).fetchone()
    return {
        "key": {"departure_date": departure_date, "flight_number": flight_number,
                "origin": origin, "destination": destination, "fare_class": fare_class},
        "aircraft": latest["aircraft"],
        "first_seen_at": obs[0]["ingested_at"],
        "last_observed_at": obs[-1]["ingested_at"],
        "last_seen_raw": latest["last_seen_raw"],
        "last_seen_at": latest["last_seen_at"],
        "current_seats": latest["seats"],
        "previous_seats": latest["prev_seats"],
        "delta": latest["delta"],
        "peak_seats": latest["peak_seats"],
        "series": series,
    }


def _class_total(conn, snapshot_id: int, fare_class: str) -> int:
    r = conn.execute("SELECT total_seats FROM class_totals"
                     " WHERE snapshot_id = ? AND fare_class = ?",
                     (snapshot_id, fare_class)).fetchone()
    return r[0] if r else 0


def band(conn) -> dict:
    """Six class totals for the latest snapshot, with deltas vs the previous
    snapshot that contained the same class — but only when the two exports
    are comparable at all."""
    cmp_ = comparability(conn)
    cells = []
    # Priority order, never alphabetical — this is the order the class rail,
    # every pill row and every legend uses (§5.3).
    for c in refdata.class_priority_order():
        snaps = conn.execute(
            "SELECT s.id FROM snapshots s"
            " WHERE s.source='seatsaero_csv'"
            " AND (',' || s.classes_present || ',') LIKE '%,' || ? || ',%'"
            " ORDER BY s.id DESC LIMIT 2", (c,)).fetchall()
        total = prev = None
        if snaps:
            # Precomputed per-snapshot totals (class_totals). A snapshot can
            # list a class in classes_present yet hold no rows for it, so the
            # missing-row case still coalesces to 0, as the SUM used to.
            total = _class_total(conn, snaps[0]["id"], c)
            if len(snaps) > 1:
                prev = _class_total(conn, snaps[1]["id"], c)
        delta = None if (total is None or prev is None or not cmp_["comparable"]) \
            else total - prev
        cells.append({"fare_class": c, "total": total, "delta": delta})
    return {"cells": cells, **cmp_}


# ------------------------------------------------------- pattern statistics

def pattern_stats(conn, departure_date, flight_number, origin, destination,
                  fare_class) -> dict | None:
    """§3.6: statistics for one key, gated on sample size, sample labeled."""
    history = key_history(conn, departure_date, flight_number, origin,
                          destination, fare_class)
    rows = history["series"] if history else []
    if len(rows) < 3:
        return {"snapshots": len(rows), "gated": True,
                "note": f"{len(rows)} snapshot{'s' if len(rows) != 1 else ''} — need 3 for patterns"}

    days = {}   # snapshot date -> max seats seen that day
    for r in rows:
        d = r["ingested_at"][:10]
        days[d] = max(days.get(d, 0), r["seats"])
    days_tracked = len(days)
    days_with_inv = sum(1 for v in days.values() if v > 0)

    peak = max(rows, key=lambda r: r["seats"])
    streak = 0
    for r in reversed(rows):
        if r["seats"] == 0:
            streak += 1
        else:
            break

    stats = {
        "snapshots": len(rows), "gated": False,
        "days_tracked": days_tracked, "days_with_inventory": days_with_inv,
        "availability_label": f"{days_with_inv} of {days_tracked} days observed",
        "peak_seats": peak["seats"], "peak_date": peak["ingested_at"][:10],
        "zero_streak": streak,
        "never_observed": all(r["seats"] == 0 for r in rows),
    }
    if stats["never_observed"]:
        stats["headline"] = f"{fare_class} never observed · {days_tracked} days tracked"

    # Day-of-week release distribution, only at 14+ snapshots.
    if len(rows) >= 14:
        dow = [0] * 7
        for r in rows:
            if r["seats"] > 0:
                dow[datetime.fromisoformat(r["ingested_at"]).weekday()] += 1
        stats["dow_distribution"] = dow  # Mon..Sun counts of snapshots with inventory

    # Typical days-before-departure at which inventory appears.
    try:
        dep = date.fromisoformat(departure_date)
        appear = [(dep - datetime.fromisoformat(r["ingested_at"]).date()).days
                  for r in rows if r["seats"] > 0]
        if appear:
            appear.sort()
            stats["typical_days_before_departure"] = appear[len(appear) // 2]
    except ValueError:
        pass
    return stats


# ------------------------------------------------------------------ status

def status_progress(conn) -> dict | None:
    """§3.4: gap to tier, run rate, and estimated PQP from booked segments."""
    t = conn.execute("SELECT * FROM status_targets ORDER BY id DESC LIMIT 1").fetchone()
    if not t:
        return None
    t = dict(t)
    pqp = conn.execute("SELECT COALESCE(SUM(amount),0) FROM assets WHERE kind='pqp'").fetchone()[0]
    pqf = conn.execute("SELECT COALESCE(SUM(amount),0) FROM assets WHERE kind='pqf'").fetchone()[0]

    year = t.get("qualification_year") or date.today().year
    end = date(year, 12, 31)
    days_left = max(0, (end - date.today()).days)
    months_left = max(days_left / 30.44, 0.1)
    gap = max(0, (t.get("pqp_required") or 0) - pqp)

    # Projection: ~90% of each booking's total_paid becomes PQP, allocated
    # across its UA-operated future segments by great-circle distance.
    projected = 0.0
    partner_flags = []
    bookings = conn.execute("SELECT * FROM bookings").fetchall()
    today_iso = date.today().isoformat()
    for b in bookings:
        segs = [dict(s) for s in conn.execute(
            "SELECT * FROM segments WHERE booking_id = ? ORDER BY seq", (b["id"],)).fetchall()]
        future = [s for s in segs if s["departure_date"] >= today_iso]
        if not future or not b["total_paid"]:
            continue
        dists = {}
        for s in segs:
            dists[s["id"]] = refdata.distance_km(conn, s["origin"], s["destination"]) or 1.0
        total_dist = sum(dists.values()) or 1.0
        est_total = b["total_paid"] * 0.9
        for s in future:
            carrier = (s.get("operating_carrier") or "").strip().upper()
            share = est_total * dists[s["id"]] / total_dist
            if carrier and carrier != "UA":
                partner_flags.append({
                    "flight": s["flight_number"], "carrier": carrier,
                    "note": "earns by fare-class formula — PQP reduced or unknown"})
            else:
                projected += share

    return {
        "target": t, "pqp": pqp, "pqf": pqf, "gap": gap,
        "pqf_gap": max(0, (t.get("pqf_required") or 0) - pqf),
        "days_left": days_left,
        "run_rate_per_month": round(gap / months_left) if gap else 0,
        "projected_pqp": round(projected),
        "projection_note": "estimate — ~90% of paid fare allocated to UA segments by distance",
        "partner_segments": partner_flags,
        "closes_gap": projected >= gap,
    }


# ------------------------------------------------------------------ search

def search(conn, q: str) -> list[dict]:
    """⌘K: flights, routes, PNRs, trips — the views are added client-side."""
    q = q.strip().upper()
    if not q:
        return []
    out = []
    like = f"%{q}%"
    # flight_current holds the same distinct flight numbers and routes as
    # observations (every observation belongs to a flight-date) over half the
    # rows, with covering indexes on both.
    for r in conn.execute(
            "SELECT DISTINCT flight_number FROM flight_current"
            " WHERE flight_number LIKE ? LIMIT 6", (like,)):
        out.append({"kind": "flight", "text": r["flight_number"],
                    "action": {"view": "inventory", "flight": r["flight_number"]}})
    for r in conn.execute(
            "SELECT DISTINCT origin, destination FROM flight_current"
            " WHERE origin LIKE ? OR destination LIKE ?"
            " OR (origin || destination) LIKE ? LIMIT 6", (like, like, like.replace("→", ""))):
        out.append({"kind": "route", "text": f"{r['origin']} → {r['destination']}",
                    "action": {"view": "inventory", "origin": r["origin"],
                               "dest": r["destination"]}})
    for r in conn.execute(
            "SELECT id, confirmation, trip_id FROM bookings"
            " WHERE UPPER(confirmation) LIKE ? OR UPPER(partner_confirmation) LIKE ?"
            " LIMIT 4", (like, like)):
        out.append({"kind": "pnr", "text": r["confirmation"] or f"booking {r['id']}",
                    "action": {"view": "trips", "booking_id": r["id"]}})
    for r in conn.execute(
            "SELECT id, name FROM trips WHERE UPPER(name) LIKE ? LIMIT 4", (like,)):
        out.append({"kind": "trip", "text": r["name"],
                    "action": {"view": "trips", "trip_id": r["id"]}})
    for r in conn.execute(
            "SELECT DISTINCT flight_number, departure_date FROM segments"
            " WHERE flight_number LIKE ? LIMIT 4", (like,)):
        out.append({"kind": "segment", "text": f"{r['flight_number']} · {r['departure_date']}",
                    "action": {"view": "trips"}})
    return out[:16]


STRIP_CELLS = 14


# ----------------------------------------------------- history strip (§8.8)

def key_strip(conn, departure_date, flight_number, origin, destination,
              fare_class, limit=STRIP_CELLS) -> dict:
    """The last `limit` exports for one natural key, oldest first.

    Only snapshots whose batch contained this fare class are included — a
    batch without the PZ file cannot prove PZ was empty (§8.8). A key absent
    from a snapshot that did carry the class counts as 0.
    """
    snaps = conn.execute(
        "SELECT s.id, s.ingested_at FROM snapshots s"
        " WHERE s.source='seatsaero_csv'"
        " AND (',' || s.classes_present || ',') LIKE '%,' || ? || ',%'"
        " ORDER BY s.id DESC LIMIT ?", (fare_class, limit)).fetchall()
    snaps = list(reversed(snaps))
    total_exports = conn.execute(
        "SELECT COUNT(*) FROM snapshots s"
        " WHERE s.source='seatsaero_csv'"
        " AND (',' || s.classes_present || ',') LIKE '%,' || ? || ',%'",
        (fare_class,)).fetchone()[0]
    if not snaps:
        return {"fare_class": fare_class, "cells": [], "exports": 0,
                "exports_tracked": total_exports, "seen": 0, "peak": None,
                "peak_date": None}
    ids = [s["id"] for s in snaps]
    seats = {r["snapshot_id"]: r["seats"] for r in conn.execute(
        f"SELECT snapshot_id, seats FROM observations"
        f" WHERE departure_date=? AND flight_number=? AND origin=? AND destination=?"
        f" AND fare_class=? AND snapshot_id IN ({','.join('?' * len(ids))})",
        (departure_date, flight_number, origin, destination, fare_class, *ids))}
    cells = [{"seats": seats.get(s["id"], 0), "ingested_at": s["ingested_at"],
              "observed": s["id"] in seats} for s in snaps]
    seen = sum(1 for c in cells if c["seats"] > 0)
    peak_cell = max(cells, key=lambda c: c["seats"])
    return {"fare_class": fare_class, "cells": cells, "exports": len(cells),
            "exports_tracked": total_exports, "seen": seen,
            "peak": peak_cell["seats"] if peak_cell["seats"] else 0,
            "peak_date": peak_cell["ingested_at"][:10] if peak_cell["seats"] else None}


# ------------------------------------------------------ segment cards (§8.5)

# Ordering rule (§8.9): actionability first, departure date within each group.
CARD_ORDER = ["confirmable", "space_open", "waitlisted", "cleared",
              "never_observed", "ineligible", "partner"]

CABIN_LABELS = {"economy": "Economy", "premium_plus": "Premium Plus",
                "business": "Business", "first": "First"}


def _ago(iso: str | None) -> str:
    if not iso:
        return "never"
    try:
        h = (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 3600
    except ValueError:
        return "never"
    if h < 1:
        return f"{max(0, round(h * 60))}m ago"
    if h < 48:
        return f"{round(h)}h ago"
    return f"{round(h / 24)}d ago"


def segment_card(conn, seg: dict) -> dict:
    """Map one segment's upgrade state onto the §8.6 card vocabulary.

    Returns the state key, headline, the two evidence lines, the action pill,
    and (for states with an inventory series) the history strip.
    """
    u = seg.get("upgrade") or {}
    target = u.get("target_class")
    cost = u.get("pluspoints")
    balance = u.get("balance")
    days_out = None
    try:
        days_out = (date.fromisoformat(seg["departure_date"]) - date.today()).days
    except (ValueError, KeyError):
        pass
    departs = (f"departs in {days_out} days" if days_out and days_out > 0
               else "departs today" if days_out == 0 else "departed")
    cost_line = (f"Costs {cost:g} PlusPoints, you hold {balance:g}"
                 if cost is not None and balance is not None else None)

    state = u.get("state")
    card = {"state": state, "action": None, "strip": None}

    if state == "confirmable" and u.get("covered") is not False:
        card.update(state="confirmable", headline="CONFIRMABLE NOW", tone="pos",
                    line1=f"{u['seats']} seat{'s' if u['seats'] != 1 else ''} in {target}"
                          f" · last seen {_ago(u.get('last_seen_at'))}",
                    line2=cost_line or f"{target} space open now",
                    action={"label": "Open on united.com →",
                            "href": "https://www.united.com/"})
    elif state == "confirmable":
        card.update(state="space_open", headline="SPACE OPEN", tone="warn",
                    line1=f"{u['seats']} seat{'s' if u['seats'] != 1 else ''} in {target}"
                          f" · last seen {_ago(u.get('last_seen_at'))}",
                    line2=cost_line or f"{target} space open now")
    elif state == "zero":
        card.update(state="waitlisted", headline="WAITLISTED", tone="warn",
                    line1=f"{target} 0 · last seen {_ago(u.get('last_seen_at'))} · {departs}",
                    line2=cost_line or f"{target} last held space earlier")
    elif state == "never_observed":
        card.update(state="never_observed", headline="NO SPACE OBSERVED", tone="faint",
                    line1=f"{target} 0 · {departs}", line2=None)
    elif state == "partner":
        carrier = u.get("carrier_name") or seg.get("operating_carrier") or "a partner"
        card.update(state="partner", headline="NOT VISIBLE", tone="faint",
                    line1=f"{seg['flight_number']} · {departs}",
                    line2=f"Operated by {carrier} · United does not publish inventory")
    elif state == "cleared":
        cabin = CABIN_LABELS.get(seg.get("cabin") or "", seg.get("cabin") or "the booked cabin")
        card.update(state="cleared", headline="CLEARED", tone="pos",
                    line1=f"Confirmed in {cabin}",
                    line2=" · ".join(x for x in (seg.get("confirmation"),
                                                 f"seat {seg['seat']}" if seg.get("seat") else None)
                                     if x) or "Upgrade confirmed")
    elif state == "ineligible":
        card.update(state="ineligible", headline="NOT ELIGIBLE", tone="faint",
                    line1=f"{seg.get('fare_class') or 'This fare'} · {departs}",
                    line2=u.get("display"))
    else:
        card.update(state="none", headline="NO UPGRADE PATH", tone="faint",
                    line1=f"{seg['flight_number']} · {departs}",
                    line2=u.get("display"))

    if target and card["state"] != "partner":
        strip = key_strip(conn, seg["departure_date"], seg["flight_number"],
                          seg["origin"], seg["destination"], target)
        card["strip"] = strip
        if card["state"] == "never_observed":
            card["line2"] = (f"{target} never seen in {strip['exports_tracked']}"
                             f" export{'s' if strip['exports_tracked'] != 1 else ''} tracked")
    card["sort_rank"] = (CARD_ORDER.index(card["state"])
                         if card["state"] in CARD_ORDER else len(CARD_ORDER))
    return card


# ------------------------------------------------- scoped changes (§6, Today)

CHANGE_ROWS = 15


def _change_scope_keys(conn) -> tuple[list[str], list, str]:
    """WHERE fragments for the flights the user actually tracks.

    Watched routes first, then the flights on booked segments. Empty when the
    user tracks nothing yet, which is the caller's signal to fall back to the
    largest changes on the network.
    """
    clauses, params = [], []
    for w in conn.execute("SELECT origin, destination, flight_number FROM watchlist"):
        parts, p = [], []
        if w["origin"]:
            parts.append("origin = ?"); p.append(w["origin"])
        if w["destination"]:
            parts.append("destination = ?"); p.append(w["destination"])
        if w["flight_number"]:
            parts.append("flight_number = ?"); p.append(w["flight_number"])
        if parts:
            clauses.append("(" + " AND ".join(parts) + ")")
            params.extend(p)
    watched = len(clauses)
    today_iso = date.today().isoformat()
    for s in conn.execute(
            "SELECT DISTINCT flight_number, departure_date FROM segments"
            " WHERE departure_date >= ?", (today_iso,)):
        clauses.append("(flight_number = ? AND departure_date = ?)")
        params.extend([s["flight_number"], s["departure_date"]])
    scope = "watched and booked" if watched and len(clauses) > watched else (
        "watched routes" if watched else "booked flights")
    return clauses, params, scope


def scoped_changes(conn, limit=CHANGE_ROWS) -> dict:
    """What moved since the last export, scoped to what the user tracks.

    284,829 changed flight-dates is a number, not a list. This returns the
    ones the user has a reason to care about — their watched routes and their
    booked flights — and only falls back to the largest movements on the
    network when they track nothing at all. The total is always reported, so
    the scale stays visible even though the list does not.
    """
    from app import queries
    full = queries.changes_since_previous(conn)
    total = full.get("total_changed_flights", 0)
    cmp_ = comparability(conn)
    out = {"total_changed_flights": total, "changes": [], "scope": "none", **cmp_}
    snaps = latest_pair(conn)
    if len(snaps) < 2 or not total:
        out["changes"] = full.get("changes", [])[:limit * 6]
        out["scope"] = "latest export"
        return out

    latest, prev = snaps[0], snaps[1]
    shared = sorted(set(latest["classes_present"].split(","))
                    & set(prev["classes_present"].split(",")))
    if not shared:
        return out
    ph = ",".join("?" * len(shared))

    clauses, params, scope = _change_scope_keys(conn)
    key_filter = ("AND (" + " OR ".join(clauses) + ")") if clauses else ""

    # The unscoped fallback diffs both snapshots in full — seconds at 637k
    # rows — and its answer only changes when a snapshot lands, so it is
    # cached exactly like the dashboard diff it replaces. The scoped query is
    # filtered to a handful of indexed keys and runs live.
    cache_key = "changes_top_json"
    if not clauses and not derived.is_stale(conn):
        cached = derived.meta_json(conn, cache_key)
        if cached is not None:
            out["changes"] = cached
            out["scope"] = "largest movements"
            return out

    diff = f"""
      WITH cur AS (SELECT departure_date, flight_number, origin, destination,
                          aircraft, fare_class, seats, last_seen_at, last_seen_raw
                   FROM observations
                   WHERE snapshot_id = ? AND fare_class IN ({ph}) {key_filter}),
           prv AS (SELECT departure_date, flight_number, origin, destination,
                          fare_class, seats FROM observations
                   WHERE snapshot_id = ? AND fare_class IN ({ph}) {key_filter}),
           diff AS (
             SELECT cur.departure_date, cur.flight_number, cur.origin, cur.destination,
                    cur.aircraft, cur.fare_class, cur.seats, prv.seats AS prev_seats,
                    cur.last_seen_at, cur.last_seen_raw
             FROM cur LEFT JOIN prv USING (departure_date, flight_number, origin,
                                           destination, fare_class)
             WHERE prv.seats IS NULL OR cur.seats <> prv.seats
             UNION ALL
             SELECT prv.departure_date, prv.flight_number, prv.origin, prv.destination,
                    NULL, prv.fare_class, 0 AS seats, prv.seats AS prev_seats, NULL, NULL
             FROM prv LEFT JOIN cur USING (departure_date, flight_number, origin,
                                           destination, fare_class)
             WHERE cur.seats IS NULL
           ),
           keys AS (SELECT departure_date, flight_number, origin, destination,
                           SUM(ABS(seats - COALESCE(prev_seats, 0))) AS moved
                    FROM diff
                    GROUP BY departure_date, flight_number, origin, destination
                    ORDER BY moved DESC, departure_date
                    LIMIT {int(limit)})
      SELECT diff.*, CASE WHEN diff.prev_seats IS NULL THEN 'new' ELSE 'changed' END AS change
      FROM diff JOIN keys USING (departure_date, flight_number, origin, destination)
      ORDER BY keys.moved DESC, diff.departure_date, diff.flight_number, diff.fare_class
    """
    args = ([latest["id"], *shared] + params + [prev["id"], *shared] + params)
    rows = [dict(r) for r in conn.execute(diff, args).fetchall()]
    if not clauses:
        derived.meta_set(conn, cache_key, json.dumps(rows))
        conn.commit()
    out["changes"] = rows
    out["scope"] = scope if clauses else "largest movements"
    return out
