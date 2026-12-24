"""Area I — Cross-cutting: freshness, reduced motion, focus rings, console
errors, contrast, the ONE shared slide-out."""
import re

import pytest

from tests.qa.conftest import (
    BASE, CONSOLE_LOG, CONTRAST_JS, DATE_SEED, goto_view, wait_h1,
    close_drawer, pick_airport, pick_date)
from tests.qa.conftest import api, ensure_planning_trip, seed_award_row
from tests.qa.layer2_ui.test_search import open_route_tab, set_mode, click_search

pytestmark = pytest.mark.usefixtures("seeds")


@pytest.fixture(scope="module", autouse=True)
def _self_sufficient_planning_trip(server, seeds):
    """Cross-surface cases read the planning trip's options — ensure they
    exist regardless of module run order (FREEZE-03 §3a)."""
    ensure_planning_trip(seeds)


def test_I1_freshness_markers(page):
    """I1 · every priced value carries a freshness marker."""
    misses = []
    goto_view(page, "Watching")
    wait_h1(page, "Watching")
    page.wait_for_selector(".wlist .witem", timeout=15000)
    metas = page.locator(".wlist .witem .wmeta")
    for i in range(min(metas.count(), 5)):
        if not re.search(r"checked \d+[mhd]|never checked", metas.nth(i).inner_text()):
            misses.append(f"watch item {i}: {metas.nth(i).inner_text()!r}")
    goto_view(page, "Trips")
    wait_h1(page, "Trips")
    page.wait_for_selector(".tabs .tab", timeout=15000)
    page.locator(".tabs .tab:has-text('Planning')").click()
    page.wait_for_timeout(400)
    opts = page.locator(".opt")
    for i in range(min(opts.count(), 4)):
        if "priced" not in opts.nth(i).inner_text():
            misses.append(f"trip option {i} lacks 'priced N ago'")
    # award-mode cash reference labels its cache age
    open_route_tab(page)
    set_mode(page, "award")
    pick_airport(page, 0, "SFO", "SFO")
    pick_airport(page, 1, "FRA", "FRA")
    pick_date(page, DATE_SEED)
    click_search(page, "/api/awards/search")
    page.wait_for_selector(".anchor--award", timeout=30000)
    foot = page.locator(".r2-zone .r2-foot").first
    if foot.count():
        body = foot.inner_text()
        if "ago" not in body:
            misses.append("results footer lacks fetched-ago stamps")
    assert not misses, "; ".join(misses)


def test_I2_reduced_motion(server, playwright_browser):
    """I2 · prefers-reduced-motion: slide-out opens/closes without the
    animation delay; hover lift transitions are disabled."""
    ctx = playwright_browser.new_context(reduced_motion="reduce",
                                         viewport={"width": 1440, "height": 940})
    page = ctx.new_page()
    try:
        page.goto(BASE)
        page.wait_for_selector(".nav-item", timeout=15000)
        goto_view(page, "Today")
        page.wait_for_selector(".rr-card", timeout=15000)
        page.locator(".rr-card .link--accent").first.click()
        page.wait_for_selector(".drawer", timeout=4000)
        page.keyboard.press("Escape")
        page.wait_for_selector(".drawer", state="detached", timeout=120)
        tile = page.locator(".grid button.tile--link").first
        dur = tile.evaluate("el => getComputedStyle(el).transitionDuration")
        assert all(float(d.replace("s", "")) < 0.02 for d in dur.split(",")), \
            f"hover-lift transition still animated under reduced motion: {dur}"
    finally:
        ctx.close()


def test_I3_keyboard_focus_rings(page):
    """I3 · visible focus rings on interactive elements via the keyboard."""
    page.keyboard.press("Tab")  # skip-link
    seen_ring = 0
    checked = 0
    for _ in range(12):
        page.keyboard.press("Tab")
        info = page.evaluate("""() => {
          const el = document.activeElement;
          if (!el || el === document.body) return null;
          const cs = getComputedStyle(el);
          return {tag: el.tagName, cls: el.className,
                  outline: cs.outlineStyle, width: cs.outlineWidth,
                  shadow: cs.boxShadow};
        }""")
        if not info:
            continue
        checked += 1
        if (info["outline"] != "none" and info["width"] != "0px") or \
                info["shadow"] != "none":
            seen_ring += 1
    assert checked >= 5, "keyboard traversal never reached interactive elements"
    assert seen_ring >= checked * 0.8, \
        f"only {seen_ring}/{checked} focused elements show a ring"


