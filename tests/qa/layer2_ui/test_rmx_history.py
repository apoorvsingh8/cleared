"""Area H — RouteMaxx History + re-search cache (one store, two consumers).

Quota economics: the shared live solve (session `solve` fixture) is the
seed row; the cache-hit cases re-use it at ZERO provider cost (row-count and
usage-counter deltas prove it). The one sanctioned real spend is H6's
Refresh — run against a deliberately tiny direct-only solve (~1 award call
per leg of the test) so F4's "real spend, new row" is demonstrated without
re-paying for a full solve.

Integrity (F8, the v1.6 pin extended to this surface): H7 renders a stored
SKIPPED solve through the real History UI and asserts the honest strings —
the market-fact audit for the new consumers.
"""
import json
from app import storage
import sqlite3
import time

import pytest

from tests.qa.conftest import (
    SOLVE,
    api,
    log_gesture,
    seatsaero_backoff_armed,
)


@pytest.fixture(autouse=True, scope="module")
def _need(solve):
    return solve


def usage_calls(db):
    conn = db()
    try:
        row = conn.execute(
            "SELECT calls FROM seatsaero_daily_usage WHERE day=date('now')"
        ).fetchone()
        return int(row["calls"]) if row else 0
    finally:
        conn.close()


def history_rows(db, where="1=1", args=()):
    conn = db()
    try:
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM solve_history WHERE {where} ORDER BY id", args)]
    finally:
        conn.close()


def open_history_tab(page):
    page.click(".nav-item:has(.nav-label:text-is('RouteMaxx'))")
    page.wait_for_selector(".tabs .tab", timeout=15000)
    page.locator(".tabs .tab", has_text="History").click()
    page.wait_for_selector(".hx-row, .empty", timeout=15000)
    log_gesture("RouteMaxx → clicked History tab")


def close_hx(page):
    if page.locator(".hx-drawer").count():
        page.keyboard.press("Escape")
        page.wait_for_selector(".hx-drawer", state="detached", timeout=3000)


def solve_hash(query):
    """The canonical hash of the shared solve's request — computed through
    the REAL canonicalisation, so the lookup matches exactly the row the
    fixture's live solve stored (other rmx modules store variant rows)."""
    from app import solve_history as sh
    from app.api_routemaxx import Solve2In
    return sh.request_hash(sh.canonical_request(Solve2In(**query)))


def test_H1_live_solve_stored(solve, db):
    """★ H1/F1: the session's live solve persisted — params, hash, payload,
    integrity badge, spend, source=fresh — and the index endpoint serves it."""
    q = solve["query"]
    result = solve["result"]
    rows = history_rows(db, "request_hash=? AND source='fresh'",
                        (solve_hash(q),))
    assert len(rows) == 1, \
        f"expected exactly the fixture's row for its hash, got {len(rows)}"
    row = rows[0]
    params = json.loads(row["request_params"])
    assert params["origin"] == q["origin"]
    assert params["destination"] == q["destination"]
    assert params["dep_hubs"] == sorted(set(q["dep_hubs"]))
    assert row["award_status"] == result["award_status"]["overall"]
    assert row["journey_count"] == len(result["journeys"])
    payload = storage.unpack(row["result_payload"])
    assert payload["journeys"] == result["journeys"], \
        "stored payload must be the verbatim client payload"
    index = api("/api/routemaxx/history")["solves"]
    assert any(item["id"] == row["id"] for item in index)


def test_H2_same_day_api_resolve_is_free(solve, db):
    """★ H2/F2: an identical request (hubs deliberately permuted) serves the
    stored payload — no new row, no provider calls, journeys identical."""
    q = dict(solve["query"])
    q["dep_hubs"] = list(reversed(q["dep_hubs"]))
    q["arr_hubs"] = list(reversed(q["arr_hubs"]))
    rows_before = len(history_rows(db))
    used_before = usage_calls(db)
    served = api("/api/routemaxx/solve2", q)
    assert served.get("served_from_cache"), "same-day re-solve missed the cache"
    assert served["journeys"] == solve["result"]["journeys"]
    assert served["award_status"] == solve["result"]["award_status"], \
        "integrity status must travel verbatim through the cache"
    assert len(history_rows(db)) == rows_before, "a cache hit stored a row"
    assert usage_calls(db) == used_before, \
        f"cache hit spent provider calls ({used_before} → {usage_calls(db)})"
    saved = served["served_from_cache"]["calls_saved"]
    spend = solve["result"]["fired"]
    assert saved == spend["seats_network_calls"] + spend["serp_network_calls"]


