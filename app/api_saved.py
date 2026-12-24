"""Saved-object actions (Bundle 1 §3): the endpoints that make watches and
trip options LIVE objects instead of dead captures.

Every saved object supports the same four actions — Refresh (re-run its
original_query and append a Snapshot), Search-other-currency (run the
opposite axis, targeted), Open-in-Search (a frontend jump; no endpoint),
and View-history (the grouped Snapshot series). Watches add Promote-to-trip;
trip options add the generic Confirm that archives — never deletes — the
siblings.

Money: cash is DOLLARS end to end here. Seats.aero taxes were converted from
cents to dollars exactly once at ingest (taxes_from_api); latest_awards and
every detail payload downstream carry dollars.
"""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import saved_objects
from app.api_serp import (
    _configured_sources,
    _watch_row,
    get_conn,
    get_serp_client,
    now_iso,
    reprice_watch,
)
from app.integrations.awards import (
    AWARD_ORDER_SQL,
    QuotaBackoff,
    cabin_code,
    cents_per_point,
    refresh_search,
    set_cash_fare,
)
from app.integrations.schema import ensure_schema
from app.integrations.seatsaero import SeatsAeroDisabled
from app.integrations.serpapi import (
    SerpApiDisabled,
    normalise_flights,
    store_cash_observation,
)

log = logging.getLogger("cleared.saved")
router = APIRouter(prefix="/api")


# --------------------------------------------------------------- input models

class AxisIn(BaseModel):
    axis: str = Field(pattern="^(cash|award)$")


class PromoteIn(BaseModel):
    trip_id: int | None = None
    trip_name: str | None = None
    direction: str = "outbound"


class SaveTripOptionIn(BaseModel):
    trip_id: int | None = None
    trip_name: str | None = None
    direction: str = "outbound"
    detail: dict                       # the FULL detail payload Search rendered
    original_query: dict | None = None


class ConfirmIn(BaseModel):
    book_as: str | None = None         # 'award' | 'cash' | None = auto


# ------------------------------------------------------------ shared repricer