def test_I4_console_errors_sweep(page):
    """I4 · visit every page + a drawer + a search render: zero console
    errors / page errors."""
    marker = len(CONSOLE_LOG)
    for view in ("Today", "Search", "RouteMaxx", "Watching", "Trips",
                 "Wallet", "Settings"):
        goto_view(page, view)
        wait_h1(page, view)
        page.wait_for_timeout(700)
    open_route_tab(page)
    page.locator("button:has-text('View Raw Inventory')").click()
    wait_h1(page, "Raw Inventory")
    page.wait_for_timeout(700)
    goto_view(page, "Today")
    page.wait_for_selector(".rr-card", timeout=15000)
    page.locator(".rr-card .link--accent").first.click()
    page.wait_for_selector(".drawer", timeout=4000)
    close_drawer(page)
    page.wait_for_timeout(500)
    mine = [e for e in CONSOLE_LOG[marker:]]
    hard = [e for e in mine if e["kind"] == "pageerror"]
    softish = [e for e in mine if e["kind"] == "console"
               and "Failed to load resource" not in e["text"]]
    net404 = [e for e in mine if "Failed to load resource" in e.get("text", "")]
    assert not hard, f"JS page errors: {hard}"
    assert not softish, f"console.error output: {softish}"
    assert not net404, \
        f"network errors logged to console during the sweep: " \
        f"{[e['text'][:120] for e in net404[:5]]}"


def test_I5_contrast_spot_checks(page):
    """I5 · rendered pairings clear the 4.5:1 floor (3:1 for large text)."""
    goto_view(page, "Today")
    page.wait_for_selector(".grid .tile", timeout=15000)
    samples = [
        (".tile-label .lead", "tile label"),
        (".tile-cap", "tile caption"),
        (".page-head .sub", "page subtitle"),
        (".nav-item:not(.nav-item--active) .nav-label", "inactive nav label"),
        (".rr-card h4", "rail card heading"),
    ]
    failures = []
    for sel, name in samples:
        el = page.locator(sel).first
        if not el.count():
            continue
        r = el.evaluate(CONTRAST_JS)
        size = float(r["size"].replace("px", ""))
        big = size >= 24 or (size >= 18.66 and int(r["weight"]) >= 700)
        floor = 3.0 if big else 4.5
        if r["ratio"] < floor:
            failures.append(f"{name}: {r['ratio']:.2f} ({r['color']} on "
                            f"{r['bg']}, {r['size']}) < {floor}")
    goto_view(page, "Search")
    wait_h1(page, "Search")
    for sel, name in [(".mode-hint", "mode hint"),
                      (".r2-gobar .summary", "go bar summary"),
                      (".tab:not(.tab--active)", "inactive tab")]:
        el = page.locator(sel).first
        if not el.count():
            continue
        r = el.evaluate(CONTRAST_JS)
        if r["ratio"] < 4.5:
            failures.append(f"{name}: {r['ratio']:.2f} ({r['color']} on {r['bg']})")
    assert not failures, "; ".join(failures)


def test_I6_one_shared_slide_out(page, shared, db):
    """I6 · the detail slide-out is ONE component across Search, Watching,
    and Trips (same .saved-detail structure); RouteMaxx journeys reuse the
    one journey drawer in both RouteMaxx and Trips (rmx2 F7, ex-H11)."""
    def kv_structure(root):
        return root.evaluate("""(el) => {
          const shell = el.closest('.drawer') || document;
          return {
            root: el.className,
            sections: [...el.querySelectorAll('.drawer-section')].length,
            eyebrows: [...el.querySelectorAll('.eyebrow')].map(
                e => e.textContent.split('·')[0].trim()).slice(0, 6),
            kvClasses: el.querySelector('.kv-row') ? 'kv-row' : null,
          };
        }""")

    # Search surface (seeded route — no network beyond one award call).
    # Seed our OWN route-level row: rows must exist even when this module
    # runs before the G-block seeds and the provider is in backoff (§3a).
    conn = db()
    seed_award_row(conn, source="testshared", miles=20000, taxes=50.0)
    conn.close()
    open_route_tab(page)
    set_mode(page, "award")
    pick_airport(page, 0, "SFO", "SFO")
    pick_airport(page, 1, "FRA", "FRA")
    pick_date(page, DATE_SEED)
    click_search(page, "/api/awards/search")
    page.wait_for_selector(".anchor--award", timeout=30000)
    page.locator("[data-testid='sr-rows'] .sr-row, [data-testid='sr-route-rows'] .sr-row").first.click()
    page.wait_for_selector(".drawer .saved-detail", timeout=8000)
    search_sig = kv_structure(page.locator(".drawer .saved-detail"))
    close_drawer(page)

    # Watching surface (inline pane — same builder, structural rule)
    goto_view(page, "Watching")
    wait_h1(page, "Watching")
    page.wait_for_selector(".wlist .witem", timeout=15000)
    watch_sig = None
    items = page.locator(".wlist .witem")
    for i in range(items.count()):
        items.nth(i).click()
        page.wait_for_timeout(400)
        if page.locator(".wdetail .saved-detail").count():
            watch_sig = kv_structure(page.locator(".wdetail .saved-detail"))
            break
    assert watch_sig, "no watch renders the shared detail component"

    # Trips surface
    goto_view(page, "Trips")
    wait_h1(page, "Trips")
    page.wait_for_selector(".tabs .tab", timeout=15000)
    page.locator(".tabs .tab:has-text('Upcoming')").click()
    page.wait_for_timeout(400)
    trip_sig = None
    card = page.locator(".trip-card:has-text('E2E Search Trip')")
    if card.count():
        passed = card.locator(".collapse-head:has-text('Passed on')")
        if passed.count() and passed.get_attribute("aria-expanded") == "false":
            passed.click()
            page.wait_for_timeout(200)
        view = card.locator("button:text-is('view')")
        if view.count():
            view.first.click()
            page.wait_for_selector(".drawer .saved-detail", timeout=8000)
            trip_sig = kv_structure(page.locator(".drawer .saved-detail"))
            close_drawer(page)
    if trip_sig is None:
        # order independence: the trips module may not have confirmed yet —
        # a PLANNING option's Detail opens the same shared component
        page.locator(".tabs .tab:has-text('Planning')").click()
        page.wait_for_timeout(400)
        pcard = page.locator(".trip-card:has-text('E2E Search Trip')").first
        detail = pcard.locator(".opt button:has-text('Detail')")
        if detail.count():
            detail.first.click()
            page.wait_for_selector(".drawer .saved-detail", timeout=8000)
            trip_sig = kv_structure(page.locator(".drawer .saved-detail"))
            close_drawer(page)
    assert trip_sig, "no trip option renders the shared detail component"

    for name, sig in (("watching", watch_sig), ("trips", trip_sig)):
        assert sig["root"] == search_sig["root"] == "saved-detail", \
            f"{name} root class diverges: {sig['root']}"
        assert sig["kvClasses"] == search_sig["kvClasses"], \
            f"{name} kv structure diverges"
    # section vocabulary is shared (data-conditional sections may differ)
    vocab = {"Award", "Cash", "Upgrade", "Transfer partners", "History"}
    for name, sig in (("search", search_sig), ("watching", watch_sig),
                      ("trips", trip_sig)):
        assert all(any(e.startswith(v) for v in vocab) or e == ""
                   for e in sig["eyebrows"]), \
            f"{name} sections outside the shared vocabulary: {sig['eyebrows']}"
    shared["i6_signatures"] = {"search": search_sig, "watching": watch_sig,
                               "trips": trip_sig}


