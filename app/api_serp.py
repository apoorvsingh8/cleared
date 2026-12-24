"""Search / Discover / Watching API: SerpApi cash + deals, local upgrade axis,
watches with pins, and the nightly re-price job with once-per-crossing alerts.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app import config, db, multicity, refdata
from app.integrations.awards import (
    QuotaBackoff,
    award_order_sql,
    award_pricing,
    cents_per_point,
    cpp_tone,
    refresh_search,
    set_cash_fare,
)
from app.integrations.seatsaero import SeatsAeroDisabled
from app.integrations.serpapi import (
    SerpApiClient,
    SerpApiDisabled,
    normalise_deals,
    normalise_flights,
    store_cash_observation,
    store_deal_observations,
)

log = logging.getLogger("cleared.serp")
router = APIRouter(prefix="/api", tags=["serp"])

_client: SerpApiClient | None = None
_watch_task: asyncio.Task[None] | None = None
_watch_stop: asyncio.Event | None = None


def _db_path() -> Path:
    from app import main
    if main.DB_PATH is None:
        raise RuntimeError("application database is not initialised")
    return Path(main.DB_PATH)


def get_conn():
    return db.pooled_connection(_db_path())


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def configure_serp(db_path: str | Path, settings: dict[str, Any] | None = None,
                   **kwargs: Any) -> SerpApiClient:
    global _client
    _client = SerpApiClient.from_settings(
        db_path, settings or config.load_settings(), **kwargs)
    return _client


def get_serp_client() -> SerpApiClient:
    global _client
    if _client is None:
        _client = configure_serp(_db_path())
    return _client


async def close_serp() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def _configured_sources() -> list[str]:
    """§3: default every award search to ALL programs; settings may narrow."""
    from app.integrations.awards import ALL_PROGRAMS
    values = list(config.load_settings().get("seatsaero", {}).get("sources", []))
    return values or list(ALL_PROGRAMS)


def _cpp_threshold() -> float:
    return float(config.load_settings().get("valuation", {}).get("default_cpp", 1.5))


def _home_airport() -> str:
    s = config.load_settings()
    return str(s.get("serpapi", {}).get("home_airport")
               or s.get("seatsaero", {}).get("home_airport", "SFO")).upper()


# ------------------------------------------------------------- autocomplete

@router.get("/airports/suggest")
def airport_suggest(q: str = Query(min_length=1)):
    """Airport picker — the ONE shared resolver (app.airport_lookup) used by
    Search and RouteMaxx alike. Ranked by query match (exact IATA > prefix >
    city/name starts-with > contains > metro), never by distance; the
    distance shown is from the home airport, or omitted."""
    from app import airport_lookup
    if len(q.strip()) < 2:
        return {"suggestions": [], "anchor": None, "offline": False}
    home = _home_airport()
    conn = get_conn()
    try:
        rows = airport_lookup.suggest(conn, q, home=home)
    finally:
        conn.close()
    return {"suggestions": rows, "anchor": home, "offline": False}


# ----------------------------------------------------------- multi-city codes

@router.get("/multicity-codes")
def multicity_codes():
    """The Seats.aero code→airports table. Award passes a code through in one
    call; cash expands it client-side and warns with the exact call count."""
    return {"codes": multicity.codes()}


# ------------------------------------------------------------------- status

@router.get("/serp/status")
def serp_status():
    import os
    client = get_serp_client()
    return {"enabled": client.enabled,
            # Masked last-4 only; the key itself never appears in any
            # response body or log line.
            "key_last4": client.api_key[-4:] if client.enabled else None,
            "key_source": ("env" if os.environ.get("CLEARED_SERPAPI_KEY", "").strip()
                           else "settings" if client.enabled else None),
            "message": ("Cash search ready." if client.enabled else
                        "Cash search not configured. Set [serpapi] api_key in "
                        "Settings or CLEARED_SERPAPI_KEY.")}


class SerpKeyIn(BaseModel):
    api_key: str = ""


@router.put("/serp/key")
async def update_serp_key(payload: SerpKeyIn):
    import os
    if os.environ.get("CLEARED_SERPAPI_KEY"):
        return {**serp_status(), "message": "CLEARED_SERPAPI_KEY overrides the saved key."}
    config.save_setting("serpapi", "api_key", payload.api_key.strip())
    await close_serp()
    configure_serp(_db_path())
    return serp_status()


# ------------------------------------------------------------- cash search

class CashSearchIn(BaseModel):
    # 3 chars for airports; up to 8 admits multi-city codes (EUR, INDIA, …),
    # which SerpApi cannot expand — we fan out one call per airport pair.
    origin: str = Field(min_length=3, max_length=8)
    destination: str = Field(min_length=3, max_length=8)
    date: str
    cabin: str = "business"
    sort_by: str | None = None      # price | departure | arrival | duration
    # The "Exclude basic economy" filter. Google only brands fares in the
    # exclude_basic request param (US-domestic economy); results carry no
    # fare-brand field, so this is the ONLY working exclusion mechanism.
    exclude_basic: bool = False


def _is_us_domestic(conn, origin: str, destination: str) -> bool:
    """exclude_basic is only legal for gl=us + economy (§1); both endpoints
    must be US airports before the parameter may be sent."""
    countries = {row[0] for row in conn.execute(
        "SELECT country FROM ref_airports WHERE iata IN (?,?)",
        (origin.upper(), destination.upper()))}
    return countries == {"United States"}


def _should_exclude_basic(conn, payload: "CashSearchIn", origin: str,
                          destination: str) -> bool:
    """Honour the user's toggle; the legality gate (gl=us + economy) stays.
    Off (default) = basic fares INCLUDED, matching what the filter bar
    shows."""
    return (payload.exclude_basic and payload.cabin == "economy"
            and _is_us_domestic(conn, origin, destination))


def cash_call_cost(origin: str, destination: str) -> dict[str, Any]:
    """§5: the exact SerpApi call count a cash search will fire, exposed
    BEFORE firing so the UI can warn ("EUR = 24 airports · 24 cash calls")."""
    origins = multicity.expand(origin)
    dests = multicity.expand(destination)
    return {"origins": origins, "destinations": dests,
            "calls": len(origins) * len(dests),
            "is_multicity": multicity.is_code(origin) or multicity.is_code(destination)}


@router.post("/cash/search")
async def cash_search(payload: CashSearchIn):
    """The Search page's cash workstream. deep_search AND show_hidden forced;
    BOTH best_flights and other_flights parsed; EVERY flight stored, in
    DOLLARS exactly as returned. A multi-city code fans out one call per
    airport pair (count exposed via /api/search/cost before firing)."""
    client = get_serp_client()
    cost = cash_call_cost(payload.origin, payload.destination)
    # An impossible route must fail locally — never spend a provider call to
    # learn that A→A has no flights (it previously surfaced as a 502).
    if [a.upper() for a in cost["origins"]] == [a.upper() for a in cost["destinations"]] \
            and len(cost["origins"]) == 1:
        raise HTTPException(422, "origin and destination are the same airport")
    conn = get_conn()
    try:
        all_rows: list[dict[str, Any]] = []
        insights = None
        observation_id = None
        rows_written = 0
        calls_made = 0
        cache_hits = 0
        errors: list[str] = []
        for one_origin in cost["origins"]:
            for one_dest in cost["destinations"]:
                if one_origin.upper() == one_dest.upper():
                    # overlapping multi-city expansions produce A→A pairs;
                    # skip them without spending a call, and say so
                    errors.append(f"{one_origin}-{one_dest}: same airport, skipped")
                    continue
                exclude_basic = _should_exclude_basic(
                    conn, payload, one_origin, one_dest)
                try:
                    raw, cache_hit = await client.flights(
                        departure_id=one_origin, arrival_id=one_dest,
                        outbound_date=payload.date, cabin=payload.cabin,
                        sort_by=payload.sort_by, exclude_basic=exclude_basic)
                except SerpApiDisabled as exc:
                    return {"enabled": False, "dormant": True, "message": str(exc),
                            "rows": [], "price_insights": None}
                except httpx.HTTPStatusError as exc:
                    if cost["calls"] == 1:
                        raise HTTPException(502, f"SerpApi error: {exc}") from exc
                    errors.append(f"{one_origin}-{one_dest}: {exc}")
                    continue
                calls_made += 1
                cache_hits += int(cache_hit)
                normalised = normalise_flights(raw)
                # An observation records a FETCH. A cache hit re-serves data
                # already observed and stored — writing it again would stamp
                # fetched_at with a time nothing was fetched and duplicate
                # whole batches into price history.
                if not cache_hit:
                    stored = store_cash_observation(
                        conn, origin=one_origin, destination=one_dest,
                        departure_date=payload.date, cabin=payload.cabin,
                        normalised=normalised)
                    rows_written += stored["rows_written"]
                    if observation_id is None:
                        observation_id = stored["observation_id"]
                all_rows.extend(normalised.get("rows", []))
                pair_insights = normalised.get("price_insights")
                if pair_insights and (insights is None or
                                      (pair_insights.get("lowest_price") or 1e12)
                                      < (insights.get("lowest_price") or 1e12)):
                    insights = pair_insights
                # Per-flight cabin-matched cash references: award mode never
                # fires a cash search, so each cash search banks per-flight
                # fares for the award section to read back later. (Real
                # fetches only — a cache hit banked these the first time.)
                if not cache_hit:
                    for row in normalised.get("rows", []):
                        numbers = row.get("flight_numbers") or []
                        if (row.get("price_usd") is not None and len(numbers) == 1
                                and row.get("stops") == 0):
                            set_cash_fare(conn, numbers[0].replace(" ", ""),
                                          payload.date, payload.cabin, row["price_usd"])
    finally:
        conn.close()
    all_rows.sort(key=lambda r: (r.get("price_usd") is None,
                                 r.get("price_usd") or 0))
    return {"enabled": True, "dormant": False,
            "cache_hit": calls_made > 0 and cache_hits == calls_made,
            "observation_id": observation_id,
            "rows": all_rows, "price_insights": insights,
            "rows_written": rows_written, "calls_made": calls_made,
            "is_multicity": cost["is_multicity"],
            "expanded": {"origin": cost["origins"],
                         "destination": cost["destinations"]},
            **({"errors": errors} if errors else {})}


# ------------------------------------------------------------ upgrade axis

@router.get("/upgrade/route")
def upgrade_route(origin: str, dest: str, date_: str = Query(alias="date")):
    """The Search page's upgrade workstream — entirely local, zero quota.

    Returns PZ/PN seats per UA flight on the route-date from the read model,
    the live PlusPoints balance, and the rule-table cost range per target.
    """
    conn = get_conn()
    try:
        from app import queries_v2
        rows = [dict(r) for r in conn.execute(
            "SELECT departure_date, flight_number, origin, destination, aircraft,"
            " c_pz, c_pn, last_seen_at, last_seen_raw FROM flight_current"
            " WHERE departure_date=? AND origin=? AND destination=?"
            " ORDER BY flight_number",
            (date_, origin.upper(), dest.upper()))]
        balance = queries_v2.pluspoints_balance(conn)
    finally:
        conn.close()
    costs: dict[str, dict[str, int]] = {}
    for cabin_cfg in refdata.REVENUE_CLASSES.values():
        if not isinstance(cabin_cfg, dict):
            continue
        for rule in cabin_cfg.get("upgrade_rules", []) or []:
            target = rule.get("target_class")
            pp = rule.get("pluspoints")
            if not target or pp is None:
                continue
            entry = costs.setdefault(target, {"min": pp, "max": pp})
            entry["min"] = min(entry["min"], pp)
            entry["max"] = max(entry["max"], pp)
    return {"flights": rows, "pluspoints_balance": balance, "costs": costs}


# ---------------------------------------------------------- search cost line

@router.get("/search/cost")
def search_cost(origin: str, dest: str):
    """Pre-search quota line: N cash (multi-city fan-out) · 1 award (codes
    expand server-side at Seats.aero) · 0 upgrade. The API cost is knowable
    BEFORE firing — this is the UI's spend line and multi-city warning."""
    conn = get_conn()
    try:
        from app.integrations.awards import coverage_status
        sources = _configured_sources()
        coverage = {s: coverage_status(conn, s, origin, dest) for s in sources}
    finally:
        conn.close()
    covered = [s for s, c in coverage.items() if c["state"] != "not_tracked"]
    cash = cash_call_cost(origin, dest)
    return {"cash_calls": cash["calls"] if get_serp_client().enabled else 0,
            "cash_expanded": {"origin": cash["origins"],
                              "destination": cash["destinations"]},
            "is_multicity": cash["is_multicity"],
            "award_calls": 1 if covered else 0,     # one multi-source search call
            "award_sources": covered,
            "not_tracked": [s for s in sources if s not in covered],
            "upgrade_calls": 0}


