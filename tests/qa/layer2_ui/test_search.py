"""Areas C + D — Search 2.0 modes (★C2-C5, ★C11) and saves (D1, D2).

One module-scoped page drives the natural sequence a user would:
lookup → award search → save → query/result separation → cash → both →
seeded tiebreak → detail → save-to-trips → upgrades → expert. Airport
fields are ALWAYS resolved by clicking a dropdown suggestion — never by
tabbing away. Dates go through the shared r2 date picker.

Search 2.0 DOM: sections ①/② (.r2-sect), go bar (.r2-gobar + .r2-gobtn),
results zone (.r2-zone) with anchor(s), shared controls (.r2-controls),
ONE unified table ([data-testid=sr-rows] .sr-row) and route-level award
rows ([data-testid=sr-route-rows] .sr-row) under a labelled divider.
"""
import json
import re

import pytest

from tests.qa.conftest import (
    DATE_MAIN, DATE_SEED, api, goto_view, wait_h1, close_drawer,
    pick_airport, pick_date, seed_award_row, log_gesture,
    skip_if_serp_exhausted, seatsaero_backoff_armed)

pytestmark = pytest.mark.usefixtures("seeds")

SR_ROW = "[data-testid='sr-rows'] .sr-row"
SR_RL_ROW = "[data-testid='sr-route-rows'] .sr-row"


class Net:
    """Counts the search POSTs actually fired — endpoint-green is not
    user-works, but call-count claims in the go-bar summary must be true."""
    def __init__(self, page):
        self.page = page
        self.cash = 0
        self.award = 0
        self._handler = None

    def __enter__(self):
        def on_request(req):
            if req.method != "POST":
                return
            if "/api/cash/search" in req.url:
                self.cash += 1
            if "/api/awards/search" in req.url:
                self.award += 1
        self._handler = on_request
        self.page.on("request", on_request)
        return self

    def __exit__(self, *exc):
        self.page.remove_listener("request", self._handler)


def open_route_tab(page):
    goto_view(page, "Search")
    wait_h1(page, "Search")
    tab = page.locator(".tab:has-text('Route')")
    if "tab--active" not in (tab.get_attribute("class") or ""):
        tab.click()
    page.wait_for_selector(".sr-modes .mode", timeout=8000)


def set_mode(page, mode: str):
    page.locator(f".sr-modes .mode--{mode}").click()
    page.wait_for_timeout(200)


def summary_text(page):
    return page.locator(".r2-gobar .summary").inner_text()


def ensure_result_rows(page):
    """Flow-block resilience (v1.5): when the day's award space thins,
    C2–C4 skip and leave no rendered rows for later cases. Per the freeze
    rule — self-sufficient cases, real endpoints — make rows through a
    live CASH search instead of skipping the mode-agnostic cases too."""
    if page.locator(SR_ROW).count():
        return
    open_route_tab(page)
    set_mode(page, "cash")
    pick_airport(page, 0, "SFO", "SFO")
    pick_airport(page, 1, "FRA", "FRA")
    pick_date(page, DATE_MAIN)
    click_search(page, "/api/cash/search")
    page.wait_for_selector(SR_ROW, timeout=240000)
    page.wait_for_timeout(400)


def click_search(page, wait_url: str, timeout=240000):
    with page.expect_response(
            lambda r: wait_url in r.url and r.request.method == "POST",
            timeout=timeout) as resp:
        page.locator(".r2-gobtn").click()
    page.wait_for_timeout(600)   # allSettled render
    return resp.value


