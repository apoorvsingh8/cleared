"""Search 2.0 — deterministic backend coverage (QA plan §5).

The browser gestures cover the live flows; these unit tests pin the data
contracts the unified table depends on:
§1 award_pricing returns flight-tied itineraries alongside summary rows,
   with the same party-size visibility rule and canonical order.
§2 itinerary decoration: balance/reachable + live-bonus flag ride along.
"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app import db
from app.integrations.awards import award_pricing


def _seed(conn):
    from app.integrations.schema import ensure_schema
    ensure_schema(conn)
    conn.execute(
        "INSERT INTO snapshots (ingested_at,source,classes_present,file_count)"
        " VALUES ('2026-07-22T00:00:00+00:00','seatsaero_api','',1)")
    # route-level summaries: lufthansa has itineraries below; alaska does not
    for source, miles, taxes in (("lufthansa", 76463, 1404.0),
                                 ("alaska", 90000, 30.0)):
        conn.execute(
            "INSERT INTO latest_awards (source,departure_date,origin,"
            "destination,cabin,mileage_cost,total_taxes,taxes_known,"
            "remaining_seats,raw_available,snapshot_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,1)",
            (source, "2026-09-16", "SFO", "FRA", "J", miles, taxes, 1, 3, 1))
    # flight-tied itineraries: one visible, one with too few seats
    itins = [
        ("lufthansa", "LX39,LX1074", "LX39, LX1074", 76463, 1422.8, 1),
        ("lufthansa", "LH459,LH117", "LH459, LH117", 76463, 1404.0, 0),
    ]
    for source, key, numbers, miles, taxes, seats in itins:
        conn.execute(
            "INSERT INTO latest_award_itineraries (source,departure_date,"
            "origin,destination,cabin,itinerary_key,flight_key,flight_numbers,"
            "carriers,stops,aircraft,departs_at,arrives_at,mileage_cost,"
            "total_taxes,taxes_known,remaining_seats,raw_available,snapshot_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
            (source, "2026-09-16", "SFO", "FRA", "J", key, key, numbers,
             "LX", 1, '["Boeing 777-300ER","Airbus A220"]',
             "2026-09-16T19:35:00Z", "2026-09-17T18:10:00Z",
             miles, taxes, 1, seats, 1))
    conn.commit()


class ItinerariesRideAlong(unittest.TestCase):
    def test_pricing_returns_flight_tied_itineraries(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.connect(path)
            try:
                _seed(conn)
                pricing = award_pricing(conn, "2026-09-16", "SFO", "FRA",
                                        "business")
                # summaries unchanged
                self.assertEqual([r["source"] for r in pricing["rows"]],
                                 ["lufthansa", "alaska"])
                itins = pricing["itineraries"]
                # party-size rule: the 0-seat itinerary is hidden at size 1
                self.assertEqual(len(itins), 1)
                row = itins[0]
                self.assertEqual(row["flight_numbers"], "LX39, LX1074")
                self.assertEqual(row["mileage_cost"], 76463)
                # v1.2 removed the balance-only wallet verdict; only the
                # bonus flag rides along on award rows now
                self.assertIn("transfer_bonus_live", row)
                self.assertNotIn("balance", row)
                self.assertNotIn("reachable", row)
                self.assertNotIn("short_by", row)
            finally:
                conn.close()
                db.close_pools()

    def test_party_size_filters_itineraries(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.connect(path)
            try:
                _seed(conn)
                pricing = award_pricing(conn, "2026-09-16", "SFO", "FRA",
                                        "business", party_size=2)
                # the 1-seat itinerary drops too at party size 2
                self.assertEqual(pricing["itineraries"], [])
            finally:
                conn.close()
                db.close_pools()


if __name__ == "__main__":
    unittest.main()
