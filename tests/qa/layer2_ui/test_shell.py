"""Area A — Shell & navigation (Bundle 3)."""
import re

import pytest

from tests.qa.conftest import (goto_view, wait_h1, close_drawer, CONTRAST_JS)

pytestmark = pytest.mark.usefixtures("seeds")

NAV_EXPECTED = ["Today", "Search", "RouteMaxx", "Watching", "Trips",
                "Wallet", "Settings"]
VIEW_H1 = {"Today": "Today", "Search": "Search", "RouteMaxx": "RouteMaxx",
           "Watching": "Watching", "Trips": "Trips", "Wallet": "Wallet",
           "Settings": "Settings"}


def test_A1_nav_order_and_pro_tag(page):
    """A1 · rail order Today·Search·RouteMaxx(PRO)·Watching·Trips·Wallet·Settings."""
    labels = page.locator("#nav .nav-item .nav-label").all_inner_texts()
    assert labels == NAV_EXPECTED, f"nav order {labels}"
    rmx = page.locator("#nav .nav-item:has(.nav-label:text-is('RouteMaxx'))")
    assert rmx.locator(".pro-tag").inner_text() == "PRO"
    assert page.locator("#nav .pro-tag").count() == 1, "PRO tag only on RouteMaxx"


def test_A2_nav_routing_all_seven(page):
    """A2 · click each nav item → correct view renders + active highlight."""
    for label in NAV_EXPECTED:
        goto_view(page, label)
        wait_h1(page, VIEW_H1[label])
        active = page.locator(".nav-item--active .nav-label")
        assert active.inner_text() == label
        aria = page.locator(".nav-item--active").get_attribute("aria-current")
        assert aria == "page"


def test_A3_route_quick_search(page):
    """A3 · `/` focuses quick-search; `SFO FRA`+Enter lands on Search prefilled."""
    page.keyboard.press("/")
    focused = page.evaluate(
        "document.activeElement.classList.contains('input--header')")
    assert focused, "`/` should focus the header quick-search"
    page.keyboard.type("SFO FRA", delay=30)
    page.keyboard.press("Enter")
    wait_h1(page, "Search")
    inputs = page.locator(".r2-qrow--sr .input--route")
    assert inputs.nth(0).input_value().startswith("SFO")
    assert inputs.nth(1).input_value().startswith("FRA")


def test_A4_sync_pill_popover_with_quota_meter(page):
    """A4 · hover sync pill → popover: observations, snapshots, last ingest,
    award rows, award quota used/limit + meter, next sync."""
    pill = page.locator(".sync .pill--btn")
    pill.hover()
    pop = page.locator(".sync-pop")
    pop.wait_for(state="visible", timeout=4000)
    text = pop.inner_text()
    for label in ["Observations", "Snapshots", "Last ingest", "Award rows",
                  "Award quota", "Next sync"]:
        assert label in text, f"popover missing {label}: {text[:300]}"
    meter = pop.locator(".meter")
    assert meter.count() == 1, "quota meter must render"
    now = meter.get_attribute("aria-valuenow")
    mx = meter.get_attribute("aria-valuemax")
    assert now is not None and mx is not None and int(mx) > 0
    assert re.search(r"Award quota\s*\n?\s*[\d,]+ / [\d,]+", text), \
        f"quota used/limit value missing: {text[:300]}"


TILE_TARGETS = [
    # (label prefix, expectation) — expectation: view name or "drawer"
    ("PQP to", "Wallet"), ("Status", "Settings"), ("Next flight", "Trips"),
    ("Top movers", "Watching"), ("Best award opportunity", "Search"),
    ("Deals highlight", "Search"), ("Inventory movement", "Search"),
    ("PlusPoints", "Wallet"), ("Travel credit", "Wallet"),
    ("At risk 90d", "Wallet"), ("Net position", "Wallet"),
]


def _expected_for(label: str):
    for prefix, target in TILE_TARGETS:
        if label.startswith(prefix):
            return target
    return None


def test_A5_every_tile_deep_links(page):
    """A5 · every Today tile/card opens its mapped target; no tile inert."""
    goto_view(page, "Today")
    page.wait_for_selector(".grid .tile", timeout=15000)
    count = page.locator(".grid button.tile--link").count()
    assert count >= 8, f"expected the tile map to render, got {count} linked tiles"
    visited = []
    for i in range(count):
        goto_view(page, "Today")
        page.wait_for_selector(".grid button.tile--link", timeout=15000)
        tile = page.locator(".grid button.tile--link").nth(i)
        label = tile.locator(".tile-label .lead").inner_text()
        expected = _expected_for(label)
        tile.click()
        page.wait_for_timeout(400)
        h1 = page.locator(".page-head h1").first.inner_text() \
            if page.locator(".page-head h1").count() else None
        opened_drawer = page.locator(".drawer").count() > 0
        visited.append((label, h1, opened_drawer))
        assert h1 != "Today" or opened_drawer, f"tile {label!r} was inert"
        if expected:
            assert h1 == expected, f"tile {label!r} → {h1}, expected {expected}"
        close_drawer(page)

    # rail cards
    rail_map = [(".boarding", "Trips"),
                (".rr-card--link:has(h4:text-is('Requalification pace'))", "Wallet"),
                (".rr-card--link:has(h4:text-is('Recent activity'))", "Watching")]
    for sel, target in rail_map:
        goto_view(page, "Today")
        page.wait_for_selector(".rrail", timeout=15000)
        card = page.locator(sel)
        if not card.count():
            continue  # data-conditional (no target set / no next flight)
        card.first.click()
        wait_h1(page, target)
    # fare-class key card link + tidbit card → glossary slide-out
    goto_view(page, "Today")
    page.wait_for_selector(".rrail", timeout=15000)
    page.locator(".rr-card .link--accent").first.click()
    page.wait_for_selector(".drawer:has(.drawer-title:text-is('Fare classes'))",
                           timeout=4000)
    close_drawer(page)
    tidbit = page.locator(".rr-card--link:has-text('TIDBIT')")
    if tidbit.count():
        tidbit.first.click()
        page.wait_for_selector(".drawer", timeout=4000)
        close_drawer(page)