def test_C11_airport_lookup_regressions(mpage, shared):
    """★C11 · SFO→San Francisco TOP (not Milan); FRA→Frankfurt TOP; 'San
    Francisco'→SFO + QBA metro chip; click-to-resolve; distances from home."""
    page = mpage
    open_route_tab(page)
    frm = page.locator(".r2-qrow--sr .ac-wrap").nth(0)
    box = frm.locator(".input--route")

    def suggestions_for(q):
        box.click()
        box.fill("")
        box.press_sequentially(q, delay=40)
        frm.locator(".ac-drop .ac-item").first.wait_for(state="visible",
                                                        timeout=8000)
        items = frm.locator(".ac-drop .ac-item")
        return [(items.nth(i).locator(".ac-iata, .chip-region").first.inner_text(),
                 items.nth(i).locator(".ac-name").inner_text())
                for i in range(min(items.count(), 6))]

    got = suggestions_for("SFO")
    assert got[0][0] == "SFO", f"typing SFO must top with SFO, got {got}"
    assert "San Francisco" in got[0][1], f"SFO row name wrong: {got[0]}"
    assert not any("Milan" in name for _, name in got[:3]), \
        f"Milan regression is back: {got}"

    got = suggestions_for("FRA")
    assert got[0][0] == "FRA", f"typing FRA must top with FRA, got {got}"
    assert "Frankfurt" in got[0][1], f"FRA row name wrong: {got[0]}"
    assert not any("Paris" in n or "San Francisco" in n for _, n in got[:1]), got

    got = suggestions_for("San Francisco")
    codes = [c for c, _ in got]
    assert "SFO" in codes, f"'San Francisco' must offer SFO: {got}"
    assert "QBA" in codes, f"'San Francisco' should offer the QBA metro chip: {got}"

    # distances (when shown) anchor on home SFO, not a wrong city
    suggestions_for("FRA")
    dist = frm.locator(".ac-drop .ac-item .ac-dist").first
    if dist.count():
        title = dist.get_attribute("title") or ""
        assert title in ("", "from SFO"), f"distance anchored on {title!r}"

    # the mandated gesture: CLICK the suggestion, never tab
    suggestions_for("San Francisco")
    frm.locator(".ac-drop .ac-item:has(.ac-iata:text-is('SFO'))").first.click()
    log_gesture("typed 'San Francisco' → CLICKED SFO suggestion (no tab)")
    assert box.input_value().startswith("SFO"), \
        f"click-resolve failed: field={box.input_value()!r}"


def test_C1_mode_selector(mpage):
    """C1 · Award/Cash/Both selector in section ② re-colors + re-labels the
    hint line; the go bar summary tracks the mode."""
    page = mpage
    open_route_tab(page)
    modes = page.locator(".sr-modes .mode")
    labels = modes.all_inner_texts()
    assert sorted(labels) == ["Award", "Both", "Cash"], labels
    seen = {}
    for mode, hint_bit in [("cash", "all cash on this route"),
                           ("both", "split anchor"),
                           ("award", "all award space")]:
        set_mode(page, mode)
        active = page.locator(".sr-modes .mode--active")
        assert f"mode--{mode}" in (active.get_attribute("class") or "")
        hint = page.locator(".mode-hint").inner_text()
        assert hint_bit in hint, f"{mode} hint: {hint}"
        seen[mode] = page.evaluate(
            "() => getComputedStyle(document.querySelector('.sr-modes .mode--active')).borderColor")
    assert len(set(seen.values())) >= 2, f"modes don't re-color: {seen}"


def test_C2_award_mode_leads(mpage, shared):
    """★C2 · award search: award anchor leads, summary promises award calls
    only, fire count matches, unified rows render with award cells."""
    page = mpage
    open_route_tab(page)
    set_mode(page, "award")
    pick_airport(page, 0, "SFO", "SFO")
    pick_airport(page, 1, "FRA", "FRA")
    pick_date(page, DATE_MAIN)
    page.wait_for_selector(".r2-gobar .summary:has-text('award call')",
                           timeout=8000)
    spend = summary_text(page)
    assert "1 award call" in spend, spend
    assert "cash shown is cached reference" in spend, spend

    with Net(page) as net:
        resp = click_search(page, "/api/awards/search")
    data = resp.json()
    shared["award_search_response"] = {
        "searched_sources": data.get("searched_sources"),
        "rows": len(data.get("rows") or []),
        "network_calls": data.get("network_calls")}
    assert net.award == 1 and net.cash == 0, \
        f"award mode fired cash={net.cash} award={net.award}"

    page.wait_for_selector(".anchor--award", timeout=30000)
    rows = data.get("rows") or []
    if not rows:
        # v1.6 suite honesty: only a COMPLETED search's emptiness may be
        # attributed to the provider. A skip/partial names itself instead.
        status = data.get("status")
        if status and status != "searched":
            pytest.skip("could not exercise the award-row render: the award"
                        f" search did not complete (status={status},"
                        f" {data.get('status_reason')}) — NOT attributable"
                        " to the provider")
        armed = seatsaero_backoff_armed()
        if armed:
            pytest.skip("could not exercise the award-row render: "
                        f"{armed} — NOT attributable to the provider")
        # The provider legitimately thins (freeze QA §3: space present one
        # run, gone the next). The call-count and anchor assertions above
        # ran; the row RENDER cannot be exercised against zero space.
        pytest.skip("could not exercise the award-row render: live search"
                    f" returned no space for SFO→FRA {DATE_MAIN}"
                    " (provider thinned)")
    # ONE table system: flight rows (itineraries) and/or route-level rows
    n_flight = page.locator(SR_ROW).count()
    n_route = page.locator(SR_RL_ROW).count()
    assert n_flight + n_route >= 1, "no rows rendered in the unified table"
    # the count line reports what filters see
    cnt = page.locator("[data-testid='sr-count']").inner_text()
    assert re.search(r"\d+ of \d+ flights", cnt), cnt
    # footer carries the route best-cash reference or the freshness stamp
    foot = page.locator(".r2-zone .r2-foot").first.inner_text()
    assert "prices as seen" in foot, foot