async def _reprice_route_axes(conn, *, origin: str, destination: str,
                              date: str, cabin: str,
                              axes: list[str]) -> dict[str, Any]:
    """Re-run the money axes for one route/date/cabin and read the local
    models back. Upgrade is local and always read. Returns per-axis results;
    value None means observed-empty (no fare / no space), absent axis means
    not run — the two must stay distinct downstream."""
    out: dict[str, Any] = {"errors": []}
    serp = get_serp_client()

    if "cash" in axes:
        if serp.enabled:
            try:
                raw, _ = await serp.flights(
                    departure_id=origin, arrival_id=destination,
                    outbound_date=date, cabin=cabin, force_refresh=True)
                normalised = normalise_flights(raw)
                store_cash_observation(
                    conn, origin=origin, destination=destination,
                    departure_date=date, cabin=cabin, normalised=normalised)
                for row in normalised.get("rows", []):
                    numbers = row.get("flight_numbers") or []
                    if (row.get("price_usd") is not None and len(numbers) == 1
                            and row.get("stops") == 0):
                        set_cash_fare(conn, numbers[0].replace(" ", ""), date,
                                      cabin, row["price_usd"])
                prices = [r["price_usd"] for r in normalised["rows"]
                          if r.get("price_usd") is not None]
                insights = normalised.get("price_insights") or {}
                out["cash"] = {
                    "value": min(prices) if prices else None,
                    "detail": {"price_level": insights.get("price_level")},
                    "rows": normalised.get("rows", []),
                }
            except (SerpApiDisabled, httpx.HTTPError) as exc:
                out["errors"].append(f"cash: {exc}")
        else:
            out["errors"].append("cash: SerpApi not configured")

    if "award" in axes:
        from app.api_awards import get_awards_client
        # v1.6 durable-write guard: `no_space` is a MARKET FACT and may only
        # be persisted from a completed search. A TRANSIENT quota skip
        # records itself as a skip — never as absence (the class behind the
        # ZRH→SFO lie). A DISABLED client is different: dormant mode's
        # documented behaviour is that the local (CSV-fed) model remains the
        # data source, so its read-back stands.
        searched = False
        skip_reason: str | None = None
        try:
            await refresh_search(
                get_awards_client(), conn, origin=origin,
                destination=destination, sources=_configured_sources(),
                start_date=date, end_date=date, cabins=cabin)
            searched = True
        except SeatsAeroDisabled as exc:
            searched = True     # dormant: local model is the source of truth
            out["errors"].append(f"award: {exc}")
        except QuotaBackoff as exc:
            skip_reason = str(exc)
            out["errors"].append(f"award: not checked — {exc}")
        code = cabin_code(cabin) or "J"
        best = conn.execute(
            "SELECT * FROM latest_awards WHERE origin=? AND destination=?"
            " AND cabin=? AND departure_date=? AND raw_available=1"
            " AND mileage_cost IS NOT NULL"
            f" ORDER BY {AWARD_ORDER_SQL} LIMIT 1",
            (origin.upper(), destination.upper(), code, date)).fetchone()
        if best:
            cash_now = (out.get("cash") or {}).get("value")
            cpp = cents_per_point(cash_now, best["total_taxes"],
                                  best["mileage_cost"], bool(best["taxes_known"]))
            out["award"] = {
                "value": best["mileage_cost"],
                "detail": {"source": best["source"],
                           "taxes": best["total_taxes"],
                           "taxes_known": bool(best["taxes_known"]),
                           "remaining_seats": best["remaining_seats"],
                           "cpp": cpp},
            }
            if not searched:
                # last-known value re-served, honestly labelled — the check
                # row must not restamp it as a fresh observation
                out["award"]["detail"]["skipped"] = True
                out["award"]["detail"]["skip_reason"] = skip_reason
        elif searched:
            out["award"] = {"value": None, "detail": {"no_space": True}}
        else:
            out["award"] = {"value": None,
                            "detail": {"skipped": True,
                                       "skip_reason": skip_reason}}

    # Upgrade — local read model, zero quota, always refreshed.
    row = conn.execute(
        "SELECT MAX(c_pz) pz, MAX(c_pn) pn FROM flight_current"
        " WHERE origin=? AND destination=? AND departure_date=?",
        (origin.upper(), destination.upper(), date)).fetchone()
    observed = row is not None and (row["pz"] is not None or row["pn"] is not None)
    out["upgrade"] = {
        "value": (max(row["pz"] or 0, row["pn"] or 0) if observed else None),
        "detail": {"pz": row["pz"] if row else None,
                   "pn": row["pn"] if row else None},
    }
    return out


def _merge_detail(detail: dict, result: dict[str, Any]) -> dict:
    """Fold fresh axis results back into the stored detail payload, so the
    saved object's detail stays as current as its last snapshot. Absent axes
    stay untouched — a refresh never erases what it did not run."""
    if "cash" in result and "value" in result["cash"]:
        cash = dict(detail.get("cash") or {})
        cash["price_usd"] = result["cash"]["value"]
        cash["price_level"] = (result["cash"].get("detail") or {}).get("price_level")
        detail["cash"] = cash
    if "award" in result:
        info = result["award"].get("detail") or {}
        if info.get("skipped") and result["award"].get("value") is None:
            # v1.6: a skipped check changes nothing — a refresh never erases
            # (or asserts absence for) what it did not run
            pass
        elif info.get("no_space"):
            detail["award_no_space"] = True
        else:
            award = dict(detail.get("award") or {})
            award.update({
                "mileage_cost": result["award"]["value"],
                "source": info.get("source"),
                "total_taxes": info.get("taxes"),
                "taxes_known": info.get("taxes_known"),
                "remaining_seats": info.get("remaining_seats"),
                "cpp": info.get("cpp"),
            })
            detail["award"] = award
            detail.pop("award_no_space", None)
    if "upgrade" in result:
        info = result["upgrade"].get("detail") or {}
        detail["upgrade"] = {"pz": info.get("pz"), "pn": info.get("pn")}
    return detail


# ------------------------------------------------------------- watch actions

