"""RouteMaxx solve history + same-day re-search cache.

One storage layer, two consumers: the History tab (browse past solves at
zero API cost) and the re-search cache (an identical solve re-run the same
quota day serves the stored result instead of re-spending). The assembled
solve2 response is stored VERBATIM at solve time, so a re-view renders
through the exact components the live result used — no parallel path.

Integrity (the v1.6 hard constraint): the stored payload carries the
`searched | partial | skipped | failed` contract inside it (`award_status`,
`award_preflight`, the honest `hub_notes` strings). It is captured at solve
time and never re-derived at read time — a stored skip cannot later be
misread as "no award space".
"""

from __future__ import annotations

import hashlib
import json
from app import storage
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from app.integrations.seatsaero import (
    QUOTA_RESET_UTC_HOUR,
    QUOTA_RESET_UTC_MINUTE,
)


def canonical_request(payload: Any) -> dict[str, Any]:
    """The deterministic form of a Solve2In: hub lists sorted and de-duped,
    cabin sets sorted, endpoints upper-cased, a hub category that is OFF
    contributing nothing — so two logically identical requests collide.
    `force_refresh` is excluded: it selects the serving path, not the result.

    The dict is itself a valid solve2 body (minus force_refresh), so a
    stored request can be re-run as-is by Refresh."""

    def role(cfg: Any) -> dict[str, Any]:
        return {
            "cash": bool(cfg.cash),
            "award": bool(cfg.award),
            "cabins": sorted({str(c) for c in cfg.cabins}),
        }

    def hubs(values: list[str], on: bool) -> list[str]:
        if not on:
            return []
        return sorted({h.strip().upper() for h in values if h.strip()})

    dep = hubs(payload.dep_hubs, payload.use_dep)
    arr = hubs(payload.arr_hubs, payload.use_arr)
    # A direct-only request (no effective hubs on either side) keeps both
    # category flags ON: solve2 rejects use_dep=use_arr=False outright, and
    # with empty hub lists the flags don't affect the solve — so this keeps
    # every direct-only request colliding on one hash AND keeps the stored
    # canonical re-runnable by Refresh (the qa H6 422).
    direct_only = not dep and not arr
    return {
        "origin": payload.origin.strip().upper(),
        "destination": payload.destination.strip().upper(),
        "date": payload.date.strip(),
        "long_haul": role(payload.long_haul),
        "connector": role(payload.connector),
        "dep_hubs": dep,
        "arr_hubs": arr,
        "use_dep": bool(dep) or direct_only,
        "use_arr": bool(arr) or direct_only,
        "max_total_stops": max(0, int(payload.max_total_stops)),
        "both_ends_cap": payload.both_ends_cap,
    }


def request_hash(canonical: dict[str, Any]) -> str:
    """sha256 over the canonical form — the same METHOD\\npath\\nsorted-params
    material discipline as the provider caches' `canonical_cache_key`."""
    material = ("POST\napi/routemaxx/solve2\n"
                + json.dumps(canonical, sort_keys=True, separators=(",", ":")))
    return hashlib.sha256(material.encode()).hexdigest()


def window_start(now: datetime | None = None) -> datetime:
    """Start of the current quota day (D1): the most recent 00:05 UTC.
    A stored result is same-day — cache-servable — iff solved_at >= this;
    the cache and the provider's daily pool expire together."""
    now = now or datetime.now(timezone.utc)
    boundary = now.astimezone(timezone.utc).replace(
        hour=QUOTA_RESET_UTC_HOUR, minute=QUOTA_RESET_UTC_MINUTE,
        second=0, microsecond=0)
    if now < boundary:
        boundary -= timedelta(days=1)
    return boundary


def store_solve(conn: sqlite3.Connection, *, request_hash: str,
                canonical: dict[str, Any], payload: dict[str, Any],
                source: str) -> int:
    """Persist one completed solve. `payload` is the exact response dict the
    client renders; the award_status column is a denormalised COPY of the
    payload's own solve-time verdict (for index badges), never derived from
    payload emptiness."""
    award_overall = str(
        (payload.get("award_status") or {}).get("overall") or "not_requested")
    cursor = conn.execute(
        "INSERT INTO solve_history (request_hash, request_params,"
        " result_payload, award_status, journey_count, solved_at,"
        " spend_json, source) VALUES (?,?,?,?,?,?,?,?)",
        (request_hash,
         json.dumps(canonical, sort_keys=True),
         storage.pack(payload),
         award_overall,
         len(payload.get("journeys") or []),
         str(payload.get("solved_at") or datetime.now(timezone.utc).isoformat()),
         json.dumps(payload.get("fired") or {}),
         source))
    conn.commit()
    return int(cursor.lastrowid)


def cache_lookup(conn: sqlite3.Connection, request_hash: str,
                 now: datetime | None = None) -> dict[str, Any] | None:
    """Newest same-quota-day record for this hash, or None. Serves partial
    and skipped solves too (D2) — the payload names its own incompleteness
    and the caller's banner must lead with it."""
    row = conn.execute(
        "SELECT id, result_payload, spend_json, solved_at, source"
        " FROM solve_history WHERE request_hash=? AND solved_at>=?"
        " ORDER BY solved_at DESC, id DESC LIMIT 1",
        (request_hash, window_start(now).isoformat())).fetchone()
    return dict(row) if row else None


def serve_cached(hit: dict[str, Any]) -> dict[str, Any]:
    """The cache-hit response: the stored payload VERBATIM (integrity fields
    and honest notes travel inside it) plus the served_from_cache marker the
    banner renders. Nothing is recomputed from the stored data."""
    served = storage.unpack(hit["result_payload"])
    spend = json.loads(hit["spend_json"] or "{}")
    calls_saved = (int(spend.get("seats_network_calls") or 0)
                   + int(spend.get("serp_network_calls") or 0))
    served["history_id"] = hit["id"]
    served["served_from_cache"] = {
        "history_id": hit["id"],
        "solved_at": hit["solved_at"],
        "source": hit["source"],
        # what the stored solve actually spent on the network — the honest
        # "saved" number (a re-run could cost less if provider caches are
        # still warm, or exactly this once they have expired)
        "calls_saved": calls_saved,
        "total_searches": int(spend.get("total_calls") or 0),
    }
    return served


def list_history(conn: sqlite3.Connection, limit: int = 200) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, request_hash, request_params, award_status, journey_count,"
        " solved_at, spend_json, source FROM solve_history"
        " ORDER BY solved_at DESC, id DESC LIMIT ?", (int(limit),)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["request_params"] = json.loads(item.pop("request_params"))
        item["spend"] = json.loads(item.pop("spend_json") or "{}")
        out.append(item)
    return out


def get_solve(conn: sqlite3.Connection, item_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, request_hash, request_params, result_payload, award_status,"
        " journey_count, solved_at, spend_json, source FROM solve_history"
        " WHERE id=?", (int(item_id),)).fetchone()
    if not row:
        return None
    item = dict(row)
    item["request_params"] = json.loads(item.pop("request_params"))
    item["spend"] = json.loads(item.pop("spend_json") or "{}")
    result = storage.unpack(item.pop("result_payload"))
    result["history_id"] = item["id"]
    item["result"] = result
    return item
