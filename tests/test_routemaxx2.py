"""RouteMaxx 2.0 invariants — the bidirectional hub model.

Each ★ requirement from the 2.0 PRD tested deterministically (no HTTP):
- Arrival hubs anchor to the DESTINATION; exclusions cover both endpoints
  and their metro-mates (A2, A6).
- The stop budget governs which shapes assemble — 0 direct, 1 single-hub,
  2+ both-ends (B1-B3), and totals still compound honestly (B4).
- The long-haul is identified by DISTANCE: first leg in arrival-hub
  journeys, second in departure-hub, middle in both-ends (C2).
- ALL viable both-ends pairs are evaluated by default; a cap is opt-in
  and reported when applied (2.1 A1, supersedes the C3 cap).
- Cost rules carried from v1.0.1: cabin-matched baseline or nothing,
  all-cash = no miles, cents→dollars exactly once (D1, D3, D5).
"""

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
        ("SFO", "San Francisco Intl", "San Francisco", "United States", 37.6190, -122.3750, "America/Los_Angeles"),
        ("LAX", "Los Angeles Intl", "Los Angeles", "United States", 33.9425, -118.4081, "America/Los_Angeles"),
        ("SEA", "Seattle Tacoma Intl", "Seattle", "United States", 47.4490, -122.3093, "America/Los_Angeles"),
        ("DEN", "Denver Intl", "Denver", "United States", 39.8617, -104.6731, "America/Denver"),
        ("ORD", "Chicago O'Hare Intl", "Chicago", "United States", 41.9786, -87.9048, "America/Chicago"),
        ("JFK", "John F Kennedy Intl", "New York", "United States", 40.6398, -73.7789, "America/New_York"),
        ("EWR", "Newark Liberty Intl", "Newark", "United States", 40.6925, -74.1687, "America/New_York"),
        ("YVR", "Vancouver Intl", "Vancouver", "Canada", 49.1939, -123.1844, "America/Vancouver"),
        ("FRA", "Frankfurt am Main", "Frankfurt", "Germany", 50.0333, 8.5706, "Europe/Berlin"),
        ("MUC", "Munich", "Munich", "Germany", 48.3538, 11.7861, "Europe/Berlin"),
        ("ZRH", "Zurich", "Zurich", "Switzerland", 47.4647, 8.5492, "Europe/Zurich"),
        ("AMS", "Amsterdam Schiphol", "Amsterdam", "Netherlands", 52.3086, 4.7639, "Europe/Amsterdam"),
        ("CDG", "Paris Charles de Gaulle", "Paris", "France", 49.0128, 2.5500, "Europe/Paris"),
        ("LHR", "London Heathrow", "London", "United Kingdom", 51.4775, -0.4614, "Europe/London"),
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO ref_airports"
        " (iata, name, city, country, latitude, longitude, tz_name)"
        " VALUES (?,?,?,?,?,?,?)", rows)
    conn.commit()


def cash_option(**kw):
    base = {
        "priced_as": "cash", "cabin": "economy", "price_dollars": 200.0,
        "stops": 0, "duration_min": 100,
        "origin": "LHR", "destination": "FRA",
        "dep_time_local": "2026-09-07 09:45", "arr_time_local": "2026-09-07 12:30",
        "often_delayed": False,
        "segments": [{
            "flight_number": "LH 1022", "marketing_carrier": "Lufthansa",
            "operating_carrier": "Lufthansa", "also_sold_by": [],
            "dep_airport": "LHR", "dep_time_local": "2026-09-07 09:45",
            "arr_airport": "FRA", "arr_time_local": "2026-09-07 12:30",
            "aircraft": "Airbus A320neo", "cabin": "economy", "fare_class": None,
            "duration_min": 100, "often_delayed": False, "overnight": False,
        }],
    }
    base.update(kw)
    return base


def award_trip(**kw):
    base = {
        "ID": "trip-1", "AvailabilityID": "avail-1", "Cabin": "business",
        "MileageCost": 60000, "TotalTaxes": 8800, "TaxesCurrency": "USD",
        "RemainingSeats": 3, "Stops": 0,
        "OriginAirport": "SFO", "DestinationAirport": "LHR",
        "Connections": [], "FlightNumbers": "UA930",
        "Carriers": "UA", "Aircraft": ["Boeing 787-9"], "FareClasses": "I",
        "DepartsAt": "2026-09-06T10:05:00", "ArrivesAt": "2026-09-07T07:30:00",
        "TotalDuration": 625, "Source": "aeroplan",
    }
    base.update(kw)
    return base


