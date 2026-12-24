"""v2 logic tests: resolution, upgrade rules, upgrade state, pivot, patterns.

Run: python -m unittest tests.test_v2 -v
"""

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import db, queries_v2, refdata
from app.ingest.seatsaero_csv import SeatsAeroCsvIngester

HEADER = "departure_date,last_seen,flight_number,aircraft,origin_airport,destination_airport,inventory\n"


class V2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "test.db"
        db.init_db(self.db_path)
        self.conn = db.connect(self.db_path)
        refdata.load_ref_airports(self.conn)
        self.ingester = SeatsAeroCsvIngester(self.db_path, archive_root=None)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def ingest(self, name, lines):
        p = self.root / name
        p.write_text(HEADER + "".join(l + "\n" for l in lines))
        self.ingester.ingest([str(p)])
        p.unlink(missing_ok=True)

    # ---- reference data & resolution

    def test_ref_airports_loaded(self):
        sfo = refdata.resolve_airport(self.conn, "sfo")
        self.assertEqual(sfo["city"], "San Francisco")
        self.assertEqual(sfo["source"], "ref")

    def test_user_airport_wins_and_persists(self):
        """Acceptance #6: unknown code saved once, resolves next time."""
        self.assertIsNone(refdata.resolve_airport(self.conn, "XXQ"))
        self.conn.execute(
            "INSERT INTO user_airports (iata, name, created_at) VALUES ('XXQ','Test Field','now')")
        self.conn.commit()
        r = refdata.resolve_airport(self.conn, "XXQ")
        self.assertEqual((r["name"], r["source"]), ("Test Field", "user"))

    def test_flight_resolution_exact_and_inferred(self):
        """Acceptance #2 + #3: exact-date autofill, dated fallback, silent miss."""
        self.ingest("PNPZ Data PZ.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ2"])
        exact = refdata.resolve_flight(self.conn, "ua58", "2026-09-16")
        self.assertEqual((exact["origin"], exact["destination"], exact["inferred"]),
                         ("SFO", "FRA", False))
        other_date = refdata.resolve_flight(self.conn, "UA58", "2026-12-25")
        self.assertTrue(other_date["inferred"])
        self.assertEqual(other_date["origin"], "SFO")
        self.assertIsNone(refdata.resolve_flight(self.conn, "UA9999", "2026-09-16"))

    def test_user_flight_beats_observations(self):
        self.ingest("PNPZ Data PZ.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ2"])
        self.conn.execute(
            "INSERT INTO user_flights (flight_number, origin, destination, aircraft,"
            " updated_at) VALUES ('UA58','SFO','MUC','Boeing 787-9','now')")
        self.conn.commit()
        r = refdata.resolve_flight(self.conn, "UA58", "2026-09-16")
        self.assertEqual((r["destination"], r["source"]), ("MUC", "user"))

    # ---- upgrade rules

    def test_premium_plus_r_costs_30(self):
        """Acceptance #4: cabin Premium Plus + class R -> PZ, 30 PlusPoints."""
        rule = refdata.upgrade_rule("premium_plus", "R")
        self.assertEqual((rule["target_class"], rule["pluspoints"]), ("PZ", 30))

    def test_basic_economy_ineligible(self):
        """Acceptance #5: class N is not upgrade-eligible."""
        rule = refdata.upgrade_rule("economy", "N")
        self.assertFalse(rule["eligible"])

    def test_economy_tiers(self):
        self.assertEqual(refdata.upgrade_rule("economy", "W")["pluspoints"], 40)
        self.assertEqual(refdata.upgrade_rule("economy", "T")["pluspoints"], 80)
        rules = refdata.upgrade_rules_all("economy", "W")
        self.assertIn(("RN", 20), [(r["target_class"], r["pluspoints"]) for r in rules])

    def test_class_a_resolved_by_cabin(self):
        """A is first when cabin=first, Premium Plus (upgradeable) when cabin=premium_plus."""
        self.assertIsNone(refdata.upgrade_rule("first", "A"))
        self.assertEqual(refdata.upgrade_rule("premium_plus", "A")["pluspoints"], 30)

    # ---- upgrade state

    def seg(self, **kw):
        base = {"departure_date": "2026-09-16", "flight_number": "UA58",
                "origin": "SFO", "destination": "FRA", "operating_carrier": None,
                "cabin": "premium_plus", "fare_class": "R",
                "upgrade_status": "waitlisted", "upgrade_target_class": None}
        base.update(kw)
        return base

    def test_confirmable_now_with_balance(self):
        """Acceptance #7 + the v2 headline sentence."""
        self.ingest("PNPZ Data PZ.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ2"])
        self.conn.execute(
            "INSERT INTO assets (kind,label,amount,unit,updated_at)"
            " VALUES ('pluspoints','PlusPoints',60,'points','now')")
        self.conn.commit()
        u = queries_v2.segment_upgrade_state(self.conn, self.seg())
        self.assertEqual(u["state"], "confirmable")
        self.assertEqual(u["pluspoints"], 30)
        self.assertTrue(u["covered"])
        self.assertIn("Confirmable now", u["display"])

    def test_partner_metal(self):
        """Acceptance #8: LH-operated segment is flagged, not empty."""
        u = queries_v2.segment_upgrade_state(self.conn, self.seg(operating_carrier="LH"))
        self.assertEqual(u["state"], "partner")
        self.assertEqual(u["display"], "Not visible — operated by LH")

    def test_never_observed(self):
        self.ingest("PNPZ Data IN.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,IN2"])
        u = queries_v2.segment_upgrade_state(self.conn, self.seg())
        self.assertEqual(u["state"], "never_observed")
        self.assertIn("never observed", u["display"])

    def test_zero_state(self):
        self.ingest("PNPZ Data PZ.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ1"])
        self.ingest("PNPZ Data PZ (1).csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ0"])
        u = queries_v2.segment_upgrade_state(self.conn, self.seg())
        self.assertEqual(u["state"], "zero")

    def test_cleared(self):
        u = queries_v2.segment_upgrade_state(self.conn, self.seg(upgrade_status="cleared"))
        self.assertEqual(u["state"], "cleared")

    # ---- flight pivot & band

    def test_flight_pivot_one_row_six_classes(self):
        """Acceptance #11: one row per flight-date, classes inline."""
        self.ingest("PNPZ Data PZ.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ2"])
        self.ingest("PNPZ Data IN.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,IN4"])
        rows, total, _ = queries_v2.flight_table(self.conn)
        self.assertEqual(total, 1)
        r = rows[0]
        self.assertEqual((r["c_pz"], r["c_in"], r["c_pn"]), (2, 4, None))

    def test_band_totals_and_delta(self):
        # Same shape of export twice, so the two are comparable.
        self.ingest("PNPZ Data PZ.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ2",
                     "2026-10-06,Just now,UA969,Boeing 777-200,AMS,SFO,PZ3"])
        self.ingest("PNPZ Data PZ (1).csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ6",
                     "2026-10-06,Just now,UA969,Boeing 777-200,AMS,SFO,PZ3"])
        b = queries_v2.band(self.conn)
        self.assertTrue(b["comparable"])
        pz = next(c for c in b["cells"] if c["fare_class"] == "PZ")
        self.assertEqual(pz["total"], 9)
        self.assertEqual(pz["delta"], 4)   # 9 now vs 5 before
        zn = next(c for c in b["cells"] if c["fare_class"] == "ZN")
        self.assertIsNone(zn["total"])     # never ingested

    def test_no_delta_when_exports_differ_in_scope(self):
        """A 2-row export and a 6-row export are two different scrapes; the
        difference between them is not inventory movement."""
        self.ingest("PNPZ Data PZ.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ2",
                     "2026-10-06,Just now,UA969,Boeing 777-200,AMS,SFO,PZ3"])
        self.ingest("PNPZ Data PZ (1).csv",
                    [f"2026-09-{d},Just now,UA{d},Boeing 777-200,SFO,FRA,PZ2"
                     for d in range(11, 17)])
        cmp_ = queries_v2.comparability(self.conn)
        self.assertFalse(cmp_["comparable"])
        self.assertIn("differ in size", cmp_["reason"])
        b = queries_v2.band(self.conn)
        self.assertFalse(b["comparable"])
        self.assertTrue(all(c["delta"] is None for c in b["cells"]))
        rows, _, _ = queries_v2.flight_table(self.conn)
        self.assertTrue(all(r["d_pz"] is None for r in rows))

    def test_no_delta_when_class_sets_differ(self):
        self.ingest("PNPZ Data PZ.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ2"])
        self.ingest("PNPZ Data IN.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,IN2"])
        cmp_ = queries_v2.comparability(self.conn)
        self.assertFalse(cmp_["comparable"])
        self.assertIn("fare classes", cmp_["reason"])

    # ---- patterns

    def test_patterns_gated_below_three(self):
        self.ingest("PNPZ Data PZ.csv",
                    ["2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ2"])
        p = queries_v2.pattern_stats(self.conn, "2026-09-16", "UA58", "SFO", "FRA", "PZ")
        self.assertTrue(p["gated"])

    def test_never_observed_headline(self):
        """Acceptance #12: three zero snapshots -> 'never observed' headline."""
        for i in range(3):
            self.ingest(f"PNPZ Data PZ.csv",
                        [f"2026-09-16,Just now,UA58,Boeing 777-200,SFO,FRA,PZ0",
                         f"2026-09-16,Just now,UA{100 + i},Boeing 737,DEN,IAH,PZ{i + 1}"])
        p = queries_v2.pattern_stats(self.conn, "2026-09-16", "UA58", "SFO", "FRA", "PZ")
        self.assertFalse(p["gated"])
        self.assertTrue(p["never_observed"])
        self.assertIn("never observed", p["headline"])
        self.assertIn("days tracked", p["headline"])

    def test_distance(self):
        d = refdata.distance_km(self.conn, "SFO", "FRA")
        self.assertTrue(9000 < d < 9700, f"SFO-FRA computed {d}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
