"""Focused integration tests for the Seats.aero client and award read model."""

import asyncio
import tempfile
import unittest
from pathlib import Path

import httpx

from app import db
from app.api_awards import router
from app.integrations import ensure_schema
from app.integrations.awards import (
    award_history,
    award_overlay,
    award_pricing,
    booked_segment_fallbacks,
    create_award_snapshot,
    detect_mispricing,
    normalise_availability,
    origin_arbitrage,
    personal_cpp_tone,
    run_scheduled_award_cycle,
    set_cash_fare,
    store_awards,
)
from app.integrations.seatsaero import (
    QuotaBackoff,
    SeatsAeroClient,
    SeatsAeroDisabled,
)


class AwardsIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "cleared.db"
        db.init_db(self.db_path)
        conn = db.connect(self.db_path)
        ensure_schema(conn)
        conn.close()
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.aclose()
        db.close_pools()
        self.temp.cleanup()

    def client(self, handler, **kwargs):
        client = SeatsAeroClient(
            self.db_path,
            api_key=kwargs.pop("api_key", "secret"),
            transport=httpx.MockTransport(handler),
            log_path=Path(self.temp.name) / "api.log",
            **kwargs,
        )
        self.clients.append(client)
        return client

    def conn(self):
        return db.connect(self.db_path)

    async def test_auth_sorted_cache_and_quota_header(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(
                200, json={"data": [{"ID": "one"}]},
                headers={"X-RateLimit-Remaining": "734"}, request=request,
            )

        client = self.client(handler)
        first = await client.get_json("/search", {"sources": "united", "take": 10})
        second = await client.get_json("/search", {"take": 10, "sources": "united"})
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].headers["Partner-Authorization"], "secret")
        self.assertEqual(client.status()["remaining"], 734)
        self.assertTrue((Path(self.temp.name) / "api.log").exists())

    async def test_one_5xx_retry_never_4xx(self):
        calls = []
        slept = []

        async def fake_sleep(seconds):
            slept.append(seconds)

        def handler(request):
            calls.append(request.url.path)
            if request.url.path.endswith("search") and calls.count(request.url.path) == 1:
                return httpx.Response(503, json={"error": "later"}, request=request)
            if request.url.path.endswith("routes"):
                return httpx.Response(400, json={"error": "bad"}, request=request)
            return httpx.Response(200, json={"data": []}, request=request)

        client = self.client(handler, sleep=fake_sleep)
        await client.get_json("/search", {"origin_airport": "SFO"}, force_refresh=True)
        self.assertEqual(calls.count("/partnerapi/search"), 2)
        self.assertEqual(slept, [2])
        with self.assertRaises(httpx.HTTPStatusError):
            await client.get_json("/routes", {"source": "united"}, force_refresh=True)
        self.assertEqual(calls.count("/partnerapi/routes"), 1)

    async def test_cursor_skip_pagination_dedupes_id(self):
        seen_queries = []

        def handler(request):
            params = dict(request.url.params)
            seen_queries.append(params)
            if params.get("skip") == "0":
                body = {"data": [{"ID": "a"}, {"ID": "b"}], "cursor": 91}
            else:
                body = {"data": [{"ID": "b"}, {"ID": "c"}]}
            return httpx.Response(200, json=body, request=request)

        client = self.client(handler)
        result = await client.paginate("/availability", {"source": "united"}, take=10)
        self.assertEqual([row["ID"] for row in result.items], ["a", "b", "c"])
        self.assertEqual(result.pages, 2)
        self.assertEqual(seen_queries[0]["skip"], "0")
        self.assertEqual(seen_queries[1]["skip"], "2")
        self.assertEqual(seen_queries[1]["cursor"], "91")

    async def test_T1a_hasmore_false_stops_after_one_page(self):
        """v1.6 defect 2: Seats.aero returns a cursor even on the FINAL page;
        continuation must key on hasMore, not cursor presence."""
        calls = []

        def handler(request):
            calls.append(dict(request.url.params))
            return httpx.Response(200, json={
                "data": [{"ID": "a"}, {"ID": "b"}],
                "count": 2, "hasMore": False, "cursor": 1784918594,
            }, request=request)

        client = self.client(handler)
        result = await client.paginate("/search", {"origin_airport": "ZRH"}, take=10)
        self.assertEqual(len(calls), 1,
                         "hasMore:false page must not trigger a page-2 fetch")
        self.assertEqual([r["ID"] for r in result.items], ["a", "b"])
        self.assertEqual(result.status, "searched")

    async def test_T1b_midpagination_backoff_returns_partial(self):
        """v1.6 defect 3: page 1 succeeds and its own low-quota header arms
        the backoff; page 2 must not discard page 1 — the real arming code
        runs, no mocked exception."""
        calls = []

        def handler(request):
            calls.append(dict(request.url.params))
            return httpx.Response(200, json={
                "data": [{"ID": "one", "keep": True}],
                "hasMore": True, "cursor": 7,
            }, headers={"X-RateLimit-Remaining": "35"}, request=request)

        client = self.client(handler)   # backoff_below_remaining default 50
        result = await client.paginate("/search", {"origin_airport": "ZRH"}, take=10)
        self.assertEqual(len(calls), 1, "page 2 must stop at the armed backoff")
        self.assertEqual(result.status, "partial")
        self.assertIn("quota", (result.reason or "").lower())
        self.assertEqual([r["ID"] for r in result.items], ["one"],
                         "page-1 items must survive the interruption")
        # a fresh call while armed still raises for page 1 — protection intact
        with self.assertRaises(QuotaBackoff):
            await client.paginate("/search", {"origin_airport": "MUC"},
                                  take=10, force_refresh=True)

    async def test_parser_divides_taxes_once_preserves_local_times_and_unknowns(self):
        united = normalise_availability({
            "ID": "u1", "Source": "united", "Date": "2026-09-16",
            "OriginAirport": "SFO", "DestinationAirport": "FRA",
            "JAvailable": True, "JMileageCost": 88000, "JTotalTaxes": 41400,
            "JRemainingSeats": 4,
            "JTrips": [{"FlightNumbers": ["UA58"], "DepartsAt": "2026-09-16T14:35:00",
                        "ArrivesAt": "2026-09-17T10:20:00", "TotalTaxes": 1290}],
        })[0]
        self.assertEqual(united["total_taxes"], 414.0)
        self.assertEqual(united["trips"][0]["total_taxes"], 12.9)
        self.assertEqual(united["trips"][0]["departs_at"], "2026-09-16T14:35:00")

        turkish = normalise_availability({
            "ID": "t1", "Source": "turkish", "Date": "2026-09-16",
            "OriginAirport": "IST", "DestinationAirport": "SFO",
            "JAvailable": True, "JMileageCost": 63000, "JTotalTaxes": 0,
        })[0]
        self.assertIsNone(turkish["total_taxes"])
        self.assertEqual(turkish["taxes_known"], 0)

        documented = normalise_availability({
            "ID": "nested", "Date": "2026-09-16",
            "Route": {
                "OriginAirport": "SFO", "DestinationAirport": "FRA",
                "Source": "aeroplan",
            },
            "JAvailable": True, "JMileageCost": "70000", "JRemainingSeats": 3,
            "JTrips": [{
                "ID": "trip-1", "MileageCost": 70000, "TotalTaxes": 1290,
                "RemainingSeats": 3, "FlightNumbers": "UA58",
                "AvailabilitySegments": [{
                    "Order": 0, "FlightNumber": "UA58", "FareClass": "I",
                    "AircraftCode": "77W", "DepartsAt": "2026-09-16T14:35:00Z",
                    "ArrivesAt": "2026-09-17T10:20:00Z",
                }],
            }],
        })[0]
        self.assertEqual((documented["source"], documented["origin"], documented["destination"]),
                         ("aeroplan", "SFO", "FRA"))
        self.assertEqual(documented["total_taxes"], 12.9)
        self.assertEqual(documented["trips"][0]["flight_numbers"], "UA58")
        self.assertEqual(documented["trips"][0]["departs_at"],
                         "2026-09-16T14:35:00Z")

    async def test_local_overlay_cpp_group_filter_history_and_mispricing(self):
        conn = self.conn()
        try:
            source_rows = []
            for source, miles, seats, taxes in (
                ("united", 50000, 4, 6.0),
                ("aeroplan", 100000, 3, 80.0),
                ("lufthansa", 100000, 1, 414.0),
                ("turkish", 63000, 5, None),
            ):
                source_rows.append({
                    "source": source, "departure_date": "2026-09-16",
                    "origin": "SFO", "destination": "FRA", "cabin": "J",
                    "mileage_cost": miles, "total_taxes": taxes,
                    "taxes_known": int(taxes is not None), "remaining_seats": seats,
                    "direct": 1, "airlines": "UA", "seatsaero_id": source,
                    "raw_available": 1, "trips": [{
                        "seatsaero_trip_id": f"{source}-ua58",
                        "flight_numbers": "UA58", "carriers": "UA", "stops": 0,
                        "aircraft": "77W", "departs_at": "2026-09-16T14:35:00",
                        "arrives_at": "2026-09-17T10:20:00", "fare_class": "I",
                        "mileage_cost": miles, "total_taxes": taxes,
                        "taxes_known": int(taxes is not None), "remaining_seats": seats,
                    }],
                })
            snap1 = create_award_snapshot(conn, [row["source"] for row in source_rows])
            store_awards(
                conn, source_rows, sources=[row["source"] for row in source_rows],
                snapshot_id=snap1,
                scopes=[{"source": row["source"], "origin": "SFO", "destination": "FRA",
                         "cabin": "J", "scope_kind": "search"} for row in source_rows],
            )
            set_cash_fare(conn, "UA58", "2026-09-16", "J", 4000)

            overlay = award_overlay(conn, "2026-09-16", "SFO", "FRA", party_size=2)
            self.assertEqual(overlay["hidden_by_party_size"], 1)
            self.assertEqual(len(overlay["rows"]), 3)
            self.assertTrue(overlay["rows"][0]["recommended"])
            self.assertFalse(next(row for row in overlay["rows"]
                                  if row["source"] == "turkish")["recommended"])

            pricing = award_pricing(
                conn, "2026-09-16", "SFO", "FRA", "J", flight_number="UA58"
            )
            united = next(row for row in pricing["rows"] if row["source"] == "united")
            self.assertEqual(united["total_taxes"], 6.0)  # not divided a second time
            self.assertAlmostEqual(united["cpp"], 7.988, places=3)
            self.assertIsNone(next(row for row in pricing["rows"]
                                   if row["source"] == "turkish")["cpp"])

            mispriced = detect_mispricing(conn)
            self.assertEqual([row["source"] for row in mispriced], ["united"])
            self.assertEqual(mispriced[0]["programs_sampled"], 3)

            snap2 = create_award_snapshot(conn, ["united"])
            store_awards(
                conn, [], sources=["united"], snapshot_id=snap2,
                scopes=[{"source": "united", "origin": "SFO", "destination": "FRA",
                         "cabin": "J", "scope_kind": "search"}],
            )
            history = award_history(conn, "united", "SFO", "FRA", "J")
            self.assertEqual([cell["seats"] for cell in history["cells"]], [4, 0])
        finally:
            conn.close()

    async def test_origin_arbitrage_is_two_calls_and_uses_comma_origins(self):
        requests = []

        def handler(request):
            requests.append(request)
            if request.url.path.endswith("destinations"):
                body = {"data": [
                    {"OriginAirport": "LIS", "JMileageCost": 50000},
                    {"OriginAirport": "WAW", "JMileageCost": 60000},
                    {"OriginAirport": "JFK", "JMileageCost": 10000},
                ]}
            else:
                body = {"data": [{
                    "ID": "lis", "Source": "united", "Date": "2026-09-16",
                    "OriginAirport": "LIS", "DestinationAirport": "SFO",
                    "JAvailable": True, "JMileageCost": 50000,
                    "JTotalTaxes": 1290, "JRemainingSeats": 2,
                }]}
            return httpx.Response(200, json=body, request=request)

        client = self.client(handler)
        conn = self.conn()
        try:
            conn.executemany(
                "INSERT OR REPLACE INTO ref_airports(iata,country) VALUES (?,?)",
                [("LIS", "Portugal"), ("WAW", "Poland"), ("JFK", "United States")],
            )
            conn.commit()
            result = await origin_arbitrage(
                client, conn, destination="SFO", start_date="2026-09-16"
            )
            self.assertEqual(result["network_calls"], 2)
            self.assertEqual(len(requests), 2)
            self.assertEqual(dict(requests[1].url.params)["origin_airport"], "LIS,WAW")
            self.assertEqual(result["rows"][0]["total_taxes"], 12.9)
        finally:
            conn.close()

    async def test_disabled_and_low_quota_are_controlled(self):
        disabled = self.client(lambda request: None, api_key="")
        self.assertFalse(disabled.status()["enabled"])
        with self.assertRaises(SeatsAeroDisabled):
            await disabled.get_json("/search")

        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(
                200, json={"data": []}, headers={"X-RateLimit-Remaining": "49"},
                request=request,
            )

        client = self.client(handler)
        await client.get_json("/search", {"origin_airport": "SFO"}, force_refresh=True)
        with self.assertRaises(QuotaBackoff):
            await client.get_json("/routes", {"source": "united"}, force_refresh=True)
        self.assertEqual(len(calls), 1)

    async def test_exact_flight_fallback_does_not_match_ua580(self):
        conn = self.conn()
        try:
            conn.execute(
                "INSERT INTO trips(id,name,start_date,end_date,party_size) "
                "VALUES (1,'Frankfurt','2026-09-16','2026-09-20',2)"
            )
            conn.execute(
                "INSERT INTO bookings(id,trip_id,total_paid,currency,confirmation) "
                "VALUES (1,1,1200,'USD','ABC123')"
            )
            conn.execute(
                "INSERT INTO segments "
                "(id,booking_id,seq,departure_date,flight_number,operating_carrier,"
                "origin,destination,upgrade_status,upgrade_target_class) "
                "VALUES (1,1,1,'2026-09-16','UA58','UA','SFO','FRA','waitlisted','PZ')"
            )
            conn.execute(
                "INSERT INTO assets "
                "(program_code,kind,label,program,amount,unit,updated_at) "
                "VALUES ('aeroplan','miles','Aeroplan','aeroplan',80000,'miles','2026-07-21')"
            )
            conn.commit()
            rows = []
            for source, flight, miles in (
                ("united", "UA580", 40000), ("aeroplan", "UA58", 70000),
            ):
                rows.append({
                    "source": source, "departure_date": "2026-09-16",
                    "origin": "SFO", "destination": "FRA", "cabin": "J",
                    "mileage_cost": miles, "total_taxes": 12.9, "taxes_known": 1,
                    "remaining_seats": 2, "direct": 1, "airlines": "UA",
                    "seatsaero_id": source, "raw_available": 1,
                    "trips": [{
                        "seatsaero_trip_id": f"{source}-{flight}",
                        "flight_numbers": flight, "carriers": "UA", "stops": 0,
                        "mileage_cost": miles, "total_taxes": 12.9,
                        "taxes_known": 1, "remaining_seats": 2,
                    }],
                })
            store_awards(
                conn, rows, sources=["united", "aeroplan"],
                scopes=[
                    {"source": source, "origin": "SFO", "destination": "FRA",
                     "cabin": "J", "date_from": "2026-09-16",
                     "date_to": "2026-09-16", "scope_kind": "search"}
                    for source in ("united", "aeroplan")
                ],
            )
            fallbacks = booked_segment_fallbacks(conn)
            self.assertEqual(len(fallbacks), 1)
            self.assertEqual([row["source"] for row in fallbacks[0]["awards"]],
                             ["aeroplan"])
            # v1.2 removed the balance-only booking verdict from award rows
            self.assertNotIn("balance", fallbacks[0]["awards"][0])
            self.assertNotIn("reachable", fallbacks[0]["awards"][0])
            self.assertEqual(fallbacks[0]["credit_return"], 1200)
        finally:
            conn.close()

    async def test_sweep_exact_scope_renders_zero_but_unrelated_scope_is_gap(self):
        conn = self.conn()
        try:
            lis_row = {
                "source": "united", "departure_date": "2026-09-16",
                "origin": "LIS", "destination": "SFO", "cabin": "J",
                "mileage_cost": 70000, "total_taxes": 12.9, "taxes_known": 1,
                "remaining_seats": 2, "raw_available": 1, "trips": [],
            }
            first = create_award_snapshot(conn, ["united"])
            store_awards(
                conn, [lis_row], sources=["united"], snapshot_id=first,
                scopes=[{"source": "united", "origin": "LIS", "destination": "SFO",
                         "cabin": "J", "scope_kind": "availability"}],
            )
            unrelated = create_award_snapshot(conn, ["united"])
            store_awards(
                conn, [], sources=["united"], snapshot_id=unrelated,
                scopes=[{"source": "united", "origin": "WAW", "destination": "SFO",
                         "cabin": "J", "scope_kind": "availability"}],
            )
            absent = create_award_snapshot(conn, ["united"])
            store_awards(
                conn, [], sources=["united"], snapshot_id=absent,
                scopes=[{"source": "united", "origin": "LIS", "destination": "SFO",
                         "cabin": "J", "scope_kind": "availability"}],
            )
            history = award_history(conn, "united", "LIS", "SFO", "J")
            self.assertEqual([cell["snapshot_id"] for cell in history["cells"]],
                             [first, absent])
            self.assertEqual([cell["seats"] for cell in history["cells"]], [2, 0])
        finally:
            conn.close()

    async def test_scheduler_skipped_runs_do_not_suppress_newly_enabled_key(self):
        disabled = self.client(lambda request: None, api_key="")
        conn = self.conn()
        try:
            first = await run_scheduled_award_cycle(
                disabled, conn,
                ["united", "lufthansa", "aeroplan", "turkish", "singapore", "lifemiles"],
                Path("config/sweeps.json"),
            )
            self.assertEqual(first["daily"]["state"], "skipped")
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM snapshots WHERE source='seatsaero_api'"
            ).fetchone()[0], 0)

            calls = []

            def handler(request):
                calls.append(request.url.path)
                return httpx.Response(
                    200, json={"data": []},
                    headers={"X-RateLimit-Remaining": "900"}, request=request,
                )

            enabled = self.client(handler)
            second = await run_scheduled_award_cycle(
                enabled, conn,
                ["united", "lufthansa", "aeroplan", "turkish", "singapore", "lifemiles"],
                Path("config/sweeps.json"),
            )
            self.assertIn("daily", second)
            self.assertEqual(second["daily"]["state"], "succeeded")
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM snapshots WHERE source='seatsaero_api'"
            ).fetchone()[0], 1)
            self.assertEqual(calls.count("/partnerapi/availability"), 6)
        finally:
            conn.close()

    async def test_personal_cpp_boundaries(self):
        self.assertEqual(personal_cpp_tone(1.199, 2.0), "neg")
        self.assertEqual(personal_cpp_tone(1.2, 2.0), "dim")
        self.assertEqual(personal_cpp_tone(2.0, 2.0), "text")
        self.assertEqual(personal_cpp_tone(3.2, 2.0), "text")
        self.assertEqual(personal_cpp_tone(3.201, 2.0), "pos")

    async def test_frontend_contract_paths_exist(self):
        methods_by_path = {
            route.path: route.methods for route in router.routes if hasattr(route, "methods")
        }
        self.assertIn("GET", methods_by_path["/api/awards/status"])
        self.assertIn("GET", methods_by_path["/api/awards/overlay"])
        self.assertIn("POST", methods_by_path["/api/awards/search"])
        cash_methods = [
            route.methods for route in router.routes
            if getattr(route, "path", None) == "/api/awards/cash-fare"
        ]
        self.assertEqual({method for methods in cash_methods for method in methods}, {"GET", "PUT"})
        from app.main import app
        mounted = set(app.openapi()["paths"])
        self.assertIn("/api/awards/search", mounted)


if __name__ == "__main__":
    unittest.main()