def test_H3_ui_resolve_shows_cache_banner(solve, page, db):
    """★ H3/F3 (journey J1): re-building the SAME query with the same
    gestures on a FRESH page and clicking Go serves from cache — banner with
    time + calls saved + Refresh, zero provider calls, same rows."""
    from tests.qa.conftest import (hub_chips, pick_airport_rmx,
                                   set_hub_selection)
    q = solve["query"]
    used_before = usage_calls(db)
    rows_before = len(history_rows(db))
    n_rows = len(solve["result"]["journeys"])

    # the fixture's own setup gestures, replayed (same query → same hash)
    page.click(".nav-item:has(.nav-label:text-is('RouteMaxx'))")
    page.wait_for_selector(".r2-qrow", timeout=15000)
    pick_airport_rmx(page, 0, q["origin"], q["origin"])
    page.wait_for_selector(".r2-hcat.dep .r2-hub", timeout=15000)
    pick_airport_rmx(page, 1, q["destination"], q["destination"])
    page.wait_for_selector(".r2-hcat.arr .r2-hub", timeout=15000)
    page.evaluate(
        "(iso) => { state.rmx2.date = iso; setView('routemaxx'); }", q["date"])
    page.wait_for_selector(".r2-qrow", timeout=10000)
    lh = page.locator(".r2-role").first
    for cabin in ("Economy", "Premium", "Business", "First"):
        box = lh.locator(".r2-opt.cb", has_text=cabin).first
        want = cabin.lower() in [c.lower() for c in q["long_haul"]["cabins"]] \
            or (cabin == "Premium" and "premium_plus" in q["long_haul"]["cabins"])
        if ("on" in (box.get_attribute("class") or "")) != want:
            box.click()
    set_hub_selection(page, "dep", set(q["dep_hubs"]))
    set_hub_selection(page, "arr", set(q["arr_hubs"]))
    page.locator(".r2-gobtn").click()
    log_gesture("re-built the identical query with gestures → clicked go (re-search)")
    page.wait_for_selector(".hx-banner, .r2-zone .notice", timeout=240000)
    served = page.evaluate("() => state.rmx2.result.served_from_cache || null")
    assert served, "the identical re-search did not serve from cache"
    banner = page.locator(".hx-banner").inner_text()
    assert "saved" in banner and "Refresh" in banner
    assert page.locator(".r2-rowc").count() == n_rows, \
        "cache-served rows must render through the live table"
    assert usage_calls(db) == used_before, "the UI re-search spent quota"
    assert len(history_rows(db)) == rows_before


def fixture_row(solve, db):
    """The DB row the session's live solve stored — targeted by its
    canonical hash, never by recency (variant modules store rows too)."""
    rows = history_rows(db, "request_hash=? AND source='fresh'",
                        (solve_hash(solve["query"]),))
    assert rows, "the fixture's stored row is missing"
    return rows[0]


def test_H4_history_tab_lists_and_reopens(solve, page, db):
    """★ H4/F5/F6: History tab groups by date; opening the stored solve
    renders the SAME list component (columns, filters, sort) inside the
    80%-width slideout."""
    row_db = fixture_row(solve, db)
    open_history_tab(page)
    assert page.locator(".hx-date").count() >= 1, "date group headers missing"
    row = page.locator(f".hx-row[data-hid='{row_db['id']}']")
    assert "→" in row.locator(".hx-route").inner_text()
    row.click()
    log_gesture("clicked the live solve's stored row → list slideout")
    page.wait_for_selector(".hx-drawer.open", timeout=10000)
    page.wait_for_selector(".hx-drawer .r2-thead", timeout=10000)
    # the live table's controls, unchanged
    for sel in (".hx-drawer .r2-controls", ".hx-drawer .r2-thead",
                ".hx-drawer select[aria-label='sort journeys']"):
        assert page.locator(sel).count() == 1, f"missing {sel}"
    assert page.locator(".hx-drawer .r2-rowc").count() == row_db["journey_count"]
    assert row_db["journey_count"] == len(SOLVE["result"]["journeys"])
    width = page.evaluate(
        "() => document.querySelector('.hx-drawer').getBoundingClientRect().width"
        " / window.innerWidth")
    assert 0.7 <= width <= 0.85, f"slideout width {width:.2f} of viewport"
    close_hx(page)


