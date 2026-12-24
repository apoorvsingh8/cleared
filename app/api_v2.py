"""v2 API: trips/bookings/segments, assets, status, resolution, inventory
pivot, band, patterns, search, and the Today composite. Mounted by main.py.
"""

import json
import os
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import config, db, derived, queries, queries_v2, refdata
from app.integrations.awards import award_overlays_for_flights, booked_segment_fallbacks

router = APIRouter(prefix="/api")


def get_conn():
    from app import main
    return db.pooled_connection(main.DB_PATH)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def _row_or_404(conn, table, rid):
    r = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (rid,)).fetchone()
    if not r:
        raise HTTPException(404, f"{table[:-1]} {rid} not found")
    return dict(r)


# ------------------------------------------------------------------- trips

class TripIn(BaseModel):
    name: str
    start_date: str | None = None
    end_date: str | None = None
    party_size: int = 1
    notes: str | None = None


@router.get("/trips")
def list_trips():
    conn = get_conn()
    try:
        trips = [dict(r) for r in conn.execute(
            "SELECT * FROM trips ORDER BY COALESCE(start_date, '9999') DESC").fetchall()]
        for t in trips:
            t["bookings"] = [_booking_detail(conn, dict(b))
                             for b in conn.execute(
                                 "SELECT * FROM bookings WHERE trip_id = ? ORDER BY id",
                                 (t["id"],)).fetchall()]
            # Options are LIVE saved objects (Bundle 1 §3): each carries its
            # freshness (last_repriced_at beats captured_at), its watch link,
            # and how deep its history runs.
            t["options"] = []
            for o in conn.execute(
                    "SELECT id, source, direction, status, created_at, captured_at,"
                    " summary, watch_id, last_repriced_at,"
                    " (SELECT COUNT(DISTINCT checked_at) FROM trip_option_checks c"
                    "  WHERE c.option_id = trip_options.id) AS snapshot_count"
                    " FROM trip_options WHERE trip_id = ?"
                    " ORDER BY CASE status WHEN 'confirmed' THEN 0"
                    " WHEN 'candidate' THEN 1 ELSE 2 END, id", (t["id"],)):
                row = dict(o)
                try:
                    row["summary"] = json.loads(row["summary"])
                except (TypeError, ValueError):
                    row["summary"] = {}
                row["priced_at"] = row["last_repriced_at"] or row["captured_at"]
                t["options"].append(row)
        orphans = [_booking_detail(conn, dict(b)) for b in conn.execute(
            "SELECT * FROM bookings WHERE trip_id IS NULL ORDER BY id").fetchall()]
        return {"trips": trips, "unassigned_bookings": orphans}
    finally:
        conn.close()


@router.post("/trips")
def create_trip(t: TripIn):
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO trips (name, start_date, end_date, party_size, notes)"
            " VALUES (?,?,?,?,?)",
            (t.name.strip(), t.start_date, t.end_date, max(1, t.party_size), t.notes))
        conn.commit()
        return _row_or_404(conn, "trips", cur.lastrowid)
    finally:
        conn.close()


@router.patch("/trips/{trip_id}")
def update_trip(trip_id: int, t: TripIn):
    conn = get_conn()
    try:
        _row_or_404(conn, "trips", trip_id)
        conn.execute("UPDATE trips SET name=?, start_date=?, end_date=?, party_size=?,"
                     " notes=? WHERE id=?",
                     (t.name.strip(), t.start_date, t.end_date,
                      max(1, t.party_size), t.notes, trip_id))
        conn.commit()
        return _row_or_404(conn, "trips", trip_id)
    finally:
        conn.close()


@router.delete("/trips/{trip_id}")
def delete_trip(trip_id: int):
    conn = get_conn()
    try:
        conn.execute("UPDATE bookings SET trip_id = NULL WHERE trip_id = ?", (trip_id,))
        conn.execute("DELETE FROM trip_option_checks WHERE option_id IN"
                     " (SELECT id FROM trip_options WHERE trip_id = ?)", (trip_id,))
        conn.execute("DELETE FROM trip_options WHERE trip_id = ?", (trip_id,))
        conn.execute("DELETE FROM trips WHERE id = ?", (trip_id,))
        conn.commit()
        return {"deleted": trip_id}
    finally:
        conn.close()


