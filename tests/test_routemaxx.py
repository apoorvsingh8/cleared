"""RouteMaxx invariants.

The load-bearing rules, each tested directly:
- Seats.aero taxes are CENTS and cross to dollars exactly once (§rule 11).
- Total stops compound: positioning + trunk + the connection itself.
- Connection flags: ok / tight / risk / cross-airport / self-transfer always,
  and the compound escalation when a delay-prone leg feeds a tight one.
- cpp is cabin-matched or absent — never a cross-cabin comparison.
- Out-of-pocket ranking never dollarises miles into the sort key.
- The cost line and the calls a solve fires are the same numbers.
- Trip options: save -> unconfirmed trip, confirm -> archive others.
"""

import json
import tempfile
import unittest
from pathlib import Path

from app import db, routemaxx
from app.integrations.schema import ensure_schema


def make_db():
    tmp = tempfile.TemporaryDirectory()
    path = Path(tmp.name) / "t.db"
    db.init_db(path)
    conn = db.connect(path)
    ensure_schema(conn)
    _seed_airports(conn)
    return tmp, path, conn


def _seed_airports(conn):
    rows = [
        ("MXP", "Milano Malpensa", "Milan", "Italy", 45.6306, 8.7281, "Europe/Rome"),
        ("ZRH", "Zurich", "Zurich", "Switzerland", 47.4647, 8.5492, "Europe/Zurich"),
        ("FRA", "Frankfurt am Main", "Frankfurt", "Germany", 50.0333, 8.5706, "Europe/Berlin"),
        ("SFO", "San Francisco Intl", "San Francisco", "United States", 37.6190, -122.3750, "America/Los_Angeles"),
        ("JFK", "John F Kennedy Intl", "New York", "United States", 40.6398, -73.7789, "America/New_York"),
        ("EWR", "Newark Liberty Intl", "Newark", "United States", 40.6925, -74.1687, "America/New_York"),
        ("LIN", "Milano Linate", "Milan", "Italy", 45.4451, 9.2767, "Europe/Rome"),
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO ref_airports"
        " (iata, name, city, country, latitude, longitude, tz_name)"
        " VALUES (?,?,?,?,?,?,?)", rows)
    conn.commit()


def cash_option(**kw):
    base = {
        "priced_as": "cash", "cabin": "economy", "price_dollars": 88.0,
        "stops": 0, "duration_min": 55,
        "origin": "MXP", "destination": "ZRH",
        "dep_time_local": "2026-09-03 09:15", "arr_time_local": "2026-09-03 10:10",
        "often_delayed": False,
        "segments": [{
            "flight_number": "LX 1639", "marketing_carrier": "SWISS",
            "operating_carrier": "SWISS", "also_sold_by": [],
            "dep_airport": "MXP", "dep_time_local": "2026-09-03 09:15",
            "arr_airport": "ZRH", "arr_time_local": "2026-09-03 10:10",
            "aircraft": "Airbus A220-300", "cabin": "economy", "fare_class": None,
            "duration_min": 55, "often_delayed": False, "overnight": False,
        }],
    }
    base.update(kw)
    return base


def award_trip(**kw):
    base = {
        "ID": "trip-1", "AvailabilityID": "avail-1", "Cabin": "business",
        "MileageCost": 63000, "TotalTaxes": 2200, "TaxesCurrency": "USD",
        "RemainingSeats": 2, "Stops": 0,
        "OriginAirport": "ZRH", "DestinationAirport": "SFO",
        "Connections": [], "FlightNumbers": "LX38",
        "Carriers": "LX", "Aircraft": ["Boeing 777-300ER"], "FareClasses": "I",
        "DepartsAt": "2026-09-03T12:00:00", "ArrivesAt": "2026-09-03T14:55:00",
        "TotalDuration": 715, "Source": "aeroplan",
    }
    base.update(kw)
    return base


