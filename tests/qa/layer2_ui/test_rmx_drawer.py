"""Area F — the 520px drawer, plus C6 (two connection kinds) which lives
here because it renders in the drawer."""
import json

import pytest

from tests.qa.conftest import (
    DB_COPY, api, close_drawer, goto_rmx, log_gesture)


@pytest.fixture(autouse=True, scope="module")
def _need(solve):
    return solve


def journeys(solve):
    return solve["result"]["journeys"]


def open_drawer_for(page, jid):
    close_drawer(page)
    page.locator(f".r2-rowc[data-jid='{jid}']").click()
    page.wait_for_selector(".drawer--wide", timeout=5000)
    return page.locator(".drawer")


def hub_journey(solve):
    return next(j for j in journeys(solve) if j["shape"] in ("dep", "arr", "both"))


def test_F1_opens_520_with_scrim(solve):
    """F1: row click opens a 520px right drawer over a scrim; Escape
    closes it. (Reduced-motion variant in G3.)"""
    page = solve["page"]
    j = hub_journey(solve)
    drawer = open_drawer_for(page, j["id"])
    width = drawer.evaluate("el => el.getBoundingClientRect().width")
    assert abs(width - 520) < 2, f"drawer width {width}"
    assert page.locator(".scrim").count() == 1
    page.keyboard.press("Escape")
    page.wait_for_selector(".drawer", state="detached", timeout=3000)
    log_gesture(f"F1 clicked row {j['id']} → 520px drawer + scrim · Esc closed")


def test_F2_full_content_set(solve):
    """F2: cost hero, route overview, breakdown+total, role-grouped legs,
    connection block, redemption (or note), timezone, snapshot + save.
    (The booking verdict was removed in v1.2 — F5 asserts its absence.)"""
    page = solve["page"]
    j = hub_journey(solve)
    drawer = open_drawer_for(page, j["id"])
    text = drawer.inner_text().lower()   # section titles render uppercased
    for needle in ("you pay", "full route", "total stops", "cost breakdown",
                   "total out of pocket", "snapshot", "save as trip option"):
        assert needle in text, f"drawer missing {needle!r}"
    assert drawer.locator(".r2-dpay").count() == 1
    assert drawer.locator(".r2-leggroup").count() == len(j["legs"])
    assert drawer.locator(".r2-conn.xfer").count() == len(j["connections"])
    assert "Long-haul ·" in text.replace("LONG-HAUL ·", "Long-haul ·") or \
        drawer.locator(".r2-leggroup .tt", has_text="Long-haul").count() >= 1
    close_drawer(page)


def test_F3_segment_expansion(solve):
    """F3: collapsed segment summary expands to the full detail set."""
    page = solve["page"]
    j = hub_journey(solve)
    drawer = open_drawer_for(page, j["id"])
    seg = drawer.locator(".r2-seg").first
    seg.locator(".segs").click()
    assert "open" in (seg.get_attribute("class") or "")
    detail = seg.locator(".segd").inner_text()
    assert any(k in detail for k in ("Aircraft", "Operated by", "Depart")), detail
    assert "On-time" in detail
    log_gesture("F3 expanded a segment → detail rows visible")
    close_drawer(page)


def test_F4_hub_labeled_by_category(solve):
    """F4: hubs in the route strip are colored and labeled by category."""
    page = solve["page"]
    j = hub_journey(solve)
    drawer = open_drawer_for(page, j["id"])
    kd = drawer.locator(".r2-ovh .kd").first
    label = kd.inner_text().lower()
    assert "hub" in label
    cls = kd.get_attribute("class") or ""
    assert ("dp" in cls) or ("ar" in cls), f"hub label uncategorised: {cls}"
    if j["shape"] == "arr":
        assert "arrival" in label
    if j["shape"] == "dep":
        assert "departure" in label
    close_drawer(page)