# ---------------------------------------------------------------- bookings

class BookingIn(BaseModel):
    trip_id: int | None = None
    confirmation: str | None = None
    partner_confirmation: str | None = None
    ticket_number: str | None = None
    booked_at: str | None = None
    total_paid: float | None = None
    currency: str = "USD"
    notes: str | None = None


def _minutes_between(conn, seg_a, seg_b):
    """Connection time between consecutive segments, tz-aware via airport
    offsets. None when either time is missing — times are optional."""
    if not seg_a.get("arrive_time") or not seg_b.get("depart_time"):
        return None
    try:
        arr_ap = refdata.resolve_airport(conn, seg_a["destination"]) or {}
        dep_ap = refdata.resolve_airport(conn, seg_b["origin"]) or {}

        def to_utc(d, hm, ap):
            local = datetime.fromisoformat(f"{d}T{hm}")
            off = ap.get("tz_offset")
            return local - timedelta(hours=off) if off is not None else local

        arrival_date = date.fromisoformat(seg_a["departure_date"])
        # The schema intentionally stores local clock times rather than
        # timezone-converted instants and has no separate arrival date.  A
        # local arrival clock earlier than departure is therefore the next
        # calendar day (the common overnight case).
        if seg_a.get("depart_time") and seg_a["arrive_time"] < seg_a["depart_time"]:
            arrival_date += timedelta(days=1)
        arr = to_utc(arrival_date.isoformat(), seg_a["arrive_time"], arr_ap)
        dep = to_utc(seg_b["departure_date"], seg_b["depart_time"], dep_ap)
        mins = int((dep - arr).total_seconds() // 60)
        return mins if -1440 < mins < 7 * 1440 else None
    except (ValueError, TypeError):
        return None


def _booking_detail(conn, b: dict) -> dict:
    segs = [dict(s) for s in conn.execute(
        "SELECT * FROM segments WHERE booking_id = ? ORDER BY seq, id", (b["id"],)).fetchall()]
    for s in segs:
        s["upgrade"] = queries_v2.segment_upgrade_state(conn, s)
        s["carrier_name"] = refdata.carrier_name(s.get("operating_carrier"))
        for side in ("origin", "destination"):
            ap = refdata.resolve_airport(conn, s[side])
            s[f"{side}_city"] = ap["city"] if ap else None
    for i in range(1, len(segs)):
        segs[i]["connection_minutes"] = _minutes_between(conn, segs[i - 1], segs[i])
    b["segments"] = segs
    return b


@router.get("/bookings/{booking_id}")
def get_booking(booking_id: int):
    conn = get_conn()
    try:
        return _booking_detail(conn, _row_or_404(conn, "bookings", booking_id))
    finally:
        conn.close()


@router.post("/bookings")
def create_booking(b: BookingIn):
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO bookings (trip_id, confirmation, partner_confirmation,"
            " ticket_number, booked_at, total_paid, currency, notes)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (b.trip_id, (b.confirmation or "").strip().upper() or None,
             b.partner_confirmation, b.ticket_number, b.booked_at,
             b.total_paid, b.currency, b.notes))
        conn.commit()
        return _row_or_404(conn, "bookings", cur.lastrowid)
    finally:
        conn.close()


@router.patch("/bookings/{booking_id}")
def update_booking(booking_id: int, b: BookingIn):
    conn = get_conn()
    try:
        _row_or_404(conn, "bookings", booking_id)
        conn.execute(
            "UPDATE bookings SET trip_id=?, confirmation=?, partner_confirmation=?,"
            " ticket_number=?, booked_at=?, total_paid=?, currency=?, notes=? WHERE id=?",
            (b.trip_id, (b.confirmation or "").strip().upper() or None,
             b.partner_confirmation, b.ticket_number, b.booked_at,
             b.total_paid, b.currency, b.notes, booking_id))
        conn.commit()
        return _booking_detail(conn, _row_or_404(conn, "bookings", booking_id))
    finally:
        conn.close()


