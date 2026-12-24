"""Layer 1 · enrichment contracts (L1-E)."""
from __future__ import annotations

import json

from tests.qa.conftest import api


def test_L1E1_surcharge_states(server):
    """Reputation carries a level + a sample count; unknown programs get an
    honest no-data state, never a fabricated number."""
    known = api("/api/enrichment/surcharge/aeroplan")
    assert known["state"] in ("computed", "no_data")
    if known["state"] == "computed":
        assert known["level"] in ("low", "medium", "high")
        assert known["sample"] > 0
    unknown = api("/api/enrichment/surcharge/nosuchprogram")
    assert unknown["state"] == "no_data" and unknown["level"] is None


def test_L1E2_transfer_paths_shape(server):
    """★ I12: transfer paths carry the partner graph; no can-you-book
    editorial verdict field."""
    paths = api("/api/wallet/transfer-paths?target_program=aeroplan&amount=60000")
    assert "paths" in paths and isinstance(paths["paths"], list)
    body = json.dumps(paths).lower()
    for banned in ("can_book", "bookable", "you hold", "you can book"):
        assert banned not in body, f"verdict-ish field {banned!r} in transfer-paths"


def test_L1E3_bonus_flag_separate_from_cpp(server):
    """★ I7: the transfer bonus is a flag with provenance; the display
    default keeps cpp raw."""
    bonuses = api("/api/enrichment/bonuses")["bonuses"]
    assert all({"from", "to", "bonus_pct"} <= set(b) for b in bonuses)
    display = api("/api/display")
    assert display["cpp_shows_bonus"] is False, \
        "raw cpp must be the default; adjusted cpp is opt-in and labelled"


def test_L1E4_seatmap_link(server):
    """aeroLOPA resolves sub-fleet where known. v1.4: the generic `ua-77w`
    this used to emit had NEVER resolved (aeroLOPA slugs are per-carrier);
    UA's real 777-300ER page is ua-77x, from the carrier override table."""
    known = api("/api/seatmap-url?flight=UA58&aircraft=777-300ER")
    assert known["url"] == "https://www.aerolopa.com/ua-77x", \
        "a known aircraft must deep-link its (verified) sub-fleet page"


def test_L1E4b_seatmap_unknown_carrier_no_dead_link(server):
    """★ v1.4 item 3: a carrier absent from aeroLOPA gets NO link — the
    constructed /x9 path 404s there, and a dead link is I16's inert-control
    class. Honest absence, never a URL known to 404."""
    unknown = api("/api/seatmap-url?flight=X91234&aircraft=777-300ER")
    assert unknown["url"] is None
    # A covered carrier with an unmatched type still gets its (real,
    # verified-live) carrier index — absence is only for unknown carriers.
    fallback = api("/api/seatmap-url?flight=LH400&aircraft=Weirdcraft3000")
    assert fallback["url"] == "https://www.aerolopa.com/lh"


def test_L1E5_cross_check_split(server):
    """★ Genuine conflicts vs coverage gaps stay separate; agree gates on
    conflicts only (2.1 F3)."""
    body = api("/api/enrichment/bonus-cross-check")
    assert {"agree", "conflicts", "coverage"} <= set(body)
    assert body["agree"] == (len(body["conflicts"]) == 0), \
        "agree must gate on conflicts only — coverage gaps are not conflicts"
