"""FastAPI app: JSON API + static frontend + in-process folder watcher."""

import csv
import io
import json
import logging
from logging.handlers import RotatingFileHandler
from app import storage
import os
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import config, db, derived, queries, queries_v2, refdata
from app.api_enrichment import router as enrichment_router
from app.api_routemaxx import router as routemaxx_router
from app.api_saved import router as saved_router
from app.api_v2 import router as v2_router
from app.api_wallet import router as wallet_router
from app.api_awards import (
    close_awards,
    configure_awards,
    router as awards_router,
    start_awards_scheduler,
    stop_awards_scheduler,
)
from app.api_serp import (
    close_serp,
    configure_serp,
    router as serp_router,
    start_watch_scheduler,
    stop_watch_scheduler,
)
from app.ingest.watcher import WatcherService

log = logging.getLogger("cleared")


def _setup_logging():
    """Log to stdout and to data/ingest.log."""
    (config.ROOT / "data").mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # httpx logs full request URLs at INFO. SerpApi carries its api_key as a
    # query parameter, so that line would write the key to disk on every
    # call. The app's own loggers already record engine+params with the key
    # stripped; the transport logger stays at WARNING.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not any(isinstance(h, logging.FileHandler) for h in root.handlers):
        fh = RotatingFileHandler(config.ROOT / "data" / "ingest.log", maxBytes=2**20, backupCount=2)
        fh.setFormatter(fmt)
        root.addHandler(fh)
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


watcher: WatcherService | None = None
DB_PATH: Path | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global watcher, DB_PATH
    _setup_logging()
    settings = config.load_settings()
    DB_PATH = config.db_path(settings)
    db.init_db(DB_PATH)
    conn = db.connect(DB_PATH)
    try:
        with conn:
            storage.prune(conn)
        refdata.load_bundled_reference(conn)
        # Derived read state must reflect the newest snapshot before we serve.
        # Normally already current (ingest rebuilds it); this covers a first
        # boot after the tables were added, or a crash mid-ingest.
        derived.ensure_fresh(conn)
        # Bundle 4 item 40: options saved as frozen snapshots become live
        # saved objects — the snapshot turns into the first history entry.
        from app import saved_objects
        migrated = saved_objects.migrate_snapshot_options(conn)
        if migrated:
            log.info("migrated %d snapshot trip option(s) to live objects", migrated)
    finally:
        conn.close()
    watch_dir = config.ensure_watch_dir(config.resolved_watch_dir(settings))
    watcher = WatcherService(
        watch_dir, DB_PATH,
        debounce_seconds=settings["ingest"].get("debounce_seconds", 3),
        batch_window_seconds=settings["ingest"].get("batch_window_seconds", 90),
    )
    watcher.start()
    configure_awards(DB_PATH, settings)
    start_awards_scheduler(DB_PATH, settings)
    configure_serp(DB_PATH, settings)
    start_watch_scheduler(DB_PATH)
    log.info("cleared up — watching %s, db %s", watch_dir, DB_PATH)
    yield
    await stop_watch_scheduler()
    await close_serp()
    await stop_awards_scheduler()
    await close_awards()
    watcher.stop()
    db.close_pools()


app = FastAPI(title="Cleared", lifespan=lifespan)


def get_conn():
    return db.pooled_connection(DB_PATH)


# ---------------------------------------------------------------- observations