def _sync_watch_detail(conn, watch: dict, axes_run: list[str]) -> None:
    """Fold the just-written check rows back into the watch's stored detail,
    so the saved object's detail is never staler than its own history."""
    detail = watch.get("detail") or {}
    if not detail:
        return
    result: dict[str, Any] = {}
    for axis in axes_run:
        latest = conn.execute(
            "SELECT value, detail FROM watch_checks WHERE watch_id=?"
            " AND axis=? ORDER BY checked_at DESC LIMIT 1",
            (watch["id"], axis)).fetchone()
        if latest:
            result[axis] = {"value": latest["value"],
                            "detail": json.loads(latest["detail"] or "{}")}
    _merge_detail(detail, result)
    conn.execute("UPDATE watches SET detail=? WHERE id=?",
                 (json.dumps(detail), watch["id"]))
    conn.commit()


@router.post("/watches/{watch_id}/refresh")
async def refresh_watch(watch_id: int):
    """Refresh (PRD §3.1): re-run the watch's original_query — exactly its
    tracked axes — and append a Snapshot."""
    from app.api_awards import get_awards_client
    conn = get_conn()
    try:
        watch = saved_objects.parse_watch_json(_watch_row(conn, watch_id))
        outcome = await reprice_watch(conn, watch, get_serp_client(),
                                      get_awards_client(),
                                      _configured_sources(), note="refresh")
        _sync_watch_detail(conn, watch, outcome.get("axes_run", []))
        return {"outcome": outcome,
                "snapshots": saved_objects.watch_snapshots(conn, watch_id, 12)}
    finally:
        conn.close()


@router.post("/watches/{watch_id}/axes")
async def add_watch_axis(watch_id: int, payload: AxisIn):
    """Search-other-currency (PRD §3.1): run the opposite money axis for the
    same route, once, and start tracking it. Targeted — not a full search."""
    from app.api_awards import get_awards_client
    conn = get_conn()
    try:
        watch = saved_objects.parse_watch_json(_watch_row(conn, watch_id))
        axes = saved_objects.tracked_axes(watch)
        if payload.axis not in axes:
            axes.append(payload.axis)
            conn.execute("UPDATE watches SET tracked_axes=? WHERE id=?",
                         (json.dumps(axes), watch_id))
            conn.commit()
            watch["tracked_axes"] = axes
        outcome = await reprice_watch(conn, watch, get_serp_client(),
                                      get_awards_client(), _configured_sources(),
                                      note=f"{payload.axis} axis added",
                                      axes=[payload.axis])
        _sync_watch_detail(conn, watch, [payload.axis])
        return {"tracked_axes": axes, "outcome": outcome,
                "snapshots": saved_objects.watch_snapshots(conn, watch_id, 12)}
    finally:
        conn.close()


@router.post("/watches/{watch_id}/promote")
def promote_watch(watch_id: int, payload: PromoteIn):
    """Promote-to-trip (PRD §4.2): copy the watch into a planning trip as a
    live option. The watch STAYS — it gains an 'in planning' badge and can
    still be stopped independently."""
    if payload.direction not in ("outbound", "return", "oneway"):
        raise HTTPException(422, "direction must be outbound/return/oneway")
    conn = get_conn()
    try:
        watch = saved_objects.parse_watch_json(_watch_row(conn, watch_id))
        detail = watch.get("detail") or {
            "kind": "flight",
            "origin": watch.get("origin"), "destination": watch.get("destination"),
            "date": watch.get("departure_date"), "cabin": watch.get("cabin"),
        }
        # The option's detail starts from the watch's CURRENT truth: fold the
        # latest per-axis values in so nothing is stale at promote time.
        for axis in ("cash", "award", "upgrade"):
            latest = conn.execute(
                "SELECT value, detail FROM watch_checks WHERE watch_id=?"
                " AND axis=? ORDER BY checked_at DESC LIMIT 1",
                (watch_id, axis)).fetchone()
            if latest:
                _merge_detail(detail, {axis: {
                    "value": latest["value"],
                    "detail": json.loads(latest["detail"] or "{}")}})
        now = now_iso()
        if payload.trip_id is not None:
            trip = conn.execute("SELECT * FROM trips WHERE id=?",
                                (payload.trip_id,)).fetchone()
            if not trip:
                raise HTTPException(404, f"trip {payload.trip_id} not found")
            trip = dict(trip)
            if (trip.get("status") or "confirmed") != "unconfirmed":
                raise HTTPException(409, "options can only be added to a planning trip")
            trip_id = trip["id"]
        else:
            name = ((payload.trip_name or "").strip()
                    or f"{detail.get('origin')} → {detail.get('destination')}")
            cur = conn.execute(
                "INSERT INTO trips (name, start_date, end_date, party_size,"
                " notes, status, created_at) VALUES (?,?,?,?,?,?,?)",
                (name, detail.get("date"), detail.get("date"), 1, None,
                 "unconfirmed", now))
            trip_id = int(cur.lastrowid)
        summary = saved_objects.summary_from_detail(detail)
        summary["promoted_from_watch"] = watch_id
        cur = conn.execute(
            "INSERT INTO trip_options (trip_id, source, direction, status,"
            " created_at, captured_at, summary, journey, original_query,"
            " detail, watch_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (trip_id, "search", payload.direction, "candidate", now, now,
             json.dumps(summary), json.dumps({}),
             json.dumps(watch.get("original_query"))
             if watch.get("original_query") else None,
             json.dumps(detail), watch_id))
        option_id = int(cur.lastrowid)
        saved_objects.initial_option_checks(conn, option_id, detail, now,
                                            note="promoted from watch")
        conn.commit()
        trip_row = dict(conn.execute("SELECT * FROM trips WHERE id=?",
                                     (trip_id,)).fetchone())
        return {"trip": trip_row, "option_id": option_id,
                "watch_id": watch_id, "in_planning": True}
    finally:
        conn.close()