@router.get("/multicity/expand")
def multicity_expand(code: str):
    """expand_multicity(code) → airports[], for the cash fan-out warning."""
    airports = multicity.expand(code)
    return {"code": code.upper(), "is_code": multicity.is_code(code),
            "airports": airports, "count": len(airports)}


# ---------------------------------------------------------------- discover

def _award_badge(conn, origins: list[str], destination: str, cabin: str,
                 cash_usd: float | None, threshold: float) -> dict[str, Any]:
    """Award availability for a Discover row, from LOCAL data only.

    Three distinct states — available / no_space / not_in_coverage — with
    freshness. `not_in_coverage` means the route is not tracked and must never
    render as "no space" (§S.1 rule 16).
    """
    marks = ",".join("?" for _ in origins)
    today = date.today().isoformat()
    best = conn.execute(
        f"SELECT a.*, s.ingested_at FROM latest_awards a"
        f" JOIN snapshots s ON s.id=a.snapshot_id"
        f" WHERE a.origin IN ({marks}) AND a.destination=? AND a.cabin=?"
        f" AND a.departure_date>=? AND a.raw_available=1"
        f" AND a.mileage_cost IS NOT NULL"
        f" ORDER BY {award_order_sql('a')} LIMIT 1",
        (*origins, destination.upper(), cabin, today)).fetchone()
    if best:
        taxes_known = bool(best["taxes_known"])
        cpp = cents_per_point(cash_usd, best["total_taxes"],
                              best["mileage_cost"], taxes_known)
        return {"state": "available", "source": best["source"],
                "mileage_cost": best["mileage_cost"],
                "total_taxes": best["total_taxes"], "taxes_known": taxes_known,
                "departure_date": best["departure_date"],
                "award_origin": best["origin"],
                "seen_at": best["ingested_at"],
                "cpp": cpp, "cpp_tone": cpp_tone(cpp),
                "verdict": ("award" if cpp is not None and cpp > threshold
                            else "cash" if cpp is not None else "unknown")}
    seen = conn.execute(
        f"SELECT s.ingested_at FROM latest_awards a"
        f" JOIN snapshots s ON s.id=a.snapshot_id"
        f" WHERE a.origin IN ({marks}) AND a.destination=? AND a.cabin=?"
        f" ORDER BY s.ingested_at DESC LIMIT 1",
        (*origins, destination.upper(), cabin)).fetchone()
    covered = conn.execute(
        f"SELECT 1 FROM program_routes WHERE origin IN ({marks})"
        f" AND destination=? LIMIT 1",
        (*origins, destination.upper())).fetchone()
    if covered or seen:
        return {"state": "no_space", "seen_at": seen["ingested_at"] if seen else None,
                "verdict": "cash"}
    return {"state": "not_in_coverage", "seen_at": None, "verdict": "unknown"}


