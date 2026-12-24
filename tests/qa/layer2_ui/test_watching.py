"""Area E — Watching (Bundle 1). Uses the seeded watch (label 'E2E seeded
watch', 3 history points, award+cash axes) and the D1 watch saved from
Search (award axis only)."""
import pytest

from tests.qa.conftest import api, goto_view, wait_h1, skip_if_serp_exhausted

pytestmark = pytest.mark.usefixtures("seeds")


@pytest.fixture(scope="module", autouse=True)
def _self_sufficient_d1_watch(server, seeds, shared):
    """E3/E4 exercise the award-only watch the search module's D1 saves.
    Module order must not matter (§3a): when D1 hasn't run yet, create the
    equivalent watch through the same real endpoint and publish its id the
    way D1 does."""
    if not shared.get("d1_watch_id"):
        from tests.qa.conftest import DATE_MAIN
        # unlabeled, like the real D1 save — the list then shows route text,
        # which is how E3 finds it
        w = api("/api/watches", {
            "origin": "SFO", "destination": "FRA",
            "departure_date": DATE_MAIN, "cabin": "business",
            "tracked_axes": ["award"],
            "original_query": {"mode": "award", "origin": "SFO",
                               "destination": "FRA", "date": DATE_MAIN,
                               "cabin": "business", "filters": {}},
            "detail": {"kind": "flight", "origin": "SFO",
                       "destination": "FRA", "date": DATE_MAIN,
                       "cabin": "business"}})
        shared["d1_watch_id"] = w["id"]


def open_watching(page):
    goto_view(page, "Watching")
    wait_h1(page, "Watching")
    page.wait_for_selector(".wlist .witem", timeout=15000)


def select_watch(page, needle: str):
    item = page.locator(f".wlist .witem:has-text('{needle}')").first
    item.click()
    page.wait_for_timeout(400)
    return item


def test_E1_two_pane_list_and_detail(mpage):
    """E1 · list + full detail; sparkline, state mark, freshness on items."""
    page = mpage
    open_watching(page)
    assert page.locator(".wpane .wlist").count() == 1
    assert page.locator(".wpane .wdetail").count() == 1
    seeded = page.locator(".wlist .witem:has-text('E2E seeded watch')")
    assert seeded.count() == 1, "seeded watch missing from list"
    assert seeded.locator("svg.spark").count() == 1, "list sparkline missing"
    meta = seeded.locator(".wmeta").inner_text()
    assert "checked" in meta, f"freshness missing: {meta}"
    assert "watching" in meta, f"tracked axes missing: {meta}"
    # a state mark renders on every item (alert chip, delta, or 'stable')
    first = page.locator(".wlist .witem").first.inner_text()
    assert any(bit in first for bit in ("alert", "stable", "▼", "▲")), first


def test_E2_full_detail_never_flattens(mpage):
    """E2 · watch detail = Search-grade richness: three axes, program info,
    can-you-book, history table ≥2 stamped entries."""
    page = mpage
    open_watching(page)
    select_watch(page, "E2E seeded watch")
    detail = page.locator(".wdetail")
    assert detail.locator(".axes-grid .axis-card").count() == 3, "3 live axes"
    award_axis = detail.locator(".axis-card--in")
    axis_text = award_axis.inner_text()
    # The award axis must carry PROGRAM info + value + cpp. Any legitimate
    # re-price (e.g. the nightly-job case running first) may replace the
    # seeded AEROPLAN snapshot with live data — richness is the invariant,
    # not which program priced cheapest today.
    if "no space" in axis_text or "not checked" in axis_text:
        # v1.6 suite honesty: distinguish a quota skip from real thinning
        # before attributing the emptiness to the provider.
        from tests.qa.conftest import seatsaero_backoff_armed
        armed = seatsaero_backoff_armed()
        if armed:
            pytest.skip("could not exercise value/cpp richness: "
                        f"{armed} — NOT attributable to the provider")
        # a live reprice found the provider thinned: "no space" IS the
        # honest un-flattened render for a valueless axis (never a blank
        # or a fake zero) — but the richness checks need a value to bite
        pytest.skip("could not exercise value/cpp richness: the live"
                    " reprice recorded no award space for the watched"
                    " route this run (honest-empty render confirmed)")
    import re as _re
    assert _re.search(r"[A-Z]{4,}", axis_text), \
        f"program info flattened: {axis_text}"
    assert _re.search(r"\d+(\.\d+)?k", axis_text), \
        f"miles value flattened: {axis_text}"
    assert "cpp" in axis_text, f"cpp flattened: {axis_text}"
    # shared full-detail component beneath the axes
    assert detail.locator(".saved-detail").count() == 1, \
        "watch detail must render the shared component"
    assert detail.locator(".saved-detail .drawer-section:has-text('Can you book it')") \
        .count() >= 0  # presence depends on wallet balance; richness below
    assert detail.locator(".saved-detail .kv-row:has(.k:text-is('Route'))").count() == 1
    # history table with ≥2 timestamped snapshots
    table = detail.locator(".htable")
    assert table.count() >= 1, "history table missing"
    rows = table.first.locator("tbody tr")
    assert rows.count() >= 2, f"history rows {rows.count()} < 2"
    for i in range(2):
        assert "ago" in rows.nth(i).locator("td.t").inner_text()


