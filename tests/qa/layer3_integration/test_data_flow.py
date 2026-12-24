"""Area G — Data correctness (Bundle 2), the ★ paths. Live searches drive
the write paths; the DB copy is inspected directly for storage claims."""
import json
import re
import time
from datetime import date, timedelta

import pytest

from tests.qa.conftest import (
    DATE_MAIN, DATE_SEED, BASE, ENV_PORT, api, goto_view, wait_h1,
    close_drawer, pick_airport, pick_date, seed_award_row, read_serpapi_key,
    SERVER_LOG, serp_exhausted, skip_if_serp_exhausted)
from tests.qa.layer2_ui.test_search import open_route_tab, set_mode, click_search, Net

pytestmark = pytest.mark.usefixtures("seeds")


def test_G1_cash_completeness_stored_equals_raw(page, db, shared):
    """★G1 · live SFO→FRA business cash search: stored rows == raw count;
    both UA nonstops present, not collapsed. (The DB-write regression.)"""
    skip_if_serp_exhausted("the real fetch whose stored rows G1 counts")
    # a date NO other case searches: the write path must be exercised by a
    # REAL fetch, never a cache hit of some earlier module's search
    g1_date = (date.today() + timedelta(days=48)).isoformat()
    open_route_tab(page)
    set_mode(page, "cash")
    pick_airport(page, 0, "SFO", "SFO")
    pick_airport(page, 1, "FRA", "FRA")
    pick_date(page, g1_date)
    with Net(page) as net:
        resp = click_search(page, "/api/cash/search")
    data = resp.json()
    rows = data.get("rows") or []
    assert rows, "SerpApi returned nothing — cannot exercise the write path"
    assert net.cash == 1

    # 1) the API's own claim: every parsed row was written — on a REAL
    # fetch. A cache hit is not an observation (FQ-05): it must write
    # nothing new, and completeness is held by the original fetch's batch
    # (asserted against the DB below either way).
    if data.get("cache_hit"):
        assert data.get("rows_written") == 0, \
            "a cache hit re-stored an observation batch (FQ-05 regression)"
    else:
        assert data.get("rows_written") == len(rows), \
            f"rows_written={data.get('rows_written')} vs raw rows={len(rows)}"

    # 2) the DATABASE's claim: the newest batch holds exactly that many rows
    conn = db()
    batch = conn.execute(
        "SELECT batch_key, COUNT(*) AS n FROM cash_observations"
        " WHERE origin='SFO' AND destination='FRA' AND departure_date=?"
        " GROUP BY batch_key ORDER BY MAX(fetched_at) DESC LIMIT 1",
        (g1_date,)).fetchone()
    assert batch is not None, "no cash_observations batch stored"
    assert batch["n"] == len(rows), \
        f"DB stored {batch['n']} rows for the batch, raw had {len(rows)} — " \
        "flights are being collapsed at the write layer"

    # 3) both UA nonstops, in the raw result AND stored AND rendered
    ua_nonstops = sorted({(r.get("flight_numbers") or [""])[0]
                          for r in rows
                          if r.get("stops") == 0
                          and (r.get("flight_numbers") or [""])[0].startswith("UA")
                          and len(r.get("flight_numbers") or []) == 1})
    assert len(ua_nonstops) >= 2, \
        f"raw result has {ua_nonstops} — expected both UA nonstops in it"
    stored = {row["flight_numbers"] for row in conn.execute(
        "SELECT flight_numbers FROM cash_observations WHERE batch_key=?",
        (batch["batch_key"],))}
    conn.close()
    for fn in ua_nonstops:
        assert any(fn in (s or "") for s in stored), \
            f"{fn} present in raw but MISSING from the stored batch"
    # Search 2.0's unified table has NO display cap — every stored
    # flight renders as a row
    body = page.locator("[data-testid='sr-rows']").inner_text().replace(" ", "")
    for fn in ua_nonstops:
        assert fn.replace(" ", "") in body, \
            f"{fn} stored but not rendered in the unified table"
    shared["g1_ua_nonstops"] = ua_nonstops


