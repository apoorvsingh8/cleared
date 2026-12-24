"""Areas B (stop budget) + C (solver) on the ONE shared live solve.
The solve fixture drove everything as gestures on the session page;
stop-budget variants (B1/B2/B3, A3) live in test_h_variants because they
re-solve on top of the caches this solve creates."""
import pytest

from tests.qa.conftest import SOLVE, log_gesture


@pytest.fixture(autouse=True, scope="module")
def _need(solve):
    return solve


def journeys(solve):
    return (solve["result"] or {}).get("journeys") or []


def test_B4_stops_compound_and_cap_reported(solve):
    """★ B4: total stops = every leg's internal stops + every hub
    junction; over-cap exclusions carry a reported count."""
    r = solve["result"]
    assert r.get("error") is None
    assert "excluded_over_cap" in r, "exclusion count missing"
    for j in journeys(solve):
        legs = j["legs"]
        expected = sum(l["leg_stops"] for l in legs) + len(j["connections"])
        assert j["totals"]["total_stops"] == expected, \
            f"{j['id']} stops {j['totals']['total_stops']} != {expected}"
        assert j["totals"]["total_stops"] <= r["max_total_stops"]
    log_gesture(f"B4 recomputed stops on {len(journeys(solve))} journeys · "
                f"{r['excluded_over_cap']} over-cap excluded (reported)")


def test_C1_shapes_assemble(solve):
    """★ C1: the shapes in one live solve. direct/dep/arr are required;
    both-ends is data-dependent (pairs are considered — whether one
    survives junction timing is up to the day's schedules; assembly of
    all four shapes is proven deterministically in tests/test_routemaxx2)."""
    r = solve["result"]
    shapes = {j["shape"] for j in journeys(solve)}
    assert set(r["shapes_permitted"]) == {"direct", "dep", "arr", "both"}
    assert r["both_ends"]["considered"] > 0, "no both-ends pair was even tried"
    # Assemble OR explain (I13's honest-coverage twin): live space moves —
    # a shape may vanish overnight, but then EVERY hub in that direction
    # must carry an explanatory per-pair note. Silent absence is the bug.
    notes = " · ".join(str(n) for n in r.get("hub_notes", []))
    unexplained = []
    for required in ("direct", "dep", "arr"):
        if required in shapes:
            continue
        direction = {"dep": "ex-", "arr": "into"}.get(required, "")
        if direction and direction in notes:
            continue
        unexplained.append(required)
    assert not unexplained, \
        f"shape(s) {unexplained} missing WITHOUT explanation: {shapes} · {notes}"
    log_gesture(f"C1 shapes in live solve: {sorted(shapes)} · "
                f"both-ends pairs considered {r['both_ends']['considered']} · "
                f"absences explained in notes")
    if not ({"dep", "arr"} <= shapes):
        pytest.skip(f"only {sorted(shapes)} priced today (absences explained "
                    "per-hub); all-four assembly is pinned deterministically "
                    "in tests/test_routemaxx2")


def test_C2_long_haul_identified_by_distance(solve):
    """★ C2: arrival-hub journeys carry the long-haul FIRST, departure-hub
    SECOND, both-ends in the MIDDLE."""
    seen = {}
    for j in journeys(solve):
        roles = [l["role"] for l in j["legs"]]
        lh_at = roles.index("long_haul")
        if j["shape"] == "arr":
            assert lh_at == 0, f"arr journey long-haul at {lh_at}: {roles}"
        elif j["shape"] == "dep":
            assert lh_at == len(roles) - 1, f"dep journey long-haul at {lh_at}"
        elif j["shape"] == "both":
            assert 0 < lh_at < len(roles) - 1, f"both journey long-haul at {lh_at}"
        else:
            assert roles == ["long_haul"]
        seen[j["shape"]] = roles
    missing = {"arr", "dep"} - set(seen)
    if missing:
        # role-order held for every journey that assembled; the missing
        # direction simply had no space today (explained in C1's notes)
        pytest.skip(f"no {sorted(missing)} journey priced today; role order "
                    f"verified on {sorted(seen)}")


def test_C3_both_ends_complete_and_connectors_reused(solve):
    """★ C3 (as amended by 2.1 A1): EVERY viable pair evaluated — no
    default cap, nothing skipped; connectors are NOT re-queried for
    both-ends — proven by exact call arithmetic: total fired = direct +
    per-hub roles + ONE call per evaluated pair."""
    r = solve["result"]
    q = solve["query"]
    be = r["both_ends"]
    assert be["cap"] is None, f"a default cap leaked in: {be['cap']}"
    assert be["considered"] == be["total"], \
        f"only {be['considered']} of {be['total']} pairs evaluated"
    assert be["skipped"] == 0 and be["complete"] is True
    # Reuse proof: every considered pair asks for the O→D connector rows the
    # departure-hub shape already fetched — those must be in-solve cache
    # hits (counted in results_reused), never provider re-queries.
    assert r["fired"]["results_reused"] >= be["considered"], \
        f"reused {r['fired']['results_reused']} < pairs {be['considered']} — " \
        "a both-ends pair re-queried a connector"
    # Upper bound on total provider searches: direct + 2 per dep hub +
    # 2 per arr hub + per-pair long-haul + at most one arrival-day hop
    # fetch per (long-haul choice), choices ≤ 2 per hub/pair.
    ndep, narr = len(q["dep_hubs"]), len(q["arr_hubs"])
    ceiling = 1 + 2 * ndep + 2 * narr + be["considered"] \
        + 2 * (narr + be["considered"])
    assert r["fired"]["award_calls"] <= ceiling, \
        f"award calls {r['fired']['award_calls']} > ceiling {ceiling}"
    assert r["fired"]["cash_calls"] <= ceiling, "cash over-fired"
    log_gesture(f"C3 all {be['considered']}/{be['total']} pairs evaluated · "
                f"reused {r['fired']['results_reused']} cached results · "
                f"award {r['fired']['award_calls']} ≤ {ceiling}")


def test_C4_role_config_honoured(solve):
    """C4: long-haul Business/First + connector Economy resolve correctly
    in every shape the solve produced."""
    lh_cabins = set(solve["query"]["long_haul"]["cabins"])
    conn_cabins = set(solve["query"]["connector"]["cabins"])
    checked = 0
    for j in journeys(solve):
        for leg in j["legs"]:
            want = lh_cabins if leg["role"] == "long_haul" else conn_cabins
            assert leg["cabin"] in want, \
                f"{j['shape']} {leg['role']} cabin {leg['cabin']} not in {want}"
            checked += 1
    assert checked, "no legs to check"
    log_gesture(f"C4 verified cabins on {checked} legs across shapes")


def test_C5_connection_realism_flags(solve):
    """C5: every junction carries minutes, threshold + basis, risk level,
    self-transfer disclosure. (Cross-airport and compound escalation are
    data-dependent — covered deterministically in unit tests; noted.)"""
    levels = set()
    for j in journeys(solve):
        for conn in j["connections"]:
            assert conn["minutes"] >= 40
            assert conn["threshold_min"] in (90, 120)
            assert conn["threshold_basis"] in ("domestic/Schengen", "international")
            assert conn["risk_level"] in ("ok", "tight", "risk", "compound")
            assert conn["self_transfer"] is True
            levels.add(conn["risk_level"])
    assert levels, "no connections in solve"
    log_gesture(f"C5 risk levels seen live: {sorted(levels)}")
