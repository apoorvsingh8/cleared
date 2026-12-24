"""Bound local growth without discarding observations, trips or search history."""
from contextlib import closing
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
import zlib

from app import config

MIB = 1024 ** 2
log = logging.getLogger("cleared.storage")


def budgets():
    values = config.load_settings().get("storage", {})
    result = {}
    for name, default in (("database_mib", 4096), ("archive_mib", 1024),
                          ("reserve_mib", 1024)):
        n = int(os.getenv("CLEARED_" + name.upper(), values.get(name, default)))
        if n < (64 if name == "database_mib" else 1):
            raise ValueError(f"Invalid storage setting {name}")
        result[name] = n * MIB
    return result


def configure(conn):
    page = conn.execute("PRAGMA page_size").fetchone()[0]
    pages = budgets()["database_mib"] // page
    # SQLite clamps to the existing size when a user lowers the ceiling.
    conn.execute(f"PRAGMA max_page_count={pages}")
    conn.execute(f"PRAGMA wal_autocheckpoint={max(1, 8*MIB//page)}")
    conn.execute(f"PRAGMA journal_size_limit={8*MIB}")


def pack(value):
    text = json.dumps(value, separators=(",", ":"))
    if len(text) < 1024:
        return text
    blob = zlib.compress(text.encode(), 3)
    return blob if len(blob) < len(text) else text


def unpack(value):
    # Previous releases wrote JSON text. Compressed records use SQLite BLOB.
    return json.loads(zlib.decompress(value) if isinstance(value, bytes) else value)


def prune(conn):
    # Only expired API cache rows are removed, never history.
    for table in ("seatsaero_api_cache", "serpapi_cache"):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (table,)).fetchone():
            conn.execute(f"DELETE FROM {table} WHERE julianday(expires_at) <= julianday('now')")


def tree_bytes(root):
    total = 0
    for base, _, files in os.walk(root):
        for name in files:
            try:
                total += (Path(base) / name).lstat().st_size
            except FileNotFoundError:
                continue
    return total


def _logical_bytes(path, size, wal):
    """Database size including committed WAL pages, as max_page_count sees it."""
    if not wal:
        return size
    try:
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as conn:
            pages = conn.execute("PRAGMA page_count").fetchone()[0]
            page = conn.execute("PRAGMA page_size").fetchone()[0]
        return max(size, pages * page)
    except sqlite3.Error:
        # Conservative upper bound when the database cannot be queried.
        return size + wal


def status(path, watch):
    limits = budgets()
    size = Path(path).stat().st_size
    wal = Path(str(path) + "-wal")
    try:
        journal = wal.stat().st_size
    except FileNotFoundError:
        journal = 0
    used = _logical_bytes(path, size, journal)
    archive = tree_bytes(watch / "_ingested") if watch else 0
    free = shutil.disk_usage(Path(path).parent).free
    if watch and watch.exists():
        free = min(free, shutil.disk_usage(watch).free)
    return {**limits, "database": size, "database_used": used, "wal": journal,
            "archive": archive, "free": free,
            "warning": used >= limits["database_mib"] * .85
            or archive >= limits["archive_mib"] * .85 or free <= limits["reserve_mib"]}


