"""Area J — Discover tab smoke coverage (added in RMX 2.1 E2: the tab had
no dedicated e2e case; the earlier 'Discover' grep hits were Today-page
deal tiles, not this tab)."""
import pytest

from tests.qa.conftest import goto_view, wait_h1, skip_if_serp_exhausted

pytestmark = pytest.mark.usefixtures("seeds")


def test_J1_discover_tab_smoke(page):
    """J1 · the Discover tab renders its form, fires one deals call, and
    lands in a real state (deal cards, an honest empty, or the dormant
    notice) — never a blank pane. Console errors are gated suite-wide."""
    skip_if_serp_exhausted("the live deals call Discover fires")
    goto_view(page, "Search")
    wait_h1(page, "Search")
    page.locator(".tab:has-text('Discover')").click()
    page.wait_for_selector("input[placeholder^='SFO']", timeout=8000)
    view_text = page.locator(".view").inner_text()
    assert "1 deals call per origin" in view_text, \
        "the cost hint (informational, never a gate) is missing"
    assert page.locator(".empty:has-text('Where from?')").count() == 1, \
        "pre-fire prompt missing"
    with page.expect_response(lambda r: "/api/discover" in r.url,
                              timeout=180000) as resp:
        page.locator("button:has-text('Discover from SFO')").click()
    assert resp.value.status == 200
    page.wait_for_timeout(800)
    cards = page.locator(".dcard").count()
    text = page.locator(".view").inner_text()
    assert cards > 0 or "No deals from" in text or "needs cash search" in text, \
        f"Discover landed in no recognisable state: {text[:200]}"
    if cards:
        # a card carries the pairing this tab exists for: price + award side
        first = page.locator(".dcard").first.inner_text()
        assert "$" in first, f"deal card has no price: {first[:120]}"
