"""Seats.aero United upgrade-inventory CSV parser and ingester.

File contract (see spec §3):
  - Filenames look like "PNPZ Data PZ.csv" or "PNPZ Data PZ (1).csv".
  - Columns A-G: departure_date, last_seen, flight_number, aircraft,
    origin_airport, destination_airport, inventory.
  - last_seen is always a relative string ("4 hours ago"), resolved against
    the file's mtime, coarsely (days truncate to a day boundary).
  - inventory is class-prefixed ("PZ4") and is cross-checked against the
    class in the filename; a mismatch logs a warning but the row's own
    prefix wins, since it is row-level truth.

Run standalone to inspect a file without touching the database:
    python -m app.ingest.seatsaero_csv "path/to/PNPZ Data PZ.csv"
"""

import argparse
import csv
import hashlib
import logging
import re
import shutil
from app import storage
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.ingest.base import Ingester
from app.models import IngestResult, ParsedFile, ParsedRow

log = logging.getLogger("cleared.ingest")

FILENAME_RE = re.compile(r"PNPZ Data (\w+)(?: \((\d+)\))?\.csv$")
FLIGHT_RE = re.compile(r"^[A-Z]{2}\d{1,4}[A-Z]?$")
RELATIVE_RE = re.compile(r"^(an?|\d+)\+?\s+(minute|hour|day|week|month)s?\s+ago$")

KNOWN_CLASSES = ["IN", "PN", "PZ", "RN", "XN", "ZN"]


def fare_class_from_filename(name: str) -> str | None:
    """'PNPZ Data PZ (1).csv' -> 'PZ'. None if the name doesn't match."""
    m = FILENAME_RE.search(name)
    fare_class = m.group(1).upper() if m else None
    return fare_class if fare_class in KNOWN_CLASSES else None


def parse_inventory(value: str) -> tuple[str, int] | None:
    """'IN2' -> ('IN', 2). None if malformed."""
    value = value.strip().upper()
    # Every class in the six-file contract is two letters. Splitting at that
    # fixed boundary avoids a regex on every one of hundreds of thousands of
    # otherwise-simple rows while preserving strict validation.
    fare_class, digits = value[:2], value[2:]
    if fare_class not in KNOWN_CLASSES or not digits.isdecimal():
        return None
    return fare_class, int(digits)