# -------------------------------------------------------- trip-option saving

@router.post("/trips/options")
def save_trip_option(payload: SaveTripOptionIn):
    """Save-to-Trips from Search (PRD §2.7): the option keeps the FULL detail
    payload and the original_query, and its history starts now."""
    if payload.direction not in ("outbound", "return", "oneway"):
        raise HTTPException(422, "direction must be outbound/return/oneway")
    detail = payload.detail or {}
    if not (detail.get("origin") and detail.get("destination")):
        raise HTTPException(422, "detail needs origin and destination")
    conn = get_conn()
    try:
        now = now_iso()
        if payload.trip_id is not None:
            trip = conn.execute("SELECT * FROM trips WHERE id=?",
                                (payload.trip_id,)).fetchone()
            if not trip:
                raise HTTPException(404, f"trip {payload.trip_id} not found")
            trip = dict(trip)
            if (trip.get("status") or "confirmed") != "unconfirmed":
                raise HTTPException(409, "options can only be added to a planning trip")
            trip_id = trip["id"]
        else:
            name = ((payload.trip_name or "").strip()
                    or f"{detail.get('origin')} → {detail.get('destination')}")
            cur = conn.execute(
                "INSERT INTO trips (name, start_date, end_date, party_size,"
                " notes, status, created_at) VALUES (?,?,?,?,?,?,?)",
                (name, detail.get("date"), detail.get("date"), 1, None,
                 "unconfirmed", now))
            trip_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO trip_options (trip_id, source, direction, status,"
            " created_at, captured_at, summary, journey, original_query, detail)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (trip_id, "search", payload.direction, "candidate", now, now,
             json.dumps(saved_objects.summary_from_detail(detail)),
             json.dumps({}),
             json.dumps(payload.original_query) if payload.original_query else None,
             json.dumps(detail)))
        option_id = int(cur.lastrowid)
        saved_objects.initial_option_checks(conn, option_id, detail, now)
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM trip_options WHERE trip_id=?",
                             (trip_id,)).fetchone()[0]
        trip_row = dict(conn.execute("SELECT * FROM trips WHERE id=?",
                                     (trip_id,)).fetchone())
        return {"trip": trip_row, "option_id": option_id, "option_count": count}
    finally:
        conn.close()