def award_from(trip, source="aeroplan", cabins=("business",)):
    return routemaxx.award_options(
        [{"Source": source, "AvailabilityTrips": [trip]}], cabins=list(cabins))[0]


# ---------------------------------------------------------- hub categories


class HubCategories(unittest.TestCase):
    def test_arrival_hubs_anchor_to_destination(self):
        """★ A2: the arrival list ranks by distance to the DESTINATION."""
        tmp, path, conn = make_db()
        try:
            cats = routemaxx.hub_categories(conn, "SFO", "FRA")
            arr = cats["arrival"]["hubs"]
            self.assertGreaterEqual(len(arr), 3)
            distances = [h["distance_km"] for h in arr]
            self.assertEqual(distances, sorted(distances))
            self.assertEqual(cats["arrival"]["anchor"], "FRA")
            # a hub near FRA (MUC ~300km) must rank far above LHR (~650km)
            codes = [h["iata"] for h in arr]
            self.assertLess(codes.index("MUC"), codes.index("LHR"))
            # departure list is a different continent entirely
            dep_codes = [h["iata"] for h in cats["departure"]["hubs"]]
            self.assertIn("LAX", dep_codes)
            self.assertNotIn("LHR", dep_codes)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_exclusions_cover_both_endpoints_and_metros(self):
        """★ A6: origin, destination, and metro-mates of either never
        appear in EITHER category."""
        tmp, path, conn = make_db()
        try:
            cats = routemaxx.hub_categories(conn, "JFK", "FRA")
            dep_codes = [h["iata"] for h in cats["departure"]["hubs"]]
            arr_codes = [h["iata"] for h in cats["arrival"]["hubs"]]
            self.assertNotIn("JFK", dep_codes)
            self.assertNotIn("EWR", dep_codes)   # NYC metro-mate of the origin
            self.assertNotIn("FRA", arr_codes)   # the destination itself
            self.assertNotIn("FRA", dep_codes)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_departure_hubs_populate_without_destination(self):
        tmp, path, conn = make_db()
        try:
            cats = routemaxx.hub_categories(conn, "SFO", None)
            self.assertGreaterEqual(len(cats["departure"]["hubs"]), 3)
            self.assertEqual(cats["arrival"]["hubs"], [])
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_wider_tier_marking(self):
        tmp, path, conn = make_db()
        try:
            result = routemaxx.hub_candidates_for(
                conn, "FRA", exclude=frozenset({"FRA"}), tier1=2, limit=6)
            tiers = [h["tier"] for h in result["hubs"]]
            self.assertEqual(tiers[:2], [1, 1])
            self.assertTrue(all(t == 2 for t in tiers[2:]))
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


# ------------------------------------------------------------ shape gating


class StopBudgetGovernsShape(unittest.TestCase):
    def test_budget_zero_is_direct_only(self):
        self.assertEqual(
            routemaxx.permitted_shapes(0, use_dep=True, use_arr=True),
            ["direct"])

    def test_budget_one_single_hub_never_both(self):
        shapes = routemaxx.permitted_shapes(1, use_dep=True, use_arr=True)
        self.assertEqual(set(shapes), {"direct", "dep", "arr"})
        self.assertNotIn("both", shapes)

    def test_budget_two_unlocks_both_ends(self):
        shapes = routemaxx.permitted_shapes(2, use_dep=True, use_arr=True)
        self.assertIn("both", shapes)

    def test_both_ends_boundary_at_exactly_two_stops(self):
        """★ 2.1 B2: O→D→A→X with three NONSTOP legs = 0 leg stops +
        2 hub junctions = exactly 2 total stops. The whole gate must agree:
        the shape assembles at max-total-stops=2, survives the budget
        filter (2 <= 2 — no off-by-one), and is out of scope at 1."""
        tmp, path, conn = make_db()
        try:
            before = cash_option(
                origin="SFO", destination="LAX", price_dollars=79.0,
                dep_time_local="2026-09-06 07:00",
                arr_time_local="2026-09-06 08:25", segments=[])
            long_haul = award_from(award_trip(
                MileageCost=52500, TotalTaxes=10300,
                OriginAirport="LAX", DestinationAirport="AMS",
                DepartsAt="2026-09-06T11:30:00",
                ArrivesAt="2026-09-07T06:30:00", Source="united"))
            after = cash_option(
                origin="AMS", destination="FRA", price_dollars=150.0,
                dep_time_local="2026-09-07 09:00",
                arr_time_local="2026-09-07 10:15", segments=[])
            journey = routemaxx.assemble_journey2(
                conn, origin="SFO", destination="FRA", date="2026-09-06",
                shape="both", dep_hub="LAX", arr_hub="AMS",
                leg_options=[before, long_haul, after])
            self.assertIsNotNone(journey)
            self.assertEqual([l["leg_stops"] for l in journey["legs"]],
                             [0, 0, 0])
            total = journey["totals"]["total_stops"]
            self.assertEqual(total, 2)
            # the solve2 budget filter drops journeys with total > budget:
            self.assertLessEqual(total, 2, "off-by-one: excluded at stops=2")
            self.assertGreater(total, 1, "off-by-one: would leak at stops=1")
            # and at budget 1 the shape is never searched in the first place
            self.assertNotIn("both", routemaxx.permitted_shapes(
                1, use_dep=True, use_arr=True))
            self.assertIn("both", routemaxx.permitted_shapes(
                2, use_dep=True, use_arr=True))
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_category_toggle_narrows(self):
        shapes = routemaxx.permitted_shapes(2, use_dep=True, use_arr=False)
        self.assertEqual(set(shapes), {"direct", "dep"})
        shapes = routemaxx.permitted_shapes(2, use_dep=False, use_arr=True)
        self.assertEqual(set(shapes), {"direct", "arr"})


