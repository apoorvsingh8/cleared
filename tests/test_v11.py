"""v1.1 bundle — behavioral changes pinned.

- A1: the shared drawer no longer ships any booking verdict (v1.2 removed
  the COMING SOON placeholder AND the balance-only "short by"); the
  transfer-partners list stays. Pinned at the source so the verdict cannot
  be silently reintroduced.
- A2: GET /api/alerts excludes acknowledged alerts — dismiss leaves the band.
- C3: cpp_shows_bonus toggle actually changes cpp when on, raw when off.
- C4: the FX backfill re-normalizes pre-patch non-USD rows exactly once.
"""

import tempfile
import unittest
from pathlib import Path

from app import db, main
from app.integrations import ensure_schema

ROOT = Path(__file__).resolve().parent.parent


class V11Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "cleared.db"
        db.init_db(self.db_path)
        conn = db.connect(self.db_path)
        ensure_schema(conn)
        conn.close()
        self._old_db_path = main.DB_PATH
        main.DB_PATH = self.db_path
        # Pin DISABLED external clients: tests must never fire real calls.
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


class A1SharedDrawerVerdict(unittest.TestCase):
    """v1.2: the shared drawer no longer ships ANY booking verdict — the
    COMING SOON placeholder and the balance-only "short by" are both gone.
    The transfer-partners list stays (it is correct)."""

    def test_detail_js_removes_booking_verdict(self):
        src = (ROOT / "static" / "detail.js").read_text()
        self.assertNotIn("COMING SOON", src)
        self.assertNotIn("rmx-soon-tag", src)
        self.assertNotIn("short by ${", src)  # the rendered verdict template
        self.assertNotIn("Can you book it", src)
        self.assertNotIn("You can book this", src)
        # partners rendering stays — it is correct and user-highlighted
        self.assertIn("Transfer partners", src)
        self.assertIn('class: "partners"', src)


class A2DismissedAlertsLeaveTheBand(V11Base):
    def _fire_alert(self, conn):
        watch_id = conn.execute(
            "INSERT INTO watches (origin, destination, departure_date, cabin,"
            " label, created_at) VALUES ('SFO','FRA','2026-08-18','business',"
            " 'test', '2026-07-22T00:00:00+00:00')").lastrowid
        alert_id = conn.execute(
            "INSERT INTO watch_alerts (watch_id, kind, threshold, value,"
            " fired_at) VALUES (?, 'cash_below', 600, 550,"
            " '2026-07-22T01:00:00+00:00')", (watch_id,)).lastrowid
        conn.commit()
        return alert_id

    def test_ack_removes_alert_from_open_list(self):
        from app import api_serp
        conn = self.conn()
        alert_id = self._fire_alert(conn)
        conn.close()
        before = api_serp.open_alerts()["alerts"]
        self.assertEqual([a["id"] for a in before], [alert_id])
        api_serp.acknowledge_alert(alert_id)
        after = api_serp.open_alerts()["alerts"]
        self.assertEqual(after, [], "dismissed alert must leave the band")

    def test_unacknowledged_alerts_still_surface(self):
        from app import api_serp
        conn = self.conn()
        first = self._fire_alert(conn)
        second = self._fire_alert(conn)
        conn.close()
        api_serp.acknowledge_alert(first)
        remaining = [a["id"] for a in api_serp.open_alerts()["alerts"]]
        self.assertEqual(remaining, [second])