def _option_row(conn, option_id: int) -> dict:
    row = conn.execute("SELECT * FROM trip_options WHERE id=?",
                       (option_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"option {option_id} not found")
    option = dict(row)
    for key in ("summary", "journey", "detail", "original_query"):
        try:
            option[key] = json.loads(option[key]) if option[key] else None
        except (TypeError, ValueError):
            option[key] = None
    return option


@router.get("/trips/options/{option_id}")
def get_trip_option(option_id: int):
    """One option with everything parsed plus its Snapshot history — the
    payload behind the shared detail slide-out on Trips."""
    conn = get_conn()
    try:
        option = _option_row(conn, option_id)
        option["snapshots"] = saved_objects.option_snapshots(conn, option_id)
        return option
    finally:
        conn.close()


@router.get("/trips/options/{option_id}/history")
def trip_option_history(option_id: int):
    conn = get_conn()
    try:
        _option_row(conn, option_id)
        return {"snapshots": saved_objects.option_snapshots(conn, option_id)}
    finally:
        conn.close()


async def _refresh_search_option(conn, option: dict,
                                 axes: list[str] | None,
                                 note: str) -> dict[str, Any]:
    detail = option["detail"] or {}
    query = option.get("original_query") or {}
    run_axes = axes
    if run_axes is None:
        mode = (query.get("mode") or "").lower()
        run_axes = {"cash": ["cash"], "award": ["award"],
                    "both": ["cash", "award"]}.get(mode)
    if run_axes is None:
        run_axes = [a for a in ("cash", "award") if detail.get(a)] or ["cash", "award"]
    result = await _reprice_route_axes(
        conn,
        origin=detail.get("origin") or query.get("origin"),
        destination=detail.get("destination") or query.get("destination"),
        date=detail.get("date") or query.get("date"),
        cabin=detail.get("cabin") or query.get("cabin") or "business",
        axes=run_axes)
    # A flight-specific option tracks ITS OWN flight's cash, not the route
    # minimum: match the fresh rows against the saved flight numbers.
    flight_keys = {str(n).replace(" ", "").upper()
                   for n in detail.get("flight_numbers") or []}
    if flight_keys and result.get("cash", {}).get("rows"):
        for row in result["cash"]["rows"]:
            row_keys = {str(n).replace(" ", "").upper()
                        for n in row.get("flight_numbers") or []}
            if flight_keys <= row_keys and row.get("price_usd") is not None:
                result["cash"] = {
                    "value": row["price_usd"],
                    "detail": {**(result["cash"].get("detail") or {}),
                               "flight_matched": True},
                }
                break
    stamp = now_iso()
    for axis in ("cash", "award", "upgrade"):
        if axis in result:
            saved_objects.append_option_check(
                conn, option["id"], axis, result[axis].get("value"),
                result[axis].get("detail"), note, stamp)
    _merge_detail(detail, result)
    conn.execute(
        "UPDATE trip_options SET detail=?, summary=?, last_repriced_at=?,"
        " captured_at=? WHERE id=?",
        (json.dumps(detail),
         json.dumps({**(option.get("summary") or {}),
                     **saved_objects.summary_from_detail(detail)}),
         stamp, stamp, option["id"]))
    conn.commit()
    return {"repriced": True, "axes_run": run_axes, "errors": result["errors"],
            "snapshots": saved_objects.option_snapshots(conn, option["id"], 12)}


async def _refresh_journey_option(conn, option: dict, note: str) -> dict[str, Any]:
    """Re-price a RouteMaxx journey option leg by leg: award legs re-search
    Seats.aero and read the local model back; cash legs re-quote SerpApi.
    Totals recompute from the repriced legs; a Snapshot is appended."""
    from app import routemaxx
    from app.api_awards import get_awards_client
    journey = option.get("journey") or {}
    legs = journey.get("legs") or []
    if not legs:
        raise HTTPException(422, "journey option has no legs to re-price")
    serp = get_serp_client()
    errors: list[str] = []
    changed: list[str] = []
    for leg in legs:
        origin = leg.get("origin")
        destination = leg.get("destination")
        date = str(leg.get("dep_time_local") or "")[:10] or journey.get("date")
        cabin = leg.get("cabin") or "economy"
        app_cabin = {"premium": "premium_plus"}.get(cabin, cabin)
        cost = leg.get("cost") or {}
        if not (origin and destination and date):
            continue
        if leg.get("priced_as") == "cash":
            if not serp.enabled:
                errors.append(f"cash {origin}-{destination}: SerpApi not configured")
                continue
            try:
                raw, _ = await serp.flights(
                    departure_id=origin, arrival_id=destination,
                    outbound_date=date, cabin=app_cabin, force_refresh=True)
                rows = normalise_flights(raw).get("rows", [])
                prices = [r["price_usd"] for r in rows
                          if r.get("price_usd") is not None]
                if prices and min(prices) != cost.get("cash_dollars"):
                    changed.append(f"{origin}-{destination} cash "
                                   f"{cost.get('cash_dollars')}→{min(prices)}")
                    cost["cash_dollars"] = min(prices)
            except (SerpApiDisabled, httpx.HTTPError) as exc:
                errors.append(f"cash {origin}-{destination}: {exc}")
        else:
            leg_searched = True
            try:
                await refresh_search(
                    get_awards_client(), conn, origin=origin,
                    destination=destination, sources=_configured_sources(),
                    start_date=date, end_date=date, cabins=cabin)
            except SeatsAeroDisabled as exc:
                errors.append(f"award {origin}-{destination}: {exc}")
            except QuotaBackoff as exc:
                leg_searched = False
                errors.append(f"award {origin}-{destination}: not checked — {exc}")
            code = cabin_code(cabin) or "J"
            program = cost.get("program")
            best = None
            if program:
                best = conn.execute(
                    "SELECT * FROM latest_awards WHERE origin=? AND destination=?"
                    " AND cabin=? AND departure_date=? AND source=?"
                    " AND raw_available=1 AND mileage_cost IS NOT NULL"
                    " ORDER BY mileage_cost LIMIT 1",
                    (origin, destination, code, date, program)).fetchone()
            if not best:
                best = conn.execute(
                    "SELECT * FROM latest_awards WHERE origin=? AND destination=?"
                    " AND cabin=? AND departure_date=? AND raw_available=1"
                    " AND mileage_cost IS NOT NULL"
                    f" ORDER BY {AWARD_ORDER_SQL} LIMIT 1",
                    (origin, destination, code, date)).fetchone()
            if best:
                if best["mileage_cost"] != cost.get("miles"):
                    changed.append(f"{origin}-{destination} award "
                                   f"{cost.get('miles')}→{best['mileage_cost']}")
                cost.update({"miles": best["mileage_cost"],
                             "taxes_dollars": best["total_taxes"],
                             "taxes_known": bool(best["taxes_known"]),
                             "program": best["source"],
                             "remaining_seats": best["remaining_seats"]})
            elif leg_searched:
                errors.append(f"award {origin}-{destination}: no space now")
            # not searched and no stored row: the not-checked error above
            # already tells the truth — never assert absence from a skip
        leg["cost"] = cost
    cash, fees, pocket, miles = routemaxx.out_of_pocket(legs)
    totals = journey.get("totals") or {}
    totals.update({"out_of_pocket": pocket, "miles_used": miles,
                   "cash_dollars": cash, "award_fees_dollars": fees})
    journey["totals"] = totals
    stamp = now_iso()
    note_text = note if not changed else f"{note}: {'; '.join(changed[:3])}"
    saved_objects.append_option_check(conn, option["id"], "total", pocket,
                                      {"cash": cash, "fees": fees,
                                       "miles": miles}, note_text, stamp)
    saved_objects.append_option_check(conn, option["id"], "award",
                                      miles or None, None, note_text, stamp)
    from app.api_routemaxx import _summary_from_journey
    conn.execute(
        "UPDATE trip_options SET journey=?, summary=?, last_repriced_at=?,"
        " captured_at=? WHERE id=?",
        (json.dumps(journey), json.dumps(_summary_from_journey(journey)),
         stamp, stamp, option["id"]))
    conn.commit()
    return {"repriced": True, "changed": changed, "errors": errors,
            "snapshots": saved_objects.option_snapshots(conn, option["id"], 12)}


@router.post("/trips/options/{option_id}/refresh")
async def refresh_trip_option(option_id: int):
    """Refresh a trip option — options are live saved objects with history,
    exactly like watches (this supersedes the frozen-snapshot rule)."""
    conn = get_conn()
    try:
        option = _option_row(conn, option_id)
        if option.get("journey") and (option["journey"].get("legs")):
            return await _refresh_journey_option(conn, option, note="refresh")
        if option.get("detail"):
            return await _refresh_search_option(conn, option, None, "refresh")
        raise HTTPException(422, "manual option has nothing to re-price")
    finally:
        conn.close()


@router.post("/trips/options/{option_id}/currency")
async def option_other_currency(option_id: int, payload: AxisIn):
    """Search-other-currency on an option: run the opposite money axis for
    the option's own route/flight. Targeted, not a full new search."""
    conn = get_conn()
    try:
        option = _option_row(conn, option_id)
        if not option.get("detail") and option.get("journey"):
            raise HTTPException(
                422, "journey options re-price whole legs — use Refresh")
        return await _refresh_search_option(
            conn, option, [payload.axis], f"{payload.axis} axis searched")
    finally:
        conn.close()


# ----------------------------------------------------------- generic confirm

def _materialise_search_option(conn, trip_id: int, option: dict,
                               book_as: str | None) -> list[int]:
    """A confirmed Search option becomes one real booking with its segments.
    book_as picks the currency; default prefers the award when present."""
    detail = option.get("detail") or {}
    award = detail.get("award") or {}
    cash = detail.get("cash") or {}
    use_award = (book_as == "award") if book_as else bool(award.get("mileage_cost"))
    if use_award and award.get("mileage_cost") is not None:
        paid = award.get("total_taxes") if award.get("taxes_known") else None
        program = (award.get("source") or "award").upper()
        note = (f"Search option — award, {int(award['mileage_cost']):,} mi via "
                f"{program}")
    else:
        paid = cash.get("price_usd")
        note = "Search option — cash"
    cur = conn.execute(
        "INSERT INTO bookings (trip_id, total_paid, currency, notes)"
        " VALUES (?,?,?,?)", (trip_id, paid, "USD", note))
    booking_id = int(cur.lastrowid)
    numbers = detail.get("flight_numbers") or []
    flight = (numbers[0].replace(" ", "").upper() if numbers else "UNKNOWN")
    departs = str(detail.get("departs_at") or "")
    arrives = str(detail.get("arrives_at") or "")
    conn.execute(
        "INSERT INTO segments (booking_id, seq, departure_date, flight_number,"
        " operating_carrier, origin, destination, depart_time, arrive_time,"
        " aircraft, cabin, upgrade_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (booking_id, 1, detail.get("date"), flight, flight[:2] or None,
         detail.get("origin"), detail.get("destination"),
         departs[-5:] or None, arrives[-5:] or None,
         detail.get("aircraft"), detail.get("cabin"), "none"))
    return [booking_id]


