"""End-to-end pipeline tests against a throwaway DB and watch dir.

Covers acceptance criteria 1-9 at the ingester/query layer (the watcher's
timing behavior is exercised manually; the batching logic itself is thin).

Run from the project root:
    python -m unittest tests.test_pipeline -v
"""

import tempfile
import unittest
from pathlib import Path

from app import db, queries
from app.ingest.seatsaero_csv import KNOWN_CLASSES, SeatsAeroCsvIngester

HEADER = "departure_date,last_seen,flight_number,aircraft,origin_airport,destination_airport,inventory\n"


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.watch = self.root / "watch"
        self.watch.mkdir()
        self.db_path = self.root / "test.db"
        db.init_db(self.db_path)
        self.ingester = SeatsAeroCsvIngester(self.db_path, archive_root=self.watch)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, lines):
        p = self.watch / name
        p.write_text(HEADER + "".join(l + "\n" for l in lines))
        return p

    def six_files(self, seats=2):
        paths = []
        for c in KNOWN_CLASSES:
            paths.append(self.write(f"PNPZ Data {c}.csv", [
                f"2026-11-16,4 hours ago,UA249,Boeing 737 MAX 8,BNA,ORD,{c}{seats}",
                f"2027-03-07,1 day ago,UA58,Boeing 777-200,SFO,FRA,{c}{seats + 1}",
            ]))
        return paths

    def conn(self):
        return db.connect(self.db_path)

    def test_six_files_one_snapshot_and_archived(self):
        """Acceptance #1: six files -> one snapshot, all moved to _ingested/."""
        paths = self.six_files()
        result = self.ingester.ingest([str(p) for p in paths])
        self.assertIsNotNone(result.snapshot_id)
        c = self.conn()
        self.assertEqual(c.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 1)
        self.assertEqual(result.classes_present, "IN,PN,PZ,RN,XN,ZN")
        for p in paths:
            self.assertFalse(p.exists())
        archived = list((self.watch / "_ingested").rglob("*.csv*"))
        self.assertEqual(len(archived), 6)
        c.close()

    def test_single_class_batch(self):
        """Acceptance #2: only the PZ file -> valid one-class snapshot."""
        p = self.write("PNPZ Data PZ.csv",
                       ["2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ4"])
        result = self.ingester.ingest([str(p)])
        c = self.conn()
        snap = c.execute("SELECT * FROM snapshots").fetchone()
        self.assertEqual(snap["classes_present"], "PZ")
        self.assertEqual(snap["file_count"], 1)
        self.assertEqual(result.rows, 1)
        c.close()

    def test_identical_content_is_a_second_snapshot(self):
        """Spec §5 corrected: two byte-identical exports at different times are
        two valid snapshots, not a duplicate. Skipping the second would punch a
        false gap in the history. The move to _ingested/ is the only dedup."""
        r1 = self.ingester.ingest([str(p) for p in self.six_files()])
        r2 = self.ingester.ingest([str(p) for p in self.six_files()])  # identical content
        self.assertIsNotNone(r1.snapshot_id)
        self.assertIsNotNone(r2.snapshot_id)
        self.assertNotEqual(r1.snapshot_id, r2.snapshot_id)
        c = self.conn()
        self.assertEqual(c.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 2)
        # Both snapshots hold the full observation set — a flat run, not a gap.
        counts = [row[0] for row in c.execute(
            "SELECT COUNT(*) FROM observations GROUP BY snapshot_id ORDER BY snapshot_id")]
        self.assertEqual(counts, [r1.rows, r2.rows])
        self.assertEqual(r1.rows, r2.rows)
        # content_hash is still recorded for debugging, just never used to skip.
        hashes = c.execute("SELECT COUNT(DISTINCT content_hash) FROM snapshot_files").fetchone()[0]
        self.assertEqual(hashes, 6)   # six identical files across both snapshots
        c.close()

    def test_stable_run_renders_flat_not_missing(self):
        """Display consequence: identical seat counts across consecutive
        snapshots are a real observation of stability — a flat run in the
        history series, never missing data."""
        p = self.write("PNPZ Data PZ.csv",
                       ["2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ2"])
        self.ingester.ingest([str(p)])
        p = self.write("PNPZ Data PZ.csv",   # identical seat count, later export
                       ["2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ2"])
        self.ingester.ingest([str(p)])
        c = self.conn()
        h = queries.key_history(c, "2026-11-16", "UA249", "BNA", "ORD", "PZ")
        self.assertEqual([pt["seats"] for pt in h["series"]], [2, 2])
        self.assertTrue(all(pt["observed"] for pt in h["series"]))
        c.close()

    def test_failed_archive_quarantines_not_leaves_in_folder(self):
        """Spec §5.5 corrected: if the move to _ingested/ fails, the file goes
        to _quarantine/ and is NOT left in the watch folder (where it would be
        re-ingested)."""
        # Block _ingested/ by putting a regular file where the dir must be, so
        # mkdir raises inside _archive.
        (self.watch / "_ingested").write_text("not a directory")
        p = self.write("PNPZ Data PZ.csv",
                       ["2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ2"])
        result = self.ingester.ingest([str(p)])
        self.assertIsNotNone(result.snapshot_id)          # data was still stored
        self.assertFalse(p.exists())                       # not left in the folder
        quarantined = list((self.watch / "_quarantine").rglob("PNPZ Data PZ.csv"))
        self.assertEqual(len(quarantined), 1)              # moved to quarantine

    def test_in_run_guard_ignores_inflight_path(self):
        """The watcher's in-run guard: an event for a path already being
        ingested is ignored, so it can't be double-processed before it moves."""
        from app.ingest.watcher import WatcherService
        w = WatcherService(self.watch, self.db_path)
        p = self.write("PNPZ Data PZ.csv",
                       ["2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ2"])
        w._in_flight.add(p)
        w.notice(p)                                        # event while in flight
        self.assertNotIn(p, w._pending)                    # ignored, not queued
        w._in_flight.discard(p)
        w.notice(p)                                        # a later, genuine event
        self.assertIn(p, w._pending)                       # now queued normally

    def test_malformed_rows_reported(self):
        """Acceptance #4: 3 bad rows -> good rows ingest, skipped_count = 3."""
        p = self.write("PNPZ Data PZ.csv", [
            "2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ4",
            "garbage,Just now,UA1,x,SFO,LAX,PZ1",
            "2026-11-16,Just now,UA2,x,TOOLONG,LAX,PZ1",
            "2026-11-16,Just now,UA3,x,SFO,LAX,nope",
            "2026-12-01,Just now,UA4,Airbus A320,DEN,IAH,PZ2",
        ])
        result = self.ingester.ingest([str(p)])
        self.assertEqual(result.rows, 2)
        self.assertEqual(result.skipped, 3)
        c = self.conn()
        f = c.execute("SELECT * FROM snapshot_files").fetchone()
        self.assertEqual(f["skipped_count"], 3)
        c.close()

    def test_history_two_cells_and_disappearance(self):
        """Acceptance #8 + #9: two batches -> two-cell series; absence -> 0."""
        # Batch 1: UA249 has PZ2, UA58 has PZ3.
        p = self.write("PNPZ Data PZ.csv", [
            "2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ2",
            "2027-03-07,Just now,UA58,Boeing 777-200,SFO,FRA,PZ3",
        ])
        self.ingester.ingest([str(p)])
        # Batch 2: UA249 grows to PZ4, UA58 disappears.
        p = self.write("PNPZ Data PZ.csv", [
            "2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ4",
        ])
        self.ingester.ingest([str(p)])

        c = self.conn()
        h = queries.key_history(c, "2026-11-16", "UA249", "BNA", "ORD", "PZ")
        self.assertEqual([pt["seats"] for pt in h["series"]], [2, 4])
        self.assertEqual(h["delta"], 2)

        gone = queries.key_history(c, "2027-03-07", "UA58", "SFO", "FRA", "PZ")
        self.assertEqual([pt["seats"] for pt in gone["series"]], [3, 0])
        self.assertFalse(gone["series"][1]["observed"])

        # And no synthetic zero row was inserted.
        n = c.execute("SELECT COUNT(*) FROM observations WHERE flight_number='UA58'").fetchone()[0]
        self.assertEqual(n, 1)
        c.close()

    def test_2027_dates_sort_with_2026(self):
        """Acceptance #7: 2027 dates sort/filter correctly alongside 2026."""
        p = self.write("PNPZ Data PZ.csv", [
            "2027-03-07,Just now,UA58,Boeing 777-200,SFO,FRA,PZ3",
            "2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ2",
        ])
        self.ingester.ingest([str(p)])
        c = self.conn()
        rows, total, _ = queries.latest_observations(c, sort="departure_date")
        self.assertEqual([r["departure_date"] for r in rows], ["2026-11-16", "2027-03-07"])
        rows, total, _ = queries.latest_observations(c, date_from="2027-01-01")
        self.assertEqual(total, 1)
        self.assertEqual(rows[0]["flight_number"], "UA58")
        c.close()

    def test_changes_since_previous(self):
        p = self.write("PNPZ Data PZ.csv", [
            "2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ2",
        ])
        self.ingester.ingest([str(p)])
        p = self.write("PNPZ Data PZ.csv", [
            "2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ3",
            "2026-12-01,Just now,UA100,Boeing 787-9,EWR,LHR,PZ1",
        ])
        self.ingester.ingest([str(p)])
        c = self.conn()
        diff = queries.changes_since_previous(c)
        kinds = {(ch["flight_number"], ch["change"]) for ch in diff["changes"]}
        self.assertIn(("UA249", "changed"), kinds)
        self.assertIn(("UA100", "new"), kinds)
        c.close()

    def test_watchlist_summary(self):
        """Acceptance #10: SFO->FRA watchlist entry surfaces current inventory."""
        p = self.write("PNPZ Data PZ.csv", [
            "2027-03-07,Just now,UA58,Boeing 777-200,SFO,FRA,PZ3",
            "2026-11-16,Just now,UA249,Boeing 737 MAX 8,BNA,ORD,PZ2",
        ])
        self.ingester.ingest([str(p)])
        c = self.conn()
        c.execute("INSERT INTO watchlist (origin, destination, created_at)"
                  " VALUES ('SFO', 'FRA', '2026-07-20T00:00:00Z')")
        c.commit()
        cards = queries.watchlist_summaries(c)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["match_count"], 1)
        self.assertEqual(cards[0]["next_date"], "2027-03-07")
        self.assertEqual(cards[0]["current_seats"], 3)
        self.assertEqual(cards[0]["sparkline"][-1]["seats"], 3)
        c.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