def trunk_from(trip, source="aeroplan", cabins=("business",)):
    return routemaxx.award_options(
        [{"Source": source, "AvailabilityTrips": [trip]}], cabins=list(cabins))[0]


class CentsToDollars(unittest.TestCase):
    """The #1 silent bug in this domain, proven end to end."""

    def test_trunk_award_cents_sum_into_dollar_total(self):
        tmp, path, conn = make_db()
        try:
            # Seats.aero says TotalTaxes 2200 — that is CENTS, i.e. $22.00.
            trunk = trunk_from(award_trip(TotalTaxes=2200))
            self.assertEqual(trunk["taxes_dollars"], 22.0)
            journey = routemaxx.assemble_journey(
                conn, origin="MXP", destination="SFO", date="2026-09-03",
                hub="ZRH", position_option=cash_option(price_dollars=88.0),
                trunk_option=trunk, comparable_trunk_cash=None,
                comparable_position_cash=None, all_cash_baseline=None)
            totals = journey["totals"]
            # $88 cash + $22.00 fees (NOT $2,288 — cents divided once).
            self.assertEqual(totals["cash_dollars"], 88.0)
            self.assertEqual(totals["fees_dollars"], 22.0)
            self.assertEqual(totals["out_of_pocket"], 110.0)
            self.assertEqual(totals["miles_used"], 63000)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_unknown_tax_sources_stay_unknown(self):
        trunk = trunk_from(award_trip(TotalTaxes=0), source="turkish")
        self.assertIsNone(trunk["taxes_dollars"])
        self.assertFalse(trunk["taxes_known"])


class StopCompounding(unittest.TestCase):
    def test_total_is_position_plus_trunk_plus_connection(self):
        tmp, path, conn = make_db()
        try:
            position = cash_option(stops=1, segments=cash_option()["segments"] * 2)
            trunk = trunk_from(award_trip(
                Stops=1, Connections=["FRA"], FlightNumbers="LH1183,LH454",
                FareClasses="I,I", DepartsAt="2026-09-03T12:00:00"))
            journey = routemaxx.assemble_journey(
                conn, origin="MXP", destination="SFO", date="2026-09-03",
                hub="ZRH", position_option=position, trunk_option=trunk,
                comparable_trunk_cash=None, comparable_position_cash=None,
                all_cash_baseline=None)
            # 1-stop position + 1-stop trunk = 3-stop journey when booked.
            self.assertEqual(journey["totals"]["total_stops"], 3)
            self.assertEqual(journey["totals"]["stop_breakdown"],
                             {"position": 1, "connection": 1, "trunk": 1})
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


