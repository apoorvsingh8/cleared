"""Folder watcher and batch manager.

Batching rules (spec §5):
  - A new file is debounced for 3 seconds and its size must be stable
    before it is read (browsers write partial files).
  - A stable file joins the open batch if less than 90 seconds have passed
    since the last file joined; otherwise it opens a new batch.
  - A batch closes when 90 seconds pass with no new file, or when all six
    known fare classes are present. Fewer than six files is still valid.

The watcher runs as a daemon thread inside the FastAPI process, so run.sh
only has to start uvicorn, and the Settings panel can restart the watcher
(e.g. after a watch-dir change) without restarting the server.
"""

import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    from watchdog.events import FileSystemEventHandler
    # Polling avoids a watchdog/FSEvents failure mode where start() succeeds
    # but the macOS emitter dies immediately, leaving the UI claiming the
    # watcher is alive.  A one-second poll is negligible for one local folder
    # and still feeds the exact same debounce and 90-second batch state
    # machine below.
    from watchdog.observers.polling import PollingObserver as Observer
except ModuleNotFoundError:  # parser/ingester CLI remains usable without server extras
    class FileSystemEventHandler:  # type: ignore[no-redef]
        pass
    Observer = None  # type: ignore[assignment]

from app.ingest.seatsaero_csv import KNOWN_CLASSES, SeatsAeroCsvIngester, fare_class_from_filename

log = logging.getLogger("cleared.ingest")

DEBOUNCE_SECONDS = 3
BATCH_WINDOW_SECONDS = 90


class _CsvHandler(FileSystemEventHandler):
    """Feeds new .csv paths into the watcher's pending set."""

    def __init__(self, service: "WatcherService"):
        self.service = service

    def on_created(self, event):
        if not event.is_directory:
            self.service.notice(Path(event.src_path))

    def on_moved(self, event):
        # A download finishing often shows up as a rename (.crdownload -> .csv).
        if not event.is_directory:
            self.service.notice(Path(event.dest_path))

    def on_modified(self, event):
        if not event.is_directory:
            self.service.notice(Path(event.src_path))