class BothEndsCoverage(unittest.TestCase):
    def test_all_pairs_evaluated_by_default(self):
        """★ 2.1 A1: 5×4 = 20 pairs → ALL 20 evaluated, nothing skipped."""
        report = routemaxx.both_ends_pairs(
            ["LAX", "SEA", "YVR", "DEN", "ORD"],
            ["LHR", "AMS", "CDG", "MUC"])
        self.assertEqual(report["total"], 20)
        self.assertEqual(report["considered"], 20)
        self.assertEqual(report["skipped"], 0)
        self.assertTrue(report["complete"])
        self.assertIsNone(report["cap"])
        # ranked order preserved: top pair is the two top-ranked hubs
        self.assertEqual(report["pairs"][0], ("LAX", "LHR"))

    def test_cap_is_opt_in_only(self):
        """A cap still works when explicitly requested, and is reported."""
        report = routemaxx.both_ends_pairs(
            ["LAX", "SEA", "YVR", "DEN", "ORD"],
            ["LHR", "AMS", "CDG", "MUC"], cap=6)
        self.assertEqual(report["considered"], 6)
        self.assertEqual(report["skipped"], 14)
        self.assertFalse(report["complete"])

    def test_same_airport_pair_excluded(self):
        report = routemaxx.both_ends_pairs(["LHR", "LAX"], ["LHR"])
        self.assertNotIn(("LHR", "LHR"), report["pairs"])


# --------------------------------------------------------------- assembly


def arrival_hub_options():
    """US-1: SFO →(60k award) LHR →($200 cash) FRA."""
    long_haul = award_from(award_trip())
    hop = cash_option()
    return long_haul, hop


class ArrivalHubJourney(unittest.TestCase):
    def test_assembles_with_long_haul_first(self):
        """★ C2/US-1: the arrival-hub journey exists and its LONG-HAUL is
        the FIRST leg (identified by distance, not position)."""
        tmp, path, conn = make_db()
        try:
            long_haul, hop = arrival_hub_options()
            journey = routemaxx.assemble_journey2(
                conn, origin="SFO", destination="FRA", date="2026-09-06",
                shape="arr", dep_hub=None, arr_hub="LHR",
                leg_options=[long_haul, hop],
                all_cash_baseline=1468.0, baseline_cabin="business")
            self.assertIsNotNone(journey)
            self.assertEqual(journey["shape"], "arr")
            self.assertEqual(journey["legs"][0]["role"], "long_haul")
            self.assertEqual(journey["legs"][1]["role"], "connector")
            self.assertEqual(journey["legs"][1]["hop_end"], "arrival")
            totals = journey["totals"]
            # 60,000 mi + $200 cash + $88 fees (8800 CENTS ÷ 100, once)
            self.assertEqual(totals["miles_used"], 60000)
            self.assertEqual(totals["cash_dollars"], 200.0)
            self.assertEqual(totals["fees_dollars"], 88.0)
            self.assertEqual(totals["out_of_pocket"], 288.0)
            # stops compound: 0 + junction + 0 = 1
            self.assertEqual(totals["total_stops"], 1)
            # blended cpp vs the cabin-matched baseline
            self.assertAlmostEqual(totals["blended_cpp"], 1.97, places=2)
            # the junction is a self-transfer and says so
            self.assertTrue(journey["connections"][0]["self_transfer"])
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_departure_hub_long_haul_is_second(self):
        """★ C2: same machinery, mirrored — long-haul second."""
        tmp, path, conn = make_db()
        try:
            hop = cash_option(
                origin="SFO", destination="LAX", price_dollars=79.0,
                dep_time_local="2026-09-06 07:00",
                arr_time_local="2026-09-06 08:25",
                segments=[])
            long_haul = award_from(award_trip(
                OriginAirport="LAX", DestinationAirport="FRA",
                DepartsAt="2026-09-06T11:30:00", ArrivesAt="2026-09-07T07:55:00"))
            journey = routemaxx.assemble_journey2(
                conn, origin="SFO", destination="FRA", date="2026-09-06",
                shape="dep", dep_hub="LAX", arr_hub=None,
                leg_options=[hop, long_haul])
            self.assertIsNotNone(journey)
            self.assertEqual(journey["legs"][0]["role"], "connector")
            self.assertEqual(journey["legs"][0]["hop_end"], "departure")
            self.assertEqual(journey["legs"][1]["role"], "long_haul")
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


