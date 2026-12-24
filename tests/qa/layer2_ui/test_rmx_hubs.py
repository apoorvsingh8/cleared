"""Area A — hub categories. A1 is THE 1.0 regression gesture; A2/A6 are
deterministic local ranking; A3-part (results narrowing) lives in
test_h_variants where the cached re-solve runs."""
import pytest

from tests.qa.conftest import (
    api, goto_rmx, hub_chips, log_gesture, pick_airport_rmx)


def test_A1_auto_discovery_via_click_gesture(page):
    """★ A1: type 'Milan', CLICK the MXP suggestion → departure hubs
    populate ranked, no error state, no manual step. (The exact 1.0
    blur-before-click regression path.)"""
    goto_rmx(page)
    pick_airport_rmx(page, 0, "Milan", "MXP")
    page.wait_for_selector(".r2-hcat.dep .r2-hub", timeout=15000)
    box = page.locator(".r2-fld .ac-wrap input").first
    assert box.input_value().startswith("MXP"), \
        f"origin did not resolve from the clicked suggestion: {box.input_value()!r}"
    chips = hub_chips(page, "dep")
    assert len(chips) >= 5, f"hubs failed to auto-rank: {chips}"
    codes = [c for c, _ in chips]
    assert set(codes) & {"ZRH", "GVA", "MUC", "FCO", "CDG"}, codes
    selected = [c for c, on in chips if on]
    assert len(selected) == 5, f"top-5 not preselected: {selected}"
    assert page.locator(".r2-hcat.dep .r2-fresh:has-text('error')").count() == 0
    log_gesture(f"A1 hubs auto-populated: {codes[:6]} · preselected {selected}")


def test_A2_arrival_hubs_anchor_to_destination(page):
    """★ A2: arrival list ranks by proximity to the DESTINATION — resolve
    MXP→FRA by gesture, then assert the arrival ordering equals the
    ascending distance-to-FRA ordering from the API."""
    goto_rmx(page)
    pick_airport_rmx(page, 0, "Milan", "MXP")
    page.wait_for_selector(".r2-hcat.dep .r2-hub", timeout=15000)
    pick_airport_rmx(page, 1, "FRA", "FRA")
    page.wait_for_selector(".r2-hcat.arr .r2-hub", timeout=15000)
    ui_codes = [c for c, _ in hub_chips(page, "arr")]
    data = api("/api/routemaxx/hubs2?origin=MXP&destination=FRA")
    hubs = data["arrival"]["hubs"]
    assert data["arrival"]["anchor"] == "FRA"
    distances = [h["distance_km"] for h in hubs]
    assert distances == sorted(distances), "arrival hubs not distance-ranked"
    api_codes = [h["iata"] for h in hubs]
    assert ui_codes[:len(api_codes)] == api_codes[:len(ui_codes)] or \
        ui_codes == api_codes, f"UI order {ui_codes} != ranked {api_codes}"
    # anchored to the destination, not the origin: ZRH (285km from FRA)
    # must outrank LHR (~655km) even though LHR is a bigger gateway
    assert api_codes.index("ZRH") < api_codes.index("LHR")


def test_A4_at_least_one_category_stays_on(page):
    """A4: turning both categories off is prevented."""
    goto_rmx(page)
    pick_airport_rmx(page, 0, "Milan", "MXP")
    page.wait_for_selector(".r2-hcat.dep .r2-hub", timeout=15000)
    tgl = page.locator(".r2-tgl")
    tgl.nth(1).click()      # arrival off
    page.wait_for_timeout(200)
    assert "on" not in (page.locator(".r2-tgl").nth(1).get_attribute("class") or "")
    assert "r2-off" in (page.locator(".r2-hcat.arr").get_attribute("class") or "")
    page.locator(".r2-tgl").nth(0).click()   # try departure off too
    page.wait_for_timeout(200)
    assert "on" in (page.locator(".r2-tgl").nth(0).get_attribute("class") or ""), \
        "the UI let both categories turn off"
    log_gesture("A4 clicked both toggles — second refused, dep stayed on")


def test_A5_manual_add_and_wider(page):
    """A5: '+ hub' adds an arbitrary IATA to the right category; '⋮ wider'
    reveals the further tier."""
    goto_rmx(page)
    pick_airport_rmx(page, 0, "Milan", "MXP")
    page.wait_for_selector(".r2-hcat.dep .r2-hub", timeout=15000)
    pick_airport_rmx(page, 1, "FRA", "FRA")
    page.wait_for_selector(".r2-hcat.arr .r2-hub", timeout=15000)
    before = len(hub_chips(page, "dep"))
    wider = page.locator(".r2-hcat.dep .r2-wider")
    assert wider.count() == 1, "no wider control on the departure panel"
    wider.click()
    page.wait_for_timeout(250)
    after_wider = len(hub_chips(page, "dep"))
    assert after_wider > before, f"wider revealed nothing ({before}→{after_wider})"
    # manual add IST to the ARRIVAL category
    page.locator(".r2-hcat.arr .r2-hub.add").click()
    inp = page.locator(".r2-hcat.arr .r2-hub.add input")
    inp.fill("IST")
    inp.press("Enter")
    page.wait_for_timeout(600)
    arr_codes = [c for c, _ in hub_chips(page, "arr")]
    assert "IST" in arr_codes, f"manual IST not added: {arr_codes}"
    log_gesture(f"A5 wider {before}→{after_wider} chips · '+ hub' IST added to arrival")


def test_A6_exclusions_endpoints_and_metro_mates(page):
    """A6: origin, destination, and their metro-mates never appear as hub
    candidates — asserted for a metro origin (JFK: NYC = JFK/LGA/EWR)."""
    data = api("/api/routemaxx/hubs2?origin=JFK&destination=FRA")
    dep = [h["iata"] for h in data["departure"]["hubs"]]
    arr = [h["iata"] for h in data["arrival"]["hubs"]]
    for banned in ("JFK", "EWR", "LGA"):
        assert banned not in dep, f"{banned} leaked into departure hubs"
        assert banned not in arr, f"{banned} leaked into arrival hubs"
    assert "FRA" not in arr and "FRA" not in dep, "destination leaked as a hub"
    # manual add of an endpoint is rejected too
    with pytest.raises(Exception):
        api("/api/routemaxx/hub2?anchor=JFK&iata=EWR&origin=JFK&destination=FRA")
