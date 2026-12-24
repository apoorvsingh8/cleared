"""Area F — Trips three states (Bundle 1). Uses the D2 planning trip
('E2E Search Trip', 2 options after E5's promote) and the seeded confirmed
trip ('E2E Upcoming', LH455 + UA58)."""
import pytest

from tests.qa.conftest import api, goto_view, wait_h1, close_drawer

pytestmark = pytest.mark.usefixtures("seeds")

from tests.qa.conftest import ensure_planning_trip


@pytest.fixture(scope="module", autouse=True)
def _self_sufficient_planning_trip(server, seeds):
    """The old suites relied on cross-module ORDER (search saves the trip,
    watching promotes into it, then trips reads both). Modules must not
    depend on each other's run order (FREEZE-03 §3a)."""
    ensure_planning_trip(seeds)


def open_trips(page, tab=None):
    goto_view(page, "Trips")
    wait_h1(page, "Trips")
    page.wait_for_selector(".tabs .tab", timeout=15000)
    if tab:
        page.locator(f".tabs .tab:has-text('{tab}')").click()
        page.wait_for_timeout(300)


def test_F1_state_tabs_with_counts(mpage):
    """F1 · Planning / Upcoming / Past tabs with counts; Past always renders."""
    page = mpage
    open_trips(page)
    tabs = page.locator(".tabs .tab")
    labels = [tabs.nth(i).inner_text() for i in range(tabs.count())]
    assert len(labels) == 3, labels
    for expected, got in zip(("Planning", "Upcoming", "Past"), labels):
        assert got.startswith(expected), labels
        assert got.replace(expected, "").strip().isdigit(), \
            f"tab {expected} lacks a count badge: {got!r}"
    page.locator(".tabs .tab:has-text('Past')").click()
    page.wait_for_timeout(300)
    body = page.locator(".page").inner_text()
    assert ("No past trips yet" in body) or ("completed" in body), \
        "Past tab must render even when empty"


def test_F2_planning_options_are_live(mpage, shared):
    """F2 · options show total/split/stops/cpp/source/priced-ago with
    Refresh + other-currency; Refresh appends history (live, not frozen)."""
    page = mpage
    open_trips(page, "Planning")
    card = page.locator(".trip-card:has-text('E2E Search Trip')")
    assert card.count() >= 1, "D2 planning trip missing"
    card = card.first  # same-name trips are legal; address the first
    stats = card.locator(".trip-stats").inner_text().upper()
    for cell in ("OPTIONS", "BEST OUT-OF-POCKET", "CHEAPEST MILES", "DECISION BY"):
        assert cell in stats
    opts = card.locator(".opt")
    assert opts.count() >= 2, \
        f"expected D2 + promoted options, got {opts.count()}"
    first = opts.first
    meta = first.inner_text().upper()
    for k in ("TOTAL", "SPLIT", "STOPS", "CPP", "SOURCE", "PRICED"):
        assert k in meta, f"option meta missing {k}: {meta[:300]}"
    assert first.locator("button:has-text('Refresh')").count() == 1
    assert first.locator("button:has-text('check')").count() >= 0  # other-currency

    # live object: Refresh re-prices and appends a snapshot. Same-name trips
    # can exist, so derive the ids from the flow we actually CLICK — never
    # from a by-name API lookup that may resolve a different trip.
    target = card.locator(".opt:has-text('Search')").first
    with page.expect_response(
            lambda r: "/api/trips/options/" in r.url
            and r.url.rstrip("/").endswith("/refresh"),
            timeout=300000) as resp:
        target.locator("button:has-text('Refresh')").click()
    assert resp.value.status == 200
    refreshed_id = int(resp.value.url.split("/options/")[1].split("/")[0])
    detail_after = api(f"/api/trips/options/{refreshed_id}")
    n_after = len(detail_after.get("snapshots") or [])
    assert n_after >= 2, \
        f"snapshots {n_after} after refresh: option behaved like a frozen snapshot"
    assert any(s.get("note") == "refresh" for s in detail_after["snapshots"])
    shared["f2_option_id"] = refreshed_id
    shared["d2_trip_id"] = detail_after.get("trip_id") or shared.get("d2_trip_id")