class B5DiscoverBadgeCanonicalTiebreak(V11Base):
    """The Discover badge's best-award selector must follow the canonical
    order: at equal miles the LOWER known fees win (E2E G3's coverage gap)."""

    def _seed(self, conn, source, miles, taxes, taxes_known=1):
        snap = conn.execute(
            "INSERT INTO snapshots (ingested_at, source, classes_present,"
            " file_count) VALUES ('2026-07-22T00:00:00+00:00',"
            " 'seatsaero_api', 'J', 1)").lastrowid
        conn.execute(
            "INSERT INTO latest_awards (source, origin, destination,"
            " departure_date, cabin, mileage_cost, total_taxes, taxes_known,"
            " remaining_seats, direct, raw_available, snapshot_id, seatsaero_id)"
            " VALUES (?,?,?,?,?,?,?,?,4,1,1,?,?)",
            (source, "SFO", "FRA", "2099-08-18", "J", miles, taxes,
             taxes_known, snap, f"{source}-{miles}"))

    def test_equal_miles_lower_fees_wins(self):
        from app.api_serp import _award_badge
        conn = self.conn()
        self._seed(conn, "aeroplan", 40000, 80.0)
        self._seed(conn, "united", 40000, 6.0)
        conn.commit()
        badge = _award_badge(conn, ["SFO"], "FRA", "J", 600.0, 1.4)
        conn.close()
        self.assertEqual(badge["state"], "available")
        self.assertEqual(badge["source"], "united",
                         "at 40k/40k the $6-fees program must win, not $80")

    def test_unknown_taxes_lose_to_known_at_equal_miles(self):
        from app.api_serp import _award_badge
        conn = self.conn()
        self._seed(conn, "lifemiles", 40000, None, taxes_known=0)
        self._seed(conn, "united", 40000, 6.0)
        conn.commit()
        badge = _award_badge(conn, ["SFO"], "FRA", "J", 600.0, 1.4)
        conn.close()
        self.assertEqual(badge["source"], "united")

    def test_badge_query_uses_the_canonical_clause(self):
        # the aliased clause IS the canonical order — no drift possible
        import inspect
        from app import api_serp
        from app.integrations.awards import AWARD_ORDER_SQL, award_order_sql
        self.assertEqual(award_order_sql("a").replace("a.", ""), AWARD_ORDER_SQL)
        self.assertIn("award_order_sql('a')",
                      inspect.getsource(api_serp._award_badge))


class B2ExcludeBasicFollowsTheToggle(V11Base):
    """SerpApi results carry no fare-brand field (v1.1 live probe), so the
    request-level exclude_basic param is the ONLY working exclusion. It must
    follow the user's toggle — previously it was forced on for every
    US-domestic economy search, contradicting the toggle's off default."""

    def _seed_airports(self, conn):
        conn.executemany(
            "INSERT OR REPLACE INTO ref_airports (iata, name, city, country)"
            " VALUES (?,?,?,?)",
            [("SFO", "San Francisco Intl", "San Francisco", "United States"),
             ("EWR", "Newark Liberty", "Newark", "United States"),
             ("FRA", "Frankfurt", "Frankfurt", "Germany")])
        conn.commit()

    def _payload(self, **kw):
        from app.api_serp import CashSearchIn
        base = {"origin": "SFO", "destination": "EWR",
                "date": "2026-08-18", "cabin": "economy"}
        base.update(kw)
        return CashSearchIn(**base)

    def test_toggle_off_keeps_basic_fares(self):
        from app.api_serp import _should_exclude_basic
        conn = self.conn()
        self._seed_airports(conn)
        self.assertFalse(_should_exclude_basic(
            conn, self._payload(exclude_basic=False), "SFO", "EWR"))
        conn.close()

    def test_toggle_on_us_domestic_economy_excludes(self):
        from app.api_serp import _should_exclude_basic
        conn = self.conn()
        self._seed_airports(conn)
        self.assertTrue(_should_exclude_basic(
            conn, self._payload(exclude_basic=True), "SFO", "EWR"))
        conn.close()

    def test_legality_gate_stays(self):
        from app.api_serp import _should_exclude_basic
        conn = self.conn()
        self._seed_airports(conn)
        # non-US route: never sent, even with the toggle on
        self.assertFalse(_should_exclude_basic(
            conn, self._payload(exclude_basic=True, destination="FRA"),
            "SFO", "FRA"))
        # non-economy cabin: never sent
        self.assertFalse(_should_exclude_basic(
            conn, self._payload(exclude_basic=True, cabin="business"),
            "SFO", "EWR"))
        conn.close()


