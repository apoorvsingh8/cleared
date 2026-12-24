"""SerpApi client + watch/alert tests, centred on the silent-failure traps:

- cash prices are DOLLARS and must never be divided by 100 (rule 11)
- Seats.aero taxes remain cents and are divided exactly once (rule 11)
- deep_search=true is forced on every Flights call (rule 12)
- deal discount fields are optional; absent stays None (rule 13)
- price_insights absent → None, not fabricated (rule 15)
(rule 14 — regions never in a route field — now lives in the shared local
resolver; see tests/test_bundle5_lookup.py)
- alerts fire once per crossing (Watching acceptance)
"""

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app import db
from app.integrations.awards import taxes_from_api
from app.integrations.serpapi import (
    SerpApiClient,
    SerpApiDisabled,
    normalise_deals,
    normalise_flights,
    store_cash_observation,
)


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class TransportRecorder(httpx.AsyncBaseTransport):
    def __init__(self, payload):
        self.payload = payload
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append(request)
        return httpx.Response(200, json=self.payload, request=request)


FLIGHTS_PAYLOAD = {
    "best_flights": [{
        "flights": [{
            "flight_number": "UA 58",
            "airline": "United",
            "airplane": "Boeing 777-300ER",
            "departure_airport": {"id": "SFO", "time": "2026-09-16 14:35"},
            "arrival_airport": {"id": "FRA", "time": "2026-09-17 10:20"},
        }],
        "total_duration": 665,
        "price": 2095,           # DOLLARS: $2,095 — the trap value
        "booking_token": "tok123",
    }],
    "other_flights": [],
    "price_insights": {
        "lowest_price": 2095,
        "price_level": "low",
        "typical_price_range": [2300, 2800],
    },
}


class DollarsNotCents(unittest.TestCase):
    """Rule 11 — the two opposite conventions, both directions."""

    def test_cash_price_is_stored_as_dollars_verbatim(self):
        normalised = normalise_flights(FLIGHTS_PAYLOAD)
        self.assertEqual(normalised["rows"][0]["price_usd"], 2095.0)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.connect(path)
            try:
                store_cash_observation(
                    conn, origin="SFO", destination="FRA",
                    departure_date="2026-09-16", cabin="business",
                    normalised=normalised)
                row = conn.execute("SELECT * FROM cash_observations").fetchone()
                # 2095 in → 2095.0 stored. 20.95 here would be the /100 bug.
                self.assertEqual(row["price_usd"], 2095.0)
                self.assertEqual(row["price_level"], "low")
                self.assertEqual(row["typical_low"], 2300.0)
                self.assertEqual(row["typical_high"], 2800.0)
            finally:
                conn.close()
                db.close_pools()

    def test_seatsaero_taxes_are_cents_divided_once(self):
        dollars, known = taxes_from_api(14170, "aeroplan")
        self.assertEqual(dollars, 141.70)
        self.assertTrue(known)
        # Turkish serialises literal 0 — that is unknown, not free.
        dollars, known = taxes_from_api(0, "turkish")
        self.assertIsNone(dollars)
        self.assertFalse(known)
        # United's real zero-tax award stays a real zero.
        dollars, known = taxes_from_api(0, "united")
        self.assertEqual(dollars, 0.0)
        self.assertTrue(known)