@router.get("/discover")
async def discover(origin: str = "", trip_type: int = Query(2, alias="type"),
                   outbound_date: str | None = None,
                   return_date: str | None = None,
                   include_airlines: str | None = None,
                   cabin: str = "J"):
    """Origin in → ranked cheap destinations with LOCAL award badges.

    One Deals call per origin. No live award call is made per destination —
    the award column reads award_observations/program_routes only.
    """
    origins = [o.strip().upper() for o in (origin or _home_airport()).split(",")
               if o.strip()]
    if not origins:
        raise HTTPException(400, "origin is required")
    client = get_serp_client()
    threshold = _cpp_threshold()
    all_deals: list[dict[str, Any]] = []
    dormant = False
    message = None
    for one in origins:
        try:
            payload, _hit = await client.deals(
                departure_id=one, trip_type=trip_type,
                outbound_date=outbound_date, return_date=return_date,
                include_airlines=include_airlines)
        except SerpApiDisabled as exc:
            dormant = True
            message = str(exc)
            break
        except httpx.HTTPStatusError as exc:
            raise HTTPException(502, f"SerpApi error: {exc}") from exc
        deals = normalise_deals(payload)
        conn = get_conn()
        try:
            store_deal_observations(conn, one, deals)
        finally:
            conn.close()
        for deal in deals:
            all_deals.append({**deal, "origin": one})
    if dormant:
        return {"dormant": True, "message": message, "rows": [],
                "origins": origins}
    conn = get_conn()
    try:
        rows = []
        for deal in all_deals:
            badge = _award_badge(conn, origins, deal["destination"], cabin,
                                 deal["price_usd"], threshold)
            rows.append({**deal, "award": badge})
    finally:
        conn.close()
    rows.sort(key=lambda r: (-(r["discount_pct"] or 0), r["price_usd"]))
    return {"dormant": False, "origins": origins, "rows": rows,
            "cpp_threshold": threshold}


@router.get("/discover/cached")
def discover_cached(limit: int = 5, max_age_days: int = 7):
    """Best already-fetched deals for the Today tile — zero SerpApi calls.

    Reads deal_observations banked by past /discover runs; empty until
    Discover has run at least once.
    """
    conn = get_conn()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT origin, destination, destination_city, price_usd, "
            "  average_price_usd, discount_pct, airline, start_date, end_date, "
            "  MAX(fetched_at) AS fetched_at "
            "FROM deal_observations "
            "WHERE fetched_at >= datetime('now', ?) "
            "GROUP BY origin, destination "
            "ORDER BY discount_pct DESC, price_usd ASC LIMIT ?",
            (f"-{int(max_age_days)} days", int(limit)))]
    finally:
        conn.close()
    return {"rows": rows}


class DrilldownIn(BaseModel):
    link: str
    origin: str
    destination: str
    cabin: str = "business"
    date: str | None = None
    end_date: str | None = None