class B3AvailabilityTripsFlow(V11Base):
    """v1.1 B3 root cause: /search?include_trips names the per-trip detail
    AvailabilityTrips; the parser read only Trips/JTrips, so
    latest_award_itineraries stayed empty and the booked-segment award
    fallback could never fire. Pin the whole path: parse -> store -> match."""

    RAW = {
        "ID": "avail-1", "Source": "united", "Date": "2026-09-10",
        "OriginAirport": "SFO", "DestinationAirport": "FRA",
        "JAvailable": True, "JMileageCost": 80000, "JTotalTaxes": 560,
        "JRemainingSeats": 4, "JDirect": True,
        "AvailabilityTrips": [
            {"ID": "trip-J", "Cabin": "business", "MileageCost": 80000,
             "TotalTaxes": 560, "RemainingSeats": 4, "Stops": 0,
             "FlightNumbers": "UA926", "Carriers": "United",
             "DepartsAt": "2026-09-10 19:20", "ArrivesAt": "2026-09-11 15:15"},
            {"ID": "trip-Y", "Cabin": "economy", "MileageCost": 40000,
             "TotalTaxes": 560, "RemainingSeats": 9, "Stops": 0,
             "FlightNumbers": "UA926", "Carriers": "United"},
        ],
    }

    def test_availability_trips_are_parsed_per_cabin(self):
        from app.integrations.awards import normalise_availability
        rows = normalise_availability(self.RAW)
        j_row = next(r for r in rows if r["cabin"] == "J")
        self.assertEqual(len(j_row["trips"]), 1, "J row gets only the J trip")
        self.assertEqual(j_row["trips"][0]["flight_numbers"], "UA926")
        y_row = next(r for r in rows if r["cabin"] == "Y")
        self.assertEqual(len(y_row["trips"]), 1)

    def test_itineraries_stored_and_fallback_matches(self):
        from app.integrations.awards import (
            booked_segment_fallbacks, normalise_availability, store_awards)
        conn = self.conn()
        store_awards(conn, normalise_availability(self.RAW),
                     sources=["united"],
                     scopes=[{"source": "united", "origin": "SFO",
                              "destination": "FRA", "cabin": "*",
                              "scope_kind": "search"}])
        n = conn.execute(
            "SELECT COUNT(*) FROM latest_award_itineraries"
            " WHERE flight_key IS NOT NULL AND flight_key != ''").fetchone()[0]
        self.assertGreaterEqual(n, 1, "itineraries must persist from a search")
        # a confirmed booking on the same flight/date/route...
        trip_id = conn.execute(
            "INSERT INTO trips (name, status) VALUES ('B3', 'confirmed')").lastrowid
        booking_id = conn.execute(
            "INSERT INTO bookings (trip_id, confirmation, total_paid, currency)"
            " VALUES (?, 'ABC123', 1200, 'USD')", (trip_id,)).lastrowid
        conn.execute(
            "INSERT INTO segments (booking_id, seq, flight_number, origin,"
            " destination, departure_date, upgrade_status)"
            " VALUES (?, 1, 'UA926', 'SFO', 'FRA', '2026-09-10', 'waitlisted')",
            (booking_id,))
        conn.commit()
        matches = booked_segment_fallbacks(conn)
        conn.close()
        self.assertEqual(len(matches), 1, "the fallback must fire")
        self.assertEqual(matches[0]["awards"][0]["source"], "united")


class C3CppShowsBonusToggle(V11Base):
    """The Display toggle is now functional: OFF (default) keeps cpp raw;
    ON shows bonus-adjusted cpp, labelled, with raw riding along. Ranking
    and the separate bonus flag are untouched either way."""

    def _seed_award(self, conn):
        import datetime
        from unittest.mock import patch
        clock = patch("app.enrichment._today", return_value=datetime.date(2026, 7, 22))
        clock.start()
        self.addCleanup(clock.stop)
        # aeroplan has a live 30% bonus in config/reference (through 08-31)
        snap = conn.execute(
            "INSERT INTO snapshots (ingested_at, source, classes_present,"
            " file_count) VALUES ('2026-07-22T00:00:00+00:00',"
            " 'seatsaero_api', 'J', 1)").lastrowid
        conn.execute(
            "INSERT INTO latest_awards (source, origin, destination,"
            " departure_date, cabin, mileage_cost, total_taxes, taxes_known,"
            " remaining_seats, direct, raw_available, snapshot_id, seatsaero_id)"
            " VALUES ('aeroplan','SFO','FRA','2026-08-18','J',40000,80.0,1,"
            " 4,1,1,?,'c3-a')", (snap,))
        conn.commit()

    def _rows(self, conn):
        from app.integrations.awards import award_pricing, set_cash_fare
        set_cash_fare(conn, "UA926", "2026-08-18", "J", 2095.0)
        return award_pricing(conn, "2026-08-18", "SFO", "FRA", "business",
                             flight_number="UA926")["rows"]

    def test_off_by_default_cpp_stays_raw(self):
        conn = self.conn()
        self._seed_award(conn)
        row = self._rows(conn)[0]
        conn.close()
        self.assertEqual(row["cpp"], 5.038)          # (2095-80)/40000*100
        self.assertNotIn("cpp_bonus_adjusted", row)
        self.assertTrue(row["transfer_bonus_live"])  # flag intact regardless

    def test_on_shows_adjusted_and_labelled(self):
        conn = self.conn()
        self._seed_award(conn)
        conn.execute("INSERT INTO settings (key, value)"
                     " VALUES ('cpp_shows_bonus','1')")
        conn.commit()
        row = self._rows(conn)[0]
        conn.close()
        self.assertEqual(row["cpp_raw"], 5.038)
        self.assertEqual(row["cpp_bonus_pct"], 0.30)   # fraction, UI-ready
        self.assertTrue(row["cpp_bonus_adjusted"])
        self.assertEqual(row["cpp"], round(5.038 * 1.30, 3))
        self.assertTrue(row["transfer_bonus_live"])

    def test_display_default_is_off(self):
        from app.api_v2 import get_display
        self.assertFalse(get_display()["cpp_shows_bonus"])


