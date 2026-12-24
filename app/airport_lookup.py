"""The ONE shared airport/city resolver behind every lookup field.

Bundle 5: suggestions rank by how well they match the typed query — never by
distance. Tiers, best to worst:

  0  exact IATA / metro code   (SFO -> SFO; QBA -> QBA)
  1  IATA / metro code prefix  (SF  -> SFO, SFB, ...)
  2  city or airport-name starts-with  (San Fr -> San Francisco airports)
  3  city or airport-name contains     (bay area -> QBA)

Within a tier: airports before metro codes, then (in the two NAME tiers
only) intercontinental gateways before other airports, then distance from
the home airport (when its coordinates are known), then code. Distance and
significance are only ever tiebreaks inside a tier, so a distant exact
match always outranks a nearby non-match, and a weak match at a major
airport never outranks a strong match at a minor one (v1.3 FQ-10: "frank"
must put Frankfurt above Frankfort's Capital City field; "SFO" must never
return Milan — the Bundle 5 tiers are untouched). The distance string shown
to the user is measured from the home airport; when home is unknown it is
omitted entirely, never guessed from another anchor.

Metro/region codes come from config/multicity_codes.json (Seats.aero codes:
PAR, QBA, EUR, ...). They are bookable and belong in route fields; country
"regions" in the SerpApi sense no longer exist here because the resolver
reads ref/user airports, which contain only airports.
"""

from __future__ import annotations

import json
import math
import sqlite3
from functools import lru_cache
from typing import Any

from app import config, multicity, refdata

KM_TO_MI = 0.621371


@lru_cache(maxsize=1)
def _gateway_codes() -> frozenset[str]:
    """Intercontinental gateways (config/continent_gateways.json) — the
    significance signal for name-tier ranking. Same list RouteMaxx uses for
    trunk-hub scoring."""
    path = config.ROOT / "config" / "continent_gateways.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return frozenset()
    codes: set[str] = set()
    for group in (data.get("gateways") or {}).values():
        codes.update(str(c).upper() for c in group)
    return frozenset(codes)


def _tier(q_upper: str, q_lower: str, code: str,
          city: str | None, name: str | None) -> int | None:
    """Match-quality tier for one candidate; None = no match at all."""
    if code == q_upper:
        return 0
    if code.startswith(q_upper):
        return 1
    city_l = (city or "").lower()
    name_l = (name or "").lower()
    if city_l.startswith(q_lower) or name_l.startswith(q_lower):
        return 2
    if q_lower in city_l or q_lower in name_l:
        return 3
    return None


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2)
         * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _home_coords(conn: sqlite3.Connection,
                 home: str | None) -> tuple[float, float] | None:
    if not home:
        return None
    row = refdata.resolve_airport(conn, home)
    if not row or row.get("latitude") is None or row.get("longitude") is None:
        return None
    return float(row["latitude"]), float(row["longitude"])


def suggest(conn: sqlite3.Connection, q: str, *, home: str | None = None,
            limit: int = 8) -> list[dict[str, Any]]:
    """Ranked suggestions for a typed query. See the module docstring."""
    text = (q or "").strip()
    if len(text) < 2:
        return []
    q_upper, q_lower = text.upper(), text.lower()
    like_prefix, like_any = f"{text}%", f"%{text}%"

    seen: set[str] = set()
    rows: list[sqlite3.Row] = []
    # user_airports (parsed confirmations) beat ref_airports on collision,
    # mirroring refdata.resolve_airport.
    for table in ("user_airports", "ref_airports"):
        for r in conn.execute(
                f"SELECT iata, name, city, country, latitude, longitude"
                f" FROM {table}"
                f" WHERE iata LIKE ? OR city LIKE ? OR name LIKE ?",
                (like_prefix, like_any, like_any)):
            if r["iata"] and r["iata"] not in seen:
                seen.add(r["iata"])
                rows.append(r)

    home_pt = _home_coords(conn, home)
    home_iata = home.strip().upper() if home else None

    scored: list[tuple[tuple, dict[str, Any]]] = []
    for r in rows:
        tier = _tier(q_upper, q_lower, r["iata"], r["city"], r["name"])
        if tier is None:
            continue
        dist_km = None
        if home_pt and r["latitude"] is not None and r["longitude"] is not None:
            dist_km = _haversine_km(home_pt[0], home_pt[1],
                                    float(r["latitude"]), float(r["longitude"]))
        distance = (f"{dist_km * KM_TO_MI:,.0f} mi"
                    if dist_km is not None and r["iata"] != home_iata else None)
        place = ", ".join(p for p in (r["city"], r["country"]) if p)
        # Significance is a NAME-tier tiebreak only (FQ-10): tiers 0/1 keep
        # Bundle 5's ordering byte-for-byte.
        significance = 0 if tier < 2 else (0 if r["iata"] in _gateway_codes() else 1)
        scored.append((
            (tier, 0, significance,
             dist_km if dist_km is not None else float("inf"), r["iata"]),
            {"type": "airport",
             "name": place or r["name"],
             "airports": [{"iata": r["iata"], "name": r["name"],
                           "distance": distance}]},
        ))

    for code in multicity.codes().values():
        tier = _tier(q_upper, q_lower, code["code"], None, code["name"])
        if tier is None:
            continue
        scored.append((
            (tier, 1, 0, float("inf"), code["code"]),
            {"type": "region", "code": code["code"], "name": code["name"],
             "airports": list(code["airports"])},
        ))

    scored.sort(key=lambda pair: pair[0])
    return [entry for _, entry in scored[:limit]]