@router.post("/discover/drilldown")
async def discover_drilldown(payload: DrilldownIn):
    """Live fare via the deal's embedded deep_search link, and a LIVE award
    search side by side, refreshing the local badge."""
    client = get_serp_client()
    cash_result: dict[str, Any]
    try:
        raw, _hit = await client.follow_link(payload.link)
        cash_result = {"enabled": True, **normalise_flights(raw)}
    except SerpApiDisabled as exc:
        cash_result = {"enabled": False, "message": str(exc), "rows": [],
                       "price_insights": None}
    except (httpx.HTTPStatusError, ValueError) as exc:
        cash_result = {"enabled": True, "error": f"live fare failed: {exc}",
                       "rows": [], "price_insights": None}

    from app.api_awards import get_awards_client
    seats_client = get_awards_client()
    award_result: dict[str, Any] = {"rows": [], "skipped": False}
    render_date = payload.date
    conn = get_conn()
    try:
        try:
            stored = await refresh_search(
                seats_client, conn, origin=payload.origin,
                destination=payload.destination, sources=_configured_sources(),
                start_date=payload.date, end_date=payload.end_date or payload.date,
                cabins=payload.cabin)
            award_result["searched_sources"] = stored.get("searched_sources", [])
            award_result["not_tracked_sources"] = stored.get("not_tracked_sources", [])
        except (SeatsAeroDisabled, QuotaBackoff) as exc:
            award_result["skipped"] = True
            award_result["message"] = str(exc)
        if not render_date:
            row = conn.execute(
                "SELECT departure_date FROM latest_awards WHERE origin=? AND"
                " destination=? AND raw_available=1 ORDER BY departure_date LIMIT 1",
                (payload.origin.upper(), payload.destination.upper())).fetchone()
            render_date = row["departure_date"] if row else None
        if render_date:
            pricing = award_pricing(conn, render_date, payload.origin,
                                    payload.destination, payload.cabin, limit=3)
            award_result["rows"] = pricing["rows"]
            award_result["date"] = render_date
    finally:
        conn.close()

    threshold = _cpp_threshold()
    best_cash = min((r["price_usd"] for r in cash_result.get("rows", [])
                     if r.get("price_usd") is not None), default=None)
    best_award = next((r for r in award_result["rows"] if r.get("taxes_known")),
                      award_result["rows"][0] if award_result["rows"] else None)
    verdict: dict[str, Any] = {"threshold": threshold, "winner": None, "cpp": None}
    if best_cash is not None and best_award:
        cpp = cents_per_point(best_cash, best_award.get("total_taxes"),
                              best_award.get("mileage_cost"),
                              bool(best_award.get("taxes_known")))
        verdict["cpp"] = cpp
        verdict["cash_usd"] = best_cash
        verdict["award_miles"] = best_award.get("mileage_cost")
        verdict["award_taxes"] = best_award.get("total_taxes")
        verdict["winner"] = ("award" if cpp is not None and cpp > threshold
                             else "cash" if cpp is not None else None)
    elif best_cash is not None:
        verdict["cash_usd"] = best_cash
        verdict["winner"] = "cash_only"
    return {"cash": cash_result, "award": award_result, "verdict": verdict}


# ------------------------------------------------------- expert raw tables

@router.get("/expert/awards")
def expert_awards(origin: str | None = None, dest: str | None = None,
                  limit: int = Query(200, ge=1, le=2000)):
    """Raw latest_awards rows for Expert mode. Read-only; taxes are already
    dollars (converted once at ingest — Seats.aero returns cents)."""
    conn = get_conn()
    try:
        where, params = [], []
        if origin:
            where.append("a.origin=?"); params.append(origin.strip().upper())
        if dest:
            where.append("a.destination=?"); params.append(dest.strip().upper())
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        rows = [dict(r) for r in conn.execute(
            "SELECT a.source, a.origin, a.destination, a.departure_date, a.cabin,"
            " a.mileage_cost, a.total_taxes, a.taxes_known, a.remaining_seats,"
            " a.direct, a.airlines, a.flight_numbers, s.ingested_at"
            " FROM latest_awards a JOIN snapshots s ON s.id=a.snapshot_id"
            + clause +
            " ORDER BY a.departure_date, a.origin, a.destination, a.mileage_cost"
            " LIMIT ?", (*params, limit))]
        total = conn.execute("SELECT COUNT(*) FROM latest_awards").fetchone()[0]
        return {"rows": rows, "total": total}
    finally:
        conn.close()


@router.get("/expert/cash")
def expert_cash(origin: str | None = None, dest: str | None = None,
                limit: int = Query(200, ge=1, le=2000)):
    """Raw cash_observations rows for Expert mode. Prices are dollars,
    verbatim as SerpApi returned them."""
    conn = get_conn()
    try:
        where, params = [], []
        if origin:
            where.append("origin=?"); params.append(origin.strip().upper())
        if dest:
            where.append("destination=?"); params.append(dest.strip().upper())
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        rows = [dict(r) for r in conn.execute(
            "SELECT origin, destination, departure_date, cabin, flight_numbers,"
            " operating_carriers, price_usd, booking_method, price_level,"
            " typical_low, typical_high, fetched_at FROM cash_observations"
            + clause + " ORDER BY fetched_at DESC LIMIT ?", (*params, limit))]
        total = conn.execute("SELECT COUNT(*) FROM cash_observations").fetchone()[0]
        return {"rows": rows, "total": total}
    finally:
        conn.close()


# ----------------------------------------------------------------- watches

class WatchIn(BaseModel):
    # A watch without a route and date can never re-price — these three are
    # the minimum saved-object contract (L1-D1); 3..8 admits multi-city codes.
    origin: str = Field(min_length=3, max_length=8)
    destination: str = Field(min_length=3, max_length=8)
    departure_date: str = Field(min_length=8)
    date_range_end: str | None = None
    cabin: str | None = "business"
    programs: str | None = None
    label: str | None = None
    cash_alert_below: float | None = None
    award_alert_below: int | None = None
    upgrade_alert_any: bool = False
    is_multicity: bool = False
    expanded_airports: str | None = None   # JSON: {"origin": [...], "destination": [...]}
    # Saved-object model (Bundle 1 §3): the exact query that created the
    # watch, the full detail payload Search rendered, and which money axes
    # this watch actively re-prices.
    original_query: dict | None = None
    detail: dict | None = None
    tracked_axes: list[str] | None = None
    # Seed the history at save time: {"cash": {...}, "award": {...},
    # "upgrade": {...}} in the same shape initial_option_checks reads.
    initial_snapshot: dict | None = None


