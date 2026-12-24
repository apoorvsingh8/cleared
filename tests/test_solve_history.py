"""RouteMaxx History + re-search cache (F1–F4 backend + the integrity pin).

The class under guard: History and the cache are NEW CONSUMERS of stored
results, and the entire v1.6 class was consumers treating absence as
evidence. HistoryMarketFactPin extends T7 to the stored/served surface —
a solve stored under skip/partial/failure must serve from cache with its
honest status intact and no market-fact string, while a stored
searched-empty keeps its honest "no award space".

Deterministic throughout (same levers as test_v16_integrity): armed
backoff rows, httpx.MockTransport fixtures, zero provider risk.
"""

import asyncio
import json
from app import storage
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app import db, solve_history
from app.integrations.seatsaero import SeatsAeroClient

from tests.test_v16_integrity import (
    AWARD_ITEM,
    MARKET_FACTS,
    NoProviderTransport,
    arm_backoff,
)


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def make_payload(**overrides):
    from app.api_routemaxx import Solve2In, RoleConfig
    base = dict(
        origin="ZRH", destination="SFO", date="2026-10-04",
        long_haul=RoleConfig(cash=False, award=True, cabins=["economy"]),
        connector=RoleConfig(cash=False, award=True, cabins=["economy"]),
        dep_hubs=["FRA", "MUC"], arr_hubs=[], use_dep=True, use_arr=False,
        max_total_stops=2)
    base.update(overrides)
    return Solve2In(**base)


class HashCanonicalization(unittest.TestCase):
    """F-hash: two logically identical requests must collide; different
    requests must not. force_refresh selects the path, never the identity."""

    def test_permuted_inputs_collide(self):
        a = make_payload(dep_hubs=["FRA", "MUC"])
        b = make_payload(dep_hubs=["muc ", "fra"])   # order, case, whitespace
        self.assertEqual(
            solve_history.request_hash(solve_history.canonical_request(a)),
            solve_history.request_hash(solve_history.canonical_request(b)))

    def test_cabin_order_and_duplicates_collide(self):
        from app.api_routemaxx import RoleConfig
        a = make_payload(long_haul=RoleConfig(
            cash=True, award=True, cabins=["business", "first"]))
        b = make_payload(long_haul=RoleConfig(
            cash=True, award=True, cabins=["first", "business", "first"]))
        self.assertEqual(
            solve_history.request_hash(solve_history.canonical_request(a)),
            solve_history.request_hash(solve_history.canonical_request(b)))

    def test_force_refresh_is_excluded(self):
        a = make_payload(force_refresh=False)
        b = make_payload(force_refresh=True)
        self.assertEqual(
            solve_history.request_hash(solve_history.canonical_request(a)),
            solve_history.request_hash(solve_history.canonical_request(b)))

    def test_hub_category_off_neutralises_its_hubs(self):
        a = make_payload(arr_hubs=["LHR", "AMS"], use_arr=False)
        b = make_payload(arr_hubs=[], use_arr=False)
        self.assertEqual(
            solve_history.request_hash(solve_history.canonical_request(a)),
            solve_history.request_hash(solve_history.canonical_request(b)))

    def test_different_requests_differ(self):
        base = solve_history.request_hash(
            solve_history.canonical_request(make_payload()))
        for changed in (
                make_payload(date="2026-10-05"),
                make_payload(dep_hubs=["FRA"]),
                make_payload(max_total_stops=1),
                make_payload(destination="LAX")):
            self.assertNotEqual(base, solve_history.request_hash(
                solve_history.canonical_request(changed)))


