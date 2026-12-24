"""Award normalisation, storage, local queries, and scheduled-job primitives."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import median
from typing import Any, Callable, Iterable, Mapping, Sequence

from .schema import ensure_schema
from .seatsaero import (
    QuotaBackoff,
    SeatsAeroClient,
    SeatsAeroDisabled,
    UNKNOWN_TAX_SOURCES,
    response_items,
)


CABINS = {
    "Y": ("Y", "economy", "Economy"),
    "W": ("W", "premium", "Premium"),
    "J": ("J", "business", "Business"),
    "F": ("F", "first", "First"),
}
CABIN_ALIASES = {
    alias.lower(): code
    for code, aliases in CABINS.items()
    for alias in aliases
}
PROGRAM_ALIASES = {
    "united": ("united", "ua"),
    "lifemiles": ("lifemiles", "avianca"),
    "singapore": ("singapore", "krisflyer"),
    "turkish": ("turkish",),
    "aeroplan": ("aeroplan",),
    "lufthansa": ("lufthansa", "miles & more"),
}
# §3 coverage: every Seats.aero program the PRD names (24), plus lifemiles
# which predates this bundle in local config and stays enabled.
ALL_PROGRAMS = (
    "aeromexico", "aeroplan", "alaska", "american", "azul", "copa", "delta",
    "emirates", "ethiopian", "etihad", "finnair", "flyingblue", "gol",
    "jetblue", "lifemiles", "lufthansa", "qantas", "qatar", "sas", "saudia",
    "singapore", "turkish", "united", "virginatlantic", "virginaustralia",
)

# §2 canonical award order: miles ascending, then KNOWN fees ascending.
# Unknown taxes are not zero — they sort after every known fee at the same
# mileage. Source last, purely for determinism. Every SQL selection of a
# "best" award must use this exact clause; every Python selection must use
# award_sort_key. 40k+$6 beats 40k+$80, always.
def award_order_sql(alias: str = "") -> str:
    """The canonical clause, with an optional table alias for joined queries
    where bare column names would be ambiguous (e.g. snapshots.source)."""
    a = f"{alias}." if alias else ""
    return (f"{a}mileage_cost, CASE WHEN {a}taxes_known=1 THEN 0 ELSE 1 END, "
            f"{a}total_taxes, {a}source")


AWARD_ORDER_SQL = award_order_sql()

NO_SEAT_COUNT_SOURCES = frozenset({
    "american", "emirates", "qantas", "connectmiles", "qatar", "turkish", "singapore",
})
EUROPE_COUNTRIES = frozenset({
    "Albania", "Andorra", "Austria", "Belarus", "Belgium", "Bosnia and Herzegovina",
    "Bulgaria", "Croatia", "Cyprus", "Czech Republic", "Czechia", "Denmark", "Estonia",
    "Finland", "France", "Germany", "Greece", "Hungary", "Iceland", "Ireland", "Italy",
    "Kosovo", "Latvia", "Liechtenstein", "Lithuania", "Luxembourg", "Malta", "Moldova",
    "Monaco", "Montenegro", "Netherlands", "North Macedonia", "Norway", "Poland",
    "Portugal", "Romania", "Russia", "San Marino", "Serbia", "Slovakia", "Slovenia",
    "Spain", "Sweden", "Switzerland", "Turkey", "Ukraine", "United Kingdom", "Vatican City",
})


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get(row: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in row:
            return row[key]
    lowered = {str(key).lower(): value for key, value in row.items()}
    for key in keys:
        if key.lower() in lowered:
            return lowered[key.lower()]
    return default


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"true", "1", "yes", "available"}


def cabin_code(value: Any) -> str | None:
    return CABIN_ALIASES.get(str(value or "").strip().lower())


def taxes_from_api(raw: Any, source: str) -> tuple[float | None, bool]:
    """Convert the Partner API's cents to dollars exactly once.

    A missing tax value is unknown for every source.  Turkish and Singapore
    are always unknown, even if the API happens to serialize a zero.
    """

    if source.lower() in UNKNOWN_TAX_SOURCES or raw is None or raw == "":
        return None, False
    try:
        dollars = (Decimal(str(raw)) / Decimal("100")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None, False
    return float(dollars), True


def _list_text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, Sequence):
        return json.dumps(list(value), separators=(",", ":"))
    return str(value)


def _trip_rows(value: Any) -> list[Mapping[str, Any]]:
    """Accept both inline trip arrays and the endpoint's data envelope."""

    if isinstance(value, Mapping):
        nested = response_items(value)
        return nested if nested else [value]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [item for item in value if isinstance(item, Mapping)]
    return []


def normalise_trip(raw: Mapping[str, Any], source: str) -> dict[str, Any]:
    segments = _trip_rows(_get(
        raw, "AvailabilitySegments", "availability_segments", "Segments", "segments",
        default=[],
    ))
    segments.sort(key=lambda segment: _as_int(_get(segment, "Order", "order")) or 0)
    segment_flights = [
        _get(segment, "FlightNumber", "flight_number") for segment in segments
        if _get(segment, "FlightNumber", "flight_number")
    ]
    segment_aircraft = [
        _get(segment, "AircraftName", "AircraftCode", "aircraft") for segment in segments
        if _get(segment, "AircraftName", "AircraftCode", "aircraft")
    ]
    segment_fares = [
        _get(segment, "FareClass", "fare_class") for segment in segments
        if _get(segment, "FareClass", "fare_class")
    ]
    taxes, taxes_known = taxes_from_api(
        _get(raw, "TotalTaxes", "total_taxes", "Taxes"), source
    )
    # Platform rule (Bundle 4): non-USD taxes (Aeroplan bills CAD) convert to
    # USD HERE — the same edge as the cents->dollars division, exactly once.
    # Downstream (latest_awards, Search, Watching, cpp) is USD; the native
    # amount/currency ride along for display only.
    from app import fx
    converted = fx.to_usd(taxes, _get(raw, "TaxesCurrency", "taxes_currency"))
    remaining = _as_int(_get(raw, "RemainingSeats", "remaining_seats", "Seats"))
    if source.lower() in NO_SEAT_COUNT_SOURCES and remaining == 0:
        remaining = None
    return {
        "taxes_native": converted["native"],
        "taxes_currency": converted["currency"],
        "fx_converted": converted["converted"],
        "seatsaero_trip_id": str(_get(raw, "ID", "Id", "id", default="")) or None,
        "flight_numbers": _list_text(
            _get(raw, "FlightNumbers", "flight_numbers", "Flights") or segment_flights
        ),
        "carriers": _list_text(_get(raw, "Carriers", "carriers")),
        "stops": _as_int(_get(raw, "Stops", "stops")) if _get(
            raw, "Stops", "stops"
        ) is not None else max(0, len(segments) - 1) if segments else None,
        "aircraft": _list_text(_get(raw, "Aircraft", "aircraft") or segment_aircraft),
        # These are already airport-local.  Store the strings unchanged.
        "departs_at": _get(raw, "DepartsAt", "departs_at", "DepartureTime") or (
            _get(segments[0], "DepartsAt", "departs_at", "DepartureTime") if segments else None
        ),
        "arrives_at": _get(raw, "ArrivesAt", "arrives_at", "ArrivalTime") or (
            _get(segments[-1], "ArrivesAt", "arrives_at", "ArrivalTime") if segments else None
        ),
        "fare_class": _list_text(_get(raw, "FareClass", "fare_class") or segment_fares),
        "mileage_cost": _as_int(_get(raw, "MileageCost", "mileage_cost", "Miles")),
        "total_taxes": converted["usd"],   # USD (face + label only if unconverted)
        "taxes_known": int(taxes_known),
        "remaining_seats": remaining,
    }


def _prefixed(row: Mapping[str, Any], code: str, suffixes: Sequence[str]) -> Any:
    names: list[str] = []
    word = CABINS[code][2]
    for suffix in suffixes:
        names.extend((f"{code}{suffix}", f"{word}{suffix}"))
    return _get(row, *names)