def resolve_last_seen(raw: str, ref: datetime) -> str | None:
    """Resolve a relative string against a reference time (the file mtime).

    The granularity is coarse and lossy, so the result is truncated to match:
    minutes to the minute, hours to the hour, days/weeks/months to the day.
    Returns an ISO8601 UTC string, or None if the string is unrecognized.
    """
    s = raw.strip().lower()
    if not s:
        return None
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    if s in ("just now", "now"):
        return ref.replace(second=0, microsecond=0).isoformat()
    m = RELATIVE_RE.match(s)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an") else int(m.group(1))
    unit = m.group(2)
    if unit == "minute":
        dt = (ref - timedelta(minutes=n)).replace(second=0, microsecond=0)
    elif unit == "hour":
        dt = (ref - timedelta(hours=n)).replace(minute=0, second=0, microsecond=0)
    else:
        days = n if unit == "day" else n * 7 if unit == "week" else n * 30
        dt = (ref - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    return dt.isoformat()


def content_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_file(path: str | Path, mtime: datetime | None = None,
               seen_keys: set[tuple[str, str, str, str, str]] | None = None) -> ParsedFile:
    """Parse one CSV. Malformed rows are counted and skipped, never fatal."""
    path = Path(path)
    if mtime is None:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    filename_class = fare_class_from_filename(path.name)
    result = ParsedFile(
        path=str(path),
        filename_class=filename_class,
        file_mtime=mtime.isoformat(),
        content_hash=content_hash(path),
    )
    if filename_class is None:
        result.warnings.append(f"{path.name}: filename does not match the expected pattern")

    mismatch_warned = False
    # A file commonly repeats the same handful of relative ages hundreds of
    # thousands of times. Resolve each distinct phrase once against this
    # file's mtime; the result is identical by definition.
    last_seen_cache: dict[str, str | None] = {}
    if seen_keys is None:
        seen_keys = set()
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        for i, cols in enumerate(reader):
            if i == 0 and cols and cols[0].strip().lower() == "departure_date":
                continue  # header row
            if not any(c.strip() for c in cols):
                continue  # blank line, not worth counting as skipped
            result.source_rows += 1
            row = _parse_row(cols, mtime, last_seen_cache)
            if row is None:
                result.skipped += 1
                log.warning("%s row %d skipped: %r", path.name, i + 1, cols[:7])
                continue
            # Cross-check filename class vs. inventory prefix (spec §3.1).
            if filename_class and row.fare_class != filename_class and not mismatch_warned:
                msg = (f"{path.name}: inventory class {row.fare_class} does not match "
                       f"filename class {filename_class} (row {i + 1})")
                result.warnings.append(msg)
                log.warning(msg)
                mismatch_warned = True
            key = (row.departure_date, row.flight_number, row.origin,
                   row.destination, row.fare_class)
            if key in seen_keys:
                result.skipped += 1
                msg = f"{path.name}: duplicate natural key skipped at row {i + 1}: {key}"
                result.warnings.append(msg)
                log.warning(msg)
                continue
            seen_keys.add(key)
            result.rows.append(row)
    return result


def _parse_row(cols: list[str], mtime: datetime,
               last_seen_cache: dict[str, str | None] | None = None) -> ParsedRow | None:
    """One CSV row -> ParsedRow, or None if it fails validation."""
    if len(cols) < 7:
        return None
    dep, last_seen, flight, aircraft, origin, dest, inventory = (c.strip() for c in cols[:7])
    if len(dep) != 10:
        return None
    try:
        date.fromisoformat(dep)
    except ValueError:
        return None
    flight = flight.upper()
    if not FLIGHT_RE.match(flight):
        return None
    origin, dest = origin.upper(), dest.upper()
    if not (len(origin) == 3 and origin.isalpha() and len(dest) == 3 and dest.isalpha()):
        return None
    inv = parse_inventory(inventory)
    if inv is None:
        return None
    fare_class, seats = inv
    if fare_class not in KNOWN_CLASSES:
        return None
    seen_key = last_seen.strip().lower()
    if last_seen_cache is None:
        resolved_seen = resolve_last_seen(last_seen, mtime) if last_seen else None
    else:
        if seen_key not in last_seen_cache:
            last_seen_cache[seen_key] = (
                resolve_last_seen(last_seen, mtime) if last_seen else None)
        resolved_seen = last_seen_cache[seen_key]
    # The source contract says last_seen is always relative.  Silently
    # accepting an absolute or malformed value would manufacture stale/fresh
    # semantics downstream, so count it as a malformed row instead.
    if not last_seen or resolved_seen is None:
        return None
    return ParsedRow(
        departure_date=dep,
        flight_number=flight,
        aircraft=aircraft or None,
        origin=origin,
        destination=dest,
        fare_class=fare_class,
        seats=seats,
        last_seen_raw=last_seen,
        last_seen_at=resolved_seen,
    )


class SeatsAeroCsvIngester(Ingester):
    """Ingests a batch of Seats.aero CSVs into one snapshot, then archives them."""

    source_name = "seatsaero_csv"

    def __init__(self, db_path: Path, archive_root: Path | None = None):
        self.db_path = Path(db_path)
        # Where ingested files are moved. None = leave files in place (tests).
        self.archive_root = archive_root

    def can_handle(self, path_or_config) -> bool:
        return isinstance(path_or_config, (str, Path)) and \
            fare_class_from_filename(Path(path_or_config).name) is not None

    def ingest(self, paths: list[str]) -> IngestResult:
        paths = list(paths)
        if not any(Path(p).exists() for p in paths):
            return IngestResult(snapshot_id=None, message="no files to ingest")
        # Held across the import check, the database write and the archive move.
        with storage.import_lock(self.db_path, self.archive_root):
            return self._locked_ingest(paths)

    def _locked_ingest(self, paths: list[str]) -> IngestResult:
        """Ingest while holding import_lock.

        Existence is checked again here because another importer may have
        archived these files while this one waited for the lock.
        """
        started = time.perf_counter()
        paths = [Path(p) for p in paths if Path(p).exists()]
        if not paths:
            return IngestResult(snapshot_id=None, message="no files to ingest")

        storage.check_import(self.db_path, self.archive_root, paths)
        # One shared set accounts for duplicate natural keys both within and
        # across files while rows are parsed; no second 600k-row pass.
        batch_seen: set[tuple[str, str, str, str, str]] = set()
        parsed = [parse_file(p, seen_keys=batch_seen) for p in paths]
        parsed_at = time.perf_counter()

        # Same pragmas as the read path: WAL keeps this write from blocking
        # any view, synchronous=NORMAL keeps the commit off the fsync path.
        from app import db as _db
        conn = _db.connect(self.db_path)
        try:
            from app import derived
            previous_count = derived.meta_int(conn, "observation_count")
            if previous_count is None:
                previous_count = conn.execute(
                    "SELECT COUNT(*) FROM observations").fetchone()[0]
            previous_aircraft = set(derived.meta_json(conn, "aircraft_json", []) or [])
            # Every file in the folder is ingested. Two byte-identical exports
            # at different times are two valid snapshots, not a duplicate —
            # skipping the second would punch a false gap in the history and
            # corrupt the "days observed" statistics (spec §5, corrected).
            # The move to _ingested/ is the only dedup guarantee: a file cannot
            # be processed twice because it leaves the watch folder. content_hash
            # is still recorded below for debugging, never to gate ingestion.
            now = datetime.now(timezone.utc)
            # Filename classes describe which exports were present.  Include
            # row-level classes too because the row prefix wins on mismatch;
            # otherwise an accepted mismatched row could never appear in its
            # own class history.
            present = {pf.filename_class for pf in parsed if pf.filename_class}
            present.update(r.fare_class for pf in parsed for r in pf.rows)
            classes = [c for c in KNOWN_CLASSES if c in present]
            total_source_rows = sum(pf.source_rows for pf in parsed)
            total_rows = sum(len(pf.rows) for pf in parsed)
            total_skipped = sum(pf.skipped for pf in parsed)
            current_aircraft: set[str] = set()
            class_totals = {fare_class: 0 for fare_class in classes}
            for pf in parsed:
                for row in pf.rows:
                    if row.aircraft:
                        current_aircraft.add(row.aircraft)
                    class_totals[row.fare_class] += row.seats
            aircraft_values = sorted(previous_aircraft | current_aircraft)

            conn.execute("BEGIN IMMEDIATE")
            bulk_reindex = total_rows >= 100_000
            if bulk_reindex:
                _db.drop_observation_indexes_for_bulk(conn)
                _db.drop_read_model_indexes_for_bulk(conn)
            indexes_dropped_at = time.perf_counter()
            cur = conn.execute(
                "INSERT INTO snapshots (ingested_at, source, classes_present, file_count,"
                " row_count, skipped_count) VALUES (?, ?, ?, ?, ?, ?)",
                (now.isoformat(), self.source_name, ",".join(classes),
                 len(parsed), total_source_rows, total_skipped),
            )
            snapshot_id = cur.lastrowid

            for pf in parsed:
                conn.execute(
                    "INSERT INTO snapshot_files (snapshot_id, source_filename, content_hash,"
                    " fare_class, file_mtime, row_count, skipped_count)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (snapshot_id, Path(pf.path).name, pf.content_hash,
                     pf.filename_class or "?", pf.file_mtime, pf.source_rows, pf.skipped),
                )
                conn.executemany(
                    "INSERT INTO observations (snapshot_id, departure_date,"
                    " flight_number, aircraft, origin, destination, fare_class, seats,"
                    " last_seen_raw, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [(snapshot_id, r.departure_date, r.flight_number, r.aircraft, r.origin,
                      r.destination, r.fare_class, r.seats, r.last_seen_raw, r.last_seen_at)
                     for r in pf.rows],
                )
            inserted_at = time.perf_counter()
            if bulk_reindex:
                _db.create_observation_indexes(conn)
            indexes_created_at = time.perf_counter()
            # The literal latest model and all support caches are part of the
            # same transaction as the source snapshot.  Readers see either the
            # entire old state or the entire new one, never a split-brain gap.
            derived.advance_latest(conn, snapshot_id, classes)
            latest_at = time.perf_counter()
            derived.rebuild(
                conn,
                manage_transaction=False,
                observation_count=previous_count + total_rows,
                aircraft_values=aircraft_values,
                snapshot_class_totals=class_totals,
            )
            # Upgrade eligibility is a time-varying derived fact. Persist a
            # row only when a booked segment's material state flips so an
            # overnight ingest has an explainable change log (F4).
            from app import queries_v2, wallet
            for segment_row in conn.execute("SELECT * FROM segments").fetchall():
                segment = dict(segment_row)
                state = queries_v2.segment_upgrade_state(conn, segment)
                wallet.record_upgrade_state(
                    conn,
                    segment["id"],
                    state["state"],
                    target_class=state.get("target_class"),
                    pluspoints_cost=state.get("pluspoints"),
                    seats=state.get("seats"),
                    balance=state.get("balance"),
                )
            rebuilt_at = time.perf_counter()
            if bulk_reindex:
                _db.create_read_model_indexes(conn)
            read_indexes_at = time.perf_counter()

            inserted = conn.execute(
                "SELECT COUNT(*) FROM observations WHERE snapshot_id = ?", (snapshot_id,)
            ).fetchone()[0]
            expected = total_source_rows - total_skipped
            if inserted != expected or inserted != total_rows:
                raise RuntimeError(
                    f"snapshot reconciliation failed: inserted={inserted}, "
                    f"source_rows={total_source_rows}, skipped={total_skipped}, "
                    f"parsed={total_rows}"
                )
            conn.commit()
            committed_at = time.perf_counter()

            # Move first, matching pipeline steps 8–9.  Once the snapshot is
            # committed, no later maintenance failure may leave source files
            # in the watch folder where they could be ingested again.
            self._archive([Path(pf.path) for pf in parsed], now)

            # Query planner statistics follow the durable snapshot.  ANALYZE
            # failure is loud but does not invalidate already reconciled data.
            try:
                # A bounded sample keeps planner statistics useful without
                # turning maintenance into a second full index walk.
                conn.execute("PRAGMA analysis_limit=1000")
                conn.execute("ANALYZE")
                conn.commit()
            except sqlite3.Error:
                conn.rollback()
                log.exception("snapshot %d committed but ANALYZE failed", snapshot_id)
            finished = time.perf_counter()

            log.info("snapshot %d ingested: %d file(s), %d row(s), %d skipped, classes %s",
                     snapshot_id, len(parsed), inserted, total_skipped, ",".join(classes))
            log.info(
                "snapshot %d timing: parse=%.3fs drop=%.3fs insert=%.3fs index=%.3fs "
                "latest=%.3fs derived=%.3fs read-index=%.3fs commit=%.3fs post=%.3fs total=%.3fs",
                snapshot_id,
                parsed_at - started,
                indexes_dropped_at - parsed_at,
                inserted_at - indexes_dropped_at,
                indexes_created_at - inserted_at,
                latest_at - indexes_created_at,
                rebuilt_at - latest_at,
                read_indexes_at - rebuilt_at,
                committed_at - read_indexes_at,
                finished - committed_at,
                finished - started,
            )
            for pf in parsed:
                if pf.skipped:
                    log.info("  %s: %d row(s) skipped", Path(pf.path).name, pf.skipped)
                for w in pf.warnings:
                    log.warning("  %s", w)

            return IngestResult(
                snapshot_id=snapshot_id,
                files=len(parsed),
                rows=inserted,
                skipped=total_skipped,
                classes_present=",".join(classes),
                message=f"snapshot {snapshot_id} ingested",
            )
        finally:
            conn.close()

    @staticmethod
    def _unique_dir(parent: Path, stamp: str) -> Path:
        """Create and return a directory that no other import has used."""
        parent.mkdir(parents=True, exist_ok=True)
        n = 0
        while True:
            candidate = parent / (stamp if n == 0 else f"{stamp}-{n}")
            try:
                candidate.mkdir()  # exclusive: fails if it already exists
                return candidate
            except FileExistsError:
                n += 1

    def _archive(self, paths: list[Path], when: datetime) -> None:
        """Move every ingested file out of the watch folder. Never delete.

        The move is the idempotency guarantee — a file that has left the watch
        folder cannot be re-ingested. If a move to _ingested/ fails, the file
        must NOT be left in the watch folder (where the next watcher event would
        re-ingest it), so it is quarantined instead and logged loudly.
        """
        if self.archive_root is None:
            return
        stamp = when.strftime("%Y%m%d-%H%M%S-%f")
        # Created on first use. A repeated file name gets a fresh directory so
        # one move can never overwrite another.
        dest: Path | None = None
        quarantine: Path | None = None
        dest_names: set[str] = set()
        quarantine_names: set[str] = set()
        for p in paths:
            if not p.exists():
                continue
            try:
                if dest is None or p.name.casefold() in dest_names:
                    dest = self._unique_dir(
                        Path(self.archive_root) / "_ingested", stamp)
                    dest_names = set()
                dest_names.add(p.name.casefold())
                shutil.move(str(p), str(dest / p.name))
                storage.compress_archive(dest / p.name)
            except OSError as e:
                log.error("FAILED to archive %s to _ingested/ (%s) — quarantining "
                          "so it is not re-ingested", p.name, e)
                try:
                    if quarantine is None or p.name.casefold() in quarantine_names:
                        quarantine = self._unique_dir(
                            Path(self.archive_root) / "_quarantine", stamp)
                        quarantine_names = set()
                    quarantine_names.add(p.name.casefold())
                    shutil.move(str(p), str(quarantine / p.name))
                    log.error("  quarantined: %s", quarantine / p.name)
                except OSError as e2:
                    log.critical("  ALSO failed to quarantine %s (%s) — the file is "
                                 "still in the watch folder and WILL be re-ingested. "
                                 "Move or delete it manually.", p.name, e2)