def test_D1_save_search_lands_in_watching(mpage, shared):
    """D1 · Save search → toast says Watching; item appears in Watching
    (no separate saved-searches list)."""
    page = mpage
    with page.expect_response(
            lambda r: r.url.endswith("/api/watches")
            and r.request.method == "POST", timeout=15000) as resp:
        page.locator("button:has-text('Save search')").click()
    watch = resp.value.json()
    shared["d1_watch_id"] = watch["id"]
    toast = page.locator(".toast")
    toast.wait_for(state="visible", timeout=5000)
    assert "Watching" in toast.inner_text(), toast.inner_text()
    goto_view(page, "Watching")
    wait_h1(page, "Watching")
    page.wait_for_selector(".wlist .witem", timeout=15000)
    items = page.locator(".wlist").inner_text()
    assert "SFO → FRA" in items, f"saved search not in Watching: {items[:400]}"
    labels = page.locator("#nav .nav-item .nav-label").all_inner_texts()
    assert not any("Saved" in l for l in labels), "no separate saved-searches list"


def test_C6_query_result_separation(mpage):
    """★C6 (2.0) · only query params live before the search; EVERY result
    filter lives in the results zone; '+ more filters' opens the long tail."""
    page = mpage
    open_route_tab(page)
    # pre-search sections carry NO result filters
    assert page.locator(".r2-sect .r2-chip").count() == 0, \
        "filter chips leaked into the pre-search sections"
    assert page.locator(".r2-sect input[type='range']").count() == 0, \
        "sliders leaked into the pre-search sections"
    assert page.locator(".r2-sect .sr-adv").count() == 0
    # the query-level filters are Programs and (2.1 D3) Basic economy,
    # both tagged QUERY, in section ②
    qf = page.locator(".sr-qf:has-text('Programs')")
    assert qf.count() == 1 and "query" in qf.inner_text().lower()
    basic = page.locator(".sr-qf:has-text('Basic economy')")
    assert basic.count() == 1 and "query" in basic.inner_text().lower(), \
        "exclude_basic must live in section ② as a query setting (2.1 D3)"
    # result controls live inside the results zone only — and the moved
    # basic-economy control must NOT reappear there as a chip
    assert page.locator(".r2-zone .r2-controls").count() == 1, \
        "results-zone controls missing (did the search from C2 vanish?)"
    assert page.locator(".r2-controls .r2-chip").count() >= 6
    assert page.locator(".r2-controls .r2-chip:has-text('Basic')").count() == 0, \
        "the basic-economy chip leaked back into the result filters"
    # the long tail is one click away
    more = page.locator(".sr-more")
    if (page.locator(".sr-adv.open").count()) == 0:
        more.click()
        page.wait_for_timeout(150)
    adv = page.locator(".sr-adv.open")
    assert adv.count() == 1, "+ more filters did not expand"
    text = adv.inner_text().upper()
    for label in ["Max fees / taxes", "Max points", "Max cash price",
                  "Max duration", "Max layover", "Min award seats",
                  "Operating airline", "Aircraft", "Depart time",
                  "Arrive time"]:
        assert label.upper() in text, f"long-tail filter {label!r} missing"
    more.click()   # collapse again