def normalise_availability(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Expand one summary availability object into one row per cabin."""

    route_value = _get(raw, "Route", "route", default={})
    route = route_value if isinstance(route_value, Mapping) else {}
    source = str(
        _get(raw, "Source", "source", "Program")
        or _get(route, "Source", "source", "Program", default="")
    ).lower()
    base = {
        "source": source,
        "departure_date": _get(raw, "Date", "DepartureDate", "departure_date"),
        "origin": str(
            _get(raw, "OriginAirport", "Origin", "origin")
            or _get(route, "OriginAirport", "Origin", "origin", default="")
        ).upper(),
        "destination": str(
            _get(raw, "DestinationAirport", "Destination", "destination")
            or _get(route, "DestinationAirport", "Destination", "destination", default="")
        ).upper(),
        "seatsaero_id": str(_get(raw, "ID", "Id", "id", default="")) or None,
    }
    rows: list[dict[str, Any]] = []

    flattened_code = cabin_code(_get(raw, "Cabin", "cabin"))
    codes = [flattened_code] if flattened_code else list(CABINS)
    for code in codes:
        if not code:
            continue
        if flattened_code:
            available_raw = _get(raw, "Available", "available", "RawAvailable")
            mileage_raw = _get(raw, "MileageCost", "mileage_cost", "Miles")
            tax_raw = _get(raw, "TotalTaxes", "total_taxes", "Taxes")
            seats_raw = _get(raw, "RemainingSeats", "remaining_seats", "Seats")
            direct_raw = _get(raw, "Direct", "direct", "IsDirect")
            airlines_raw = _get(raw, "Airlines", "airlines")
            # /search?include_trips delivers per-trip detail as
            # AvailabilityTrips (v1.1 B3: "Trips" never occurs there — the
            # miss left latest_award_itineraries empty and the booked-segment
            # award fallback permanently dark).
            trips_raw = _get(raw, "Trips", "trips", default=None) or [
                trip for trip in _trip_rows(_get(raw, "AvailabilityTrips",
                                                 default=[]))
                if not _get(trip, "Cabin", "cabin")
                or CABIN_ALIASES.get(
                    str(_get(trip, "Cabin", "cabin", default="")).lower())
                == flattened_code
            ]
        else:
            available_raw = _prefixed(raw, code, ("Available", "RawAvailable"))
            mileage_raw = _prefixed(raw, code, ("MileageCost", "RawMileageCost"))
            tax_raw = _prefixed(raw, code, ("TotalTaxes", "RawTotalTaxes"))
            seats_raw = _prefixed(raw, code, ("RemainingSeats", "Seats"))
            direct_raw = _prefixed(raw, code, ("Direct", "IsDirect"))
            airlines_raw = _prefixed(raw, code, ("Airlines",))
            trips_raw = _prefixed(raw, code, ("Trips",)) or [
                trip for trip in _trip_rows(_get(raw, "AvailabilityTrips",
                                                 default=[]))
                if CABIN_ALIASES.get(
                    str(_get(trip, "Cabin", "cabin", default="")).lower()) == code
            ]

        explicit = any(value is not None for value in (
            available_raw, mileage_raw, tax_raw, seats_raw, trips_raw or None
        ))
        if not explicit:
            continue
        available = _as_bool(available_raw)
        mileage = _as_int(mileage_raw)
        seats = _as_int(seats_raw)
        if source in NO_SEAT_COUNT_SOURCES and seats == 0:
            seats = None
        if seats is None and available and source not in NO_SEAT_COUNT_SOURCES:
            seats = 1
        trips = [normalise_trip(trip, source) for trip in _trip_rows(trips_raw)]
        priced_trips = [trip for trip in trips if trip["mileage_cost"] is not None]
        if mileage is not None:
            same_price = [trip for trip in priced_trips if trip["mileage_cost"] == mileage]
            if same_price:
                priced_trips = same_price
        selected_trip = min(
            priced_trips,
            key=lambda trip: (
                trip["mileage_cost"], not bool(trip["taxes_known"]),
                trip["total_taxes"] if trip["total_taxes"] is not None else math.inf,
                trip["stops"] if trip["stops"] is not None else math.inf,
            ),
        ) if priced_trips else (trips[0] if trips else None)
        if mileage is None and selected_trip:
            mileage = selected_trip["mileage_cost"]
        taxes, taxes_known = taxes_from_api(tax_raw, source)
        # Same FX edge as normalise_trip: the summary row's taxes convert to
        # USD once, using the availability object's own billed currency.
        from app import fx
        converted = fx.to_usd(taxes, _get(raw, "TaxesCurrency", "taxes_currency"))
        taxes = converted["usd"]
        taxes_native = converted["native"]
        taxes_currency = converted["currency"]
        fx_converted = converted["converted"]
        if tax_raw in (None, "") and selected_trip:
            taxes = selected_trip["total_taxes"]          # already USD
            taxes_known = bool(selected_trip["taxes_known"])
            taxes_native = selected_trip.get("taxes_native")
            taxes_currency = selected_trip.get("taxes_currency")
            fx_converted = selected_trip.get("fx_converted", True)
        if seats is None and selected_trip:
            seats = selected_trip["remaining_seats"]
        if direct_raw is None and selected_trip and selected_trip["stops"] is not None:
            direct_raw = selected_trip["stops"] == 0
        if airlines_raw in (None, "") and selected_trip:
            airlines_raw = selected_trip["carriers"]
        if available is None and trips:
            available = True
        rows.append({
            **base,
            "cabin": code,
            "mileage_cost": mileage,
            "total_taxes": taxes,          # USD after the FX edge above
            "taxes_native": taxes_native,
            "taxes_currency": taxes_currency,
            "fx_converted": fx_converted,
            "taxes_known": int(taxes_known),
            "remaining_seats": seats,
            "direct": int(bool(_as_bool(direct_raw))) if direct_raw is not None else None,
            "airlines": _list_text(airlines_raw),
            "raw_available": int(bool(available if available is not None else mileage is not None)),
            "trips": trips,
        })
    return rows


def normalise_many(items: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [row for item in items for row in normalise_availability(item)]


def create_award_snapshot(
    conn: sqlite3.Connection,
    sources: Iterable[str],
    *,
    commit: bool = True,
    prepare_schema: bool = True,
) -> int:
    if prepare_schema:
        ensure_schema(conn)
    source_list = sorted({str(source).lower() for source in sources if source})
    cur = conn.execute(
        "INSERT INTO snapshots "
        "(ingested_at,source,classes_present,file_count,row_count,skipped_count) "
        "VALUES (?,?,?,?,?,?)",
        (now_iso(), "seatsaero_api", ",".join(source_list), 0, 0, 0),
    )
    snapshot_id = int(cur.lastrowid)
    conn.executemany(
        "INSERT OR IGNORE INTO award_snapshot_programs(snapshot_id,source) VALUES (?,?)",
        [(snapshot_id, source) for source in source_list],
    )
    if commit:
        conn.commit()
    return snapshot_id


def _scope_tuple(
    scope: Mapping[str, Any],
) -> tuple[str, str, str, str, str, str, str]:
    return (
        str(scope.get("source", "*")).lower(),
        str(scope.get("origin", "*")).upper(),
        str(scope.get("destination", "*")).upper(),
        cabin_code(scope.get("cabin")) or str(scope.get("cabin", "*")).upper(),
        str(scope.get("date_from") or "*"),
        str(scope.get("date_to") or scope.get("date_from") or "*"),
        str(scope.get("scope_kind", "search")),
    )


def _choice_key(row: Mapping[str, Any]) -> tuple[int, int, float]:
    return (
        0 if row.get("raw_available") else 1,
        0 if row.get("mileage_cost") is not None else 1,
        float(row.get("mileage_cost") or math.inf),
    )


def _text_values(value: Any) -> list[str]:
    """Flatten stored strings/JSON arrays into stable human values."""

    if value is None or value == "":
        return []
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [part for item in value for part in _text_values(item)]
    text = str(value).strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError, json.JSONDecodeError):
            parsed = None
        if isinstance(parsed, list):
            return [part for item in parsed for part in _text_values(item)]
    return [part.strip() for part in text.split(",") if part.strip()]


def canonical_flight_key(value: Any) -> str:
    return ",".join(
        "".join(character for character in part.upper() if character.isalnum())
        for part in _text_values(value)
    )


def _itinerary_key(trip: Mapping[str, Any], ordinal: int) -> str:
    trip_id = str(trip.get("seatsaero_trip_id") or "").strip()
    if trip_id:
        return f"id:{trip_id}"
    identity = json.dumps({
        "flight": canonical_flight_key(trip.get("flight_numbers")),
        "departs": trip.get("departs_at"),
        "arrives": trip.get("arrives_at"),
        "fare": trip.get("fare_class"),
        "ordinal": ordinal,
    }, sort_keys=True, separators=(",", ":"))
    return "trip:" + hashlib.sha256(identity.encode()).hexdigest()[:24]


def store_awards(
    conn: sqlite3.Connection,
    rows: Iterable[Mapping[str, Any]],
    *,
    sources: Iterable[str],
    scopes: Iterable[Mapping[str, Any]],
    snapshot_id: int | None = None,
    call_count: int = 1,
) -> dict[str, int]:
    """Persist normalised rows and atomically advance ``latest_awards``."""

    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='latest_awards'"
    ).fetchone():
        ensure_schema(conn)
    source_set = sorted({str(source).lower() for source in sources if source})
    if snapshot_id is None:
        snapshot_id = create_award_snapshot(
            conn, source_set, commit=False, prepare_schema=False
        )
    scope_rows = [_scope_tuple(scope) for scope in scopes]
    conn.executemany(
        "INSERT OR IGNORE INTO award_snapshot_programs(snapshot_id,source) VALUES (?,?)",
        [(snapshot_id, source) for source in source_set],
    )
    conn.executemany(
        "INSERT OR IGNORE INTO award_snapshot_scopes "
        "(snapshot_id,source,origin,destination,cabin,date_from,date_to,scope_kind) "
        "VALUES (?,?,?,?,?,?,?,?)",
        [(snapshot_id, *scope) for scope in scope_rows],
    )

    # An exact route refresh invalidates the old local read model before new
    # rows are installed.  An empty result therefore means no overlay, not a
    # stale award from yesterday.
    for source, origin, destination, cabin, date_from, date_to, _kind in scope_rows:
        if origin == "*" or destination == "*":
            continue
        where = ["origin=?", "destination=?"]
        params: list[Any] = [origin, destination]
        if source != "*":
            where.append("source=?"); params.append(source)
        if cabin != "*":
            where.append("cabin=?"); params.append(cabin)
        if date_from != "*":
            where.append("departure_date>=?"); params.append(date_from)
        if date_to != "*":
            where.append("departure_date<=?"); params.append(date_to)
        predicate = " AND ".join(where)
        conn.execute(f"DELETE FROM latest_awards WHERE {predicate}", params)
        conn.execute(f"DELETE FROM latest_award_itineraries WHERE {predicate}", params)

    candidates: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}
    for candidate in rows:
        row = dict(candidate)
        key = (
            str(row.get("source", "")).lower(), str(row.get("departure_date", "")),
            str(row.get("origin", "")).upper(), str(row.get("destination", "")).upper(),
            str(row.get("cabin", "")).upper(),
        )
        if not all(key):
            continue
        candidates.setdefault(key, []).append(row)

    cheapest: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for key, options in candidates.items():
        selected = dict(min(options, key=_choice_key))
        all_trips: list[dict[str, Any]] = []
        seen_trips: set[str] = set()
        for option in options:
            for ordinal, raw_trip in enumerate(option.get("trips") or []):
                trip = dict(raw_trip)
                identity = _itinerary_key(trip, ordinal)
                if identity in seen_trips:
                    continue
                seen_trips.add(identity)
                all_trips.append(trip)
        selected["trips"] = all_trips
        cheapest[key] = selected

    written = 0
    for key, row in cheapest.items():
        source, departure, origin, destination, cabin = key
        conn.execute(
            "INSERT INTO award_observations "
            "(snapshot_id,source,departure_date,origin,destination,cabin,mileage_cost,"
            "total_taxes,taxes_known,remaining_seats,direct,airlines,seatsaero_id,raw_available) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(snapshot_id,source,departure_date,origin,destination,cabin) "
            "DO UPDATE SET mileage_cost=excluded.mileage_cost,total_taxes=excluded.total_taxes,"
            "taxes_known=excluded.taxes_known,remaining_seats=excluded.remaining_seats,"
            "direct=excluded.direct,airlines=excluded.airlines,seatsaero_id=excluded.seatsaero_id,"
            "raw_available=excluded.raw_available",
            (snapshot_id, source, departure, origin, destination, cabin,
             row.get("mileage_cost"), row.get("total_taxes"), int(row.get("taxes_known", 0)),
             row.get("remaining_seats"), row.get("direct"), row.get("airlines"),
             row.get("seatsaero_id"), int(row.get("raw_available", 0))),
        )
        observation_id = conn.execute(
            "SELECT id FROM award_observations WHERE snapshot_id=? AND source=? "
            "AND departure_date=? AND origin=? AND destination=? AND cabin=?",
            (snapshot_id, source, departure, origin, destination, cabin),
        ).fetchone()[0]
        conn.execute("DELETE FROM award_trips WHERE award_observation_id=?", (observation_id,))
        trips = list(row.get("trips") or [])
        for ordinal, trip in enumerate(trips):
            conn.execute(
                "INSERT INTO award_trips "
                "(award_observation_id,flight_numbers,carriers,stops,aircraft,departs_at,"
                "arrives_at,fare_class,mileage_cost,total_taxes,remaining_seats) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (observation_id, trip.get("flight_numbers"), trip.get("carriers"),
                 trip.get("stops"), trip.get("aircraft"), trip.get("departs_at"),
                 trip.get("arrives_at"), trip.get("fare_class"), trip.get("mileage_cost"),
                 trip.get("total_taxes"), trip.get("remaining_seats")),
            )
            flight_key = canonical_flight_key(trip.get("flight_numbers"))
            itinerary_key = _itinerary_key(trip, ordinal)
            trip_miles = trip.get("mileage_cost")
            trip_taxes = trip.get("total_taxes")
            trip_seats = trip.get("remaining_seats")
            conn.execute(
                "INSERT INTO latest_award_itineraries "
                "(source,departure_date,origin,destination,cabin,itinerary_key,flight_key,"
                "flight_numbers,carriers,stops,aircraft,departs_at,arrives_at,fare_class,"
                "mileage_cost,total_taxes,taxes_known,remaining_seats,raw_available,"
                "seatsaero_id,snapshot_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(source,departure_date,origin,destination,cabin,itinerary_key) "
                "DO UPDATE SET flight_key=excluded.flight_key,flight_numbers=excluded.flight_numbers,"
                "carriers=excluded.carriers,stops=excluded.stops,aircraft=excluded.aircraft,"
                "departs_at=excluded.departs_at,arrives_at=excluded.arrives_at,"
                "fare_class=excluded.fare_class,mileage_cost=excluded.mileage_cost,"
                "total_taxes=excluded.total_taxes,taxes_known=excluded.taxes_known,"
                "remaining_seats=excluded.remaining_seats,raw_available=excluded.raw_available,"
                "seatsaero_id=excluded.seatsaero_id,snapshot_id=excluded.snapshot_id",
                (
                    source, departure, origin, destination, cabin, itinerary_key, flight_key,
                    trip.get("flight_numbers"), trip.get("carriers"), trip.get("stops"),
                    trip.get("aircraft"), trip.get("departs_at"), trip.get("arrives_at"),
                    trip.get("fare_class"),
                    trip_miles if trip_miles is not None else row.get("mileage_cost"),
                    trip_taxes if trip_taxes is not None else row.get("total_taxes"),
                    int(trip.get("taxes_known", row.get("taxes_known", 0))),
                    trip_seats if trip_seats is not None else row.get("remaining_seats"),
                    int(row.get("raw_available", 0)),
                    trip.get("seatsaero_trip_id") or row.get("seatsaero_id"), snapshot_id,
                ),
            )
        flight_numbers = _list_text([
            trip.get("flight_numbers") for trip in trips if trip.get("flight_numbers")
        ])
        carriers = _list_text([trip.get("carriers") for trip in trips if trip.get("carriers")])
        first_trip = trips[0] if trips else {}
        conn.execute(
            "INSERT INTO latest_awards "
            "(source,departure_date,origin,destination,cabin,mileage_cost,total_taxes,"
            "taxes_known,remaining_seats,direct,airlines,seatsaero_id,raw_available,"
            "flight_numbers,carriers,departs_at,arrives_at,snapshot_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(source,departure_date,origin,destination,cabin) DO UPDATE SET "
            "mileage_cost=excluded.mileage_cost,total_taxes=excluded.total_taxes,"
            "taxes_known=excluded.taxes_known,remaining_seats=excluded.remaining_seats,"
            "direct=excluded.direct,airlines=excluded.airlines,seatsaero_id=excluded.seatsaero_id,"
            "raw_available=excluded.raw_available,flight_numbers=excluded.flight_numbers,"
            "carriers=excluded.carriers,departs_at=excluded.departs_at,"
            "arrives_at=excluded.arrives_at,snapshot_id=excluded.snapshot_id",
            (source, departure, origin, destination, cabin, row.get("mileage_cost"),
             row.get("total_taxes"), int(row.get("taxes_known", 0)),
             row.get("remaining_seats"), row.get("direct"), row.get("airlines"),
             row.get("seatsaero_id"), int(row.get("raw_available", 0)), flight_numbers,
             carriers, first_trip.get("departs_at"), first_trip.get("arrives_at"), snapshot_id),
        )
        written += 1

    existing_sources = [row[0] for row in conn.execute(
        "SELECT source FROM award_snapshot_programs WHERE snapshot_id=? ORDER BY source",
        (snapshot_id,),
    )]
    snapshot_rows = conn.execute(
        "SELECT COUNT(*) FROM award_observations WHERE snapshot_id=?", (snapshot_id,)
    ).fetchone()[0]
    conn.execute(
        "UPDATE snapshots SET classes_present=?,file_count=COALESCE(file_count,0)+?,"
        "row_count=? WHERE id=?",
        (",".join(existing_sources), call_count, snapshot_rows, snapshot_id),
    )
    conn.commit()
    return {"snapshot_id": snapshot_id, "rows_written": written}


def set_cash_fare(
    conn: sqlite3.Connection, flight_number: str, departure_date: str,
    cabin: str, cash_fare: float, currency: str = "USD",
) -> dict[str, Any]:
    from app import fx

    ensure_schema(conn)
    code = cabin_code(cabin) or cabin.upper()
    # FX at the edge (I2): a known currency is converted once and banked as
    # USD; an unknown currency stays at face WITH its label, and consumers
    # must keep it out of cpp/comparison maths.
    converted = fx.to_usd(float(cash_fare), currency)
    store_value = converted["usd"]
    store_currency = "USD" if converted["converted"] else converted["currency"]
    conn.execute(
        "INSERT INTO award_cash_fares "
        "(flight_number,departure_date,cabin,cash_fare,currency,updated_at) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(flight_number,departure_date,cabin) DO UPDATE SET "
        "cash_fare=excluded.cash_fare,currency=excluded.currency,updated_at=excluded.updated_at",
        (flight_number.upper(), departure_date, code, store_value, store_currency, now_iso()),
    )
    conn.commit()
    return get_cash_fare(conn, flight_number, departure_date, code) or {}


def get_cash_fare(
    conn: sqlite3.Connection, flight_number: str, departure_date: str, cabin: str,
) -> dict[str, Any] | None:
    ensure_schema(conn)
    code = cabin_code(cabin) or cabin.upper()
    row = conn.execute(
        "SELECT * FROM award_cash_fares WHERE flight_number=? AND departure_date=? AND cabin=?",
        (flight_number.upper(), departure_date, code),
    ).fetchone()
    return dict(row) if row else None


def award_sort_key(row: Mapping[str, Any]) -> tuple[float, int, float, str]:
    """Python twin of AWARD_ORDER_SQL: (miles, taxes_known desc, fees, source)."""
    miles = row.get("mileage_cost")
    taxes = row.get("total_taxes")
    known = bool(row.get("taxes_known"))
    return (
        float(miles) if miles is not None else math.inf,
        0 if known else 1,
        float(taxes) if known and taxes is not None else math.inf,
        str(row.get("source", "")),
    )


def best_award(observations: Sequence[Mapping[str, Any]],
               cash_fare: float | None = None) -> dict[str, Any] | None:
    """The fee-correct winner among award observations, with its reason.

    Sort key is (miles, then fees): at equal miles the lower CASH FEES win —
    the bug this exists to kill highlighted Aeroplan 40k+$80 over United
    40k+$6. The returned cpp (when cash_fare is given) folds fees in:
    (cash - fees) / miles. The reason string is exposable to the UI so the
    loser can carry "$74 more fees".
    """
    rows = [dict(row) for row in observations
            if row.get("mileage_cost") is not None
            and (row.get("raw_available") in (None, 1, True))]
    if not rows:
        return None
    rows.sort(key=award_sort_key)
    winner = rows[0]
    reason = "fewest miles"
    runner = rows[1] if len(rows) > 1 else None
    if runner and int(runner["mileage_cost"]) == int(winner["mileage_cost"]):
        if winner.get("taxes_known") and runner.get("taxes_known"):
            delta = round(float(runner["total_taxes"]) - float(winner["total_taxes"]), 2)
            reason = (f"same miles, ${delta:,.0f} less in fees than "
                      f"{runner['source']}")
        elif winner.get("taxes_known"):
            reason = f"same miles, known fees beat {runner['source']} (taxes unknown)"
    return {
        "winner": winner,
        "reason": reason,
        "cpp": cents_per_point(cash_fare, winner.get("total_taxes"),
                               winner.get("mileage_cost"),
                               bool(winner.get("taxes_known"))),
        "considered": len(rows),
    }


def cents_per_point(cash_fare: float | None, taxes: float | None,
                    miles: int | None, taxes_known: bool) -> float | None:
    if cash_fare is None or not taxes_known or taxes is None or not miles or miles <= 0:
        return None
    return round((float(cash_fare) - float(taxes)) / int(miles) * 100, 3)


def cpp_tone(cpp: float | None) -> str:
    if cpp is None:
        return "ghost"
    if cpp < 1.5:
        return "neg"
    if cpp < 2.5:
        return "dim"
    if cpp <= 4.0:
        return "text"
    return "pos"


def personal_cpp_tone(cpp: float | None, personal_median: float | None) -> str:
    if cpp is None or personal_median is None or personal_median <= 0:
        return "ghost" if cpp is None else cpp_tone(cpp)
    ratio = cpp / personal_median
    if ratio < 0.6:
        return "neg"
    if ratio < 1.0:
        return "dim"
    if ratio <= 1.6:
        return "text"
    return "pos"


def cpp_shows_bonus(conn: sqlite3.Connection) -> bool:
    """The Display toggle (settings key, default OFF = raw cpp). When on,
    award_pricing shows bonus-adjusted cpp; ranking/storage stay raw."""
    row = conn.execute(
        "SELECT value FROM settings WHERE key='cpp_shows_bonus'").fetchone()
    return bool(row and str(row[0]) == "1")


def _personal_median(conn: sqlite3.Connection, source: str) -> tuple[float | None, int]:
    rows = conn.execute(
        "SELECT cpp FROM redemptions WHERE lower(program_code)=? AND cpp IS NOT NULL ORDER BY cpp",
        (source.lower(),),
    ).fetchall()
    values = [float(row[0]) for row in rows]
    return (float(median(values)), len(values)) if values else (None, 0)


def award_pricing(
    conn: sqlite3.Connection, departure_date: str, origin: str, destination: str,
    cabin: str, *, flight_number: str | None = None, party_size: int = 1,
    limit: int | None = None,
) -> dict[str, Any]:
    ensure_schema(conn)
    code = cabin_code(cabin) or cabin.upper()
    # Tiebreak (PRD §2.3): equal miles rank by LOWER FEES. Unknown taxes are
    # not zero — they sort after every known fee at the same mileage.
    all_rows = [dict(row) for row in conn.execute(
        "SELECT * FROM latest_awards WHERE departure_date=? AND origin=? AND destination=? "
        "AND cabin=? AND raw_available=1 AND mileage_cost IS NOT NULL "
        f"ORDER BY {AWARD_ORDER_SQL}",
        (departure_date, origin.upper(), destination.upper(), code),
    )]
    visible = [row for row in all_rows if (row.get("remaining_seats") or 0) >= party_size]
    hidden = len(all_rows) - len(visible)
    known = [row for row in visible if row["taxes_known"]]
    recommended_source = known[0]["source"] if known else None
    cash = get_cash_fare(conn, flight_number, departure_date, code) if flight_number else None
    # A banked fare in an unknown (unconverted) currency is display-only:
    # its face value must never enter cpp maths as if it were USD (I2).
    if cash and (cash.get("currency") or "USD") != "USD":
        cash = None
    from app import enrichment
    show_bonus_cpp = cpp_shows_bonus(conn)
    for row in visible:
        row["recommended"] = row["source"] == recommended_source and bool(row["taxes_known"])
        # §4.1: the bonus is a FLAG with static provenance; cpp below stays
        # raw (actual miles) unless the cpp_shows_bonus Display toggle is on
        # (C3), and even then the adjustment is display-only and labelled.
        bonus = enrichment.bonus_for(row["source"])
        row["transfer_bonus_live"] = bonus["live"]
        row["transfer_bonus"] = bonus if bonus["live"] else None
        cpp = cents_per_point(
            cash["cash_fare"] if cash else None, row["total_taxes"],
            row["mileage_cost"], bool(row["taxes_known"]),
        )
        personal, count = _personal_median(conn, row["source"])
        row["cpp"] = cpp
        # C3 (v1.1): the Display toggle can show the cpp of the points you'd
        # ACTUALLY transfer during a live bonus — effective miles/(1+pct), so
        # cpp×(1+pct). Display-only: raw rides along in cpp_raw, ranking and
        # stored values never change, and the UI labels the adjustment.
        if show_bonus_cpp and cpp is not None and bonus["live"]:
            # reference-file schema: bonus_pct is an INTEGER PERCENT (30);
            # normalise to a fraction here (the Wallet file's fractional
            # convention is what the UI's ▲ labels expect).
            pct = max((float(b.get("bonus_pct") or 0) / 100.0
                       for b in bonus["bonuses"]), default=0.0)
            if pct > 0:
                row["cpp_raw"] = cpp
                row["cpp_bonus_pct"] = pct
                row["cpp_bonus_adjusted"] = True
                cpp = round(cpp * (1 + pct), 3)
                row["cpp"] = cpp
        row["cpp_tone"] = (
            personal_cpp_tone(cpp, personal) if count >= 5 else cpp_tone(cpp)
        )
        row["valuation_basis"] = (
            {
                "kind": "personal_median", "median_cpp": personal, "sample": count,
                "bands": {"neg_below": 0.6, "dim_below": 1.0, "pos_above": 1.6},
            }
            if count >= 5 else {"kind": "generic", "sample": count}
        )
    # Surface WHY the tiebreak ranked equal-mileage awards: the winner of each
    # equal-miles group is flagged, and every loser carries its fee delta so
    # the UI can say "$74 more fees" instead of leaving the order mysterious.
    by_miles: dict[int, list[dict[str, Any]]] = {}
    for row in visible:
        by_miles.setdefault(int(row["mileage_cost"]), []).append(row)
    for group in by_miles.values():
        if len(group) < 2:
            continue
        winner = group[0]
        winner["tiebreak"] = {"winner": True, "equal_miles_group": len(group)}
        for loser in group[1:]:
            delta = (
                round(float(loser["total_taxes"]) - float(winner["total_taxes"]), 2)
                if loser["taxes_known"] and winner["taxes_known"] else None
            )
            loser["tiebreak"] = {
                "winner": False, "fee_delta": delta,
                "reason": (f"${delta:,.0f} more fees" if delta is not None
                           else "taxes unknown"),
            }
    if limit is not None:
        visible = visible[:limit]
    # Search 2.0: flight-tied itineraries (AvailabilityTrips, v1.1) ride
    # along so the unified table can pin an award to its exact flight; the
    # summary rows above stay the route-level read model. Same party-size
    # visibility rule as the summary rows.
    itineraries = [dict(row) for row in conn.execute(
        "SELECT * FROM latest_award_itineraries WHERE departure_date=? AND origin=?"
        " AND destination=? AND cabin=? AND raw_available=1"
        " AND mileage_cost IS NOT NULL"
        f" ORDER BY {AWARD_ORDER_SQL}",
        (departure_date, origin.upper(), destination.upper(), code),
    )]
    itineraries = [row for row in itineraries
                   if (row.get("remaining_seats") or 0) >= party_size]
    for row in itineraries:
        bonus = enrichment.bonus_for(row["source"])
        row["transfer_bonus_live"] = bonus["live"]
    return {
        "rows": visible, "party_size": party_size, "hidden_by_party_size": hidden,
        "cash_fare": cash, "itineraries": itineraries,
        # §2: the fee-correct winner + exposable reason, fees folded into cpp.
        "best": best_award(visible, cash["cash_fare"] if cash else None),
    }


def award_overlay(conn: sqlite3.Connection, departure_date: str, origin: str,
                  destination: str, *, party_size: int = 1) -> dict[str, Any]:
    result = award_pricing(
        conn, departure_date, origin, destination, "J",
        party_size=party_size, limit=3,
    )
    return result


def award_overlays_for_flights(
    conn: sqlite3.Connection, flights: Sequence[Mapping[str, Any]], *, limit: int = 3,
) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
    """Load one inventory page's F5 overlays with one award query.

    ``latest_awards`` is already ingest-maintained and program-deduplicated,
    so this never scans historical award_observations at render time.
    """

    ensure_schema(conn)
    keys = sorted({
        (str(row.get("departure_date", "")), str(row.get("origin", "")).upper(),
         str(row.get("destination", "")).upper())
        for row in flights
        if row.get("departure_date") and row.get("origin") and row.get("destination")
    })
    if not keys:
        return {}
    placeholders = ",".join("(?,?,?)" for _ in keys)
    params = [value for key in keys for value in key]
    rows = [dict(row) for row in conn.execute(
        f"WITH wanted(departure_date,origin,destination) AS (VALUES {placeholders}) "
        "SELECT a.* FROM latest_awards a JOIN wanted w "
        "ON w.departure_date=a.departure_date AND w.origin=a.origin "
        "AND w.destination=a.destination WHERE a.raw_available=1 "
        "AND a.mileage_cost IS NOT NULL ORDER BY a.departure_date,a.origin,a.destination,"
        "a.mileage_cost,CASE WHEN a.taxes_known=1 THEN 0 ELSE 1 END,a.total_taxes,a.source",
        params,
    )]
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        key = (row["departure_date"], row["origin"], row["destination"])
        grouped.setdefault(key, []).append(row)
    for key, options in grouped.items():
        shown = options[:limit]
        first_known = next((row for row in shown if row["taxes_known"]), None)
        for row in shown:
            row["recommended"] = row is first_known
        grouped[key] = shown
    return grouped


def award_history(conn: sqlite3.Connection, source: str, origin: str,
                  destination: str, cabin: str) -> dict[str, Any]:
    ensure_schema(conn)
    source = source.lower(); origin = origin.upper(); destination = destination.upper()
    code = cabin_code(cabin) or cabin.upper()
    snapshots = conn.execute(
        "SELECT DISTINCT s.id,s.ingested_at FROM snapshots s "
        "JOIN award_snapshot_scopes sc ON sc.snapshot_id=s.id "
        "WHERE sc.source=? AND (sc.origin=? OR sc.origin='*') "
        "AND (sc.destination=? OR sc.destination='*') AND (sc.cabin=? OR sc.cabin='*') "
        "ORDER BY s.id",
        (source, origin, destination, code),
    ).fetchall()
    cells = []
    for snapshot in snapshots:
        row = conn.execute(
            "SELECT remaining_seats,raw_available,mileage_cost,total_taxes,taxes_known "
            "FROM award_observations WHERE snapshot_id=? AND source=? AND origin=? "
            "AND destination=? AND cabin=? ORDER BY departure_date,mileage_cost LIMIT 1",
            (snapshot["id"], source, origin, destination, code),
        ).fetchone()
        cells.append({
            "snapshot_id": snapshot["id"], "ingested_at": snapshot["ingested_at"],
            "seats": int(row["remaining_seats"] or 0) if row and row["raw_available"] else 0,
            "mileage_cost": row["mileage_cost"] if row else None,
            "total_taxes": row["total_taxes"] if row else None,
            "taxes_known": bool(row["taxes_known"]) if row else None,
        })
    return {"source": source, "origin": origin, "destination": destination,
            "cabin": code, "cells": cells, "sample": len(cells)}


def store_program_routes(conn: sqlite3.Connection, source: str,
                         rows: Iterable[Mapping[str, Any]]) -> int:
    ensure_schema(conn)
    source = source.lower()
    parsed: set[tuple[str, str]] = set()
    for row in rows:
        route_value = _get(row, "Route", "route", default={})
        route = route_value if isinstance(route_value, Mapping) else {}
        origin = _get(row, "OriginAirport", "Origin", "origin") or _get(
            route, "OriginAirport", "Origin", "origin"
        )
        destination = _get(
            row, "DestinationAirport", "Destination", "destination"
        ) or _get(route, "DestinationAirport", "Destination", "destination")
        if origin and destination:
            parsed.add((str(origin).upper(), str(destination).upper()))
    stamp = now_iso()
    conn.execute("DELETE FROM program_routes WHERE source=?", (source,))
    conn.executemany(
        "INSERT INTO program_routes(source,origin,destination,refreshed_at) VALUES (?,?,?,?)",
        [(source, origin, destination, stamp) for origin, destination in sorted(parsed)],
    )
    conn.commit()
    return len(parsed)


def coverage_status(conn: sqlite3.Connection, source: str,
                    origin: str, destination: str) -> dict[str, Any]:
    ensure_schema(conn)
    source = source.lower()
    # Multi-city codes (TYO, EUR, QBA, …) are expanded by Seats.aero
    # server-side; program_routes only knows real airport pairs, so the
    # not_tracked gate must not swallow a code before the one search call.
    from app import multicity
    if multicity.is_code(origin) or multicity.is_code(destination):
        return {"source": source, "state": "covered", "tracked": True,
                "message": "Multi-city code — expanded server-side by Seats.aero."}
    total = conn.execute("SELECT COUNT(*) FROM program_routes WHERE source=?", (source,)).fetchone()[0]
    if not total:
        return {"source": source, "state": "unknown", "tracked": False,
                "message": "Coverage not loaded."}
    covered = bool(conn.execute(
        "SELECT 1 FROM program_routes WHERE source=? AND origin=? AND destination=?",
        (source, origin.upper(), destination.upper()),
    ).fetchone())
    return {"source": source, "state": "covered" if covered else "not_tracked",
            "tracked": covered,
            "message": "Route covered." if covered else "Route not tracked by this program."}


async def refresh_coverage(client: SeatsAeroClient, conn: sqlite3.Connection,
                           source: str, *, force: bool = False) -> dict[str, Any]:
    rows = await client.routes(source, force_refresh=force)
    return {"source": source.lower(), "routes": store_program_routes(conn, source, rows)}


async def search_if_covered(client: SeatsAeroClient, conn: sqlite3.Connection,
                            source: str, origin: str, destination: str,
                            **params: Any) -> dict[str, Any]:
    coverage = coverage_status(conn, source, origin, destination)
    if coverage["state"] == "not_tracked":
        return {**coverage, "called": False, "items": []}
    result = await client.search(
        origin_airport=origin.upper(), destination_airport=destination.upper(),
        sources=source.lower(), **params,
    )
    return {**coverage, "called": True, "items": result.items,
            "network_calls": result.network_calls}


def _destination_airport(row: Mapping[str, Any], reverse: bool) -> str | None:
    keys = ("OriginAirport", "Origin", "origin") if reverse else (
        "DestinationAirport", "Destination", "destination"
    )
    value = _get(row, *keys, "Airport", "airport", "IATA", "iata")
    if not value:
        route_value = _get(row, "Route", "route", default={})
        if isinstance(route_value, Mapping):
            value = _get(route_value, *keys, "Airport", "airport", "IATA", "iata")
    return str(value).upper() if value else None


def _business_price(row: Mapping[str, Any]) -> int | None:
    return _as_int(_get(
        row, "JMileageCost", "JRawMileageCost", "BusinessMileageCost",
        "BusinessRawMileageCost", "JMinimumMileageCost", "JLowestMileageCost",
        "MileageCost", "mileage_cost",
    ))


def _is_european(conn: sqlite3.Connection, airport: str,
                 row: Mapping[str, Any]) -> bool:
    region = str(_get(row, "Region", "region", "Continent", "continent", default=""))
    if region.lower() == "europe":
        return True
    found = conn.execute(
        "SELECT country FROM user_airports WHERE iata=? UNION ALL "
        "SELECT country FROM ref_airports WHERE iata=? "
        "AND NOT EXISTS (SELECT 1 FROM user_airports WHERE iata=?) LIMIT 1",
        (airport, airport, airport),
    ).fetchone()
    return bool(found and found[0] in EUROPE_COUNTRIES)


async def origin_arbitrage(
    client: SeatsAeroClient,
    conn: sqlite3.Connection,
    *,
    destination: str,
    start_date: str,
    end_date: str | None = None,
    position_from: str | None = None,
    overnight_buffer: bool = False,
    overnight_cost: float = 180,
    default_cpp: float = 1.5,
) -> dict[str, Any]:
    """F9 in exactly two Partner API calls: destinations, then multi-origin search."""

    calls_before = client.network_calls
    destinations = await client.destinations(destination_airport=destination.upper())
    candidates = []
    for row in destinations:
        airport = _destination_airport(row, reverse=True)
        price = _business_price(row)
        if airport and price is not None and _is_european(conn, airport, row):
            candidates.append((price, airport))
    origins = [airport for _, airport in sorted(candidates)[:20]]
    if not origins:
        return {"origins": [], "rows": [], "network_calls": client.network_calls - calls_before}
    response = await client.get_json("/search", {
        "origin_airport": ",".join(origins),
        "destination_airport": destination.upper(),
        "start_date": start_date, "end_date": end_date or start_date,
        "cabins": "business", "order_by": "lowest_mileage", "take": 1000,
    })
    rows = normalise_many(response_items(response.data))
    ranked = []
    for row in rows:
        if row["cabin"] != "J" or not row["raw_available"]:
            continue
        positioning = 0.0
        separate = bool(position_from and position_from.upper() != row["origin"])
        if position_from:
            cost = conn.execute(
                "SELECT cost_usd FROM positioning_costs WHERE from_airport=? AND to_airport=? "
                "ORDER BY updated_at DESC LIMIT 1",
                (position_from.upper(), row["origin"]),
            ).fetchone()
            positioning = float(cost[0]) if cost else 0.0
        buffer_cost = float(overnight_cost) if separate and overnight_buffer else 0.0
        known_tax = row["total_taxes"] if row["taxes_known"] else None
        total = (
            (row["mileage_cost"] or 0) * float(default_cpp) / 100
            + (known_tax or 0) + positioning + buffer_cost
        )
        ranked.append({
            **row, "positioning_cost": positioning, "overnight_cost": buffer_cost,
            "separate_ticket": separate,
            "risk": "Separate ticket" if separate else None,
            "estimated_total_usd": round(total, 2),
            "rankable": bool(row["taxes_known"]),
        })
    ranked.sort(key=lambda row: (
        not row["rankable"], row["estimated_total_usd"], row["mileage_cost"] or math.inf
    ))
    return {"origins": origins, "rows": ranked,
            "network_calls": client.network_calls - calls_before}


@dataclass(frozen=True)
class JobResult:
    state: str
    calls: int
    rows_written: int
    snapshot_id: int | None
    detail: str | None = None


def _job_start(conn: sqlite3.Connection, name: str) -> int:
    cur = conn.execute(
        "INSERT INTO award_job_runs(job_name,started_at,state) VALUES (?,?,'running')",
        (name, now_iso()),
    )
    conn.commit()
    return int(cur.lastrowid)


def _job_finish(conn: sqlite3.Connection, job_id: int, result: JobResult) -> None:
    conn.execute(
        "UPDATE award_job_runs SET finished_at=?,state=?,calls=?,rows_written=?,"
        "snapshot_id=?,detail=? WHERE id=?",
        (now_iso(), result.state, result.calls, result.rows_written,
         result.snapshot_id, result.detail, job_id),
    )
    conn.commit()


def _sweep_route_scopes(
    conn: sqlite3.Connection,
    source: str,
    origin_region: str,
    destination_region: str,
    cabin: str,
    rows: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return only exact routes known to belong to this regional sweep.

    The set is cumulative: after LIS-SFO appears once, a later absence in the
    same sweep is meaningful and can render zero.  A wildcard regional scope
    would incorrectly turn every unrelated route into a zero.
    """

    routes = sorted({
        (str(row.get("origin", "")).upper(), str(row.get("destination", "")).upper())
        for row in rows if row.get("origin") and row.get("destination")
    })
    stamp = now_iso()
    conn.executemany(
        "INSERT INTO award_sweep_routes "
        "(source,origin_region,destination_region,cabin,origin,destination,"
        "first_seen_at,last_seen_at) VALUES (?,?,?,?,?,?,?,?) "
        "ON CONFLICT(source,origin_region,destination_region,cabin,origin,destination) "
        "DO UPDATE SET last_seen_at=excluded.last_seen_at",
        [
            (source, origin_region, destination_region, cabin, origin, destination,
             stamp, stamp)
            for origin, destination in routes
        ],
    )
    tracked = conn.execute(
        "SELECT origin,destination FROM award_sweep_routes WHERE source=? "
        "AND origin_region=? AND destination_region=? AND cabin=? ORDER BY origin,destination",
        (source, origin_region, destination_region, cabin),
    ).fetchall()
    return [
        {"source": source, "origin": row[0], "destination": row[1],
         "cabin": cabin, "scope_kind": "availability"}
        for row in tracked
    ]


async def run_sweeps(client: SeatsAeroClient, conn: sqlite3.Connection,
                     sweeps_path: str | Path,
                     snapshot_id: int | None = None) -> JobResult:
    """Run each data-driven sweep; all rows share one API snapshot."""

    ensure_schema(conn)
    job_id = _job_start(conn, "continent_sweep")
    cfg = json.loads(Path(sweeps_path).read_text())
    sweeps = cfg.get("sweeps", cfg if isinstance(cfg, list) else [])
    calls_before = client.network_calls
    total = 0
    try:
        for item in sweeps:
            source = str(item["source"]).lower()
            params = {
                "source": source,
                "origin_region": item["origin_region"],
                "destination_region": item["destination_region"],
                "cabin": item.get("cabin"),
                "take": 1000,
            }
            result = await client.availability(**params)
            normal = normalise_many(result.items)
            code = cabin_code(item.get("cabin")) or "*"
            scopes = _sweep_route_scopes(
                conn, source, str(item["origin_region"]),
                str(item["destination_region"]), code, normal,
            )
            stored = store_awards(
                conn, normal, sources=[source], snapshot_id=snapshot_id,
                call_count=result.network_calls,
                scopes=scopes,
            )
            snapshot_id = stored["snapshot_id"]
            total += stored["rows_written"]
        result = JobResult("succeeded", client.network_calls - calls_before, total, snapshot_id)
    except (SeatsAeroDisabled, QuotaBackoff) as exc:
        state = "partial" if snapshot_id is not None else "skipped"
        result = JobResult(state, client.network_calls - calls_before, total, snapshot_id, str(exc))
    except Exception as exc:
        result = JobResult("failed", client.network_calls - calls_before, total, snapshot_id, str(exc))
        _job_finish(conn, job_id, result)
        raise
    _job_finish(conn, job_id, result)
    return result


async def refresh_search(
    client: SeatsAeroClient, conn: sqlite3.Connection, *, origin: str,
    destination: str, sources: Sequence[str], start_date: str | None = None,
    end_date: str | None = None, cabins: str = "business", snapshot_id: int | None = None,
) -> dict[str, Any]:
    """One cached search for all programs, persisted for F5/F6/F11."""

    requested_sources = list(dict.fromkeys(str(source).lower() for source in sources if source))
    coverage = {
        source: coverage_status(conn, source, origin, destination)
        for source in requested_sources
    }
    searched_sources = [
        source for source in requested_sources
        if coverage[source]["state"] != "not_tracked"
    ]
    not_tracked = [
        source for source in requested_sources
        if coverage[source]["state"] == "not_tracked"
    ]
    if not searched_sources:
        return {
            "snapshot_id": snapshot_id,
            "rows_written": 0,
            "network_calls": 0,
            "cache_hits": 0,
            "searched_sources": [],
            "not_tracked_sources": not_tracked,
            "coverage": coverage,
            # the tracked corpus (zero programs) was fully consulted; the
            # coverage fields carry the why
            "status": "searched",
            "status_reason": "no requested program tracks this route",
        }
    result = await client.search(
        origin_airport=origin.upper(), destination_airport=destination.upper(),
        sources=",".join(searched_sources), start_date=start_date, end_date=end_date,
        # Full trips (NOT minified): minified AvailabilityTrips drop
        # FlightNumbers, and the booked-segment fallback matches on flight.
        cabins=cabins, order_by="lowest_mileage", include_trips=True,
        take=1000,
    )
    normal = normalise_many(result.items)
    requested_cabins = [
        cabin_code(value.strip()) for value in cabins.split(",") if value.strip()
    ]
    requested_cabins = [code for code in requested_cabins if code] or ["*"]
    return store_awards(
        conn, normal, sources=searched_sources, snapshot_id=snapshot_id,
        call_count=result.network_calls,
        scopes=[{"source": source, "origin": origin, "destination": destination,
                 "cabin": code, "date_from": start_date, "date_to": end_date,
                 "scope_kind": "search"}
                for source in searched_sources for code in requested_cabins],
    ) | {
        "network_calls": result.network_calls,
        "cache_hits": result.cache_hits,
        "searched_sources": searched_sources,
        "not_tracked_sources": not_tracked,
        "coverage": coverage,
        # v1.6 outcome contract: "searched" or "partial" (a mid-pagination
        # backoff kept the fetched pages). Skip/failed never reach here —
        # they raise before any page lands and callers type them.
        "status": result.status,
        "status_reason": result.reason,
    }


async def run_watched_route_refresh(
    client: SeatsAeroClient, conn: sqlite3.Connection, sources: Sequence[str],
    snapshot_id: int | None = None,
) -> JobResult:
    """Refresh each exact watched route once, sharing one nightly snapshot."""

    ensure_schema(conn)
    job_id = _job_start(conn, "watched_routes")
    routes = [tuple(row) for row in conn.execute(
        "SELECT DISTINCT upper(origin),upper(destination) FROM watchlist "
        "WHERE origin IS NOT NULL AND destination IS NOT NULL ORDER BY 1,2"
    )]
    if not routes:
        result = JobResult("succeeded", 0, 0, snapshot_id, "No exact routes watched.")
        _job_finish(conn, job_id, result)
        return result
    calls_before = client.network_calls
    written = 0
    try:
        for origin, destination in routes:
            stored = await refresh_search(
                client, conn, origin=origin, destination=destination,
                sources=sources, cabins="economy,premium,business,first",
                snapshot_id=snapshot_id,
            )
            snapshot_id = stored["snapshot_id"]
            written += stored["rows_written"]
        result = JobResult(
            "succeeded", client.network_calls - calls_before, written, snapshot_id
        )
    except (SeatsAeroDisabled, QuotaBackoff) as exc:
        state = "partial" if snapshot_id is not None else "skipped"
        result = JobResult(
            state, client.network_calls - calls_before, written, snapshot_id, str(exc)
        )
    except Exception as exc:
        result = JobResult(
            "failed", client.network_calls - calls_before, written, snapshot_id, str(exc)
        )
        _job_finish(conn, job_id, result)
        raise
    _job_finish(conn, job_id, result)
    return result


async def run_booked_segment_refresh(
    client: SeatsAeroClient, conn: sqlite3.Connection, sources: Sequence[str],
    snapshot_id: int | None = None,
) -> JobResult:
    """Refresh future booked routes/dates; trip details enable same-flight fallback."""

    ensure_schema(conn)
    job_id = _job_start(conn, "booked_segments")
    segments = [tuple(row) for row in conn.execute(
        "SELECT DISTINCT departure_date,upper(origin),upper(destination) FROM segments "
        "WHERE departure_date>=? ORDER BY departure_date,origin,destination",
        (date.today().isoformat(),),
    )]
    if not segments:
        result = JobResult("succeeded", 0, 0, snapshot_id, "No future booked segments.")
        _job_finish(conn, job_id, result)
        return result
    calls_before = client.network_calls
    written = 0
    try:
        for departure, origin, destination in segments:
            stored = await refresh_search(
                client, conn, origin=origin, destination=destination,
                sources=sources, start_date=departure, end_date=departure,
                cabins="business", snapshot_id=snapshot_id,
            )
            snapshot_id = stored["snapshot_id"]
            written += stored["rows_written"]
        result = JobResult(
            "succeeded", client.network_calls - calls_before, written, snapshot_id
        )
    except (SeatsAeroDisabled, QuotaBackoff) as exc:
        state = "partial" if snapshot_id is not None else "skipped"
        result = JobResult(
            state, client.network_calls - calls_before, written, snapshot_id, str(exc)
        )
    except Exception as exc:
        result = JobResult(
            "failed", client.network_calls - calls_before, written, snapshot_id, str(exc)
        )
        _job_finish(conn, job_id, result)
        raise
    _job_finish(conn, job_id, result)
    return result


async def run_route_coverage_refresh(
    client: SeatsAeroClient, conn: sqlite3.Connection, sources: Sequence[str],
) -> JobResult:
    """Monthly local coverage refresh, one routes call per program."""

    ensure_schema(conn)
    job_id = _job_start(conn, "route_coverage")
    calls_before = client.network_calls
    written = 0
    try:
        for source in sources:
            rows = await client.routes(source, force_refresh=True)
            written += store_program_routes(conn, source, rows)
        result = JobResult(
            "succeeded", client.network_calls - calls_before, written, None
        )
    except (SeatsAeroDisabled, QuotaBackoff) as exc:
        result = JobResult(
            "skipped", client.network_calls - calls_before, written, None, str(exc)
        )
    except Exception as exc:
        result = JobResult(
            "failed", client.network_calls - calls_before, written, None, str(exc)
        )
        _job_finish(conn, job_id, result)
        raise
    _job_finish(conn, job_id, result)
    return result


async def run_spend_down_refresh(
    client: SeatsAeroClient,
    conn: sqlite3.Connection,
    sweeps_path: str | Path,
    snapshot_id: int | None = None,
) -> JobResult:
    """Refresh broad availability for locally marked spend-down currencies."""

    ensure_schema(conn)
    job_id = _job_start(conn, "spend_down_programs")
    held_codes = {
        str(row[0]).lower() for row in conn.execute(
            "SELECT DISTINCT COALESCE(NULLIF(program_code,''),program,'') FROM assets "
            "WHERE spend_down=1 AND amount>0"
        ) if row[0]
    }
    cfg = json.loads(Path(sweeps_path).read_text())
    sweeps = cfg.get("sweeps", cfg if isinstance(cfg, list) else [])
    selected = [
        item for item in sweeps
        if held_codes.intersection(PROGRAM_ALIASES.get(
            str(item.get("source", "")).lower(), (str(item.get("source", "")).lower(),)
        ))
    ]
    if not selected:
        result = JobResult(
            "succeeded", 0, 0, snapshot_id, "No funded spend-down program configured."
        )
        _job_finish(conn, job_id, result)
        return result
    calls_before = client.network_calls
    written = 0
    try:
        for item in selected:
            source = str(item["source"]).lower()
            response = await client.availability(
                source=source,
                origin_region=item["origin_region"],
                destination_region=item["destination_region"],
                cabin=item.get("cabin"), take=1000,
            )
            normal = normalise_many(response.items)
            code = cabin_code(item.get("cabin")) or "*"
            scopes = _sweep_route_scopes(
                conn, source, str(item["origin_region"]),
                str(item["destination_region"]), code, normal,
            )
            stored = store_awards(
                conn, normal, sources=[source], scopes=scopes,
                snapshot_id=snapshot_id, call_count=response.network_calls,
            )
            snapshot_id = stored["snapshot_id"]
            written += stored["rows_written"]
        result = JobResult(
            "succeeded", client.network_calls - calls_before, written, snapshot_id
        )
    except (SeatsAeroDisabled, QuotaBackoff) as exc:
        state = "partial" if snapshot_id is not None else "skipped"
        result = JobResult(
            state, client.network_calls - calls_before, written, snapshot_id, str(exc)
        )
    except Exception as exc:
        result = JobResult(
            "failed", client.network_calls - calls_before, written, snapshot_id, str(exc)
        )
        _job_finish(conn, job_id, result)
        raise
    _job_finish(conn, job_id, result)
    return result


async def run_reverse_reachability_refresh(
    client: SeatsAeroClient,
    conn: sqlite3.Connection,
    destination: str = "SFO",
) -> JobResult:
    """Refresh the weekly reverse-reachability shortlist without a snapshot."""

    ensure_schema(conn)
    job_id = _job_start(conn, "reverse_reachability")
    calls_before = client.network_calls
    try:
        rows = await client.destinations(
            destination_airport=destination.upper(), force_refresh=True
        )
        stamp = now_iso()
        parsed = []
        for row in rows:
            origin = _destination_airport(row, reverse=True)
            if not origin:
                continue
            parsed.append((
                destination.upper(), origin,
                str(_get(row, "Source", "source", default="")).lower(),
                _business_price(row), json.dumps(row, separators=(",", ":")), stamp,
            ))
        conn.execute(
            "DELETE FROM award_reverse_reachability WHERE destination=?",
            (destination.upper(),),
        )
        conn.executemany(
            "INSERT INTO award_reverse_reachability "
            "(destination,origin,source,business_miles,payload_json,refreshed_at) "
            "VALUES (?,?,?,?,?,?)",
            parsed,
        )
        conn.commit()
        result = JobResult(
            "succeeded", client.network_calls - calls_before, len(parsed), None
        )
    except (SeatsAeroDisabled, QuotaBackoff) as exc:
        result = JobResult(
            "skipped", client.network_calls - calls_before, 0, None, str(exc)
        )
    except Exception as exc:
        result = JobResult(
            "failed", client.network_calls - calls_before, 0, None, str(exc)
        )
        _job_finish(conn, job_id, result)
        raise
    _job_finish(conn, job_id, result)
    return result


def _scope_fingerprint(sweeps_path: str | Path) -> str:
    cfg = json.loads(Path(sweeps_path).read_text())
    sweeps = cfg.get("sweeps", cfg if isinstance(cfg, list) else [])
    canonical = sorted(
        [{
            "source": str(item.get("source", "")).lower(),
            "origin_region": str(item.get("origin_region", "")),
            "destination_region": str(item.get("destination_region", "")),
            "cabin": str(item.get("cabin", "")),
        } for item in sweeps],
        key=lambda item: (
            item["source"], item["origin_region"],
            item["destination_region"], item["cabin"],
        ),
    )
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _last_job_start(
    conn: sqlite3.Connection, name: str, *, include_skipped: bool = False,
) -> datetime | None:
    states = (
        "(state='succeeded' OR (state='partial' AND snapshot_id IS NOT NULL) "
        "OR state='skipped')"
        if include_skipped else
        "(state='succeeded' OR (state='partial' AND snapshot_id IS NOT NULL))"
    )
    row = conn.execute(
        f"SELECT started_at FROM award_job_runs WHERE job_name=? AND {states} "
        "ORDER BY started_at DESC LIMIT 1", (name,),
    ).fetchone()
    if not row:
        return None
    try:
        parsed = datetime.fromisoformat(row[0])
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).astimezone(timezone.utc)