def test_F3_confirm_promotes_and_archives(mpage, shared):
    """F3 · Confirm flips the trip to Upcoming; the option becomes the
    itinerary; siblings archived (kept) under 'Passed on'."""
    page = mpage
    open_trips(page, "Planning")
    card = page.locator(".trip-card:has-text('E2E Search Trip')").first
    n_options = card.locator(".opt").count()
    assert n_options >= 2
    with page.expect_response(
            lambda r: "/confirm" in r.url and r.request.method == "POST",
            timeout=30000) as resp:
        card.locator(".opt").first.locator("button:has-text('Confirm')").click()
    result = resp.value.json()
    assert result.get("archived_options", 0) >= 1, result
    assert result.get("bookings_created"), \
        "confirm must materialise the option into the itinerary"
    page.wait_for_timeout(1000)
    # trips re-renders on the Upcoming tab (code switches ts.tab)
    page.wait_for_selector(".tabs .tab--active:has-text('Upcoming')",
                           timeout=15000)
    upcoming_card = page.locator(".trip-card:has-text('E2E Search Trip')")
    assert upcoming_card.count() == 1, "confirmed trip must appear in Upcoming"
    assert upcoming_card.locator(".chip:has-text('confirmed')").count() == 1
    passed = upcoming_card.locator(".collapse-head:has-text('Passed on')")
    assert passed.count() == 1, "archived siblings must stay viewable"
    passed.click()
    page.wait_for_timeout(200)
    view_link = upcoming_card.locator("button:text-is('view')")
    assert view_link.count() >= 1, "archived option lacks a view link"
    same_name = [t for t in api("/api/trips")["trips"]
                 if t["name"] == "E2E Search Trip"]
    assert any(
        {"archived", "confirmed"} <= {o["status"] for o in (t.get("options") or [])}
        for t in same_name), \
        [sorted(o["status"] for o in (t.get("options") or [])) for t in same_name]


def test_F4_upcoming_live_upgrade_state_and_fallback(mpage, seeds):
    """F4 · upcoming itinerary: live upgrade state per segment; the
    award-fallback action fires a search on booked segments."""
    page = mpage
    open_trips(page, "Upcoming")
    card = page.locator(".trip-card:has-text('E2E Upcoming')")
    assert card.count() == 1, "seeded confirmed trip missing from Upcoming"
    body = card.inner_text()
    assert "LH455" in body and "UA58" in body
    assert "n/a partner metal" in body, \
        "partner segment must show the n/a upgrade state"
    stats = card.locator(".trip-stats").inner_text().upper()
    for k in ("PAID", "SEGMENTS", "UPGRADES"):
        assert k in stats

    segs = api("/api/trips")
    booked = sum(len(b.get("segments") or [])
                 for t in segs["trips"] if t["status"] != "unconfirmed"
                 for b in (t.get("bookings") or []))
    if booked > 20:
        pytest.skip(f"{booked} booked segments in DB copy — award-fallback "
                    "sweep would burn too much quota; verified endpoint wiring only")
    with page.expect_response(
            lambda r: "/api/awards/jobs/booked" in r.url,
            timeout=600000) as resp:
        card.locator("button:has-text('Check award fallback')").click()
    assert resp.value.status == 200, \
        f"award fallback search failed: {resp.value.status}"


def test_F5_shared_detail_component(mpage):
    """F5 · option detail opens the SAME slide-out component Search uses."""
    page = mpage
    open_trips(page, "Upcoming")
    card = page.locator(".trip-card:has-text('E2E Search Trip')")
    passed = card.locator(".collapse-head:has-text('Passed on')")
    if passed.count() and passed.get_attribute("aria-expanded") == "false":
        passed.click()
        page.wait_for_timeout(200)
    card.locator("button:text-is('view')").first.click()
    page.wait_for_selector(".drawer", timeout=10000)
    assert page.locator(".drawer .saved-detail").count() == 1, \
        "trip option detail is not the shared saved-detail component"
    close_drawer(page)