@router.delete("/bookings/{booking_id}")
def delete_booking(booking_id: int):
    conn = get_conn()
    try:
        segment_ids = [row[0] for row in conn.execute(
            "SELECT id FROM segments WHERE booking_id = ?", (booking_id,)
        ).fetchall()]
        if segment_ids:
            marks = ",".join("?" for _ in segment_ids)
            conn.execute(
                f"DELETE FROM upgrade_state_history WHERE segment_id IN ({marks})",
                segment_ids,
            )
        # Redemption history is retained even when its booking is removed.
        conn.execute("UPDATE redemptions SET booking_id = NULL WHERE booking_id = ?",
                     (booking_id,))
        conn.execute("DELETE FROM segments WHERE booking_id = ?", (booking_id,))
        conn.execute("DELETE FROM bookings WHERE id = ?", (booking_id,))
        conn.commit()
        return {"deleted": booking_id}
    finally:
        conn.close()


# ---------------------------------------------------------- paste-to-parse

class ParseIn(BaseModel):
    text: str


@router.post("/trips/parse")
def parse_pasted_confirmation(payload: ParseIn):
    """Paste a united.com confirmation → structured segments for review.

    Nothing is saved here: the client shows the parsed segments (unparsed
    fields flagged) and only a subsequent /bookings + /segments call persists
    them. Duplicate flight+date pairs already in the database are flagged."""
    from app.parse_confirmation import ParseUnavailable, parse_confirmation
    try:
        parsed = parse_confirmation(payload.text)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except ParseUnavailable as exc:
        raise HTTPException(400, str(exc))
    conn = get_conn()
    try:
        for seg in parsed["segments"]:
            seg["duplicate"] = bool(
                seg.get("flight_number") and seg.get("departure_date")
                and conn.execute(
                    "SELECT 1 FROM segments WHERE flight_number=? AND"
                    " departure_date=? LIMIT 1",
                    (seg["flight_number"], seg["departure_date"])).fetchone())
    finally:
        conn.close()
    return parsed


# ---------------------------------------------------------------- segments

class SegmentIn(BaseModel):
    booking_id: int
    seq: int | None = None
    departure_date: str
    flight_number: str
    operating_carrier: str | None = None
    origin: str
    destination: str
    depart_time: str | None = None
    arrive_time: str | None = None
    aircraft: str | None = None
    cabin: str | None = None
    fare_class: str | None = None
    seat: str | None = None
    upgrade_status: str | None = "none"
    upgrade_instrument: str | None = None
    upgrade_target_class: str | None = None
    remember_flight: bool = False    # save a user correction to user_flights


def _clean_seg(s: SegmentIn) -> dict:
    d = s.model_dump(exclude={"remember_flight"})
    d["flight_number"] = d["flight_number"].strip().upper()
    d["origin"] = d["origin"].strip().upper()
    d["destination"] = d["destination"].strip().upper()
    if d.get("operating_carrier"):
        d["operating_carrier"] = d["operating_carrier"].strip().upper() or None
    if d.get("fare_class"):
        d["fare_class"] = d["fare_class"].strip().upper()
    return d


def _remember_flight(conn, d: dict):
    conn.execute(
        "INSERT INTO user_flights (flight_number, origin, destination, aircraft,"
        " operating_carrier, updated_at) VALUES (?,?,?,?,?,?)"
        " ON CONFLICT(flight_number) DO UPDATE SET origin=excluded.origin,"
        " destination=excluded.destination, aircraft=excluded.aircraft,"
        " operating_carrier=excluded.operating_carrier, updated_at=excluded.updated_at",
        (d["flight_number"], d["origin"], d["destination"], d.get("aircraft"),
         d.get("operating_carrier"), now_iso()))


def _record_segment_upgrade(conn, seg: dict) -> dict:
    from app import wallet

    state = queries_v2.segment_upgrade_state(conn, seg)
    wallet.record_upgrade_state(
        conn, seg["id"], state["state"],
        target_class=state.get("target_class"),
        pluspoints_cost=state.get("pluspoints"),
        seats=state.get("seats"), balance=state.get("balance"),
    )
    return state


