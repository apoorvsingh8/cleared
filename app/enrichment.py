"""Enrichment sources (§4): bonuses, valuations, release schedules, cash
quality, seat maps, on-time flags, surcharge reputation.

The three reference files live in config/reference/ and are hand-maintained
STATIC data. Every accessor returns their `last_updated` so a consumer can
render staleness as staleness — a stale bonus must read as stale, not as
fact. Two rules enforced here and everywhere downstream:

- cpp stays RAW. A live transfer bonus is a boolean flag plus detail, never
  a cpp adjustment.
- The three data states stay distinct: None/no rows = never observed ("—"),
  a real 0/empty list = observed empty, and "n/a" = structurally not
  applicable (e.g. surcharge level for a program whose taxes the API never
  reports).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any

from app import config

REFERENCE_DIR = config.ROOT / "config" / "reference"

# Median known award fees (dollars) per program, from OUR OWN accumulated
# observations. ≥ HIGH is the ▲ tooltip territory (LH/Aeroplan-style YQ).
SURCHARGE_HIGH_USD = 300.0
SURCHARGE_MEDIUM_USD = 100.0

# Programs whose taxes Seats.aero never reports — surcharge level is "n/a"
# for these, which is different from "no data yet".
from app.integrations.seatsaero import UNKNOWN_TAX_SOURCES

_cache: dict[str, tuple[float, Any]] = {}


def _load(name: str) -> dict[str, Any]:
    path = REFERENCE_DIR / name
    if not path.exists():
        return {}
    mtime = path.stat().st_mtime
    hit = _cache.get(name)
    if hit and hit[0] == mtime:
        return hit[1]
    data = json.loads(path.read_text())
    _cache[name] = (mtime, data)
    return data


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _parse_day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------- transfer bonuses

def bonuses_meta() -> dict[str, Any]:
    meta = _load("transfer_bonuses.json").get("_meta", {})
    return {"last_updated": meta.get("last_updated"), "static": True,
            "refresh": meta.get("refresh", "manual")}


def all_bonuses() -> dict[str, Any]:
    data = _load("transfer_bonuses.json")
    return {"bonuses": data.get("bonuses", []), **bonuses_meta()}


def bonus_for(program: str, on: date | None = None) -> dict[str, Any]:
    """Live-today transfer bonuses INTO `program` (Seats.aero source id).

    live means today ∈ [starts, ends] per the file's schema. The result is a
    FLAG + detail for the UI; it must never touch a cpp.
    """
    on = on or _today()
    key = str(program or "").lower()
    live = []
    for bonus in _load("transfer_bonuses.json").get("bonuses", []):
        if str(bonus.get("to", "")).lower() != key:
            continue
        starts = _parse_day(bonus.get("starts"))
        ends = _parse_day(bonus.get("ends"))
        if starts and ends and starts <= on <= ends:
            live.append({
                "from": bonus.get("from"), "bonus_pct": bonus.get("bonus_pct"),
                "starts": bonus.get("starts"), "ends": bonus.get("ends"),
                "note": bonus.get("note") or None,
            })
    return {"program": key, "live": bool(live), "bonuses": live,
            **bonuses_meta()}


# ------------------------------------------- bonus-file drift cross-check
# TWO transfer-bonus files coexist BY DESIGN (C1, v1.1):
#   config/reference/transfer_bonuses.json — hand-maintained FLAG source
#     (Seats.aero program ids, INTEGER-percent bonus_pct, starts+ends).
#     Drives the ▲ bonus flag and the optional cpp_shows_bonus display math.
#   config/transfer_bonuses.json — points.credit capture for Wallet
#     (issuer→program ratios/increments, FRACTIONAL bonus_pct, ends_on).
#     Drives transfer-path math. Richer schema; different maintenance feed.
# They are NOT merged: the Wallet file carries ratio/increment data the flag
# file has no use for, and the id namespaces differ. This check is the
# drift alarm the split requires: it compares the two on any given day and
# reports every disagreement, so an update to one that skips the other is
# loud instead of silent.

WALLET_BONUSES_PATH = config.ROOT / "config" / "transfer_bonuses.json"


def _norm_program(value: Any) -> str:
    return str(value or "").lower().replace("_", "").replace(" ", "")


def _load_wallet_bonuses() -> dict[str, Any]:
    if not WALLET_BONUSES_PATH.exists():
        return {}
    return json.loads(WALLET_BONUSES_PATH.read_text())


def bonus_files_cross_check(on: date | None = None,
                            reference: dict | None = None,
                            wallet: dict | None = None) -> dict[str, Any]:
    """Compare the two bonus files' LIVE (issuer → airline program) bonuses
    on a day. Airline-program scope only — the Wallet file also tracks hotel
    programs the flag file never covers; those are not drift."""
    on = on or _today()
    reference = reference if reference is not None else _load("transfer_bonuses.json")
    wallet = wallet if wallet is not None else _load_wallet_bonuses()

    ref_live: dict[tuple[str, str], float] = {}
    for bonus in reference.get("bonuses", []):
        starts, ends = _parse_day(bonus.get("starts")), _parse_day(bonus.get("ends"))
        if starts and ends and starts <= on <= ends:
            key = (_norm_program(bonus.get("from")), _norm_program(bonus.get("to")))
            pct = float(bonus.get("bonus_pct") or 0) / 100.0   # integer percent
            ref_live[key] = max(pct, ref_live.get(key, 0.0))

    wal_live: dict[tuple[str, str], float] = {}
    for bonus in wallet.get("bonuses", []):
        if bonus.get("to_kind") not in (None, "airline"):
            continue
        ends = _parse_day(bonus.get("ends_on"))
        if ends and on <= ends:
            key = (_norm_program(bonus.get("from_program")),
                   _norm_program(bonus.get("to_program")))
            pct = float(bonus.get("bonus_pct") or 0)           # fraction
            wal_live[key] = max(pct, wal_live.get(key, 0.0))

    disagreements = []
    for key in sorted(set(ref_live) | set(wal_live)):
        issuer, program = key
        ref_pct, wal_pct = ref_live.get(key), wal_live.get(key)
        if ref_pct is None:
            disagreements.append({
                "issuer": issuer, "program": program, "kind": "wallet_only",
                "wallet_pct": wal_pct,
                "detail": "live in the Wallet file, absent from the flag file"})
        elif wal_pct is None:
            disagreements.append({
                "issuer": issuer, "program": program, "kind": "reference_only",
                "reference_pct": ref_pct,
                "detail": "live in the flag file, absent from the Wallet file"})
        elif abs(ref_pct - wal_pct) > 0.001:
            disagreements.append({
                "issuer": issuer, "program": program, "kind": "pct_mismatch",
                "reference_pct": ref_pct, "wallet_pct": wal_pct,
                "detail": "both live but the percentages differ"})
    # 2.1 F3: an alarm that is always on stops being an alarm. The two
    # files are intentionally different-scope, so one-sided entries are
    # expected COVERAGE facts; only a value conflict on a pair both files
    # carry (what virginatlantic was) is real drift. `agree` gates on
    # conflicts alone; coverage stays visible but non-alarming.
    conflicts = [d for d in disagreements if d["kind"] == "pct_mismatch"]
    coverage = [d for d in disagreements if d["kind"] != "pct_mismatch"]
    return {
        "on": on.isoformat(),
        "agree": not conflicts,
        "conflicts": conflicts,
        "coverage": coverage,
        "disagreements": disagreements,   # legacy union, kept for readers
        "reference_last_updated": (reference.get("_meta") or {}).get("last_updated"),
        "wallet_captured_on": (wallet.get("_meta") or {}).get("captured_on"),
    }


# --------------------------------------------------------------- valuations

def valuations_meta() -> dict[str, Any]:
    meta = _load("points_valuations.json").get("_meta", {})
    return {"last_updated": meta.get("last_updated"),
            "basis": meta.get("basis"), "static": True}


def valuation(program: str) -> dict[str, Any]:
    """Cents-per-point for a program/currency, with the basis label the UI
    must show wherever a derived number appears ("at 1.4¢/pt")."""
    key = str(program or "").lower()
    cpp = _load("points_valuations.json").get("valuations", {}).get(key)
    return {
        "program": key,
        "cpp": float(cpp) if cpp is not None else None,
        "basis_label": (f"at {float(cpp):g}¢/pt" if cpp is not None else None),
        **valuations_meta(),
    }


def all_valuations() -> dict[str, Any]:
    vals = _load("points_valuations.json").get("valuations", {})
    return {"valuations": {k: float(v) for k, v in vals.items()},
            **valuations_meta()}


def wallet_net_position(conn: sqlite3.Connection) -> dict[str, Any]:
    """Wallet net position: every program balance × its file valuation.

    Balances with no valuation entry stay listed but unvalued (n/a) — they
    are excluded from the total rather than silently valued at zero.
    """
    vals = _load("points_valuations.json").get("valuations", {})
    positions = []
    total = 0.0
    for row in conn.execute(
        "SELECT lower(COALESCE(NULLIF(program_code,''),program,'')) AS code,"
        " SUM(amount) AS balance FROM assets GROUP BY 1 HAVING code!=''"
    ):
        code, balance = row["code"], float(row["balance"] or 0)
        cpp = vals.get(code)
        value = round(balance * float(cpp) / 100, 2) if cpp is not None else None
        if value is not None:
            total += value
        positions.append({
            "program": code, "balance": balance,
            "cpp": float(cpp) if cpp is not None else None,
            "value_usd": value,
            "basis_label": (f"at {float(cpp):g}¢/pt" if cpp is not None
                            else "no valuation on file"),
        })
    positions.sort(key=lambda p: -(p["value_usd"] or 0))
    return {"positions": positions, "total_usd": round(total, 2),
            "valued_programs": sum(1 for p in positions if p["value_usd"] is not None),
            "unvalued_programs": [p["program"] for p in positions
                                  if p["value_usd"] is None],
            **valuations_meta()}


# -------------------------------------------------------- release schedules

def schedules_meta() -> dict[str, Any]:
    meta = _load("award_release_schedules.json").get("_meta", {})
    return {"last_updated": meta.get("last_updated"), "static": True,
            "self_correcting": bool(meta.get("self_correcting"))}


def observed_release_days(conn: sqlite3.Connection, program: str,
                          minimum_sample: int = 30) -> dict[str, Any]:
    """Self-correction input: how many days before departure OUR snapshots
    first saw availability for this program. Median over route-dates."""
    days_out: list[int] = []
    for row in conn.execute(
        "SELECT o.departure_date AS dep, MIN(s.ingested_at) AS first_seen"
        " FROM award_observations o JOIN snapshots s ON s.id=o.snapshot_id"
        " WHERE o.source=? AND o.raw_available=1 AND o.mileage_cost IS NOT NULL"
        " GROUP BY o.departure_date, o.origin, o.destination, o.cabin",
        (str(program).lower(),),
    ):
        dep = _parse_day(row["dep"])
        seen = _parse_day(str(row["first_seen"])[:10])
        if dep and seen and dep >= seen:
            days_out.append((dep - seen).days)
    return {
        "sample": len(days_out),
        "observed_median_days_out": (float(median(days_out)) if days_out else None),
        "refined": len(days_out) >= minimum_sample,
        "minimum_sample": minimum_sample,
    }


def release_note(program: str,
                 conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """A pattern fact ("Aeroplan releases SWISS business ~1–3 days out"),
    static first, refined by observed first-seen timing once the app has
    accumulated enough of its own snapshots."""
    key = str(program or "").lower()
    entry = _load("award_release_schedules.json").get("schedules", {}).get(key)
    result: dict[str, Any] = {"program": key, **schedules_meta()}
    if not entry:
        result.update({"known": False, "pattern_fact": None})
        return result
    result.update({
        "known": True,
        "schedule_open_days": entry.get("schedule_open_days"),
        "upgrade_pz_window_days": entry.get("upgrade_pz_window_days"),
        "pattern_fact": entry.get("saver_release_note"),
    })
    if conn is not None:
        observed = observed_release_days(conn, key)
        result["observed"] = observed
        if observed["refined"]:
            result["pattern_fact"] = (
                f"{entry.get('saver_release_note')} · observed in this app: "
                f"first seen ~{observed['observed_median_days_out']:.0f} days out "
                f"(n={observed['sample']})"
            )
    return result


# ------------------------------------------------------------- cash quality

def price_history(conn: sqlite3.Connection, origin: str, destination: str,
                  cabin: str, departure_date: str | None = None) -> dict[str, Any]:
    """§4.4: the latest Google price_history series for the route plus our
    own observed route-low series (min per stored search batch)."""
    params: list[Any] = [origin.upper(), destination.upper(), cabin]
    clause = ""
    if departure_date:
        clause = " AND departure_date=?"
        params.append(departure_date)
    latest = conn.execute(
        "SELECT series_json, price_level, typical_low, typical_high, fetched_at"
        f" FROM cash_price_history WHERE origin=? AND destination=? AND cabin=?{clause}"
        " ORDER BY fetched_at DESC LIMIT 1", params).fetchone()
    google_series = None
    insight = None
    if latest:
        try:
            google_series = json.loads(latest["series_json"])
        except ValueError:
            google_series = None
        insight = {"price_level": latest["price_level"],
                   "typical_low": latest["typical_low"],
                   "typical_high": latest["typical_high"],
                   "fetched_at": latest["fetched_at"]}
    observed = [dict(row) for row in conn.execute(
        "SELECT fetched_at, MIN(price_usd) AS price_usd"
        f" FROM cash_observations WHERE origin=? AND destination=? AND cabin=?{clause}"
        " AND price_usd IS NOT NULL GROUP BY COALESCE(batch_key, fetched_at)"
        " ORDER BY fetched_at", params)]
    return {"origin": origin.upper(), "destination": destination.upper(),
            "cabin": cabin, "departure_date": departure_date,
            "google_series": google_series, "insight": insight,
            "observed_series": observed}


# ---------------------------------------------------------------- seat maps

def aerolopa_link(flight: str, aircraft: str | None = None) -> dict[str, Any]:
    """AeroLOPA deep-link for a flight — same resolver RouteMaxx uses, so
    sub-fleet handling never forks. Link out, never embed."""
    from app.routemaxx import aerolopa_url
    normal = str(flight or "").replace(" ", "").upper()
    return {"flight": normal, "aircraft": aircraft,
            "url": aerolopa_url(normal, normal[:2] or None, aircraft)}


# ------------------------------------------------------------ on-time flags

def ontime_flags(row: dict[str, Any]) -> dict[str, Any]:
    """§4.6 passthrough for a normalised cash row: both booleans, already
    parsed from the free SerpApi fields."""
    return {"often_delayed": bool(row.get("often_delayed")),
            "overnight": bool(row.get("overnight"))}


# ------------------------------------------------------- surcharge reputation

def surcharge_level(conn: sqlite3.Connection, program: str) -> dict[str, Any]:
    """Per-program surcharge reputation from OUR OWN award-taxes data.

    States are distinct on purpose: "n/a" (source never reports taxes),
    "no_data" (nothing observed yet — render "—"), or a computed
    low/medium/high with the sample size.
    """
    key = str(program or "").lower()
    if key in UNKNOWN_TAX_SOURCES:
        return {"program": key, "level": None, "state": "n/a",
                "message": "This source never reports taxes; no surcharge signal."}
    taxes = [float(row[0]) for row in conn.execute(
        "SELECT total_taxes FROM latest_awards WHERE source=? AND taxes_known=1"
        " AND total_taxes IS NOT NULL", (key,))]
    if not taxes:
        return {"program": key, "level": None, "state": "no_data",
                "sample": 0, "message": "No observed fees yet for this program."}
    mid = float(median(taxes))
    level = ("high" if mid >= SURCHARGE_HIGH_USD
             else "medium" if mid >= SURCHARGE_MEDIUM_USD else "low")
    return {"program": key, "level": level, "state": "computed",
            "median_fees_usd": round(mid, 2), "sample": len(taxes),
            "thresholds": {"medium": SURCHARGE_MEDIUM_USD,
                           "high": SURCHARGE_HIGH_USD}}
