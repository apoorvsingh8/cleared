"""Area G — accessibility & polish. G1 records COMPUTED ratios (QA §4.5);
G4 (console errors) runs last in test_z_console."""
import json

import pytest

from tests.qa.conftest import (
    CONTRAST_RATIO_JS, RESULTS_DIR, close_drawer, goto_rmx, log_gesture,
    pick_airport_rmx, _new_page)

CONTRAST_TARGETS = [
    # (label, selector, minimum)
    ("dep category title", ".r2-hcat.dep .hch .t", 4.5),
    ("arr category title", ".r2-hcat.arr .hch .t", 4.5),
    ("dep hub chip IATA", ".r2-hcat.dep .r2-hub:not(.add)", 4.5),
    ("arr hub chip IATA", ".r2-hcat.arr .r2-hub:not(.add)", 4.5),
    ("hub chip flight-time sub", ".r2-hcat.dep .r2-hub:not(.add) .t", 4.5),
    ("shape hint dep term", ".r2-shape b", 4.5),
    ("shape hint arr term", ".r2-shape i", 4.5),
    ("hub badge departure", ".r2-hb.dep", 4.5),
    ("hub badge arrival", ".r2-hb.arr", 4.5),
    ("hub badge both", ".r2-hb.both", 4.5),
    ("hub badge direct", ".r2-hb.dir", 4.5),
    ("pay badge award", ".r2-tb.aw", 4.5),
    ("pay badge blended", ".r2-tb.bl", 4.5),
    ("pay badge cash", ".r2-tb.ca", 4.5),
    ("subline values", ".r2-msub .f", 4.5),
    ("subline absent slot", ".r2-msub .na", 4.5),
    ("row time sub-date", ".r2-tc .d", 4.5),
    ("results foot note", ".r2-foot", 4.5),
    ("filter chip off", ".r2-chip:not(.on)", 4.5),
    ("filter chip dep on", ".r2-chip.on.dep", 4.5),
    ("filter chip arr on", ".r2-chip.on.arr", 4.5),
    ("go bar summary", ".r2-gobar .summary", 4.5),
    ("section header title", ".r2-sh .t", 4.5),
]


@pytest.fixture(autouse=True, scope="module")
def _need(solve):
    return solve


def test_G1_contrast_computed_ratios(solve):
    """★ G1: computed contrast ≥4.5:1 for every checked pairing, including
    the two new hub colors and their tints. Ratios recorded to
    results/contrast.json for the report."""
    page = solve["page"]
    close_drawer(page)
    ratios = {}
    failures = []
    for label, selector, minimum in CONTRAST_TARGETS:
        if not page.locator(selector).count():
            ratios[label] = None
            continue
        ratio = page.eval_on_selector(selector, CONTRAST_RATIO_JS)
        ratios[label] = ratio
        if ratio < minimum:
            failures.append(f"{label}: {ratio} < {minimum} ({selector})")
    # drawer-side pairings
    jid = solve["result"]["journeys"][0]["id"]
    page.locator(f".r2-rowc[data-jid='{jid}']").click()
    page.wait_for_selector(".drawer--wide", timeout=5000)
    for label, selector, minimum in [
            ("drawer hub label", ".r2-ovh .kd", 4.5),
            ("drawer layover time", ".r2-ovh .ly", 4.5),
            ("drawer conn body", ".r2-conn .cbody", 4.5),
            ("drawer conn tag", ".r2-conn .tg", 4.5),
            ("drawer section title", ".r2-dsec .dst", 4.5),
            ("drawer snapshot line", ".r2-fresh", 4.5)]:
        if not page.locator(selector).count():
            ratios[label] = None
            continue
        ratio = page.eval_on_selector(selector, CONTRAST_RATIO_JS)
        ratios[label] = ratio
        if ratio < minimum:
            failures.append(f"{label}: {ratio} < {minimum}")
    close_drawer(page)
    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / "contrast.json").write_text(json.dumps(ratios, indent=1))
    assert not failures, "contrast failures:\n" + "\n".join(failures)
    checked = [k for k, v in ratios.items() if v is not None]
    log_gesture(f"G1 {len(checked)} pairings computed, all ≥4.5 · "
                f"min={min(v for v in ratios.values() if v)}")


