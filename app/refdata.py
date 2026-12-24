"""Reference data: bundled airports/carriers/revenue classes, plus the
three-layer resolution order from spec §2.5 — user_* first, then the user's
own observations, then ref_* tables. A user correction always wins.
"""

import csv
import json
import logging
import math
import sqlite3
from pathlib import Path

from app.config import ROOT

log = logging.getLogger("cleared.refdata")

REVENUE_CLASSES = json.loads((ROOT / "config" / "fare_classes_revenue.json").read_text())
CARRIERS = json.loads((ROOT / "config" / "carriers.json").read_text())
FARE_CLASSES = json.loads((ROOT / "config" / "fare_classes.json").read_text())


def class_priority_order() -> list[str]:
    """Fare classes by config priority, never alphabetical (§5.3).

    Single source of truth for every list, filter, legend and column order in
    the app — the server sorts by it, and the client re-reads it from
    /api/fare-classes rather than hardcoding a sequence.
    """
    classes = [code for code, row in FARE_CLASSES.items()
               if len(code) == 2 and code.isalpha() and isinstance(row, dict)
               and isinstance(row.get("priority"), int)]
    return sorted(classes, key=lambda c: FARE_CLASSES[c]["priority"])


# OpenFlights airports.dat column order, for the headerless form of the file.
# 0 id, 1 name, 2 city, 3 country, 4 IATA, 5 ICAO, 6 lat, 7 lon, 8 altitude,
# 9 UTC offset, 10 DST, 11 tz name, 12 type, 13 source.
_OPENFLIGHTS_COLUMNS = {"iata": 4, "icao": 5, "name": 1, "city": 2, "country": 3,
                        "latitude": 6, "longitude": 7, "tz_offset": 9, "tz": 11}


def _airport_rows(path: Path) -> list[tuple]:
    """Read config/airports.csv in either shape it comes in.

    The bundled file has sometimes been a named-column CSV and sometimes raw
    OpenFlights `airports.dat`, which has no header at all. Sniffing the
    first line costs nothing and means replacing the file with either form
    does not silently empty the airport table.
    """
    with open(path, newline="", encoding="utf-8") as f:
        first = f.readline()
        f.seek(0)
        headed = "iata" in first.lower().split(",")[0:14] or "iata" in first.lower()
        reader = csv.DictReader(f) if headed else csv.reader(f)

        def get(row, key):
            if headed:
                return row.get(key)
            i = _OPENFLIGHTS_COLUMNS[key]
            return row[i] if i < len(row) else None

        def number(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        rows = []
        for r in reader:
            iata = (get(r, "iata") or "").strip().strip('"')
            # OpenFlights uses \N for "no IATA code"; those rows are unusable.
            if len(iata) != 3 or not iata.isalpha():
                continue
            rows.append((
                iata.upper(), (get(r, "icao") or "").strip().strip('"') or None,
                (get(r, "name") or "").strip(), (get(r, "city") or "").strip(),
                (get(r, "country") or "").strip(),
                number(get(r, "latitude")) or 0.0, number(get(r, "longitude")) or 0.0,
                number(get(r, "tz_offset")), (get(r, "tz") or "").strip() or None,
            ))
    log.info("read %d airports from %s (%s)", len(rows), path.name,
             "named columns" if headed else "OpenFlights layout")
    return rows


def load_ref_airports(conn: sqlite3.Connection) -> None:
    """First-boot load of config/airports.csv into ref_airports (idempotent)."""
    n = conn.execute("SELECT COUNT(*) FROM ref_airports").fetchone()[0]
    if n > 0:
        return
    path = ROOT / "config" / "airports.csv"
    if not path.exists():
        log.warning("config/airports.csv missing — airport names will not resolve")
        return
    rows = _airport_rows(path)
    conn.executemany(
        "INSERT OR IGNORE INTO ref_airports (iata, icao, name, city, country,"
        " latitude, longitude, tz_offset, tz, tz_name) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(*row, row[-1]) for row in rows])
    conn.commit()
    log.info("loaded %d airports into ref_airports", len(rows))


def load_bundled_reference(conn: sqlite3.Connection) -> None:
    """Load first-boot database-backed reference files idempotently."""
    load_ref_airports(conn)

    partners_path = ROOT / "config" / "transfer_partners.json"
    if partners_path.exists() and conn.execute(
            "SELECT COUNT(*) FROM transfer_partners").fetchone()[0] == 0:
        payload = json.loads(partners_path.read_text())
        captured = payload.get("_meta", {}).get("captured_on") or "bundled"
        conn.executemany(
            "INSERT INTO transfer_partners (from_program, to_program, ratio,"
            " transfer_time, minimum, active, updated_at) VALUES (?,?,?,?,?,1,?)",
            [(r["from"], r["to"], r["ratio"], r.get("transfer_time"),
              r.get("minimum"), captured) for r in payload.get("partners", [])],
        )
        log.info("loaded bundled transfer partners")

    bonuses_path = ROOT / "config" / "transfer_bonuses.json"
    if bonuses_path.exists() and conn.execute(
            "SELECT COUNT(*) FROM transfer_bonuses").fetchone()[0] == 0:
        payload = json.loads(bonuses_path.read_text())
        captured = payload.get("_meta", {}).get("captured_on") or "bundled"
        conn.executemany(
            "INSERT INTO transfer_bonuses (from_program, to_program, bonus_pct,"
            " starts_on, ends_on, is_targeted, verified_on_my_account, source, added_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            [(r["from_program"], r["to_program"], r["bonus_pct"], r.get("starts_on"),
              r["ends_on"], r.get("is_targeted", 0),
              r.get("verified_on_my_account", 0), r.get("source"), captured)
             for r in payload.get("bonuses", [])],
        )
        log.info("loaded bundled transfer bonuses")
    conn.commit()