@router.post("/segments")
def create_segment(s: SegmentIn):
    conn = get_conn()
    try:
        _row_or_404(conn, "bookings", s.booking_id)
        d = _clean_seg(s)
        if d.get("seq") is None:
            d["seq"] = (conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM segments WHERE booking_id = ?",
                (s.booking_id,)).fetchone()[0])
        cols = [k for k in d if k != "id"]
        conn.execute(
            f"INSERT INTO segments ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
            [d[k] for k in cols])
        if s.remember_flight:
            _remember_flight(conn, d)
        conn.commit()
        rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        seg = _row_or_404(conn, "segments", rid)
        seg["upgrade"] = _record_segment_upgrade(conn, seg)
        conn.commit()
        return seg
    finally:
        conn.close()


@router.patch("/segments/{segment_id}")
def update_segment(segment_id: int, s: SegmentIn):
    conn = get_conn()
    try:
        _row_or_404(conn, "segments", segment_id)
        d = _clean_seg(s)
        sets = ", ".join(f"{k}=?" for k in d)
        conn.execute(f"UPDATE segments SET {sets} WHERE id=?", [*d.values(), segment_id])
        if s.remember_flight:
            _remember_flight(conn, d)
        conn.commit()
        seg = _row_or_404(conn, "segments", segment_id)
        seg["upgrade"] = _record_segment_upgrade(conn, seg)
        conn.commit()
        return seg
    finally:
        conn.close()


@router.delete("/segments/{segment_id}")
def delete_segment(segment_id: int):
    conn = get_conn()
    try:
        conn.execute("DELETE FROM upgrade_state_history WHERE segment_id = ?", (segment_id,))
        conn.execute("DELETE FROM segments WHERE id = ?", (segment_id,))
        conn.commit()
        return {"deleted": segment_id}
    finally:
        conn.close()


# ------------------------------------------------------------------ assets

class AssetIn(BaseModel):
    kind: str
    label: str
    program: str | None = None
    program_code: str | None = None
    amount: float
    unit: str
    expires_on: str | None = None
    reference: str | None = None
    notes: str | None = None


def _default_pluspoints_expiry() -> str:
    """PlusPoints default to the next 31 January (spec §3.3)."""
    today = date.today()
    year = today.year if (today.month, today.day) <= (1, 31) else today.year + 1
    return date(year, 1, 31).isoformat()


def _expiry_bucket(expires_on: str | None) -> str:
    if not expires_on:
        return "normal"
    days = (date.fromisoformat(expires_on) - date.today()).days
    if days < 0:
        return "expired"
    if days < 30:
        return "critical"
    if days <= 90:
        return "warning"
    return "normal"


def _asset_out(conn, a: dict) -> dict:
    a["expiry_bucket"] = _expiry_bucket(a.get("expires_on"))
    if a.get("expires_on"):
        a["days_left"] = (date.fromisoformat(a["expires_on"]) - date.today()).days
    a["history"] = [dict(h) for h in conn.execute(
        "SELECT amount, recorded_at FROM asset_history WHERE asset_id = ?"
        " ORDER BY recorded_at", (a["id"],)).fetchall()]
    return a


@router.get("/assets")
def list_assets():
    conn = get_conn()
    try:
        rows = [_asset_out(conn, dict(r)) for r in conn.execute(
            "SELECT * FROM assets ORDER BY COALESCE(expires_on, '9999'), id").fetchall()]
        return {"assets": [a for a in rows if a["expiry_bucket"] != "expired"],
                "expired": [a for a in rows if a["expiry_bucket"] == "expired"],
                "pluspoints_balance": queries_v2.pluspoints_balance(conn)}
    finally:
        conn.close()