@router.post("/trips/options/{option_id}/confirm")
def confirm_trip_option(option_id: int, payload: ConfirmIn | None = None):
    """Confirm (PRD §5.1): promote ONE option to the itinerary, flip the trip
    to confirmed, and ARCHIVE — never delete — the sibling candidates."""
    conn = get_conn()
    try:
        option = _option_row(conn, option_id)
        if option["status"] == "archived":
            raise HTTPException(409, "option was archived; unarchive by re-saving")
        trip = dict(conn.execute("SELECT * FROM trips WHERE id=?",
                                 (option["trip_id"],)).fetchone())
        if option.get("journey") and option["journey"].get("legs"):
            from app.api_routemaxx import _materialise_itinerary
            booking_ids = _materialise_itinerary(conn, trip["id"],
                                                 option["journey"])
        else:
            booking_ids = _materialise_search_option(
                conn, trip["id"], option,
                payload.book_as if payload else None)
        conn.execute(
            "UPDATE trip_options SET status='archived'"
            " WHERE trip_id=? AND id!=? AND status='candidate'",
            (trip["id"], option_id))
        conn.execute("UPDATE trip_options SET status='confirmed' WHERE id=?",
                     (option_id,))
        conn.execute(
            "UPDATE trips SET status='confirmed', confirmed_option_id=? WHERE id=?",
            (option_id, trip["id"]))
        conn.commit()
        archived = conn.execute(
            "SELECT COUNT(*) FROM trip_options WHERE trip_id=? AND status='archived'",
            (trip["id"],)).fetchone()[0]
        return {"trip_id": trip["id"], "confirmed_option_id": option_id,
                "bookings_created": booking_ids, "archived_options": archived}
    finally:
        conn.close()


