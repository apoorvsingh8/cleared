"""Area E — the results table: fixed-field subline, times in collapsed
rows, all eight sort keys, filters, search, badges."""
import re

import pytest

from tests.qa.conftest import SOLVE, log_gesture


@pytest.fixture(autouse=True, scope="module")
def _need(solve):
    return solve


def journeys(solve):
    return solve["result"]["journeys"]


def by_id(solve):
    return {j["id"]: j for j in journeys(solve)}


def pay_type(j):
    kinds = [l["priced_as"] for l in j["legs"]]
    if all(k == "award" for k in kinds):
        return "aw"
    if all(k == "cash" for k in kinds):
        return "ca"
    return "bl"


def visible_ids(page):
    return page.eval_on_selector_all(
        ".r2-rowc", "els => els.map(e => e.dataset.jid)")


def reset_controls(page):
    if page.locator(".r2-clr").count():
        page.locator(".r2-clr").click()
        page.wait_for_timeout(150)


def test_E1_fixed_field_subline(solve):
    """★ E1: every row reads cabin · flights · carriers · aircraft in that
    order; a missing value is a dimmed — in ITS slot, no shifting."""
    page = solve["page"]
    reset_controls(page)
    rows = page.locator(".r2-rowc")
    assert rows.count() == len(journeys(solve))
    absent_slots = 0
    for i in range(rows.count()):
        sub = rows.nth(i).locator(".r2-msub")
        kids = sub.evaluate(
            "el => [...el.children].map(c => c.className)")
        # 4 slots + 3 separators, fixed
        assert len(kids) == 7, f"row {i} subline has {len(kids)} spans"
        slots = [kids[0], kids[2], kids[4], kids[6]]
        for cls in slots:
            assert cls in ("f", "na"), f"unexpected slot class {cls}"
        seps = [kids[1], kids[3], kids[5]]
        assert all(c == "na" for c in seps)
        absent_slots += sum(1 for c in slots if c == "na")
    log_gesture(f"E1 all {rows.count()} sublines fixed-field · "
                f"{absent_slots} absent slots rendered as dimmed —")


def test_E2_times_in_collapsed_rows(solve):
    """E2: depart + arrive times, dates, and the +N day marker are present
    without expanding anything."""
    page = solve["page"]
    jmap = by_id(solve)
    plus_seen = timed = 0
    for jid in visible_ids(page):
        j = jmap[jid]
        first, last = j["legs"][0], j["legs"][-1]
        if not first["dep_time_local"] or not last["arr_time_local"]:
            continue   # route-summary award rows publish no times — shown as —
        timed += 1
        row = page.locator(f".r2-rowc[data-jid='{jid}']")
        tcs = row.locator(".r2-tc")
        dep_text = tcs.nth(0).inner_text()
        arr_text = tcs.nth(1).inner_text()
        assert re.search(r"\d{2}:\d{2}", dep_text), f"no depart time: {dep_text!r}"
        assert re.search(r"\d{2}:\d{2}", arr_text), f"no arrive time: {arr_text!r}"
        assert re.search(r"[A-Z][a-z]{2} \d+", dep_text), "no depart date"
        overnight = str(first["dep_time_local"])[:10] != str(last["arr_time_local"])[:10]
        if overnight:
            assert "+" in arr_text, f"{jid} missing +N marker: {arr_text!r}"
            plus_seen += 1
    assert timed, "no journey with published times"
    assert plus_seen, "no overnight arrival in solve — +N unexercised"
    log_gesture(f"E2 times/dates in every collapsed row · {plus_seen} rows show +N")


SORT_KEYS = {
    "pocket": (lambda j, h: j["totals"]["out_of_pocket"], False),
    "value": (lambda j, h: j["totals"]["value_saved_ranked"] if j["totals"]["value_saved_ranked"] is not None else float("-inf"), True),
    "miles": (lambda j, h: j["totals"]["miles_used"], False),
    "dur": (lambda j, h: j["totals"]["elapsed_min"] if j["totals"]["elapsed_min"] is not None else float("inf"), False),
    "dep": (lambda j, h: norm_time(j["legs"][0]["dep_time_local"]), False),
    "arr": (lambda j, h: norm_time(j["legs"][-1]["arr_time_local"]), False),
    "stops": (lambda j, h: j["totals"]["total_stops"], False),
    "cpp": (lambda j, h: h(j) if h(j) is not None else float("-inf"), True),
}


def norm_time(v):
    """Cash legs say '2026-09-06 10:05', award legs '2026-09-06T10:05:00' —
    normalise before comparing orderings; missing times sort last."""
    if not v:
        return "9999-12-31T23:59"
    return str(v).replace(" ", "T")[:16]


def headline_cpp(j):
    t = j["totals"]
    if t["blended_cpp"] is not None:
        return t["blended_cpp"]
    with_cpp = [l for l in j["legs"]
                if l["priced_as"] == "award" and l["cost"].get("cpp") is not None]
    if len(with_cpp) == 1:
        return with_cpp[0]["cost"]["cpp"]
    return None