def _watch_row(conn, watch_id: int) -> dict:
    row = conn.execute("SELECT * FROM watches WHERE id=?", (watch_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"watch {watch_id} not found")
    return dict(row)


@router.post("/watches")
def create_watch(w: WatchIn):
    from app import saved_objects
    conn = get_conn()
    try:
        stamp = now_iso()
        cur = conn.execute(
            "INSERT INTO watches (origin,destination,departure_date,date_range_end,"
            "cabin,programs,label,cash_alert_below,award_alert_below,"
            "upgrade_alert_any,is_multicity,expanded_airports,"
            "original_query,detail,tracked_axes,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ((w.origin or "").upper() or None, (w.destination or "").upper() or None,
             w.departure_date, w.date_range_end, w.cabin, w.programs, w.label,
             w.cash_alert_below, w.award_alert_below, int(w.upgrade_alert_any),
             int(w.is_multicity), w.expanded_airports,
             json.dumps(w.original_query) if w.original_query else None,
             json.dumps(w.detail) if w.detail else None,
             json.dumps(w.tracked_axes) if w.tracked_axes else None,
             stamp))
        watch_id = cur.lastrowid
        # History starts at save time, not at the first nightly job — the
        # 'watch created' snapshot is the baseline every delta reads from.
        snap = w.initial_snapshot or {}
        for axis in ("cash", "award", "upgrade"):
            if axis in snap and isinstance(snap[axis], dict):
                conn.execute(
                    "INSERT INTO watch_checks (watch_id,axis,value,detail,note,"
                    "checked_at) VALUES (?,?,?,?,?,?)",
                    (watch_id, axis, snap[axis].get("value"),
                     json.dumps(snap[axis].get("detail"))
                     if snap[axis].get("detail") is not None else None,
                     "watch created", stamp))
        conn.commit()
        return saved_objects.parse_watch_json(_watch_row(conn, watch_id))
    finally:
        conn.close()


@router.patch("/watches/{watch_id}")
def update_watch(watch_id: int, w: WatchIn):
    conn = get_conn()
    try:
        _watch_row(conn, watch_id)
        conn.execute(
            "UPDATE watches SET origin=?,destination=?,departure_date=?,"
            "date_range_end=?,cabin=?,programs=?,label=?,cash_alert_below=?,"
            "award_alert_below=?,upgrade_alert_any=?,is_multicity=?,"
            "expanded_airports=? WHERE id=?",
            ((w.origin or "").upper() or None, (w.destination or "").upper() or None,
             w.departure_date, w.date_range_end, w.cabin, w.programs, w.label,
             w.cash_alert_below, w.award_alert_below, int(w.upgrade_alert_any),
             int(w.is_multicity), w.expanded_airports,
             watch_id))
        # Saved-object fields update only when sent — a PATCH that edits
        # alerts must never flatten the stored query, detail, or axes.
        if w.original_query is not None:
            conn.execute("UPDATE watches SET original_query=? WHERE id=?",
                         (json.dumps(w.original_query), watch_id))
        if w.detail is not None:
            conn.execute("UPDATE watches SET detail=? WHERE id=?",
                         (json.dumps(w.detail), watch_id))
        if w.tracked_axes is not None:
            conn.execute("UPDATE watches SET tracked_axes=? WHERE id=?",
                         (json.dumps(w.tracked_axes), watch_id))
        conn.commit()
        from app import saved_objects
        return saved_objects.parse_watch_json(_watch_row(conn, watch_id))
    finally:
        conn.close()


@router.delete("/watches/{watch_id}")
def delete_watch(watch_id: int):
    """Removes the watch and everything under it — pins, checks, alerts.
    This is also the undo path for a save. A promoted trip option SURVIVES
    stopping the watch (PRD §4.2) — only its back-link clears."""
    conn = get_conn()
    try:
        conn.execute("UPDATE trip_options SET watch_id=NULL WHERE watch_id=?",
                     (watch_id,))
        for table in ("watch_pins", "watch_checks", "watch_alerts"):
            conn.execute(f"DELETE FROM {table} WHERE watch_id=?", (watch_id,))
        conn.execute("DELETE FROM watches WHERE id=?", (watch_id,))
        conn.commit()
        return {"deleted": watch_id}
    finally:
        conn.close()


# 2.1 D4: pin CREATION is gone — Pin and Watch were two affordances for one
# intent, and Watch (persists, re-prices, alerts) superseded it. The delete
# endpoint stays so Watching can clean up pins created before the removal.
@router.delete("/watches/pins/{pin_id}")
def delete_pin(pin_id: int):
    conn = get_conn()
    try:
        conn.execute("DELETE FROM watch_pins WHERE id=?", (pin_id,))
        conn.commit()
        return {"deleted": pin_id}
    finally:
        conn.close()


def _axis_series(conn, watch_id: int, axis: str, days: int = 7) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT value, detail, checked_at FROM watch_checks WHERE watch_id=?"
        " AND axis=? AND checked_at >= datetime('now', ?) ORDER BY checked_at",
        (watch_id, axis, f"-{days} days"))]


def _axis_summary(conn, watch_id: int, axis: str) -> dict[str, Any]:
    series = _axis_series(conn, watch_id, axis)
    latest = conn.execute(
        "SELECT value, detail, checked_at FROM watch_checks WHERE watch_id=?"
        " AND axis=? ORDER BY checked_at DESC LIMIT 1", (watch_id, axis)).fetchone()
    first = conn.execute(
        "SELECT value FROM watch_checks WHERE watch_id=? AND axis=?"
        " ORDER BY checked_at LIMIT 1", (watch_id, axis)).fetchone()
    current = latest["value"] if latest else None
    baseline = first["value"] if first else None
    delta = (current - baseline) if (current is not None and baseline is not None) else None
    detail = None
    if latest and latest["detail"]:
        try:
            detail = json.loads(latest["detail"])
        except ValueError:
            detail = None
    return {"axis": axis, "current": current, "baseline": baseline,
            "delta": delta, "checked_at": latest["checked_at"] if latest else None,
            "detail": detail,
            "sparkline": [{"value": s["value"], "at": s["checked_at"]}
                          for s in series]}


