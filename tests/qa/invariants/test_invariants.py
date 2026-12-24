"""★ The invariant map (I1–I16) — each rule asserted at EVERY location it
applies, not once. Data/API locations are asserted HERE deterministically;
UI locations are asserted by the layer-2/3 gesture cases named in the map
(same suite run). The map is written to results/invariant_map.json and
rendered by report.py — the artefact single-location testing never produced.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from tests.qa.conftest import (
    DB_COPY, RESULTS_DIR, api, seed_award_row)

DATE_INV = (date.today() + timedelta(days=59)).isoformat()

# invariant -> [(location, how)] — "how" is either "here" (asserted in this
# module) or the case id in this suite that asserts it as a gesture.
MAP: dict[str, list[tuple[str, str]]] = {}


def where(inv: str, location: str, how: str) -> None:
    MAP.setdefault(inv, []).append((location, how))


@pytest.fixture(scope="module", autouse=True)
def _write_map_at_end(server):
    yield
    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / "invariant_map.json").write_text(json.dumps(MAP, indent=1))


@pytest.fixture(scope="module")
def tie_seeds(server, db):
    """The canonical fixture: an equal-miles pair (fees decide) + an
    unknown-taxes row + a matching booked segment, on a date no UI case
    searches live."""
    conn = db()
    seed_award_row(conn, source="tiealpha", miles=10000, taxes=20.0,
                   dep_date=DATE_INV, flight_numbers=["QI100"])
    seed_award_row(conn, source="tiebeta", miles=10000, taxes=94.0,
                   dep_date=DATE_INV, flight_numbers=["QI100"])
    seed_award_row(conn, source="tiegamma", miles=55000, taxes=0.0,
                   taxes_known=0, dep_date=DATE_INV)
    # The booked-segment fallback reads ITINERARY-level rows.
    snap = conn.execute(
        "INSERT INTO snapshots (ingested_at, source, classes_present,"
        " file_count) VALUES (datetime('now'), 'seatsaero_api', 'J', 1)"
    ).lastrowid
    for src, taxes in (("tiealpha", 20.0), ("tiebeta", 94.0)):
        conn.execute(
            "INSERT OR REPLACE INTO latest_award_itineraries (source,"
            " departure_date, origin, destination, cabin, itinerary_key,"
            " flight_key, flight_numbers, carriers, stops, mileage_cost,"
            " total_taxes, taxes_known, remaining_seats, raw_available,"
            " seatsaero_id, snapshot_id)"
            " VALUES (?, ?, 'SFO', 'FRA', 'J', ?, 'QI100', 'QI100', 'QI',"
            " 0, 10000, ?, 1, 4, 1, ?, ?)",
            (src, DATE_INV, f"qa-{src}-itin", taxes, f"qa-{src}-itin", snap))
    conn.commit()
    conn.close()
    trip = api("/api/trips", {"name": "inv fallback trip",
                              "start_date": DATE_INV, "end_date": DATE_INV,
                              "party_size": 1})
    booking = api("/api/bookings", {"trip_id": trip["id"],
                                    "confirmation": "INVQA1",
                                    "total_paid": 500.0})
    seg = api("/api/segments", {
        "booking_id": booking["id"], "departure_date": DATE_INV,
        "flight_number": "QI100", "operating_carrier": "LH",
        "origin": "SFO", "destination": "FRA", "cabin": "business"})
    return {"segment_id": seg["id"], "trip_id": trip["id"]}


def test_I1_dollars_not_cents_everywhere_stored(server, db):
    """I1: taxes divide at the edge exactly once — a cents leak would store
    140400 where 1404.00 belongs. No stored award tax is cents-scale."""
    conn = db()
    mx = conn.execute(
        "SELECT MAX(total_taxes) FROM latest_awards WHERE taxes_known=1"
        " AND raw_available=1").fetchone()[0]
    n_cents_scale = conn.execute(
        "SELECT COUNT(*) FROM latest_awards WHERE taxes_known=1"
        " AND total_taxes > 10000").fetchone()[0]
    conn.close()
    assert n_cents_scale == 0, f"cents-scale tax rows exist (max {mx})"
    where("I1", "latest_awards (every stored tax)", "here")
    where("I1", "drawer fees render", "test_C10_detail_slide_out")
    where("I1", "cash prices dollars-verbatim", "test_G2_cash_search_units")


def test_I5_tiebreak_at_pricing(tie_seeds):
    """I5 · consumer 1: /api/awards/pricing ranks the equal-miles pair by
    fees — tiealpha ($20) above tiebeta ($94)."""
    p = api(f"/api/awards/pricing?date={DATE_INV}&origin=SFO&dest=FRA&cabin=business")
    srcs = [r["source"] for r in p["rows"]]
    assert srcs.index("tiealpha") < srcs.index("tiebeta")
    assert p["rows"][0]["source"] == "tiealpha"
    assert p["rows"][0]["recommended"] is True
    where("I5", "award_pricing rows + anchor", "here")
    where("I5", "Search anchor gesture", "test_C5_award_tiebreak_visible")


def test_I5_tiebreak_at_discover_badge(tie_seeds, db):
    """I5 · consumer 2: the Discover badge picks the canonical winner."""
    from app.api_serp import _award_badge
    conn = db()
    badge = _award_badge(conn, ["SFO"], "FRA", "J", 620.0, 1.5)
    conn.close()
    assert badge["state"] == "available"
    # The badge scans all future dates; another module may seed an equally
    # cheap 10000-mile/$20 row (testalpha). The INVARIANT is that a
    # lowest-fee 10k row wins — never the $94 twin, never a pricier row.
    assert badge["mileage_cost"] == 10000 and badge["total_taxes"] == 20.0, \
        f"badge picked {badge['source']} ({badge['mileage_cost']}+" \
        f"${badge['total_taxes']}) over a 10k/$20 canonical winner"
    assert badge["source"] != "tiebeta", "the higher-fee tie twin won"
    where("I5", "Discover badge (_award_badge)", "here")


def test_I5_tiebreak_at_booked_fallback(tie_seeds):
    """I5 · consumer 3: a booked segment's award fallback leads with the
    canonical winner."""
    fb = api("/api/awards/fallbacks")["fallbacks"]
    mine = next((f for f in fb if f["flight_number"] == "QI100"
                 and f["departure_date"] == DATE_INV), None)
    assert mine and mine["awards"], "seeded segment produced no fallback"
    assert mine["awards"][0]["source"] == "tiealpha"
    where("I5", "booked-segment fallbacks", "here")
    where("I5", "watch re-price pick", "test_E3_refresh_appends_snapshot")


def test_I4_three_states_at_upgrade_api(server, db):
    """I4: observed-zero is a 0 row; never-observed is NO row — the API
    keeps them distinct so the UI can render 0 vs —."""
    conn = db()
    conn.execute(
        "INSERT OR REPLACE INTO flight_current (departure_date, flight_number,"
        " origin, destination, aircraft, c_pz, c_pn, last_seen_at)"
        " VALUES (?, 'QI200', 'SFO', 'FRA', '789', 0, 0, datetime('now'))",
        (DATE_INV,))
    conn.commit()
    conn.close()
    upg = api(f"/api/upgrade/route?origin=SFO&dest=FRA&date={DATE_INV}")
    flights = {f["flight_number"]: f for f in upg.get("flights", [])}
    assert "QI200" in flights and flights["QI200"]["c_pz"] == 0, \
        "observed-empty must surface as an explicit 0"
    assert "QI999" not in flights, \
        "a never-observed flight must be ABSENT, not fabricated as 0"
    where("I4", "upgrade route API (0 vs absent)", "here")
    where("I4", "Search award/upgrade columns", "test_C7_award_upgrade_columns"
          " + Phase-1 gesture log (PZ 2/PN 1 · PZ 0/PN 0 · n/a · —)")
    where("I4", "Upgrades table cells", "test_U2_inventory_states")
    where("I4", "unknown taxes ≠ free", "test_I5_unknown_taxes_after_known")


def test_I5_unknown_taxes_after_known(tie_seeds):
    """I1/I4 corollary: unknown taxes are NOT zero — tiegamma (55k,
    taxes_known=0) must not be treated as fee-free or outrank on fees."""
    p = api(f"/api/awards/pricing?date={DATE_INV}&origin=SFO&dest=FRA&cabin=business")
    gamma = next(r for r in p["rows"] if r["source"] == "tiegamma")
    assert not gamma["taxes_known"]
    assert gamma["cpp"] is None, "cpp must not be computed over unknown taxes"
    where("I1", "unknown-taxes rows (no invented $0)", "here")


def test_I2_fx_edge_and_usd_downstream(server, db):
    """I2: banked fares are USD (converted at the edge) or carry a non-USD
    label and stay out of comparisons (FQ-03 pin lives in layer1)."""
    conn = db()
    rows = conn.execute(
        "SELECT currency, COUNT(*) n FROM award_cash_fares GROUP BY currency"
    ).fetchall()
    conn.close()
    from app import fx
    known = set(fx.rates())
    for r in rows:
        assert r["currency"] == "USD" or r["currency"] not in known, \
            f"{r['n']} fares banked in convertible {r['currency']} — edge missed"
    where("I2", "award_cash_fares storage", "here")
    where("I2", "cash-fare PUT edge + cpp guard", "test_FQ03_cash_fare_fx_at_the_edge")
    where("I2", "RouteMaxx out-of-pocket ranking", "test_C1_cost_model_usd")
    where("I2", "fx flag on journeys", "test_E1_drawer_full_content")


def test_I3_cabin_matched_baseline(tie_seeds):
    """I3: cpp uses a cabin-matched baseline or none — a J fare banked for
    the flight yields cpp; no baseline yields none (asserted above)."""
    api("/api/awards/cash-fare", {"flight_number": "QI100", "date": DATE_INV,
                                  "cabin": "business", "cash_fare": 2000.0,
                                  "currency": "USD"}, "PUT")
    p = api(f"/api/awards/pricing?date={DATE_INV}&origin=SFO&dest=FRA"
            "&cabin=business&flight=QI100")
    alpha = next(r for r in p["rows"] if r["source"] == "tiealpha")
    expected = round((2000.0 - 20.0) * 100 / 10000, 3)
    assert alpha["cpp"] == pytest.approx(expected, abs=0.01), \
        f"cpp {alpha['cpp']} != cabin-matched {expected}"
    where("I3", "award_pricing cpp vs banked J fare", "here")
    where("I3", "drawer 'cabin-matched' label", "test_C10_detail_slide_out")
    where("I3", "RouteMaxx value baseline", "test_E1_drawer_full_content")


def test_I7_bonus_flag_separate_and_raw_default(tie_seeds):
    """I7: raw cpp by default; the bonus is a separate flag."""
    p = api(f"/api/awards/pricing?date={DATE_INV}&origin=SFO&dest=FRA"
            "&cabin=business&flight=QI100")
    alpha = next(r for r in p["rows"] if r["source"] == "tiealpha")
    assert "transfer_bonus_live" in alpha
    assert api("/api/display")["cpp_shows_bonus"] is False
    where("I7", "pricing rows (flag + raw cpp)", "here")


def test_I12_verdict_stays_dead_in_code(server):
    """I12: the balance-only booking verdict must not return — the symbol
    is gone from backend and frontend; transfer partners remain."""
    root = Path(__file__).resolve().parent.parent.parent.parent
    offenders = []
    for sub in ("app", "static"):
        for p in (root / sub).rglob("*"):
            if p.suffix in (".py", ".js") and p.is_file():
                text = p.read_text(errors="ignore")
                if "_wallet_can_book" in text:
                    offenders.append(str(p))
    assert not offenders, f"the removed verdict symbol returned: {offenders}"
    paths = api("/api/wallet/transfer-paths?target_program=aeroplan&amount=60000")
    assert paths["paths"], "transfer partners must keep rendering (I12)"
    where("I12", "codebase symbol scan + transfer-paths", "here")
    where("I12", "Search drawer", "test_C10_detail_slide_out")
    where("I12", "RouteMaxx drawer", "test_F5_wallet_verdict_removed")
    where("I12", "Trips journey drawer", "test_F7_trips_lifecycle_ported_from_H11")


def test_I13_no_default_cap(server):
    """I13: solve2's both_ends_cap defaults to none — coverage over quota."""
    schema = api("/openapi.json")["components"]["schemas"]["Solve2In"]
    cap = schema["properties"]["both_ends_cap"]
    assert cap.get("default") is None, f"a default cap returned: {cap}"
    where("I13", "Solve2In contract (no default cap)", "here")
    where("I13", "solve completeness footer", "test_C3_both_ends_complete_and_connectors_reused")
    where("I13", "quota meter warns, never blocks", "test_L1C3_quota_meter_consistent")


def test_I9_map_entries(server):
    """I9 locations are asserted by the saved-object layer; recorded here
    so the map is complete."""
    where("I9", "watch shape", "test_L1D1_watch_shape")
    where("I9", "option shape per source", "test_L1D2_search_source_option"
          " + test_L1D2_promote_keeps_watch_with_provenance")
    where("I9", "refresh appends", "test_L1D3_refresh_appends_history")
    where("I9", "confirm archives", "test_L1D4_confirm_archives_siblings")
    where("I11", "stored == raw parse", "test_L1B3_I11_stored_rows_equal_raw_parse")
    where("I6", "no cpp where nothing redeemed",
          "test_C14 (search rows) + rmx cost cases + Phase-1 gesture log")
    where("I8", "compound stop counts", "test_C2_stop_budget_shapes + drawer cases")
    where("I10", "cash mode full universe", "test_C2_cash_includes_awardless")
    where("I14", "connection kinds labelled", "test_E1_drawer_full_content")
    where("I15", "contrast every pairing", "test_P1_contrast_sweep (gradient-aware)")
    where("I16", "no inert controls", "chip/sort/header cases across layer 2")
    assert True