def test_C6_two_connection_kinds_distinct(solve):
    """★ C6: self-transfer and in-ticket layover render as distinct,
    labeled blocks. Self-transfer always exists at a hub junction; the
    in-ticket layover needs a multi-segment leg — if the live day gave
    none, that half rides the browser-verified fixture + unit coverage."""
    page = solve["page"]
    j = hub_journey(solve)
    drawer = open_drawer_for(page, j["id"])
    xfer = drawer.locator(".r2-conn.xfer").first
    assert xfer.locator(".tg", has_text="self-transfer").count() == 1
    body = xfer.inner_text()
    assert "separate tickets" in body and "threshold" in body
    close_drawer(page)
    multi = next((jj for jj in journeys(solve)
                  if any(len(l["segments"]) > 1 for l in jj["legs"])), None)
    if multi is None:
        pytest.skip("no multi-segment leg in live solve — in-ticket layover "
                    "block covered by unit test (2-segment award) + mockup parity")
    drawer = open_drawer_for(page, multi["id"])
    lay = drawer.locator(".r2-conn.lay")
    assert lay.count() >= 1, "multi-segment leg missing its layover block"
    assert lay.first.locator(".tg", has_text="same ticket").count() == 1
    assert "protected" in lay.first.inner_text()
    log_gesture(f"C6 both kinds rendered: self-transfer + same-ticket on {multi['id']}")
    close_drawer(page)


def test_F5_wallet_verdict_removed(solve):
    """★ F5 (v1.2): the drawer no longer shows a booking verdict — no
    'COMING SOON' placeholder and no 'you hold N / short by N' conclusion.
    The transfer-partners list still renders when known."""
    page = solve["page"]
    award = next((j for j in journeys(solve)
                  if any(l["priced_as"] == "award" for l in j["legs"])), None)
    if award is None:
        pytest.skip("no award-priced journey today — verdict absence is "
                    "pinned at 3 other consumers (F7, search C10, symbol scan)")
    drawer = open_drawer_for(page, award["id"])
    text = drawer.inner_text()
    assert "COMING SOON" not in text.upper(), "the withdrawn verdict placeholder leaked"
    for banned in ("short by", "you hold", "you can book this"):
        assert banned not in text.lower(), f"editorial verdict leaked: {banned!r}"
    # the correct, kept feature stays: transfer partners still surface
    assert "transfer partners" in text.lower(), "transfer-partners section missing"
    close_drawer(page)


def goto_trips(page):
    page.click(".nav-item:has(.nav-label:text-is('Trips'))")
    page.wait_for_selector(".tabs .tab", timeout=15000)


def test_F6_save_to_trips_live_object(solve, db):
    """F6: Save as trip option produces a LIVE saved object — journey +
    original_query + an opening history — not a frozen snapshot."""
    page = solve["page"]
    j = hub_journey(solve)
    open_drawer_for(page, j["id"])
    page.locator(".drawer button", has_text="Save as trip option").click()
    page.wait_for_selector(".drawer select", timeout=5000)
    page.locator(".drawer button", has_text="Save option").click()
    page.wait_for_selector(".drawer :text('Saved.')", timeout=10000)
    log_gesture("F6 saved the journey as a trip option through the drawer form")
    close_drawer(page)
    conn = db()
    row = conn.execute(
        "SELECT * FROM trip_options WHERE source='routemaxx'"
        " ORDER BY id DESC LIMIT 1").fetchone()
    assert row, "no trip_options row written"
    saved_journey = json.loads(row["journey"])
    assert saved_journey["id"] == j["id"]
    oq = json.loads(row["original_query"])
    assert oq["origin"] == "SFO" and oq["destination"] == "FRA"
    assert (oq["dep_hubs"] or oq["arr_hubs"]), "original_query lost its hubs"
    checks = conn.execute(
        "SELECT COUNT(*) c FROM trip_option_checks WHERE option_id=?",
        (row["id"],)).fetchone()["c"]
    assert checks > 0, "no opening history — frozen snapshot, not a live object"
    trip = conn.execute("SELECT status FROM trips WHERE id=?",
                        (row["trip_id"],)).fetchone()
    assert trip["status"] == "unconfirmed"
    conn.close()


