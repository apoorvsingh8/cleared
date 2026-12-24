"""Parser unit tests against the real sample rows from the spec.

Run from the project root:
    python -m unittest tests.test_parser -v
or simply:
    python -m tests.test_parser
"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from app.ingest.seatsaero_csv import (
    fare_class_from_filename,
    parse_file,
    parse_inventory,
    resolve_last_seen,
)

HEADER = "departure_date,last_seen,flight_number,aircraft,origin_airport,destination_airport,inventory\n"

# A fixed reference time standing in for the file mtime.
REF = datetime(2026, 7, 20, 15, 45, 30, tzinfo=timezone.utc)


def write_csv(dirname: str, name: str, body: str) -> Path:
    p = Path(dirname) / name
    p.write_text(HEADER + body)
    return p


class TestFilename(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(fare_class_from_filename("PNPZ Data PZ.csv"), "PZ")

    def test_increment_suffix(self):
        self.assertEqual(fare_class_from_filename("PNPZ Data PZ (1).csv"), "PZ")

    def test_all_classes(self):
        for c in ["IN", "PN", "PZ", "RN", "XN", "ZN"]:
            self.assertEqual(fare_class_from_filename(f"PNPZ Data {c}.csv"), c)

    def test_non_matching(self):
        self.assertIsNone(fare_class_from_filename("random.csv"))


class TestInventory(unittest.TestCase):
    def test_samples(self):
        self.assertEqual(parse_inventory("IN2"), ("IN", 2))
        self.assertEqual(parse_inventory("PZ4"), ("PZ", 4))
        self.assertEqual(parse_inventory("RN1"), ("RN", 1))

    def test_malformed(self):
        self.assertIsNone(parse_inventory("PZ"))
        self.assertIsNone(parse_inventory("4"))
        self.assertIsNone(parse_inventory(""))


class TestLastSeen(unittest.TestCase):
    def test_just_now(self):
        self.assertEqual(resolve_last_seen("Just now", REF), "2026-07-20T15:45:00+00:00")

    def test_hours(self):
        # Hours truncate to the hour boundary — no false precision.
        self.assertEqual(resolve_last_seen("4 hours ago", REF), "2026-07-20T11:00:00+00:00")

    def test_one_day(self):
        self.assertEqual(resolve_last_seen("1 day ago", REF), "2026-07-19T00:00:00+00:00")

    def test_four_days(self):
        self.assertEqual(resolve_last_seen("4 days ago", REF), "2026-07-16T00:00:00+00:00")

    def test_unrecognized(self):
        self.assertIsNone(resolve_last_seen("yesterday-ish", REF))


class TestParseFile(unittest.TestCase):
    def test_sample_rows(self):
        """The confirmed formats from spec §3.2, end to end."""
        body = (
            "2026-11-16,1 day ago,UA249,Boeing 737 MAX 8,BNA,ORD,IN2\n"
            "2026-11-16,4 hours ago,UA3410,Embraer E175,BNA,ORD,IN1\n"
            "2027-03-07,Just now,UA58,Boeing 777-200,SFO,FRA,IN4\n"
        )
        with tempfile.TemporaryDirectory() as d:
            pf = parse_file(write_csv(d, "PNPZ Data IN.csv", body), mtime=REF)
        self.assertEqual(pf.filename_class, "IN")
        self.assertEqual(len(pf.rows), 3)
        self.assertEqual(pf.skipped, 0)
        r = pf.rows[0]
        self.assertEqual((r.departure_date, r.flight_number, r.aircraft),
                         ("2026-11-16", "UA249", "Boeing 737 MAX 8"))
        self.assertEqual((r.origin, r.destination, r.fare_class, r.seats),
                         ("BNA", "ORD", "IN", 2))
        self.assertEqual(r.last_seen_raw, "1 day ago")
        self.assertEqual(r.last_seen_at, "2026-07-19T00:00:00+00:00")
        # Next-calendar-year date survives untouched.
        self.assertEqual(pf.rows[2].departure_date, "2027-03-07")

    def test_malformed_rows_skipped_not_fatal(self):
        body = (
            "2026-11-16,1 day ago,UA249,Boeing 737 MAX 8,BNA,ORD,PZ2\n"
            "not-a-date,1 day ago,UA1,Boeing 737,SFO,LAX,PZ1\n"     # bad date
            "2026-11-16,1 day ago,UA2,Boeing 737,SF,LAX,PZ1\n"      # bad airport
            "2026-11-16,1 day ago,UA3,Boeing 737,SFO,LAX,PZ\n"      # bad inventory
            "2026-12-01,Just now,UA4,Airbus A320,DEN,IAH,PZ3\n"
        )
        with tempfile.TemporaryDirectory() as d:
            pf = parse_file(write_csv(d, "PNPZ Data PZ.csv", body), mtime=REF)
        self.assertEqual(len(pf.rows), 2)
        self.assertEqual(pf.skipped, 3)

    def test_class_mismatch_warns_but_keeps_row_class(self):
        """Acceptance #6: a ZN file containing an IN3 row logs a mismatch warning."""
        body = (
            "2026-11-16,1 day ago,UA249,Boeing 737 MAX 8,BNA,ORD,ZN2\n"
            "2026-11-16,1 day ago,UA250,Boeing 737 MAX 8,ORD,BNA,IN3\n"
        )
        with tempfile.TemporaryDirectory() as d:
            pf = parse_file(write_csv(d, "PNPZ Data ZN.csv", body), mtime=REF)
        self.assertEqual(len(pf.rows), 2)
        self.assertTrue(any("does not match" in w for w in pf.warnings))
        # The row's own inventory prefix wins.
        self.assertEqual(pf.rows[1].fare_class, "IN")
        self.assertEqual(pf.rows[1].seats, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