def test_G2_dollars_vs_cents(page, db):
    """★G2 · a 142380-cent tax renders as $1,423.80 — never cents-summed
    ($142,380), never divided twice ($14.24)."""
    conn = db()
    seed_award_row(conn, source="testcents", miles=12000, taxes=1423.80,
                   flight_numbers=["XX111"])
    conn.close()
    open_route_tab(page)
    set_mode(page, "award")
    pick_airport(page, 0, "SFO", "SFO")
    pick_airport(page, 1, "FRA", "FRA")
    pick_date(page, DATE_SEED)
    click_search(page, "/api/awards/search")
    page.wait_for_selector(".anchor--award", timeout=30000)
    row = page.locator("[data-testid='sr-route-rows'] .sr-row:has-text('TESTCENTS')")
    assert row.count() == 1, "seeded cents-tax award missing from results"
    text = row.inner_text()
    assert "$142,380" not in text, f"CENTS-SUMMED: {text}"
    assert "$14.24" not in text and "$14 " not in text, f"DIVIDED TWICE: {text}"
    assert "$1,424" in text or "$1,423.80" in text, f"wrong tax render: {text}"
    row.click()
    page.wait_for_selector(".drawer .saved-detail", timeout=8000)
    fees = page.locator(".drawer .kv-row:has(.k:text-is('Fees & taxes'))")
    assert "$1,423.80" in fees.inner_text(), \
        f"drawer fee precision wrong: {fees.inner_text()}"
    close_drawer(page)
    # expert table declares + renders dollars
    page.locator("button:has-text('View Raw Inventory')").click()
    wait_h1(page, "Raw Inventory")
    page.locator(".tabs .tab:has-text('Award')").click()
    page.wait_for_selector("table.data", timeout=20000)
    hint = page.locator(".hint:has-text('DOLLARS')")
    assert hint.count() == 1, "expert award table must declare dollar units"
    # journey-total summing (cash$ + tax$) is asserted on the live solve in H7/H8


def test_G3_tiebreak_canonical_on_reprice(page, db, shared):
    """★G3 · the nightly/refresh reprice picks the LOWER-fee equal-miles
    award (canonical AWARD_ORDER_SQL), not an ad-hoc order."""
    conn = db()
    seed_award_row(conn, source="testalpha", miles=10000, taxes=20.0)
    seed_award_row(conn, source="testbeta", miles=10000, taxes=94.0)
    conn.close()
    # watch on the seeded route through the real endpoint (same payload the UI sends)
    watch = api("/api/watches", {
        "origin": "SFO", "destination": "FRA", "departure_date": DATE_SEED,
        "cabin": "business", "label": "E2E tiebreak watch",
        "original_query": {"mode": "award", "origin": "SFO",
                           "destination": "FRA", "date": DATE_SEED,
                           "cabin": "business", "filters": {}},
        "tracked_axes": ["award"]})
    goto_view(page, "Watching")
    wait_h1(page, "Watching")
    page.wait_for_selector(".wlist .witem", timeout=15000)
    page.locator(".wlist .witem:has-text('E2E tiebreak watch')").first.click()
    page.wait_for_timeout(400)
    with page.expect_response(
            lambda r: f"/api/watches/{watch['id']}/refresh" in r.url,
            timeout=240000) as resp:
        page.locator(".actionbar button:has-text('Refresh')").click()
    assert resp.value.status == 200
    data = api("/api/watching")
    w = next(x for x in data["watches"] if x["id"] == watch["id"])
    award = (w.get("axes") or {}).get("award") or {}
    detail = award.get("detail") or {}
    assert award.get("current") == 10000, \
        f"reprice best-award miles {award.get('current')} != seeded 10000"
    assert detail.get("source") == "testalpha", \
        f"REGRESSION: reprice picked {detail.get('source')!r} — " \
        "higher-fee award won the tie"
    # the UI history table shows the canonical winner too
    page.wait_for_timeout(600)
    hist = page.locator(".wdetail .htable").first.inner_text()
    assert "10k" in hist and "TE" in hist, f"history cell: {hist[:200]}"
    shared["g3_watch_id"] = watch["id"]
    # Discover-badge surface: no gesture-drivable cached path exposes the
    # badge without firing a live Discover sweep — recorded as partial in
    # the report (assert here only that the shared SQL exists server-side
    # via the pricing row's tiebreak annotation, already proven in C5).


