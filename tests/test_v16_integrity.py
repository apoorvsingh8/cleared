"""v1.6 — award result integrity. The class under test: a search that was
skipped, failed, or interrupted must never present (or persist) itself as a
market fact. Deterministic throughout: a pre-armed `backoff_until` row makes
the REAL backoff code refuse the call — no provider, no stub theatre.

T5 · reprice under armed backoff → skip recorded, no `no_space` persisted.
T2/T3/T7 (solve surface) live here too once the solve consumes the contract.
"""

import asyncio
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app import db
from app.integrations.seatsaero import SeatsAeroClient, ensure_schema


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def arm_backoff(db_path, *, remaining=35, hours=6):
    """The deterministic lever: the real `_check_backoff` refuses every call
    while this row is armed — zero provider risk, real code path."""
    until = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
    conn = db.connect(db_path)
    try:
        ensure_schema(conn)
        conn.execute(
            "INSERT INTO seatsaero_quota_state (singleton,remaining,observed_at,"
            "backoff_until) VALUES (1,?,?,?) ON CONFLICT(singleton) DO UPDATE SET"
            " remaining=excluded.remaining, observed_at=excluded.observed_at,"
            " backoff_until=excluded.backoff_until",
            (remaining, datetime.now(timezone.utc).isoformat(), until))
        conn.commit()
    finally:
        conn.close()


class NoProviderTransport(httpx.AsyncBaseTransport):
    """Fails the test if anything reaches the wire."""

    def __init__(self):
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append(request)
        raise AssertionError(f"provider call escaped the armed backoff: {request.url}")


