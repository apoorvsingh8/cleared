#!/usr/bin/env python3
"""Offline end-to-end storage verification using synthetic data only.

Run from anywhere:  python3.11 scripts/storage_check.py

Everything is written to, and deleted from, one TemporaryDirectory. Exits 0 if
every check passes and 1 on the first failed check.
"""
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(REPO))

# Process-local overrides, set before the app is imported.
os.environ["CLEARED_DATABASE_MIB"] = "512"
os.environ["CLEARED_ARCHIVE_MIB"] = "64"
os.environ["CLEARED_RESERVE_MIB"] = "1"


def _no_network(*_args, **_kwargs):
    raise RuntimeError("network access is disabled in storage_check")


socket.socket.connect = _no_network
socket.socket.connect_ex = _no_network
socket.getaddrinfo = _no_network

from app import db  # noqa: E402
from app.ingest.seatsaero_csv import KNOWN_CLASSES, SeatsAeroCsvIngester  # noqa: E402

MIB = 1024 ** 2
ROWS = 500
CLASSES = sorted(KNOWN_CLASSES)
HEADER = ("departure_date,last_seen,flight_number,aircraft,"
          "origin_airport,destination_airport,inventory\n")
TRIGGER = "storage_check_abort"


class CheckError(Exception):
    pass


def check(condition, message):
    if not condition:
        raise CheckError(message)


def passed(message):
    print(f"PASS  {message}", flush=True)


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def sha(data):
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------- fixtures

def seats_for(class_index, n):
    return 1 + (n + class_index) % 7


def csv_bytes(class_index):
    cls = CLASSES[class_index]
    start = date.today() + timedelta(days=60)
    lines = [HEADER]
    for n in range(1, ROWS + 1):
        day = start + timedelta(days=n % 90)
        lines.append(f"{day.isoformat()},4 hours ago,UA{n},Boeing 737 MAX 8,"
                     f"BNA,ORD,{cls}{seats_for(class_index, n)}\n")
    return "".join(lines).encode()


def write_batch(watch, contents, base_mtime):
    """Write one CSV per class, each with a distinct whole-second mtime."""
    batch = {}
    for i, cls in enumerate(CLASSES):
        path = watch / f"PNPZ Data {cls}.csv"
        check(not path.exists(), f"stale pending file: {path.name}")
        path.write_bytes(contents[cls])
        mtime = base_mtime + i
        os.utime(path, (mtime, mtime))
        batch[path] = (sha(contents[cls]), mtime)
    return batch


# ------------------------------------------------------- schema discovery

def relations(conn, kinds=("table", "view")):
    return [r[1] for r in conn.execute("SELECT type, name FROM sqlite_master")
            if r[0] in kinds and not r[1].startswith("sqlite_")]


def table_info(conn, name):
    return [tuple(r) for r in conn.execute(f"PRAGMA table_info({quote(name)})")]


def count(conn, name):
    return conn.execute(f"SELECT COUNT(*) FROM {quote(name)}").fetchone()[0]


def table_counts(conn):
    return {name: count(conn, name) for name in relations(conn, ("table",))}


def wide_columns(conn, name):
    """Return (snapshot ids, columns), following declared FKs for two hops."""
    select, joins = [], []
    aliases = 0

    def add(table, alias, depth):
        nonlocal aliases
        select.extend(f"{alias}.{quote(c[1])}" for c in table_info(conn, table))
        if not depth:
            return
        keys = [tuple(r) for r in
                conn.execute(f"PRAGMA foreign_key_list({quote(table)})")]
        widths = Counter(k[0] for k in keys)
        for key in keys:
            if widths[key[0]] != 1:
                continue
            parent, source, target = key[2], key[3], key[4]
            if target is None:
                pk = [c[1] for c in table_info(conn, parent) if c[5]]
                if len(pk) != 1:
                    continue
                target = pk[0]
            aliases += 1
            child = f"t{aliases}"
            joins.append(f"LEFT JOIN {quote(parent)} {child} ON "
                         f"{child}.{quote(target)} = {alias}.{quote(source)}")
            add(parent, child, depth - 1)

    add(name, "t0", 2)
    sql = (f"SELECT t0.snapshot_id, {', '.join(select)} "
           f"FROM {quote(name)} t0 {' '.join(joins)}")
    columns = list(zip(*(tuple(r) for r in conn.execute(sql))))
    return columns[0], columns[1:]