class ConnectionRealism(unittest.TestCase):
    def setUp(self):
        self.tmp, self.path, self.conn = make_db()

    def tearDown(self):
        self.conn.close(); db.close_pools(); self.tmp.cleanup()

    def classify(self, arr_time, dep_time, *, delayed=False, arr_airport="ZRH",
                 dep_airport="ZRH", origin="MXP", hub="ZRH"):
        pos = cash_option(arr_time_local=arr_time, often_delayed=delayed,
                          origin=origin, destination=arr_airport)
        trunk = {"origin": dep_airport, "destination": "SFO",
                 "dep_time_local": dep_time, "priced_as": "award"}
        return routemaxx.classify_connection(
            self.conn, position_option=pos, trunk_option=trunk, hub=hub)

    def test_ok_tight_risk_and_self_transfer_always(self):
        ok = self.classify("2026-09-03 10:10", "2026-09-03T12:00:00")
        self.assertEqual(ok["risk_level"], "ok")            # 110m > 90m Schengen
        self.assertTrue(ok["self_transfer"])                # always, never hidden
        tight = self.classify("2026-09-03 10:10", "2026-09-03T11:15:00")
        self.assertEqual(tight["risk_level"], "tight")      # 65m < 90m
        risk = self.classify("2026-09-03 10:10", "2026-09-03T11:00:00")
        self.assertEqual(risk["risk_level"], "risk")        # 50m < 60m
        below_min = self.classify("2026-09-03 10:10", "2026-09-03T10:40:00")
        self.assertIsNone(below_min)                        # 30m: not assembled

    def test_compound_escalation_delay_prone_into_tight(self):
        conn_info = self.classify("2026-09-03 10:10", "2026-09-03T11:15:00", delayed=True)
        self.assertEqual(conn_info["risk_level"], "compound")
        self.assertTrue(conn_info["position_often_delayed"])

    def test_cross_airport_in_metro_flagged_never_comfortable(self):
        crossed = self.classify(
            "2026-09-03 10:00", "2026-09-03T16:00:00",
            arr_airport="JFK", dep_airport="EWR", origin="SFO", hub="JFK")
        self.assertTrue(crossed["cross_airport"])
        self.assertNotEqual(crossed["risk_level"], "ok")    # airport change ≠ ok
        unrelated = self.classify(
            "2026-09-03 10:00", "2026-09-03T16:00:00",
            arr_airport="ZRH", dep_airport="FRA")
        self.assertIsNone(unrelated)                        # not connectable

    def test_international_threshold_when_not_schengen_or_same_country(self):
        conn_info = self.classify(
                "2026-09-03 10:00", "2026-09-03T11:45:00",
            arr_airport="JFK", dep_airport="JFK", origin="MXP", hub="JFK")
        self.assertEqual(conn_info["threshold_min"], 120)
        self.assertEqual(conn_info["risk_level"], "tight")  # 105m < 120m intl


class CabinMatchedCpp(unittest.TestCase):
    def test_cpp_absent_when_cash_cabin_differs(self):
        tmp, path, conn = make_db()
        try:
            trunk = trunk_from(award_trip())
            economy_cash = {"cabin": "economy", "price_dollars": 600.0}
            business_cash = {"cabin": "business", "price_dollars": 2867.0}
            mismatched = routemaxx.build_leg(
                conn, role="trunk", option=trunk, comparable_cash=economy_cash)
            self.assertIsNone(mismatched["cost"]["cpp"])    # never cross-cabin
            matched = routemaxx.build_leg(
                conn, role="trunk", option=trunk, comparable_cash=business_cash)
            # (2867 - 22) / 63000 * 100 = 4.516
            self.assertEqual(matched["cost"]["cpp"], 4.516)
            self.assertEqual(matched["cost"]["cpp_cabin"], "business")
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


class Ranking(unittest.TestCase):
    def journey(self, pocket, miles, saved_ranked):
        return {"totals": {"out_of_pocket": pocket, "miles_used": miles,
                           "value_saved_ranked": saved_ranked}}

    def test_out_of_pocket_never_dollarises_miles(self):
        cheap_cash_many_miles = self.journey(300, 150000, 100)
        pricier_cash_no_miles = self.journey(400, 0, 500)
        ranked = routemaxx.rank(
            [pricier_cash_no_miles, cheap_cash_many_miles], "out_of_pocket")
        # 150k miles at any cpp would flip this order if dollarised. It isn't.
        self.assertIs(ranked[0], cheap_cash_many_miles)

    def test_miles_break_out_of_pocket_ties(self):
        low_miles = self.journey(300, 60000, 0)
        high_miles = self.journey(300, 90000, 0)
        ranked = routemaxx.rank([high_miles, low_miles], "out_of_pocket")
        self.assertIs(ranked[0], low_miles)

    def test_by_value_sorts_on_ranked_savings_descending(self):
        a = self.journey(300, 60000, 200)
        b = self.journey(500, 60000, 900)
        self.assertIs(routemaxx.rank([a, b], "by_value")[0], b)