def test_H5_detail_stacks_over_list_slideout(solve, page, db):
    """★ H5/F7: a journey inside a stored solve opens the EXISTING detail
    drawer, stacked OVER the list slideout; Escape unwinds one layer at a
    time."""
    row_db = fixture_row(solve, db)
    open_history_tab(page)
    page.locator(f".hx-row[data-hid='{row_db['id']}']").click()
    page.wait_for_selector(".hx-drawer.open .r2-rowc", timeout=10000)
    page.locator(".hx-drawer .r2-rowc").first.click()
    log_gesture("clicked a journey inside the stored solve → detail drawer")
    page.wait_for_selector(".drawer.drawer--open", timeout=10000)
    assert page.locator(".hx-drawer").count() == 1, \
        "opening the detail destroyed the list slideout"
    z_detail = page.evaluate(
        "() => +getComputedStyle(document.querySelector('.drawer')).zIndex")
    z_list = page.evaluate(
        "() => +getComputedStyle(document.querySelector('.hx-drawer')).zIndex")
    assert z_detail > z_list, f"detail z {z_detail} not above list z {z_list}"
    assert page.locator(".drawer .r2-fresh.mono").inner_text().startswith("Snapshot"), \
        "detail freshness line missing"
    page.keyboard.press("Escape")
    page.wait_for_selector(".drawer", state="detached", timeout=3000)
    assert page.locator(".hx-drawer").count() == 1, \
        "closing the detail closed the list slideout too"
    close_hx(page)


def test_H6_refresh_spends_and_stores_new_row(solve, page, db):
    """★ H6/F4 (journey J2, the sanctioned real spend): Refresh on a stored
    solve bypasses BOTH caches, spends real calls, stores a NEW row —
    before/after both visible in History. Kept tiny: a direct-only award
    solve (~1 call per solve)."""
    armed = seatsaero_backoff_armed()
    if armed:
        pytest.skip(f"could not exercise the real Refresh spend: {armed}")
    q = solve["query"]
    # direct-only exactly as the UI does it: categories ON, hub lists empty
    # (use_dep/use_arr False on BOTH is a 422 by design)
    tiny = {
        "origin": q["origin"], "destination": q["destination"],
        "date": q["date"],
        "long_haul": {"cash": False, "award": True, "cabins": ["business", "economy"]},
        "connector": {"cash": False, "award": True, "cabins": ["economy"]},
        "dep_hubs": [], "arr_hubs": [], "use_dep": True, "use_arr": True,
        "max_total_stops": 0,
    }
    first = api("/api/routemaxx/solve2", tiny)
    assert first.get("history_id"), "tiny solve did not store"
    hash_rows = history_rows(db, "id=?", (first["history_id"],))
    req_hash = hash_rows[0]["request_hash"]

    open_history_tab(page)
    used_before = usage_calls(db)
    row = page.locator(f".hx-row[data-hid='{first['history_id']}']")
    row.click()
    page.wait_for_selector(".hx-drawer.open", timeout=10000)
    page.locator(".hx-drawer button", has_text="Refresh").first.click()
    log_gesture("clicked Refresh — live calls on a stored solve")
    # completion signal: the slideout repaints as the NEW refresh row
    page.wait_for_selector(".hx-drawer .drawer-sub:has-text('· refresh')",
                           timeout=120000)
    time.sleep(0.5)
    rows = history_rows(db, "request_hash=?", (req_hash,))
    assert len(rows) == 2, f"refresh must store a NEW row (got {len(rows)})"
    assert [r["source"] for r in rows] == ["fresh", "refresh"]
    assert usage_calls(db) > used_before, \
        "Refresh must spend real provider calls (both caches bypassed)"
    # both rows visible in the History index (D3: before/after kept)
    close_hx(page)
    new_id = rows[1]["id"]
    page.wait_for_selector(f".hx-row[data-hid='{new_id}']", timeout=10000)
    ids = page.eval_on_selector_all(
        ".hx-row", "els => els.map(e => +e.dataset.hid)")
    assert all(r["id"] in ids for r in rows), \
        f"history index missing refresh rows: {ids} vs {[r['id'] for r in rows]}"


SKIP_PAYLOAD_NOTES = [
    {"hub": "LIS→BOS", "note": "award not checked LIS → BOS (direct) — quota paused"},
    {"hub": "MAD", "note": "connector not checked LIS → MAD — quota paused"},
]