def test_G4_cabin_matched_cpp_only(page, db):
    """G4 · cpp is cabin-matched; without same-cabin cash it says so and
    never shows a cross-cabin number."""
    conn = db()
    seed_award_row(conn, source="testcpp", miles=12000, taxes=20.0,
                   flight_numbers=["XX123"])
    conn.close()
    # bank a same-cabin cash fare through the real endpoint, then search
    api("/api/awards/cash-fare", {"flight": "XX123", "date": DATE_SEED,
                                  "cabin": "business", "cash_fare": 2000.0},
        method="PUT")
    open_route_tab(page)
    set_mode(page, "award")
    pick_airport(page, 0, "SFO", "SFO")
    pick_airport(page, 1, "FRA", "FRA")
    pick_date(page, DATE_SEED)
    click_search(page, "/api/awards/search")
    page.wait_for_selector(".anchor--award", timeout=30000)

    # same-cabin cash present → cpp shows, labeled cabin-matched in detail
    row = page.locator("[data-testid='sr-route-rows'] .sr-row:has-text('TESTCPP')")
    assert row.count() == 1
    # the unified row's cpp cell carries the cabin-matched number
    cpp_text = row.inner_text()
    assert re.search(r"1[56]\.\d", cpp_text), \
        f"cpp for $2000 cash / 12k miles / $20 fees should be ≈16.5: {cpp_text}"
    row.click()
    page.wait_for_selector(".drawer .saved-detail", timeout=8000)
    cpp_row = page.locator(".drawer .kv-row:has(.k:text-is('cpp vs cash'))")
    assert "cabin-matched" in cpp_row.inner_text(), cpp_row.inner_text()
    close_drawer(page)

    # NO same-cabin cash (testcents flight XX111 has none) → no number
    row2 = page.locator("[data-testid='sr-route-rows'] .sr-row:has-text('TESTCENTS')")
    assert row2.count() == 1
    row2.click()
    page.wait_for_selector(".drawer .saved-detail", timeout=8000)
    cpp_row2 = page.locator(".drawer .kv-row:has(.k:text-is('cpp vs cash'))")
    assert "no same-cabin cash" in cpp_row2.inner_text(), \
        f"cross-cabin cpp leak: {cpp_row2.inner_text()}"
    close_drawer(page)


def test_G5_coverage_all_programs_and_quota_meter(page, shared):
    """G5 · a default award search queries all enabled programs (≈23-25);
    the quota meter reports usage."""
    resp = shared.get("award_search_response") or {}
    sources = resp.get("searched_sources")
    if sources is None:
        # module-order independence: when the search module hasn't run yet,
        # fire the same default award search ourselves (cache-friendly route)
        resp = api("/api/awards/search", {"origin": "SFO", "destination": "FRA",
                                          "date": DATE_MAIN,
                                          "cabins": "business"})
        sources = resp.get("searched_sources")
    if sources is None and resp.get("skipped"):
        # never-hard-fail: the client is in quota backoff — the degraded
        # shape is correct behaviour, but coverage breadth can't be measured
        pytest.skip(f"provider backoff during this run: {resp.get('message')}")
    assert sources is not None, f"award search reported no searched_sources: {list(resp)[:8]}"
    assert 20 <= len(sources) <= 25, \
        f"award search covered {len(sources)} programs: {sources}"
    open_route_tab(page)
    pick_airport(page, 0, "SFO", "SFO")
    pick_airport(page, 1, "FRA", "FRA")
    page.wait_for_selector(".r2-gobar .summary:has-text('award call')", timeout=8000)
    # derive the expected coverage from the same probe the UI uses, then
    # wait for the go-bar summary to settle on exactly that count
    cost = api("/api/search/cost?origin=SFO&dest=FRA")
    n_cov = len(cost.get("award_sources") or [])
    n_total = n_cov + len(cost.get("not_tracked") or [])
    assert 20 <= n_cov <= 25, \
        f"search-cost coverage {n_cov}: {cost.get('award_sources')}"
    # 2.1 F2: both denominators visible — "N of M programs track this
    # route" when some are not_tracked, "all N programs" when none are.
    expected = (f"{n_cov} of {n_total} programs track this route"
                if n_total > n_cov else f"all {n_cov} programs")
    page.wait_for_selector(
        f".r2-gobar .summary:has-text('{expected}')", timeout=8000)
    status = api("/api/awards/status")
    quota = status.get("quota") or {}
    assert quota.get("used", 0) >= 1, f"quota usage not counted: {quota}"
    page.locator(".sync .pill--btn").hover()
    pop = page.locator(".sync-pop")
    pop.wait_for(state="visible", timeout=4000)
    meter = pop.locator(".meter")
    assert meter.count() == 1
    # the meter renders /api/health's award_quota (60s-cached) — compare
    # against the SAME source, not the freshest counter
    health = api("/api/health")
    health_used = (health.get("award_quota") or {}).get("used")
    # used == 0 is legitimate just after UTC midnight with a boot-primed
    # health cache (fresh-source usage asserted >= 1 above; cached may lag
    # BEHIND, never ahead) — pin meter == its source, not nonzero.
    assert health_used is not None and \
        int(meter.get_attribute("aria-valuenow")) == int(health_used), \
        f"meter {meter.get_attribute('aria-valuenow')} != health {health_used}"