def test_C3_cash_mode_full_universe(mpage, shared):
    """★C3 · cash mode: every cash flight incl. award-less ones; cash
    anchor leads; summary + fired calls = cash only."""
    skip_if_serp_exhausted("the live cash-mode search universe")
    if (shared.get("award_search_response") or {}).get("rows") == 0:
        pytest.skip("could not exercise the stale-mode re-search flow: C2's"
                    " award search rendered no results to go stale"
                    " (provider thinned)")
    page = mpage
    open_route_tab(page)
    set_mode(page, "cash")
    # results were searched in award mode → stale-mode re-run prompted
    stale = page.locator(".notice:has-text('run the search again')")
    assert stale.count() >= 1, "mode switch must prompt a re-search, not fake data"
    page.wait_for_selector(".r2-gobar .summary:has-text('cash call')",
                           timeout=8000)
    spend = summary_text(page)
    assert "1 cash call" in spend and "no award search" in spend, spend

    with Net(page) as net:
        resp = click_search(page, "/api/cash/search")
    data = resp.json()
    shared["cash_search"] = {"rows": len(data.get("rows") or []),
                             "rows_written": data.get("rows_written")}
    assert net.cash == 1 and net.award == 0, \
        f"cash mode fired cash={net.cash} award={net.award}"
    rows = data.get("rows") or []
    assert rows, "SerpApi returned no cash rows for SFO→FRA"

    page.wait_for_selector(".anchor--cash", timeout=30000)
    assert page.locator(".anchor--award").count() == 0, \
        "award anchor must not lead in cash mode"
    # every returned cash flight renders as a unified row
    assert page.locator(SR_ROW).count() >= len(rows), \
        f"{page.locator(SR_ROW).count()} rows rendered vs {len(rows)} returned"
    # an award-less flight appears (the full-universe proof): its award
    # cell is an observed empty ('no award space') or a flight-level —
    awardless = page.locator(
        f"{SR_ROW}:has-text('no award space'), "
        f"{SR_ROW}:has-text('route-level only')")
    assert awardless.count() >= 1, \
        "no award-less cash flight rendered — universe looks filtered"


def test_C4_both_mode_split_anchor(mpage, shared):
    """★C4 · both mode: split anchor, BOTH cards clickable into the detail
    slide-out; summary = cash + award."""
    skip_if_serp_exhausted("the cash half of the both-mode split anchor")
    if (shared.get("award_search_response") or {}).get("rows") == 0:
        pytest.skip("could not exercise the split anchor: no award space on"
                    f" SFO→FRA {DATE_MAIN} this run (provider thinned)")
    page = mpage
    set_mode(page, "both")
    spend = summary_text(page)
    assert "cash call" in spend and "award call" in spend, spend
    with Net(page) as net:
        page.locator(".r2-gobtn").click()
        page.wait_for_selector(".anchor-split", timeout=240000)
    page.wait_for_timeout(800)
    assert net.cash == 1 and net.award == 1, \
        f"both mode fired cash={net.cash} award={net.award}"

    split = page.locator(".anchor-split")
    assert split.locator(".anchor--cash").count() == 1
    assert split.locator(".anchor--award").count() == 1
    # both anchor cards open the detail slide-out
    split.locator(".anchor--cash").click()
    page.wait_for_selector(".drawer .saved-detail", timeout=8000)
    close_drawer(page)
    split.locator(".anchor--award").click()
    page.wait_for_selector(".drawer .saved-detail", timeout=8000)
    close_drawer(page)


def test_C7_result_filters_free_and_instant(mpage):
    """★C7 (2.0) · result filters fire ZERO API calls, apply instantly,
    and the count line tracks them."""
    page = mpage
    ensure_result_rows(page)
    before = page.locator(SR_ROW).count()
    assert before > 0
    cnt_before = page.locator("[data-testid='sr-count']").inner_text()
    with Net(page) as net:
        page.locator(".r2-chip:text-is('Nonstop')").click()
        page.wait_for_timeout(300)
        frows = page.locator(SR_ROW)
        after = frows.count()
        for i in range(after):
            assert "nonstop" in frows.nth(i).inner_text(), \
                f"row {i} not nonstop after filter"
        assert after <= before
        cnt_after = page.locator("[data-testid='sr-count']").inner_text()
        assert cnt_after != cnt_before or after == before, \
            "count line did not update"
        page.locator(".r2-chip:text-is('Nonstop')").click()
        page.wait_for_timeout(300)
    assert net.cash == 0 and net.award == 0, \
        f"result filters fired API calls: cash={net.cash} award={net.award}"
    restored = page.locator(SR_ROW).count()
    assert restored == before, "clearing the filter must restore the set"