@router.post("/assets")
def create_asset(a: AssetIn):
    conn = get_conn()
    try:
        expires = a.expires_on
        if a.kind == "pluspoints" and not expires:
            expires = _default_pluspoints_expiry()
        program_code = (a.program_code or a.program
                        or ("united" if a.kind in ("pluspoints", "pqp", "pqf") else ""))
        cur = conn.execute(
            "INSERT INTO assets (kind, label, program, program_code, amount, unit, expires_on,"
            " reference, updated_at, notes) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (a.kind, a.label.strip(), a.program, program_code, a.amount, a.unit, expires,
             a.reference, now_iso(), a.notes))
        conn.execute("INSERT INTO asset_history (asset_id, amount, delta, reason, recorded_at)"
                     " VALUES (?,?,?,?,?)", (cur.lastrowid, a.amount, a.amount,
                                               "manual", now_iso()))
        conn.commit()
        return _asset_out(conn, _row_or_404(conn, "assets", cur.lastrowid))
    finally:
        conn.close()


@router.patch("/assets/{asset_id}")
def update_asset(asset_id: int, a: AssetIn):
    conn = get_conn()
    try:
        old = _row_or_404(conn, "assets", asset_id)
        program_code = (a.program_code or a.program or old.get("program_code")
                        or ("united" if a.kind in ("pluspoints", "pqp", "pqf") else ""))
        conn.execute(
            "UPDATE assets SET kind=?, label=?, program=?, program_code=?, amount=?, unit=?,"
            " expires_on=?, reference=?, updated_at=?, notes=? WHERE id=?",
            (a.kind, a.label.strip(), a.program, program_code, a.amount, a.unit, a.expires_on,
             a.reference, now_iso(), a.notes, asset_id))
        if a.amount != old["amount"]:
            conn.execute("INSERT INTO asset_history"
                         " (asset_id, amount, delta, reason, recorded_at) VALUES (?,?,?,?,?)",
                         (asset_id, a.amount, a.amount - old["amount"], "manual", now_iso()))
        conn.commit()
        return _asset_out(conn, _row_or_404(conn, "assets", asset_id))
    finally:
        conn.close()


@router.delete("/assets/{asset_id}")
def delete_asset(asset_id: int):
    conn = get_conn()
    try:
        conn.execute("DELETE FROM asset_history WHERE asset_id = ?", (asset_id,))
        conn.execute("DELETE FROM assets WHERE id = ?", (asset_id,))
        conn.commit()
        return {"deleted": asset_id}
    finally:
        conn.close()


# ------------------------------------------------------------------ status

class StatusTargetIn(BaseModel):
    program: str = "UA MileagePlus"
    tier: str
    pqp_required: int | None = None       # path A points
    pqf_required: int | None = None       # path A flights
    pqp_only_required: int | None = None  # path B points, no flights
    current_pqp: int | None = None
    current_pqf: int | None = None
    qualification_year: int | None = None


@router.get("/status-target")
def get_status_target():
    conn = get_conn()
    try:
        r = conn.execute("SELECT * FROM status_targets ORDER BY id DESC LIMIT 1").fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


@router.post("/status-target")
def set_status_target(t: StatusTargetIn):
    conn = get_conn()
    try:
        conn.execute("DELETE FROM status_targets")
        conn.execute(
            "INSERT INTO status_targets (program, tier, pqp_required, pqf_required,"
            " qualification_year, pqp_only_required, current_pqp, current_pqf)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (t.program, t.tier, t.pqp_required, t.pqf_required,
             t.qualification_year or date.today().year, t.pqp_only_required,
             t.current_pqp, t.current_pqf))
        conn.commit()
        return get_status_target()
    finally:
        conn.close()


@router.get("/status-progress")
def status_progress():
    conn = get_conn()
    try:
        return queries_v2.status_progress(conn) or {"target": None}
    finally:
        conn.close()


# -------------------------------------------------------------- resolution

@router.get("/resolve/flight")
def resolve_flight(flight: str, date: str | None = None):
    conn = get_conn()
    try:
        return refdata.resolve_flight(conn, flight, date) or {"found": False}
    finally:
        conn.close()


@router.get("/resolve/airport")
def resolve_airport(iata: str):
    conn = get_conn()
    try:
        return refdata.resolve_airport(conn, iata) or {"found": False, "iata": iata.upper()}
    finally:
        conn.close()


class UserAirportIn(BaseModel):
    iata: str
    name: str
    city: str | None = None
    country: str | None = None
    tz: str | None = None


