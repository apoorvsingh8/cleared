"""Layer 1 · saved-object contracts (L1-D, I9): watches and trip options are
LIVE objects — original_query + detail/journey + history, from every source;
refresh appends; confirm archives, never deletes."""
from __future__ import annotations

import sqlite3

import pytest

from datetime import date, timedelta

from tests.qa.conftest import DB_COPY, api

# own date: this module's LIVE refresh banks cash data — it must not
# change the data shape DATE_L1-scenario cases were built for (G4).
DATE_L1 = (date.today() + timedelta(days=47)).isoformat()


@pytest.fixture(scope="module")
def probe_objects(server, seeds):
    """One planning trip with a search-source option + a second option, and
    the seeded watch promoted into it."""
    out = {}
    opt = api("/api/trips/options", {
        "trip_name": "L1-D contract trip", "direction": "outbound",
        "detail": {"kind": "flight", "origin": "SFO", "destination": "FRA",
                   "date": DATE_L1, "cabin": "business",
                   "flight_numbers": ["LH455"],
                   "award": {"source": "aeroplan", "mileage_cost": 70000,
                             "total_taxes": 111.0, "taxes_known": True},
                   "cash": {"price_usd": 2900.0}},
        "original_query": {"mode": "both", "origin": "SFO", "destination": "FRA",
                           "date": DATE_L1, "cabin": "business"}})
    out["trip_id"] = opt["trip"]["id"]
    out["opt_search"] = opt["option_id"]
    second = api("/api/trips/options", {
        "trip_id": out["trip_id"], "direction": "outbound",
        "detail": {"kind": "flight", "origin": "SFO", "destination": "FRA",
                   "date": DATE_L1, "cabin": "business",
                   "flight_numbers": ["UA59"], "cash": {"price_usd": 2500.0}},
        "original_query": {"mode": "cash", "origin": "SFO",
                           "destination": "FRA", "date": DATE_L1,
                           "cabin": "business"}})
    out["opt_second"] = second["option_id"]
    return out


def test_L1D1_watch_shape(server, seeds):
    """★ I9: a watch carries original_query, detail, and a history."""
    watching = api("/api/watching")
    mine = next(w for w in watching["watches"]
                if w["id"] == seeds["seed_watch_id"])
    assert mine["original_query"] and mine["detail"]
    hist = api(f"/api/watches/{seeds['seed_watch_id']}/history")
    assert {"watch", "cash_series", "award_series"} <= set(hist)


def test_L1D2_search_source_option(probe_objects):
    """★ I9: a search-saved option keeps the full detail + original_query
    and starts its history at save time."""
    opt = api(f"/api/trips/options/{probe_objects['opt_search']}")
    assert opt["source"] == "search"
    assert opt["original_query"] and opt["detail"]
    hist = api(f"/api/trips/options/{probe_objects['opt_search']}/history")
    assert len(hist["snapshots"]) >= 1
    assert any(s.get("note") == "created" for s in hist["snapshots"])


def test_L1D2_promote_keeps_watch_with_provenance(server, seeds, probe_objects):
    """Watching → Trips: option created carrying the watch's query/detail;
    the watch persists and reports in_planning."""
    promo = api(f"/api/watches/{seeds['seed_watch_id']}/promote",
                {"trip_id": probe_objects["trip_id"]})
    opt = api(f"/api/trips/options/{promo['option_id']}")
    assert opt["original_query"] and opt["detail"]
    assert opt["summary"].get("promoted_from_watch") == seeds["seed_watch_id"]
    watching = api("/api/watching")
    mine = next(w for w in watching["watches"]
                if w["id"] == seeds["seed_watch_id"])
    assert mine, "promote must never delete the watch"
    assert mine.get("in_planning") is True
    probe_objects["opt_promoted"] = promo["option_id"]


def test_L1D3_refresh_appends_history(probe_objects):
    """★ LIVE: refresh re-prices and appends exactly one snapshot."""
    before = len(api(f"/api/trips/options/{probe_objects['opt_search']}/history")["snapshots"])
    api(f"/api/trips/options/{probe_objects['opt_search']}/refresh", {}, "POST")
    after = api(f"/api/trips/options/{probe_objects['opt_search']}/history")["snapshots"]
    assert len(after) == before + 1
    assert any(s.get("note") == "refresh" for s in after)


def test_L1D4_confirm_archives_siblings(probe_objects):
    """★ Confirm promotes one option; siblings archive — nothing deletes."""
    api(f"/api/trips/options/{probe_objects['opt_search']}/confirm",
        {"book_as": "award"}, "POST")
    conn = sqlite3.connect(f"file:{DB_COPY}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = {r["id"]: r["status"] for r in conn.execute(
        "SELECT id, status FROM trip_options WHERE trip_id=?",
        (probe_objects["trip_id"],))}
    conn.close()
    assert rows[probe_objects["opt_search"]] == "confirmed"
    others = [s for oid, s in rows.items() if oid != probe_objects["opt_search"]]
    assert others and all(s == "archived" for s in others)