@router.delete("/trips/options/{option_id}")
def remove_trip_option(option_id: int):
    """Remove an option outright (user action from Planning). Its history
    rows go with it — distinct from archive, which keeps everything."""
    conn = get_conn()
    try:
        option = _option_row(conn, option_id)
        conn.execute("DELETE FROM trip_option_checks WHERE option_id=?",
                     (option_id,))
        conn.execute("DELETE FROM trip_options WHERE id=?", (option_id,))
        remaining = conn.execute(
            "SELECT COUNT(*) FROM trip_options WHERE trip_id=?",
            (option["trip_id"],)).fetchone()[0]
        conn.commit()
        return {"deleted": option_id, "remaining_options": remaining}
    finally:
        conn.close()


# ---------------------------------------------------- detail-support reads

@router.get("/cash/history")
def cash_history(origin: str, dest: str, cabin: str = "business",
                 date: str | None = None):
    """Cash price series for the detail slide-out — every stored observation
    for the route (optionally one departure date), oldest first."""
    conn = get_conn()
    try:
        clause = " AND departure_date=?" if date else ""
        params: list[Any] = [origin.upper(), dest.upper(), cabin]
        if date:
            params.append(date)
        # cash_observations now holds one row per FLIGHT (§1 completeness);
        # the series point is the route-low of each stored search batch.
        rows = [dict(r) for r in conn.execute(
            "SELECT departure_date, MIN(price_usd) AS price_usd, price_level,"
            " fetched_at FROM cash_observations WHERE origin=? AND destination=?"
            " AND cabin=? AND price_usd IS NOT NULL" + clause +
            " GROUP BY COALESCE(batch_key, fetched_at), departure_date"
            " ORDER BY fetched_at", params)]
        return {"series": rows}
    finally:
        conn.close()