def seeded_skip_row(db):
    """A stored SKIPPED solve, shaped exactly as solve2 stores one (the unit
    suite pins that shape against the real code path); here the RENDER of it
    is under test, deterministically — no armed backoff on the shared
    server, zero provider risk."""
    payload = {
        "origin": "LIS", "destination": "BOS", "date": "2026-10-04",
        "origin_airport": None, "destination_airport": None,
        "journeys": [], "rank_mode": "out_of_pocket",
        "shapes_permitted": ["direct", "dep"], "max_total_stops": 2,
        "excluded_over_cap": 0,
        "both_ends": {"total": 0, "considered": 0, "skipped": 0,
                      "cap": None, "complete": True},
        "hub_notes": SKIP_PAYLOAD_NOTES,
        "award_status": {"overall": "skipped", "counts": {"skipped": 3},
                         "reason": "Seats.aero quota low: 35 calls remaining"},
        "award_preflight": {"planned": 3, "remaining": 35, "refused": False,
                            "reason": None},
        "fired": {"cash_calls": 0, "award_calls": 0, "total_calls": 0,
                  "cash_cache_hits": 0, "award_cache_hits": 0,
                  "results_reused": 0, "seats_network_calls": 0,
                  "serp_network_calls": 1, "errors": [], "skipped": []},
        "fx": {"last_updated": None}, "quota": {},
        "solved_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
    }
    params = {"origin": "LIS", "destination": "BOS", "date": "2026-10-04",
              "long_haul": {"cash": False, "award": True, "cabins": ["economy"]},
              "connector": {"cash": False, "award": True, "cabins": ["economy"]},
              "dep_hubs": ["MAD"], "arr_hubs": [], "use_dep": True,
              "use_arr": False, "max_total_stops": 2, "both_ends_cap": None}
    conn = db()
    try:
        cur = conn.execute(
            "INSERT INTO solve_history (request_hash, request_params,"
            " result_payload, award_status, journey_count, solved_at,"
            " spend_json, source) VALUES (?,?,?,?,?,?,?,?)",
            ("qa-skip-pin", json.dumps(params), json.dumps(payload),
             "skipped", 0, payload["solved_at"],
             json.dumps(payload["fired"]), "fresh"))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def test_H7_integrity_pin_skipped_render(page, db):
    """★ H7/F8 — THE pin, extended to the new surface: a stored skipped
    solve renders 'skipped' + 'not checked' everywhere in History, and no
    market-fact string is reachable from it."""
    row_id = seeded_skip_row(db)
    open_history_tab(page)
    row = page.locator(f".hx-row[data-hid='{row_id}']")
    badge = row.locator(".hx-badge").inner_text().lower()
    assert badge == "skipped", f"index badge lied: {badge!r}"
    row.click()
    page.wait_for_selector(".hx-drawer.open", timeout=10000)
    page.wait_for_selector(".hx-drawer .r2-zone", timeout=10000)
    text = page.locator(".hx-drawer").inner_text()
    for fact in ("no award space", "nothing priced", "no connector found",
                 "missing a connector side"):
        assert fact not in text, \
            f"stored skip rendered a market fact in History: {fact!r}"
    assert "incomplete" in text and "skipped" in text, \
        "the incompleteness must lead (D2)"
    assert "not checked" in text, "the honest skip state must render"
    close_hx(page)


def test_H8_cache_served_skip_leads_with_incompleteness(db):
    """★ H8/D2: the same stored skip served through the CACHE path carries
    its status verbatim — the API contract the warn banner renders from."""
    params = {"origin": "LIS", "destination": "BOS", "date": "2026-10-04",
              "long_haul": {"cash": False, "award": True, "cabins": ["economy"]},
              "connector": {"cash": False, "award": True, "cabins": ["economy"]},
              "dep_hubs": ["MAD"], "arr_hubs": [], "use_dep": True,
              "use_arr": False, "max_total_stops": 2}
    # align the seeded row's hash with the real canonical hash for its params
    from app import solve_history as sh
    from app.api_routemaxx import Solve2In
    real_hash = sh.request_hash(sh.canonical_request(Solve2In(**params)))
    conn = db()
    try:
        conn.execute("UPDATE solve_history SET request_hash=?"
                     " WHERE request_hash='qa-skip-pin'", (real_hash,))
        conn.commit()
    finally:
        conn.close()
    served = api("/api/routemaxx/solve2", params)
    assert served.get("served_from_cache"), "the seeded skip row did not serve"
    assert served["award_status"]["overall"] == "skipped"
    notes = " · ".join(n["note"] for n in served["hub_notes"])
    assert "no award space" not in notes
    assert "not checked" in notes