class BothEndsJourney(unittest.TestCase):
    def test_middle_leg_is_long_haul_and_stops_compound(self):
        """★ C2/US-2: O→D→A→X — long-haul in the middle, 2 junctions."""
        tmp, path, conn = make_db()
        try:
            before = cash_option(
                origin="SFO", destination="LAX", price_dollars=79.0,
                dep_time_local="2026-09-06 07:00",
                arr_time_local="2026-09-06 08:25", segments=[])
            long_haul = award_from(award_trip(
                MileageCost=52500, TotalTaxes=10300,
                OriginAirport="LAX", DestinationAirport="AMS",
                DepartsAt="2026-09-06T11:30:00",
                ArrivesAt="2026-09-07T06:30:00", Source="united"))
            after = cash_option(
                origin="AMS", destination="FRA", price_dollars=150.0,
                dep_time_local="2026-09-07 09:00",
                arr_time_local="2026-09-07 10:15", segments=[])
            journey = routemaxx.assemble_journey2(
                conn, origin="SFO", destination="FRA", date="2026-09-06",
                shape="both", dep_hub="LAX", arr_hub="AMS",
                leg_options=[before, long_haul, after])
            self.assertIsNotNone(journey)
            roles = [leg["role"] for leg in journey["legs"]]
            self.assertEqual(roles, ["connector", "long_haul", "connector"])
            self.assertEqual(journey["legs"][0]["hop_end"], "departure")
            self.assertEqual(journey["legs"][2]["hop_end"], "arrival")
            totals = journey["totals"]
            self.assertEqual(totals["total_stops"], 2)   # 0+conn+0+conn+0
            self.assertEqual(totals["miles_used"], 52500)
            self.assertEqual(totals["out_of_pocket"], 79.0 + 150.0 + 103.0)
            self.assertEqual(len(journey["connections"]), 2)
            self.assertEqual(journey["hubs"], {"dep": "LAX", "arr": "AMS"})
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


class DirectJourney(unittest.TestCase):
    def test_single_leg_no_connections(self):
        tmp, path, conn = make_db()
        try:
            option = award_from(award_trip(
                OriginAirport="SFO", DestinationAirport="FRA",
                MileageCost=88000, TotalTaxes=41400,
                DepartsAt="2026-09-06T15:40:00", ArrivesAt="2026-09-07T11:35:00"))
            journey = routemaxx.assemble_journey2(
                conn, origin="SFO", destination="FRA", date="2026-09-06",
                shape="direct", dep_hub=None, arr_hub=None,
                leg_options=[option])
            self.assertIsNotNone(journey)
            self.assertEqual(journey["shape"], "direct")
            self.assertEqual(len(journey["legs"]), 1)
            self.assertEqual(journey["legs"][0]["role"], "long_haul")
            self.assertEqual(journey["connections"], [])
            self.assertEqual(journey["totals"]["total_stops"], 0)
            self.assertIsNone(journey["hub"])
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