class DeepSearchForced(unittest.TestCase):
    """Rule 12 — deep_search=true on every Flights call, including links."""

    def _client(self, transport):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            client = SerpApiClient(path, api_key="k", transport=transport)
            yield client

    def test_flights_call_carries_deep_search(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            transport = TransportRecorder(FLIGHTS_PAYLOAD)
            client = SerpApiClient(path, api_key="k", transport=transport)
            run(client.flights(departure_id="SFO", arrival_id="FRA",
                               outbound_date="2026-09-16", cabin="business"))
            url = str(transport.requests[0].url)
            self.assertIn("deep_search=true", url)
            self.assertIn("travel_class=3", url)
            self.assertIn("type=2", url)
            db.close_pools()

    def test_follow_link_reasserts_deep_search_and_strips_foreign_hosts(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            transport = TransportRecorder(FLIGHTS_PAYLOAD)
            client = SerpApiClient(path, api_key="k", transport=transport)
            link = ("https://serpapi.com/search?engine=google_flights"
                    "&departure_id=SFO&arrival_id=LIS&outbound_date=2026-10-01")
            run(client.follow_link(link))
            self.assertIn("deep_search=true", str(transport.requests[0].url))
            with self.assertRaises(ValueError):
                run(client.follow_link("https://evil.example/search?x=1"))
            db.close_pools()

    def test_disabled_client_raises_not_fabricates(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            client = SerpApiClient(path, api_key="")
            with self.assertRaises(SerpApiDisabled):
                run(client.flights(departure_id="SFO", arrival_id="FRA",
                                   outbound_date="2026-09-16"))
            db.close_pools()


class DealsOptionalFields(unittest.TestCase):
    """Rule 13 — discount/average render only when present."""

    def test_absent_discount_stays_none(self):
        deals = normalise_deals({"deals": [
            {"destination": {"id": "LIS", "name": "Lisbon"}, "price": 412,
             "average_price": 1290, "discount_percentage": 68,
             "serpapi_flight_link": "https://serpapi.com/search?deep_search=true"},
            {"destination": {"id": "NRT", "name": "Tokyo"}, "price": 780},
        ]})
        self.assertEqual(deals[0]["discount_pct"], 68)
        self.assertEqual(deals[0]["average_price_usd"], 1290.0)
        self.assertIsNone(deals[1]["discount_pct"])
        self.assertIsNone(deals[1]["average_price_usd"])
        # Prices remain dollars.
        self.assertEqual(deals[0]["price_usd"], 412.0)


class PriceInsightsAbsent(unittest.TestCase):
    """Rule 15 — absent price_insights degrades to hidden, not fabricated."""

    def test_missing_insights_is_none(self):
        payload = {k: v for k, v in FLIGHTS_PAYLOAD.items()
                   if k != "price_insights"}
        self.assertIsNone(normalise_flights(payload)["price_insights"])


class AlertCrossings(unittest.TestCase):
    """Alerts fire once per crossing and refire only after clearing."""

    def test_once_per_crossing(self):
        from app.api_serp import _evaluate_alert
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.connect(path)
            try:
                conn.execute(
                    "INSERT INTO watches (id, origin, destination, cabin,"
                    " cash_alert_below, created_at) VALUES"
                    " (1,'SFO','FRA','business',2000,'2026-07-21')")
                conn.commit()
                watch = dict(conn.execute(
                    "SELECT * FROM watches WHERE id=1").fetchone())

                def fired():
                    return conn.execute(
                        "SELECT COUNT(*) FROM watch_alerts").fetchone()[0]

                # Below threshold twice: exactly one alert.
                _evaluate_alert(conn, watch, "cash_below", 2000, 1900, True)
                _evaluate_alert(conn, watch, "cash_below", 2000, 1850, True)
                self.assertEqual(fired(), 1)
                # Back above: the open alert clears; still one row.
                _evaluate_alert(conn, watch, "cash_below", 2000, 2100, False)
                self.assertEqual(fired(), 1)
                self.assertIsNotNone(conn.execute(
                    "SELECT cleared_at FROM watch_alerts").fetchone()[0])
                # A second crossing fires a second alert.
                _evaluate_alert(conn, watch, "cash_below", 2000, 1950, True)
                self.assertEqual(fired(), 2)
            finally:
                conn.close()
                db.close_pools()


class SlowTransport(httpx.AsyncBaseTransport):
    """Holds every response until released, so requests genuinely overlap."""

    def __init__(self, payload):
        self.payload = payload
        self.requests = []
        self.release = asyncio.Event()

    async def handle_async_request(self, request):
        self.requests.append(request)
        await self.release.wait()
        return httpx.Response(200, json=self.payload, request=request)


class InflightCoalescing(unittest.TestCase):
    """v1.4 item 4 — one user action (Refresh + other-currency) must fire
    ONE provider call, and the dedupe must never weaken force_refresh
    (decision 73: request coalescing, not a time-based cache)."""

    def test_concurrent_identical_forced_calls_share_one_fetch(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            transport = SlowTransport(FLIGHTS_PAYLOAD)
            client = SerpApiClient(path, api_key="k", transport=transport)

            async def scenario():
                kwargs = dict(departure_id="SFO", arrival_id="FRA",
                              outbound_date="2026-09-16", cabin="business",
                              force_refresh=True)
                first = asyncio.ensure_future(client.flights(**kwargs))
                await asyncio.sleep(0)          # first call reaches the wire
                second = asyncio.ensure_future(client.flights(**kwargs))
                await asyncio.sleep(0)
                transport.release.set()
                return await asyncio.gather(first, second)

            (p1, hit1), (p2, hit2) = run(scenario())
            self.assertEqual(len(transport.requests), 1,
                             "overlapping identical calls must share one fetch")
            self.assertEqual(client.network_calls, 1)
            self.assertFalse(hit1)
            self.assertTrue(hit2, "the joiner consumed the first's result")
            self.assertEqual(p1["price_insights"], p2["price_insights"])
            db.close_pools()

    def test_subsequent_forced_refresh_fires_its_own_call(self):
        """★ decision 73 guard: after the first fetch completes, a separate
        forced refresh must hit the network again — never a cached result."""
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            transport = TransportRecorder(FLIGHTS_PAYLOAD)
            client = SerpApiClient(path, api_key="k", transport=transport)
            kwargs = dict(departure_id="SFO", arrival_id="FRA",
                          outbound_date="2026-09-16", cabin="business",
                          force_refresh=True)
            _, hit1 = run(client.flights(**kwargs))
            _, hit2 = run(client.flights(**kwargs))     # the nightly re-price path
            self.assertEqual(len(transport.requests), 2,
                             "sequential forced refreshes are separate actions"
                             " and must each fire")
            self.assertFalse(hit1)
            self.assertFalse(hit2)
            # Unforced afterwards: the durable cache answers, no third call.
            _, hit3 = run(client.flights(departure_id="SFO", arrival_id="FRA",
                                         outbound_date="2026-09-16",
                                         cabin="business"))
            self.assertTrue(hit3)
            self.assertEqual(len(transport.requests), 2)
            db.close_pools()


class FailingTransport(httpx.AsyncBaseTransport):
    """Deterministic provider failure — v1.5 item 4 forbids relying on the
    provider happening to be exhausted to exercise the failure path."""

    def __init__(self, status=429, body=None):
        self.status = status
        self.body = body if body is not None else {"error": "rate limited"}
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body, request=request)


class FailurePathRedaction(unittest.TestCase):
    """v1.5 item 4 — the credential leak lived exclusively in the FAILURE
    path, which the freeze QA's success-only L1-C5 never forced. SerpApi
    authenticates by query param, so an un-redacted error quotes the key."""

    KEY = ("leak-canary-" + "0123456789abcdef" * 2)

    def test_failed_call_error_string_has_no_key(self):
        """The constructed error: key absent, diagnostic intact."""
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            client = SerpApiClient(path, api_key=self.KEY,
                                   transport=FailingTransport(429))
            with self.assertRaises(httpx.HTTPStatusError) as ctx:
                run(client.flights(departure_id="SFO", arrival_id="FRA",
                                   outbound_date="2026-09-16",
                                   cabin="business", force_refresh=True))
            text = str(ctx.exception)
            self.assertNotIn(self.KEY, text, "full key in error string")
            self.assertNotIn(self.KEY[:12], text, "key prefix in error string")
            self.assertIn("api_key=***", text, "redaction marker missing")
            # the diagnostic survives: status, engine, route, date
            for token in ("429", "google_flights", "SFO", "FRA", "2026-09-16"):
                self.assertIn(token, text, f"diagnostic lost: {token}")
            db.close_pools()

    def test_provider_error_payload_is_scrubbed(self):
        """A 200 body whose error text echoes the key (request-echo class)
        must be scrubbed at the same choke point."""
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            body = {"error": f"bad request for api_key={self.KEY}"}
            client = SerpApiClient(path, api_key=self.KEY,
                                   transport=FailingTransport(200, body))
            with self.assertRaises(httpx.HTTPStatusError) as ctx:
                run(client.flights(departure_id="SFO", arrival_id="FRA",
                                   outbound_date="2026-09-16",
                                   cabin="business", force_refresh=True))
            self.assertNotIn(self.KEY, str(ctx.exception))
            self.assertIn("***", str(ctx.exception))
            db.close_pools()

    def test_reprice_failure_chain_persists_and_returns_no_key(self):
        """★ The observed v1.4 leak, end to end: a failing reprice must keep
        the key out of (1) the outcome the API returns, (2) EVERYTHING the
        DB persists, and (3) every log line emitted on the way."""
        import asyncio as _asyncio
        from app.api_serp import reprice_watch
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.connect(path)
            try:
                conn.execute(
                    "INSERT INTO watches (id, origin, destination, cabin,"
                    " departure_date, tracked_axes, created_at) VALUES"
                    " (1,'SFO','FRA','business','2026-09-16',"
                    " '[\"cash\"]','2026-07-24')")
                conn.commit()
                watch = dict(conn.execute(
                    "SELECT * FROM watches WHERE id=1").fetchone())
                serp = SerpApiClient(path, api_key=self.KEY,
                                     transport=FailingTransport(429))
                with self.assertLogs(level="DEBUG") as captured:
                    outcome = _asyncio.new_event_loop().run_until_complete(
                        reprice_watch(conn, watch, serp, None, [],
                                      note="v15 failure-path", axes=["cash"]))
                # (1) the outcome dict IS the API response's payload
                blob = json.dumps(outcome)
                self.assertIn("429", blob, "failure not surfaced at all")
                self.assertNotIn(self.KEY, blob, "key in the API outcome")
                # (2) nothing persisted anywhere in the DB carries it
                dump = "\n".join(conn.iterdump())
                self.assertNotIn(self.KEY, dump, "key persisted to the DB")
                # (3) no log line emitted during the failure carries it
                logged = "\n".join(captured.output)
                self.assertNotIn(self.KEY, logged, "key in a log line")
            finally:
                conn.close()
                db.close_pools()


if __name__ == "__main__":
    unittest.main()
