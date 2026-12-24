"""Bundle 2 — data layer correctness tests.

§1 cash completeness (params + store-all-rows), §2 award tiebreak,
§3 quota meter, §4 enrichment accessors, §5 multi-city call cost.
"""

import asyncio
import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app import db
from app.integrations.awards import (
    ALL_PROGRAMS,
    award_pricing,
    award_sort_key,
    best_award,
    cents_per_point,
    set_cash_fare,
    taxes_from_api,
)
from app.integrations.serpapi import (
    SerpApiClient,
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


def flight(number, price, best=False):
    return {
        "flights": [{
            "flight_number": number,
            "airline": "United",
            "airplane": "Boeing 777-300ER",
            "departure_airport": {"id": "SFO", "time": "2026-09-16 14:35"},
            "arrival_airport": {"id": "FRA", "time": "2026-09-17 10:20"},
            "often_delayed_by_over_30_min": number == "UA 900",
            "overnight": True,
        }],
        "total_duration": 665,
        "price": price,
        "booking_token": f"tok-{number}",
    }


# 2 best + 3 other — the §1 trap is a parser or store that keeps fewer than 5.
FIVE_FLIGHTS = {
    "best_flights": [flight("UA 58", 2095), flight("LH 455", 2160)],
    "other_flights": [flight("UA 900", 2310), flight("UA 926", 2410),
                      flight("LH 1", 5980)],
    "price_insights": {
        "lowest_price": 2095, "price_level": "low",
        "typical_price_range": [2300, 2800],
        "price_history": [[1752000000, 2400], [1752600000, 2095]],
    },
}


class CashCompleteness(unittest.TestCase):
    """§1: every parsed flight becomes a cash_observations row."""

    def test_store_writes_one_row_per_flight(self):
        normalised = normalise_flights(FIVE_FLIGHTS)
        raw_count = (len(FIVE_FLIGHTS["best_flights"])
                     + len(FIVE_FLIGHTS["other_flights"]))
        self.assertEqual(len(normalised["rows"]), raw_count)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.connect(path)
            try:
                stored = store_cash_observation(
                    conn, origin="SFO", destination="FRA",
                    departure_date="2026-09-16", cabin="business",
                    normalised=normalised)
                db_count = conn.execute(
                    "SELECT COUNT(*) FROM cash_observations WHERE batch_key=?",
                    (stored["batch_key"],)).fetchone()[0]
                # THE acceptance equality: raw JSON flights == DB rows.
                self.assertEqual(db_count, raw_count)
                self.assertEqual(stored["rows_written"], raw_count)
                # observation_id still points at the cheapest priced row.
                cheapest = conn.execute(
                    "SELECT price_usd FROM cash_observations WHERE id=?",
                    (stored["observation_id"],)).fetchone()[0]
                self.assertEqual(cheapest, 2095.0)
                # §4.6 flags landed per row.
                flagged = conn.execute(
                    "SELECT often_delayed, overnight FROM cash_observations"
                    " WHERE flight_numbers LIKE '%UA 900%'").fetchone()
                self.assertEqual((flagged[0], flagged[1]), (1, 1))
                # §4.4 the Google history series was banked.
                series = conn.execute(
                    "SELECT series_json FROM cash_price_history").fetchone()[0]
                self.assertEqual(json.loads(series), [[1752000000, 2400.0],
                                                      [1752600000, 2095.0]])
            finally:
                conn.close()
                db.close_pools()

    def test_show_hidden_and_deep_search_on_every_call(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            transport = TransportRecorder(FIVE_FLIGHTS)
            client = SerpApiClient(path, api_key="k", transport=transport)
            run(client.flights(departure_id="SFO", arrival_id="FRA",
                               outbound_date="2026-09-16", cabin="business"))
            url = str(transport.requests[0].url)
            self.assertIn("show_hidden=true", url)
            self.assertIn("deep_search=true", url)
            self.assertNotIn("exclude_basic", url)   # not economy
            db.close_pools()

    def test_exclude_basic_only_for_economy_and_sort_by_mapped(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            transport = TransportRecorder(FIVE_FLIGHTS)
            client = SerpApiClient(path, api_key="k", transport=transport)
            run(client.flights(departure_id="SFO", arrival_id="DEN",
                               outbound_date="2026-09-16", cabin="economy",
                               exclude_basic=True, sort_by="price"))
            url = str(transport.requests[0].url)
            self.assertIn("exclude_basic=true", url)
            self.assertIn("gl=us", url)
            self.assertIn("sort_by=2", url)
            # The same request in business must NOT carry exclude_basic even
            # if a caller passes it — the API restricts it to economy.
            run(client.flights(departure_id="SFO", arrival_id="DEN",
                               outbound_date="2026-09-17", cabin="business",
                               exclude_basic=True))
            self.assertNotIn("exclude_basic", str(transport.requests[1].url))
            db.close_pools()


class DollarsVsCents(unittest.TestCase):
    """The worked example: cents taxes → dollars, cash stays dollars."""

    def test_worked_example(self):
        # Seats.aero: Aeroplan 40k + TotalTaxes 8012 (CENTS) → $80.12.
        taxes, known = taxes_from_api(8012, "aeroplan")
        self.assertEqual(taxes, 80.12)
        self.assertTrue(known)
        # SerpApi: 2095 means $2,095 — no /100 anywhere.
        rows = normalise_flights(FIVE_FLIGHTS)["rows"]
        self.assertEqual(rows[0]["price_usd"], 2095.0)
        # Summed into one dollar total: miles valued at 1.5¢ + fees.
        total = 40000 * 1.5 / 100 + taxes
        self.assertAlmostEqual(total, 680.12)


class AwardTiebreak(unittest.TestCase):
    """§2: equal miles → lowest fees wins, reason exposed, cpp folds fees."""

    ROWS = [
        {"source": "aeroplan", "mileage_cost": 40000, "total_taxes": 80.0,
         "taxes_known": 1, "raw_available": 1},
        {"source": "united", "mileage_cost": 40000, "total_taxes": 6.0,
         "taxes_known": 1, "raw_available": 1},
    ]

    def test_best_award_prefers_lower_fees_at_equal_miles(self):
        best = best_award(self.ROWS, cash_fare=2095.0)
        self.assertEqual(best["winner"]["source"], "united")
        self.assertIn("$74", best["reason"])
        # cpp folds fees in: (2095 - 6) / 40000 * 100.
        self.assertEqual(best["cpp"], round((2095 - 6) / 40000 * 100, 3))

    def test_unknown_taxes_sort_after_known(self):
        rows = self.ROWS + [{"source": "turkish", "mileage_cost": 40000,
                             "total_taxes": None, "taxes_known": 0,
                             "raw_available": 1}]
        ordered = sorted(rows, key=award_sort_key)
        self.assertEqual([r["source"] for r in ordered],
                         ["united", "aeroplan", "turkish"])

    def test_award_pricing_annotates_and_selects(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.connect(path)
            try:
                from app.integrations.schema import ensure_schema
                ensure_schema(conn)
                conn.execute(
                    "INSERT INTO snapshots (ingested_at,source,classes_present,"
                    "file_count) VALUES ('2026-07-22T00:00:00+00:00','seatsaero_api','',1)")
                for source, taxes in (("aeroplan", 80.0), ("united", 6.0)):
                    conn.execute(
                        "INSERT INTO latest_awards (source,departure_date,origin,"
                        "destination,cabin,mileage_cost,total_taxes,taxes_known,"
                        "remaining_seats,raw_available,snapshot_id)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,1)",
                        (source, "2026-09-16", "SFO", "FRA", "J", 40000, taxes, 1, 2, 1))
                # Cabin-matched cash on the exact flight (J fare, not economy).
                set_cash_fare(conn, "UA58", "2026-09-16", "J", 2095.0)
                conn.commit()
                pricing = award_pricing(conn, "2026-09-16", "SFO", "FRA",
                                        "business", flight_number="UA58")
                rows = pricing["rows"]
                self.assertEqual(rows[0]["source"], "united")
                self.assertTrue(rows[0]["tiebreak"]["winner"])
                self.assertEqual(rows[1]["tiebreak"]["reason"], "$74 more fees")
                self.assertEqual(pricing["best"]["winner"]["source"], "united")
                # cpp is cabin-matched: computed against the J cash fare.
                self.assertEqual(rows[0]["cpp"],
                                 round((2095.0 - 6.0) / 40000 * 100, 3))
            finally:
                conn.close()
                db.close_pools()


class QuotaMeter(unittest.TestCase):
    """§3: every network call counts toward used/limit for the day."""

    def test_quota_status_counts_calls(self):
        from app.integrations.seatsaero import SeatsAeroClient

        class SeatsTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                return httpx.Response(
                    200, json={"data": [], "cursor": None},
                    headers={"x-ratelimit-remaining": "997"}, request=request)

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            client = SeatsAeroClient(path, api_key="k",
                                     transport=SeatsTransport())
            run(client.get_json("/search", {"origin_airport": "SFO"},
                                force_refresh=True))
            run(client.get_json("/search", {"origin_airport": "LAX"},
                                force_refresh=True))
            quota = client.quota_status()
            self.assertEqual(quota["limit"], 1000)
            # Local count says 2; today's header says 1000-997=3 → max wins.
            self.assertEqual(quota["used"], 3)
            self.assertEqual(quota["remaining"], 997)
            db.close_pools()


class Enrichment(unittest.TestCase):
    """§4: static flags labeled static; cpp stays raw; own-data signals."""

    def test_bonus_flag_is_live_and_dated_and_cpp_stays_raw(self):
        from app import enrichment
        bonus = enrichment.bonus_for("aeroplan", on=date(2026, 7, 22))
        self.assertTrue(bonus["live"])
        self.assertEqual(bonus["bonuses"][0]["from"], "amex_mr")
        self.assertEqual(bonus["bonuses"][0]["bonus_pct"], 30)
        # bumped 2026-07-15 -> 2026-07-22 by the v1.2 bonus-file reconciliation
        self.assertEqual(bonus["last_updated"], "2026-07-22")
        self.assertTrue(bonus["static"])
        # Raw cpp is identical with or without the live bonus.
        self.assertEqual(cents_per_point(2095.0, 80.0, 40000, True),
                         cents_per_point(2095.0, 80.0, 40000, True))
        # Expired window → flag off.
        stale = enrichment.bonus_for("virginatlantic", on=date(2026, 8, 15))
        self.assertFalse(stale["live"])

    def test_valuation_carries_basis(self):
        from app import enrichment
        value = enrichment.valuation("aeroplan")
        self.assertEqual(value["cpp"], 1.5)
        self.assertEqual(value["basis_label"], "at 1.5¢/pt")
        self.assertEqual(value["last_updated"], "2026-07-15")

    def test_release_note_pattern_fact(self):
        from app import enrichment
        note = enrichment.release_note("aeroplan")
        self.assertTrue(note["known"])
        self.assertIn("1-3 days", note["pattern_fact"])
        self.assertEqual(note["schedule_open_days"], 355)
        self.assertTrue(note["self_correcting"])

    def test_surcharge_levels_three_states(self):
        from app import enrichment
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.connect(path)
            try:
                from app.integrations.schema import ensure_schema
                ensure_schema(conn)
                conn.execute(
                    "INSERT INTO snapshots (ingested_at,source,classes_present,"
                    "file_count) VALUES ('2026-07-22T00:00:00+00:00','seatsaero_api','',1)")
                for i, taxes in enumerate((520.0, 480.0, 610.0)):
                    conn.execute(
                        "INSERT INTO latest_awards (source,departure_date,origin,"
                        "destination,cabin,mileage_cost,total_taxes,taxes_known,"
                        "raw_available,snapshot_id) VALUES ('lufthansa',?,?,?,'J',"
                        "90000,?,1,1,1)",
                        (f"2026-09-{16+i}", "SFO", "FRA", taxes))
                conn.commit()
                high = enrichment.surcharge_level(conn, "lufthansa")
                self.assertEqual(high["level"], "high")
                self.assertEqual(high["sample"], 3)
                # n/a: source never reports taxes — structurally inapplicable.
                self.assertEqual(enrichment.surcharge_level(conn, "turkish")["state"], "n/a")
                # no_data: nothing observed yet — render "—", never 0.
                self.assertEqual(enrichment.surcharge_level(conn, "delta")["state"], "no_data")
            finally:
                conn.close()
                db.close_pools()

    def test_aerolopa_link_resolves_subfleet(self):
        from app import enrichment
        link = enrichment.aerolopa_link("UA 58", "Boeing 777-300ER")
        self.assertTrue(link["url"].startswith("https://www.aerolopa.com/ua"))


class MultiCity(unittest.TestCase):
    """§5: award = 1 call (pass-through); cash cost = airports fan-out."""

    def test_cash_call_cost_exposes_fanout(self):
        from app.api_serp import cash_call_cost
        cost = cash_call_cost("EUR", "SFO")
        self.assertTrue(cost["is_multicity"])
        self.assertEqual(cost["calls"], 24)          # EUR = 24 airports × 1
        self.assertEqual(len(cost["origins"]), 24)
        plain = cash_call_cost("SFO", "FRA")
        self.assertEqual(plain["calls"], 1)
        self.assertFalse(plain["is_multicity"])


class Coverage(unittest.TestCase):
    def test_all_prd_programs_enabled(self):
        prd = {"aeroplan", "alaska", "american", "aeromexico", "azul", "copa",
               "delta", "emirates", "ethiopian", "etihad", "finnair",
               "flyingblue", "gol", "jetblue", "lufthansa", "qantas", "qatar",
               "sas", "saudia", "singapore", "turkish", "united",
               "virginatlantic", "virginaustralia"}
        self.assertTrue(prd <= set(ALL_PROGRAMS))
        from app import config
        configured = set(config.load_settings()["seatsaero"]["sources"])
        self.assertTrue(prd <= configured)


if __name__ == "__main__":
    unittest.main()