@router.get("/seatmap-url")
def seatmap_url(flight: str, aircraft: str | None = None):
    """AeroLOPA link for a flight, using the same mapping RouteMaxx uses —
    one implementation, no drift."""
    from app.routemaxx import aerolopa_url
    flight = flight.replace(" ", "").upper()
    return {"url": aerolopa_url(flight, flight[:2] or None, aircraft)}


# --------------------------------------------------------- cash reference

@router.get("/cash/reference")
def cash_reference(origin: str, dest: str, date: str, cabin: str = "business"):
    """Cached cash for award mode — NEVER a fresh cash search (PRD §2.1).
    Returns the route best (latest stored fetch across the expansion) and the
    per-flight cabin-matched fares banked by earlier cash searches."""
    origins = [o.strip().upper() for o in origin.split(",") if o.strip()]
    dests = [d.strip().upper() for d in dest.split(",") if d.strip()]
    conn = get_conn()
    try:
        ensure_schema(conn)
        o_marks = ",".join("?" for _ in origins)
        d_marks = ",".join("?" for _ in dests)
        best = conn.execute(
            f"SELECT origin, destination, price_usd, flight_numbers,"
            f" price_level, fetched_at FROM cash_observations"
            f" WHERE origin IN ({o_marks}) AND destination IN ({d_marks})"
            f" AND departure_date=? AND cabin=? AND price_usd IS NOT NULL"
            f" ORDER BY price_usd ASC, fetched_at DESC LIMIT 1",
            (*origins, *dests, date, cabin)).fetchone()
        route_best = None
        if best:
            route_best = dict(best)
            try:
                route_best["flight_numbers"] = json.loads(
                    route_best["flight_numbers"] or "null")
            except ValueError:
                route_best["flight_numbers"] = None
        code = cabin_code(cabin) or cabin.upper()
        fares = {row["flight_number"]: {
                     "cash_fare": row["cash_fare"],
                     "currency": row["currency"],
                     "updated_at": row["updated_at"]}
                 for row in conn.execute(
                     "SELECT * FROM award_cash_fares WHERE departure_date=?"
                     " AND cabin=?", (date, code))}
        return {"route_best": route_best, "flight_fares": fares,
                "cabin": cabin, "date": date}
    finally:
        conn.close()