class WatcherService:
    """Owns the watchdog observer, the batching state machine, and status."""

    def __init__(self, watch_dir: Path, db_path: Path, *,
                 debounce_seconds: float = DEBOUNCE_SECONDS,
                 batch_window_seconds: float = BATCH_WINDOW_SECONDS):
        self.watch_dir = Path(watch_dir)
        self.db_path = Path(db_path)
        self.debounce_seconds = float(debounce_seconds)
        self.batch_window_seconds = float(batch_window_seconds)
        self._observer: Observer | None = None
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        # Held for the duration of an ingest, so the background batcher and a
        # manual /api/ingest/scan can never write at the same time.
        self._ingest_lock = threading.Lock()
        # pending: path -> {"first_seen": t, "size": n, "stable_since": t|None}
        self._pending: dict[Path, dict] = {}
        # Paths currently being processed this run. The in-run guard: a watcher
        # event for a path already in flight is ignored, so a file cannot be
        # ingested twice within one run before it is moved out of the folder.
        self._in_flight: set[Path] = set()
        # open batch: {"files": [Path], "last_join": t} or None
        self._batch: dict | None = None
        self.ingesting = False
        self.last_ingest_at: str | None = None
        self.last_result: str | None = None

    # ---- lifecycle -------------------------------------------------------

    def start(self) -> None:
        if Observer is None:
            raise RuntimeError("watchdog is not installed; install project requirements")
        self._stop.clear()
        self._observer = Observer(timeout=1)
        self._observer.schedule(_CsvHandler(self), str(self.watch_dir), recursive=False)
        self._observer.daemon = True
        self._observer.start()
        self._worker = threading.Thread(target=self._run, daemon=True, name="cleared-batcher")
        self._worker.start()
        log.info("watcher started on %s", self.watch_dir)

    def stop(self) -> None:
        self._stop.set()
        if self._observer:
            self._observer.stop()
            self._observer.join(timeout=5)
            self._observer = None
        if self._worker:
            self._worker.join(timeout=5)
            self._worker = None
        with self._lock:
            self._pending.clear()
            self._batch = None
        log.info("watcher stopped")

    def restart(self, new_watch_dir: Path) -> None:
        """Swap the watch directory without restarting the server."""
        self.stop()
        self.watch_dir = Path(new_watch_dir)
        self.start()

    @property
    def alive(self) -> bool:
        return bool(self._observer and self._observer.is_alive()
                    and self._worker and self._worker.is_alive())

    def status(self) -> dict:
        return {
            "alive": self.alive,
            "watch_dir": str(self.watch_dir),
            "ingesting": self.ingesting,
            "last_ingest_at": self.last_ingest_at,
            "last_result": self.last_result,
        }

    # ---- event intake ----------------------------------------------------

    def notice(self, path: Path) -> None:
        """Register a candidate file; ignores non-CSVs and the archive dirs."""
        if path.suffix.lower() != ".csv":
            return
        if "_ingested" in path.parts or "_quarantine" in path.parts:
            return
        if fare_class_from_filename(path.name) is None:
            return
        with self._lock:
            # In-run guard: don't re-register a file that is already being
            # ingested this run.
            if path in self._in_flight:
                return
            entry = self._pending.get(path)
            size = path.stat().st_size if path.exists() else -1
            if entry is None:
                self._pending[path] = {"first_seen": time.monotonic(),
                                       "size": size, "stable_since": time.monotonic()}
            elif entry["size"] != size:
                entry["size"] = size
                entry["stable_since"] = time.monotonic()

    # ---- batching loop ---------------------------------------------------

    def _run(self) -> None:
        while not self._stop.is_set():
            time.sleep(1)
            try:
                self._tick()
            except Exception:
                log.exception("watcher tick failed")

    def _tick(self) -> None:
        now = time.monotonic()
        ready: list[Path] = []
        with self._lock:
            for path, entry in list(self._pending.items()):
                if path in self._in_flight:      # already being ingested this run
                    del self._pending[path]
                    continue
                if not path.exists():
                    del self._pending[path]
                    continue
                size = path.stat().st_size
                if size != entry["size"]:
                    entry["size"] = size
                    entry["stable_since"] = now
                    continue
                # Debounced and size-stable for 3s -> ready to join a batch.
                if now - entry["stable_since"] >= self.debounce_seconds:
                    ready.append(path)
                    del self._pending[path]

            for path in ready:
                if (self._batch is None
                        or now - self._batch["last_join"] > self.batch_window_seconds):
                    self._batch = {"files": [], "last_join": now}
                    log.info("batch opened")
                if path not in self._batch["files"]:
                    self._batch["files"].append(path)
                    self._batch["last_join"] = now
                    log.info("batch += %s", path.name)

            batch_to_close = None
            if self._batch:
                classes = {fare_class_from_filename(p.name) for p in self._batch["files"]}
                window_elapsed = (now - self._batch["last_join"]
                                  >= self.batch_window_seconds)
                all_classes = classes >= set(KNOWN_CLASSES)
                if window_elapsed or all_classes:
                    batch_to_close = self._batch["files"]
                    # Mark in-flight while still holding the lock, so no event
                    # can re-register these paths before ingest starts.
                    self._in_flight.update(batch_to_close)
                    self._batch = None

        if batch_to_close:
            self._ingest(batch_to_close)

    def _ingest(self, files: list[Path]) -> None:
        """Ingest a set of files. Callers must have added them to _in_flight
        under the lock first; this clears them when done.

        `_ingest_lock` serializes the background batcher against a manual
        scan, so two ingests never write concurrently.
        """
        with self._ingest_lock:
            return self._ingest_locked(files)

    def _ingest_locked(self, files: list[Path]) -> None:
        self.ingesting = True
        try:
            ingester = SeatsAeroCsvIngester(self.db_path, archive_root=self.watch_dir)
            result = ingester.ingest([str(p) for p in files])
            self.last_ingest_at = datetime.now(timezone.utc).isoformat()
            self.last_result = result.message
            return result
        except Exception:
            log.exception("batch ingest failed")
            self.last_result = "ingest failed — see data/ingest.log"
        finally:
            self.ingesting = False
            # Files have been moved out of the watch folder (or quarantined);
            # release the in-run guard so a genuinely new file of the same name
            # from a later export can be ingested.
            with self._lock:
                self._in_flight.difference_update(files)

    # ---- manual sweep ----------------------------------------------------

    def scan_now(self) -> dict:
        """Ingest waiting files using the same 90-second/six-class batches.

        A manual scan can find more than one export accumulated while the app
        was stopped.  Combining all of them into one snapshot would silently
        discard duplicate natural keys, so partition by mtime window and close
        each batch as soon as all six classes are represented.
        """
        files = sorted(p for p in self.watch_dir.glob("*.csv")
                       if fare_class_from_filename(p.name) is not None)
        with self._lock:
            # Skip anything already being ingested by the background loop.
            files = [p for p in files if p not in self._in_flight]
            if not files:
                return {"snapshot_id": None, "message": "no new CSV files in watch folder"}
            # Claim these files and drop them from the pending set / open batch
            # so the background loop can't double-ingest them.
            self._in_flight.update(files)
            for p in files:
                self._pending.pop(p, None)
            if self._batch:
                self._batch["files"] = [f for f in self._batch["files"] if f not in files]
                if not self._batch["files"]:
                    self._batch = None
        # Run the ingest on a dedicated thread rather than on the request
        # thread that FastAPI handed this endpoint: parsing and inserting a
        # full export is the heaviest work the process does, and it has no
        # business occupying a request-serving worker. The request still waits
        # for the result, so the caller's behaviour is unchanged.
        batches = self._manual_batches(files)
        results = []

        def run_batches():
            for batch in batches:
                result = self._ingest(batch)
                if result is not None:
                    results.append(result)

        worker = threading.Thread(target=run_batches, name="cleared-manual-ingest")
        worker.start()
        worker.join()
        return {"message": self.last_result,
                "snapshot_ids": [r.snapshot_id for r in results if r.snapshot_id is not None],
                "files": sum(r.files for r in results),
                "rows": sum(r.rows for r in results),
                "skipped": sum(r.skipped for r in results)}

    def _manual_batches(self, files: list[Path]) -> list[list[Path]]:
        ordered = sorted(files, key=lambda p: (p.stat().st_mtime, p.name))
        batches: list[list[Path]] = []
        current: list[Path] = []
        classes: set[str] = set()
        last_mtime: float | None = None
        for path in ordered:
            mtime = path.stat().st_mtime
            fare_class = fare_class_from_filename(path.name)
            if current and (mtime - (last_mtime or mtime) > self.batch_window_seconds
                            or fare_class in classes):
                batches.append(current)
                current, classes = [], set()
            current.append(path)
            if fare_class:
                classes.add(fare_class)
            last_mtime = mtime
            if classes >= set(KNOWN_CLASSES):
                batches.append(current)
                current, classes, last_mtime = [], set(), None
        if current:
            batches.append(current)
        return batches