@router.get("/watching")
def watching():
    """The Watching page payload: every watch with three axes, deltas from its
    own history, pins as sub-rows, and open alerts."""
    from app import saved_objects
    conn = get_conn()
    try:
        watches = [dict(r) for r in conn.execute(
            "SELECT * FROM watches ORDER BY created_at DESC")]
        for w in watches:
            saved_objects.parse_watch_json(w)
            w["tracked"] = saved_objects.tracked_axes(w)
            w["in_planning"] = saved_objects.watch_in_planning(conn, w["id"])
            w["snapshots"] = saved_objects.watch_snapshots(conn, w["id"], limit=12)
            w["axes"] = {axis: _axis_summary(conn, w["id"], axis)
                         for axis in ("cash", "award", "upgrade")}
            w["pins"] = [dict(r) for r in conn.execute(
                "SELECT * FROM watch_pins WHERE watch_id=? ORDER BY created_at",
                (w["id"],))]
            w["open_alerts"] = [dict(r) for r in conn.execute(
                "SELECT * FROM watch_alerts WHERE watch_id=? AND cleared_at IS NULL"
                " ORDER BY fired_at DESC", (w["id"],))]
            # Most-actionable movement caps the card: alert > upgrade opening
            # > cash drop > award drop > quiet.
            cash_delta = w["axes"]["cash"]["delta"]
            award_delta = w["axes"]["award"]["delta"]
            upgrade_now = w["axes"]["upgrade"]["current"]
            if w["open_alerts"]:
                w["cap"] = "neg"
            elif upgrade_now and upgrade_now > 0:
                w["cap"] = "pz"
            elif cash_delta is not None and cash_delta < 0:
                w["cap"] = "pos"
            elif award_delta is not None and award_delta < 0:
                w["cap"] = "in"
            else:
                w["cap"] = "rule"
        return {"watches": watches}
    finally:
        conn.close()


@router.get("/watches/{watch_id}/history")
def watch_history(watch_id: int):
    """Full history for one watch: cash series, award series with cpp overlay,
    and the PZ/PN inventory strip from the local read model."""
    conn = get_conn()
    try:
        w = _watch_row(conn, watch_id)
        cash = _axis_series(conn, watch_id, "cash", days=3650)
        award = _axis_series(conn, watch_id, "award", days=3650)
        for point in award:
            detail = {}
            if point.get("detail"):
                try:
                    detail = json.loads(point["detail"])
                except ValueError:
                    detail = {}
            point["cpp"] = detail.get("cpp")
            point["source"] = detail.get("source")
        strip = []
        if w.get("origin") and w.get("destination"):
            snaps = conn.execute(
                "SELECT id, ingested_at FROM snapshots WHERE source='seatsaero_csv'"
                " ORDER BY id DESC LIMIT 14").fetchall()
            for snap in reversed(snaps):
                row = conn.execute(
                    "SELECT MAX(CASE WHEN fare_class='PZ' THEN seats END) pz,"
                    " MAX(CASE WHEN fare_class='PN' THEN seats END) pn"
                    " FROM observations WHERE snapshot_id=? AND origin=?"
                    " AND destination=?"
                    + (" AND departure_date=?" if w.get("departure_date") else ""),
                    ([snap["id"], w["origin"], w["destination"]]
                     + ([w["departure_date"]] if w.get("departure_date") else []))
                ).fetchone()
                strip.append({"snapshot_id": snap["id"],
                              "ingested_at": snap["ingested_at"],
                              "pz": row["pz"], "pn": row["pn"]})
        alerts = [dict(r) for r in conn.execute(
            "SELECT * FROM watch_alerts WHERE watch_id=? ORDER BY fired_at DESC",
            (watch_id,))]
        return {"watch": w, "cash_series": cash, "award_series": award,
                "inventory_strip": strip, "alerts": alerts}
    finally:
        conn.close()


@router.get("/alerts")
def open_alerts():
    """Fired, uncleared, un-dismissed alerts across all watches — Today band."""
    conn = get_conn()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT a.*, w.origin, w.destination, w.departure_date, w.cabin,"
            " w.label FROM watch_alerts a JOIN watches w ON w.id=a.watch_id"
            " WHERE a.cleared_at IS NULL AND IFNULL(a.acknowledged,0)=0"
            " ORDER BY a.fired_at DESC")]
        return {"alerts": rows}
    finally:
        conn.close()


@router.post("/alerts/{alert_id}/ack")
def acknowledge_alert(alert_id: int):
    conn = get_conn()
    try:
        conn.execute("UPDATE watch_alerts SET acknowledged=1 WHERE id=?", (alert_id,))
        conn.commit()
        return {"acknowledged": alert_id}
    finally:
        conn.close()


# ------------------------------------------------------- nightly re-pricing

def _evaluate_alert(conn, watch: dict, kind: str, threshold: float | None,
                    value: float | None, crossed: bool) -> None:
    """Once-per-crossing semantics: insert only when no open row exists;
    clear the open row when the value returns across the threshold."""
    if threshold is None and kind != "upgrade_open":
        return
    open_row = conn.execute(
        "SELECT id FROM watch_alerts WHERE watch_id=? AND kind=? AND"
        " cleared_at IS NULL", (watch["id"], kind)).fetchone()
    if crossed and not open_row:
        conn.execute(
            "INSERT INTO watch_alerts (watch_id,kind,threshold,value,fired_at)"
            " VALUES (?,?,?,?,?)",
            (watch["id"], kind, threshold, value, now_iso()))
    elif not crossed and open_row:
        conn.execute("UPDATE watch_alerts SET cleared_at=? WHERE id=?",
                     (now_iso(), open_row["id"]))


def _watch_airport_sets(watch: dict) -> tuple[list[str], list[str]]:
    """The airports each side of a watch resolves to.

    A multi-city watch re-runs with the exact expansion it was saved with
    (expanded_airports); a plain watch resolves to itself. Falls back to the
    live code table only if a stored expansion is missing.
    """
    origin, destination = watch.get("origin"), watch.get("destination")
    stored: dict[str, Any] = {}
    if watch.get("is_multicity") and watch.get("expanded_airports"):
        try:
            stored = json.loads(watch["expanded_airports"])
        except ValueError:
            stored = {}
    origins = stored.get("origin") or (multicity.expand(origin) if origin else [])
    dests = stored.get("destination") or (multicity.expand(destination)
                                          if destination else [])
    return ([str(a).upper() for a in origins] or ([origin] if origin else []),
            [str(a).upper() for a in dests] or ([destination] if destination else []))