def test_C5_award_tiebreak_visible(mpage, db, shared):
    """★C5 · equal-miles pair: the LOWER-fee award wins the anchor with a
    badge; the higher-fee one shows the '$X more fees' reason."""
    page = mpage
    conn = db()
    seed_award_row(conn, source="testalpha", miles=10000, taxes=20.0)
    seed_award_row(conn, source="testbeta", miles=10000, taxes=94.0)
    conn.close()

    open_route_tab(page)
    set_mode(page, "award")
    pick_date(page, DATE_SEED)
    resp = click_search(page, "/api/awards/search")
    rows = resp.json().get("rows") or []
    shared["seed_route_rows"] = len(rows)
    page.wait_for_selector(".anchor--award", timeout=30000)

    anchor = page.locator(".anchor--award")
    text = anchor.inner_text()
    assert "10k" in text, f"seeded 10k pair should anchor: {text}"
    assert "TESTALPHA" in text, \
        f"REGRESSION: winner is not the lower-fee award: {text}"
    assert "$20" in text and "$94" not in text.split("wins")[0], text
    assert re.search(r"wins .*miles tie .* lowest fees", text), \
        f"tiebreak badge missing: {text}"
    # seeded summaries have no itineraries → they render as ROUTE-LEVEL
    # rows in the same table system, loser reason visible
    loser = page.locator(f"{SR_RL_ROW}:has-text('TESTBETA')")
    assert loser.count() == 1, "loser row missing from route-level award"
    assert "$74 more fees" in loser.inner_text(), \
        f"loser lacks the fee-delta reason: {loser.inner_text()}"


def test_C10_detail_slide_out(mpage, shared):
    """C10 · row → slide-out: award detail, cabin-matched cpp, transfer
    partners, price history, on-time, seat link, Wallet verdict."""
    skip_if_serp_exhausted("the both-mode search whose rows feed the drawer")
    if (shared.get("award_search_response") or {}).get("rows") == 0:
        pytest.skip("could not exercise the award-detail drawer: no award"
                    f" space on SFO→FRA {DATE_MAIN} this run"
                    " (provider thinned)")
    page = mpage
    # back on the REAL route (cash history + banked fares exist there)
    open_route_tab(page)
    set_mode(page, "both")
    pick_date(page, DATE_MAIN)
    page.locator(".r2-gobtn").click()
    page.wait_for_selector(".anchor-split", timeout=240000)
    page.wait_for_timeout(600)
    # prefer a row that carries an award (richest drawer); data-dependent
    award_rows = page.locator(f"{SR_ROW}:has-text('k +$')")
    (award_rows.first if award_rows.count() else page.locator(SR_ROW).first).click()
    page.wait_for_selector(".drawer .saved-detail", timeout=8000)
    page.wait_for_timeout(1200)   # async partners / history / seat link
    drawer = page.locator(".drawer")
    text = drawer.inner_text()
    upper = text.upper()   # eyebrows render text-transformed
    problems = []
    if ("AWARD ·" not in upper and "NO AWARD SPACE" not in upper
            and "NO SPACE OBSERVED" not in upper):
        # distinguish a broken drawer from an honestly-degraded provider:
        # in backoff the award axis is legitimately "not searched"
        backoff = api("/api/enrichment/quota").get("backoff_until")
        if backoff:
            close_drawer(page)   # leave no scrim behind for the next case
            pytest.skip(f"provider in backoff until {backoff} — award axis "
                        "honestly absent; drawer richness needs award data")
        problems.append("award detail section missing")
    cpp_row = drawer.locator(".kv-row:has(.k:text-is('cpp vs cash'))")
    if cpp_row.count() and not ("cabin-matched" in cpp_row.inner_text()
                                or "no same-cabin cash" in cpp_row.inner_text()):
        problems.append(f"cpp not cabin-scoped: {cpp_row.inner_text()}")
    if "On-time" not in text:
        problems.append("on-time flag missing")
    if "CASH" not in upper:
        problems.append("cash section missing")
    if not ("Price history" in text or "stored observation" in text):
        problems.append("price history missing (2 cash searches were banked)")
    if "seat map" not in text and "Aircraft" in text:
        problems.append("aircraft present but no seat-map link")
    shared["c10_drawer_text"] = text[:1500]
    close_drawer(page)
    assert not problems, "; ".join(problems)