def test_F7_trips_lifecycle_ported_from_H11(solve, db):
    """★ F7 — the three assertions ported from main-suite H11 (its module
    targeted deleted 1.x DOM and was removed in 2.1 C2):
      1. Refresh re-prices the saved RouteMaxx-sourced option (history appends);
      2. Trips re-opens it through the SHARED journey drawer (rmxOpenDetail);
      3. the confirm path promotes the trip.
    Carries H12's port too: the drawer opened from Trips shows no booking
    verdict (F5 covers the RouteMaxx surface itself)."""
    page = solve["page"]
    conn = db()
    row = conn.execute(
        "SELECT o.id AS option_id, o.trip_id, o.journey, t.name AS trip_name"
        " FROM trip_options o JOIN trips t ON t.id = o.trip_id"
        " WHERE o.source='routemaxx' ORDER BY o.id DESC LIMIT 1").fetchone()
    conn.close()
    assert row, "needs the option F6 saved"
    option_id, trip_id = row["option_id"], row["trip_id"]
    n_before = len(api(f"/api/trips/options/{option_id}").get("snapshots") or [])

    # 1 · Refresh re-prices (live re-solve of the legs — generous timeout)
    close_drawer(page)
    goto_trips(page)
    page.locator(".tabs .tab", has_text="Planning").click()
    page.wait_for_timeout(300)
    card = page.locator(f".trip-card:has-text('{row['trip_name']}')").first
    card.wait_for(state="visible", timeout=10000)
    assert "ROUTEMAXX" in card.locator(".opt").first.inner_text().upper()
    with page.expect_response(
            lambda r: f"/api/trips/options/{option_id}/refresh" in r.url,
            timeout=600000) as resp:
        card.locator(".opt button", has_text="Refresh").first.click()
    assert resp.value.status == 200
    full = api(f"/api/trips/options/{option_id}")
    assert len(full.get("snapshots") or []) > n_before, \
        "journey option did not append history on refresh — frozen snapshot"
    log_gesture(f"F7 refreshed option {option_id}: snapshots "
                f"{n_before} → {len(full['snapshots'])}")

    # 2 · Detail re-opens through the SHARED journey drawer
    page.wait_for_timeout(600)
    card = page.locator(f".trip-card:has-text('{row['trip_name']}')").first
    card.locator(".opt button", has_text="Detail").first.click()
    page.wait_for_selector(".drawer--wide .r2-leggroup", timeout=10000)
    assert page.locator(".drawer .r2-leggroup").count() >= 1, \
        "trip journey detail is not the shared RouteMaxx drawer"
    text = page.locator(".drawer").inner_text().lower()
    for banned in ("coming soon", "short by", "you hold", "you can book this"):
        assert banned not in text, f"withdrawn verdict leaked from Trips: {banned!r}"
    saved_journey = json.loads(row["journey"])
    if any(l.get("priced_as") == "award" for l in saved_journey.get("legs", [])):
        assert "transfer partners" in text, "partners section missing in Trips drawer"
    close_drawer(page)

    # 3 · Confirm promotes the trip
    with page.expect_response(lambda r: "/confirm" in r.url, timeout=30000) as resp:
        card.locator(".opt button", has_text="Confirm").first.click()
    assert resp.value.status == 200
    trip = next(t for t in api("/api/trips")["trips"] if t["id"] == trip_id)
    assert trip["status"] == "confirmed"
    log_gesture(f"F7 confirmed trip {trip_id} through the option card")

    # restore the shared session page: later modules (polish, variants)
    # drive the RouteMaxx builder and expect the solve results on screen
    goto_rmx(page)
    page.wait_for_selector(".r2-rowc", timeout=10000)