def contents_match(conn, name, snapshot_ids):
    """Compare the exact (snapshot, flight, class, seats) multiset."""
    expected = Counter(
        (sid, str(n), cls, str(seats_for(i, n)))
        for sid in snapshot_ids
        for i, cls in enumerate(CLASSES)
        for n in range(1, ROWS + 1))
    sids, columns = wide_columns(conn, name)
    if len(sids) != sum(expected.values()):
        return False
    flights = {str(n) for n in range(1, ROWS + 1)}
    text = [[str(v).replace(" ", "") for v in col] for col in columns]
    bare = [[v.removeprefix("UA") for v in col] for col in text]
    flight_cols = [col for col in bare if set(col) == flights]
    class_cols = [col for col in text if set(col) == set(CLASSES)]
    for classes in class_cols:
        for seat_col in text:
            seats = [s.removeprefix(c) for s, c in zip(seat_col, classes)]
            if not set(seats) <= set("1234567"):
                continue
            for flight in flight_cols:
                if Counter(zip(sids, flight, classes, seats)) == expected:
                    return True
    return False


def find_observations(conn, snapshot_ids):
    wanted = len(snapshot_ids) * len(CLASSES) * ROWS
    counts = {}
    for name in relations(conn):
        if "snapshot_id" in {c[1] for c in table_info(conn, name)}:
            counts[name] = count(conn, name)
    candidates = sorted((n for n, c in counts.items() if c == wanted),
                        key=lambda n: (n != "observations", n))
    check(candidates, f"no relation holds exactly {wanted} observations; "
                      f"snapshot_id relations: {counts}")
    for name in candidates:
        if contents_match(conn, name, snapshot_ids):
            return name
    raise CheckError(f"{candidates} have {wanted} rows, but their "
                     "flight/class/seats values could not be matched to the CSVs "
                     "(wrong data, or a schema this script cannot resolve)")


# --------------------------------------------------------- state capture

def db_state(db_path, relation):
    with closing(db.connect(db_path)) as conn:
        check(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
              "integrity_check failed")
        check(not conn.execute("PRAGMA foreign_key_check").fetchall(),
              "foreign_key_check reported violations")
        state = {}
        for name in ("snapshots", relation):
            rows = sorted(repr(tuple(r)) for r in
                          conn.execute(f"SELECT * FROM {quote(name)}"))
            state[name] = (len(rows), sha("\n".join(rows).encode()))
        return state


def tree_state(folder):
    return {str(p.relative_to(folder)): (p.stat().st_mtime_ns, sha(p.read_bytes()))
            for p in folder.rglob("*") if p.is_file()}


def check_pending(batch, context):
    for path, (digest, mtime) in batch.items():
        check(path.is_file(), f"{context}: pending {path.name} disappeared")
        check(sha(path.read_bytes()) == digest,
              f"{context}: pending {path.name} bytes changed")
        check(int(path.stat().st_mtime) == mtime,
              f"{context}: pending {path.name} mtime changed")


def check_archives(archive, batches):
    expected = Counter(item for batch in batches for item in batch.values())
    actual = Counter()
    raw_size = gzip_size = 0
    for path in archive.rglob("*.csv*"):
        if not path.is_file():
            continue
        check(path.suffix == ".gz", f"archive is not gzip: {path.name}")
        with gzip.open(path, "rb") as handle:
            raw = handle.read()
        info = path.stat()
        raw_size += len(raw)
        gzip_size += info.st_size
        actual[(sha(raw), int(info.st_mtime))] += 1
    check(sum(actual.values()) == sum(expected.values()),
          f"expected {sum(expected.values())} archives, "
          f"found {sum(actual.values())}")
    check(Counter(k[0] for k in actual.elements())
          == Counter(k[0] for k in expected.elements()),
          "archived bytes differ from the source CSVs")
    check(actual == expected, "archived mtimes differ from the source CSVs")
    check(gzip_size < raw_size, "gzip did not reduce archive size")
    return raw_size, gzip_size