def test_I12b_honest_empty_partners_at_shared_consumers(page, db, seeds):
    """v1.3 FQ-11: when no transfer partners reach a program, the shared
    drawer renders an explicit 'no transfer partners reach this program' —
    it never silently removes the section. Pinned at TWO detail.js
    surfaces (Search drawer + Watching inline pane); RouteMaxx's journey
    drawer already carried the honest empty and F5/F7 keep pinning it."""
    conn = db()
    seed_award_row(conn, source="testempty", miles=30000, taxes=40.0)
    conn.close()

    # Search drawer
    open_route_tab(page)
    set_mode(page, "award")
    pick_airport(page, 0, "SFO", "SFO")
    pick_airport(page, 1, "FRA", "FRA")
    pick_date(page, DATE_SEED)
    click_search(page, "/api/awards/search")
    page.wait_for_selector(".anchor--award", timeout=30000)
    row = page.locator(
        "[data-testid='sr-route-rows'] .sr-row:has-text('TESTEMPTY')")
    assert row.count() == 1, "seeded no-partner award missing from results"
    row.click()
    page.wait_for_selector(".drawer .saved-detail", timeout=8000)
    page.wait_for_timeout(1200)   # partners load async
    section = page.locator(".drawer .drawer-section:has-text('Transfer partners')")
    assert section.count() == 1, \
        "partners section removed instead of rendering the honest empty"
    assert "no transfer partners reach this program" in section.inner_text()
    close_drawer(page)

    # Watching inline pane (same shared component, different surface)
    api("/api/watches", {
        "origin": "SFO", "destination": "FRA", "departure_date": DATE_SEED,
        "cabin": "business", "label": "FQ11 empty-partner watch",
        "original_query": {"mode": "award", "origin": "SFO",
                           "destination": "FRA", "date": DATE_SEED,
                           "cabin": "business", "filters": {}},
        "detail": {"kind": "flight", "origin": "SFO", "destination": "FRA",
                   "date": DATE_SEED, "cabin": "business",
                   "award": {"source": "testempty", "mileage_cost": 30000,
                             "total_taxes": 40.0, "taxes_known": True}}})
    goto_view(page, "Watching")
    wait_h1(page, "Watching")
    page.wait_for_selector(".wlist .witem", timeout=15000)
    page.locator(".wlist .witem:has-text('FQ11 empty-partner watch')").first.click()
    page.wait_for_timeout(1500)
    pane = page.locator(".wdetail .drawer-section:has-text('Transfer partners')")
    assert pane.count() == 1, \
        "Watching pane removed the partners section instead of honest empty"
    assert "no transfer partners reach this program" in pane.inner_text()