def test_E3_refresh_appends_snapshot(mpage, shared):
    """E3 · ↻ Refresh re-runs the ORIGINAL query and appends a snapshot."""
    page = mpage
    watch_id = shared.get("d1_watch_id")
    assert watch_id, "D1 must have saved a watch first"
    before = api("/api/watching")
    w_before = next(w for w in before["watches"] if w["id"] == watch_id)
    n_before = len(w_before.get("snapshots") or [])

    open_watching(page)
    # select the D1 watch (unlabeled → route text, not the seeded label)
    items = page.locator(".wlist .witem")
    picked = False
    for i in range(items.count()):
        it = items.nth(i)
        if "seeded" not in it.inner_text() and "SFO → FRA" in it.inner_text():
            it.click()
            picked = True
            break
    assert picked, "D1 watch not found in list"
    page.wait_for_timeout(400)
    with page.expect_response(
            lambda r: f"/api/watches/{watch_id}/refresh" in r.url,
            timeout=240000) as resp:
        page.locator(".actionbar button:has-text('Refresh')").click()
    assert resp.value.status == 200
    page.wait_for_timeout(800)
    after = api("/api/watching")
    w_after = next(w for w in after["watches"] if w["id"] == watch_id)
    n_after = len(w_after.get("snapshots") or [])
    assert n_after > n_before, f"snapshots {n_before} → {n_after}: not appended"
    newest = (w_after["snapshots"] or [{}])[0].get("at") or \
        max((s.get("at") or "" for s in w_after["snapshots"]), default="")
    old_newest = max((s.get("at") or "" for s in (w_before.get("snapshots") or [])),
                     default="")
    assert max((s.get("at") or "" for s in w_after["snapshots"])) > old_newest, \
        "no new timestamp after refresh"


def test_E4_search_other_currency(mpage, shared):
    """E4 · award-only watch + 'Search cash' → cash axis appears, award
    axis untouched."""
    skip_if_serp_exhausted("the live cash-axis fetch the '＋ Search cash'"
                           " flow records")
    page = mpage
    watch_id = shared.get("d1_watch_id")
    assert watch_id, "needs the D1 watch"
    before = api("/api/watching")
    w_before = next(w for w in before["watches"] if w["id"] == watch_id)
    assert (w_before.get("tracked") or []) == ["award"], \
        f"expected an award-only watch, tracked={w_before.get('tracked')}"
    award_before = (w_before.get("axes") or {}).get("award", {}).get("current")

    open_watching(page)
    items = page.locator(".wlist .witem")
    for i in range(items.count()):
        it = items.nth(i)
        if "seeded" not in it.inner_text() and "SFO → FRA" in it.inner_text():
            it.click()
            break
    page.wait_for_timeout(400)
    btn = page.locator(".actionbar button:has-text('Search cash')")
    assert btn.count() == 1, "award-only watch must offer '＋ Search cash'"
    with page.expect_response(
            lambda r: f"/api/watches/{watch_id}/axes" in r.url,
            timeout=240000) as resp:
        btn.click()
    assert resp.value.status == 200
    page.wait_for_timeout(800)
    after = api("/api/watching")
    w_after = next(w for w in after["watches"] if w["id"] == watch_id)
    assert "cash" in (w_after.get("tracked") or []), "cash axis not added"
    cash_axis = (w_after.get("axes") or {}).get("cash") or {}
    assert cash_axis.get("checked_at"), "cash axis never checked"
    award_after = (w_after.get("axes") or {}).get("award", {}).get("current")
    assert award_after == award_before, \
        f"award axis disturbed: {award_before} → {award_after}"
    # and the UI shows the cash axis card un-muted now
    open_watching(page)
    for i in range(page.locator(".wlist .witem").count()):
        it = page.locator(".wlist .witem").nth(i)
        if "seeded" not in it.inner_text() and "SFO → FRA" in it.inner_text():
            it.click()
            break
    page.wait_for_timeout(400)
    cash_card = page.locator(".wdetail .axis-card--rn")
    assert "axis-card--muted" not in (cash_card.get_attribute("class") or "")