class CallCosting(unittest.TestCase):
    def test_cost_model_matches_mockup_arithmetic(self):
        cost = routemaxx.call_cost(
            "MXP", "SFO", ["ZRH", "MUC", "FRA", "CDG", "AMS"],
            {"cash": True, "award": False}, {"cash": False, "award": True})
        self.assertEqual(cost["position_cash_calls"], 5)
        self.assertEqual(cost["trunk_award_calls"], 5)
        self.assertEqual(cost["direct_check_calls"], 2)
        self.assertEqual(cost["total_calls"], 12)

    def test_metro_code_cash_fanout_is_counted(self):
        cost = routemaxx.call_cost(
            "NYC", "SFO", ["BOS"],
            {"cash": True, "award": False}, {"cash": False, "award": True},
            include_direct_check=False)
        # NYC = JFK+LGA+EWR -> 3 cash calls for one hub; award stays 1.
        self.assertEqual(cost["position_cash_calls"], 3)
        self.assertEqual(cost["award_calls"], 1)


class HubRanking(unittest.TestCase):
    def test_candidates_ranked_by_proximity_gateway_only_origin_excluded(self):
        tmp, path, conn = make_db()
        try:
            result = routemaxx.hub_candidates(conn, "MXP", "SFO")
            self.assertEqual(result["continent"], "europe")
            codes = [h["iata"] for h in result["hubs"]]
            self.assertEqual(codes[0], "ZRH")               # nearest gateway
            self.assertNotIn("MXP", codes)                  # never yourself
            self.assertNotIn("SFO", codes)                  # never the destination
            distances = [h["distance_km"] for h in result["hubs"]]
            self.assertEqual(distances, sorted(distances))  # proximity order
            self.assertTrue(all(h["gateway"] for h in result["hubs"]))
            preselected = [h for h in result["hubs"] if h["preselected"]]
            # the seed DB only knows 2 European gateways; preselect caps at 5
            self.assertEqual(len(preselected), min(5, len(result["hubs"])))
            self.assertGreater(len(preselected), 0)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


class AwardTripParsing(unittest.TestCase):
    def test_availability_trips_parsed_with_connections(self):
        items = [{"Source": "aeroplan", "AvailabilityTrips": [
            award_trip(),
            award_trip(ID="trip-2", Cabin="economy", MileageCost=35000),
            award_trip(ID="trip-3", MileageCost=75000, Stops=1,
                       Connections=["FRA"], FlightNumbers="LH1183,LH454",
                       FareClasses="I,I", Aircraft=["Airbus A320", "Boeing 747-8"]),
        ]}]
        options = routemaxx.award_options(items, cabins=["business"])
        self.assertEqual(len(options), 2)                   # economy filtered out
        self.assertEqual(options[0]["miles"], 63000)        # cheapest first
        one_stop = options[1]
        self.assertEqual(one_stop["stops"], 1)
        self.assertEqual(len(one_stop["segments"]), 2)
        self.assertEqual(one_stop["segments"][0]["arr_airport"], "FRA")
        self.assertEqual(one_stop["segments"][1]["dep_airport"], "FRA")
        # intermediate times are unknown, not fabricated
        self.assertIsNone(one_stop["segments"][0]["arr_time_local"])
        self.assertEqual(one_stop["segments"][1]["fare_class"], "I")


