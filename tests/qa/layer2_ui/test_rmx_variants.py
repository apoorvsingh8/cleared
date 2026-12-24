"""Stop-budget + category-toggle variants (B1/B2/B3/B5, A3). These re-fire
the solve on the session page AFTER every block that reads the original
result — the provider caches absorb the repeats (≈0 network calls)."""
import pytest

from tests.qa.conftest import close_drawer, hub_chips, log_gesture


@pytest.fixture(autouse=True, scope="module")
def _need(solve):
    """This module perturbs the shared solve page (re-solves at 0/1/2
    stops). Restore the ORIGINAL 2-stop solve afterwards so any module
    reading the solved rows later sees the state `solve` promises —
    the same self-cleanup contract F7 follows (cache-served, ≈0 calls)."""
    yield solve
    page = solve["page"]
    try:
        set_stops(page, 2)
        resolve(page)
    except Exception:
        pass


def set_stops(page, target):
    """Drive the stepper by clicking − / + (the user's gesture)."""
    for _ in range(8):
        value = int(page.evaluate("() => state.rmx2.maxStops"))
        if value == target:
            return
        label = "fewer" if value > target else "more"
        page.locator(f".r2-tune .stepper button[aria-label='{label}']").click()
        page.wait_for_timeout(150)
    raise AssertionError(f"stepper never reached {target}")


def resolve(page):
    page.locator(".r2-gobtn").click()
    page.wait_for_selector(".r2-rowc, .r2-zone .empty, .r2-zone .notice",
                           timeout=240000)
    return page.evaluate("() => state.rmx2.result")


def test_B5_hint_text_updates(solve):
    """B5: the permitted-shape sentence updates at 0 / 1 / 2+."""
    page = solve["page"]
    close_drawer(page)
    expects = {
        0: "nonstop only",
        1: "1 departure hub or 1 arrival hub — not both",
        2: "or either alone with an internal stop",
    }
    seen = {}
    for stops, needle in expects.items():
        set_stops(page, stops)
        text = page.locator(".r2-shape").inner_text()
        assert needle in text, f"stops={stops}: {text!r}"
        seen[stops] = text
    log_gesture(f"B5 stepper-driven hints verified at 0/1/2: {list(seen.values())}")


def test_B3_zero_stops_direct_only(solve):
    """B3: at 0 stops only direct journeys assemble and the UI says hubs
    are unusable."""
    page = solve["page"]
    set_stops(page, 0)
    assert "no hubs can be used" in page.locator(".r2-shape").inner_text()
    result = resolve(page)
    shapes = {j["shape"] for j in result["journeys"]}
    assert shapes <= {"direct"}, f"non-direct shapes at 0 stops: {shapes}"
    assert result["shapes_permitted"] == ["direct"]
    log_gesture(f"B3 stops=0 solve → {len(result['journeys'])} direct-only journeys")


def test_B1_one_stop_never_both_ends(solve):
    """★ B1: at 1 stop only single-hub journeys assemble — departure OR
    arrival, never both-ends; the shape gate governs the SEARCH."""
    page = solve["page"]
    set_stops(page, 1)
    result = resolve(page)
    shapes = {j["shape"] for j in result["journeys"]}
    assert "both" not in shapes, f"both-ends leaked at 1 stop: {shapes}"
    assert "both" not in result["shapes_permitted"]
    assert result["both_ends"]["considered"] == 0, \
        "both-ends pairs were searched despite the 1-stop budget"
    for j in result["journeys"]:
        assert j["totals"]["total_stops"] <= 1
    log_gesture(f"B1 stops=1 → shapes {sorted(shapes)} · 0 pairs searched")
    # The gate assertions above always hold; whether a single-hub journey
    # actually PRICES at 1 stop depends on live space that day. Charter
    # §4.2: a documented can't-produce beats a fake green (or a fake red).
    if not (shapes & {"dep", "arr"}):
        pytest.skip(f"no single-hub journey priced at 1 stop today "
                    f"(shapes={sorted(shapes)}); gate assertions all held")


def test_B2_two_stops_unlocks_both_ends(solve):
    """★ B2: at ≥2 stops both-ends journeys are back in scope: ALL viable
    pairs are searched and any assembled both-ends journey appears. Whether
    one SURVIVES junction timing is the day's schedule; if none did, the
    pair search + exclusion reporting must still prove the scope opened."""
    page = solve["page"]
    set_stops(page, 2)
    result = resolve(page)
    assert "both" in result["shapes_permitted"]
    assert result["both_ends"]["considered"] > 0
    shapes = {j["shape"] for j in result["journeys"]}
    appeared_at = 2
    if "both" not in shapes:
        set_stops(page, 3)
        result = resolve(page)
        shapes = {j["shape"] for j in result["journeys"]}
        appeared_at = 3
        assert "both" in result["shapes_permitted"]
    notes = [n["note"] for n in result["hub_notes"]][:4]
    set_stops(page, 2)
    resolve(page)   # restore the canonical stops-2 result for later reads
    if "both" not in shapes:
        pytest.skip(
            "no both-ends journey survived junction timing at stops 2-3 on "
            f"this date (pairs considered: {result['both_ends']['considered']}, "
            f"notes: {notes}) — both-ends ASSEMBLY proven in "
            "tests/test_routemaxx2 unit suite")
    log_gesture(f"B2 both-ends journey appeared at stops={appeared_at} · "
                f"shapes {sorted(shapes)}")


def test_A3_category_toggle_narrows_search(solve):
    """A3: arrival hubs off → panel dims, solve fires departure-side only,
    results carry no arrival or both-ends journeys."""
    page = solve["page"]
    page.locator(".r2-tgl").nth(1).click()
    page.wait_for_timeout(200)
    assert "r2-off" in (page.locator(".r2-hcat.arr").get_attribute("class") or "")
    result = resolve(page)
    shapes = {j["shape"] for j in result["journeys"]}
    assert not (shapes & {"arr", "both"}), f"arrival shapes with category off: {shapes}"
    assert set(result["shapes_permitted"]) <= {"direct", "dep"}
    assert result["both_ends"]["considered"] == 0
    page.locator(".r2-tgl").nth(1).click()   # restore
    page.wait_for_timeout(200)
    log_gesture(f"A3 arr-off solve → shapes {sorted(shapes)} · panel dimmed")
