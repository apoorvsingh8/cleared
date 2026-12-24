"""Synthetic, offline tests for app.storage.

Run from the repository root: python -m unittest tests.test_storage
"""
import errno
import gzip
import os
from pathlib import Path
import sqlite3
import select
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import zlib

from app import storage

MIB = 1024 ** 2


def sparse(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.truncate(size)
    return path


class StorageCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = {"storage": {"database_mib": 64, "archive_mib": 1,
                                     "reserve_mib": 1}}
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLEARED_")}
        self.start(mock.patch.dict(os.environ, env, clear=True))
        self.start(mock.patch.object(storage.config, "load_settings",
                                     side_effect=lambda: self.settings))

    def start(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def connect(self, name="test.db"):
        conn = sqlite3.connect(str(self.root / name))
        self.addCleanup(conn.close)
        return conn


class BudgetTests(StorageCase):
    def test_defaults_and_environment_override(self):
        self.settings = {}
        self.assertEqual(storage.budgets(), {
            "database_mib": 4096 * MIB, "archive_mib": 1024 * MIB,
            "reserve_mib": 1024 * MIB})
        with mock.patch.dict(os.environ, {"CLEARED_DATABASE_MIB": "128"}):
            self.assertEqual(storage.budgets()["database_mib"], 128 * MIB)

    def test_minimums(self):
        self.assertEqual(storage.budgets()["database_mib"], 64 * MIB)
        for name, bad in (("DATABASE_MIB", "63"), ("ARCHIVE_MIB", "0"),
                          ("RESERVE_MIB", "-1")):
            with self.subTest(name=name), \
                    mock.patch.dict(os.environ, {"CLEARED_" + name: bad}):
                with self.assertRaises(ValueError):
                    storage.budgets()


class DatabaseTests(StorageCase):
    def test_configure_sets_limits(self):
        conn = self.connect()
        storage.configure(conn)
        page = conn.execute("PRAGMA page_size").fetchone()[0]
        for pragma, expected in (("max_page_count", 64 * MIB // page),
                                 ("wal_autocheckpoint", 8 * MIB // page),
                                 ("journal_size_limit", 8 * MIB)):
            with self.subTest(pragma=pragma):
                self.assertEqual(
                    conn.execute(f"PRAGMA {pragma}").fetchone()[0], expected)

    def test_cap_stops_growth_and_preserves_observations(self):
        conn = self.connect()
        conn.execute("CREATE TABLE observations (value)")
        conn.execute("INSERT INTO observations VALUES ('keep')")
        conn.commit()
        with mock.patch.object(storage, "budgets",
                               return_value={"database_mib": MIB}):
            storage.configure(conn)
        with self.assertRaisesRegex(sqlite3.OperationalError, "full"):
            for _ in range(64):
                with conn:
                    conn.execute("INSERT INTO observations VALUES (zeroblob(65536))")
        self.assertLessEqual((self.root / "test.db").stat().st_size, MIB)
        self.assertEqual(conn.execute(
            "SELECT count(*) FROM observations WHERE value='keep'").fetchone()[0], 1)
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_lowered_cap_does_not_truncate(self):
        conn = self.connect()
        conn.execute("CREATE TABLE observations (value)")
        conn.execute("INSERT INTO observations VALUES (zeroblob(262144))")
        conn.commit()
        with mock.patch.object(storage, "budgets",
                               return_value={"database_mib": 65536}):
            storage.configure(conn)
        self.assertEqual(conn.execute("PRAGMA max_page_count").fetchone()[0],
                         conn.execute("PRAGMA page_count").fetchone()[0])
        self.assertEqual(conn.execute(
            "SELECT length(value) FROM observations").fetchone()[0], 262144)

    def test_wal_shrinks_after_large_transaction(self):
        conn = self.connect()
        self.assertEqual(
            conn.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        storage.configure(conn)
        conn.execute("CREATE TABLE observations (value)")
        conn.execute("INSERT INTO observations VALUES (zeroblob(?))", (12 * MIB,))
        conn.commit()
        path = self.root / "test.db"
        self.assertGreater(storage.status(path, None)["wal"], 8 * MIB)
        conn.execute("INSERT INTO observations VALUES ('small')")
        conn.commit()
        self.assertLessEqual(storage.status(path, None)["wal"], 8 * MIB)
        self.assertEqual(
            conn.execute("SELECT count(*) FROM observations").fetchone()[0], 2)


class PruneTests(StorageCase):
    def test_only_expired_cache_rows_are_removed(self):
        conn = self.connect()
        caches = ("seatsaero_api_cache", "serpapi_cache")
        durable = ("observations", "trips", "search_history")
        for table in caches + durable:
            conn.execute(f"CREATE TABLE {table} (id TEXT, expires_at TEXT)")
            conn.executemany(f"INSERT INTO {table} VALUES (?, ?)", [
                ("old", "2000-01-01T00:00:00+00:00"),
                ("future", "2999-01-01T00:00:00+00:00")])
            conn.execute(f"INSERT INTO {table} VALUES ('now', datetime('now'))")
        storage.prune(conn)
        for table in caches + durable:
            with self.subTest(table=table):
                ids = {r[0] for r in conn.execute(f"SELECT id FROM {table}")}
                self.assertEqual(ids, {"future"} if table in caches
                                 else {"old", "future", "now"})

    def test_missing_cache_tables_are_allowed(self):
        storage.prune(self.connect())


class JsonTests(StorageCase):
    def test_roundtrip(self):
        for value in (None, [], {"a": [1, 2.5, True, None]}, "東京 ✈",
                      {"rows": ["synthetic é"] * 500}):
            with self.subTest(kind=type(value).__name__):
                self.assertEqual(storage.unpack(storage.pack(value)), value)

    def test_compression_threshold(self):
        # JSON quotes add two characters: 1023 and 1024 in total.
        self.assertIsInstance(storage.pack("a" * 1021), str)
        self.assertIsInstance(storage.pack("a" * 1022), bytes)

    def test_legacy_text_and_blob_through_sqlite(self):
        conn = self.connect()
        conn.execute("CREATE TABLE records (value)")
        expected = {"rows": ["x"] * 1000}
        legacy = '{"rows": [' + ", ".join(['"x"'] * 1000) + "]}"
        conn.executemany("INSERT INTO records VALUES (?)",
                         [(legacy,), (storage.pack(expected),)])
        rows = conn.execute("SELECT value FROM records ORDER BY rowid").fetchall()
        self.assertEqual([type(r[0]) for r in rows], [str, bytes])
        for (value,) in rows:
            self.assertEqual(storage.unpack(value), expected)

    def test_corrupt_records_raise(self):
        with self.assertRaises(zlib.error):
            storage.unpack(storage.pack("a" * 2000)[:-5])
        with self.assertRaises(ValueError):
            storage.unpack("{broken")


class ImportTests(StorageCase):
    def setUp(self):
        super().setUp()
        self.db = sparse(self.root / "test.db", 4096)
        self.watch = self.root / "watch"
        self.file = sparse(self.watch / "new.csv", 1000)
        self.disk = self.start(mock.patch.object(storage.shutil, "disk_usage"))
        self.disk.return_value = SimpleNamespace(free=100 * MIB)

    def check(self, watch=True):
        storage.check_import(self.db, self.watch if watch else None, [self.file])

    def test_archive_budget_boundary(self):
        old = self.watch / "_ingested" / "nested" / "old.csv"
        sparse(old, MIB - 1000)
        self.check()
        sparse(old, MIB - 999)
        with self.assertRaisesRegex(RuntimeError, "Archive budget"):
            self.check()
        self.assertTrue(old.exists())
        self.assertTrue(self.file.exists())

    def test_free_space_boundary(self):
        self.disk.return_value = SimpleNamespace(free=MIB + 8000)
        self.check()
        self.disk.return_value = SimpleNamespace(free=MIB + 7999)
        for watch in (True, False):
            with self.subTest(watch=watch), \
                    self.assertRaisesRegex(RuntimeError, "free space"):
                self.check(watch)

    def test_fullest_volume_is_used(self):
        for tight in (self.watch, self.root):
            self.disk.side_effect = lambda p, tight=tight: SimpleNamespace(
                free=0 if Path(p) == tight else 100 * MIB)
            with self.subTest(tight=tight.name):
                self.assertEqual(storage.status(self.db, self.watch)["free"], 0)
                with self.assertRaisesRegex(RuntimeError, "free space"):
                    self.check()

    def test_database_near_limit(self):
        limit = int(64 * MIB * .95)
        sparse(self.db, limit - 1)
        self.check()
        sparse(self.db, limit + 1)
        with self.assertRaisesRegex(RuntimeError, "Database near limit"):
            self.check()

    def test_status_warning(self):
        self.assertFalse(storage.status(self.db, self.watch)["warning"])
        self.disk.return_value = SimpleNamespace(free=MIB)
        self.assertTrue(storage.status(self.db, self.watch)["warning"])


class CompressionTests(StorageCase):
    def setUp(self):
        super().setUp()
        self.csv = self.root / "sample.csv"
        self.gz = self.root / "sample.csv.gz"
        self.data = b"origin,destination,miles\nAAA,BBB,1000\n" * 500
        self.csv.write_bytes(self.data)

    def test_gzip_recovers_exact_bytes(self):
        storage.compress_archive(self.csv)
        self.assertFalse(self.csv.exists())
        self.assertLess(self.gz.stat().st_size, len(self.data))
        self.assertEqual(gzip.decompress(self.gz.read_bytes()), self.data)

    def test_original_kept_when_gzip_is_not_smaller(self):
        for data in (b"", b"x"):
            with self.subTest(size=len(data)):
                self.csv.write_bytes(data)
                storage.compress_archive(self.csv)
                self.assertEqual(self.csv.read_bytes(), data)
                self.assertFalse(self.gz.exists())

    def test_existing_gzip_is_not_overwritten(self):
        self.gz.write_bytes(b"existing")
        with self.assertLogs("cleared.storage", level="ERROR"):
            storage.compress_archive(self.csv)
        self.assertEqual(self.gz.read_bytes(), b"existing")
        self.assertEqual(self.csv.read_bytes(), self.data)

    def test_failed_compression_keeps_original_and_can_retry(self):
        real_write = gzip.GzipFile.write

        def partial_write(handle, data):
            real_write(handle, data[:100])
            raise OSError(errno.ENOSPC, "synthetic disk full")

        # autospec binds the GzipFile instance, so the real write can run first.
        failures = (
            ("write", gzip.GzipFile, "write", partial_write, True),
            ("fsync", storage.os, "fsync", OSError(errno.EIO, "synthetic"), None),
        )
        for label, target, name, effect, autospec in failures:
            with self.subTest(failure=label):
                self.gz.unlink(missing_ok=True)
                self.csv.write_bytes(self.data)
                with mock.patch.object(target, name, autospec=autospec,
                                       side_effect=effect) as injected, \
                        self.assertLogs("cleared.storage", level="ERROR"):
                    storage.compress_archive(self.csv)
                self.assertTrue(injected.called, "failure was not injected")
                self.assertEqual(self.csv.read_bytes(), self.data)
                self.assertFalse(self.gz.exists(), "partial gzip left behind")
                storage.compress_archive(self.csv)
                self.assertFalse(self.csv.exists())
                self.assertEqual(gzip.decompress(self.gz.read_bytes()), self.data)


@unittest.skipUnless(os.name == "posix", "requires POSIX file locking")
class ProcessAndWalTests(unittest.TestCase):
    """Uses real processes and a real WAL database, without StorageCase mocks."""

    TIMEOUT = 15
    CHILD = """
import sys
from pathlib import Path
from app import storage

print("ready", flush=True)
with storage.import_lock(Path(sys.argv[1]), Path(sys.argv[2])):
    print("locked", flush=True)
    sys.stdin.readline()
print("released", flush=True)
"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.db = root / "synthetic.db"
        self.archive = root / "archive"
        self.archive.mkdir()

        self.conn = sqlite3.connect(self.db, isolation_level=None)
        self.addCleanup(self.conn.close)
        mode = self.conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")
        self.conn.execute("PRAGMA wal_autocheckpoint=0")
        self.conn.execute("CREATE TABLE synthetic (payload BLOB)")
        busy = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        self.assertEqual(busy, 0)

    def stop(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=self.TIMEOUT)
        proc.stdin.close()
        proc.stdout.close()

    def spawn(self):
        # Unbuffered pipes keep select() consistent with readline().
        proc = subprocess.Popen(
            [sys.executable, "-c", self.CHILD, str(self.db), str(self.archive)],
            cwd=Path(__file__).resolve().parents[1],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        self.addCleanup(self.stop, proc)
        self.expect(proc, b"ready")
        return proc

    def expect(self, proc, message):
        readable, _, _ = select.select([proc.stdout], [], [], self.TIMEOUT)
        self.assertTrue(readable, f"timed out waiting for {message!r}")
        self.assertEqual(proc.stdout.readline().strip(), message)

    def assert_blocked(self, proc):
        # Child exit also makes the pipe readable, so an error fails here too.
        readable, _, _ = select.select([proc.stdout], [], [], 0.5)
        self.assertFalse(readable, "second process did not wait for the lock")
        self.assertIsNone(proc.poll())

    def release(self, proc):
        proc.stdin.write(b"\n")
        self.expect(proc, b"released")
        self.assertEqual(proc.wait(timeout=self.TIMEOUT), 0)

    def test_import_lock_serializes_processes(self):
        holder = self.spawn()
        self.expect(holder, b"locked")
        waiter = self.spawn()
        self.assert_blocked(waiter)
        self.release(holder)
        self.expect(waiter, b"locked")
        self.release(waiter)

    def test_import_lock_is_released_when_holder_is_killed(self):
        holder = self.spawn()
        self.expect(holder, b"locked")
        waiter = self.spawn()
        self.assert_blocked(waiter)
        holder.kill()
        holder.wait(timeout=self.TIMEOUT)
        self.expect(waiter, b"locked")
        self.release(waiter)

    def test_status_counts_committed_wal_before_checkpoint(self):
        base = storage.status(self.db, self.archive)["database_used"]
        main_size = self.db.stat().st_size

        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute("INSERT INTO synthetic VALUES (zeroblob(?))", (256 * 1024,))
        self.conn.execute("COMMIT")

        # The connection stays open, so the committed pages remain in the WAL.
        wal = self.db.with_name(self.db.name + "-wal")
        self.assertGreater(wal.stat().st_size, 256 * 1024)
        self.assertEqual(self.db.stat().st_size, main_size)

        used = storage.status(self.db, self.archive)["database_used"]
        self.assertGreater(used, base)
        self.assertEqual(self.db.stat().st_size, main_size,
                         "WAL was checkpointed during the check")


if __name__ == "__main__":
    unittest.main()