class C1BonusFilesCrossCheck(unittest.TestCase):
    """The two transfer-bonus files stay split by design; this drift check
    is the alarm the split requires. Fixtures pin the mechanics (unit
    normalisation, id normalisation, airline-only scope, all three
    disagreement kinds); the live files' state is reported, not asserted."""

    from datetime import date as _date
    DAY = _date(2026, 7, 22)

    REF = {"_meta": {"last_updated": "2026-07-15"}, "bonuses": [
        {"from": "amex_mr", "to": "aeroplan", "bonus_pct": 30,
         "starts": "2026-07-01", "ends": "2026-08-31"},
        {"from": "amex_mr", "to": "virginatlantic", "bonus_pct": 20,
         "starts": "2026-06-01", "ends": "2026-07-31"},
        {"from": "chase_ur", "to": "flyingblue", "bonus_pct": 25,
         "starts": "2026-07-10", "ends": "2026-08-15"},
    ]}
    WAL = {"_meta": {"captured_on": "2026-07-21"}, "bonuses": [
        # same bonus, different id style + fractional units -> agree
        {"from_program": "amex_mr", "to_program": "aeroplan",
         "to_kind": "airline", "bonus_pct": 0.30, "ends_on": "2026-08-31"},
        # pct mismatch
        {"from_program": "amex_mr", "to_program": "virgin_atlantic",
         "to_kind": "airline", "bonus_pct": 0.30, "ends_on": "2026-07-31"},
        # hotel programs are out of scope, never drift
        {"from_program": "chase_ur", "to_program": "ihg",
         "to_kind": "hotel", "bonus_pct": 1.0, "ends_on": "2026-07-30"},
        # wallet-only airline bonus
        {"from_program": "rove", "to_program": "qantas",
         "to_kind": "airline", "bonus_pct": 0.5, "ends_on": "2026-08-14"},
    ]}

    def check(self):
        from app import enrichment
        return enrichment.bonus_files_cross_check(
            on=self.DAY, reference=self.REF, wallet=self.WAL)

    def test_matching_bonus_across_conventions_agrees(self):
        kinds = {(d["issuer"], d["program"]): d["kind"]
                 for d in self.check()["disagreements"]}
        self.assertNotIn(("amexmr", "aeroplan"), kinds,
                         "30 int-percent vs 0.30 fraction is the SAME bonus")

    def test_all_three_disagreement_kinds_flagged(self):
        kinds = {(d["issuer"], d["program"]): d["kind"]
                 for d in self.check()["disagreements"]}
        self.assertEqual(kinds[("amexmr", "virginatlantic")], "pct_mismatch")
        self.assertEqual(kinds[("chaseur", "flyingblue")], "reference_only")
        self.assertEqual(kinds[("rove", "qantas")], "wallet_only")

    def test_hotel_bonuses_are_not_drift(self):
        programs = [d["program"] for d in self.check()["disagreements"]]
        self.assertNotIn("ihg", programs)

    def test_expired_windows_do_not_fire(self):
        from datetime import date
        from app import enrichment
        result = enrichment.bonus_files_cross_check(
            on=date(2026, 9, 15), reference=self.REF, wallet=self.WAL)
        self.assertTrue(result["agree"])

    def test_agree_gates_on_conflicts_only(self):
        """2.1 F3: coverage gaps between two intentionally different-scope
        files must not hold the alarm red — only a value conflict does."""
        from app import enrichment
        result = self.check()
        # split is clean: conflicts = pct_mismatch, coverage = the rest
        self.assertEqual([d["kind"] for d in result["conflicts"]],
                         ["pct_mismatch"])
        self.assertTrue({d["kind"] for d in result["coverage"]}
                        <= {"reference_only", "wallet_only"})
        self.assertFalse(result["agree"])   # the fixture's genuine conflict
        # remove the conflicting pair → only coverage gaps remain, and the
        # alarm goes green WITHOUT hiding them
        wal = {"_meta": self.WAL["_meta"],
               "bonuses": [b for b in self.WAL["bonuses"]
                           if b.get("to_program") != "virgin_atlantic"]}
        clean = enrichment.bonus_files_cross_check(
            on=self.DAY, reference=self.REF, wallet=wal)
        self.assertTrue(clean["agree"])
        self.assertEqual(clean["conflicts"], [])
        self.assertGreater(len(clean["coverage"]), 0)