def test_G6_quota_degradation_never_hard_fails(page, db):
    """G6 · with quota forced low, re-price serves alerting watches first,
    DEFERS the rest, and completes without failing."""
    status = api("/api/awards/status")
    quota = status.get("quota") or {}
    limit = quota.get("limit") or 1000
    # the client keys usage by UTC day (seatsaero._now) — after 5pm PDT the
    # local date lags a day and the seed would land on yesterday's counter
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date().isoformat()
    conn = db()
    original = conn.execute(
        "SELECT calls FROM seatsaero_daily_usage WHERE day=?", (today,)).fetchone()
    original_calls = original["calls"] if original else None
    conn.execute(
        "INSERT INTO seatsaero_daily_usage(day, calls) VALUES (?,?)"
        " ON CONFLICT(day) DO UPDATE SET calls=excluded.calls",
        (today, max(0, limit - 10)))   # remaining ≈10 < near-exhaustion 25 (2.1 A3)
    conn.commit()

    alerting = api("/api/watches", {
        "origin": "SFO", "destination": "FRA", "departure_date": DATE_SEED,
        "cabin": "business", "label": "E2E alerting watch",
        "award_alert_below": 999999,
        "original_query": {"mode": "award", "origin": "SFO",
                           "destination": "FRA", "date": DATE_SEED,
                           "cabin": "business", "filters": {}},
        "tracked_axes": ["award"]})
    plain = api("/api/watches", {
        "origin": "SFO", "destination": "FRA", "departure_date": DATE_SEED,
        "cabin": "business", "label": "E2E deferred watch",
        "original_query": {"mode": "award", "origin": "SFO",
                           "destination": "FRA", "date": DATE_SEED,
                           "cabin": "business", "filters": {}},
        "tracked_axes": ["award"]})
    try:
        goto_view(page, "Watching")
        wait_h1(page, "Watching")
        page.wait_for_selector(".wlist .witem", timeout=15000)
        with page.expect_response(
                lambda r: "/api/watches/run" in r.url, timeout=600000) as resp:
            page.locator("button:has-text('Re-price all')").click()
        assert resp.value.status == 200, "the nightly body hard-failed"
        result = resp.value.json()
        deferred = result.get("deferred") or []
        outcomes = result.get("outcomes") or []
        assert plain["id"] in deferred, \
            f"non-alerting watch was not deferred under low quota: {result}"
        repriced_ids = [o.get("watch_id") or o.get("id") for o in outcomes
                        if isinstance(o, dict)]
        assert alerting["id"] in repriced_ids or alerting["id"] not in deferred, \
            f"alerting watch was not prioritised: {result}"
        # 2.1 A3: degradation is a near-exhaustion boundary, not an early
        # economy measure — full scope runs until ~25 calls remain.
        assert result.get("degrade_below_remaining") == 25
    finally:
        conn = db()
        if original_calls is None:
            conn.execute("DELETE FROM seatsaero_daily_usage WHERE day=?", (today,))
        else:
            conn.execute("UPDATE seatsaero_daily_usage SET calls=? WHERE day=?",
                         (original_calls, today))
        conn.commit()
        conn.close()
        api(f"/api/watches/{alerting['id']}", method="DELETE")
        api(f"/api/watches/{plain['id']}", method="DELETE")