# --------------------------------------------------------------- imports

def ingest_ok(ingester, batch):
    result = ingester.ingest([str(p) for p in batch])
    check(result.snapshot_id is not None, "import returned no snapshot")
    check(result.rows == len(CLASSES) * ROWS,
          f"import reported {result.rows} rows, "
          f"expected {len(CLASSES) * ROWS}")
    check(not any(p.exists() for p in batch), "imported CSVs left in watch dir")
    return result.snapshot_id


def ingest_refused(ingester, batch, context):
    try:
        result = ingester.ingest([str(p) for p in batch])
    except Exception as exc:  # The app's exception type is not assumed.
        return f"{type(exc).__name__}: {exc}"
    check(getattr(result, "snapshot_id", None) is None,
          f"{context}: import unexpectedly succeeded")
    return "returned without a snapshot"


# ------------------------------------------------------------ WAL backup

def check_wal_backup(root, db_path):
    work = root / "wal"
    work.mkdir()
    live, main_only, backup = (work / n for n in
                               ("live.db", "main_only.db", "backup.db"))
    with closing(db.connect(db_path)) as src, \
            closing(sqlite3.connect(live)) as dst:
        src.backup(dst)

    with closing(sqlite3.connect(live, isolation_level=None)) as writer:
        mode = writer.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        check(mode.lower() == "wal", f"could not enable WAL: {mode}")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE storage_check_probe (value TEXT)")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        writer.execute("INSERT INTO storage_check_probe VALUES ('committed')")
        wal = Path(f"{live}-wal")
        check(wal.is_file() and wal.stat().st_size > 0, "no pending WAL data")

        # Control: the main file alone must miss the committed row.
        shutil.copyfile(live, main_only)
        with closing(sqlite3.connect(main_only)) as conn:
            check(count(conn, "storage_check_probe") == 0,
                  "control failed: row was already in the main DB file")

        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO storage_check_probe VALUES ('uncommitted')")
        with closing(sqlite3.connect(live)) as src, \
                closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
        writer.execute("ROLLBACK")

    with closing(sqlite3.connect(backup)) as conn:
        rows = conn.execute("SELECT value FROM storage_check_probe").fetchall()
        check(rows == [("committed",)],
              f"backup should hold only the committed WAL row, got {rows}")
        check(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
              "backup failed integrity_check")


# ------------------------------------------------------------------ main