class WindowMath(unittest.TestCase):
    """D1: the same-day window opens at the most recent 00:05 UTC — cache
    and provider quota expire together."""

    def test_after_boundary(self):
        now = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(solve_history.window_start(now),
                         datetime(2026, 7, 24, 0, 5, tzinfo=timezone.utc))

    def test_before_boundary_is_yesterday(self):
        now = datetime(2026, 7, 24, 0, 2, tzinfo=timezone.utc)
        self.assertEqual(solve_history.window_start(now),
                         datetime(2026, 7, 23, 0, 5, tzinfo=timezone.utc))

    def test_exactly_at_boundary(self):
        now = datetime(2026, 7, 24, 0, 5, tzinfo=timezone.utc)
        self.assertEqual(solve_history.window_start(now),
                         datetime(2026, 7, 24, 0, 5, tzinfo=timezone.utc))


class SolveStoreBase(unittest.TestCase):
    """Shared harness: solve2 against MockTransport providers on a temp DB
    (the test_v16_integrity SolveSurface pattern)."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "t.db"
        db.init_db(self.db_path)
        import app.api_awards as api_awards
        import app.api_serp as api_serp
        import app.main as main
        from app.integrations.serpapi import SerpApiClient
        self._saved = (api_awards._client, api_serp._client, main.DB_PATH)
        self.serp_calls = {"n": 0}

        def _empty_flights(request):
            self.serp_calls["n"] += 1
            return httpx.Response(200, json={"best_flights": [],
                                             "other_flights": []},
                                  request=request)

        api_serp._client = SerpApiClient(
            self.db_path, api_key="k",
            transport=httpx.MockTransport(_empty_flights))
        main.DB_PATH = self.db_path
        self.api_awards = api_awards

    def tearDown(self):
        import app.api_awards as api_awards
        import app.api_serp as api_serp
        import app.main as main
        api_awards._client, api_serp._client, main.DB_PATH = self._saved
        db.close_pools()
        self.temp.cleanup()

    def use_seats(self, handler):
        seen = {"n": 0}

        def counting(request):
            seen["n"] += 1
            return handler(request)

        self.api_awards._client = SeatsAeroClient(
            self.db_path, api_key="k",
            transport=httpx.MockTransport(counting))
        return seen

    def healthy_seats(self, remaining=900):
        def handler(request):
            return httpx.Response(200, json={
                "data": [AWARD_ITEM], "hasMore": False,
            }, headers={"X-RateLimit-Remaining": str(remaining)},
                request=request)
        return self.use_seats(handler)

    def rows(self):
        conn = db.connect(self.db_path)
        try:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM solve_history ORDER BY id").fetchall()]
        finally:
            conn.close()


class StoreOnSolve(SolveStoreBase):
    """F1: every completed solve persists params, hash, payload, integrity,
    timestamp, spend, and source."""

    def test_fresh_solve_stores_one_row(self):
        from app.api_routemaxx import solve2
        self.healthy_seats()
        result = run(solve2(make_payload()))
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(result["history_id"], row["id"])
        self.assertEqual(row["source"], "fresh")
        self.assertEqual(row["award_status"], "searched")
        self.assertEqual(row["solved_at"], result["solved_at"])
        params = json.loads(row["request_params"])
        self.assertEqual(params["origin"], "ZRH")
        self.assertEqual(params["dep_hubs"], ["FRA", "MUC"])
        payload = storage.unpack(row["result_payload"])
        self.assertEqual(payload["journeys"], result["journeys"])
        self.assertNotIn("history_id", payload,
                         "the stored payload must stay verbatim")
        spend = json.loads(row["spend_json"])
        self.assertIn("total_calls", spend)
        self.assertEqual(row["journey_count"], len(result["journeys"]))

    def test_history_endpoints_read_back(self):
        from app.api_routemaxx import solve2, history_index, history_detail
        self.healthy_seats()
        result = run(solve2(make_payload()))
        index = history_index()
        self.assertEqual(len(index["solves"]), 1)
        item = index["solves"][0]
        self.assertEqual(item["award_status"], "searched")
        self.assertEqual(item["request_params"]["destination"], "SFO")
        detail = history_detail(result["history_id"])
        self.assertEqual(detail["result"]["journeys"], result["journeys"])
        self.assertEqual(detail["result"]["history_id"], result["history_id"])
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            history_detail(999999)


class CacheHit(SolveStoreBase):
    """F2/F3: a same-day identical request serves the stored payload with no
    fetches and no solve loop; F4: force_refresh bypasses and stores anew."""

    def test_same_day_resolve_serves_stored_at_zero_calls(self):
        from app.api_routemaxx import solve2
        import app.api_routemaxx as mod
        seats_seen = self.healthy_seats()
        first = run(solve2(make_payload()))
        provider_calls = (seats_seen["n"], self.serp_calls["n"])
        self.assertGreater(sum(provider_calls), 0)

        # the solve loop must not even reach for the clients on a hit
        saved_get = mod.get_awards_client
        mod.get_awards_client = lambda: (_ for _ in ()).throw(
            AssertionError("cache hit reached for the awards client"))
        try:
            second = run(solve2(make_payload(dep_hubs=["muc", "FRA "])))
        finally:
            mod.get_awards_client = saved_get
        self.assertEqual((seats_seen["n"], self.serp_calls["n"]),
                         provider_calls, "a cache hit fired provider traffic")
        served = second["served_from_cache"]
        self.assertEqual(served["history_id"], first["history_id"])
        self.assertEqual(served["solved_at"], first["solved_at"])
        self.assertEqual(served["calls_saved"],
                         first["fired"]["seats_network_calls"]
                         + first["fired"]["serp_network_calls"])
        self.assertEqual(second["journeys"], first["journeys"])
        self.assertEqual(len(self.rows()), 1,
                         "a cache hit must not store a new row")

    def test_force_refresh_bypasses_and_stores_new_row(self):
        from app.api_routemaxx import solve2
        seats_seen = self.healthy_seats()
        first = run(solve2(make_payload()))
        before = seats_seen["n"]
        second = run(solve2(make_payload(force_refresh=True)))
        self.assertGreater(seats_seen["n"], before,
                           "force_refresh must re-fetch (provider cache bypassed)")
        self.assertNotIn("served_from_cache", second)
        rows = self.rows()
        self.assertEqual([r["source"] for r in rows], ["fresh", "refresh"])
        self.assertNotEqual(first["history_id"], second["history_id"])
        self.assertEqual(rows[0]["request_hash"], rows[1]["request_hash"])

    def test_yesterdays_row_does_not_serve(self):
        from app.api_routemaxx import solve2
        self.healthy_seats()
        run(solve2(make_payload()))
        stale = (solve_history.window_start()
                 - timedelta(minutes=10)).isoformat()
        conn = db.connect(self.db_path)
        try:
            conn.execute("UPDATE solve_history SET solved_at=?", (stale,))
            conn.commit()
        finally:
            conn.close()
        second = run(solve2(make_payload()))
        self.assertNotIn("served_from_cache", second,
                         "a pre-reset row served as same-day (D1 broken)")
        self.assertEqual(len(self.rows()), 2, "the re-solve must store")

    def test_direct_only_stored_params_are_rerunnable_by_refresh(self):
        """The qa-H6 422: a direct-only solve canonicalises with NO effective
        hubs, and Refresh re-posts the STORED canonical — it must survive
        solve2's use_dep/use_arr validation and store a refresh row."""
        from app.api_routemaxx import solve2, Solve2In, history_detail
        self.healthy_seats()
        tiny = make_payload(dep_hubs=[], arr_hubs=[], max_total_stops=0)
        first = run(solve2(tiny))
        stored = history_detail(first["history_id"])["request_params"]
        # the UI's refresh body is exactly the stored params + the force flag
        refreshed = run(solve2(Solve2In(**{**stored, "force_refresh": True})))
        self.assertNotIn("served_from_cache", refreshed)
        rows = self.rows()
        self.assertEqual([r["source"] for r in rows], ["fresh", "refresh"])
        self.assertEqual(rows[0]["request_hash"], rows[1]["request_hash"],
                         "the refresh must land under the same hash")

    def test_different_request_misses(self):
        from app.api_routemaxx import solve2
        self.healthy_seats()
        run(solve2(make_payload()))
        second = run(solve2(make_payload(date="2026-10-05")))
        self.assertNotIn("served_from_cache", second)
        self.assertEqual(len(self.rows()), 2)