def test_E3_all_eight_sort_keys(solve):
    """E3: every sort key reorders to the computed order; column headers
    sort with an active indicator."""
    page = solve["page"]
    reset_controls(page)
    jmap = by_id(solve)
    for key, (keyfn, desc) in SORT_KEYS.items():
        page.select_option(".r2-controls select", key)
        page.wait_for_timeout(200)
        got = visible_ids(page)
        expected = sorted(got, key=lambda i: keyfn(jmap[i], headline_cpp),
                          reverse=desc)
        got_keys = [keyfn(jmap[i], headline_cpp) for i in got]
        exp_keys = [keyfn(jmap[i], headline_cpp) for i in expected]
        assert got_keys == exp_keys, f"sort '{key}': {got_keys} != {exp_keys}"
    # header click path + active indicator
    page.locator(".r2-thead .s", has_text="Depart").click()
    page.wait_for_timeout(200)
    active = page.locator(".r2-thead .s.act")
    assert active.count() == 1 and "depart" in active.inner_text().lower()
    assert "▲" in active.inner_text() or "▼" in active.inner_text()
    log_gesture("E3 verified 8/8 sort keys against recomputed orders · "
                "header click sorts with ▲ indicator")


def test_E4_filters_and_count(solve):
    """E4: Pay / Hub / Stops chip groups filter; the count line updates."""
    page = solve["page"]
    reset_controls(page)
    jmap = by_id(solve)
    total = len(jmap)

    def count_line():
        return page.locator(".r2-cnt").inner_text()

    # Pay: keep only Cash
    for label in ("Award", "Blended"):
        page.locator(".r2-chip[data-f='pay']", has_text=label).click()
    page.wait_for_timeout(200)
    vis = visible_ids(page)
    expected = [i for i, j in jmap.items() if pay_type(j) == "ca"]
    assert set(vis) == set(expected), f"pay filter wrong: {vis}"
    assert count_line().startswith(f"{len(expected)} of {total}")
    reset_controls(page)

    # Hub: arrival only
    for label in ("Departure", "Both", "Direct"):
        page.locator(".r2-chip[data-f='hub']", has_text=label).click()
    page.wait_for_timeout(200)
    vis = visible_ids(page)
    expected = [i for i, j in jmap.items() if j["shape"] == "arr"]
    assert set(vis) == set(expected), "hub filter wrong"
    reset_controls(page)

    # Stops ≤1
    page.locator(".r2-chip[data-f='stops'][data-v='1']").click()
    page.wait_for_timeout(200)
    vis = visible_ids(page)
    expected = [i for i, j in jmap.items() if j["totals"]["total_stops"] <= 1]
    assert set(vis) == set(expected), "stops filter wrong"
    reset_controls(page)
    assert count_line() == f"{total} of {total} journeys"
    log_gesture("E4 pay/hub/stops chips filter correctly · count line live")


def test_E5_free_text_search(solve):
    """E5: search matches airline, flight number, and airport."""
    page = solve["page"]
    reset_controls(page)
    jmap = by_id(solve)
    segs = [s for j in jmap.values() for l in j["legs"] for s in l["segments"]]
    carrier = next((s["marketing_carrier"] or s["operating_carrier"]
                    for s in segs if s.get("marketing_carrier") or s.get("operating_carrier")), None)
    flight = next((s["flight_number"] for s in segs if s.get("flight_number")), None)
    hub = next((j["hubs"]["arr"] or j["hubs"]["dep"] for j in jmap.values()
                if j["hubs"]["arr"] or j["hubs"]["dep"]), None)
    for query in filter(None, [carrier, flight, hub]):
        box = page.locator(".r2-search input")
        box.fill("")
        box.press_sequentially(str(query).lower()[:12], delay=15)
        page.wait_for_timeout(250)
        vis = visible_ids(page)
        assert 0 < len(vis) <= len(jmap), f"search {query!r} broke: {len(vis)}"
        log_gesture(f"E5 searched {query!r} → {len(vis)}/{len(jmap)} rows")
    page.locator(".r2-search input").fill("")
    page.wait_for_timeout(200)


def test_E6_badges_and_accents(solve):
    """E6: payment badge + left accent stripe per payment type; hub badge
    colored per category."""
    page = solve["page"]
    reset_controls(page)
    jmap = by_id(solve)
    stripe = {}
    for jid in visible_ids(page):
        j = jmap[jid]
        row = page.locator(f".r2-rowc[data-jid='{jid}']")
        t = pay_type(j)
        assert f"t-{t}" in (row.get_attribute("class") or "")
        assert row.locator(f".r2-tb.{t}").count() == 1
        hub_kind = {"direct": "dir", "dep": "dep", "arr": "arr", "both": "both"}[j["shape"]]
        assert row.locator(f".r2-hb.{hub_kind}").count() == 1
        stripe[t] = row.evaluate("el => getComputedStyle(el).borderLeftColor")
    assert len(set(stripe.values())) == len(stripe), \
        f"accent stripes not distinct per type: {stripe}"
    log_gesture(f"E6 badges + accents verified · stripes {stripe}")