class TripOptionLifecycle(unittest.TestCase):
    """save -> unconfirmed trip; second save appends; confirm archives."""

    def setUp(self):
        self.tmp, self.path, self.conn = make_db()
        from app import main
        self._old = main.DB_PATH
        main.DB_PATH = self.path

    def tearDown(self):
        from app import main
        main.DB_PATH = self._old
        self.conn.close(); db.close_pools(); self.tmp.cleanup()

    def journey(self, hub="ZRH"):
        trunk = trunk_from(award_trip())
        return routemaxx.assemble_journey(
            self.conn, origin="MXP", destination="SFO", date="2026-09-03",
            hub=hub, position_option=cash_option(), trunk_option=trunk,
            comparable_trunk_cash=None, comparable_position_cash=None,
            all_cash_baseline=2000.0)

    def test_full_lifecycle(self):
        from app.api_routemaxx import SaveOptionIn, save_option
        from app.api_saved import confirm_trip_option as confirm_option
        from app.api_saved import remove_trip_option as remove_option

        query = {"origin": "MXP", "destination": "SFO", "date": "2026-09-03",
                 "hubs": ["ZRH"],
                 "position": {"cash": True, "award": False, "cabins": ["economy"]},
                 "trunk": {"cash": False, "award": True, "cabins": ["business"]}}
        first = save_option(SaveOptionIn(journey=self.journey(),
                                         direction="outbound",
                                         original_query=query))
        trip = first["trip"]
        self.assertEqual(trip["status"], "unconfirmed")
        self.assertEqual(trip["name"], "MXP → SFO, Sep")
        self.assertEqual(first["option_count"], 1)

        second = save_option(SaveOptionIn(
            journey=self.journey("FRA"), direction="return", trip_id=trip["id"]))
        self.assertEqual(second["option_count"], 2)

        # LIVE saved object (Bundle 4 item 40): the full journey, the
        # original_query, and a history that already has its first entry.
        stored = self.conn.execute(
            "SELECT journey, original_query, captured_at FROM trip_options"
            " WHERE id=?", (first["option_id"],)).fetchone()
        snapshot = json.loads(stored["journey"])
        self.assertEqual(snapshot["totals"]["out_of_pocket"], 110.0)
        self.assertEqual(json.loads(stored["original_query"])["hubs"], ["ZRH"])
        checks = [dict(r) for r in self.conn.execute(
            "SELECT axis, value, note FROM trip_option_checks WHERE option_id=?",
            (first["option_id"],))]
        self.assertGreaterEqual(len(checks), 1)
        by_axis = {c["axis"]: c for c in checks}
        self.assertEqual(by_axis["total"]["value"], 110.0)
        self.assertEqual(by_axis["total"]["note"], "created")
        self.assertEqual(by_axis["award"]["value"], 63000)

        confirmed = confirm_option(first["option_id"])
        self.assertEqual(confirmed["archived_options"], 1)
        rows = {r["id"]: r["status"] for r in self.conn.execute(
            "SELECT id, status FROM trip_options")}
        self.assertEqual(rows[first["option_id"]], "confirmed")
        self.assertEqual(rows[second["option_id"]], "archived")   # kept, not deleted
        trip_row = self.conn.execute(
            "SELECT status, confirmed_option_id FROM trips WHERE id=?",
            (trip["id"],)).fetchone()
        self.assertEqual(trip_row["status"], "confirmed")
        self.assertEqual(trip_row["confirmed_option_id"], first["option_id"])
        # the itinerary materialised: one booking per leg (separate tickets)
        bookings = self.conn.execute(
            "SELECT COUNT(*) FROM bookings WHERE trip_id=?", (trip["id"],)).fetchone()[0]
        self.assertEqual(bookings, 2)

        third = save_option(SaveOptionIn(journey=self.journey("MUC"), direction="outbound"))
        self.assertNotEqual(third["trip"]["id"], trip["id"])  # confirmed trip is closed
        removed = remove_option(third["option_id"])
        self.assertEqual(removed["remaining_options"], 0)

    def test_snapshot_option_migrates_to_first_history_entry(self):
        from app import saved_objects
        # A pre-Bundle-4 option: journey stored, NO check rows at all.
        journey = self.journey()
        cur = self.conn.execute(
            "INSERT INTO trips (name, status, created_at) VALUES (?,?,?)",
            ("Legacy", "unconfirmed", "2026-07-21T00:00:00+00:00"))
        trip_id = int(cur.lastrowid)
        cur = self.conn.execute(
            "INSERT INTO trip_options (trip_id, source, direction, status,"
            " created_at, captured_at, summary, journey)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (trip_id, "routemaxx", "outbound", "candidate",
             "2026-07-21T00:00:00+00:00", "2026-07-21T00:00:00+00:00",
             json.dumps({}), json.dumps(journey)))
        option_id = int(cur.lastrowid)
        self.conn.commit()

        migrated = saved_objects.migrate_snapshot_options(self.conn)
        self.assertEqual(migrated, 1)
        rows = [dict(r) for r in self.conn.execute(
            "SELECT axis, value, note, checked_at FROM trip_option_checks"
            " WHERE option_id=?", (option_id,))]
        self.assertTrue(rows)
        total = next(r for r in rows if r["axis"] == "total")
        # the frozen snapshot became the FIRST history entry, at its own stamp
        self.assertEqual(total["value"], 110.0)
        self.assertEqual(total["note"], "migrated snapshot")
        self.assertEqual(total["checked_at"], "2026-07-21T00:00:00+00:00")
        # idempotent: a second pass migrates nothing
        self.assertEqual(saved_objects.migrate_snapshot_options(self.conn), 0)