async def reprice_watch(conn, watch: dict, serp: SerpApiClient,
                        seats_client, sources: list[str],
                        note: str | None = None,
                        axes: list[str] | None = None) -> dict[str, Any]:
    """Re-run a watch's tracked axes and evaluate its alerts.

    Refresh semantics (PRD §3.1): only the axes the original query tracks
    fire external calls; upgrade is local and always recorded. `axes`
    overrides the stored set for targeted runs (search-other-currency).
    Every check row written carries `note` so the history table can say why
    a snapshot exists ('nightly', 'refresh', 'cash axis added', …).
    """
    from app import saved_objects
    run_axes = axes if axes is not None else saved_objects.tracked_axes(watch)
    outcome = {"watch_id": watch["id"], "cash": None, "award": None,
               "upgrade": None, "errors": [], "axes_run": run_axes}
    origin, destination = watch.get("origin"), watch.get("destination")
    departure = watch.get("departure_date")
    cabin = watch.get("cabin") or "business"
    stamp = now_iso()
    origin_airports, dest_airports = _watch_airport_sets(watch)

    # Cash — SerpApi; dollars stored verbatim. A multi-city watch fans out
    # one call per expanded airport pair (the count the user accepted at
    # save time) and keeps the best price.
    if "cash" in run_axes and serp.enabled and origin and destination and departure:
        best = None
        best_insights: dict[str, Any] = {}
        errors = 0
        for one_origin in origin_airports:
            for one_dest in dest_airports:
                try:
                    raw, _ = await serp.flights(
                        departure_id=one_origin, arrival_id=one_dest,
                        outbound_date=departure, cabin=cabin,
                        force_refresh=True)
                    normalised = normalise_flights(raw)
                    store_cash_observation(
                        conn, origin=one_origin, destination=one_dest,
                        departure_date=departure, cabin=cabin,
                        normalised=normalised)
                    prices = [r["price_usd"] for r in normalised["rows"]
                              if r.get("price_usd") is not None]
                    low = min(prices) if prices else None
                    if low is not None and (best is None or low < best):
                        best = low
                        best_insights = normalised.get("price_insights") or {}
                except (SerpApiDisabled, httpx.HTTPError) as exc:
                    errors += 1
                    outcome["errors"].append(f"cash {one_origin}-{one_dest}: {exc}")
                    if isinstance(exc, SerpApiDisabled):
                        break
        if best is not None or errors < len(origin_airports) * len(dest_airports):
            conn.execute(
                "INSERT INTO watch_checks (watch_id,axis,value,detail,note,checked_at)"
                " VALUES (?,?,?,?,?,?)",
                (watch["id"], "cash", best,
                 json.dumps({"price_level": best_insights.get("price_level")}),
                 note, stamp))
            outcome["cash"] = best

    # Award — one live Seats.aero search, then read the local model back.
    if "award" in run_axes and origin and destination:
        # v1.6 durable-write guard: only a COMPLETED search may stamp a
        # fresh check or assert no_space; a TRANSIENT quota skip records
        # itself as a skip and re-stamps nothing. A DISABLED client keeps
        # dormant mode's documented local read-back.
        award_searched = False
        award_skip_reason: str | None = None
        try:
            watch_sources = ([s.strip() for s in (watch.get("programs") or "").split(",")
                              if s.strip()] or sources)
            await refresh_search(seats_client, conn, origin=origin,
                                 destination=destination, sources=watch_sources,
                                 start_date=departure,
                                 end_date=watch.get("date_range_end") or departure,
                                 cabins=cabin)
            award_searched = True
        except SeatsAeroDisabled as exc:
            award_searched = True   # dormant: local model is the source
            outcome["errors"].append(f"award: {exc}")
        except QuotaBackoff as exc:
            award_skip_reason = str(exc)
            outcome["errors"].append(f"award: not checked — {exc}")
        from app.integrations.awards import cabin_code
        code = cabin_code(cabin) or "J"
        # Read back over the expanded airports: Seats.aero stores real
        # airport pairs even when the search was made with a code.
        o_marks = ",".join("?" for _ in origin_airports)
        d_marks = ",".join("?" for _ in dest_airports)
        params: list[Any] = [*origin_airports, *dest_airports, code]
        date_clause = ""
        if departure:
            date_clause = " AND departure_date>=? AND departure_date<=?"
            params += [departure, watch.get("date_range_end") or departure]
        # §2 tiebreak applies here too: equal miles must resolve on fees, or
        # the nightly check flags the wrong program as "best".
        best_award = conn.execute(
            "SELECT mileage_cost, total_taxes, taxes_known, source, departure_date"
            f" FROM latest_awards WHERE origin IN ({o_marks})"
            f" AND destination IN ({d_marks}) AND cabin=?"
            " AND raw_available=1 AND mileage_cost IS NOT NULL" + date_clause +
            f" ORDER BY {award_order_sql()} LIMIT 1", params).fetchone()
        cash_now = outcome["cash"]
        if cash_now is None:
            latest_cash = conn.execute(
                "SELECT value FROM watch_checks WHERE watch_id=? AND axis='cash'"
                " ORDER BY checked_at DESC LIMIT 1", (watch["id"],)).fetchone()
            cash_now = latest_cash["value"] if latest_cash else None
        if not award_searched:
            conn.execute(
                "INSERT INTO watch_checks (watch_id,axis,value,detail,note,checked_at)"
                " VALUES (?,?,NULL,?,?,?)",
                (watch["id"], "award",
                 json.dumps({"skipped": True, "skip_reason": award_skip_reason}),
                 note, stamp))
        elif best_award:
            cpp = cents_per_point(cash_now, best_award["total_taxes"],
                                  best_award["mileage_cost"],
                                  bool(best_award["taxes_known"]))
            conn.execute(
                "INSERT INTO watch_checks (watch_id,axis,value,detail,note,checked_at)"
                " VALUES (?,?,?,?,?,?)",
                (watch["id"], "award", best_award["mileage_cost"],
                 json.dumps({"source": best_award["source"],
                             "taxes": best_award["total_taxes"],
                             "taxes_known": bool(best_award["taxes_known"]),
                             "cpp": cpp}), note, stamp))
            outcome["award"] = best_award["mileage_cost"]
        else:
            conn.execute(
                "INSERT INTO watch_checks (watch_id,axis,value,detail,note,checked_at)"
                " VALUES (?,?,NULL,?,?,?)",
                (watch["id"], "award", json.dumps({"no_space": True}), note, stamp))

    # Upgrade — local read model, zero quota.
    if origin and destination:
        o_marks = ",".join("?" for _ in origin_airports)
        d_marks = ",".join("?" for _ in dest_airports)
        params = [*origin_airports, *dest_airports]
        clause = ""
        if departure:
            clause = " AND departure_date>=? AND departure_date<=?"
            params += [departure, watch.get("date_range_end") or departure]
        # MAX without COALESCE: SQL MAX ignores NULLs, so a route whose PZ/PN
        # was never observed stays NULL — never-observed must not become an
        # observed zero.
        row = conn.execute(
            "SELECT MAX(c_pz) pz, MAX(c_pn) pn"
            f" FROM flight_current WHERE origin IN ({o_marks})"
            f" AND destination IN ({d_marks})" + clause,
            params).fetchone()
        observed = row is not None and (row["pz"] is not None or row["pn"] is not None)
        seats = max(row["pz"] or 0, row["pn"] or 0) if observed else None
        conn.execute(
            "INSERT INTO watch_checks (watch_id,axis,value,detail,note,checked_at)"
            " VALUES (?,?,?,?,?,?)",
            (watch["id"], "upgrade", seats,
             json.dumps({"pz": row["pz"] if row else None,
                         "pn": row["pn"] if row else None}), note, stamp))
        outcome["upgrade"] = seats

    # Alerts — one firing per crossing, idempotent across runs.
    _evaluate_alert(conn, watch, "cash_below", watch.get("cash_alert_below"),
                    outcome["cash"],
                    outcome["cash"] is not None
                    and watch.get("cash_alert_below") is not None
                    and outcome["cash"] < watch["cash_alert_below"])
    _evaluate_alert(conn, watch, "award_below", watch.get("award_alert_below"),
                    outcome["award"],
                    outcome["award"] is not None
                    and watch.get("award_alert_below") is not None
                    and outcome["award"] < watch["award_alert_below"])
    if watch.get("upgrade_alert_any"):
        _evaluate_alert(conn, watch, "upgrade_open", None, outcome["upgrade"],
                        bool(outcome["upgrade"]))
    # If this run fired an alert, the snapshot says so — the history table
    # reads the note, it never re-derives crossings.
    fired = conn.execute(
        "SELECT COUNT(*) FROM watch_alerts WHERE watch_id=? AND fired_at=?",
        (watch["id"], stamp)).fetchone()[0]
    if fired:
        conn.execute(
            "UPDATE watch_checks SET note=COALESCE(note||' · ','')||'alert fired'"
            " WHERE watch_id=? AND checked_at=?", (watch["id"], stamp))
        outcome["alert_fired"] = True
    conn.execute("UPDATE watches SET last_checked=? WHERE id=?",
                 (stamp, watch["id"]))
    conn.commit()
    return outcome