class DurableWriteGuard(unittest.TestCase):
    """T5 — census sites 5/6/8: the persisted `no_space` class."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "t.db"
        db.init_db(self.db_path)
        arm_backoff(self.db_path)
        self.transport = NoProviderTransport()
        import app.api_awards as api_awards
        self._saved_client = api_awards._client
        api_awards._client = SeatsAeroClient(
            self.db_path, api_key="k", transport=self.transport)
        import app.main as main
        self._saved_db = main.DB_PATH
        main.DB_PATH = self.db_path

    def tearDown(self):
        import app.api_awards as api_awards
        import app.main as main
        api_awards._client = self._saved_client
        main.DB_PATH = self._saved_db
        db.close_pools()
        self.temp.cleanup()

    def test_T5a_route_axes_skip_never_persists_no_space(self):
        from app.api_saved import _reprice_route_axes
        conn = db.connect(self.db_path)
        try:
            out = run(_reprice_route_axes(
                conn, origin="ZRH", destination="SFO", date="2026-10-04",
                cabin="business", axes=["award"]))
            award = out["award"]
            self.assertIsNone(award["value"])
            self.assertTrue(award["detail"].get("skipped"),
                            f"skip not recorded as a skip: {award}")
            self.assertNotIn("no_space", award["detail"],
                             "a quota skip persisted as a market fact")
            self.assertTrue(any("not checked" in e for e in out["errors"]))
            dump = "\n".join(conn.iterdump())
            self.assertNotIn("no_space", dump, "no_space reached the DB")
            self.assertEqual(self.transport.requests, [],
                             "armed backoff must stop the call before HTTP")
        finally:
            conn.close()

    def test_T5b_merge_detail_skip_changes_nothing(self):
        from app.api_saved import _merge_detail
        detail = {"award": {"mileage_cost": 25000, "source": "lufthansa"}}
        merged = _merge_detail(dict(detail), {
            "award": {"value": None,
                      "detail": {"skipped": True, "skip_reason": "quota"}}})
        self.assertEqual(merged["award"]["mileage_cost"], 25000,
                         "a skip erased the stored award value")
        self.assertNotIn("award_no_space", merged,
                         "a skip asserted market absence on the saved object")
        # and a REAL searched-empty still asserts it — the guard must not
        # weaken the honest path
        empty = _merge_detail(dict(detail), {
            "award": {"value": None, "detail": {"no_space": True}}})
        self.assertTrue(empty.get("award_no_space"))

    def test_T5c_watch_reprice_skip_check_row(self):
        from app.api_serp import reprice_watch, get_serp_client
        import app.api_awards as api_awards
        conn = db.connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO watches (id, origin, destination, cabin,"
                " departure_date, tracked_axes, created_at) VALUES"
                " (1,'ZRH','SFO','business','2026-10-04','[\"award\"]','2026-07-24')")
            conn.commit()
            watch = dict(conn.execute(
                "SELECT * FROM watches WHERE id=1").fetchone())
            outcome = run(reprice_watch(
                conn, watch, get_serp_client(), api_awards._client,
                ["united"], note="t5", axes=["award"]))
            row = conn.execute(
                "SELECT value, detail FROM watch_checks WHERE watch_id=1"
                " AND axis='award'").fetchone()
            self.assertIsNotNone(row, "the skip must still be recorded")
            detail = json.loads(row["detail"])
            self.assertTrue(detail.get("skipped"))
            self.assertNotIn("no_space", detail,
                             "watch layer persisted a skip as no_space")
            self.assertTrue(any("not checked" in e for e in outcome["errors"]))
        finally:
            conn.close()


MARKET_FACTS = ("no award space", "nothing priced", "no connector found",
                "missing a connector side")

AWARD_ITEM = {
    "ID": "avail1", "Source": "lufthansa",
    "Route": {"OriginAirport": "ZRH", "DestinationAirport": "SFO",
              "Source": "lufthansa"},
    "Date": "2026-10-04", "TaxesCurrency": "USD",
    "YAvailable": True, "YMileageCost": "25000",
    "AvailabilityTrips": [{
        "ID": "trip1", "Cabin": "economy", "MileageCost": 25000,
        "OriginAirport": "ZRH", "DestinationAirport": "SFO",
        "Stops": 0, "Carriers": "LH", "FlightNumbers": "LH1",
        "TotalTaxes": 10000, "TaxesCurrency": "USD",
        "DepartsAt": "2026-10-04T10:00:00Z",
        "ArrivesAt": "2026-10-04T14:00:00Z",
    }],
}


class SolveSurface(unittest.TestCase):
    """T2/T3 — the solve consumes the outcome contract; skips and partials
    name themselves and never render as market facts."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "t.db"
        db.init_db(self.db_path)
        import app.api_awards as api_awards
        import app.api_serp as api_serp
        import app.main as main
        from app.integrations.serpapi import SerpApiClient
        self._saved = (api_awards._client, api_serp._client, main.DB_PATH)
        self.no_provider = NoProviderTransport()

        # the direct all-cash baseline always fires by design (v1.0.1); an
        # empty cash payload keeps it inert without provider access
        def _empty_flights(request):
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

    def _payload(self):
        from app.api_routemaxx import Solve2In, RoleConfig
        return Solve2In(
            origin="ZRH", destination="SFO", date="2026-10-04",
            long_haul=RoleConfig(cash=False, award=True, cabins=["economy"]),
            connector=RoleConfig(cash=False, award=True, cabins=["economy"]),
            dep_hubs=["FRA"], arr_hubs=[], use_dep=True, use_arr=False,
            max_total_stops=2)

    def test_T2_solve_under_armed_backoff_names_the_skip(self):
        """Armed backoff, zero provider calls: every note says 'not
        checked', none asserts a market fact, award_status is skipped."""
        from app.api_routemaxx import solve2
        arm_backoff(self.db_path)
        self.api_awards._client = SeatsAeroClient(
            self.db_path, api_key="k", transport=self.no_provider)
        result = run(solve2(self._payload()))
        self.assertEqual(result["award_status"]["overall"], "skipped")
        notes = [n["note"] for n in result["hub_notes"]]
        self.assertTrue(notes, "the skip must be reported, not silent")
        for text in notes:
            for fact in MARKET_FACTS:
                self.assertNotIn(fact, text,
                                 f"a skip rendered as a market fact: {text}")
        self.assertTrue(any("not checked" in t for t in notes), notes)
        self.assertTrue(any("quota" in t for t in notes), notes)
        # the base pair reports through the same channel (defect 4)
        self.assertTrue(any("direct" in t for t in notes),
                        f"base pair missing from notes: {notes}")
        self.assertEqual(self.no_provider.requests, [])

    def test_T3_page1_data_survives_page2_backoff(self):
        """Page 1 delivers real space and its own header arms the backoff;
        the solve must keep page 1's award journey and mark the axis
        partial — never discard and never claim 'no award space'."""
        from app.api_routemaxx import solve2

        class Page1ThenArmed(httpx.AsyncBaseTransport):
            def __init__(self):
                self.calls = 0

            async def handle_async_request(self, request):
                self.calls += 1
                return httpx.Response(200, json={
                    "data": [AWARD_ITEM], "hasMore": True, "cursor": 7,
                }, headers={"X-RateLimit-Remaining": "35"}, request=request)

        transport = Page1ThenArmed()
        self.api_awards._client = SeatsAeroClient(
            self.db_path, api_key="k", transport=transport)
        result = run(solve2(self._payload()))
        self.assertEqual(transport.calls, 1,
                         "page 2 and all later searches stop at the backoff")
        award_journeys = [
            j for j in result["journeys"]
            if any(leg.get("priced_as") == "award" for leg in j["legs"])]
        self.assertTrue(award_journeys,
                        "page-1 award data was discarded (defect 3)")
        miles = award_journeys[0]["totals"]["miles_used"]
        self.assertEqual(miles, 25000)
        self.assertEqual(result["award_status"]["overall"], "partial")
        notes = " · ".join(n["note"] for n in result["hub_notes"])
        self.assertNotIn("no award space", notes,
                         "an interrupted axis asserted a market fact")