@app.get("/api/observations")
def list_observations(
    fare_class: str | None = Query(None, alias="class", description="comma-separated"),
    origin: str | None = None,
    dest: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    min_seats: int | None = None,
    flight: str | None = None,
    fresh: int | None = Query(None, description="only rows seen within N hours"),
    sort: str = "departure_date",
    page: int = 1,
    format: str = "json",
):
    descending = sort.startswith("-")
    classes = [c.strip().upper() for c in fare_class.split(",") if c.strip()] if fare_class else None
    conn = get_conn()
    try:
        page_size = 10_000 if format == "csv" else queries_v2.PAGE_SIZE
        rows, total, stale_hidden = queries_v2.latest_rows(
            conn, fare_classes=classes, origin=origin, dest=dest, date_from=date_from,
            date_to=date_to, min_seats=min_seats, flight=flight, fresh_hours=fresh,
            sort=sort.lstrip("-"), descending=descending,
            page=max(1, page), page_size=page_size)
    finally:
        conn.close()

    if format == "csv":
        # Re-export of the current filtered view, same column order as the source.
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["departure_date", "last_seen", "flight_number", "aircraft",
                    "origin_airport", "destination_airport", "inventory"])
        for r in rows:
            w.writerow([r["departure_date"], r["last_seen_raw"], r["flight_number"],
                        r["aircraft"], r["origin"], r["destination"],
                        f"{r['fare_class']}{r['seats']}"])
        return PlainTextResponse(buf.getvalue(), media_type="text/csv", headers={
            "Content-Disposition": "attachment; filename=cleared-export.csv"})

    return {"rows": rows, "total": total, "page": page,
            "page_size": queries_v2.PAGE_SIZE,
            "pages": max(1, -(-total // queries_v2.PAGE_SIZE)),
            "stale_hidden": stale_hidden}


@app.get("/api/observations/{natural_key}/history")
def observation_history(natural_key: str):
    """natural_key = 'YYYY-MM-DD|UA123|SFO|FRA|PZ' (URL-encoded)."""
    parts = unquote(natural_key).split("|")
    if len(parts) != 5:
        raise HTTPException(400, "natural key must be date|flight|origin|dest|class")
    conn = get_conn()
    try:
        h = queries_v2.key_history(conn, *parts)
    finally:
        conn.close()
    if h is None:
        raise HTTPException(404, "no observations for that key")
    return h


@app.get("/api/logs")
def ingest_log(lines: int = 400):
    """The tail of data/ingest.log, for the 'View log' link on a skipped-row
    notice. Ingest problems stay inline, never as a banner (§8.16)."""
    path = config.ROOT / "data" / "ingest.log"
    if not path.exists():
        return PlainTextResponse("no log yet")
    text = path.read_text(errors="replace").splitlines()[-max(1, lines):]
    return PlainTextResponse("\n".join(text))


@app.get("/api/snapshots")
def snapshots():
    conn = get_conn()
    try:
        return {"snapshots": queries.snapshot_log(conn)}
    finally:
        conn.close()


# ---------------------------------------------------------------------- ingest

@app.post("/api/ingest/scan")
def ingest_scan():
    if watcher is None:
        raise HTTPException(503, "watcher not running")
    return watcher.scan_now()


@app.post("/api/watcher/restart")
def watcher_restart():
    """The 'Watcher stopped. → Restart' action from §8.16."""
    if watcher is None:
        raise HTTPException(503, "watcher not running")
    watcher.restart(config.resolved_watch_dir())
    return watcher.status()


@app.post("/api/open-watch-folder")
def open_watch_folder():
    """Reveal the watch folder in the OS file manager.

    A browser cannot navigate to file:// from an http page, so the button
    would otherwise have to be relabelled. The server is on the same machine
    as the user, so it opens the folder itself — no shell, fixed argv.
    """
    import subprocess
    import sys
    path = config.ensure_watch_dir(config.resolved_watch_dir())
    opener = {"darwin": ["open"], "win32": ["explorer"]}.get(sys.platform, ["xdg-open"])
    try:
        subprocess.run([*opener, str(path)], check=False)
    except OSError as e:
        raise HTTPException(500, f"could not open {path}: {e}")
    return {"opened": str(path)}


# ------------------------------------------------------------ config & health

@app.get("/api/fare-classes")
def fare_classes():
    return JSONResponse(json.loads((config.ROOT / "config" / "fare_classes.json").read_text()))


_award_sync_cache: dict = {"at": 0.0, "value": None}


def _award_sync_status(conn) -> dict:
    """Award-side facts for the sync popover: row count, quota, next sync.

    Health is polled every 10s per open tab; the award-row COUNT is ~80ms at
    326k rows, so the whole block is cached for 60s.
    """
    import time as _time
    if _time.monotonic() - _award_sync_cache["at"] < 60 and _award_sync_cache["value"]:
        return _award_sync_cache["value"]
    value = {"award_row_count": None, "award_quota": None,
             "award_last_sync_at": None, "next_sync_hours": None}
    try:
        value["award_row_count"] = conn.execute(
            "SELECT COUNT(*) FROM latest_awards").fetchone()[0]
        value["award_last_sync_at"] = conn.execute(
            "SELECT MAX(started_at) FROM award_job_runs WHERE job_name='award_daily'"
        ).fetchone()[0]
    except sqlite3.OperationalError:
        pass  # award schema not initialised yet — popover shows dashes
    try:
        from app.api_awards import get_awards_client
        value["award_quota"] = get_awards_client().quota_status()
    except Exception:
        pass
    # award_daily cadence is "once per UTC day", checked hourly: if it ran
    # today the next run lands just after the next UTC midnight; if it has
    # not, the scheduler picks it up within the hour.
    last = value["award_last_sync_at"]
    if last:
        now = datetime.now(timezone.utc)
        ran_today = last[:10] == now.date().isoformat()
        value["next_sync_hours"] = (
            round((24 - now.hour - now.minute / 60) % 24, 1) if ran_today else 1)
    _award_sync_cache["value"] = value
    _award_sync_cache["at"] = _time.monotonic()
    return value


@app.get("/api/health")
def health():
    conn = get_conn()
    try:
        # Polled every 10s by every open tab; COUNT(*) over 637k observations
        # is a full index scan, so the count is precomputed at ingest.
        obs = derived.meta_int(conn, "observation_count")
        if obs is None:
            obs = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        snaps = conn.execute(
            "SELECT COUNT(*) FROM snapshots WHERE source='seatsaero_csv'"
        ).fetchone()[0]
        last = conn.execute(
            "SELECT MAX(ingested_at) FROM snapshots WHERE source='seatsaero_csv'"
        ).fetchone()[0]
        award = _award_sync_status(conn)
    finally:
        conn.close()
    status = watcher.status() if watcher else {"alive": False}
    # Files sitting in the watch folder, for the header's "N files ready" control.
    pending = 0
    if status.get("watch_dir"):
        try:
            from app.ingest.seatsaero_csv import fare_class_from_filename
            pending = sum(1 for p in Path(status["watch_dir"]).glob("*.csv")
                          if fare_class_from_filename(p.name))
        except OSError:
            pass
    return {"watcher": status, "watch_dir": status.get("watch_dir"),
            "last_ingest_at": status.get("last_ingest_at") or last,
            "observation_count": obs, "snapshot_count": snaps,
            "pending_files": pending, **award}


class SettingsUpdate(BaseModel):
    watch_dir: str | None = None
    api_key: str | None = None
    fresh_hours: int | None = None
    density: str | None = None


@app.get("/api/settings")
def get_settings():
    s = config.load_settings()
    configured_key = os.environ.get("CLEARED_SEATSAERO_KEY") or \
        s.get("seatsaero", {}).get("api_key", "")
    key_hint = f"••••{configured_key[-4:]}" if configured_key else ""
    # SerpApi mirrors the Seats.aero shape exactly: enabled + env flag +
    # masked last-4. The key value itself never leaves the server.
    serp_key = os.environ.get("CLEARED_SERPAPI_KEY", "").strip() or \
        str(s.get("serpapi", {}).get("api_key", "")).strip()
    serp_hint = f"••••{serp_key[-4:]}" if serp_key else ""
    return {"serpapi_enabled": bool(serp_key),
            "serpapi_env_override": bool(os.environ.get("CLEARED_SERPAPI_KEY")),
            "serpapi_key_hint": serp_hint,
            "watch_dir": s["ingest"]["watch_dir"],
            "resolved_watch_dir": str(config.resolved_watch_dir(s)),
            "env_override": bool(config.watch_dir_env()),
            "db_path": str(config.db_path(s)),
            "seatsaero_enabled": bool(configured_key),
            "seatsaero_env_override": bool(os.environ.get("CLEARED_SEATSAERO_KEY")),
            "api_key_hint": key_hint,
            "seatsaero_key_hint": key_hint,
            "fresh_hours": int(s.get("display", {}).get("fresh_only_hours", 24)),
            "density": s.get("display", {}).get("row_density", "comfortable"),
            # Settings page: enabled award programs + valuation basis.
            "enabled_sources": list(s.get("seatsaero", {}).get("sources", [])),
            "valuation_default_cpp": float(
                s.get("valuation", {}).get("default_cpp", 1.5))}


@app.post("/api/settings")
async def update_settings(update: SettingsUpdate):
    """Validate and persist the local settings exposed by the Settings view."""
    watcher_restarted = False
    if update.watch_dir is not None:
        new_raw = update.watch_dir.strip()
        if not new_raw:
            raise HTTPException(400, "watch_dir cannot be empty")
        new_path = Path(new_raw).expanduser().resolve()
        try:
            config.ensure_watch_dir(new_path)
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        config.save_watch_dir(new_raw)
        if watcher:
            watcher.restart(new_path)
            watcher_restarted = True
    if update.api_key is not None:
        if os.environ.get("CLEARED_SEATSAERO_KEY"):
            raise HTTPException(409, "API key is controlled by CLEARED_SEATSAERO_KEY")
        config.save_setting("seatsaero", "api_key", update.api_key.strip())
        # This legacy settings path remains compatible with older frontends,
        # but it must rotate the process-wide client just like /awards/key.
        await stop_awards_scheduler()
        await close_awards()
        refreshed = config.load_settings()
        configure_awards(DB_PATH, refreshed)
        start_awards_scheduler(DB_PATH, refreshed)
    if update.fresh_hours is not None:
        if update.fresh_hours < 1 or update.fresh_hours > 720:
            raise HTTPException(400, "fresh_hours must be between 1 and 720")
        config.save_setting("display", "fresh_only_hours", update.fresh_hours)
    if update.density is not None:
        if update.density not in {"comfortable", "compact"}:
            raise HTTPException(400, "density must be comfortable or compact")
        config.save_setting("display", "row_density", update.density)
    return {**get_settings(), "watcher_restarted": watcher_restarted}


# ------------------------------------------------------------------------ v2

app.include_router(v2_router)
app.include_router(wallet_router)
app.include_router(awards_router)
app.include_router(serp_router)
app.include_router(routemaxx_router)
app.include_router(saved_router)
app.include_router(enrichment_router)


# --------------------------------------------------------------------- static

@app.get("/")
def index():
    return FileResponse(config.ROOT / "static" / "index.html")


app.mount("/static", StaticFiles(directory=config.ROOT / "static"), name="static")
