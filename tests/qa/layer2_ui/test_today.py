"""Area B — Today dashboard (Bundle 3). Seeded state: an upcoming trip
(LH455 then UA58), a watch with history + a fired alert, a cached deal, an
expiring PlusPoints asset."""
import re

import pytest

from tests.qa.conftest import (goto_view, wait_h1, close_drawer, api,
                               seed_award_row, DATE_SEED)

pytestmark = pytest.mark.usefixtures("seeds")


def _today(page):
    goto_view(page, "Today")
    page.wait_for_selector(".grid .tile", timeout=15000)
    page.wait_for_timeout(300)


def test_B1_pqp_hero(page):
    """B1 · PQP hero → Wallet (target set) / Settings prompt (no target)."""
    _today(page)
    hero = page.locator(".grid .tile:has(.lead:has-text('PQP to'))")
    if hero.count():
        assert "of" in hero.inner_text()  # progress rendering
        assert hero.locator(".progress").count() == 1
        hero.click()
        wait_h1(page, "Wallet")
    else:
        prompt = page.locator(".grid .tile:has(.lead:text-is('Status'))")
        assert prompt.count() == 1, "neither PQP hero nor Status prompt tile"
        assert "Settings" in prompt.inner_text()
        prompt.click()
        wait_h1(page, "Settings")


def test_B2_next_flight_tile(page):
    """B2 · next-flight tile populated from the seeded segment → Trips."""
    _today(page)
    tile = page.locator(".grid .tile:has(.lead:text-is('Next flight'))")
    assert tile.count() == 1
    body = tile.inner_text()
    assert "LH455" in body or "UA58" in body or "paste a confirmation" in body
    tile.click()
    wait_h1(page, "Trips")


def test_B3_alerts_band(page, db):
    """B3 · band appears only when fired; view→Watching; dismiss→inline ack;
    expiring asset→Wallet. Original gesture order preserved (acting on a
    band acks it, so counting must precede any click).

    v1.5: bands render only when FIRED — that is their contract — and a
    prior module may legitimately have acked every open alert. When none
    is open, the case provisions its own crossing through real endpoints
    (the freeze self-sufficiency rule) instead of skipping: a seeded award
    row + a threshold watch + one refresh."""
    _today(page)
    if not page.locator(".alert:has-text('crossed below')").count() \
            and not (api("/api/alerts") or {}).get("alerts"):
        conn = db()
        seed_award_row(conn, source="testb3", miles=12000, taxes=10.0)
        conn.close()
        w = api("/api/watches", {
            "origin": "SFO", "destination": "FRA",
            "departure_date": DATE_SEED, "cabin": "business",
            "label": "B3 self-provisioned alert watch",
            "award_alert_below": 999999,
            "original_query": {"mode": "award", "origin": "SFO",
                               "destination": "FRA", "date": DATE_SEED,
                               "cabin": "business", "filters": {}},
            "tracked_axes": ["award"]})
        api(f"/api/watches/{w['id']}/refresh", {}, "POST")
        _today(page)
    band = page.locator(".alert")
    assert band.count() >= 2, "seeded fired alert + expiring asset should render"
    watch_alert = page.locator(".alert:has-text('crossed below')").first
    watch_alert.locator("button:text-is('view')").click()
    wait_h1(page, "Watching")

    _today(page)
    before = page.locator(".alert:has-text('crossed below')").count()
    assert before >= 1
    page.locator(".alert:has-text('crossed below')").first \
        .locator("button:text-is('dismiss')").click()
    page.wait_for_timeout(800)
    page.wait_for_selector(".grid .tile", timeout=15000)
    after = page.locator(".alert:has-text('crossed below')").count()
    assert after == before - 1, "dismiss should ack + re-render the band"

    expiring = page.locator(".alert:has-text('expires')").first
    expiring.locator("button:text-is('wallet')").click()
    wait_h1(page, "Wallet")


def test_B4_top_movers_sparkline(page):
    """B4 · movers render sparklines from the watch history; click → Watching."""
    _today(page)
    tile = page.locator(".grid .tile:has(.lead:text-is('Top movers'))")
    assert tile.count() == 1
    assert tile.locator("svg.spark").count() >= 1, \
        f"no sparkline in movers tile: {tile.inner_text()[:200]}"
    tile.click()
    wait_h1(page, "Watching")