def run(root):
    check(len(CLASSES) >= 6, f"expected at least 6 classes, got {CLASSES}")
    watch = root / "watch"
    watch.mkdir()
    archive = watch / "_ingested"
    db_path = root / "synthetic.db"
    contents = {cls: csv_bytes(i) for i, cls in enumerate(CLASSES)}
    base = int(time.time()) - 7200

    db.init_db(db_path)
    ingester = SeatsAeroCsvIngester(db_path, archive_root=watch)

    # Two byte-identical exports must become two complete snapshots.
    first = write_batch(watch, contents, base)
    ids = [ingest_ok(ingester, first)]
    with closing(db.connect(db_path)) as conn:
        before = table_counts(conn)
    second = write_batch(watch, contents, base + 600)
    ids.append(ingest_ok(ingester, second))
    check(ids[0] != ids[1], "identical exports shared one snapshot")

    total = 2 * len(CLASSES) * ROWS
    with closing(db.connect(db_path)) as conn:
        check(count(conn, "snapshots") == 2, "expected exactly 2 snapshots")
        relation = find_observations(conn, ids)
        after = table_counts(conn)
    passed(f"{total} observations match exactly across 2 snapshots "
           f"(relation: {relation})")

    raw_size, gzip_size = check_archives(archive, [first, second])
    passed(f"{2 * len(CLASSES)} gzip archives match source bytes and mtimes")

    with closing(db.connect(db_path)) as conn:
        page = conn.execute("PRAGMA page_size").fetchone()[0]
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
    wal = Path(f"{db_path}-wal")
    report = {
        "db_logical_bytes": page * pages,
        "db_file_bytes": db_path.stat().st_size,
        "wal_file_bytes": wal.stat().st_size if wal.exists() else 0,
        "db_bytes_per_observation": round(page * pages / total, 1),
        "csv_raw_bytes": raw_size,
        "csv_gzip_bytes": gzip_size,
        "gzip_ratio": round(raw_size / gzip_size, 2),
    }
    print("SIZES " + json.dumps(report), flush=True)

    check_wal_backup(root, db_path)
    passed("backup API includes committed WAL data, excludes uncommitted data")

    # Abort halfway through the inserts of the fastest-growing table.
    pending = write_batch(watch, contents, base + 1200)
    saved_db, saved_archive = db_state(db_path, relation), tree_state(archive)
    growth = {t: after[t] - before.get(t, 0) for t in after}
    target = max(growth, key=growth.get)
    check(growth[target] > 1, "no growing table found for the rollback check")
    limit = after[target] + growth[target] // 2
    with closing(db.connect(db_path)) as conn:
        conn.execute(
            f"CREATE TRIGGER {TRIGGER} AFTER INSERT ON {quote(target)} "
            f"WHEN (SELECT COUNT(*) FROM {quote(target)}) >= {limit} "
            f"BEGIN SELECT RAISE(ABORT, '{TRIGGER}'); END")
        conn.commit()
    try:
        reason = ingest_refused(ingester, pending, "rollback")
    finally:
        with closing(db.connect(db_path)) as conn:
            conn.execute(f"DROP TRIGGER IF EXISTS {TRIGGER}")
            conn.commit()
    check_pending(pending, "rollback")
    check(db_state(db_path, relation) == saved_db,
          "rollback: snapshots or observations changed")
    check(tree_state(archive) == saved_archive, "rollback: archives changed")
    passed(f"mid-import failure in {target} rolled back ({reason})")

    # A sparse file puts the archive's apparent size over a 1 MiB budget.
    ballast = archive / "synthetic-ballast.csv.gz"
    with ballast.open("wb") as handle:
        handle.truncate(2 * MIB)
    saved_archive = tree_state(archive)
    normal_budget = os.environ["CLEARED_ARCHIVE_MIB"]
    os.environ["CLEARED_ARCHIVE_MIB"] = "1"
    try:
        for attempt in (1, 2):
            context = f"archive budget attempt {attempt}"
            reason = ingest_refused(ingester, pending, context)
            check_pending(pending, context)
            check(db_state(db_path, relation) == saved_db,
                  f"{context}: snapshots or observations changed")
            check(tree_state(archive) == saved_archive,
                  f"{context}: archives changed")
            passed(f"{context} blocked; pending CSVs and DB kept ({reason})")
    finally:
        os.environ["CLEARED_ARCHIVE_MIB"] = normal_budget
        ballast.unlink()

    # The same files must import once space is available, which shows that the
    # refusals above came from the injected faults and not from bad input.
    ids.append(ingest_ok(ingester, pending))
    with closing(db.connect(db_path)) as conn:
        check(count(conn, "snapshots") == 3, "recovery: expected 3 snapshots")
        check(contents_match(conn, relation, ids),
              "recovery: observations do not match the CSVs")
    check_archives(archive, [first, second, pending])
    db_state(db_path, relation)
    passed("preserved CSVs imported after the budget was restored")


def main():
    started = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory(prefix="storage-check-") as tmp:
            run(Path(tmp).resolve())
    except CheckError as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 1
    print(f"OK    all checks passed in {time.perf_counter() - started:.2f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