@router.post("/airports")
def add_user_airport(a: UserAirportIn):
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO user_airports (iata, name, city, country, tz, created_at)"
            " VALUES (?,?,?,?,?,?) ON CONFLICT(iata) DO UPDATE SET name=excluded.name,"
            " city=excluded.city, country=excluded.country, tz=excluded.tz",
            (a.iata.strip().upper(), a.name.strip(), a.city, a.country, a.tz, now_iso()))
        conn.commit()
        return refdata.resolve_airport(conn, a.iata)
    finally:
        conn.close()


@router.get("/upgrade-rules")
def upgrade_rules(cabin: str, fare_class: str):
    """Inline microcopy for the segment form: cost the moment a class is picked."""
    rules = refdata.upgrade_rules_all(cabin, fare_class)
    return {"rules": rules, "revenue_classes": refdata.REVENUE_CLASSES.get(cabin, {})}


@router.get("/revenue-classes")
def revenue_classes():
    return refdata.REVENUE_CLASSES


@router.get("/carriers")
def carriers():
    return refdata.CARRIERS


@router.get("/aircraft-suggestions")
def aircraft_suggestions():
    conn = get_conn()
    try:
        # Fetched on every page load to fill the segment form's datalist. The
        # DISTINCT is a full scan of the observation table, so it is computed
        # at ingest and read back as a list of ~40 strings.
        cached = derived.meta_json(conn, "aircraft_json")
        if cached is not None:
            return {"aircraft": cached}
        return {"aircraft": [r[0] for r in conn.execute(
            "SELECT DISTINCT aircraft FROM observations WHERE aircraft IS NOT NULL"
            " ORDER BY aircraft").fetchall()]}
    finally:
        conn.close()


# ------------------------------------------------------ inventory pivot etc

