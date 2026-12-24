"""Focused acceptance tests for Cleared F4/F13 wallet behavior."""

import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from app import db, wallet


UTC = timezone.utc
AS_OF = date(2026, 7, 21)


class WalletTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "wallet.db"
        db.init_db(self.path)
        self.conn = db.connect(self.path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    @staticmethod
    def moment(year, month, day):
        return datetime(year, month, day, 12, tzinfo=UTC)

    def asset(self, **overrides):
        payload = {
            "program_code": "united", "kind": "miles", "label": "United miles",
            "amount": 100_000, "unit": "miles",
        }
        payload.update(overrides)
        return wallet.create_asset(self.conn, payload, now=self.moment(2026, 1, 1))

    def test_schema_support_tables_exist(self):
        names = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"card_credit_history", "redemption_asset_allocations",
                         "upgrade_state_history"} <= names)

    def test_balance_history_sparkline_burn_and_non_replenishable(self):
        asset = self.asset(spend_down=True)
        wallet.adjust_asset(self.conn, asset["id"], delta=10_000, reason="earn",
                            recorded_at=self.moment(2026, 2, 1))
        wallet.adjust_asset(self.conn, asset["id"], delta=-30_000, reason="redemption",
                            recorded_at=self.moment(2026, 3, 1))
        detail = wallet.asset_detail(self.conn, asset["id"], as_of=AS_OF)
        self.assertEqual(detail["amount"], 80_000)
        self.assertEqual([h["delta"] for h in detail["history"]],
                         [100_000, 10_000, -30_000])
        self.assertEqual(len(detail["sparkline"]), 3)
        self.assertAlmostEqual(detail["burn_rate_monthly"], 20_000 / 6, places=2)
        self.assertAlmostEqual(detail["runway_months"], 24.0, places=1)
        self.assertEqual(detail["non_replenishable"], 0)

    def test_inactivity_expiry_resets_on_redemption(self):
        asset = wallet.create_asset(self.conn, {
            "program_code": "aeroplan", "kind": "miles", "label": "Aeroplan",
            "amount": 50_000, "unit": "miles", "last_activity": "2025-01-01",
        }, now=self.moment(2025, 1, 1))
        self.assertEqual(asset["expires_on"], "2026-07-01")
        updated = wallet.adjust_asset(
            self.conn, asset["id"], delta=-1_000, reason="redemption",
            recorded_at=self.moment(2026, 7, 21),
        )
        self.assertEqual(updated["last_activity"], "2026-07-21")
        self.assertEqual(updated["expires_on"], "2028-01-21")

    def test_fixed_expiry_rules(self):
        pp = wallet.create_asset(self.conn, {
            "program_code": "pluspoints", "kind": "pluspoints", "label": "PlusPoints",
            "amount": 60, "unit": "points",
        }, now=self.moment(2026, 7, 21))
        self.assertEqual(pp["expires_on"], "2027-01-31")
        with self.assertRaisesRegex(wallet.WalletError, "begin-travel-by"):
            wallet.create_asset(self.conn, {
                "program_code": "united", "kind": "ffc", "label": "FFC",
                "amount": 100, "unit": "usd",
            }, now=self.moment(2026, 7, 21))

    def test_transfer_graph_rounds_after_ratio_and_bonus(self):
        self.asset(program_code="chase_ur", kind="points", label="Chase",
                   amount=100_000, unit="points")
        self.conn.execute(
            "INSERT INTO transfer_partners (from_program,to_program,ratio,minimum,active,updated_at)"
            " VALUES ('chase_ur','united',1,1000,1,'2026-07-21')")
        result = wallet.transfer_paths(self.conn, "united", 83_333, as_of=AS_OF)
        path = result["paths"][1]
        self.assertEqual(path["points_to_send"], 84_000)
        self.assertEqual(result["status"], "covered_by_transfer")

        self.conn.execute(
            "INSERT INTO transfer_bonuses (from_program,to_program,bonus_pct,starts_on,"
            "ends_on,is_targeted,verified_on_my_account,source,added_at)"
            " VALUES ('chase_ur','united',.25,'2026-07-01','2026-07-31',1,0,"
            "'points.credit','2026-07-01')")
        bonus = wallet.transfer_paths(self.conn, "united", 83_333, as_of=AS_OF)["paths"][1]
        self.assertEqual(bonus["points_to_send"], 67_000)
        self.assertTrue(bonus["bonus"]["unverified"])

    def test_expired_bonus_is_retained_but_not_applied(self):
        self.asset(program_code="amex_mr", kind="points", label="Amex",
                   amount=100_000, unit="points")
        self.conn.execute(
            "INSERT INTO transfer_partners (from_program,to_program,ratio,minimum,active,updated_at)"
            " VALUES ('amex_mr','aeroplan',1,1000,1,'2026-07-21')")
        self.conn.execute(
            "INSERT INTO transfer_bonuses (from_program,to_program,bonus_pct,ends_on,source,added_at)"
            " VALUES ('amex_mr','aeroplan',.3,'2026-06-30','points.credit','2026-06-01')")
        result = wallet.transfer_paths(self.conn, "aeroplan", 50_000, as_of=AS_OF)
        self.assertEqual(result["paths"][1]["bonus_pct"], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM transfer_bonuses").fetchone()[0], 1)

    def test_redemption_cpp_deduction_update_delete_and_statistics(self):
        asset = self.asset(amount=500_000)
        redemption = wallet.create_redemption(self.conn, {
            "program_code": "united", "miles_spent": 10_000, "cash_paid": 20,
            "cash_alternative": 200, "description": "SFO to FRA", "asset_id": asset["id"],
            "redeemed_on": "2026-01-10",
        }, now=self.moment(2026, 1, 10))
        self.assertEqual(redemption["cpp"], 1.8)
        self.assertEqual(wallet.asset_detail(self.conn, asset["id"])["amount"], 490_000)
        changed = wallet.update_redemption(self.conn, redemption["id"], {
            "miles_spent": 20_000, "cash_alternative": 400, "asset_id": asset["id"],
        }, now=self.moment(2026, 1, 11))
        self.assertEqual(changed["cpp"], 1.9)
        self.assertEqual(wallet.asset_detail(self.conn, asset["id"])["amount"], 480_000)
        wallet.delete_redemption(self.conn, redemption["id"], now=self.moment(2026, 1, 12))
        self.assertEqual(wallet.asset_detail(self.conn, asset["id"])["amount"], 500_000)

        for index in range(5):
            wallet.create_redemption(self.conn, {
                "program_code": "united", "miles_spent": 10_000, "cash_paid": 0,
                "cash_alternative": 150 + index * 10, "description": f"Trip {index}",
                "deduct_balance": False, "redeemed_on": f"2026-0{index + 1}-01",
            })
        stats = wallet.redemption_statistics(self.conn)["united"]
        self.assertEqual(stats["count"], 5)
        self.assertEqual(stats["median_cpp"], 1.7)
        self.assertEqual(stats["threshold_basis"], "personal")

    def test_card_reset_archives_usage_and_computes_plain_net_cost(self):
        card = wallet.create_card(self.conn, {
            "issuer": "Chase", "name": "Sapphire", "annual_fee": 95,
            "renews_on": "2026-08-10", "welcome_bonus_spend": 4_000,
            "welcome_bonus_progress": 3_000, "welcome_bonus_deadline": "2026-08-20",
        })
        credit = wallet.create_credit(self.conn, card["id"], {
            "label": "Travel", "amount": 50, "period": "monthly",
            "period_start": "2026-06-01", "used_amount": 50,
        })
        self.assertEqual(wallet.reset_credit_periods(self.conn, as_of=AS_OF), 1)
        current = wallet.credit_detail(self.conn, credit["id"])
        self.assertEqual((current["period_start"], current["used_amount"]), ("2026-07-01", 0))
        self.assertEqual(current["history"][0]["used_amount"], 50)
        detail = wallet.card_detail(self.conn, card["id"], as_of=AS_OF)
        self.assertEqual(detail["renewal_alert"], "30_day")
        self.assertEqual(detail["net_annual_cost"], 45)
        self.assertAlmostEqual(detail["welcome_required_daily_spend"], 1000 / 30, places=2)

    def test_status_surfaces_reachable_points_only_path(self):
        wallet.set_status_target(self.conn, {
            "program": "united", "tier": "1K", "qualification_year": 2026,
            "qualification_ends": "2026-12-31", "pqp_required": 22_000,
            "pqf_required": 60, "pqp_only_required": 28_000,
            "current_pqp": 8_000, "current_pqf": 7,
        })
        result = wallet.status_progress(self.conn, as_of=AS_OF)
        self.assertFalse(result["paths"]["A"]["reachable"])
        self.assertEqual(result["surfaced_path"], "B")
        self.assertEqual(result["surfaced_pqp_gap"], 20_000)
        self.assertIn("53 more flights", result["reason"])

    def test_net_position_states_personal_and_default_basis(self):
        self.asset(program_code="united", amount=100_000)
        self.asset(program_code="aeroplan", label="Aeroplan", amount=50_000)
        for index in range(3):
            wallet.create_redemption(self.conn, {
                "program_code": "united", "miles_spent": 10_000, "cash_paid": 0,
                "cash_alternative": 200, "description": f"Trip {index}",
                "deduct_balance": False,
            })
        position = wallet.net_position(self.conn, as_of=AS_OF)
        programs = {p["program_code"]: p for p in position["programs"]}
        self.assertEqual(programs["united"]["value_usd"], 2_000)
        self.assertIn("personal median", programs["united"]["basis"])
        self.assertIn("default", programs["aeroplan"]["basis"])

    def test_upgrade_state_history_only_appends_on_change(self):
        trip = self.conn.execute("INSERT INTO trips (name) VALUES ('Test')").lastrowid
        booking = self.conn.execute("INSERT INTO bookings (trip_id) VALUES (?)", (trip,)).lastrowid
        segment = self.conn.execute(
            "INSERT INTO segments (booking_id,seq,departure_date,flight_number,origin,destination)"
            " VALUES (?,1,'2026-09-16','UA58','SFO','FRA')", (booking,),
        ).lastrowid
        self.assertTrue(wallet.record_upgrade_state(
            self.conn, segment, "confirmable", target_class="PZ", pluspoints_cost=30,
            seats=2, balance=60, now=self.moment(2026, 7, 21)))
        self.assertFalse(wallet.record_upgrade_state(
            self.conn, segment, "confirmable", target_class="PZ", pluspoints_cost=30,
            seats=2, balance=60, now=self.moment(2026, 7, 22)))
        self.assertTrue(wallet.record_upgrade_state(
            self.conn, segment, "waitlisted", target_class="PZ", pluspoints_cost=30,
            seats=0, balance=60, now=self.moment(2026, 7, 23)))
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM upgrade_state_history").fetchone()[0], 2)
        stored = self.conn.execute(
            "SELECT upgrade_eligible,upgrade_pluspoints_cost,upgrade_target_class"
            " FROM segments WHERE id=?", (segment,)).fetchone()
        self.assertEqual(tuple(stored), (1, 30, "PZ"))


if __name__ == "__main__":
    unittest.main()
