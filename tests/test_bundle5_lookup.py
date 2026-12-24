"""Bundle 5 — the shared airport/city resolver (app.airport_lookup).

Rank by query match, never by distance. Regression anchors: the two live
failures where SerpApi autocomplete dropped airport-type items (kgmid id, no
airports[]) so "SFO" surfaced Sforzesca/Milan and "FRA" surfaced everything
except Frankfurt.
"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app import airport_lookup, db

AIRPORTS = [
    # iata, name, city, country, lat, lon
    ("SFO", "San Francisco International Airport", "San Francisco",
     "United States", 37.619, -122.375),
    ("SJC", "Norman Y. Mineta San Jose International Airport", "San Jose",
     "United States", 37.363, -121.929),
    ("OAK", "Metropolitan Oakland International Airport", "Oakland",
     "United States", 37.721, -122.221),
    ("SFB", "Orlando Sanford International Airport", "Sanford",
     "United States", 28.778, -81.237),
    ("FRA", "Frankfurt am Main Airport", "Frankfurt", "Germany",
     50.033, 8.571),
    ("MXP", "Milano Malpensa Airport", "Milan", "Italy", 45.63, 8.723),
    ("LIN", "Milan Linate Airport", "Milan", "Italy", 45.445, 9.277),
    ("CDG", "Charles de Gaulle International Airport", "Paris", "France",
     49.013, 2.55),
]


class LookupBase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        path = Path(self._tmp.name) / "t.db"
        db.init_db(path)
        self.conn = db.connect(path)
        self.conn.executemany(
            "INSERT INTO ref_airports (iata, name, city, country,"
            " latitude, longitude) VALUES (?,?,?,?,?,?)", AIRPORTS)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        db.close_pools()
        self._tmp.cleanup()

    def iatas(self, q, **kw):
        out = []
        for s in airport_lookup.suggest(self.conn, q, **kw):
            out.append(s["code"] if s["type"] == "region"
                       else s["airports"][0]["iata"])
        return out


class ExactIata(LookupBase):
    def test_sfo_regression_top_is_sfo_not_milan(self):
        got = self.iatas("SFO", home="SFO")
        self.assertEqual(got[0], "SFO")
        self.assertNotIn("MXP", got)
        self.assertNotIn("LIN", got)

    def test_fra_regression_top_is_frankfurt(self):
        got = self.iatas("FRA", home="SFO")
        self.assertEqual(got[0], "FRA")

    def test_case_insensitive(self):
        self.assertEqual(self.iatas("sfo")[0], "SFO")

    def test_distant_exact_match_beats_nearby_nonmatch(self):
        # Bay Area home; Frankfurt is ~5,700 mi away yet must be first.
        got = self.iatas("FRA", home="SFO")
        self.assertEqual(got[0], "FRA")


class IataPrefix(LookupBase):
    def test_prefix_matches_and_home_breaks_tie(self):
        got = self.iatas("SF", home="SFO")
        self.assertEqual(got[0], "SFO")     # exact beats prefix
        self.assertIn("SFB", got)           # prefix tier present


class CityName(LookupBase):
    def test_city_name_surfaces_local_airports(self):
        got = self.iatas("San Francisco", home="SFO")
        self.assertEqual(got[0], "SFO")

    def test_airport_name_matches(self):
        got = self.iatas("Malpensa")
        self.assertEqual(got[0], "MXP")

    def test_frankfurt_by_name(self):
        self.assertEqual(self.iatas("Frankfurt")[0], "FRA")


class MetroCodes(LookupBase):
    def test_metro_exact_code(self):
        got = self.iatas("QBA")
        self.assertEqual(got[0], "QBA")

    def test_metro_by_name_contains(self):
        self.assertIn("QBA", self.iatas("bay area"))

    def test_city_query_groups_metro_after_airports(self):
        got = self.iatas("San Francisco", home="SFO")
        self.assertIn("QBA", got)
        self.assertLess(got.index("SFO"), got.index("QBA"))

    def test_metro_never_outranks_exact_iata(self):
        # "FRA" also matches PAR/QBA names via "France"/"Francisco".
        got = self.iatas("FRA", home="SFO")
        self.assertEqual(got[0], "FRA")


class Distances(LookupBase):
    def test_distance_from_home_only(self):
        rows = airport_lookup.suggest(self.conn, "FRA", home="SFO")
        fra = next(a for s in rows if s["type"] == "airport"
                   for a in s["airports"] if a["iata"] == "FRA")
        self.assertIsNotNone(fra["distance"])
        miles = float(fra["distance"].split()[0].replace(",", ""))
        self.assertAlmostEqual(miles, 5680, delta=120)  # SFO→FRA great circle

    def test_no_home_means_no_distance(self):
        rows = airport_lookup.suggest(self.conn, "FRA", home=None)
        for s in rows:
            if s["type"] == "airport":
                for a in s["airports"]:
                    self.assertIsNone(a["distance"])

    def test_home_airport_itself_shows_no_distance(self):
        rows = airport_lookup.suggest(self.conn, "SFO", home="SFO")
        self.assertIsNone(rows[0]["airports"][0]["distance"])


if __name__ == "__main__":
    unittest.main()