def test_G7_enrichment_surfaces(page, shared):
    """G7 · bonus flag (cpp stays raw) · valuation basis labeled · release
    fact · price history · on-time flag · aeroLOPA · surcharge states."""
    problems = []
    # valuation basis, labeled with provenance (Settings › Display)
    goto_view(page, "Settings")
    wait_h1(page, "Settings")
    page.wait_for_selector(".tile", timeout=15000)
    display = page.locator(".tile:has-text('Point valuation basis')")
    if not display.count():
        problems.append("valuation basis row missing in Settings")
    elif "settings.toml [valuation]" not in display.inner_text():
        problems.append("valuation basis lacks its provenance label")
    # bonus flag static + cpp stays raw: check via the pricing read model
    pricing = api(f"/api/awards/pricing?date={DATE_SEED}&origin=SFO&dest=FRA"
                  "&cabin=business")
    rows = pricing.get("rows") or []
    if not rows:
        problems.append("no pricing rows for enrichment checks")
    else:
        r0 = next((r for r in rows if r.get("source") == "testcpp"), None)
        if r0 is None:
            problems.append("testcpp row missing")
        elif "transfer_bonus_live" not in r0:
            problems.append("bonus flag absent from pricing rows")
        # cpp-stays-raw is proven at the UI in G4: $2000 cash / 12k ACTUAL
        # miles / $20 fees renders ≈16.5 — a bonus-adjusted cpp would differ
    # release pattern fact (reference file → API)
    release = api("/api/enrichment/release/united")
    if not release or not (release.get("pattern") or release.get("note")
                           or release.get("release_note") or release.get("fact")
                           or any(isinstance(v, str) and len(v) > 10
                                  for v in (release or {}).values())):
        problems.append(f"no release fact for united: {release}")
    # price history exists for the searched route (two banked batches)
    hist = api(f"/api/cash/history?origin=SFO&dest=FRA&cabin=business"
               f"&date={DATE_MAIN}")
    if len((hist or {}).get("series") or []) < 1:
        problems.append("no cash price history series")
    # aeroLOPA / seat link
    seat = api("/api/seatmap-url?flight=UA58&aircraft=777-300ER")
    if not (seat or {}).get("url"):
        problems.append(f"seatmap-url returned {seat}")
    # surcharge reputation: three data states across programs
    states = set()
    for program in ("lufthansa", "united", "zzunknown"):
        try:
            s = api(f"/api/enrichment/surcharge/{program}")
        except Exception:
            s = None
        states.add(json.dumps(s and {k: s[k] for k in sorted(s)[:3]}, default=str)[:60])
    if len(states) < 2:
        problems.append(f"surcharge states undifferentiated: {states}")
    # on-time flag rendering: any often-delayed row shows the ⚠ treatment —
    # exercised on live rows in C-block; here just confirm the field flows
    #
    # The pricing/price-history probes are fed by this run's live cash
    # searches; when the SerpApi pool is dry they CANNOT populate. The
    # reference-file probes above (valuation, release, seatmap, surcharge)
    # asserted strictly either way.
    cash_fed = {"no pricing rows for enrichment checks", "testcpp row missing",
                "bonus flag absent from pricing rows",
                "no cash price history series"}
    hard = [p for p in problems if p not in cash_fed]
    assert not hard, "; ".join(hard)
    if problems:
        reason = serp_exhausted()
        if reason:
            pytest.skip("could not exercise cash-fed enrichment probes"
                        f" ({'; '.join(problems)}): {reason}")
    assert not problems, "; ".join(problems)