def test_G2_focus_rings_visible(solve):
    """G2: keyboard focus is visible on the new interactive elements."""
    page = solve["page"]
    close_drawer(page)
    chip = page.locator(".r2-chip").first
    chip.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")     # arrive by keyboard → :focus-visible
    outline = page.evaluate(
        """() => { const el = document.activeElement;
             const cs = getComputedStyle(el);
             return {cls: el.className, width: cs.outlineWidth, style: cs.outlineStyle}; }""")
    assert outline["style"] != "none" and outline["width"] not in ("0px", ""), \
        f"no visible focus ring on {outline}"
    log_gesture(f"G2 keyboard focus ring on .{outline['cls']}: "
                f"{outline['width']} {outline['style']}")


def test_G3_reduced_motion(server, playwright_browser):
    """G3: prefers-reduced-motion strips the drawer/hover transitions and
    the app's motionAllowed() gate goes false."""
    context, page = _new_page(playwright_browser, reduced_motion="reduce")
    try:
        assert page.evaluate("() => matchMedia('(prefers-reduced-motion: reduce)').matches")
        assert page.evaluate("() => motionAllowed()") is False
        goto_rmx(page)
        dur = page.eval_on_selector(
            ".r2-gobtn", "el => getComputedStyle(el).transitionDuration")
        # the app's reduce rule collapses transitions to ≈0 (0s or 1e-05s)
        assert all(float(v.strip().rstrip("s") or 0) <= 0.01
                   for v in dur.split(",")), dur
    finally:
        context.close()


def test_G5_date_picker_gesture(page):
    """G5: the date field opens a calendar; month nav works; clicking a
    day selects + reformats; outside click closes. Not a raw browser
    date input."""
    goto_rmx(page)
    btn = page.locator(".r2-dpbtn")
    assert btn.count() == 1
    assert page.locator(".r2-qrow input[type='date']").count() == 0, \
        "raw browser date input found"
    btn.click()
    page.wait_for_selector(".r2-dp.open", timeout=3000)
    month_before = page.locator(".r2-dphd .mo").inner_text()
    page.locator(".r2-dphd button").nth(1).click()   # next month
    month_after = page.locator(".r2-dphd .mo").inner_text()
    assert month_after != month_before
    day = page.locator(".r2-dpg .d:not(.mute)", has_text="15").first
    day.click()
    page.wait_for_selector(".r2-dp.open", state="detached", timeout=100) \
        if False else page.wait_for_timeout(200)
    assert page.locator(".r2-dp.open").count() == 0, "picker did not close on select"
    label = btn.inner_text()
    assert "15" in label, f"button did not reformat: {label!r}"
    iso = page.evaluate("() => state.rmx2.date")
    assert iso.endswith("-15")
    btn.click()
    page.wait_for_selector(".r2-dp.open", timeout=3000)
    page.locator("h1").first.click()   # outside click
    page.wait_for_timeout(200)
    assert page.locator(".r2-dp.open").count() == 0, "outside click did not close"
    log_gesture(f"G5 picker: {month_before}→{month_after}, picked day 15 → {label!r}")


def test_G6_field_alignment(page):
    """G6: section ① labels, 38px controls, and sub-lines align across the
    row at multiple widths."""
    goto_rmx(page)
    for width in (1200, 1440, 1680):
        page.set_viewport_size({"width": width, "height": 940})
        page.wait_for_timeout(150)
        boxes = page.eval_on_selector_all(
            ".r2-qrow .r2-fld .ctl, .r2-qrow .r2-swap",
            "els => els.map(e => { const r = e.getBoundingClientRect();"
            " return {top: Math.round(r.top), h: Math.round(r.height)}; })")
        tops = {b["top"] for b in boxes}
        heights = {b["h"] for b in boxes}
        assert len(tops) == 1, f"@{width}px control tops diverge: {boxes}"
        assert heights == {38}, f"@{width}px control heights: {heights}"
    log_gesture("G6 controls share one 38px baseline at 1200/1440/1680")