class HonestStops(unittest.TestCase):
    def test_in_ticket_layover_counts(self):
        """★ B4/D: a long-haul with an internal stop compounds into the
        total — 1 (leg) + 1 (junction) = 2, never undercounted."""
        tmp, path, conn = make_db()
        try:
            long_haul = award_from(award_trip(
                Connections=["LHR"], Stops=1,
                DestinationAirport="MUC", FlightNumbers="UA930,LH2477",
                ArrivesAt="2026-09-07T11:00:00"))
            hop = cash_option(
                origin="MUC", destination="FRA", price_dollars=90.0,
                dep_time_local="2026-09-07 14:00",
                arr_time_local="2026-09-07 15:05", segments=[])
            journey = routemaxx.assemble_journey2(
                conn, origin="SFO", destination="FRA", date="2026-09-06",
                shape="arr", dep_hub=None, arr_hub="MUC",
                leg_options=[long_haul, hop])
            self.assertIsNotNone(journey)
            self.assertEqual(journey["totals"]["total_stops"], 2)
            self.assertEqual(journey["totals"]["stop_parts"],
                             {"legs": [1, 0], "connections": 1})
            # the in-ticket stop also yields two segments in the leg
            self.assertEqual(len(journey["legs"][0]["segments"]), 2)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


class CostRules(unittest.TestCase):
    def test_cabin_mismatch_drops_baseline_and_derived(self):
        """★ D3: a first-cabin journey against a business baseline shows
        NO baseline, NO value saved, NO blended cpp."""
        tmp, path, conn = make_db()
        try:
            long_haul = award_from(award_trip(Cabin="first"),
                                   cabins=("business", "first"))
            hop = cash_option()
            journey = routemaxx.assemble_journey2(
                conn, origin="SFO", destination="FRA", date="2026-09-06",
                shape="arr", dep_hub=None, arr_hub="LHR",
                leg_options=[long_haul, hop],
                all_cash_baseline=1468.0, baseline_cabin="business")
            totals = journey["totals"]
            self.assertIsNone(totals["all_cash_baseline"])
            self.assertIsNone(totals["baseline_cabin"])
            self.assertIsNone(totals["value_saved"])
            self.assertIsNone(totals["blended_cpp"])
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_all_cash_journey_has_no_miles(self):
        """★ D1: all-cash = dollars only; miles_used is 0 (the UI renders
        no cpp and no redemption block off this)."""
        tmp, path, conn = make_db()
        try:
            before = cash_option(
                origin="SFO", destination="LAX", price_dollars=120.0,
                dep_time_local="2026-09-06 07:15",
                arr_time_local="2026-09-06 08:40", segments=[])
            after = cash_option(
                origin="LAX", destination="FRA", price_dollars=568.0,
                cabin="economy",
                dep_time_local="2026-09-06 11:30",
                arr_time_local="2026-09-07 08:25", segments=[])
            journey = routemaxx.assemble_journey2(
                conn, origin="SFO", destination="FRA", date="2026-09-06",
                shape="dep", dep_hub="LAX", arr_hub=None,
                leg_options=[before, after],
                all_cash_baseline=688.0, baseline_cabin="economy")
            totals = journey["totals"]
            self.assertEqual(totals["miles_used"], 0)
            self.assertEqual(totals["out_of_pocket"], 688.0)
            self.assertEqual(totals["fees_dollars"], 0.0)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


class ConnectorPicking(unittest.TestCase):
    def test_pick_after_respects_arrival_time(self):
        """side='after': a hop departing BEFORE the long-haul lands is
        never picked, even when cheaper."""
        tmp, path, conn = make_db()
        try:
            long_haul = award_from(award_trip())  # lands LHR 07:30 on the 7th
            too_early = cash_option(price_dollars=90.0,
                                    dep_time_local="2026-09-07 07:00",
                                    arr_time_local="2026-09-07 09:45")
            works = cash_option(price_dollars=200.0)  # departs 09:45
            picked = routemaxx.pick_connector(
                [too_early, works], long_haul, conn, "LHR", side="after")
            self.assertIsNotNone(picked)
            self.assertEqual(picked["price_dollars"], 200.0)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()

    def test_junction_failure_returns_none(self):
        tmp, path, conn = make_db()
        try:
            long_haul = award_from(award_trip())
            too_early = cash_option(dep_time_local="2026-09-07 07:00",
                                    arr_time_local="2026-09-07 09:45")
            journey = routemaxx.assemble_journey2(
                conn, origin="SFO", destination="FRA", date="2026-09-06",
                shape="arr", dep_hub=None, arr_hub="LHR",
                leg_options=[long_haul, too_early])
            self.assertIsNone(journey)
        finally:
            conn.close(); db.close_pools(); tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