class FxAtProviderEdge(unittest.TestCase):
    """Bundle 4 item 38: non-USD taxes convert to USD once, at the same edge
    as the cents->dollars division. Ranking then uses true USD (platform
    rule). A currency with no rate on file stays at face and says so."""

    def test_204_cad_cents_become_144_96_usd(self):
        # Raw Seats.aero: TotalTaxes 20400 (CENTS), TaxesCurrency CAD.
        # 20400 cents -> 204.00 CAD -> x0.710581 -> 144.96 USD.
        trunk = trunk_from(award_trip(TotalTaxes=20400, TaxesCurrency="CAD"))
        self.assertEqual(trunk["taxes_dollars"], 144.96)
        self.assertEqual(trunk["taxes_native"], 204.0)
        self.assertEqual(trunk["taxes_currency"], "CAD")
        self.assertTrue(trunk["fx_converted"])

    def test_journey_total_uses_converted_usd(self):
        tmp, path, conn = make_db()
        try:
            trunk = trunk_from(award_trip(TotalTaxes=20400, TaxesCurrency="CAD"))
            journey = routemaxx.assemble_journey(
                conn, origin="MXP", destination="SFO", date="2026-09-03",
                hub="ZRH", position_option=cash_option(price_dollars=107.0),
                trunk_option=trunk, comparable_trunk_cash=None,
                comparable_position_cash=None, all_cash_baseline=None)
            # $107 + $144.96 — NOT $107 + 204-at-face = $311.
            self.assertEqual(journey["totals"]["fees_dollars"], 144.96)
            self.assertEqual(journey["totals"]["out_of_pocket"], 251.96)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_ranking_sorts_on_converted_usd_not_face(self):
        tmp, path, conn = make_db()
        try:
            # CAD journey: face 300 CAD (= $213.17) + $50 cash = $263.17 USD.
            cad = routemaxx.assemble_journey(
                conn, origin="MXP", destination="SFO", date="2026-09-03",
                hub="ZRH", position_option=cash_option(price_dollars=50.0),
                trunk_option=trunk_from(award_trip(
                    TotalTaxes=30000, TaxesCurrency="CAD")),
                comparable_trunk_cash=None, comparable_position_cash=None,
                all_cash_baseline=None)
            # USD journey: $280 face + $0 fees = $280. On FACE values the CAD
            # journey (350) would lose; on true USD (263.17) it wins.
            usd = routemaxx.assemble_journey(
                conn, origin="MXP", destination="SFO", date="2026-09-03",
                hub="ZRH", position_option=cash_option(price_dollars=280.0),
                trunk_option=trunk_from(award_trip(TotalTaxes=0)),
                comparable_trunk_cash=None, comparable_position_cash=None,
                all_cash_baseline=None)
            ranked = routemaxx.rank([usd, cad], "out_of_pocket")
            self.assertEqual(ranked[0]["totals"]["out_of_pocket"], 263.17)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_missing_currency_stays_face_and_labelled(self):
        trunk = trunk_from(award_trip(TotalTaxes=20400, TaxesCurrency="XXX"))
        self.assertEqual(trunk["taxes_dollars"], 204.0)   # face, no invented rate
        self.assertFalse(trunk["fx_converted"])
        self.assertEqual(trunk["taxes_currency"], "XXX")

    def test_shared_edge_latest_awards_stores_usd(self):
        from app.integrations.awards import normalise_availability
        row = normalise_availability({
            "ID": "a1", "Source": "aeroplan", "Date": "2026-09-03",
            "OriginAirport": "ZRH", "DestinationAirport": "SFO",
            "JAvailable": True, "JMileageCost": 75000, "JTotalTaxes": 20400,
            "TaxesCurrency": "CAD",
        })[0]
        self.assertEqual(row["total_taxes"], 144.96)      # Search/Watching see USD
        self.assertEqual(row["taxes_native"], 204.0)