class QuotaPreflight(unittest.TestCase):
    """T6 — the solve's first award search doubles as the quota probe;
    header read → go/no-go → arming, in that order (Change 2)."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "t.db"
        db.init_db(self.db_path)
        import app.api_awards as api_awards
        import app.api_serp as api_serp
        import app.main as main
        from app.integrations.serpapi import SerpApiClient
        self._saved = (api_awards._client, api_serp._client, main.DB_PATH)

        def _empty_flights(request):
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

    def _payload(self):
        from app.api_routemaxx import Solve2In, RoleConfig
        return Solve2In(
            origin="ZRH", destination="SFO", date="2026-10-04",
            long_haul=RoleConfig(cash=False, award=True, cabins=["economy"]),
            connector=RoleConfig(cash=False, award=True, cabins=["economy"]),
            dep_hubs=["FRA", "MUC"], arr_hubs=[], use_dep=True,
            use_arr=False, max_total_stops=2)

    def _seats(self, remaining):
        seen = {"n": 0}

        def handler(request):
            seen["n"] += 1
            return httpx.Response(200, json={
                "data": [AWARD_ITEM], "hasMore": False, "cursor": 1,
            }, headers={"X-RateLimit-Remaining": str(remaining)},
                request=request)

        client = SeatsAeroClient(self.db_path, api_key="k",
                                 transport=httpx.MockTransport(handler))
        return client, seen

    def test_T6a_insufficient_pool_refuses_before_fanout(self):
        """Low header on the probe: exactly ONE provider call, the rest of
        the award axis refused with the honest pre-flight reason — and the
        probe's own data is KEPT."""
        from app.api_routemaxx import solve2
        client, seen = self._seats(remaining=40)   # < planned + threshold
        self.api_awards._client = client
        result = run(solve2(self._payload()))
        self.assertEqual(seen["n"], 1, "fan-out fired despite the refusal")
        self.assertTrue(result["award_preflight"]["refused"])
        self.assertEqual(result["award_preflight"]["remaining"], 40)
        self.assertIn("pre-flight", result["award_preflight"]["reason"])
        # the probe's page-1 data still produced the direct award journey
        self.assertTrue(any(
            leg.get("priced_as") == "award"
            for j in result["journeys"] for leg in j["legs"]),
            "the probe's own data was discarded")
        notes = " · ".join(n["note"] for n in result["hub_notes"])
        self.assertNotIn("no award space ex-", notes)

    def test_T6b_sufficient_pool_proceeds(self):
        from app.api_routemaxx import solve2
        client, seen = self._seats(remaining=900)
        self.api_awards._client = client
        result = run(solve2(self._payload()))
        self.assertFalse(result["award_preflight"]["refused"])
        self.assertGreater(seen["n"], 1, "fan-out should proceed")
        self.assertEqual(result["award_status"]["overall"], "searched")

    def test_T6c_header_read_before_arming(self):
        """Change 2's ordering proof: a below-threshold header inside the
        probe must NOT have armed the backoff at decision time; arming
        applies after."""
        from app.integrations.seatsaero import SeatsAeroClient as C

        def handler(request):
            return httpx.Response(200, json={"data": [], "hasMore": False},
                                  headers={"X-RateLimit-Remaining": "35"},
                                  request=request)

        client = C(self.db_path, api_key="k",
                   transport=httpx.MockTransport(handler))
        with client.defer_backoff_arming() as probe:
            run(client.search(origin_airport="ZRH",
                              destination_airport="SFO", take=10))
            self.assertEqual(probe.remaining, 35, "header not readable mid-probe")
            state = client.quota_state()
            self.assertIsNone(state.get("backoff_until"),
                              "backoff armed BEFORE the decision (Change 2)")
            self.assertEqual(state.get("remaining"), 35,
                             "pool state must still be recorded")
        probe.apply()
        state = client.quota_state()
        self.assertIsNotNone(state.get("backoff_until"),
                             "apply() must arm the protection")