def check_import(path, watch, files):
    info = status(path, watch)
    incoming = sum(p.stat().st_size for p in files)
    if watch and info["archive"] + incoming > info["archive_mib"]:
        raise RuntimeError("Archive budget reached. Move older _ingested folders or raise archive_mib, then Scan now.")
    # Pages still in the WAL will extend the main file at the next checkpoint.
    pending = info["database_used"] - info["database"]
    if info["free"] < info["reserve_mib"] + pending + incoming * 8:
        raise RuntimeError("Insufficient free space for import. Free space and Scan now.")
    if info["database_used"] >= info["database_mib"] * .95:
        raise RuntimeError("Database near limit. Compact or increase database_mib, restart and Scan now.")


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_gzip(path, temp, fd, before):
    """Write a synced gzip copy to temp and return the source digest."""
    digest = hashlib.sha256()
    # The gzip header holds whole unsigned 32-bit seconds. The exact
    # nanosecond mtime is carried by the file itself.
    header_mtime = min(max(before.st_mtime_ns // 10**9, 0), 2**32 - 1)
    with os.fdopen(fd, "wb") as out:
        with path.open("rb") as src, gzip.GzipFile(
                filename=path.name, mode="wb", fileobj=out,
                mtime=header_mtime) as gz:
            while chunk := src.read(MIB):
                digest.update(chunk)
                gz.write(chunk)
        out.flush()
        os.chmod(temp, stat.S_IMODE(before.st_mode))
        os.utime(temp, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.fsync(out.fileno())
    return digest.digest()


def _verify_gzip(temp, expected, before):
    digest = hashlib.sha256()
    with gzip.open(temp, "rb") as gz:
        while chunk := gz.read(MIB):
            digest.update(chunk)
    if digest.digest() != expected:
        raise OSError("compressed copy does not match the original")
    if temp.stat().st_mtime_ns != before.st_mtime_ns:
        raise OSError("filesystem did not preserve the original mtime")


def compress_archive(path):
    # The CSV is already outside the watch queue. Keep it on any failure.
    dest = path.with_suffix(path.suffix + ".gz")
    temp = None
    published = False
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise OSError("archive is not a regular file")
        if os.path.lexists(dest):
            raise FileExistsError(f"{dest} already exists")
        if shutil.disk_usage(path.parent).free < before.st_size + MIB:
            raise OSError("insufficient free space to compress archive")

        fd, name = tempfile.mkstemp(prefix=".compress-", suffix=".tmp",
                                    dir=path.parent)
        temp = Path(name)
        expected = _write_gzip(path, temp, fd, before)
        if temp.stat().st_size >= before.st_size:
            return
        _verify_gzip(temp, expected, before)
        if _identity(path.lstat()) != _identity(before):
            raise OSError("archive changed during compression")

        # A hard link publishes the finished file atomically and, unlike
        # rename, fails if the destination exists.
        os.link(temp, dest)
        published = True
        _fsync_dir(path.parent)
        if _identity(path.lstat()) != _identity(before):
            raise OSError("archive changed during compression")
        path.unlink()
    except (OSError, EOFError, zlib.error):
        log.exception("Archive compression failed for %s. Retaining original.", path)
        # Withdraw only our own output, and only while the original exists.
        if published and path.exists():
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                log.exception("Could not remove duplicate archive %s", dest)
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                log.exception("Could not remove temporary file %s", temp)


# --- Import serialization -------------------------------------------------
import threading as _threading  # noqa: E402
import time as _time  # noqa: E402
from contextlib import contextmanager as _contextmanager  # noqa: E402

try:
    import fcntl as _fcntl
except ImportError:  # Windows
    _fcntl = None
    import msvcrt as _msvcrt

# Reentrant, so a nested import_lock in one thread cannot deadlock. The held
# set is only touched while this lock is owned.
_IMPORT_THREAD_LOCK = _threading.RLock()
_IMPORT_LOCKS_HELD: set[Path] = set()


def _lock_fd(fd: int) -> None:
    """Block until this descriptor holds an exclusive advisory lock."""
    if _fcntl is not None:
        _fcntl.flock(fd, _fcntl.LOCK_EX)
        return
    import errno
    while True:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            _msvcrt.locking(fd, _msvcrt.LK_NBLCK, 1)
            return
        except OSError as e:
            if e.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            _time.sleep(0.1)


def _unlock_fd(fd: int) -> None:
    if _fcntl is not None:
        _fcntl.flock(fd, _fcntl.LOCK_UN)
        return
    os.lseek(fd, 0, os.SEEK_SET)
    _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)


@_contextmanager
def import_lock(db_path: Path, archive_root: Path | None = None):
    """Serialize cooperating importers across threads and processes.

    Locks both the database and the archive root, so importers sharing either
    one are mutually exclusive. Waits until the locks are available. The lock
    files are intentionally never deleted: unlinking one would let two
    processes lock different inodes at the same path. The OS releases the
    locks if a process dies.
    """
    db = Path(db_path).resolve()
    targets = {db.with_name(db.name + ".import.lock")}
    if archive_root is not None:
        targets.add(Path(archive_root).resolve() / ".import.lock")

    with _IMPORT_THREAD_LOCK:
        acquired: list[tuple[Path, int]] = []
        try:
            # A consistent order prevents deadlock between processes.
            for target in sorted(targets):
                if target in _IMPORT_LOCKS_HELD:
                    continue  # already held by an outer call in this thread
                target.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(target, os.O_RDWR | os.O_CREAT, 0o644)
                try:
                    _lock_fd(fd)
                except BaseException:
                    os.close(fd)
                    raise
                acquired.append((target, fd))
                _IMPORT_LOCKS_HELD.add(target)
            yield
        finally:
            for target, fd in reversed(acquired):
                _IMPORT_LOCKS_HELD.discard(target)
                # Closing the only descriptor also releases the lock.
                try:
                    _unlock_fd(fd)
                except OSError:
                    pass
                finally:
                    os.close(fd)