def test_D2_save_to_trips(mpage, shared):
    """D2 · detail slide-out → Save to Trips → dialog → live trip option
    (source: search)."""
    skip_if_serp_exhausted("the search-result rows the save flow starts"
                           " from (the C-block searches skip dry)")
    page = mpage
    close_drawer(page)   # a prior case may have skipped mid-drawer
    ensure_result_rows(page)
    page.locator(SR_ROW).first.click()
    page.wait_for_selector(".drawer .saved-detail", timeout=8000)
    page.locator(".drawer button:has-text('Save to Trips')").click()
    page.wait_for_selector(".drawer:has(.drawer-title:text-is('Save to Trips'))",
                           timeout=8000)
    # same-name trips are legal in the app; when another module already made
    # an 'E2E Search Trip', consumers address the FIRST matching card
    page.locator(".drawer input.input--wide").fill("E2E Search Trip")
    page.locator(".drawer select").nth(1).select_option("outbound")
    with page.expect_response(
            lambda r: r.url.endswith("/api/trips/options")
            and r.request.method == "POST", timeout=15000) as resp:
        page.locator(".drawer button:has-text('Save option')").click()
    result = resp.value.json()
    shared["d2_trip_id"] = result["trip"]["id"]
    toast = page.locator(".toast")
    toast.wait_for(state="visible", timeout=5000)
    assert "Saved to Trips" in toast.inner_text()
    trips = api("/api/trips")
    trip = next(t for t in trips["trips"] if t["id"] == result["trip"]["id"])
    assert trip["status"] == "unconfirmed", "must land as a planning trip"
    opts = trip.get("options") or []
    assert opts and opts[0].get("source") == "search", \
        f"option source: {opts and opts[0].get('source')}"


def test_C8_upgrades_tab(mpage):
    """C8 · United-only PZ/PN inventory: stat strip, inline filters, tagged
    table."""
    page = mpage
    close_drawer(page)
    open_route_tab(page)
    page.locator(".tab:has-text('Upgrades')").click()
    page.wait_for_selector(".stat-strip .mini", timeout=15000)
    strip = page.locator(".stat-strip").inner_text().upper()
    for label in ("PZ OPEN", "RN OPEN", "PN OPEN", "IN OPEN", "FLIGHT-DATES"):
        assert label in strip, f"stat strip missing {label}"
    toolbar = page.locator(".toolbar").inner_text().upper()
    for label in ("ORIGIN", "DEST", "FLIGHT", "FROM DATE", "TO DATE", "CLASS",
                  "MIN SEATS"):
        assert label in toolbar
    page.wait_for_selector("table.data tbody tr", timeout=15000)
    rows = page.locator("table.data tbody tr")
    n = min(rows.count(), 10)
    assert n > 0, "no inventory rows"
    for i in range(n):
        flight = rows.nth(i).locator(".apt").inner_text()
        assert flight.startswith("UA"), f"non-United row {flight} in upgrades"
    # filter to open PZ space via the inline controls → tagged chips render
    page.locator(".toolbar select").first.select_option("PZ")
    page.wait_for_selector("table.data tbody tr", timeout=15000)
    page.wait_for_timeout(400)
    assert page.locator("table.data .chip").count() >= 1, \
        "PZ-filtered inventory shows no tagged fare chips"


def test_C9_expert_mode(mpage):
    """C9 · View Raw Inventory opens raw upgrade/award/cash tables."""
    page = mpage
    open_route_tab(page)
    page.locator("button:has-text('View Raw Inventory')").click()
    wait_h1(page, "Raw Inventory")
    assert page.locator(".expert-band:has-text('Expert mode')").count() == 1
    for tab, header in [("Upgrade (UA)", "flight"), ("Award", "program"),
                        ("Cash", "orig")]:
        page.locator(f".tabs .tab:has-text('{tab}')").click()
        # wait for THIS tab's table — a bare table.data matches the
        # previous tab's still-mounted table and races the swap
        page.wait_for_selector(f"table.data thead:has-text('{header}')",
                               timeout=20000)
        head = page.locator("table.data thead").inner_text().lower()
        assert header in head, f"{tab} table header: {head}"
    page.locator("button:has-text('back to Search')").click()
    wait_h1(page, "Search")