def main(argv: list[str] | None = None) -> int:
    """Parse CSVs or ingest them into a SQLite database from the command line.

    Parsing is the safe default. Passing ``--db`` runs the same transaction,
    reconciliation, latest-model update, and optional archive move used by the
    watcher, which keeps the PRD's data path independently testable before the
    web server is involved.
    """
    parser = argparse.ArgumentParser(
        description="Inspect or ingest Seats.aero upgrade-inventory CSV files")
    parser.add_argument("paths", nargs="+", type=Path, help="CSV files in one snapshot")
    parser.add_argument("--db", type=Path,
                        help="ingest the files into this database instead of only parsing")
    parser.add_argument("--archive-root", type=Path,
                        help="after a successful ingest, move files below this root's _ingested folder")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.archive_root and not args.db:
        parser.error("--archive-root requires --db")

    missing = [str(path) for path in args.paths if not path.is_file()]
    if missing:
        parser.error("file not found: " + ", ".join(missing))

    if args.db:
        from app import db as _db, refdata

        _db.init_db(args.db)
        conn = _db.connect(args.db)
        try:
            refdata.load_bundled_reference(conn)
        finally:
            conn.close()
        result = SeatsAeroCsvIngester(args.db, args.archive_root).ingest(
            [str(path) for path in args.paths])
        print(f"snapshot_id={result.snapshot_id} files={result.files} rows={result.rows} "
              f"skipped={result.skipped} classes={result.classes_present}")
        return 0 if result.snapshot_id is not None else 1

    # Standalone inspection: parse files and print a summary, no DB involved.
    seen_keys: set[tuple[str, str, str, str, str]] = set()
    for path in args.paths:
        pf = parse_file(path, seen_keys=seen_keys)
        print(f"\n{path}")
        print(f"  filename class : {pf.filename_class}")
        print(f"  file mtime     : {pf.file_mtime}")
        print(f"  rows parsed    : {len(pf.rows)}")
        print(f"  rows skipped   : {pf.skipped}")
        for w in pf.warnings:
            print(f"  warning        : {w}")
        for r in pf.rows[:5]:
            print(f"    {r.departure_date} {r.flight_number} {r.origin}->{r.destination} "
                  f"{r.fare_class}{r.seats} last_seen={r.last_seen_raw!r} -> {r.last_seen_at}")
        if len(pf.rows) > 5:
            print(f"    ... {len(pf.rows) - 5} more")
    return 0


if __name__ == "__main__":
    sys.exit(main())