class CabinMatchedBaseline(unittest.TestCase):
    """v1.0.1 ★: the all-cash baseline behind value_saved / blended cpp must
    be the journey's own (trunk) cabin. A first-cabin journey compared to a
    business baseline gets NO numbers — never wrong ones."""

    def journey(self, trunk_cabin, baseline_cabin):
        tmp, path, conn = make_db()
        try:
            trunk = trunk_from(award_trip(Cabin=trunk_cabin), cabins=[trunk_cabin])
            return routemaxx.assemble_journey(
                conn, origin="MXP", destination="SFO", date="2026-09-03",
                hub="ZRH", position_option=cash_option(),
                trunk_option=trunk, comparable_trunk_cash=None,
                comparable_position_cash=None,
                all_cash_baseline=1925.0, baseline_cabin=baseline_cabin)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_matched_cabin_keeps_baseline(self):
        j = self.journey("business", "business")
        self.assertEqual(j["totals"]["all_cash_baseline"], 1925.0)
        self.assertEqual(j["totals"]["baseline_cabin"], "business")
        self.assertIsNotNone(j["totals"]["blended_cpp"])

    def test_mismatched_cabin_drops_baseline_and_cpp(self):
        j = self.journey("first", "business")
        self.assertIsNone(j["totals"]["all_cash_baseline"])
        self.assertIsNone(j["totals"]["value_saved"])
        self.assertIsNone(j["totals"]["value_saved_ranked"])
        self.assertIsNone(j["totals"]["blended_cpp"])


class CppDisplayVsSortKey(unittest.TestCase):
    """Bundle 4 item 39: display blended cpp (gross, per-leg scale) and the
    by-value sort key (miles credited at user cpp) are DISTINCT numbers."""

    def test_distinct_values_from_one_journey(self):
        tmp, path, conn = make_db()
        try:
            journey = routemaxx.assemble_journey(
                conn, origin="MXP", destination="SFO", date="2026-09-03",
                hub="ZRH", position_option=cash_option(price_dollars=107.0),
                trunk_option=trunk_from(award_trip(
                    MileageCost=75000, TotalTaxes=20400, TaxesCurrency="CAD")),
                comparable_trunk_cash=None, comparable_position_cash=None,
                all_cash_baseline=1925.0)
            totals = journey["totals"]
            # display: (1925 - 251.96) / 75000 * 100 = 2.23 — gross scale
            self.assertEqual(totals["blended_cpp"], 2.23)
            self.assertEqual(totals["value_saved"], 1673.04)
            # sort key: 1925 - (107 + 75000*1.5cpp/100 + 144.96) = 548.04
            self.assertEqual(totals["value_saved_ranked"], 548.04)
            self.assertNotEqual(totals["value_saved"], totals["value_saved_ranked"])
            # and the sort key is never shown as a cpp: on this journey it
            # would read 0.73 — a different scale than per-leg cpp entirely.
            self.assertNotEqual(
                round(totals["value_saved_ranked"] / totals["miles_used"] * 100, 2),
                totals["blended_cpp"])
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