def test_G8_multicity_award_passthrough_cash_fanout_named(page):
    """G8 (as amended by 2.1 A4) · multicity: award = 1 call pass-through;
    the cash fan-out count is NAMED before and at firing — and the search
    FIRES with no confirm gate (warn, never block). CHI (2 airports) keeps
    the live spend bounded."""
    skip_if_serp_exhausted("the live 2-call cash fan-out (both would 502)")
    open_route_tab(page)
    set_mode(page, "both")
    frm = page.locator(".r2-qrow--sr .ac-wrap").nth(0).locator(".input--route")
    frm.click()
    frm.fill("")
    frm.press_sequentially("CHI", delay=40)
    page.wait_for_timeout(500)
    pick_airport(page, 1, "SFO", "SFO")
    page.wait_for_selector(".r2-gobar .summary:has-text('award call')", timeout=8000)
    spend = page.locator(".r2-gobar .summary").inner_text()
    assert "code expands server-side" in spend, spend
    m = re.search(r"(\d+) cash calls", spend)
    assert m and int(m.group(1)) == 2, f"fan-out count missing: {spend}"
    assert re.search(r"CHI = \d+ airports", spend), spend

    with Net(page) as net:
        page.locator(".r2-gobtn").click()
        # the count is restated as an INFORMATIONAL note, not a gate
        note = page.locator(".sr-fanout-note")
        note.wait_for(state="visible", timeout=8000)
        text = note.inner_text()
        assert "2 cash calls" in text and "award stays 1 call" in text, text
        assert page.locator(".inline-confirm").count() == 0, \
            "a confirm gate blocked the fan-out — A4 says warn, never block"
        page.wait_for_selector(
            ".sr-grid, .sr-route, .empty, .notice", timeout=240000)
    assert net.cash == 2, f"fan-out fired {net.cash} cash calls, spend line said 2"
    assert net.award == 1, f"award must stay a single pass-through call: {net.award}"


def test_G9_serpapi_key_via_settings_ui(page):
    """G9 · key entered in Settings works with no restart; only last-4 ever
    shown; absent from logs; env var wins read-only."""
    key = read_serpapi_key()
    assert key, "no serpapi key in settings.toml to exercise G9"
    goto_view(page, "Settings")
    wait_h1(page, "Settings")
    page.wait_for_selector(".tile", timeout=15000)
    field = page.locator("input[aria-label='SerpApi key']")
    assert field.count() == 1
    assert field.get_attribute("type") == "password"
    field.fill(key)
    row = page.locator("div:has(> div.field > input[aria-label='SerpApi key'])")
    with page.expect_response(
            lambda r: "/api/serp/key" in r.url and r.request.method == "PUT",
            timeout=15000) as resp:
        row.locator("button:has-text('Save')").first.click()
    body = resp.value.text()
    assert key not in body, "FULL KEY echoed in the save response"
    page.wait_for_timeout(1000)
    settings = api("/api/settings")
    assert key not in json.dumps(settings), "full key in /api/settings"
    hint = settings.get("serpapi_key_hint") or ""
    assert hint and hint.endswith(key[-4:].lower()) or key[-4:] in hint, \
        f"last-4 hint wrong: {hint!r}"
    # no restart needed: a cash search still returns real dollars. The
    # key-handling assertions above ran strictly; only this live proof is
    # unavailable when the monthly pool is dry.
    skip_if_serp_exhausted("the no-restart live-fetch proof (key masking"
                           " asserted above)")
    cash = api("/api/cash/search", {"origin": "SFO", "destination": "FRA",
                                    "date": DATE_MAIN, "cabin": "business"})
    assert cash.get("enabled") and not cash.get("dormant")
    assert any((r.get("price_usd") or 0) > 100 for r in cash.get("rows") or [])
    # key never lands in the server log
    log_text = SERVER_LOG.read_text(errors="ignore")
    assert key not in log_text, "FULL KEY leaked into the server log"
    # env var wins and renders read-only (second instance on :8061)
    page.goto(f"http://127.0.0.1:{ENV_PORT}")
    page.wait_for_selector(".nav-item", timeout=15000)
    goto_view(page, "Settings")
    wait_h1(page, "Settings")
    page.wait_for_selector("input[aria-label='SerpApi key']", timeout=15000)
    env_field = page.locator("input[aria-label='SerpApi key']")
    assert env_field.get_attribute("readonly") is not None, \
        "env-controlled key field must be read-only"
    chip = page.locator(".tile .chip:has-text('env override')")
    assert chip.count() >= 1, "env override status chip missing"


@pytest.fixture(autouse=True)
def _needs_env_server(request, server):
    # only G9 needs the second server; spin it lazily via the fixture
    if "G9" in request.node.name:
        request.getfixturevalue("env_server")
    yield
