"""Bundle 1 — Search · Watching · Trips: the saved-object model rules.

Pins the load-bearing behaviors:
- Award tiebreak: equal miles rank by LOWER fees; the winner and the reason
  ("$X more fees") ride on the rows (PRD §2.3).
- A saved watch keeps its original_query, full detail, and a history that
  starts at save time; Refresh appends a Snapshot; search-other-currency
  adds the opposite axis (PRD §3.1).
- Promote-to-trip copies into a planning trip; the watch STAYS and reads
  in_planning (PRD §4.2).
- Trip options are live objects with history; Confirm promotes one and
  ARCHIVES (never deletes) the rest; a search-source option materialises a
  real booking+segment (PRD §5.1).
- Dollars vs cents: Seats.aero taxes are divided by 100 exactly once
  upstream; everything here stores/compares dollars.
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from app import db, main, saved_objects
from app.integrations import ensure_schema
from app.integrations.awards import award_pricing, set_cash_fare, taxes_from_api


def seed_award(conn, *, source, miles, taxes_dollars, taxes_known=1,
               origin="SFO", destination="FRA", date="2026-08-18",
               cabin="J", seats=4, snapshot_id=None):
    if snapshot_id is None:
        snapshot_id = conn.execute(
            "INSERT INTO snapshots (ingested_at, source, classes_present,"
            " file_count) VALUES ('2026-07-21T00:00:00+00:00',"
            " 'seatsaero_api', 'J', 1)").lastrowid
    conn.execute(
        "INSERT INTO latest_awards (source, origin, destination,"
        " departure_date, cabin, mileage_cost, total_taxes, taxes_known,"
        " remaining_seats, direct, raw_available, snapshot_id, seatsaero_id)"
        " VALUES (?,?,?,?,?,?,?,?,?,1,1,?,?)",
        (source, origin, destination, date, cabin, miles, taxes_dollars,
         taxes_known, seats, snapshot_id, f"{source}-{miles}-{taxes_dollars}"))


DETAIL = {
    "kind": "flight",
    "origin": "SFO", "destination": "FRA", "date": "2026-08-18",
    "cabin": "business",
    "flight_numbers": ["UA926"], "airlines": ["United"], "aircraft": "787",
    "departs_at": "2026-08-18 19:20", "arrives_at": "2026-08-19 15:15",
    "duration_minutes": 655, "stops": 0, "often_delayed": True,
    "cash": {"price_usd": 600.0, "price_level": "typical"},
    "award": {"source": "united", "mileage_cost": 40000, "total_taxes": 6.0,
              "taxes_known": True, "remaining_seats": 9, "cpp": 1.485},
    "upgrade": {"pz": None, "pn": None},
}

QUERY = {"mode": "award", "origin": "SFO", "destination": "FRA",
         "date": "2026-08-18", "cabin": "business",
         "filters": {"programs": [], "stops": "any"}}


class Bundle1Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "cleared.db"
        db.init_db(self.db_path)
        conn = db.connect(self.db_path)
        ensure_schema(conn)
        conn.close()
        self._old_db_path = main.DB_PATH
        main.DB_PATH = self.db_path
        # Pin DISABLED external clients on the temp DB: tests must never fire
        # a real Seats.aero or SerpApi call (or reuse a stale temp path).
        from app import api_awards, api_serp
        api_serp.configure_serp(self.db_path, {"serpapi": {"api_key": ""}})
        api_awards.configure_awards(self.db_path, {"seatsaero": {"api_key": ""}})

    def tearDown(self):
        from app import api_awards, api_serp
        api_serp._client = None
        api_awards._client = None
        main.DB_PATH = self._old_db_path
        db.close_pools()
        self.temp.cleanup()

    def conn(self):
        conn = db.connect(self.db_path)
        ensure_schema(conn)
        return conn


class AwardTiebreak(Bundle1Base):
    """PRD §2.3: equal miles → lower fees wins, and the UI can say why."""

    def test_equal_miles_lower_fees_wins_with_reason(self):
        conn = self.conn()
        seed_award(conn, source="aeroplan", miles=40000, taxes_dollars=80.0)
        seed_award(conn, source="united", miles=40000, taxes_dollars=6.0)
        seed_award(conn, source="turkish", miles=45000, taxes_dollars=120.0)
        conn.commit()
        rows = award_pricing(conn, "2026-08-18", "SFO", "FRA", "business")["rows"]
        conn.close()
        self.assertEqual([r["source"] for r in rows],
                         ["united", "aeroplan", "turkish"])
        self.assertTrue(rows[0]["tiebreak"]["winner"])
        self.assertEqual(rows[1]["tiebreak"]["fee_delta"], 74.0)
        self.assertEqual(rows[1]["tiebreak"]["reason"], "$74 more fees")
        self.assertNotIn("tiebreak", rows[2])

    def test_unknown_taxes_rank_after_known_at_same_miles(self):
        conn = self.conn()
        seed_award(conn, source="lifemiles", miles=40000, taxes_dollars=None,
                   taxes_known=0)
        seed_award(conn, source="united", miles=40000, taxes_dollars=6.0)
        conn.commit()
        rows = award_pricing(conn, "2026-08-18", "SFO", "FRA", "business")["rows"]
        conn.close()
        self.assertEqual([r["source"] for r in rows], ["united", "lifemiles"])
        self.assertEqual(rows[1]["tiebreak"]["reason"], "taxes unknown")

    def test_cents_to_dollars_happens_exactly_once(self):
        # Seats.aero sends 8000 (cents); the model stores 80.0 (dollars).
        value, known = taxes_from_api(8000, "aeroplan")
        self.assertEqual((value, known), (80.0, True))


class WatchSavedObject(Bundle1Base):
    """PRD §3: a watch keeps query + full detail + history from save time."""

    def make_watch(self, **overrides):
        from app.api_serp import WatchIn, create_watch
        payload = {
            "origin": "SFO", "destination": "FRA",
            "departure_date": "2026-08-18", "cabin": "business",
            "original_query": QUERY, "detail": DETAIL,
            "tracked_axes": ["award"],
            "initial_snapshot": {
                "cash": {"value": 600.0, "detail": {"price_level": "typical"}},
                "award": {"value": 40000, "detail": {"source": "united",
                                                     "taxes": 6.0, "cpp": 1.485}},
            },
        }
        payload.update(overrides)
        return create_watch(WatchIn(**payload))

    def test_save_keeps_everything_and_seeds_history(self):
        watch = self.make_watch()
        self.assertEqual(watch["original_query"]["mode"], "award")
        self.assertEqual(watch["detail"]["award"]["mileage_cost"], 40000)
        self.assertEqual(watch["tracked_axes"], ["award"])
        conn = self.conn()
        snaps = saved_objects.watch_snapshots(conn, watch["id"])
        conn.close()
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0]["note"], "watch created")
        self.assertEqual(snaps[0]["award"], 40000)
        self.assertEqual(snaps[0]["cash"], 600.0)

    def test_refresh_reruns_original_query_and_appends_snapshot(self):
        from app.api_saved import refresh_watch
        watch = self.make_watch()
        conn = self.conn()
        seed_award(conn, source="united", miles=36000, taxes_dollars=6.0)
        conn.commit()
        conn.close()
        result = asyncio.run(refresh_watch(watch["id"]))
        # tracked_axes = award only: the refresh must not run cash.
        self.assertEqual(result["outcome"]["axes_run"], ["award"])
        snaps = result["snapshots"]
        self.assertEqual(len(snaps), 2)
        self.assertEqual(snaps[0]["note"], "refresh")
        self.assertEqual(snaps[0]["award"], 36000)
        # The stored detail re-priced too — the saved object never goes stale.
        conn = self.conn()
        row = conn.execute("SELECT detail FROM watches WHERE id=?",
                           (watch["id"],)).fetchone()
        conn.close()
        self.assertEqual(json.loads(row["detail"])["award"]["mileage_cost"], 36000)

    def test_other_currency_adds_axis_and_snapshot(self):
        from app.api_saved import AxisIn, add_watch_axis
        watch = self.make_watch()
        result = asyncio.run(add_watch_axis(watch["id"], AxisIn(axis="cash")))
        self.assertEqual(result["tracked_axes"], ["award", "cash"])
        # SerpApi is not configured in tests: the cash axis records an error,
        # not a fabricated value — but the axis is now tracked for the nightly.
        conn = self.conn()
        row = conn.execute("SELECT tracked_axes FROM watches WHERE id=?",
                           (watch["id"],)).fetchone()
        conn.close()
        self.assertEqual(json.loads(row["tracked_axes"]), ["award", "cash"])

    def test_promote_keeps_watch_with_in_planning(self):
        from app.api_saved import PromoteIn, promote_watch
        watch = self.make_watch()
        result = promote_watch(watch["id"], PromoteIn(trip_name="Europe Return"))
        self.assertTrue(result["in_planning"])
        conn = self.conn()
        still = conn.execute("SELECT * FROM watches WHERE id=?",
                             (watch["id"],)).fetchone()
        self.assertIsNotNone(still)          # the watch STAYS
        self.assertTrue(saved_objects.watch_in_planning(conn, watch["id"]))
        trip = conn.execute("SELECT * FROM trips WHERE id=?",
                            (result["trip"]["id"],)).fetchone()
        self.assertEqual(trip["status"], "unconfirmed")
        option = conn.execute("SELECT * FROM trip_options WHERE id=?",
                              (result["option_id"],)).fetchone()
        self.assertEqual(option["watch_id"], watch["id"])
        self.assertEqual(option["source"], "search")
        detail = json.loads(option["detail"])
        self.assertEqual(detail["award"]["mileage_cost"], 40000)
        snaps = saved_objects.option_snapshots(conn, result["option_id"])
        self.assertEqual(snaps[0]["note"], "promoted from watch")
        conn.close()

    def test_stop_watching_after_promote_leaves_option(self):
        from app.api_saved import PromoteIn, promote_watch
        from app.api_serp import delete_watch
        watch = self.make_watch()
        result = promote_watch(watch["id"], PromoteIn())
        delete_watch(watch["id"])
        conn = self.conn()
        option = conn.execute("SELECT * FROM trip_options WHERE id=?",
                              (result["option_id"],)).fetchone()
        conn.close()
        self.assertIsNotNone(option)


class TripOptionLifecycle(Bundle1Base):
    """PRD §5.1: options are live; Confirm archives — never deletes."""

    def save_option(self, trip_id=None, trip_name="Europe Return", **kw):
        from app.api_saved import SaveTripOptionIn, save_trip_option
        detail = json.loads(json.dumps(DETAIL))
        detail.update(kw.pop("detail_overrides", {}))
        return save_trip_option(SaveTripOptionIn(
            trip_id=trip_id, trip_name=trip_name, direction="oneway",
            detail=detail, original_query=QUERY, **kw))

    def test_save_and_refresh_appends_history(self):
        from app.api_saved import refresh_trip_option
        saved = self.save_option()
        conn = self.conn()
        seed_award(conn, source="united", miles=44000, taxes_dollars=5.6)
        conn.commit()
        conn.close()
        result = asyncio.run(refresh_trip_option(saved["option_id"]))
        self.assertTrue(result["repriced"])
        snaps = result["snapshots"]
        self.assertEqual(len(snaps), 2)      # created + refresh
        self.assertEqual(snaps[0]["award"], 44000)
        self.assertEqual(snaps[1]["note"], "created")
        # original_query mode=award → refresh ran award only.
        self.assertEqual(result["axes_run"], ["award"])

    def test_confirm_archives_siblings_and_materialises_booking(self):
        from app.api_saved import ConfirmIn, confirm_trip_option
        first = self.save_option()
        trip_id = first["trip"]["id"]
        second = self.save_option(trip_id=trip_id, detail_overrides={
            "flight_numbers": ["LH455"],
            "award": {"source": "aeroplan", "mileage_cost": 40000,
                      "total_taxes": 80.0, "taxes_known": True},
        })
        third = self.save_option(trip_id=trip_id)
        result = confirm_trip_option(second["option_id"], ConfirmIn())
        self.assertEqual(result["archived_options"], 2)
        conn = self.conn()
        statuses = {r["id"]: r["status"] for r in conn.execute(
            "SELECT id, status FROM trip_options WHERE trip_id=?", (trip_id,))}
        self.assertEqual(statuses[second["option_id"]], "confirmed")
        self.assertEqual(statuses[first["option_id"]], "archived")
        self.assertEqual(statuses[third["option_id"]], "archived")
        trip = conn.execute("SELECT * FROM trips WHERE id=?", (trip_id,)).fetchone()
        self.assertEqual(trip["status"], "confirmed")
        self.assertEqual(trip["confirmed_option_id"], second["option_id"])
        # The award-currency booking carries fees as paid, plus a real segment.
        booking = conn.execute("SELECT * FROM bookings WHERE trip_id=?",
                               (trip_id,)).fetchone()
        self.assertEqual(booking["total_paid"], 80.0)
        self.assertIn("40,000 mi via AEROPLAN", booking["notes"])
        segment = conn.execute("SELECT * FROM segments WHERE booking_id=?",
                               (booking["id"],)).fetchone()
        self.assertEqual(segment["flight_number"], "LH455")
        self.assertEqual(segment["origin"], "SFO")
        conn.close()

    def test_archived_options_survive_and_stay_viewable(self):
        from app.api_saved import ConfirmIn, confirm_trip_option, get_trip_option
        first = self.save_option()
        second = self.save_option(trip_id=first["trip"]["id"])
        confirm_trip_option(first["option_id"], ConfirmIn())
        archived = get_trip_option(second["option_id"])
        self.assertEqual(archived["status"], "archived")
        self.assertEqual(archived["detail"]["origin"], "SFO")
        self.assertGreaterEqual(len(archived["snapshots"]), 1)

    def test_summary_totals_use_award_fees_when_award_present(self):
        # Dollars discipline: an award option's out-of-pocket is its FEES in
        # dollars (taxes already ÷100 upstream), not fees+miles or cents.
        summary = saved_objects.summary_from_detail(DETAIL)
        self.assertEqual(summary["total_out_of_pocket"], 6.0)
        self.assertEqual(summary["total_miles"], 40000)
        self.assertEqual(summary["cash_usd"], 600.0)


class CashReference(Bundle1Base):
    """Award mode shows cached cash — never fires a fresh search (PRD §2.1)."""

    def test_reference_returns_banked_per_flight_fares(self):
        from app.api_saved import cash_reference
        conn = self.conn()
        set_cash_fare(conn, "UA926", "2026-08-18", "business", 600.0)
        conn.execute(
            "INSERT INTO cash_observations (origin,destination,departure_date,"
            "cabin,flight_numbers,price_usd,price_level,fetched_at)"
            " VALUES ('SFO','FRA','2026-08-18','business','[\"AS790\"]',460.0,"
            "'typical','2026-07-20T00:00:00+00:00')")
        conn.commit()
        conn.close()
        ref = cash_reference("SFO", "FRA", "2026-08-18", "business")
        self.assertEqual(ref["route_best"]["price_usd"], 460.0)
        self.assertEqual(ref["flight_fares"]["UA926"]["cash_fare"], 600.0)


class WatchingPayload(Bundle1Base):
    def test_watching_carries_saved_object_fields(self):
        from app.api_serp import WatchIn, create_watch, watching
        from app.api_saved import PromoteIn, promote_watch
        watch = create_watch(WatchIn(
            origin="SFO", destination="FRA", departure_date="2026-08-18",
            cabin="business", original_query=QUERY, detail=DETAIL,
            tracked_axes=["award"],
            initial_snapshot={"award": {"value": 40000, "detail": {}}}))
        promote_watch(watch["id"], PromoteIn())
        payload = watching()
        row = next(w for w in payload["watches"] if w["id"] == watch["id"])
        self.assertTrue(row["in_planning"])
        self.assertEqual(row["tracked"], ["award"])
        self.assertEqual(row["detail"]["origin"], "SFO")
        self.assertEqual(len(row["snapshots"]), 1)


if __name__ == "__main__":
    unittest.main()
