"""RouteMaxx endpoints: bidirectional hub ranking (hubs2/hub2), the solve
(solve2), trip detail, and the save-as-trip-option lifecycle (Trips
integration spec).

The solve orchestrates the two existing clients — Seats.aero for award legs,
SerpApi for cash legs — cache-first, and reports the logical calls fired so
the UI cost line and reality can be compared number-for-number. The 1.x
surface (/solve, /hubs, /hub, /cost) was retired in v1.4 after the caller
audit found nothing using it.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date as date_type, datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import (config, db, fx, multicity, refdata, routemaxx, saved_objects,
                 solve_history, wallet)
from app.api_awards import get_awards_client
from app.api_serp import get_serp_client
from app.integrations.awards import (
    normalise_many,
    store_awards,
)
from app.integrations.seatsaero import QuotaBackoff, SeatsAeroDisabled

log = logging.getLogger("cleared.routemaxx")

router = APIRouter(prefix="/api/routemaxx", tags=["routemaxx"])

# Seats.aero source -> the wallet/transfer-graph program code.
SOURCE_TO_WALLET = {
    "united": "united", "aeroplan": "aeroplan", "turkish": "turkish",
    "singapore": "singapore", "lifemiles": "avianca", "lufthansa": "lufthansa",
}


def _db_path():
    from app import main
    return main.DB_PATH


def _conn():
    return db.pooled_connection(_db_path())


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _program_name(code: str) -> str:
    programs = _programs()
    entry = programs.get(code)
    return entry.get("name") if isinstance(entry, dict) and entry.get("name") else code


_PROGRAMS_CACHE: dict | None = None


def _programs() -> dict:
    global _PROGRAMS_CACHE
    if _PROGRAMS_CACHE is None:
        path = config.ROOT / "config" / "programs.json"
        _PROGRAMS_CACHE = json.loads(path.read_text()) if path.exists() else {}
    return _PROGRAMS_CACHE


def _configured_sources() -> list[str]:
    values = list(config.load_settings().get("seatsaero", {}).get("sources", []))
    return [str(v).lower() for v in values] or ["united", "aeroplan", "lifemiles"]


# ------------------------------------------------------------------ models


class SaveOptionIn(BaseModel):
    journey: dict
    direction: str = "outbound"          # outbound | return | oneway
    trip_id: int | None = None           # append to this unconfirmed trip
    trip_name: str | None = None         # or create a new one (auto-named if empty)
    original_query: dict | None = None   # the solve that produced this journey;
                                         # Refresh re-runs it (saved-object model)


# ------------------------------------------------- shared search helpers


def _lowest_cabin(cabins: list[str]) -> str:
    for cabin in routemaxx.CABIN_ORDER:
        if cabin in cabins:
            return cabin
    return cabins[0]


@dataclass
class AxisFetch:
    """v1.6 outcome contract for one axis of one search pair.

    A bare `[]` cannot tell "searched, none exists" from "never searched"
    from "searched and lost the answer" — the class behind the ZRH→SFO
    "no award space" lie. Only status=="searched" (or a partial that DID
    deliver rows) may ever be read as evidence about the market."""

    status: str                                  # searched | partial | skipped | failed
    options: list[dict[str, Any]] = field(default_factory=list)
    reason: str | None = None

    @property
    def searched(self) -> bool:
        return self.status == "searched"


@dataclass
class PairFetch:
    """One search pair's combined options plus each axis's outcome (v1.6)."""

    options: list[dict[str, Any]] = field(default_factory=list)
    cash: AxisFetch | None = None
    award: AxisFetch | None = None

    @property
    def all_searched(self) -> bool:
        """Every REQUESTED axis completed — the only state whose empty
        options may be presented as a market fact."""
        return all(f.searched for f in (self.cash, self.award) if f is not None)

    def cause(self) -> str:
        """Honest one-phrase cause for the first incomplete axis."""
        for f in (self.award, self.cash):
            if f is not None and not f.searched:
                return _axis_cause(f)
        return ""


def _axis_cause(f: AxisFetch) -> str:
    return {"skipped": "quota paused",
            "failed": "provider error",
            "partial": "interrupted — may be incomplete"}.get(f.status, "")


async def _cash_search(serp, origin: str, destination: str, date: str,
                       cabin: str, *, force_refresh: bool,
                       fired: dict) -> AxisFetch:
    """One SerpApi call (per expanded airport pair) -> detailed cash options.
    A metro-code endpoint fans out; the cost model counted that fan-out.
    Returns the v1.6 outcome — per-pair failures degrade to `partial`,
    total failure to `failed`, never a silent empty."""
    options: list[dict[str, Any]] = []
    pairs = failures = 0
    first_error: str | None = None
    for dep in multicity.expand(origin) or [origin]:
        for arr in multicity.expand(destination) or [destination]:
            pairs += 1
            fired["cash"] += 1
            try:
                payload, cache_hit = await serp.flights(
                    departure_id=dep, arrival_id=arr, outbound_date=date,
                    cabin=routemaxx.SERP_CABIN[cabin], force_refresh=force_refresh)
            except Exception as exc:  # one dead pair must not kill the solve
                failures += 1
                first_error = first_error or str(exc)
                log.warning("cash search %s->%s failed: %s", dep, arr, exc)
                fired["errors"].append(f"cash {dep}->{arr}: {exc}")
                continue
            if cache_hit:
                fired["cash_cache_hits"] += 1
            options.extend(routemaxx.cash_options(payload, cabin=cabin))
    options.sort(key=lambda o: (o["price_dollars"], o["stops"]))
    if failures == 0:
        return AxisFetch("searched", options)
    if failures < pairs:
        return AxisFetch("partial", options, first_error)
    return AxisFetch("failed", options, first_error)


async def _award_search(seats, conn, origin: str, destination: str, date: str,
                        cabins: list[str], *, force_refresh: bool,
                        fired: dict) -> AxisFetch:
    """One Seats.aero call (all cabins, all sources travel together).
    Raw items feed the per-segment adapter; normalised rows also refresh the
    app's latest_awards read model so the rest of Cleared benefits.
    Returns the v1.6 outcome — a quota skip is a SKIP, never an empty."""
    fired["award"] += 1
    try:
        result = await seats.search(
            origin_airport=origin.upper(), destination_airport=destination.upper(),
            start_date=date, end_date=date,
            sources=",".join(_configured_sources()),
            cabins=",".join(cabins), order_by="lowest_mileage",
            include_trips=True, take=500,
            force_refresh=force_refresh)
    except (SeatsAeroDisabled, QuotaBackoff) as exc:
        fired["award"] -= 1  # the guarded call never left the building
        fired["skipped"].append(f"award {origin}->{destination}: {exc}")
        return AxisFetch("skipped", [], str(exc))
    except Exception as exc:
        log.warning("award search %s->%s failed: %s", origin, destination, exc)
        fired["errors"].append(f"award {origin}->{destination}: {exc}")
        return AxisFetch("failed", [], str(exc))
    fired["award_cache_hits"] += result.cache_hits
    try:
        store_awards(
            conn, normalise_many(result.items),
            sources=_configured_sources(),
            scopes=[{"source": s, "origin": origin, "destination": destination,
                     "cabin": routemaxx.CABIN_TO_CODE.get(c, "*"),
                     "date_from": date, "date_to": date, "scope_kind": "search"}
                    for s in _configured_sources() for c in cabins])
    except Exception as exc:
        log.warning("award store failed (non-fatal): %s", exc)
    return AxisFetch(result.status, routemaxx.award_options(result.items, cabins=cabins),
                     result.reason)


def _wallet_transfer_partners(conn, program: str, miles: int | None) -> dict[str, Any] | None:
    """The transfer partners that reach a program (Wallet + transfer graph).

    v1.2 removed the balance-only "can you book this" verdict entirely: it was
    wrong for transfer-based bookings — the common case — and a confidently
    wrong verdict costs more trust than it adds. Only the partners list ships;
    it is correct. A real verdict returns only when it is transfer-graph aware,
    and then built once, in one place, for every surface.
    """
    code = SOURCE_TO_WALLET.get((program or "").lower())
    if not code or not miles:
        return None
    try:
        result = wallet.transfer_paths(conn, code, float(miles))
    except wallet.WalletError:
        return None
    partners = []
    for path in result["paths"]:
        if path["kind"] != "transfer":
            continue
        partners.append({
            "code": path["from_program"],
            "name": _program_name(path["from_program"]),
            "have": path["available"] > 0,
            "covers": path["covered"],
            "ratio": path.get("effective_ratio"),
            "points_to_send": path.get("points_to_send"),
        })
    return {
        "program": code,
        "program_name": _program_name(code),
        "partners": partners,
    }


@router.get("/trip-detail/{availability_id}")
async def trip_detail(availability_id: str, cabin: str = "business"):
    """Per-segment timetable for one award availability — the /search shape
    has no segment times, so the drawer lazily fetches /trips (1 Seats.aero
    call, 6h-cached; the UI discloses it)."""
    seats = get_awards_client()
    conn = _conn()
    try:
        try:
            payload = await seats.trips(availability_id)
        except (SeatsAeroDisabled, QuotaBackoff) as exc:
            return {"available": False, "message": str(exc)}
        items = payload.get("data") if isinstance(payload, dict) else payload
        trips = []
        for raw in items or []:
            if not isinstance(raw, dict):
                continue
            source = str(raw.get("Source") or "").lower()
            segments = routemaxx._award_segments(raw, source, cabin)
            for seg in segments:
                seg["dep_tz"] = routemaxx.tz_labels(
                    conn, seg.get("dep_airport") or "", seg.get("dep_time_local"))
                seg["arr_tz"] = routemaxx.tz_labels(
                    conn, seg.get("arr_airport") or "", seg.get("arr_time_local"))
                seg["aerolopa_url"] = routemaxx.aerolopa_url(
                    seg.get("flight_number"), seg.get("operating_carrier"),
                    seg.get("aircraft"))
            trips.append({
                "trip_id": raw.get("ID"),
                "cabin": str(raw.get("Cabin") or "").lower(),
                "mileage_cost": raw.get("MileageCost"),
                "stops": raw.get("Stops"),
                "flight_numbers": raw.get("FlightNumbers"),
                "segments": segments,
            })
        return {"available": True, "trips": trips}
    finally:
        conn.close()


# ------------------------------------------------- trips options lifecycle


def _summary_from_journey(journey: dict) -> dict:
    totals = journey.get("totals") or {}
    return {
        "origin": journey.get("origin"),
        "destination": journey.get("destination"),
        "date": journey.get("date"),
        "hub": journey.get("hub"),
        "total_out_of_pocket": totals.get("out_of_pocket"),
        "total_miles": totals.get("miles_used"),
        "stops": totals.get("total_stops"),
        "connection_risk": (journey.get("connection") or {}).get("risk_level"),
        "connection_minutes": (journey.get("connection") or {}).get("minutes"),
        "blended_cpp": totals.get("blended_cpp"),
    }


def _auto_trip_name(journey: dict) -> str:
    date_text = journey.get("date") or ""
    month = ""
    try:
        month = date_type.fromisoformat(date_text).strftime("%b")
    except ValueError:
        pass
    return f"{journey.get('origin')} → {journey.get('destination')}, {month}".strip(", ")


@router.post("/save-option")
def save_option(payload: SaveOptionIn):
    if payload.direction not in ("outbound", "return", "oneway"):
        raise HTTPException(422, "direction must be outbound/return/oneway")
    journey = payload.journey
    if not journey or not journey.get("legs"):
        raise HTTPException(422, "journey payload is empty")
    conn = _conn()
    try:
        now = _now_iso()
        if payload.trip_id is not None:
            trip = conn.execute("SELECT * FROM trips WHERE id=?",
                                (payload.trip_id,)).fetchone()
            if not trip:
                raise HTTPException(404, f"trip {payload.trip_id} not found")
            trip = dict(trip)
            if (trip.get("status") or "confirmed") != "unconfirmed":
                raise HTTPException(409, "options can only be added to an unconfirmed trip")
            trip_id = trip["id"]
        else:
            name = (payload.trip_name or "").strip() or _auto_trip_name(journey)
            cur = conn.execute(
                "INSERT INTO trips (name, start_date, end_date, party_size, notes,"
                " status, created_at) VALUES (?,?,?,?,?,?,?)",
                (name, journey.get("date"), journey.get("date"), 1, None,
                 "unconfirmed", now))
            trip_id = int(cur.lastrowid)
        # A LIVE saved object (Bundle 4 item 40): the full journey, the
        # original solve query so Refresh can re-run it, and a history that
        # starts at save time — not a frozen capture.
        captured = journey.get("solved_at") or now
        cur = conn.execute(
            "INSERT INTO trip_options (trip_id, source, direction, status,"
            " created_at, captured_at, summary, journey, original_query)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (trip_id, "routemaxx", payload.direction, "candidate", now,
             captured,
             json.dumps(_summary_from_journey(journey)),
             json.dumps(journey),
             json.dumps(payload.original_query) if payload.original_query else None))
        option_id = int(cur.lastrowid)
        saved_objects.initial_journey_checks(conn, option_id, journey, captured)
        conn.commit()
        count = conn.execute(
            "SELECT COUNT(*) FROM trip_options WHERE trip_id=?", (trip_id,)
        ).fetchone()[0]
        trip_row = dict(conn.execute("SELECT * FROM trips WHERE id=?",
                                     (trip_id,)).fetchone())
        return {"trip": trip_row, "option_id": option_id, "option_count": count}
    finally:
        conn.close()


def _strip_flight_number(value: str | None) -> str | None:
    return value.replace(" ", "").upper() if value else None


def _materialise_itinerary(conn, trip_id: int, journey: dict) -> list[int]:
    """A confirmed option becomes real bookings+segments — one booking per
    leg, because an assembled journey IS separate tickets (self-transfer)."""
    booking_ids = []
    for leg in journey.get("legs") or []:
        cost = leg.get("cost") or {}
        if leg.get("priced_as") == "cash":
            paid = cost.get("cash_dollars")
            note = "RouteMaxx positioning leg (cash)" if leg.get("role") == "positioning" \
                else "RouteMaxx trunk leg (cash)"
        else:
            paid = cost.get("taxes_dollars")
            program = cost.get("program_name") or cost.get("program") or "award"
            note = (f"RouteMaxx {leg.get('role')} leg — award, "
                    f"{cost.get('miles', 0):,} mi via {program}")
        cur = conn.execute(
            "INSERT INTO bookings (trip_id, total_paid, currency, notes)"
            " VALUES (?,?,?,?)", (trip_id, paid, "USD", note))
        booking_id = int(cur.lastrowid)
        booking_ids.append(booking_id)
        for seq, seg in enumerate(leg.get("segments") or [], start=1):
            dep_local = str(seg.get("dep_time_local") or "")
            dep_date = dep_local[:10] or journey.get("date")
            dep_hm = dep_local[11:16] or None
            arr_hm = str(seg.get("arr_time_local") or "")[11:16] or None
            flight = _strip_flight_number(seg.get("flight_number"))
            carrier = (flight or "")[:2] or None
            conn.execute(
                "INSERT INTO segments (booking_id, seq, departure_date,"
                " flight_number, operating_carrier, origin, destination,"
                " depart_time, arrive_time, aircraft, cabin, fare_class,"
                " upgrade_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (booking_id, seq, dep_date, flight or "UNKNOWN", carrier,
                 seg.get("dep_airport"), seg.get("arr_airport"),
                 dep_hm, arr_hm, seg.get("aircraft"),
                 "premium_plus" if seg.get("cabin") == "premium" else seg.get("cabin"),
                 seg.get("fare_class"), "none"))
    return booking_ids


# Option reads, refresh, search-other-currency, confirm, and remove all live
# at /api/trips/options/* (api_saved) — the ONE saved-object model shared with
# watches (Bundle 4 item 40). This router only writes the journey in
# (save-option) and keeps _summary_from_journey/_materialise_itinerary, which
# api_saved reuses for journey options.


# ======================================================================
# RouteMaxx 2.0 — bidirectional hub endpoints.
# The page talks to /hubs2, /hub2 and /solve2. Saved options re-price leg
# by leg in api_saved (never through a solve), so the 1.x endpoints had no
# callers left and were retired in v1.4.
# ======================================================================


class RoleConfig(BaseModel):
    cash: bool = False
    award: bool = False
    cabins: list[str] = Field(default_factory=lambda: ["economy"])


class Solve2In(BaseModel):
    origin: str
    destination: str
    date: str
    long_haul: RoleConfig
    connector: RoleConfig
    dep_hubs: list[str] = Field(default_factory=list)
    arr_hubs: list[str] = Field(default_factory=list)
    use_dep: bool = True
    use_arr: bool = True
    max_total_stops: int = 2
    # 2.1 A1: no default cap — every viable pair is evaluated. Supplying a
    # cap here is the opt-in.
    both_ends_cap: int | None = None
    force_refresh: bool = False


def _primary_airport(code: str) -> str:
    code = (code or "").strip().upper()
    if multicity.is_code(code):
        return multicity.expand(code)[0]
    return code


@router.get("/hubs2")
def hubs2(origin: str = "", destination: str = ""):
    """Both hub categories, each anchored to its own endpoint (2.0 §2).

    Departure hubs rank by proximity to the ORIGIN, arrival hubs by
    proximity to the DESTINATION. Either endpoint may be missing — its
    category returns empty so the other can populate immediately.
    Exclusions (endpoints + metro-mates of both) apply to BOTH lists."""
    conn = _conn()
    try:
        o = _primary_airport(origin)
        d = _primary_airport(destination)
        if not o and not d:
            raise HTTPException(422, "supply at least one endpoint")
        return routemaxx.hub_categories(conn, o, d)
    finally:
        conn.close()


@router.get("/hub2")
def describe_hub2(anchor: str, iata: str, origin: str = "", destination: str = ""):
    """Manual '+ hub' chip for either category: anchored distance/estimate,
    endpoint/metro-mate exclusion enforced (a hub equal to an endpoint or
    its metro-mate is rejected, same rule as auto candidates)."""
    conn = _conn()
    try:
        anchor_code = _primary_airport(anchor)
        code = (iata or "").strip().upper()
        exclude = routemaxx.hub_exclusions(
            conn, _primary_airport(origin), _primary_airport(destination))
        if code in exclude:
            raise HTTPException(422, f"{code} is an endpoint (or its metro-mate) — not usable as a hub")
        row = routemaxx.describe_hub(conn, anchor_code, code)
        if not row:
            raise HTTPException(404, f"unknown airport {code}")
        row["tier"] = 1
        return row
    finally:
        conn.close()


def _validate_role(name: str, role: RoleConfig) -> None:
    if not (role.cash or role.award):
        raise HTTPException(422, f"{name} needs at least one of cash/award checked")
    if not role.cabins:
        raise HTTPException(422, f"{name} needs at least one cabin")
    for cabin in role.cabins:
        if cabin not in routemaxx.CABIN_ORDER:
            raise HTTPException(422, f"unknown cabin '{cabin}'")


@router.post("/solve2")
async def solve2(payload: Solve2In):
    """The 2.0 solve: four shapes, gated by the stop budget; long-haul and
    connector searched by ROLE; ALL viable both-ends pairs evaluated
    (2.1 A1 — a cap is opt-in via both_ends_cap, never a default);
    connector results reused across shapes (never re-queried — the reuse
    is counted and returned)."""
    _validate_role("long-haul leg", payload.long_haul)
    _validate_role("connector hops", payload.connector)
    try:
        date_type.fromisoformat(payload.date)
    except ValueError:
        raise HTTPException(422, f"bad date '{payload.date}'")
    if not (payload.use_dep or payload.use_arr):
        raise HTTPException(422, "at least one hub category must be on")

    origin = payload.origin.strip().upper()
    destination = payload.destination.strip().upper()
    if not origin or not destination:
        raise HTTPException(422, "both endpoints are required")
    dep_hubs = [h.strip().upper() for h in payload.dep_hubs if h.strip()]
    arr_hubs = [h.strip().upper() for h in payload.arr_hubs if h.strip()]
    budget = max(0, payload.max_total_stops)

    use_dep = payload.use_dep and bool(dep_hubs)
    use_arr = payload.use_arr and bool(arr_hubs)
    shapes = routemaxx.permitted_shapes(budget, use_dep=use_dep, use_arr=use_arr)

    # ---- History feature: same-day re-search cache -----------------------
    # An identical request already solved this quota day is served from the
    # stored record — no fetches, no solve loop. The stored payload travels
    # verbatim (its award_status / notes name their own incompleteness, D2);
    # force_refresh is the deliberate bypass (F4).
    req_canonical = solve_history.canonical_request(payload)
    req_hash = solve_history.request_hash(req_canonical)
    if not payload.force_refresh:
        cache_conn = _conn()
        try:
            hit = solve_history.cache_lookup(cache_conn, req_hash)
        finally:
            cache_conn.close()
        if hit is not None:
            return solve_history.serve_cached(hit)

    seats = get_awards_client()
    serp = get_serp_client()
    seats_net_before = seats.network_calls
    serp_net_before = serp.network_calls
    fired = {"cash": 0, "award": 0, "cash_cache_hits": 0, "award_cache_hits": 0,
             "errors": [], "skipped": []}
    reused = {"count": 0}          # in-solve result reuse (C3: no re-query)
    search_cache: dict[tuple, "PairFetch"] = {}
    award_fetches: list[AxisFetch] = []   # every award outcome, for award_status

    conn = _conn()
    try:
        origin_airport = _primary_airport(origin)
        lh_cash_cabin = _lowest_cabin(payload.long_haul.cabins)
        conn_cash_cabin = _lowest_cabin(payload.connector.cabins)

        # ---- v1.6 defect 5: quota pre-flight ------------------------------
        # Upper bound of award searches this solve can fire (mirrors the go
        # bar's estimate, per axis). The FIRST award search doubles as the
        # probe: its header is read and the go/no-go decided BEFORE backoff
        # arming can poison the rest of the solve (Change 2 ordering).
        pair_count = len(dep_hubs) * len(arr_hubs)
        planned_award = (
            ((1 + len(dep_hubs) + len(arr_hubs) + pair_count)
             if payload.long_haul.award else 0)
            + ((len(dep_hubs) + len(arr_hubs) + pair_count)
               if payload.connector.award else 0))
        probe_state = {"pending": planned_award > 0, "refused": False,
                       "reason": None, "remaining": None}

        async def guarded_award_search(frm: str, to: str, cabins: list[str],
                                       date: str) -> AxisFetch:
            if probe_state["refused"]:
                f = AxisFetch("skipped", [], probe_state["reason"])
                fired["skipped"].append(f"award {frm}->{to}: {probe_state['reason']}")
                return f
            if not probe_state["pending"]:
                return await _award_search(
                    seats, conn, frm, to, date, cabins,
                    force_refresh=payload.force_refresh, fired=fired)
            probe_state["pending"] = False
            with seats.defer_backoff_arming() as probe:
                f = await _award_search(
                    seats, conn, frm, to, date, cabins,
                    force_refresh=payload.force_refresh, fired=fired)
            probe_state["remaining"] = probe.remaining
            if (probe.remaining is not None
                    and probe.remaining < planned_award
                    + seats.backoff_below_remaining):
                probe_state["refused"] = True
                probe_state["reason"] = (
                    f"quota pre-flight: pool has {probe.remaining} calls,"
                    f" solve planned ~{planned_award} award searches —"
                    " award axis not run")
            probe.apply()      # arming strictly AFTER the decision (Change 2)
            return f

        async def pair_options(frm: str, to: str, role: RoleConfig,
                               cash_cabin: str, date: str) -> PairFetch:
            """All options for one search pair under one role config on one
            DATE, WITH each axis's outcome (v1.6). Cached per (pair, boxes,
            cabins, date) for the life of the solve — both-ends junction
            legs hit this cache instead of re-querying."""
            key = (frm, to, role.cash, role.award,
                   tuple(sorted(role.cabins)), cash_cabin, date)
            if key in search_cache:
                reused["count"] += 1
                return search_cache[key]
            pf = PairFetch()
            if role.cash:
                pf.cash = await _cash_search(
                    serp, frm, to, date, cash_cabin,
                    force_refresh=payload.force_refresh, fired=fired)
                pf.options += pf.cash.options
            if role.award:
                pf.award = await guarded_award_search(frm, to, role.cabins, date)
                award_fetches.append(pf.award)
                pf.options += pf.award.options
            search_cache[key] = pf
            return pf

        def arrival_date(option) -> str:
            """The date an option LANDS — an onward hop after a long-haul
            must be searched on this day, not the journey's departure day
            (a transatlantic long-haul routinely arrives +1)."""
            text = str(option.get("arr_time_local") or "")[:10]
            return text if len(text) == 10 else payload.date

        def long_haul_choices(rows: list[dict]) -> list[dict]:
            """Best award per program (top 1 overall) + best cash row."""
            choices: list[dict] = []
            award_rows = [r for r in rows if r["priced_as"] == "award"]
            cash_rows = [r for r in rows if r["priced_as"] == "cash"]
            if award_rows:
                per_program: dict[str, dict] = {}
                for row in award_rows:
                    held = per_program.get(row["source"])
                    if held is None or (row["miles"], not row["taxes_known"]) < (
                            held["miles"], not held["taxes_known"]):
                        per_program[row["source"]] = row
                best = sorted(per_program.values(),
                              key=lambda r: (r["miles"], not r["taxes_known"]))
                choices += best[:1]
            if cash_rows:
                choices.append(cash_rows[0])
            return choices

        def best_cash(rows: list[dict]) -> dict | None:
            cash_rows = [r for r in rows if r["priced_as"] == "cash"]
            return cash_rows[0] if cash_rows else None

        # ---- direct check: baseline + the direct shape itself ------------
        # The all-cash baseline (lowest long-haul cabin) always fires — it
        # powers by-value ranking and the cabin-matched cpp baseline.
        direct_cash_fetch = await _cash_search(
            serp, origin_airport, destination, payload.date, lh_cash_cabin,
            force_refresh=payload.force_refresh, fired=fired)
        direct_cash = direct_cash_fetch.options[0] if direct_cash_fetch.options else None
        all_cash_baseline = direct_cash["price_dollars"] if direct_cash else None
        direct_award_fetch: AxisFetch | None = None
        if payload.long_haul.award:
            direct_award_fetch = await guarded_award_search(
                origin, destination, payload.long_haul.cabins, payload.date)
            award_fetches.append(direct_award_fetch)

        journeys: list[dict] = []
        hub_notes: list[dict] = []

        def note(hub: str, text: str) -> None:
            hub_notes.append({"hub": hub, "note": text})

        def award_empty_note(label: str, where: str, f: AxisFetch | None) -> None:
            """The honest note for an award axis that produced no options.
            'no award space' is a MARKET FACT and only a completed search may
            say it (v1.6); every other outcome names itself."""
            if f is None:
                return
            if f.searched:
                note(label, f"no award space {where}")
            elif f.status == "partial":
                note(label, f"award check {where} interrupted — may be incomplete")
            else:
                note(label, f"award not checked {where} — {_axis_cause(f)}")

        # ---- direct shape -------------------------------------------------
        # v1.6 defect 4: the base pair reports through the same channel as
        # every hub — its award failure was structurally silent before.
        direct_award_rows = direct_award_fetch.options if direct_award_fetch else []
        direct_options: list[dict] = []
        direct_options += long_haul_choices(direct_award_rows)
        if payload.long_haul.cash and direct_cash is not None:
            direct_options.append(direct_cash)
        if payload.long_haul.award and not direct_award_rows:
            award_empty_note(f"{origin}→{destination}",
                             f"{origin} → {destination} (direct)",
                             direct_award_fetch)
        if payload.long_haul.cash and not direct_cash_fetch.searched:
            note(f"{origin}→{destination}",
                 f"cash check {origin} → {destination} (direct) "
                 f"{_axis_cause(direct_cash_fetch)}")
        for option in direct_options:
            journey = routemaxx.assemble_journey2(
                conn, origin=origin, destination=destination,
                date=payload.date, shape=routemaxx.SHAPE_DIRECT,
                dep_hub=None, arr_hub=None, leg_options=[option],
                comparable_cash=[direct_cash],
                all_cash_baseline=all_cash_baseline,
                baseline_cabin=lh_cash_cabin)
            if journey is not None:
                journeys.append(journey)

        # ---- departure-hub shape: O →(conn) D →(LH) X ----------------------
        dep_connector_rows: dict[str, PairFetch] = {}
        if routemaxx.SHAPE_DEP in shapes or routemaxx.SHAPE_BOTH in shapes:
            for hub in dep_hubs:
                dep_connector_rows[hub] = await pair_options(
                    origin, hub, payload.connector, conn_cash_cabin,
                    payload.date)
        if routemaxx.SHAPE_DEP in shapes:
            for hub in dep_hubs:
                lh_pf = await pair_options(
                    hub, destination, payload.long_haul, lh_cash_cabin,
                    payload.date)
                choices = long_haul_choices(lh_pf.options)
                if payload.long_haul.award and not any(
                        r["priced_as"] == "award" for r in lh_pf.options):
                    award_empty_note(hub, f"ex-{hub}", lh_pf.award)
                dep_pf = dep_connector_rows.get(hub)
                if not dep_pf or not dep_pf.options:
                    if dep_pf is not None and not dep_pf.all_searched:
                        note(hub, f"connector not checked {origin} → {hub}"
                                  f" — {dep_pf.cause()}")
                    else:
                        note(hub, f"no connector found {origin} → {hub}")
                    continue
                lh_cash = best_cash(lh_pf.options)
                conn_cash = best_cash(dep_pf.options)
                for lh_option in choices:
                    connector = routemaxx.pick_connector(
                        dep_pf.options, lh_option, conn, hub,
                        side="before")
                    if connector is None:
                        note(hub, f"no connector makes the {hub} junction")
                        continue
                    journey = routemaxx.assemble_journey2(
                        conn, origin=origin, destination=destination,
                        date=payload.date, shape=routemaxx.SHAPE_DEP,
                        dep_hub=hub, arr_hub=None,
                        leg_options=[connector, lh_option],
                        comparable_cash=[conn_cash, lh_cash],
                        all_cash_baseline=all_cash_baseline,
                        baseline_cabin=lh_cash_cabin)
                    if journey is not None:
                        journeys.append(journey)

        # ---- arrival-hub shape: O →(LH) A →(conn) X ------------------------
        # ★ The onward hop happens on the day the long-haul LANDS (usually
        # +1 on transatlantic) — connectors are searched per arrival date,
        # cached per (pair, date) so identical dates cost one call.
        if routemaxx.SHAPE_ARR in shapes:
            for hub in arr_hubs:
                lh_pf = await pair_options(
                    origin, hub, payload.long_haul, lh_cash_cabin,
                    payload.date)
                choices = long_haul_choices(lh_pf.options)
                if payload.long_haul.award and not any(
                        r["priced_as"] == "award" for r in lh_pf.options):
                    award_empty_note(hub, f"into {hub}", lh_pf.award)
                if not choices:
                    if not lh_pf.all_searched:
                        note(hub, f"long-haul not checked {origin} → {hub}"
                                  f" — {lh_pf.cause()}")
                    else:
                        note(hub, f"nothing priced {origin} → {hub}")
                    continue
                lh_cash = best_cash(lh_pf.options)
                for lh_option in choices:
                    hop_pf = await pair_options(
                        hub, destination, payload.connector, conn_cash_cabin,
                        arrival_date(lh_option))
                    if not hop_pf.options:
                        if not hop_pf.all_searched:
                            note(hub, f"connector not checked {hub} →"
                                      f" {destination} — {hop_pf.cause()}")
                        else:
                            note(hub, f"no connector found {hub} → {destination}")
                        continue
                    connector = routemaxx.pick_connector(
                        hop_pf.options, lh_option, conn, hub, side="after")
                    if connector is None:
                        note(hub, f"no onward hop makes the {hub} junction")
                        continue
                    journey = routemaxx.assemble_journey2(
                        conn, origin=origin, destination=destination,
                        date=payload.date, shape=routemaxx.SHAPE_ARR,
                        dep_hub=None, arr_hub=hub,
                        leg_options=[lh_option, connector],
                        comparable_cash=[lh_cash, best_cash(hop_pf.options)],
                        all_cash_baseline=all_cash_baseline,
                        baseline_cabin=lh_cash_cabin)
                    if journey is not None:
                        journeys.append(journey)

        # ---- both-ends shape: O →(conn) D →(LH) A →(conn) X ----------------
        pair_report = {"pairs": [], "total": 0, "considered": 0,
                       "skipped": 0, "cap": payload.both_ends_cap,
                       "complete": True}
        if routemaxx.SHAPE_BOTH in shapes:
            pair_report = routemaxx.both_ends_pairs(
                dep_hubs, arr_hubs, cap=payload.both_ends_cap)
            for dep_hub, arr_hub in pair_report["pairs"]:
                lh_pf = await pair_options(
                    dep_hub, arr_hub, payload.long_haul, lh_cash_cabin,
                    payload.date)
                choices = long_haul_choices(lh_pf.options)
                if not choices:
                    if not lh_pf.all_searched:
                        note(f"{dep_hub}+{arr_hub}",
                             f"long-haul not checked {dep_hub} → {arr_hub}"
                             f" — {lh_pf.cause()}")
                    else:
                        note(f"{dep_hub}+{arr_hub}",
                             f"nothing priced {dep_hub} → {arr_hub}")
                    continue
                # O→D reuses the dep-shape connector fetch (cache hit, never
                # re-queried); A→X is fetched on each long-haul's ARRIVAL day
                before_pf = await pair_options(
                    origin, dep_hub, payload.connector, conn_cash_cabin,
                    payload.date)
                if not before_pf.options:
                    note(f"{dep_hub}+{arr_hub}",
                         "missing a connector side" if before_pf.all_searched
                         else f"connector side not checked — {before_pf.cause()}")
                    continue
                lh_cash = best_cash(lh_pf.options)
                for lh_option in choices:
                    after_pf = await pair_options(
                        arr_hub, destination, payload.connector,
                        conn_cash_cabin, arrival_date(lh_option))
                    if not after_pf.options:
                        note(f"{dep_hub}+{arr_hub}",
                             "missing a connector side" if after_pf.all_searched
                             else f"connector side not checked — {after_pf.cause()}")
                        continue
                    before = routemaxx.pick_connector(
                        before_pf.options, lh_option, conn, dep_hub, side="before")
                    after = routemaxx.pick_connector(
                        after_pf.options, lh_option, conn, arr_hub, side="after")
                    if before is None or after is None:
                        note(f"{dep_hub}+{arr_hub}",
                             f"junction failed at {dep_hub if before is None else arr_hub}")
                        continue
                    journey = routemaxx.assemble_journey2(
                        conn, origin=origin, destination=destination,
                        date=payload.date, shape=routemaxx.SHAPE_BOTH,
                        dep_hub=dep_hub, arr_hub=arr_hub,
                        leg_options=[before, lh_option, after],
                        comparable_cash=[best_cash(before_pf.options), lh_cash,
                                         best_cash(after_pf.options)],
                        all_cash_baseline=all_cash_baseline,
                        baseline_cabin=lh_cash_cabin)
                    if journey is not None:
                        journeys.append(journey)

        # ---- stop-budget cap: excluded WITH a reported count ---------------
        excluded = [j for j in journeys
                    if j["totals"]["total_stops"] > budget]
        journeys = [j for j in journeys
                    if j["totals"]["total_stops"] <= budget]

        # de-dup (a direct award can surface once; identical ids collapse)
        seen: set[str] = set()
        unique: list[dict] = []
        for journey in journeys:
            if journey["id"] in seen:
                continue
            seen.add(journey["id"])
            unique.append(journey)
        journeys = unique

        for journey in journeys:
            for leg in journey["legs"]:
                if leg["priced_as"] == "award":
                    leg["cost"]["wallet"] = _wallet_transfer_partners(
                        conn, leg["cost"].get("program"), leg["cost"].get("miles"))
                    leg["cost"]["program_name"] = _program_name(
                        SOURCE_TO_WALLET.get(leg["cost"].get("program", ""), "")
                        or leg["cost"].get("program", ""))
                    leg["cost"]["release_note"] = routemaxx.release_note(
                        leg["cost"].get("program", ""))

        ranked = routemaxx.rank(journeys, "out_of_pocket")

        fired_summary = {
            "cash_calls": fired["cash"],
            "award_calls": fired["award"],
            "total_calls": fired["cash"] + fired["award"],
            "cash_cache_hits": fired["cash_cache_hits"],
            "award_cache_hits": fired["award_cache_hits"],
            "results_reused": reused["count"],
            "seats_network_calls": seats.network_calls - seats_net_before,
            "serp_network_calls": serp.network_calls - serp_net_before,
            "errors": fired["errors"],
            "skipped": fired["skipped"],
        }
        try:
            quota = seats.quota_state()
        except Exception:
            quota = {}
        # v1.6: the award axis's own outcome, aggregated. "searched" only
        # when EVERY award fetch completed — the sole state in which an
        # all-cash result set means the market really had no award side.
        statuses = {f.status for f in award_fetches}
        if not award_fetches:
            overall = "not_requested"
        elif statuses <= {"searched"}:
            overall = "searched"
        elif "searched" in statuses or "partial" in statuses:
            overall = "partial"
        elif statuses <= {"failed"}:
            overall = "failed"
        else:
            overall = "skipped"
        award_status = {
            "overall": overall,
            "counts": {s: sum(1 for f in award_fetches if f.status == s)
                       for s in sorted(statuses)},
            "reason": next((f.reason for f in award_fetches if f.reason), None),
        }
        response = {
            "origin": origin, "destination": destination, "date": payload.date,
            "origin_airport": refdata.resolve_airport(conn, origin_airport),
            "destination_airport": refdata.resolve_airport(
                conn, _primary_airport(destination)),
            "journeys": ranked,
            "rank_mode": "out_of_pocket",
            "shapes_permitted": shapes,
            "max_total_stops": budget,
            "excluded_over_cap": len(excluded),
            "both_ends": {k: v for k, v in pair_report.items() if k != "pairs"},
            "hub_notes": hub_notes,
            "award_status": award_status,
            "award_preflight": {
                "planned": planned_award,
                "remaining": probe_state["remaining"],
                "refused": probe_state["refused"],
                "reason": probe_state["reason"],
            },
            "fired": fired_summary,
            "fx": {"last_updated": fx.last_updated()},
            "quota": quota,
            "solved_at": _now_iso(),
        }
        # History F1/D3: every COMPLETED solve persists — the payload above,
        # verbatim, integrity captured at solve time. A Refresh stores a NEW
        # row (before/after stays visible); history_id is added to the
        # response only, never to the stored payload.
        try:
            history_id = solve_history.store_solve(
                conn, request_hash=req_hash, canonical=req_canonical,
                payload=response,
                source="refresh" if payload.force_refresh else "fresh")
            response["history_id"] = history_id
        except Exception as exc:
            log.warning("solve history store failed (non-fatal): %s", exc)
        return response
    finally:
        conn.close()


# ------------------------------------------------------------ solve history


@router.get("/history")
def history_index(limit: int = 200):
    """The History tab's date-grouped index (F5). Rows carry the solve-time
    integrity badge (`award_status`) and spend — reading this costs zero
    provider calls."""
    conn = _conn()
    try:
        return {"solves": solve_history.list_history(conn, limit=limit)}
    finally:
        conn.close()


@router.get("/history/{item_id}")
def history_detail(item_id: int):
    """One stored solve, payload verbatim (F6/F7): the client renders
    `result` through the SAME list/detail components as a live solve. The
    integrity fields inside it were captured at solve time — never derived
    here."""
    conn = _conn()
    try:
        item = solve_history.get_solve(conn, item_id)
    finally:
        conn.close()
    if item is None:
        raise HTTPException(404, f"no stored solve {item_id}")
    return item