def _job_is_due(
    conn: sqlite3.Connection, name: str, cadence: str, now: datetime,
    *, include_skipped: bool = False,
) -> bool:
    prior = _last_job_start(conn, name, include_skipped=include_skipped)
    if prior is None:
        return True
    if cadence == "daily":
        return prior.date() < now.date()
    if cadence == "weekly":
        return now - prior >= timedelta(days=7)
    if cadence == "monthly":
        return (prior.year, prior.month) != (now.year, now.month)
    raise ValueError(f"unknown cadence {cadence}")


async def run_scheduled_award_cycle(
    client: SeatsAeroClient,
    conn: sqlite3.Connection,
    sources: Sequence[str],
    sweeps_path: str | Path,
    *,
    destination: str = "SFO",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run only jobs due according to durable job timestamps."""

    ensure_schema(conn)
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    outcomes: dict[str, Any] = {}
    include_skipped = not client.enabled
    if _job_is_due(
        conn, "award_daily", "daily", stamp, include_skipped=include_skipped
    ):
        parent_job = _job_start(conn, "award_daily")
        snapshot_id: int | None = None
        try:
            # Broad summaries first; exact watched/booked searches run last so
            # their inline trip detail wins when a natural key overlaps.
            sweep = await run_sweeps(client, conn, sweeps_path, snapshot_id)
            snapshot_id = sweep.snapshot_id
            spend = await run_spend_down_refresh(
                client, conn, sweeps_path, snapshot_id
            )
            snapshot_id = spend.snapshot_id
            watched = await run_watched_route_refresh(
                client, conn, sources, snapshot_id
            )
            snapshot_id = watched.snapshot_id
            booked = await run_booked_segment_refresh(
                client, conn, sources, snapshot_id
            )
            snapshot_id = booked.snapshot_id
            parts = [sweep, spend, watched, booked]
            states = {part.state for part in parts}
            state = (
                "partial" if "partial" in states or ("skipped" in states and snapshot_id)
                else "skipped" if "skipped" in states else "succeeded"
            )
            if snapshot_id is not None and sweep.state == "succeeded":
                conn.execute(
                    "INSERT INTO award_nightly_snapshots "
                    "(snapshot_id,scope_fingerprint,completed_at,state) VALUES (?,?,?,?) "
                    "ON CONFLICT(snapshot_id) DO UPDATE SET "
                    "scope_fingerprint=excluded.scope_fingerprint,"
                    "completed_at=excluded.completed_at,state=excluded.state",
                    (snapshot_id, _scope_fingerprint(sweeps_path), now_iso(), "succeeded"),
                )
                conn.commit()
            mispriced = detect_mispricing(conn, snapshot_id=snapshot_id) if snapshot_id else []
            devaluations = [
                detect_devaluations(conn, source) for source in sources
            ] if snapshot_id and sweep.state == "succeeded" else []
            detail = json.dumps({
                "parts": {name: value.state for name, value in (
                    ("sweeps", sweep), ("spend_down", spend),
                    ("watched", watched), ("booked", booked),
                )},
                "mispriced": len(mispriced),
                "devaluations": sum(len(item.get("detections", [])) for item in devaluations),
            }, separators=(",", ":"))
            daily = JobResult(
                state, sum(part.calls for part in parts),
                sum(part.rows_written for part in parts), snapshot_id, detail,
            )
            _job_finish(conn, parent_job, daily)
            outcomes["daily"] = daily.__dict__
            outcomes["mispriced"] = mispriced
            outcomes["devaluations"] = devaluations
        except Exception as exc:
            failed = JobResult("failed", 0, 0, snapshot_id, str(exc))
            _job_finish(conn, parent_job, failed)
            raise
    if _job_is_due(
        conn, "reverse_reachability", "weekly", stamp,
        include_skipped=include_skipped,
    ):
        outcomes["reverse_reachability"] = (
            await run_reverse_reachability_refresh(client, conn, destination)
        ).__dict__
    if _job_is_due(
        conn, "route_coverage", "monthly", stamp,
        include_skipped=include_skipped,
    ):
        outcomes["route_coverage"] = (
            await run_route_coverage_refresh(client, conn, sources)
        ).__dict__
    return outcomes


async def award_scheduler(
    client: SeatsAeroClient,
    db_path: str | Path,
    sources: Sequence[str],
    sweeps_path: str | Path,
    stop: asyncio.Event,
    *,
    destination: str = "SFO",
    poll_seconds: float = 3600,
) -> None:
    """Durable unattended scheduler; hourly checks, never a tight loop."""

    from app import db

    while not stop.is_set():
        conn = db.pooled_connection(db_path)
        try:
            await run_scheduled_award_cycle(
                client, conn, sources, sweeps_path, destination=destination
            )
        except Exception as exc:  # keep later due jobs alive after an upstream failure
            client.log.exception("scheduled award cycle failed: %s", exc)
        finally:
            conn.close()
        try:
            await asyncio.wait_for(stop.wait(), timeout=max(300.0, poll_seconds))
        except asyncio.TimeoutError:
            pass


def booked_segment_fallbacks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_schema(conn)
    segments = [dict(row) for row in conn.execute(
        "SELECT s.*,b.total_paid,b.currency,b.confirmation,t.party_size "
        "FROM segments s JOIN bookings b ON b.id=s.booking_id "
        "LEFT JOIN trips t ON t.id=b.trip_id "
        "LEFT JOIN latest_observations lo ON lo.departure_date=s.departure_date "
        "AND lo.flight_number=s.flight_number AND lo.origin=s.origin "
        "AND lo.destination=s.destination AND lo.fare_class=COALESCE(s.upgrade_target_class,'PZ') "
        "WHERE s.upgrade_status IN ('waitlisted','requested') "
        "OR (COALESCE(s.upgrade_status,'none')!='cleared' AND lo.seats IS NULL) "
        "ORDER BY s.departure_date,s.seq"
    )]
    out = []
    for seg in segments:
        party_size = int(seg.get("party_size") or 1)
        flight_key = canonical_flight_key(seg["flight_number"])
        options = [dict(row) for row in conn.execute(
            "SELECT * FROM latest_award_itineraries WHERE departure_date=? "
            "AND origin=? AND destination=? AND cabin='J' AND flight_key=? "
            f"AND raw_available=1 AND mileage_cost IS NOT NULL ORDER BY {AWARD_ORDER_SQL}",
            (seg["departure_date"], seg["origin"].upper(), seg["destination"].upper(),
             flight_key),
        )]
        matching_by_source: dict[str, dict[str, Any]] = {}
        for award in options:
            seats = award.get("remaining_seats")
            if seats is not None and int(seats) < party_size:
                continue
            prior = matching_by_source.get(award["source"])
            if prior is None or _choice_key(award) < _choice_key(prior):
                matching_by_source[award["source"]] = award
        matching = sorted(matching_by_source.values(), key=award_sort_key)
        if not matching:
            continue
        ua_segments = conn.execute(
            "SELECT COUNT(*) FROM segments WHERE booking_id=? "
            "AND upper(COALESCE(operating_carrier,'UA'))='UA'", (seg["booking_id"],)
        ).fetchone()[0] or 1
        forfeited = round(float(seg["total_paid"] or 0) * 0.9 / ua_segments)
        record = {
            "segment_id": seg["id"], "flight_number": seg["flight_number"],
            "departure_date": seg["departure_date"], "origin": seg["origin"],
            "destination": seg["destination"], "party_size": party_size,
            "awards": matching,
            "forfeited_pqp_estimate": forfeited if seg["total_paid"] is not None else None,
            "pqp_note": (
                f"Award earns 0 PQP · about {forfeited} PQP forfeited (estimate)"
                if seg["total_paid"] is not None
                else "Award earns 0 PQP · forfeited PQP unavailable without a paid fare"
            ),
        }
        if seg["total_paid"] is not None:
            record["credit_return"] = seg["total_paid"]
            record["credit_currency"] = seg["currency"]
        out.append(record)
    return out


def detect_mispricing(
    conn: sqlite3.Connection,
    threshold: float = 0.40,
    *,
    snapshot_id: int | None = None,
) -> list[dict[str, Any]]:
    ensure_schema(conn)
    snapshot_filter = " AND snapshot_id=?" if snapshot_id is not None else ""
    params: tuple[Any, ...] = (snapshot_id,) if snapshot_id is not None else ()
    rows = [dict(row) for row in conn.execute(
        "SELECT * FROM latest_award_itineraries WHERE raw_available=1 AND taxes_known=1 "
        "AND mileage_cost IS NOT NULL AND flight_key!=''" + snapshot_filter + " "
        "ORDER BY departure_date,flight_key,cabin,source,mileage_cost"
    , params)]
    groups: dict[tuple[str, str, str, str, str], dict[str, dict[str, Any]]] = {}
    for row in rows:
        key = (
            row["departure_date"], row["origin"], row["destination"],
            row["cabin"], row["flight_key"],
        )
        by_source = groups.setdefault(key, {})
        prior = by_source.get(row["source"])
        if prior is None or _choice_key(row) < _choice_key(prior):
            by_source[row["source"]] = row
    found = []
    stamp = now_iso()
    for key, by_source in groups.items():
        options = list(by_source.values())
        if len(options) < 3:
            continue
        middle = float(median([row["mileage_cost"] for row in options]))
        for row in options:
            if middle <= 0 or row["mileage_cost"] > middle * (1 - threshold):
                continue
            discount = (middle - row["mileage_cost"]) / middle
            record = {
                **row, "median_mileage": middle, "programs_sampled": len(options),
                "discount_pct": round(discount * 100, 1),
            }
            conn.execute(
                "INSERT OR IGNORE INTO award_mispricing "
                "(detected_at,snapshot_id,source,departure_date,origin,destination,cabin,"
                "flight_key,flight_numbers,mileage_cost,median_mileage,programs_sampled,"
                "discount_pct) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    stamp, row["snapshot_id"], row["source"], row["departure_date"],
                    row["origin"], row["destination"], row["cabin"], row["flight_key"],
                    row.get("flight_numbers"), row["mileage_cost"], middle, len(options),
                    round(discount * 100, 1),
                ),
            )
            found.append(record)
    conn.commit()
    return found


def detect_devaluations(conn: sqlite3.Connection, source: str,
                        minimum_snapshots: int = 30) -> dict[str, Any]:
    """Persist broad ≥15% shifts, gated at 30 snapshots and 20 route-dates."""

    ensure_schema(conn)
    source = source.lower()
    latest_scope = conn.execute(
        "SELECT n.scope_fingerprint FROM award_nightly_snapshots n "
        "JOIN award_snapshot_programs p ON p.snapshot_id=n.snapshot_id "
        "WHERE p.source=? AND n.state='succeeded' ORDER BY n.snapshot_id DESC LIMIT 1",
        (source,),
    ).fetchone()
    fingerprint = latest_scope[0] if latest_scope else None
    snapshots = [row[0] for row in conn.execute(
        "SELECT n.snapshot_id FROM award_nightly_snapshots n "
        "JOIN award_snapshot_programs p ON p.snapshot_id=n.snapshot_id "
        "WHERE p.source=? AND n.state='succeeded' AND n.scope_fingerprint=? "
        "ORDER BY n.snapshot_id",
        (source, fingerprint),
    )] if fingerprint else []
    if len(snapshots) < minimum_snapshots:
        return {"gated": True, "source": source, "sample": len(snapshots),
                "required": minimum_snapshots,
                "message": f"{len(snapshots)} comparable nightly sweep snapshots · "
                           f"need {minimum_snapshots} for devaluation detection"}
    previous, current = snapshots[-2:]
    prior_rows = {(
        row["departure_date"], row["origin"], row["destination"], row["cabin"]
    ): dict(row) for row in conn.execute(
        "SELECT DISTINCT o.* FROM award_observations o "
        "JOIN award_snapshot_scopes sc ON sc.snapshot_id=o.snapshot_id "
        "AND sc.source=o.source AND sc.origin=o.origin AND sc.destination=o.destination "
        "AND (sc.cabin=o.cabin OR sc.cabin='*') "
        "WHERE o.snapshot_id=? AND o.source=? AND o.mileage_cost IS NOT NULL "
        "AND sc.scope_kind='availability'", (previous, source)
    )}
    current_rows = {(
        row["departure_date"], row["origin"], row["destination"], row["cabin"]
    ): dict(row) for row in conn.execute(
        "SELECT DISTINCT o.* FROM award_observations o "
        "JOIN award_snapshot_scopes sc ON sc.snapshot_id=o.snapshot_id "
        "AND sc.source=o.source AND sc.origin=o.origin AND sc.destination=o.destination "
        "AND (sc.cabin=o.cabin OR sc.cabin='*') "
        "WHERE o.snapshot_id=? AND o.source=? AND o.mileage_cost IS NOT NULL "
        "AND sc.scope_kind='availability'", (current, source)
    )}
    detections = []
    for cabin in CABINS:
        shared = sorted(key for key in prior_rows.keys() & current_rows.keys() if key[3] == cabin)
        comparable = [
            (key, (current_rows[key]["mileage_cost"] - prior_rows[key]["mileage_cost"])
             / prior_rows[key]["mileage_cost"])
            for key in shared if prior_rows[key]["mileage_cost"] > 0
        ]
        shifts = [shift for _, shift in comparable]
        if len(shifts) < 20:
            continue
        affected_keys = [key for key, shift in comparable if shift >= 0.15]
        routes = {(key[1], key[2]) for key, _ in comparable}
        affected_routes = {(key[1], key[2]) for key in affected_keys}
        median_shift = float(median(shifts))
        route_gate = max(5, math.ceil(len(routes) * 0.5))
        if median_shift < 0.15 or len(affected_routes) < route_gate:
            continue
        record = {
            "source": source, "cabin": cabin, "previous_snapshot_id": previous,
            "current_snapshot_id": current, "route_dates_affected": len(affected_keys),
            "route_dates_tracked": len(shifts), "routes_affected": len(affected_routes),
            "routes_tracked": len(routes), "median_shift_pct": round(median_shift * 100, 1),
        }
        conn.execute(
            "INSERT OR IGNORE INTO award_devaluations "
            "(detected_at,source,cabin,previous_snapshot_id,current_snapshot_id,"
            "route_dates_affected,route_dates_tracked,routes_affected,routes_tracked,"
            "median_shift_pct) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (now_iso(), source, cabin, previous, current, len(affected_keys), len(shifts),
             len(affected_routes), len(routes), record["median_shift_pct"]),
        )
        detections.append(record)
    conn.commit()
    return {"gated": False, "source": source, "sample": len(snapshots),
            "detections": detections}