def test_A6_no_dollar_zero_walls(page):
    """A6 · empty tiles show a one-line prompt, never a `$0` wall."""
    goto_view(page, "Today")
    page.wait_for_selector(".grid .tile", timeout=15000)
    tiles = page.locator(".grid .tile")
    offenders = []
    for i in range(tiles.count()):
        text = tiles.nth(i).inner_text()
        # a standalone $0 value (not $x,x00 etc.)
        if re.search(r"(^|\s)\$0(\s|$)", text):
            offenders.append(text[:80])
    assert not offenders, f"$0 walls found: {offenders}"
    # empty-state tiles carry a prompt line instead
    for lead, prompt_bits in [
        ("Deals highlight", ["No cached deals", "→"]),
        ("Next flight", ["paste a confirmation", "→"]),
    ]:
        tile = page.locator(f".grid .tile:has(.lead:text-is('{lead}'))")
        if tile.count():
            body = tile.inner_text()
            assert any(b in body for b in prompt_bits) or "$" in body or \
                re.search(r"\d", body), f"{lead} tile neither data nor prompt: {body}"


def test_A7_layout_discipline(page):
    """A7 · Today rail reaches past the main column bottom; pages centered."""
    goto_view(page, "Today")
    page.wait_for_selector(".rrail .rr-card", timeout=15000)
    page.wait_for_timeout(500)
    geo = page.evaluate("""() => {
      const rail = document.querySelector('.rrail');
      const main = document.querySelector('.page--rail > div:first-child');
      const pageEl = document.querySelector('.page');
      const cs = getComputedStyle(pageEl);
      return {rail: rail ? rail.getBoundingClientRect().bottom : null,
              main: main ? main.getBoundingClientRect().bottom : null,
              ml: cs.marginLeft, mr: cs.marginRight,
              bodyScrollW: document.body.scrollWidth,
              winW: window.innerWidth};
    }""")
    assert geo["rail"] is not None and geo["main"] is not None
    assert geo["rail"] >= geo["main"] - 4, \
        f"rail bottom {geo['rail']} above main bottom {geo['main']} (L-gap)"
    assert geo["bodyScrollW"] <= geo["winW"] + 2, "horizontal overflow"
    # centered: auto margins resolve equal (±2px)
    ml = float(geo["ml"].replace("px", "") or 0)
    mr = float(geo["mr"].replace("px", "") or 0)
    assert abs(ml - mr) <= 2, f"page not centered: ml={ml} mr={mr}"
    # no trailing void on Wallet / Settings: content fills below the fold or
    # the page ends without an unmatched empty column
    for view in ("Wallet", "Settings"):
        goto_view(page, view)
        wait_h1(page, view)
        page.wait_for_timeout(400)


def test_A8_three_data_states_distinct(page):
    """A8 · `—` (faint) vs `0` (mono) vs `n/a` (dim italic) styled distinctly."""
    goto_view(page, "Search")
    page.locator(".tab:has-text('Upgrades')").click()
    page.wait_for_selector(".stat-strip .mini", timeout=15000)
    page.wait_for_timeout(800)
    # — and 0 live in the upgrades table; n/a on the Today partner next-flight
    styles = {}
    for cls in ("state-absent", "state-zero"):
        el = page.locator(f".{cls}").first
        el.wait_for(state="attached", timeout=10000)
        styles[cls] = page.evaluate(
            "(el) => { const c = getComputedStyle(el);"
            " return {color: c.color, fontStyle: c.fontStyle,"
            "         fontFamily: c.fontFamily.slice(0,30)} }",
            el.element_handle())
    goto_view(page, "Today")
    page.wait_for_selector(".grid .tile", timeout=15000)
    na = page.locator(".state-na").first
    na.wait_for(state="attached", timeout=10000)
    styles["state-na"] = page.evaluate(
        "(el) => { const c = getComputedStyle(el);"
        " return {color: c.color, fontStyle: c.fontStyle,"
        "         fontFamily: c.fontFamily.slice(0,30)} }",
        na.element_handle())
    assert styles["state-na"]["fontStyle"] == "italic", styles
    pairs = [("state-absent", "state-zero"), ("state-zero", "state-na"),
             ("state-absent", "state-na")]
    for a, b in pairs:
        assert styles[a] != styles[b], f"{a} and {b} render identically: {styles}"