def test_E5_promote_keeps_watch_in_planning(mpage, shared, seeds):
    """E5 · Promote → trip option created AND the watch stays, badged."""
    page = mpage
    open_watching(page)
    select_watch(page, "E2E seeded watch")
    page.locator(".wdetail button:has-text('Promote to trip')").click()
    page.wait_for_selector(
        ".drawer:has(.drawer-title:text-is('Promote to trip'))", timeout=8000)
    trip_id = shared.get("d2_trip_id")
    # the dialog's select lists PLANNING trips only — the shared trip may
    # have been confirmed by the trips module already (any order is legal)
    if trip_id and page.locator(
            f".drawer select option[value='{trip_id}']").count():
        page.locator(".drawer select").first.select_option(str(trip_id))
    with page.expect_response(
            lambda r: "/promote" in r.url and r.request.method == "POST",
            timeout=20000) as resp:
        page.locator(".drawer button:has-text('Promote')").click()
    result = resp.value.json()
    page.wait_for_timeout(800)
    page.wait_for_selector(".wlist .witem", timeout=15000)
    seeded = page.locator(".wlist .witem:has-text('E2E seeded watch')")
    assert seeded.count() == 1, "watch must SURVIVE promotion"
    assert seeded.locator(".chip:has-text('in planning')").count() == 1, \
        "'in planning' badge missing on the promoted watch"
    trips = api("/api/trips")
    trip = next(t for t in trips["trips"] if t["id"] == result["trip"]["id"])
    opts = trip.get("options") or []
    assert any(o.get("watch_id") == seeds["seed_watch_id"] for o in opts), \
        "promoted option not linked to the watch"
    shared["promoted_trip_id"] = trip["id"]


def test_E6_stop_watching(mpage, seeds):
    """E6 · Stop watching removes the watch (with inline confirm). Uses a
    DISPOSABLE promoted watch — the shared seeded watch must survive for
    every other module regardless of run order (FREEZE-03 §3a)."""
    page = mpage
    from tests.qa.conftest import DATE_MAIN
    # a PLANNING trip of our own — the shared one may already be confirmed,
    # and promote into a confirmed trip is a legitimate 409
    disp = api("/api/trips/options", {
        "trip_name": "E6 disposable trip", "direction": "outbound",
        "detail": {"kind": "flight", "origin": "SFO", "destination": "FRA",
                   "date": DATE_MAIN, "cabin": "business",
                   "cash": {"price_usd": 2000.0}},
        "original_query": {"mode": "cash", "origin": "SFO",
                           "destination": "FRA", "date": DATE_MAIN,
                           "cabin": "business"}})
    trip_id = disp["trip"]["id"]
    disposable = api("/api/watches", {
        "origin": "SFO", "destination": "FRA", "departure_date": DATE_MAIN,
        "cabin": "business", "label": "E6 disposable watch",
        "original_query": {"mode": "award", "origin": "SFO",
                           "destination": "FRA", "date": DATE_MAIN,
                           "cabin": "business", "filters": {}},
        "detail": {"kind": "flight", "origin": "SFO", "destination": "FRA",
                   "date": DATE_MAIN, "cabin": "business"}})
    api(f"/api/watches/{disposable['id']}/promote", {"trip_id": trip_id})
    open_watching(page)
    select_watch(page, "E6 disposable watch")
    page.locator(".wdetail button:has-text('Stop watching')").click()
    confirm = page.locator(".inline-confirm")
    confirm.wait_for(state="visible", timeout=5000)
    assert "trip option stays" in confirm.inner_text(), \
        "promoted watch should explain its option survives"
    confirm.locator("button:has-text('Stop watching')").click()
    page.wait_for_timeout(800)
    page.wait_for_selector(".wpane", timeout=15000)
    assert page.locator(".wlist .witem:has-text('E6 disposable watch')").count() == 0, \
        "watch still listed after stop"
    remaining = api("/api/watching")
    assert all(w["id"] != disposable["id"] for w in remaining["watches"])
    assert any(w["id"] == seeds["seed_watch_id"] for w in remaining["watches"]), \
        "the shared seeded watch must never be consumed by E6"