@router.get("/inventory/flights")
def inventory_flights(origin: str | None = None, dest: str | None = None,
                      flight: str | None = None, date_from: str | None = None,
                      date_to: str | None = None, has_class: str | None = None,
                      fresh: int | None = None, min_seats: int | None = None,
                      sort: str = "date", desc: bool = False, page: int = 1):
    conn = get_conn()
    try:
        derived.ensure_fresh(conn)
        rows, total, stale_hidden = queries_v2.flight_table(
            conn, origin=origin, dest=dest, flight=flight, date_from=date_from,
            date_to=date_to, must_have_class=has_class, fresh_hours=fresh,
            min_seats=min_seats, sort=sort, desc=desc, page=page)
        overlays = award_overlays_for_flights(conn, rows)
        for row in rows:
            row["awards"] = overlays.get((
                row["departure_date"], row["origin"], row["destination"]
            ), [])
        total_all = derived.meta_int(conn, "flight_current_count")
        if total_all is None:
            total_all = conn.execute("SELECT COUNT(*) FROM flight_current").fetchone()[0]
        return {"rows": rows, "total": total, "total_all": total_all,
                "stale_hidden": stale_hidden, "page": page,
                "page_size": queries_v2.PAGE_SIZE,
                "pages": max(1, -(-total // queries_v2.PAGE_SIZE)),
                **queries_v2.comparability(conn)}
    finally:
        conn.close()


@router.get("/band")
def band():
    conn = get_conn()
    try:
        derived.ensure_fresh(conn)
        return queries_v2.band(conn)
    finally:
        conn.close()


@router.get("/patterns")
def patterns(date: str, flight: str, origin: str, dest: str, fare_class: str):
    conn = get_conn()
    try:
        return queries_v2.pattern_stats(conn, date, flight.upper(), origin.upper(),
                                        dest.upper(), fare_class.upper()) or {}
    finally:
        conn.close()


@router.get("/search")
def search_api(q: str):
    conn = get_conn()
    try:
        return {"results": queries_v2.search(conn, q)}
    finally:
        conn.close()


# ------------------------------------------------------------------- today

@router.get("/today")
def today():
    """The Today composite: expiring assets, upcoming segments already mapped
    onto the §8.6 card states, and what changed since the last export."""
    conn = get_conn()
    try:
        derived.ensure_fresh(conn)
        assets = [dict(r) for r in conn.execute(
            "SELECT * FROM assets WHERE expires_on IS NOT NULL ORDER BY expires_on").fetchall()]
        expiring = []
        for a in assets:
            b = _expiry_bucket(a["expires_on"])
            if b in ("critical", "warning"):
                a["expiry_bucket"] = b
                a["days_left"] = (date.fromisoformat(a["expires_on"]) - date.today()).days
                expiring.append(a)

        today_iso = date.today().isoformat()
        segs = [dict(s) for s in conn.execute(
            "SELECT s.*, b.confirmation, b.trip_id FROM segments s"
            " JOIN bookings b ON b.id = s.booking_id"
            " WHERE s.departure_date >= ? ORDER BY s.departure_date, s.depart_time",
            (today_iso,)).fetchall()]
        for s in segs:
            s["upgrade"] = queries_v2.segment_upgrade_state(conn, s)
            s["carrier_name"] = refdata.carrier_name(s.get("operating_carrier"))
            s["card"] = queries_v2.segment_card(conn, s)

        fallbacks = {
            row["segment_id"]: row for row in booked_segment_fallbacks(conn)
        }
        for s in segs:
            if s["id"] in fallbacks:
                s["award_fallback"] = fallbacks[s["id"]]

        # §7.1: actionability first, then departure.  Only the first
        # actionable segment gets full visual weight; everything else is a
        # collapsed supporting card.
        segs.sort(key=lambda s: (s["card"]["sort_rank"], s["departure_date"]))
        first_actionable = next((
            segment for segment in segs
            if segment["card"]["state"] in ("confirmable", "space_open")
        ), None)
        for s in segs:
            s["card"]["weight"] = "full" if s is first_actionable else "collapsed"

        return {"expiring_assets": expiring,
                "upcoming_segments": segs,
                "changes": queries_v2.scoped_changes(conn)}
    finally:
        conn.close()


# ---------------------------------------------------------------- settings+

class DisplayIn(BaseModel):
    fresh_hours: int = 24
    density: str = "comfortable"   # comfortable 36px | compact 28px
    # Bundle 3 renders the toggle; award_pricing reads this same settings
    # key (C3). Default OFF: cpp stays raw unless the user opts in.
    cpp_shows_bonus: bool = False


@router.get("/display")
def get_display():
    conn = get_conn()
    try:
        rows = dict(conn.execute(
            "SELECT key, value FROM settings "
            "WHERE key IN ('fresh_hours','density','cpp_shows_bonus')").fetchall())
        default_cpp = float(
            config.load_settings().get("valuation", {}).get("default_cpp", 1.5))
        return {"fresh_hours": int(rows.get("fresh_hours", 24)),
                "density": rows.get("density", "comfortable"),
                "cpp_shows_bonus": rows.get("cpp_shows_bonus", "0") == "1",
                "valuation_default_cpp": default_cpp}
    finally:
        conn.close()


@router.post("/display")
def set_display(d: DisplayIn):
    conn = get_conn()
    try:
        for k, v in (("fresh_hours", str(d.fresh_hours)), ("density", d.density),
                     ("cpp_shows_bonus", "1" if d.cpp_shows_bonus else "0")):
            conn.execute("INSERT INTO settings (key, value) VALUES (?,?)"
                         " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
        conn.commit()
        return get_display()
    finally:
        conn.close()


@router.get("/db-stats")
def db_stats():
    from app import main
    conn = get_conn()
    try:
        obs = derived.meta_int(conn, "observation_count")
        if obs is None:
            obs = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        snaps = conn.execute(
            "SELECT COUNT(*) FROM snapshots WHERE source='seatsaero_csv'"
        ).fetchone()[0]
    finally:
        conn.close()
    size = os.path.getsize(main.DB_PATH) if os.path.exists(main.DB_PATH) else 0
    watch = config.resolved_watch_dir()
    from app.storage import status
    return {"storage": status(main.DB_PATH, watch),
            "observations": obs, "snapshots": snaps, "db_bytes": size,
            "archive_path": str(watch / "_ingested")}
