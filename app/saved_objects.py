"""Saved-object model helpers (Bundle 1 §3).

A saved thing — a watch or a trip option — is a persisted LIVE object:
it keeps the original_query that created it (Refresh re-runs exactly that),
the full detail payload Search rendered (nothing flattens on save), and a
history time series (one Snapshot per re-price, grouped from per-axis check
rows). These helpers are shared by the watches API (api_serp) and the
trip-options API (api_saved) so the two kinds cannot drift apart.

Money conventions (db.py §SerpApi): cash values here are DOLLARS; Seats.aero
taxes were divided by 100 exactly once at ingest and are dollars by the time
they reach these tables. Nothing here multiplies or divides money.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any


def _parse(value: Any) -> Any:
    if value is None or value == "":
        return None
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def parse_watch_json(watch: dict) -> dict:
    """Parse the saved-object JSON columns on a watch row, in place."""
    watch["original_query"] = _parse(watch.get("original_query"))
    watch["detail"] = _parse(watch.get("detail"))
    watch["tracked_axes"] = _parse(watch.get("tracked_axes"))
    return watch


def tracked_axes(watch: dict) -> list[str]:
    """Axes this watch actively re-prices. NULL = legacy watch = both money
    axes. Upgrade is a local, zero-quota read and is always recorded."""
    axes = watch.get("tracked_axes")
    if isinstance(axes, str):
        axes = _parse(axes)
    if not axes:
        return ["cash", "award"]
    return [a for a in axes if a in ("cash", "award")]


def group_checks(rows: list[dict]) -> list[dict]:
    """Fold per-axis check rows into Snapshots (PRD §3): one entry per
    checked_at stamp carrying all three axes plus the note.

    Distinct states survive grouping: an axis absent from the stamp is
    absent from the snapshot (— never observed); an axis present with value
    NULL is an observed no-space/no-fare (rendered distinctly from 0).
    """
    grouped: dict[str, dict] = {}
    for row in rows:
        at = row["checked_at"]
        snap = grouped.setdefault(at, {"at": at, "note": None})
        axis = row["axis"]
        snap[axis] = row["value"]
        detail = _parse(row.get("detail"))
        if detail:
            snap[f"{axis}_detail"] = detail
        if row.get("note") and not snap["note"]:
            snap["note"] = row["note"]
    return sorted(grouped.values(), key=lambda s: s["at"], reverse=True)


def watch_snapshots(conn: sqlite3.Connection, watch_id: int,
                    limit: int = 30) -> list[dict]:
    rows = [dict(r) for r in conn.execute(
        "SELECT axis, value, detail, note, checked_at FROM watch_checks"
        " WHERE watch_id=? ORDER BY checked_at DESC LIMIT ?",
        (watch_id, limit * 4))]
    return group_checks(rows)[:limit]


def option_snapshots(conn: sqlite3.Connection, option_id: int,
                     limit: int = 30) -> list[dict]:
    rows = [dict(r) for r in conn.execute(
        "SELECT axis, value, detail, note, checked_at FROM trip_option_checks"
        " WHERE option_id=? ORDER BY checked_at DESC LIMIT ?",
        (option_id, limit * 4))]
    return group_checks(rows)[:limit]


def append_option_check(conn: sqlite3.Connection, option_id: int, axis: str,
                        value: float | None, detail: dict | None,
                        note: str | None, stamp: str) -> None:
    conn.execute(
        "INSERT INTO trip_option_checks (option_id, axis, value, detail, note,"
        " checked_at) VALUES (?,?,?,?,?,?)",
        (option_id, axis, value,
         json.dumps(detail) if detail is not None else None, note, stamp))


def watch_in_planning(conn: sqlite3.Connection, watch_id: int) -> bool:
    """A watch is 'in planning' while a non-archived trip option points back
    at it — promote copies into planning, it never consumes the watch."""
    row = conn.execute(
        "SELECT 1 FROM trip_options WHERE watch_id=?"
        " AND status IN ('candidate','confirmed') LIMIT 1", (watch_id,)).fetchone()
    return row is not None


def summary_from_detail(detail: dict) -> dict:
    """The denormalised list row for a search-sourced trip option — same keys
    the Trips comparison renders for RouteMaxx options, sourced from a
    single-flight detail payload instead of a journey."""
    cash = detail.get("cash") or {}
    award = detail.get("award") or {}
    taxes_known = bool(award.get("taxes_known"))
    fees = award.get("total_taxes") if taxes_known else None
    return {
        "origin": detail.get("origin"),
        "destination": detail.get("destination"),
        "date": detail.get("date"),
        "hub": None,
        "flight_numbers": detail.get("flight_numbers"),
        "cash_usd": cash.get("price_usd"),
        "award_miles": award.get("mileage_cost"),
        "award_fees": fees,
        "award_source": award.get("source"),
        "total_out_of_pocket": (
            fees if award.get("mileage_cost") is not None and fees is not None
            else cash.get("price_usd")),
        "total_miles": award.get("mileage_cost") or 0,
        "stops": detail.get("stops"),
        "connection_risk": None,
        "connection_minutes": None,
        "blended_cpp": award.get("cpp"),
    }


def initial_option_checks(conn: sqlite3.Connection, option_id: int,
                          detail: dict, stamp: str,
                          note: str = "created") -> None:
    """Seed a new option's history from its detail payload so the time series
    starts at save time, not at the first nightly re-price."""
    cash = detail.get("cash") or {}
    award = detail.get("award") or {}
    upgrade = detail.get("upgrade") or {}
    if cash:
        append_option_check(conn, option_id, "cash", cash.get("price_usd"),
                            {"price_level": cash.get("price_level")}, note, stamp)
    if award:
        append_option_check(
            conn, option_id, "award", award.get("mileage_cost"),
            {"source": award.get("source"), "taxes": award.get("total_taxes"),
             "taxes_known": bool(award.get("taxes_known")),
             "cpp": award.get("cpp")}, note, stamp)
    if upgrade:
        pz = upgrade.get("pz")
        pn = upgrade.get("pn")
        seats = max(pz or 0, pn or 0) if (pz is not None or pn is not None) else None
        append_option_check(conn, option_id, "upgrade", seats,
                            {"pz": pz, "pn": pn}, note, stamp)


def initial_journey_checks(conn: sqlite3.Connection, option_id: int,
                           journey: dict, stamp: str,
                           note: str = "created") -> None:
    """Seed a RouteMaxx journey option's history at save time (Bundle 4
    item 40): axis 'total' = out-of-pocket USD, 'award' = miles used,
    'cash' = the cash portion. Same table/shape as watch snapshots — the one
    saved-object model, no divergent code path for journeys."""
    totals = (journey or {}).get("totals") or {}
    detail = {"cash": totals.get("cash_dollars"),
              "fees": totals.get("fees_dollars"),
              "miles": totals.get("miles_used"),
              "hub": journey.get("hub")}
    append_option_check(conn, option_id, "total",
                        totals.get("out_of_pocket"), detail, note, stamp)
    if totals.get("miles_used"):
        award_leg = next((l for l in journey.get("legs") or []
                          if l.get("priced_as") == "award"), None)
        cost = (award_leg or {}).get("cost") or {}
        append_option_check(
            conn, option_id, "award", totals.get("miles_used"),
            {"program": cost.get("program"), "taxes": cost.get("taxes_dollars"),
             "taxes_currency": cost.get("taxes_currency"),
             "cpp": cost.get("cpp")}, note, stamp)
    if totals.get("cash_dollars"):
        append_option_check(conn, option_id, "cash",
                            totals.get("cash_dollars"), None, note, stamp)


def migrate_snapshot_options(conn: sqlite3.Connection) -> int:
    """One-time upgrade for options saved before the live-object model:
    a frozen snapshot becomes the FIRST history entry (note 'migrated
    snapshot'), stamped with its own captured_at. Idempotent — only options
    with zero check rows migrate."""
    rows = [dict(r) for r in conn.execute(
        "SELECT id, captured_at, journey, detail FROM trip_options"
        " WHERE NOT EXISTS (SELECT 1 FROM trip_option_checks c"
        "  WHERE c.option_id = trip_options.id)")]
    migrated = 0
    for row in rows:
        journey = _parse(row.get("journey"))
        detail = _parse(row.get("detail"))
        stamp = row.get("captured_at") or ""
        if journey and journey.get("legs"):
            initial_journey_checks(conn, row["id"], journey, stamp,
                                   note="migrated snapshot")
        elif detail:
            initial_option_checks(conn, row["id"], detail, stamp,
                                  note="migrated snapshot")
        else:
            continue
        migrated += 1
    if migrated:
        conn.commit()
    return migrated