def carrier_name(code: str | None) -> str | None:
    if not code:
        return None
    row = CARRIERS.get(code.upper(), CARRIERS.get("_default", {}))
    return row.get("name", "Partner carrier") if isinstance(row, dict) else str(row)


def resolve_airport(conn: sqlite3.Connection, iata: str) -> dict | None:
    """user_airports beats ref_airports. None = genuinely unknown code."""
    iata = iata.strip().upper()
    r = conn.execute("SELECT iata, name, city, country, latitude, longitude, tz"
                     " FROM user_airports WHERE iata = ?", (iata,)).fetchone()
    if r:
        return {**dict(r), "source": "user"}
    r = conn.execute("SELECT iata, name, city, country, latitude, longitude,"
                     " COALESCE(tz_name, tz) AS tz"
                     " FROM ref_airports WHERE iata = ?", (iata,)).fetchone()
    if r:
        return {**dict(r), "source": "ref"}
    return None


def resolve_flight(conn: sqlite3.Connection, flight_number: str,
                   departure_date: str | None) -> dict | None:
    """Autofill origin/destination/aircraft for a flight number.

    Order: user_flights, then an observation on the exact date, then the most
    recent observation of that flight on any date (marked inferred). None if
    nothing is known — the form falls back to manual entry silently.
    """
    fn = flight_number.strip().upper()
    r = conn.execute("SELECT origin, destination, aircraft, operating_carrier"
                     " FROM user_flights WHERE flight_number = ?", (fn,)).fetchone()
    if r:
        return {**dict(r), "source": "user", "inferred": False}
    if departure_date:
        r = conn.execute(
            "SELECT origin, destination, aircraft FROM observations"
            " WHERE flight_number = ? AND departure_date = ?"
            " ORDER BY snapshot_id DESC LIMIT 1", (fn, departure_date)).fetchone()
        if r:
            return {**dict(r), "operating_carrier": None, "source": "observations",
                    "inferred": False}
    r = conn.execute(
        "SELECT origin, destination, aircraft, departure_date FROM observations"
        " WHERE flight_number = ? ORDER BY snapshot_id DESC, departure_date DESC"
        " LIMIT 1", (fn,)).fetchone()
    if r:
        d = dict(r)
        return {"origin": d["origin"], "destination": d["destination"],
                "aircraft": d["aircraft"], "operating_carrier": None,
                "source": "observations", "inferred": True,
                "inferred_from_date": d["departure_date"]}
    return None


def upgrade_rule(cabin: str | None, fare_class: str | None) -> dict | None:
    """Derive the upgrade cost for a booked cabin + revenue class.

    Returns {to, target_class, pluspoints} — or {"eligible": False, "note"} for
    Basic Economy — or None when no upgrade path exists (already in business/
    first, or unknown inputs). Cabin disambiguates letters like A, which
    appears in both first and Premium Plus.
    """
    if not cabin or not fare_class:
        return None
    cfg = REVENUE_CLASSES.get(cabin)
    if not cfg:
        return None
    fc = fare_class.strip().upper()
    if "upgrade" in cfg:
        return dict(cfg["upgrade"]) if cfg["upgrade"] and fc in cfg["classes"] else None
    for rule in cfg.get("upgrade_rules", []):
        if fc in rule["classes"]:
            if rule.get("eligible") is False:
                return {"eligible": False, "note": rule.get("note", "Not upgrade-eligible")}
            # First matching rule wins: it is the default (business) path.
            return {k: rule[k] for k in ("to", "target_class", "pluspoints")}
    return None


def upgrade_rules_all(cabin: str | None, fare_class: str | None) -> list[dict]:
    """Every path out of this cabin/class (e.g. economy W: PZ 40 and RN 20)."""
    if not cabin or not fare_class:
        return []
    cfg = REVENUE_CLASSES.get(cabin)
    if not cfg:
        return []
    fc = fare_class.strip().upper()
    if "upgrade" in cfg:
        return [dict(cfg["upgrade"])] if cfg["upgrade"] and fc in cfg["classes"] else []
    out = []
    for rule in cfg.get("upgrade_rules", []):
        if fc in rule["classes"]:
            if rule.get("eligible") is False:
                return [{"eligible": False, "note": rule.get("note", "")}]
            out.append({k: rule[k] for k in ("to", "target_class", "pluspoints")})
    return out


def distance_km(conn: sqlite3.Connection, origin: str, destination: str) -> float | None:
    """Great-circle distance between two airports, for PQP allocation."""
    a = resolve_airport(conn, origin)
    b = resolve_airport(conn, destination)
    if not a or not b or a.get("latitude") is None or b.get("latitude") is None:
        return None
    lat1, lon1 = math.radians(a["latitude"]), math.radians(a["longitude"])
    lat2, lon2 = math.radians(b["latitude"]), math.radians(b["longitude"])
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 6371.0 * 2 * math.asin(math.sqrt(h))