@router.post("/watches/run")
async def run_watch_reprice():
    """The nightly job body, also runnable on demand.

    Coverage over quota (2.1 A3): the job runs FULL scope until the daily
    Seats.aero allowance is genuinely nearly exhausted. Alerting watches
    are still ordered first, so if exhaustion does hit mid-run they were
    re-priced before anything else; only then are the rest DEFERRED to
    the next run. One watch failing never kills the job — this path never
    hard-fails (the API rejects calls at the limit; we degrade, not crash).
    """
    from app.api_awards import get_awards_client
    serp = get_serp_client()
    seats_client = get_awards_client()
    sources = _configured_sources()
    # Near-exhaustion boundary, not an early economy measure (was 150 —
    # that deferred work while 15% of the day's allowance remained).
    degrade_below = int(config.load_settings().get("seatsaero", {})
                        .get("degrade_below_remaining", 25))
    conn = get_conn()
    try:
        watches = [dict(r) for r in conn.execute(
            "SELECT * FROM watches ORDER BY"
            " (cash_alert_below IS NOT NULL OR award_alert_below IS NOT NULL"
            "  OR upgrade_alert_any=1) DESC,"
            " COALESCE(last_checked,'') ASC")]
        outcomes = []
        deferred: list[int] = []
        failures: list[str] = []
        for watch in watches:
            alerting = (watch.get("cash_alert_below") is not None
                        or watch.get("award_alert_below") is not None
                        or watch.get("upgrade_alert_any"))
            quota = seats_client.quota_status()
            if quota["remaining"] < degrade_below and not alerting:
                deferred.append(watch["id"])
                continue
            try:
                outcomes.append(await reprice_watch(conn, watch, serp,
                                                    seats_client, sources,
                                                    note="nightly"))
            except Exception as exc:   # noqa: BLE001 — never hard-fail the job
                failures.append(f"watch {watch['id']}: {exc}")
                log.exception("nightly re-price failed for watch %s", watch["id"])
        return {"repriced": len(outcomes), "outcomes": outcomes,
                "deferred": deferred, "failures": failures,
                "quota": seats_client.quota_status(),
                "degraded": bool(deferred),
                "degrade_below_remaining": degrade_below}
    finally:
        conn.close()


async def watch_scheduler(db_path: str | Path, stop: asyncio.Event,
                          poll_seconds: float = 3600) -> None:
    """Hourly poll; runs the re-price once per UTC day, tracked durably in
    award_job_runs like every other scheduled job."""
    from app.integrations.awards import _job_is_due, _job_start, _job_finish, JobResult

    while not stop.is_set():
        conn = db.pooled_connection(db_path)
        try:
            if _job_is_due(conn, "watch_reprice", "daily",
                           datetime.now(timezone.utc)):
                job_id = _job_start(conn, "watch_reprice")
                try:
                    result = await run_watch_reprice()
                    _job_finish(conn, job_id, JobResult(
                        "succeeded", 0, result["repriced"], None,
                        json.dumps({"repriced": result["repriced"]})))
                except Exception as exc:
                    _job_finish(conn, job_id,
                                JobResult("failed", 0, 0, None, str(exc)))
                    log.exception("watch re-price failed: %s", exc)
        except Exception as exc:
            log.exception("watch scheduler tick failed: %s", exc)
        finally:
            conn.close()
        try:
            await asyncio.wait_for(stop.wait(), timeout=max(300.0, poll_seconds))
        except asyncio.TimeoutError:
            pass


def start_watch_scheduler(db_path: str | Path,
                          poll_seconds: float = 3600) -> asyncio.Task[None]:
    global _watch_task, _watch_stop
    if _watch_task is not None and not _watch_task.done():
        return _watch_task
    _watch_stop = asyncio.Event()
    _watch_task = asyncio.create_task(
        watch_scheduler(db_path, _watch_stop, poll_seconds),
        name="cleared-watch-scheduler")
    return _watch_task


async def stop_watch_scheduler() -> None:
    global _watch_task, _watch_stop
    if _watch_stop is not None:
        _watch_stop.set()
    if _watch_task is not None:
        await _watch_task
    _watch_task = None
    _watch_stop = None
