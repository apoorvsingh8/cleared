"""RouteMaxx — the positioning/journey solver.

A journey = [true origin] --positioning leg--> [trunk hub] --trunk leg-->
[true destination], each leg independently priced as cash and/or award.
This module owns everything deterministic about that: hub candidate ranking,
call-cost accounting, connection realism, stop compounding, ranking math,
and the assembly of provider results into Journey snapshots.

Provider orchestration happens in api_routemaxx; every function here takes
already-fetched rows so it is testable without HTTP.

Units, once and for all:
- SerpApi cash prices are DOLLARS and pass through untouched.
- Seats.aero taxes are CENTS and are converted exactly once, at the edge,
  by awards.taxes_from_api. Everything inside this module is dollars.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

from app import config, multicity, refdata
from app.integrations.awards import (
    CABINS,
    cabin_code,
    cents_per_point,
    taxes_from_api,
    _personal_median,
)

GATEWAYS_PATH = config.ROOT / "config" / "continent_gateways.json"

# Rules-based connection realism (PRD §3.5). Refined later; the numbers are
# deliberately conservative and the basis is always disclosed in the UI.
CONNECTION_MINIMUM_MIN = 40      # below this a pairing is not assembled
CONNECTION_RISK_MIN = 60         # under an hour on separate tickets is red
TIGHT_DOMESTIC_MIN = 90
TIGHT_INTERNATIONAL_MIN = 120

CABIN_ORDER = ["economy", "premium", "business", "first"]
CABIN_TO_CODE = {"economy": "Y", "premium": "W", "business": "J", "first": "F"}
CODE_TO_CABIN = {v: k for k, v in CABIN_TO_CODE.items()}
SERP_CABIN = {  # our cabin word -> SerpApi cabin word (see serpapi.CABIN_TRAVEL_CLASS)
    "economy": "economy", "premium": "premium_plus",
    "business": "business", "first": "first",
}

# aeroLOPA sub-fleet slugs for the aircraft strings both providers emit.
# Stubbed static mapping: unknown types fall back to the carrier index page.
AEROLOPA_TYPES = [
    ("777-300ER", "77w"), ("777-200", "772"), ("777", "777"),
    ("787-10", "78x"), ("787-9", "789"), ("787-8", "788"),
    ("A350-1000", "35x"), ("A350", "359"), ("A380", "388"),
    ("A340-300", "343"), ("A330-900", "339"), ("A330-300", "333"),
    ("A330-200", "332"), ("A321neo", "32n"), ("A321", "321"),
    ("A320", "320"), ("A319", "319"), ("A220-300", "223"),
    ("A220-100", "221"), ("737 MAX 9", "7m9"), ("737 MAX 8", "7m8"),
    ("767-400", "764"), ("767-300", "763"), ("747-8", "748"),
    ("E190", "e90"), ("E195", "e95"), ("CRJ", None), ("Embraer 175", "e75"),
]

# Carrier indexes verified to exist on aerolopa.com (checked live,
# 2026-07-23, v1.4 item 3): every code listed returned 200; absent codes
# (e.g. a regional feeder) 404 there, so they get no link at all.
AEROLOPA_CARRIERS = frozenset(
    "ua ac lh lx os sn sk tp lo tk sq nh oz tg br ca zh av cm et ai nz ms sa "
    "aa ba ib ay qf cx jl qr as mh ul dl af kl ke vn ci mu am sv ek ey vs va "
    "b6 ha wn ws ei fi de ju gf rj at ux ar ga hu fj".split())

# aeroLOPA sub-fleet slugs are PER-CARRIER codes, not universal type codes:
# the generic table's `77w` resolves for lx/sq but 404s for ua (whose
# 777-300ER lives at ua-77x). Every carrier-slug pair below was probed
# live (2026-07-23, redirects followed): only these deep-link; any other
# covered-carrier case falls back to the (verified) carrier index rather
# than construct a URL that may 404.
AEROLOPA_VERIFIED = frozenset((
    "ac-223 ac-319 ac-321 ac-763 ac-788 ac-789 ac-7m8 ac-e75 "
    "av-319 av-320 av-32n av-788 "
    "lh-319 lh-321 lh-32n lh-333 lh-343 lh-359 lh-388 lh-789 "
    "lx-221 lx-223 lx-320 lx-321 lx-32n lx-333 lx-343 lx-359 lx-77w "
    "nh-32n nh-388 nh-772 "
    "os-321 os-32n os-763 os-772 os-789 os-e95 "
    "oz-321 oz-359 oz-388 "
    "sn-319 sn-320 sn-32n "
    "sq-359 sq-388 sq-77w sq-7m8 "
    "tg-359 tg-788 tg-789 "
    "tk-319 tk-320 tk-321 tk-332 tk-333 tk-789 tk-7m8 tk-7m9 "
    "ua-789").split())

# Carrier-specific type→slug overrides for sub-fleets the generic table
# can't reach. Only UNAMBIGUOUS types are listed (a UA 787-9 has three
# aeroLOPA pages by cabin config — no type string can pick one, so it
# goes to the index). All slugs verified live 2026-07-23.
AEROLOPA_CARRIER_TYPES = {
    "ua": [
        ("777-300ER", "77x"), ("787-10", "78j"), ("787-8", "78h"),
        ("A321neo", "21n"), ("767-400", "76u"), ("757-300", "75e"),
        ("757-200", "75s"), ("737 MAX 8", "37e"),
    ],
}

# Award-release behaviour notes per program. Stubbed static reference text —
# release patterns barely change; refresh by hand alongside the gateway list.
RELEASE_NOTES = {
    "aeroplan": "Aeroplan releases partner business space in waves: at schedule open (T-355) and again ~1-3 days before departure. Space seen for several days is usually real, not phantom.",
    "united": "United opens saver space to its own members first (XN/IN buckets); partner access can lag. Close-in (T-14) releases are common on transatlantic.",
    "lufthansa": "Miles & More sees Lufthansa group first/business earliest (T-15 for non-status on LH First). Book early or very late.",
    "turkish": "Turkish Miles&Smiles space is often bookable only by phone/portal quirks; taxes are not returned by the API (shown as unknown).",
    "singapore": "KrisFlyer releases its own metal generously to members; partner space is thinner. Taxes are not returned by the API (shown as unknown).",
    "lifemiles": "LifeMiles sells Star Alliance space without fuel surcharges; inventory mirrors United/Aeroplan availability with a short lag.",
}


# --------------------------------------------------------------- reference


@lru_cache(maxsize=1)
def gateways() -> dict[str, list[str]]:
    """{continent: [IATA, ...]} from config/continent_gateways.json."""
    if not GATEWAYS_PATH.exists():
        return {}
    raw = json.loads(GATEWAYS_PATH.read_text())
    return {str(k).lower(): [str(a).upper() for a in v]
            for k, v in (raw.get("gateways") or {}).items()}


@lru_cache(maxsize=1)
def metro_groups() -> dict[str, frozenset[str]]:
    """True metro multi-city codes only (NYC, LON, QBA, ...), not region codes.

    The multicity file mixes metros with regions (EUR, ASA). A metro is a
    group whose name says so; only those witness a cross-airport-in-metro
    connection. EUR must never make MXP->ZRH look like 'same city'.
    """
    out = {}
    for code, entry in multicity.codes().items():
        name = entry.get("name", "")
        if "Metropolitan Area" in name or "Bay Area" in name:
            out[code] = frozenset(entry["airports"])
    return out


def metro_of(iata: str) -> frozenset[str] | None:
    code = (iata or "").upper()
    for airports in metro_groups().values():
        if code in airports:
            return airports
    return None


def same_metro(a: str, b: str) -> bool:
    group = metro_of(a)
    return bool(group and (b or "").upper() in group)


@lru_cache(maxsize=1)
def schengen_airports() -> frozenset[str]:
    """SCH multicity code = Schengen large airports; used for the connection
    threshold (intra-Schengen positioning needs no border control at the hub)."""
    entry = multicity.codes().get("SCH")
    return frozenset(entry["airports"]) if entry else frozenset()


def continent_of(conn: sqlite3.Connection, iata: str) -> str | None:
    """Continent by nearest gateway — a purely local computation.

    Any real origin is within a few hundred km of some gateway on its own
    continent, so argmin over per-continent nearest-gateway distance is a
    reliable continent classifier without a country->continent table.
    """
    best_continent, best_km = None, math.inf
    for continent, hubs in gateways().items():
        for hub in hubs:
            km = refdata.distance_km(conn, iata, hub)
            if km is not None and km < best_km:
                best_continent, best_km = continent, km
    return best_continent


def positioning_minutes_estimate(distance_km: float) -> int:
    """Block-time estimate for the hub chips (ZRH '0h50'): cruise plus a
    fixed taxi/climb allowance. Display-only; real times come from search."""
    return int(round(distance_km * 0.075 + 35))


def duration_label(minutes: int | None) -> str | None:
    if minutes is None:
        return None
    return f"{minutes // 60}h{minutes % 60:02d}"


def hub_candidates(
    conn: sqlite3.Connection, origin: str, destination: str,
    *, limit: int = 8, preselect: int = 5,
) -> dict[str, Any]:
    """Auto-ranked trunk-hub candidates: gateway status x proximity.

    Candidates come from the origin continent's gateway list (all are
    gateways by construction; a manually added hub may not be) ranked by
    great-circle distance from the true origin. The origin itself and its
    metro-mates are excluded — you do not position to where you already are.
    """
    origin = origin.upper()
    destination = destination.upper()
    continent = continent_of(conn, origin)
    if not continent:
        return {"continent": None, "hubs": []}
    origin_metro = metro_of(origin) or {origin}
    rows = []
    for hub in gateways().get(continent, []):
        if hub in origin_metro or hub == destination:
            continue
        km = refdata.distance_km(conn, origin, hub)
        if km is None:
            continue
        airport = refdata.resolve_airport(conn, hub) or {}
        est = positioning_minutes_estimate(km)
        rows.append({
            "iata": hub,
            "city": airport.get("city"),
            "name": airport.get("name"),
            "distance_km": round(km),
            "est_minutes": est,
            "est_label": duration_label(est),
            "gateway": True,
        })
    rows.sort(key=lambda r: r["distance_km"])
    rows = rows[:limit]
    for index, row in enumerate(rows):
        row["preselected"] = index < preselect
    return {"continent": continent, "hubs": rows}


def describe_hub(conn: sqlite3.Connection, origin: str, hub: str) -> dict[str, Any] | None:
    """A manually added hub chip: same shape as an auto candidate."""
    airport = refdata.resolve_airport(conn, hub)
    if not airport:
        return None
    km = refdata.distance_km(conn, origin, hub)
    est = positioning_minutes_estimate(km) if km is not None else None
    is_gateway = any(hub.upper() in hubs for hubs in gateways().values())
    return {
        "iata": hub.upper(), "city": airport.get("city"), "name": airport.get("name"),
        "distance_km": round(km) if km is not None else None,
        "est_minutes": est, "est_label": duration_label(est),
        "gateway": is_gateway, "preselected": True, "manual": True,
    }


# ------------------------------------------------------------ call costing


def call_cost(
    origin: str, destination: str, hubs: Sequence[str],
    position: Mapping[str, Any], trunk: Mapping[str, Any],
    *, include_direct_check: bool = True,
) -> dict[str, Any]:
    """The exact calls a solve will fire. /cost shows it; /solve asserts it.

    Per hub: one Seats.aero call per checked Award box (cabins travel in one
    call) and one SerpApi call per checked Cash box per expanded airport
    (metro codes fan out for cash; awards expand server-side). The direct
    check (origin->destination, cash + award) powers the all-cash baseline,
    the value ranking, and the 'you don't need to position' callout.
    """
    hub_count = len(hubs)
    origin_fan = len(multicity.expand(origin)) if multicity.is_code(origin) else 1
    dest_fan = len(multicity.expand(destination)) if multicity.is_code(destination) else 1

    position_cash = hub_count * origin_fan if position.get("cash") else 0
    position_award = hub_count if position.get("award") else 0
    trunk_cash = hub_count * dest_fan if trunk.get("cash") else 0
    trunk_award = hub_count if trunk.get("award") else 0
    direct_cash = 1 if include_direct_check else 0
    direct_award = 1 if include_direct_check else 0

    cash_calls = position_cash + trunk_cash + direct_cash
    award_calls = position_award + trunk_award + direct_award
    boxes = sum(1 for flag in (position.get("cash"), position.get("award"),
                               trunk.get("cash"), trunk.get("award")) if flag)
    return {
        "hubs": hub_count,
        "boxes": boxes,
        "position_cash_calls": position_cash,
        "position_award_calls": position_award,
        "trunk_cash_calls": trunk_cash,
        "trunk_award_calls": trunk_award,
        "direct_check_calls": direct_cash + direct_award,
        "cash_calls": cash_calls,
        "award_calls": award_calls,
        "total_calls": cash_calls + award_calls,
    }


# ----------------------------------------------------------- time handling


def _airport_zone(conn: sqlite3.Connection, iata: str) -> ZoneInfo | None:
    airport = refdata.resolve_airport(conn, iata)
    name = (airport or {}).get("tz")
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError):
        return None


def _parse_local(value: str | None) -> datetime | None:
    """Provider times are airport-local wall clocks. Seats.aero sometimes
    serialises a 'Z' suffix on what is still a local time — strip it."""
    if not value:
        return None
    text = str(value).strip().replace("Z", "").replace("z", "")
    for fmt in (None, "%Y-%m-%d %H:%M"):
        try:
            return (datetime.fromisoformat(text) if fmt is None
                    else datetime.strptime(text, fmt))
        except ValueError:
            continue
    return None


def local_instant(conn: sqlite3.Connection, iata: str, value: str | None) -> datetime | None:
    """Airport-local wall clock -> aware UTC-comparable instant."""
    naive = _parse_local(value)
    zone = _airport_zone(conn, iata)
    if naive is None or zone is None:
        return None
    return naive.replace(tzinfo=zone)


def tz_labels(conn: sqlite3.Connection, iata: str, value: str | None) -> dict[str, Any]:
    """{'abbr': 'CEST', 'offset': '+2', 'offset_hours': 2.0} for display."""
    naive = _parse_local(value)
    zone = _airport_zone(conn, iata)
    if naive is None or zone is None:
        return {"abbr": None, "offset": None, "offset_hours": None}
    aware = naive.replace(tzinfo=zone)
    offset = aware.utcoffset() or timedelta(0)
    hours = offset.total_seconds() / 3600
    sign = "+" if hours >= 0 else "-"
    magnitude = abs(hours)
    text = (f"{sign}{int(magnitude)}" if magnitude == int(magnitude)
            else f"{sign}{magnitude:g}")
    return {"abbr": aware.tzname(), "offset": f"UTC{text}", "offset_hours": hours}


def minutes_between(
    conn: sqlite3.Connection, arr_airport: str, arr_time: str | None,
    dep_airport: str, dep_time: str | None,
) -> int | None:
    arrive = local_instant(conn, arr_airport, arr_time)
    depart = local_instant(conn, dep_airport, dep_time)
    if arrive is None or depart is None:
        return None
    return int((depart - arrive).total_seconds() // 60)


# ------------------------------------------------------- provider adapters


def cash_options(payload: Mapping[str, Any], *, cabin: str) -> list[dict[str, Any]]:
    """Flatten a raw google_flights payload keeping per-segment detail the
    shared normaliser drops (operating carrier, also-sold-by, per-leg times,
    overnight/delay flags). Prices are dollars, verbatim."""
    options: list[dict[str, Any]] = []
    for bucket in ("best_flights", "other_flights"):
        for option in payload.get(bucket) or []:
            legs = option.get("flights") or []
            if not legs:
                continue
            segments = []
            for leg in legs:
                dep = leg.get("departure_airport") or {}
                arr = leg.get("arrival_airport") or {}
                segments.append({
                    "flight_number": leg.get("flight_number"),
                    "marketing_carrier": leg.get("airline"),
                    "operating_carrier": (leg.get("operated_by")
                                          or leg.get("airline")),
                    "also_sold_by": leg.get("ticket_also_sold_by") or [],
                    "dep_airport": dep.get("id"),
                    "dep_airport_name": dep.get("name"),
                    "dep_time_local": dep.get("time"),
                    "arr_airport": arr.get("id"),
                    "arr_airport_name": arr.get("name"),
                    "arr_time_local": arr.get("time"),
                    "aircraft": leg.get("airplane"),
                    "cabin": cabin,
                    "fare_class": None,  # SerpApi does not expose the booking class
                    "duration_min": leg.get("duration"),
                    "often_delayed": bool(leg.get("often_delayed_by_over_30_min")),
                    "overnight": bool(leg.get("overnight")),
                })
            price = option.get("price")
            options.append({
                "priced_as": "cash",
                "cabin": cabin,
                "price_dollars": float(price) if price is not None else None,
                "stops": max(0, len(legs) - 1),
                "duration_min": option.get("total_duration"),
                "segments": segments,
                "dep_time_local": segments[0]["dep_time_local"],
                "arr_time_local": segments[-1]["arr_time_local"],
                "origin": segments[0]["dep_airport"],
                "destination": segments[-1]["arr_airport"],
                "often_delayed": any(s["often_delayed"] for s in segments),
            })
    options = [o for o in options if o["price_dollars"] is not None]
    # Google's route price signal (may be absent — then None, never invented)
    level = (payload.get("price_insights") or {}).get("price_level") \
        if isinstance(payload.get("price_insights"), Mapping) else None
    for option in options:
        option["price_level"] = level
    options.sort(key=lambda o: (o["price_dollars"], o["stops"]))
    return options


def _award_segments(raw_trip: Mapping[str, Any], source: str,
                    fallback_cabin: str) -> list[dict[str, Any]]:
    def get(row, *names, default=None):
        for name in names:
            if name in row and row[name] not in (None, ""):
                return row[name]
        return default

    raw_segments = get(raw_trip, "AvailabilitySegments",
                       "availability_segments", "Segments", default=[]) or []
    if isinstance(raw_segments, Mapping):
        raw_segments = raw_segments.get("data") or []
    raw_segments = sorted(
        [s for s in raw_segments if isinstance(s, Mapping)],
        key=lambda s: get(s, "Order", "order", default=0) or 0)
    segments = []
    for seg in raw_segments:
        code = cabin_code(get(seg, "Cabin", "cabin")) or CABIN_TO_CODE.get(fallback_cabin)
        segments.append({
            "flight_number": get(seg, "FlightNumber", "flight_number"),
            "marketing_carrier": None,
            "operating_carrier": get(seg, "Carrier", "carrier"),
            "also_sold_by": [],
            "dep_airport": (get(seg, "OriginAirport", "origin_airport", "Origin") or "").upper() or None,
            "dep_time_local": get(seg, "DepartsAt", "departs_at"),
            "arr_airport": (get(seg, "DestinationAirport", "destination_airport", "Destination") or "").upper() or None,
            "arr_time_local": get(seg, "ArrivesAt", "arrives_at"),
            "aircraft": get(seg, "AircraftName", "AircraftCode", "aircraft"),
            "cabin": CODE_TO_CABIN.get(code, fallback_cabin),
            "fare_class": get(seg, "FareClass", "fare_class"),
            "duration_min": get(seg, "Duration", "duration"),
            # Seats.aero publishes no on-time data: n/a, never fabricated.
            "often_delayed": None,
            "overnight": None,
        })
    return segments


def _as_list(value: Any) -> list:
    if value in (None, ""):
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [part.strip() for part in str(value).split(",") if part.strip()]


def _trip_option(trip: Mapping[str, Any], source: str) -> dict[str, Any] | None:
    """One Seats.aero AvailabilityTrip -> an option row.

    The /search?include_trips shape is trip-level: overall DepartsAt/ArrivesAt,
    a Connections airport list, parallel FlightNumbers/Aircraft/FareClasses
    lists — but NO per-segment times. Segments are synthesised on the airport
    path with unknown intermediate times (— in the UI, never fabricated);
    full per-segment times come from the /trips lazy fetch in the drawer.
    Taxes cross cents->dollars HERE, exactly once."""
    cabin = str(trip.get("Cabin") or "").lower()
    miles = trip.get("MileageCost")
    if not cabin or miles in (None, 0, ""):
        return None
    origin = str(trip.get("OriginAirport") or "").upper()
    destination = str(trip.get("DestinationAirport") or "").upper()
    connections = [str(c).upper() for c in _as_list(trip.get("Connections"))]
    path = [origin, *connections, destination]
    flights = _as_list(trip.get("FlightNumbers"))
    aircraft = _as_list(trip.get("Aircraft"))
    fares = _as_list(trip.get("FareClasses"))
    carriers = _as_list(trip.get("Carriers"))
    departs = trip.get("DepartsAt")
    arrives = trip.get("ArrivesAt")
    taxes_face, taxes_known = taxes_from_api(trip.get("TotalTaxes"), source)
    # FX at the same edge as cents->dollars, exactly once (platform rule):
    # taxes_dollars is USD downstream; native amount/currency kept for display.
    from app import fx
    converted = fx.to_usd(taxes_face, trip.get("TaxesCurrency"))
    taxes = converted["usd"]
    segments = []
    for index in range(max(1, len(path) - 1)):
        segments.append({
            "flight_number": flights[index] if index < len(flights) else None,
            "marketing_carrier": carriers[index] if index < len(carriers)
                else (carriers[0] if carriers else None),
            "operating_carrier": None,
            "also_sold_by": [],
            "dep_airport": path[index] if index < len(path) else None,
            "dep_time_local": departs if index == 0 else None,
            "arr_airport": path[index + 1] if index + 1 < len(path) else destination,
            "arr_time_local": arrives if index == max(0, len(path) - 2) else None,
            "aircraft": aircraft[index] if index < len(aircraft)
                else (aircraft[0] if aircraft else None),
            "cabin": cabin,
            "fare_class": fares[index] if index < len(fares)
                else (fares[0] if fares else None),
            "duration_min": None,
            # Seats.aero publishes no on-time data: n/a, never fabricated.
            "often_delayed": None,
            "overnight": None,
        })
    return {
        "priced_as": "award",
        "source": source,
        "cabin": cabin,
        "fare_class": ",".join(fares) or None,
        "miles": int(miles),
        "taxes_dollars": taxes,               # USD (face only when unconvertible)
        "taxes_native": converted["native"],
        "taxes_currency": converted["currency"],
        "fx_rate": converted["rate"],
        "fx_converted": converted["converted"],
        "taxes_known": taxes_known,
        "remaining_seats": trip.get("RemainingSeats"),
        "stops": trip.get("Stops") if trip.get("Stops") is not None else len(connections),
        "segments": segments,
        "dep_time_local": departs,
        "arr_time_local": arrives,
        "origin": origin,
        "destination": destination,
        "airlines": ", ".join(dict.fromkeys(carriers)) or None,
        "flight_numbers": ", ".join(flights) or None,
        "duration_min": trip.get("TotalDuration"),
        "seatsaero_availability_id": trip.get("AvailabilityID"),
        "seatsaero_trip_id": trip.get("ID"),
    }


def award_options(items: Iterable[Mapping[str, Any]], *,
                  cabins: Sequence[str]) -> list[dict[str, Any]]:
    """Award options from raw Seats.aero search items, cheapest first.

    Prefers trip-granular AvailabilityTrips (real itineraries with stops and
    fare classes). Falls back to route-summary per-cabin fields when a source
    returns no trips. Everything downstream of here is dollars."""
    wanted = {c for c in cabins if c in CABIN_ORDER}
    out: list[dict[str, Any]] = []
    for item in items:
        source = str(item.get("Source") or item.get("source") or "").lower()
        trips = [t for t in (item.get("AvailabilityTrips") or [])
                 if isinstance(t, Mapping)]
        found_cabins: set[str] = set()
        for trip in trips:
            option = _trip_option(trip, source)
            if option and option["cabin"] in wanted:
                out.append(option)
                found_cabins.add(option["cabin"])
        # Route-summary fallback for cabins with availability but no trips.
        for cabin in wanted - found_cabins:
            code = CABIN_TO_CODE[cabin]
            if not item.get(f"{code}Available"):
                continue
            miles = item.get(f"{code}MileageCost")
            if not miles:
                continue
            taxes_face, taxes_known = taxes_from_api(item.get(f"{code}TotalTaxes"), source)
            from app import fx
            converted = fx.to_usd(taxes_face, item.get("TaxesCurrency"))
            taxes = converted["usd"]
            route = item.get("Route") if isinstance(item.get("Route"), Mapping) else {}
            origin = str(item.get("OriginAirport")
                         or route.get("OriginAirport") or "").upper()
            destination = str(item.get("DestinationAirport")
                              or route.get("DestinationAirport") or "").upper()
            out.append({
                "priced_as": "award", "source": source, "cabin": cabin,
                "fare_class": None, "miles": int(miles),
                "taxes_dollars": taxes, "taxes_known": taxes_known,
                "taxes_native": converted["native"],
                "taxes_currency": converted["currency"],
                "fx_rate": converted["rate"],
                "fx_converted": converted["converted"],
                "remaining_seats": item.get(f"{code}RemainingSeats"),
                # No itinerary detail: direct means 0 stops, anything else is
                # at least 1 — never undercount the compounding total.
                "stops": 0 if item.get(f"{code}Direct") else 1,
                "segments": [], "dep_time_local": None, "arr_time_local": None,
                "origin": origin, "destination": destination,
                "airlines": item.get(f"{code}Airlines"),
                "flight_numbers": None, "duration_min": None,
                "seatsaero_availability_id": item.get("ID"),
                "seatsaero_trip_id": None,
            })
    out.sort(key=lambda o: (o["miles"],
                            o["taxes_dollars"] if o["taxes_dollars"] is not None else math.inf))
    return out


# ----------------------------------------------------------- connection


def classify_connection(
    conn: sqlite3.Connection, *, position_option: Mapping[str, Any],
    trunk_option: Mapping[str, Any], hub: str,
) -> dict[str, Any] | None:
    """The connection block: minutes, same/cross airport, threshold basis,
    self-transfer (always — separate tickets), compound escalation."""
    arr_airport = position_option.get("destination") or hub
    dep_airport = trunk_option.get("origin") or hub
    minutes = minutes_between(
        conn, arr_airport, position_option.get("arr_time_local"),
        dep_airport, trunk_option.get("dep_time_local"))
    if minutes is None or minutes < CONNECTION_MINIMUM_MIN:
        return None

    cross_airport = arr_airport != dep_airport
    if cross_airport and not same_metro(arr_airport, dep_airport):
        return None  # not a connectable pair at all

    # Threshold basis: intra-Schengen or same-country arrivals skip border
    # control at the hub -> domestic threshold; everything else international.
    pos_origin = position_option.get("origin") or ""
    schengen = schengen_airports()
    intra_schengen = pos_origin in schengen and arr_airport in schengen
    origin_country = (refdata.resolve_airport(conn, pos_origin) or {}).get("country")
    hub_country = (refdata.resolve_airport(conn, arr_airport) or {}).get("country")
    domestic_like = intra_schengen or (
        origin_country is not None and origin_country == hub_country)
    threshold = TIGHT_DOMESTIC_MIN if domestic_like else TIGHT_INTERNATIONAL_MIN

    tight = minutes < threshold
    risk = minutes < CONNECTION_RISK_MIN
    often_delayed = bool(position_option.get("often_delayed"))
    compound = often_delayed and tight  # self-transfer is always true here
    if cross_airport:
        tight = True  # an airport change is never a comfortable connection
    level = ("compound" if compound else
             "risk" if risk else
             "tight" if tight or cross_airport else "ok")
    return {
        "minutes": minutes,
        "label": duration_label(minutes),
        "airport": arr_airport,
        "to_airport": dep_airport,
        "cross_airport": cross_airport,
        "self_transfer": True,
        "threshold_min": threshold,
        "threshold_basis": ("domestic/Schengen" if domestic_like else "international"),
        "position_often_delayed": often_delayed,
        "risk_level": level,
    }


# ------------------------------------------------------------- valuation


def user_cpp_value(conn: sqlite3.Connection, program: str) -> dict[str, Any]:
    """cents-per-point the user assigns to a program's miles: personal
    redemption median when the sample is big enough, else the global default.
    The basis is labelled everywhere it is displayed."""
    settings = config.load_settings()
    valuation = settings.get("valuation", {})
    default = float(valuation.get("default_cpp", 1.5))
    threshold = int(valuation.get("personal_threshold_min_redemptions", 5))
    personal, count = _personal_median(conn, program)
    if personal is not None and count >= threshold:
        return {"cpp": float(personal), "basis": "personal_median", "sample": count}
    return {"cpp": default, "basis": "default", "sample": count}


def leg_cost_dollars(leg: Mapping[str, Any]) -> float | None:
    """dollars-equivalent of one leg (PRD §5): cash at face; award at
    miles x user_cpp + taxes. Used for ranking, never for out-of-pocket."""
    cost = leg.get("cost") or {}
    if leg.get("priced_as") == "cash":
        return cost.get("cash_dollars")
    miles = cost.get("miles")
    cpp = (cost.get("valuation") or {}).get("cpp")
    if miles is None or cpp is None:
        return None
    taxes = cost.get("taxes_dollars") or 0.0
    return miles * cpp / 100.0 + taxes


def out_of_pocket(legs: Sequence[Mapping[str, Any]]) -> tuple[float, float, float, int]:
    """(cash, fees, total_dollars_spent, miles) — miles NEVER dollarised here."""
    cash = fees = 0.0
    miles = 0
    for leg in legs:
        cost = leg.get("cost") or {}
        if leg.get("priced_as") == "cash":
            cash += cost.get("cash_dollars") or 0.0
        else:
            fees += cost.get("taxes_dollars") or 0.0
            miles += cost.get("miles") or 0
    return round(cash, 2), round(fees, 2), round(cash + fees, 2), miles


# ------------------------------------------------------------- assembly


def _leg_totals(conn: sqlite3.Connection, option: Mapping[str, Any]) -> dict[str, Any]:
    dep = local_instant(conn, option.get("origin") or "", option.get("dep_time_local"))
    arr = local_instant(conn, option.get("destination") or "", option.get("arr_time_local"))
    elapsed = None
    if dep and arr:
        elapsed = int((arr - dep).total_seconds() // 60)
    in_air = option.get("duration_min")
    if in_air is None and option.get("segments"):
        known = [s.get("duration_min") for s in option["segments"]]
        in_air = sum(k for k in known if k) or None
    return {"elapsed_min": elapsed, "in_air_min": in_air}


def build_leg(
    conn: sqlite3.Connection, *, role: str, option: Mapping[str, Any],
    comparable_cash: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One Journey leg per the Trips spec. comparable_cash is a same-route,
    SAME-CABIN cash option used for the award leg's cpp — cabin-matching is
    enforced here, not trusted from the caller."""
    priced_as = option["priced_as"]
    segments = []
    for seg in option.get("segments") or []:
        dep_tz = tz_labels(conn, seg.get("dep_airport") or "", seg.get("dep_time_local"))
        arr_tz = tz_labels(conn, seg.get("arr_airport") or "", seg.get("arr_time_local"))
        segments.append({
            **seg,
            "dep_tz": dep_tz,
            "arr_tz": arr_tz,
            "aerolopa_url": aerolopa_url(seg.get("flight_number"),
                                         seg.get("operating_carrier"),
                                         seg.get("aircraft")),
        })
    if priced_as == "cash":
        cost: dict[str, Any] = {"cash_dollars": option.get("price_dollars"),
                                "price_level": option.get("price_level")}
    else:
        program = option.get("source") or ""
        valuation = user_cpp_value(conn, program)
        cpp = None
        if (comparable_cash is not None
                and comparable_cash.get("cabin") == option.get("cabin")):
            cpp = cents_per_point(
                comparable_cash.get("price_dollars"),
                option.get("taxes_dollars"),
                option.get("miles"),
                bool(option.get("taxes_known")),
            )
        cost = {
            "miles": option.get("miles"),
            "taxes_dollars": option.get("taxes_dollars"),   # USD (platform rule)
            "taxes_native": option.get("taxes_native"),
            "taxes_currency": option.get("taxes_currency") or "USD",
            "fx_rate": option.get("fx_rate"),
            "fx_converted": option.get("fx_converted", True),
            "taxes_known": bool(option.get("taxes_known")),
            "program": program,
            "availability_id": option.get("seatsaero_availability_id"),
            "trip_id": option.get("seatsaero_trip_id"),
            "remaining_seats": option.get("remaining_seats"),
            "cpp": cpp,
            "cpp_cabin": option.get("cabin") if cpp is not None else None,
            "comparable_cash_dollars": (comparable_cash or {}).get("price_dollars")
                if cpp is not None else None,
            "valuation": valuation,
        }
    leg = {
        "role": role,
        "priced_as": priced_as,
        "cabin": option.get("cabin"),
        "origin": option.get("origin"),
        "destination": option.get("destination"),
        "dep_time_local": option.get("dep_time_local"),
        "arr_time_local": option.get("arr_time_local"),
        "segments": segments,
        "cost": cost,
        "leg_stops": option.get("stops") or 0,
        "often_delayed": option.get("often_delayed"),
        **_leg_totals(conn, option),
    }
    return leg