def test_B5_best_award_opportunity_prefills_search(page):
    """B5 · click → Search with the watch's route + date prefilled.

    v1.5: the old `"cpp" in body` check also matched the honest empty copy
    ("No cpp yet — …") — too weak to tell ranked from unrankable, which is
    exactly the state a live no-space reprice produces. Ranked now demands
    a cpp NUMBER; the empty state skips with the reason."""
    _today(page)
    tile = page.locator(".grid .tile:has(.lead:text-is('Best award opportunity'))")
    assert tile.count() == 1
    body = tile.inner_text()
    if "No cpp yet" in body:
        from tests.qa.conftest import seatsaero_backoff_armed
        armed = seatsaero_backoff_armed()
        pytest.skip("could not exercise ranking + prefill: no watch is"
                    " rankable this run — "
                    + (f"{armed} — NOT attributable to the provider"
                       if armed else
                       "a live reprice on a thinned night leaves award-only"
                       " watches cpp-less; the tile renders its honest"
                       " empty state"))
    assert re.search(r"\d+(\.\d+)?\s*\ncpp|\d+(\.\d+)?\s*cpp", body), \
        f"ranked tile must show a cpp NUMBER: {body}"
    tile.click()
    wait_h1(page, "Search")
    inputs = page.locator(".r2-qrow--sr .input--route")
    assert inputs.nth(0).input_value().startswith("SFO")
    assert inputs.nth(1).input_value().startswith("FRA")


def test_B6_deals_and_inventory_row(page):
    """B6 · deals tile (cached deal) → Search·Discover; inventory tile →
    Search·Upgrades."""
    _today(page)
    deals = page.locator(".grid .tile:has(.lead:text-is('Deals highlight'))")
    assert deals.count() == 1
    body = deals.inner_text()
    assert "Lisbon" in body or "LIS" in body, f"seeded deal missing: {body}"
    assert "$488" in body
    deals.click()
    wait_h1(page, "Search")
    assert page.locator(".tab--active:has-text('Discover')").count() == 1

    _today(page)
    inv = page.locator(".grid .tile:has(.lead:text-is('Inventory movement'))")
    assert inv.count() == 1
    inv.click()
    wait_h1(page, "Search")
    assert page.locator(".tab--active:has-text('Upgrades')").count() == 1


def test_B7_wallet_quartet(page):
    """B7 · PlusPoints / Travel credit / At-risk / Net position → Wallet."""
    for lead in ("PlusPoints", "Travel credit", "At risk 90d", "Net position"):
        _today(page)
        tile = page.locator(f".grid .tile:has(.lead:text-is('{lead}'))")
        assert tile.count() == 1, f"missing quartet tile {lead}"
        tile.click()
        wait_h1(page, "Wallet")
    # the seeded expiring balance drives the soonest-expiry caption
    _today(page)
    pp = page.locator(".grid .tile:has(.lead:text-is('PlusPoints'))")
    text = pp.inner_text()
    assert re.search(r"\d", text) and "14 days" in text, \
        f"seeded 14-day expiry should surface: {text}"


def test_B8_rail_cards(page):
    """B8 · boarding pass→Trips; requal→Wallet; fare key→glossary; recent
    activity→Watching; tidbit→glossary."""
    _today(page)
    page.wait_for_selector(".rrail .rr-card", timeout=15000)
    boarding = page.locator(".boarding")
    assert boarding.count() == 1, "seeded next flight should render a boarding pass"
    assert "LH455" in boarding.inner_text() or "UA58" in boarding.inner_text()
    boarding.click()
    wait_h1(page, "Trips")

    _today(page)
    requal = page.locator(".rr-card--link:has(h4:text-is('Requalification pace'))")
    if requal.count():
        requal.click()
        wait_h1(page, "Wallet")
        _today(page)

    fare_key = page.locator(".rr-card:has(h4:text-is('Fare class key'))")
    assert fare_key.count() == 1
    fare_key.locator(".link--accent").click()
    page.wait_for_selector(".drawer:has(.drawer-title:text-is('Fare classes'))",
                           timeout=4000)
    body = page.locator(".drawer").inner_text()
    for code in ("PZ", "IN", "PN", "RN", "XN", "ZN"):
        assert code in body
    close_drawer(page)

    recent = page.locator(".rr-card--link:has(h4:text-is('Recent activity'))")
    assert recent.count() == 1
    recent.click()
    wait_h1(page, "Watching")

    _today(page)
    tidbit = page.locator(".rr-card--link:has-text('TIDBIT')")
    assert tidbit.count() == 1
    tidbit.click()
    page.wait_for_selector(".drawer:has(.drawer-title:text-is('Fare classes'))",
                           timeout=4000)
    close_drawer(page)
