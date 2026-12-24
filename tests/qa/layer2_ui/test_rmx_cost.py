"""Area D — cost correctness (the v1.0.1 regression block), on the shared
solve's JSON and painted rows."""
import json
from pathlib import Path

import pytest

from tests.qa.conftest import ROOT, SOLVE, close_drawer, log_gesture


@pytest.fixture(autouse=True, scope="module")
def _need(solve):
    return solve


def journeys(solve):
    return solve["result"]["journeys"]


def pay_type(j):
    kinds = [l["priced_as"] for l in j["legs"]]
    if all(k == "award" for k in kinds):
        return "aw"
    if all(k == "cash" for k in kinds):
        return "ca"
    return "bl"


def test_D1_payment_type_hero(solve):
    """★ D1: all-award rows show miles+fees; blended miles+cash+fees;
    all-cash dollars only — asserted on the painted rows."""
    page = solve["page"]
    seen = set()
    for j in journeys(solve):
        t = pay_type(j)
        row = page.locator(f".r2-rowc[data-jid='{j['id']}']")
        if not row.count():
            continue
        py = row.locator(".r2-py")
        miles_el = py.locator(".m")
        cash_el = py.locator(".c")
        if t == "ca":
            assert miles_el.count() == 0, f"{j['id']} all-cash row shows miles"
            assert "only" in (cash_el.get_attribute("class") or "")
            assert j["totals"]["miles_used"] == 0
        else:
            assert miles_el.count() == 1, f"{j['id']} {t} row missing miles"
            assert "mi" in miles_el.inner_text()
            assert cash_el.inner_text().startswith("+")
        seen.add(t)
    assert seen, "no journey rows painted at all"
    log_gesture(f"D1 hero verified per payment type across rows: {sorted(seen)}")
    if not ("ca" in seen and ("bl" in seen or "aw" in seen)):
        # every painted row's hero was verified; the day's space simply
        # produced too few payment types to show all heroes side by side
        pytest.skip(f"only {sorted(seen)} journeys priced today — remaining "
                    "hero variants covered by unit tests + rmx report checks")


def test_D2_all_cash_no_cpp(solve):
    """★ D2: all-cash journey — cpp column '—', no redemption block in the
    drawer, the string 'cpp' only in the explanatory note."""
    page = solve["page"]
    cash = next((j for j in journeys(solve) if pay_type(j) == "ca"), None)
    if cash is None:
        pytest.skip("no all-cash journey in the live solve — D2 covered by "
                    "unit test test_all_cash_journey_has_no_miles + browser check")
    row = page.locator(f".r2-rowc[data-jid='{cash['id']}']")
    assert row.locator(".r2-cp").inner_text().strip() == "—"
    row.click()
    page.wait_for_selector(".drawer--wide", timeout=5000)
    log_gesture("D2 clicked the all-cash row → drawer")
    body = page.locator(".drawer").inner_text()
    assert "nothing redeemed, so no cpp" in body
    assert body.count("cpp") == 1, f"'cpp' appears {body.count('cpp')}× on all-cash"
    assert page.locator(".drawer .rhr").count() == 0, "redemption hero rendered"
    close_drawer(page)


def test_D3_cabin_matched_baseline_or_dropped(solve):
    """★ D3: wherever a baseline shows, its cabin equals the journey's
    long-haul cabin; mismatches drop baseline AND derived numbers."""
    with_baseline = without = 0
    for j in journeys(solve):
        t = j["totals"]
        lh = next(l for l in j["legs"] if l["role"] == "long_haul")
        if t["all_cash_baseline"] is not None:
            assert t["baseline_cabin"] == lh["cabin"], \
                f"{j['id']} baseline {t['baseline_cabin']} vs journey {lh['cabin']}"
            with_baseline += 1
        else:
            assert t["value_saved"] is None and t["blended_cpp"] is None, \
                f"{j['id']} derived numbers without a baseline"
            without += 1
    log_gesture(f"D3 baseline cabin-matched on {with_baseline} journeys · "
                f"dropped cleanly on {without}")


def test_D4_fx_converted_for_ranking(solve):
    """★ D4: any non-USD award fees are converted at the provider edge;
    totals and ranking ride the USD value."""
    rates = json.loads((ROOT / "config" / "fx_rates.json").read_text())["rates"]
    converted = 0
    for j in journeys(solve):
        for leg in j["legs"]:
            cost = leg["cost"]
            cur = cost.get("taxes_currency")
            if leg["priced_as"] != "award" or not cur or cur == "USD":
                continue
            assert cost["fx_converted"] is True, f"{cur} fees not converted"
            rate = rates.get(cur)
            assert rate, f"no rate on file for {cur} yet fx_converted"
            assert abs(cost["taxes_dollars"] - cost["taxes_native"] * rate) < 0.01
            converted += 1
    ranked = [j["totals"]["out_of_pocket"] for j in journeys(solve)]
    assert ranked == sorted(ranked), "server ranking not on USD out-of-pocket"
    if not converted:
        pytest.skip("no non-USD award fees on this date — FX edge covered by "
                    "unit tests (test_v11 fx suite); ranking-on-USD asserted above")
    log_gesture(f"D4 {converted} non-USD fee legs verified against fx_rates.json")


def test_D5_dollars_vs_cents(solve):
    """★ D5: totals are self-consistent dollars (cash+fees=pocket) and no
    award fee shows a ×100 cents artifact."""
    for j in journeys(solve):
        t = j["totals"]
        assert abs((t["cash_dollars"] + t["fees_dollars"]) - t["out_of_pocket"]) < 0.02
        for leg in j["legs"]:
            if leg["priced_as"] == "award" and leg["cost"]["taxes_dollars"] is not None:
                assert leg["cost"]["taxes_dollars"] < 2000, \
                    f"{j['id']} fees ${leg['cost']['taxes_dollars']} smells like cents"
    log_gesture(f"D5 totals arithmetic verified on {len(journeys(solve))} journeys "
                "(exact 2200¢→$22.00 proven in unit tests)")


def test_D6_three_data_states_distinct(solve):
    """D6: — (absent) / real value / n/a (not published) are visually
    distinct: the subline's absent slots and the drawer's n/a rows use
    different styles than real values."""
    page = solve["page"]
    assert page.locator(".r2-msub .na").count() > 0, \
        "no absent slot rendered — cannot verify the — state"
    na_color = page.eval_on_selector(
        ".r2-msub .na", "el => getComputedStyle(el).color")
    val_color = page.eval_on_selector(
        ".r2-msub .f", "el => getComputedStyle(el).color")
    assert na_color != val_color, "absent slot indistinguishable from values"
    # n/a state: open an award journey drawer → on-time row says n/a
    award = next((j for j in journeys(solve)
                  if any(l["priced_as"] == "award" for l in j["legs"])), None)
    if award is None:
        pytest.skip("no award-priced journey today — the n/a drawer state is "
                    "covered by the search drawer cases")
    page.locator(f".r2-rowc[data-jid='{award['id']}']").click()
    page.wait_for_selector(".drawer--wide", timeout=5000)
    seg = page.locator(".drawer .r2-seg .segs").first
    seg.click()
    detail = page.locator(".drawer .r2-seg.open .segd").first.inner_text()
    assert "n/a" in detail or "ok" in detail
    close_drawer(page)