def assemble_journey(
    conn: sqlite3.Connection, *, origin: str, destination: str, date: str,
    hub: str, position_option: Mapping[str, Any], trunk_option: Mapping[str, Any],
    comparable_trunk_cash: Mapping[str, Any] | None,
    comparable_position_cash: Mapping[str, Any] | None,
    all_cash_baseline: float | None,
    baseline_cabin: str | None = None,
) -> dict[str, Any] | None:
    """One complete journey, or None when the pair cannot connect."""
    connection = classify_connection(
        conn, position_option=position_option, trunk_option=trunk_option, hub=hub)
    if connection is None:
        return None
    position = build_leg(conn, role="positioning", option=position_option,
                         comparable_cash=comparable_position_cash)
    trunk = build_leg(conn, role="trunk", option=trunk_option,
                      comparable_cash=comparable_trunk_cash)
    legs = [position, trunk]

    # The all-cash baseline behind value_saved / blended cpp must be the SAME
    # cabin as the journey (its trunk cabin — the long-haul is the journey's
    # cabin). One baseline is searched per solve, in the lowest selected
    # trunk cabin; a journey assembled in a HIGHER cabin (business+first
    # selection, award lands in first) must not be compared against it —
    # better no number than a wrong one (v1.0.1 ★ cabin-match rule).
    if (all_cash_baseline is not None and baseline_cabin is not None
            and trunk.get("cabin") != baseline_cabin):
        all_cash_baseline = None

    # Stops compound: positioning stops + trunk stops + the connection itself.
    total_stops = (position["leg_stops"] + trunk["leg_stops"] + 1)

    cash, fees, pocket, miles = out_of_pocket(legs)
    equiv_parts = [leg_cost_dollars(leg) for leg in legs]
    dollars_equiv = (round(sum(equiv_parts), 2)
                     if all(p is not None for p in equiv_parts) else None)
    # Two "saved" numbers on purpose. value_saved (display, and the scale
    # blended cpp shares with per-leg cpp) is dollars you did not spend vs
    # the all-cash alternative. value_saved_ranked credits miles at the
    # user's valuation (PRD §5) and is the by-value SORT key only — showing
    # it as cpp would put blended and per-leg cpp on different scales.
    value_saved = (round(all_cash_baseline - pocket, 2)
                   if all_cash_baseline is not None else None)
    value_saved_ranked = (round(all_cash_baseline - dollars_equiv, 2)
                          if all_cash_baseline is not None and dollars_equiv is not None
                          else None)
    blended_cpp = None
    if miles and value_saved is not None:
        blended_cpp = round(value_saved / miles * 100, 2)

    dep = local_instant(conn, origin, position_option.get("dep_time_local"))
    arr = local_instant(conn, trunk_option.get("destination") or destination,
                        trunk_option.get("arr_time_local"))
    elapsed = int((arr - dep).total_seconds() // 60) if dep and arr else None
    in_air = None
    if position.get("in_air_min") is not None and trunk.get("in_air_min") is not None:
        in_air = position["in_air_min"] + trunk["in_air_min"]
    on_ground = (elapsed - in_air) if elapsed is not None and in_air is not None else None

    identity = json.dumps({
        "hub": hub, "pos": position_option.get("dep_time_local"),
        "pos_price": position_option.get("price_dollars") or position_option.get("miles"),
        "trunk": trunk_option.get("dep_time_local"),
        "trunk_program": trunk_option.get("source"),
        "modes": (position["priced_as"], trunk["priced_as"]),
    }, sort_keys=True, default=str)
    journey = {
        "id": "j_" + hashlib.sha256(identity.encode()).hexdigest()[:12],
        "origin": origin,
        "destination": destination,
        "date": date,
        "hub": hub,
        "legs": legs,
        "connection": connection,
        "totals": {
            "out_of_pocket": pocket,
            "cash_dollars": cash,
            "fees_dollars": fees,
            "miles_used": miles,
            "dollars_equiv": dollars_equiv,
            "value_saved": value_saved,
            "value_saved_ranked": value_saved_ranked,
            "blended_cpp": blended_cpp,
            "all_cash_baseline": all_cash_baseline,
            "baseline_cabin": baseline_cabin if all_cash_baseline is not None else None,
            "total_stops": total_stops,
            "stop_breakdown": {
                "position": position["leg_stops"],
                "connection": 1,
                "trunk": trunk["leg_stops"],
            },
            "elapsed_min": elapsed,
            "in_air_min": in_air,
            "on_ground_min": on_ground,
        },
    }
    return journey


def pick_positioning(
    options: Sequence[Mapping[str, Any]], trunk_option: Mapping[str, Any],
    conn: sqlite3.Connection, hub: str,
) -> Mapping[str, Any] | None:
    """Cheapest positioning option that actually makes the trunk connection."""
    viable = []
    for option in options:
        connection = classify_connection(
            conn, position_option=option, trunk_option=trunk_option, hub=hub)
        if connection is not None:
            viable.append((option, connection["minutes"]))
    if not viable:
        return None
    def price(entry):
        option = entry[0]
        if option["priced_as"] == "cash":
            return option.get("price_dollars") or math.inf
        return (option.get("taxes_dollars") or 0)  # award positioning: fees only
    viable.sort(key=lambda entry: (price(entry), -entry[1]))
    return viable[0][0]


def rank(journeys: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """out_of_pocket: ascending dollars actually spent, miles as tiebreak
    (never dollarised into the key). by_value: descending value_saved_ranked
    (miles credited at the user's valuation, PRD §5)."""
    if mode == "by_value":
        return sorted(journeys, key=lambda j: -(j["totals"]["value_saved_ranked"]
                                                if j["totals"]["value_saved_ranked"] is not None
                                                else -math.inf))
    return sorted(journeys, key=lambda j: (j["totals"]["out_of_pocket"],
                                           j["totals"]["miles_used"]))


# ------------------------------------------------------------- misc stubs


def aerolopa_url(flight_number: str | None, operating_carrier: str | None,
                 aircraft: str | None) -> str | None:
    """Deep-link to the aeroLOPA seat map for a segment's sub-fleet.

    Deep links come only from combinations proven to resolve (v1.4 item 3):
    the per-carrier overrides, then generic type slugs gated on
    AEROLOPA_VERIFIED. Anything else on a covered carrier gets the carrier
    index (itself verified); a carrier absent from AEROLOPA_CARRIERS
    returns None — aerolopa.com 404s unknown carrier paths, and a dead
    link is the same defect class as an inert control (I16): honest
    absence over a constructed URL. Carrier code comes from the flight
    number prefix.
    """
    code = None
    text = (flight_number or "").strip().upper().replace(" ", "")
    if len(text) >= 3 and text[:2].isalnum() and not text[:2].isdigit():
        code = text[:2]
    if not code and operating_carrier and len(operating_carrier) == 2:
        code = operating_carrier.upper()
    cc = (code or "").lower()
    if not cc or cc not in AEROLOPA_CARRIERS:
        return None
    base = f"https://www.aerolopa.com/{cc}"
    kind = str(aircraft or "")
    for needle, slug in AEROLOPA_CARRIER_TYPES.get(cc, ()):
        if needle.lower() in kind.lower():
            return f"{base}-{slug}"
    for needle, slug in AEROLOPA_TYPES:
        if slug and kind and needle.lower() in kind.lower() \
                and f"{cc}-{slug}" in AEROLOPA_VERIFIED:
            return f"{base}-{slug}"
    return base


def release_note(program: str) -> str | None:
    return RELEASE_NOTES.get((program or "").lower())


# ======================================================================
# RouteMaxx 2.0 — bidirectional hub model.
#
# Two independently-searched hub categories (departure hubs near the
# origin, arrival hubs near the destination) and four journey shapes:
# direct, departure-hub, arrival-hub, both-ends. Legs are configured by
# ROLE (long-haul vs connector), and the long-haul in an assembled
# journey is the leg spanning the greatest great-circle distance.
#
# Everything below is deterministic and testable without HTTP; the 1.x
# functions above stay untouched (old endpoints and saved-option refresh
# still run through them).
# ======================================================================

SHAPE_DIRECT = "direct"
SHAPE_DEP = "dep"          # O → [D] → X, long-haul second
SHAPE_ARR = "arr"          # O → [A] → X, long-haul first
SHAPE_BOTH = "both"        # O → [D] → [A] → X, long-haul middle

# 2.1 A1 (coverage over quota): both-ends pairs are NEVER capped by
# default — every viable (D, A) pair is evaluated. A cap exists only as
# an opt-in request parameter.

HUB_TIER1_COUNT = 8        # chips shown by default; the rest is "wider"
HUB_LIMIT = 18             # total candidates returned per category


def hub_candidates_for(
    conn: sqlite3.Connection, anchor: str, *,
    exclude: frozenset[str] | set[str] = frozenset(),
    limit: int = HUB_LIMIT, preselect: int = 5, tier1: int = HUB_TIER1_COUNT,
) -> dict[str, Any]:
    """Ranked gateway candidates anchored to ANY airport (2.0).

    Same machinery as 1.x hub_candidates — the anchor continent's gateway
    list ranked by great-circle distance from the anchor — but the anchor
    can be the origin (departure hubs) or the destination (arrival hubs),
    and the exclusion set is supplied by the caller (origin, destination,
    and metro-mates of BOTH are excluded from both categories).
    Candidates beyond `tier1` carry tier=2 — the "⋮ wider" reveal."""
    anchor = (anchor or "").upper()
    continent = continent_of(conn, anchor)
    if not continent:
        return {"anchor": anchor, "continent": None, "hubs": []}
    rows = []
    for hub in gateways().get(continent, []):
        if hub in exclude:
            continue
        km = refdata.distance_km(conn, anchor, hub)
        if km is None:
            continue
        airport = refdata.resolve_airport(conn, hub) or {}
        est = positioning_minutes_estimate(km)
        rows.append({
            "iata": hub,
            "city": airport.get("city"),
            "name": airport.get("name"),
            "distance_km": round(km),
            "est_minutes": est,
            "est_label": duration_label(est),
            "gateway": True,
        })
    rows.sort(key=lambda r: r["distance_km"])
    rows = rows[:limit]
    for index, row in enumerate(rows):
        row["preselected"] = index < preselect
        row["tier"] = 1 if index < tier1 else 2
    return {"anchor": anchor, "continent": continent, "hubs": rows}


def hub_exclusions(conn: sqlite3.Connection, origin: str, destination: str | None) -> frozenset[str]:
    """Origin, destination, and every metro-mate of either (A6)."""
    out: set[str] = set()
    for endpoint in (origin, destination):
        code = (endpoint or "").upper()
        if not code:
            continue
        out |= set(metro_of(code) or {code})
        out.add(code)
    return frozenset(out)


def hub_categories(
    conn: sqlite3.Connection, origin: str, destination: str | None,
) -> dict[str, Any]:
    """Both 2.0 hub categories in one shot.

    Departure hubs anchor to the origin; arrival hubs anchor to the
    DESTINATION (the whole point of 2.0). Either endpoint may be missing —
    the corresponding category comes back empty, so departure hubs can
    populate the moment the origin resolves."""
    exclude = hub_exclusions(conn, origin, destination)
    departure = (hub_candidates_for(conn, origin, exclude=exclude)
                 if origin else {"anchor": None, "continent": None, "hubs": []})
    arrival = (hub_candidates_for(conn, destination, exclude=exclude)
               if destination else {"anchor": None, "continent": None, "hubs": []})
    return {"departure": departure, "arrival": arrival}


def permitted_shapes(max_total_stops: int, *, use_dep: bool, use_arr: bool) -> list[str]:
    """★ The stop budget governs which shapes ASSEMBLE (PRD §2.3).

    0 → direct only. 1 → one hub from either category, never both.
    2+ → one from each category permitted. Category toggles narrow it."""
    shapes = [SHAPE_DIRECT]
    if max_total_stops >= 1:
        if use_dep:
            shapes.append(SHAPE_DEP)
        if use_arr:
            shapes.append(SHAPE_ARR)
    if max_total_stops >= 2 and use_dep and use_arr:
        shapes.append(SHAPE_BOTH)
    return shapes


def both_ends_pairs(
    dep_hubs: Sequence[str], arr_hubs: Sequence[str],
    *, cap: int | None = None,
) -> dict[str, Any]:
    """★ Every viable (D, A) pair, in combined-rank order (2.1 A1).

    The hub lists arrive in ranked order (proximity + gateway status), so
    the pair rank is the sum of the two indices; ties prefer the more
    balanced pair. ALL pairs are evaluated by default — a skipped pair can
    hide the best journey, and the saving is ~3% of a day's quota. A cap
    is opt-in only; when one applies, the skipped count is REPORTED."""
    scored = []
    for i, dep in enumerate(dep_hubs):
        for j, arr in enumerate(arr_hubs):
            if dep == arr:
                continue  # one airport can't be both hubs of one journey
            scored.append(((i + j, max(i, j), i), (dep, arr)))
    scored.sort(key=lambda entry: entry[0])
    pairs = [pair for _, pair in scored]
    if cap is not None:
        pairs = pairs[:max(0, cap)]
    return {
        "pairs": pairs,
        "total": len(scored),
        "considered": len(pairs),
        "skipped": max(0, len(scored) - len(pairs)),
        "cap": cap,
        "complete": len(pairs) == len(scored),
    }


def pick_connector(
    options: Sequence[Mapping[str, Any]], fixed_option: Mapping[str, Any],
    conn: sqlite3.Connection, hub: str, *, side: str,
) -> Mapping[str, Any] | None:
    """Cheapest connector that actually makes the junction work.

    side='before': connector arrives at the hub, fixed long-haul departs
    (1.x pick_positioning). side='after': fixed long-haul arrives, the
    connector departs the hub afterwards (the 2.0 arrival hop)."""
    viable = []
    for option in options:
        if side == "before":
            connection = classify_connection(
                conn, position_option=option, trunk_option=fixed_option, hub=hub)
        else:
            connection = classify_connection(
                conn, position_option=fixed_option, trunk_option=option, hub=hub)
        if connection is not None:
            viable.append((option, connection["minutes"]))
    if not viable:
        return None

    def price(entry):
        option = entry[0]
        if option["priced_as"] == "cash":
            return option.get("price_dollars") or math.inf
        return option.get("taxes_dollars") or 0  # award connector: fees only

    viable.sort(key=lambda entry: (price(entry), -entry[1]))
    return viable[0][0]


def long_haul_index(conn: sqlite3.Connection,
                    options: Sequence[Mapping[str, Any]]) -> int:
    """★ Role by distance, not position (PRD §3): the leg spanning the
    greatest great-circle distance is the long-haul. Falls back to the
    longest in-air duration when a coordinate is missing."""
    best_index, best_km = 0, -1.0
    for index, option in enumerate(options):
        km = refdata.distance_km(conn, option.get("origin") or "",
                                 option.get("destination") or "")
        if km is None:
            duration = option.get("duration_min") or 0
            km = duration * 13.0  # rough cruise km/min — ordering only
        if km > best_km:
            best_index, best_km = index, km
    return best_index


def assemble_journey2(
    conn: sqlite3.Connection, *, origin: str, destination: str, date: str,
    shape: str, dep_hub: str | None, arr_hub: str | None,
    leg_options: Sequence[Mapping[str, Any]],
    comparable_cash: Sequence[Mapping[str, Any] | None] | None = None,
    all_cash_baseline: float | None = None,
    baseline_cabin: str | None = None,
) -> dict[str, Any] | None:
    """One 2.0 journey from 1–3 already-picked options, or None when a
    junction cannot connect. Legs are role-tagged by distance; stops
    compound across every leg AND every hub junction; the v1.0.1 cost
    rules (cabin-matched baseline, honest stops) are enforced here."""
    junction_hubs = {SHAPE_DIRECT: [], SHAPE_DEP: [dep_hub],
                     SHAPE_ARR: [arr_hub], SHAPE_BOTH: [dep_hub, arr_hub]}[shape]
    if len(junction_hubs) != len(leg_options) - 1:
        return None

    connections: list[dict[str, Any]] = []
    for index, hub in enumerate(junction_hubs):
        connection = classify_connection(
            conn, position_option=leg_options[index],
            trunk_option=leg_options[index + 1], hub=hub or "")
        if connection is None:
            return None
        connections.append(connection)

    lh_index = long_haul_index(conn, leg_options)
    comparables = list(comparable_cash or [None] * len(leg_options))
    legs = []
    for index, option in enumerate(leg_options):
        role = "long_haul" if index == lh_index else "connector"
        leg = build_leg(conn, role=role, option=option,
                        comparable_cash=comparables[index])
        if role == "connector":
            leg["hop_end"] = "departure" if index < lh_index else "arrival"
        legs.append(leg)

    # ★ Cabin-matched baseline: the journey's cabin is its long-haul cabin;
    # a mismatched baseline is DROPPED, never shown wrong (v1.0.1).
    journey_cabin = legs[lh_index].get("cabin")
    if (all_cash_baseline is not None and baseline_cabin is not None
            and journey_cabin != baseline_cabin):
        all_cash_baseline = None

    # ★ Honest compounding: every leg's internal stops + every junction.
    total_stops = sum(leg["leg_stops"] for leg in legs) + len(connections)

    cash, fees, pocket, miles = out_of_pocket(legs)
    equiv_parts = [leg_cost_dollars(leg) for leg in legs]
    dollars_equiv = (round(sum(equiv_parts), 2)
                     if all(p is not None for p in equiv_parts) else None)
    value_saved = (round(all_cash_baseline - pocket, 2)
                   if all_cash_baseline is not None else None)
    value_saved_ranked = (round(all_cash_baseline - dollars_equiv, 2)
                          if all_cash_baseline is not None and dollars_equiv is not None
                          else None)
    blended_cpp = None
    if miles and value_saved is not None:
        blended_cpp = round(value_saved / miles * 100, 2)

    first, last = leg_options[0], leg_options[-1]
    dep = local_instant(conn, first.get("origin") or origin,
                        first.get("dep_time_local"))
    arr = local_instant(conn, last.get("destination") or destination,
                        last.get("arr_time_local"))
    elapsed = int((arr - dep).total_seconds() // 60) if dep and arr else None
    in_air_parts = [leg.get("in_air_min") for leg in legs]
    in_air = sum(p for p in in_air_parts if p is not None) \
        if all(p is not None for p in in_air_parts) else None
    on_ground = (elapsed - in_air) if elapsed is not None and in_air is not None else None

    identity = json.dumps({
        "shape": shape, "dep_hub": dep_hub, "arr_hub": arr_hub,
        "deps": [o.get("dep_time_local") for o in leg_options],
        "prices": [o.get("price_dollars") or o.get("miles") for o in leg_options],
        "programs": [o.get("source") for o in leg_options],
        "modes": [leg["priced_as"] for leg in legs],
    }, sort_keys=True, default=str)
    return {
        "id": "j2_" + hashlib.sha256(identity.encode()).hexdigest()[:12],
        "origin": origin,
        "destination": destination,
        "date": date,
        "shape": shape,
        "hubs": {"dep": dep_hub, "arr": arr_hub},
        # legacy compat (saved-option summaries, 1.x readers):
        "hub": "+".join(h for h in (dep_hub, arr_hub) if h) or None,
        "legs": legs,
        "connections": connections,
        "connection": connections[0] if connections else None,
        "totals": {
            "out_of_pocket": pocket,
            "cash_dollars": cash,
            "fees_dollars": fees,
            "miles_used": miles,
            "dollars_equiv": dollars_equiv,
            "value_saved": value_saved,
            "value_saved_ranked": value_saved_ranked,
            "blended_cpp": blended_cpp,
            "all_cash_baseline": all_cash_baseline,
            "baseline_cabin": baseline_cabin if all_cash_baseline is not None else None,
            "total_stops": total_stops,
            "stop_parts": {
                "legs": [leg["leg_stops"] for leg in legs],
                "connections": len(connections),
            },
            # legacy 2-leg breakdown shape, best-effort:
            "stop_breakdown": {
                "position": legs[0]["leg_stops"] if len(legs) > 1 else 0,
                "connection": len(connections),
                "trunk": legs[-1]["leg_stops"],
            },
            "elapsed_min": elapsed,
            "in_air_min": in_air,
            "on_ground_min": on_ground,
        },
    }