def test_C15_cpp_basis_marker(mpage):
    """v1.3 FQ-06: a cpp derived from the ROUTE-BEST fare renders dimmed
    with a † and a tooltip naming the basis; own-flight cpp renders
    unmarked. Labeling only — the value maths is pinned unchanged by
    test_I3_cabin_matched_baseline (own basis, exact arithmetic) and the
    D2★ baseline selection code is untouched."""
    skip_if_serp_exhausted("route-best cpp labeling — cpp needs live"
                           " cash-fed fares")
    page = mpage
    # the C-block leaves DATE_MAIN both-mode results on mpage; re-fire if a
    # prior case navigated away (order independence)
    if not page.locator("[data-testid='sr-rows'] .sr-row").count():
        open_route_tab(page)
        set_mode(page, "both")
        pick_date(page, DATE_MAIN)
        page.locator(".r2-gobtn").click()
        page.wait_for_selector(".anchor-split", timeout=240000)
        page.wait_for_timeout(600)
    marked = page.locator(".sr-row .cpp-rb")
    unmarked = page.locator(
        "[data-testid='sr-rows'] .sr-row .sr-cell .c-pos, "
        "[data-testid='sr-rows'] .sr-row .sr-cell .c-warn")
    if not marked.count():
        pytest.skip("no route-best-derived cpp row in today's data — the "
                    "marker needs an award row without an own-flight fare")
    text = marked.first.inner_text()
    assert text.endswith("†"), f"route-best cpp lacks the † marker: {text!r}"
    assert "route best" in (marked.first.get_attribute("title") or ""), \
        "marker tooltip must name the basis"
    # dimmed = the shared dim token, still ≥ 4.5:1 (freeze contrast table)
    color = marked.first.evaluate("el => getComputedStyle(el).color")
    assert color not in ("", None)
    if unmarked.count():
        assert not unmarked.first.inner_text().endswith("†"), \
            "own-flight cpp must render unmarked"


def test_T4_award_skip_never_renders_no_award_space(page):
    """★ v1.6 T4 · Search under an ARMED quota backoff: the award side
    announces the skip (banner) and no market-fact string renders. The
    pre-armed row makes the REAL backoff code refuse the call — zero
    provider calls, deterministic forever (never reliant on live quota)."""
    import sqlite3 as _sq
    from datetime import datetime, timedelta, timezone
    from tests.qa.conftest import DB_COPY
    conn = _sq.connect(DB_COPY)
    prior = conn.execute(
        "SELECT remaining, observed_at, backoff_until FROM"
        " seatsaero_quota_state WHERE singleton=1").fetchone()
    until = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    conn.execute(
        "INSERT INTO seatsaero_quota_state (singleton,remaining,observed_at,"
        "backoff_until) VALUES (1,35,?,?) ON CONFLICT(singleton) DO UPDATE"
        " SET remaining=35, observed_at=excluded.observed_at,"
        " backoff_until=excluded.backoff_until",
        (datetime.now(timezone.utc).isoformat(), until))
    conn.commit()
    try:
        # endpoint half: the response types the skip
        data = api("/api/awards/search", {
            "origin": "GVA", "destination": "YUL", "date": DATE_MAIN,
            "cabins": "business"})
        assert data.get("status") == "skipped", data.get("status")
        assert data.get("network_calls", 0) == 0

        # UI half: award-mode search renders the banner, never the lie
        open_route_tab(page)
        set_mode(page, "award")
        pick_airport(page, 0, "GVA", "GVA")
        pick_airport(page, 1, "YUL", "YUL")
        pick_date(page, DATE_MAIN)
        click_search(page, "/api/awards/search", timeout=30000)
        page.wait_for_timeout(600)
        zone = page.locator(".r2-zone")
        zone.wait_for(timeout=15000)
        body = zone.inner_text()
        assert "Award side not checked" in body, \
            f"skip banner missing: {body[:300]}"
        assert "no award space" not in body, \
            "an armed backoff rendered as a market fact (v1.6 defect 1)"
    finally:
        if prior:
            conn.execute(
                "UPDATE seatsaero_quota_state SET remaining=?, observed_at=?,"
                " backoff_until=? WHERE singleton=1", tuple(prior))
        else:
            conn.execute("DELETE FROM seatsaero_quota_state WHERE singleton=1")
        conn.commit()
        conn.close()