class MarketFactPin(SolveSurface):
    """T7 — the acceptance pin: no market-fact string is reachable from a
    non-searched outcome, and the strings still exist on the searched path
    (the guard must not simply delete honesty about real emptiness)."""

    def _notes(self, result):
        return " · ".join(n["note"] for n in result["hub_notes"])

    def test_T7a_armed_backoff_emits_no_market_fact(self):
        from app.api_routemaxx import solve2
        arm_backoff(self.db_path)
        self.api_awards._client = SeatsAeroClient(
            self.db_path, api_key="k", transport=NoProviderTransport())
        notes = self._notes(run(solve2(self._payload())))
        for fact in MARKET_FACTS:
            self.assertNotIn(fact, notes, f"skipped → {fact!r}: {notes}")

    def test_T7b_provider_500s_emit_no_market_fact(self):
        from app.api_routemaxx import solve2

        def failing(request):
            return httpx.Response(500, json={"error": "boom"}, request=request)

        self.api_awards._client = SeatsAeroClient(
            self.db_path, api_key="k", transport=httpx.MockTransport(failing))
        result = run(solve2(self._payload()))
        notes = self._notes(result)
        for fact in MARKET_FACTS:
            self.assertNotIn(fact, notes, f"failed → {fact!r}: {notes}")
        self.assertEqual(result["award_status"]["overall"], "failed")

    def test_T7c_partial_empty_emits_no_market_fact(self):
        from app.api_routemaxx import solve2

        def partial_empty(request):
            # page 1: no items, more promised, low header → the deferral
            # threshold stops page 2 → partial with zero items
            return httpx.Response(200, json={
                "data": [], "hasMore": True, "cursor": 3,
            }, headers={"X-RateLimit-Remaining": "35"}, request=request)

        self.api_awards._client = SeatsAeroClient(
            self.db_path, api_key="k",
            transport=httpx.MockTransport(partial_empty))
        result = run(solve2(self._payload()))
        notes = self._notes(result)
        for fact in MARKET_FACTS:
            self.assertNotIn(fact, notes, f"partial → {fact!r}: {notes}")

    def test_T7d_searched_empty_still_asserts_absence(self):
        """Positive control: a COMPLETED search that finds nothing must
        still say 'no award space' — honesty about real emptiness stays."""
        from app.api_routemaxx import solve2

        def healthy_empty(request):
            return httpx.Response(200, json={
                "data": [], "hasMore": False,
            }, headers={"X-RateLimit-Remaining": "900"}, request=request)

        self.api_awards._client = SeatsAeroClient(
            self.db_path, api_key="k",
            transport=httpx.MockTransport(healthy_empty))
        result = run(solve2(self._payload()))
        notes = self._notes(result)
        self.assertIn("no award space", notes,
                      f"searched-empty lost its honest absence: {notes}")
        self.assertEqual(result["award_status"]["overall"], "searched")


if __name__ == "__main__":
    unittest.main()