class HistoryMarketFactPin(SolveStoreBase):
    """T7 extended to the stored/served surface (F8, the hard constraint):
    skip/partial/failure survive storage as themselves; the cache serve
    changes nothing; searched-empty keeps its honest absence."""

    def _serve_roundtrip(self, expect_status):
        """Solve now (stores), then re-solve → cache serve; both payloads
        must carry the honest status and zero market-fact strings."""
        from app.api_routemaxx import solve2
        live = run(solve2(make_payload()))
        served = run(solve2(make_payload()))
        self.assertIn("served_from_cache", served)
        for result, label in ((live, "live"), (served, "served")):
            self.assertEqual(result["award_status"]["overall"], expect_status,
                             f"{label} result lost its status")
            notes = " · ".join(n["note"] for n in result["hub_notes"])
            for fact in MARKET_FACTS:
                self.assertNotIn(
                    fact, notes,
                    f"{label} {expect_status} rendered a market fact: {notes}")
        row = self.rows()[0]
        self.assertEqual(row["award_status"], expect_status,
                         "the stored badge lied about the solve-time status")
        return served

    def test_skipped_solve_stored_and_served_stays_a_skip(self):
        arm_backoff(self.db_path)
        self.use_seats(lambda request: (_ for _ in ()).throw(
            AssertionError("armed backoff must stop the call")))
        self.api_awards._client = SeatsAeroClient(
            self.db_path, api_key="k", transport=NoProviderTransport())
        served = self._serve_roundtrip("skipped")
        notes = " · ".join(n["note"] for n in served["hub_notes"])
        self.assertIn("not checked", notes)

    def test_failed_solve_stored_and_served_stays_failed(self):
        self.use_seats(lambda request: httpx.Response(
            500, json={"error": "boom"}, request=request))
        self._serve_roundtrip("failed")

    def test_partial_solve_stored_and_served_stays_partial(self):
        def partial_empty(request):
            return httpx.Response(200, json={
                "data": [], "hasMore": True, "cursor": 3,
            }, headers={"X-RateLimit-Remaining": "35"}, request=request)
        self.use_seats(partial_empty)
        self._serve_roundtrip("partial")

    def test_searched_empty_keeps_honest_absence(self):
        """Positive control: the pin must not delete honesty about real
        emptiness — a stored searched-empty still says 'no award space'."""
        def healthy_empty(request):
            return httpx.Response(200, json={
                "data": [], "hasMore": False,
            }, headers={"X-RateLimit-Remaining": "900"}, request=request)
        self.use_seats(healthy_empty)
        from app.api_routemaxx import solve2
        run(solve2(make_payload()))
        served = run(solve2(make_payload()))
        self.assertIn("served_from_cache", served)
        notes = " · ".join(n["note"] for n in served["hub_notes"])
        self.assertIn("no award space", notes)
        self.assertEqual(served["award_status"]["overall"], "searched")
        self.assertEqual(self.rows()[0]["award_status"], "searched")

    def test_index_badge_is_captured_not_derived(self):
        """A skipped solve with zero journeys must index as 'skipped', never
        as anything an empty payload could be misread into."""
        from app.api_routemaxx import solve2, history_index
        arm_backoff(self.db_path)
        self.api_awards._client = SeatsAeroClient(
            self.db_path, api_key="k", transport=NoProviderTransport())
        run(solve2(make_payload()))
        item = history_index()["solves"][0]
        self.assertEqual(item["award_status"], "skipped")


if __name__ == "__main__":
    unittest.main()