class B6NoRateCurrencyStaysFace(unittest.TestCase):
    """FX fallback at the latest_awards ingest edge: a currency absent from
    fx_rates.json keeps the FACE value and is marked unconverted — a rate is
    never invented (E2E H8's coverage gap; solver edge already pinned in
    test_routemaxx.FxAtProviderEdge)."""

    def test_ingest_keeps_face_and_flags_unconverted(self):
        from app.integrations.awards import normalise_availability
        row = normalise_availability({
            "ID": "x1", "Source": "aeroplan", "Date": "2026-09-03",
            "OriginAirport": "ZRH", "DestinationAirport": "SFO",
            "JAvailable": True, "JMileageCost": 75000, "JTotalTaxes": 20400,
            "TaxesCurrency": "XXX",   # not in fx_rates.json
        })[0]
        self.assertEqual(row["total_taxes"], 204.0)   # face, cents/100 only
        self.assertFalse(row["fx_converted"])
        self.assertEqual(row["taxes_currency"], "XXX")
        self.assertEqual(row["taxes_native"], 204.0)

    def test_rates_file_has_no_xxx(self):
        from app import fx
        self.assertNotIn("XXX", fx.rates())


class C4FxBackfill(V11Base):
    """scripts/fx_backfill.py: converts ONLY pre-boundary rows of non-USD
    billed sources, exactly once, with an auditable log."""

    def _seed(self, conn, *, source, taxes, ingested_at, origin="ZRH"):
        snap = conn.execute(
            "INSERT INTO snapshots (ingested_at, source, classes_present,"
            " file_count) VALUES (?, 'seatsaero_api', 'J', 1)",
            (ingested_at,)).lastrowid
        conn.execute(
            "INSERT INTO latest_awards (source, origin, destination,"
            " departure_date, cabin, mileage_cost, total_taxes, taxes_known,"
            " remaining_seats, direct, raw_available, snapshot_id, seatsaero_id)"
            " VALUES (?,?,?,?,?,?,?,?,4,1,1,?,?)",
            (source, origin, "SFO", "2026-09-03", "J", 75000, taxes, 1,
             snap, f"{source}-{origin}-{taxes}"))

    def test_scope_conversion_and_idempotency(self):
        from scripts.fx_backfill import backfill
        conn = self.conn()
        # pre-boundary aeroplan: face CAD 204.00 -> must convert
        self._seed(conn, source="aeroplan", taxes=204.0,
                   ingested_at="2026-07-22T01:08:22+00:00")
        # post-boundary aeroplan: already USD -> untouched
        self._seed(conn, source="aeroplan", taxes=144.96, origin="MXP",
                   ingested_at="2026-07-22T16:31:07+00:00")
        # pre-boundary united: USD-billed -> untouched
        self._seed(conn, source="united", taxes=151.03,
                   ingested_at="2026-07-22T01:08:22+00:00")
        conn.commit()
        result = backfill(conn)
        self.assertEqual(result["converted"], 1)
        rows = {(r[0], r[1]): r[2] for r in conn.execute(
            "SELECT source, origin, total_taxes FROM latest_awards"
            " WHERE taxes_known=1")}
        self.assertEqual(rows[("aeroplan", "ZRH")], 144.96)  # 204 x 0.710581
        self.assertEqual(rows[("aeroplan", "MXP")], 144.96)  # untouched
        self.assertEqual(rows[("united", "ZRH")], 151.03)    # untouched
        log = conn.execute("SELECT face_value, usd_value, currency"
                           " FROM fx_backfill_log").fetchall()
        self.assertEqual([tuple(r) for r in log], [(204.0, 144.96, "CAD")])
        # idempotent: the second run converts nothing and double-converts
        # nothing (144.96 must NOT become 103.0)
        again = backfill(conn)
        conn.close()
        self.assertEqual(again["converted"], 0)
        self.assertEqual(again["skipped_already_logged"], 1)


if __name__ == "__main__":
    unittest.main()
