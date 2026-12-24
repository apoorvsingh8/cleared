"""Consolidated QA suite harness (FREEZE-03) — ONE server bootstrap, ONE
DB-copy pattern, ONE port convention, ONE gesture log, ONE report.

Replaces tests/e2e/conftest.py and tests/e2e_rmx2/conftest.py. Runs the REAL
app (uvicorn :8150) against an isolated COPY of the live database
(CLEARED_DB_PATH) with the real API keys, driving real Chromium via
Playwright — every UI case is a GESTURE (type then CLICK, never tab).

Isolation (FREEZE-03 §3a): the default `page` fixture is a FRESH browser
context per test. Two pages are deliberately shared — `mpage` (per-module
flow blocks) and `spage` (carries the one expensive live solve ACROSS the
rmx modules; that continuity is the quota design, not leakage). A module
that parks spage on another view must restore it itself (F7 does).
Order-independence is asserted by running the suite with
`--random-order-bucket=module` (in-module order is an explicit dependency of
flow blocks; cross-module order must never matter).

OPT-IN: this suite spends real API quota, so every test here is skipped
unless CLEARED_LIVE_QA=1 is set. Without it, collection is safe: no server, no
DB or settings copy, and no overwrite of QA-REPORT.md.

Files: the DB copy (with -wal/-shm), a copy of config/settings.toml, the watch
directory and the server logs live in one private temporary directory per
session. It is deleted at teardown, including after failures. The servers get
CLEARED_DB_PATH, CLEARED_SETTINGS_PATH and CLEARED_WATCH_DIR, so settings
changed through the UI land in the copy (SETTINGS_COPY), not the real config.

Re-run:  CLEARED_LIVE_QA=1 .venv/bin/python -m pytest tests/qa -q
Report:  QA-REPORT.md (matrix by layer + invariant map + gesture log).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
DB_SOURCE = ROOT / "data" / "cleared.db"
SETTINGS_SOURCE = ROOT / "config" / "settings.toml"
LIVE_QA = os.environ.get("CLEARED_LIVE_QA") == "1"

# Only names are computed at import; the server fixture creates the directory.
# Keying on the PID keeps paths equal if this module is imported twice.
RUN_DIR = Path(tempfile.gettempdir()).resolve() / f"cleared-qa-{os.getpid()}"
DB_COPY = RUN_DIR / "cleared-qa.db"
SETTINGS_COPY = RUN_DIR / "config" / "settings.toml"
WATCH_DIR = RUN_DIR / "watch"
SERVER_LOG = RUN_DIR / "qa-server.log"
RESULTS_DIR = Path(__file__).resolve().parent / "results"
PORT = 8150
ENV_PORT = 8151  # second instance for the env-override sub-case
BASE = f"http://127.0.0.1:{PORT}"

# Dates used by the whole suite (searches are live; keep them stable per run).
DATE_MAIN = (date.today() + timedelta(days=45)).isoformat()
DATE_SEED = (date.today() + timedelta(days=52)).isoformat()
DATE_RMX = (date.today() + timedelta(days=60)).isoformat()
ROUTE = ("SFO", "FRA")

# ---------------------------------------------------------------- results

RESULTS: dict[str, dict] = {}
CONSOLE_LOG: list[dict] = []
GESTURE_LOG: list[str] = []
CURRENT_TEST: list[str] = [""]


def log_gesture(text: str) -> None:
    GESTURE_LOG.append(f"[{CURRENT_TEST[0].split('::')[-1]}] {text}")


# ------------------------------------------------- provider degradation
#
# The award side's QuotaBackoff has always been skip-with-reason; the cash
# side gained the same treatment in v1.4 when the SerpApi MONTHLY pool ran
# dry mid-release (Free Plan 250/250 → every live fetch 429s until the
# month rolls). Checked once per session against the account endpoint,
# which costs no searches. When the check itself fails we do NOT skip —
# the test runs and speaks for itself.

_SERP_EXHAUSTED: list = []          # unset / [None] / [reason]


def serp_exhausted() -> str | None:
    """Skip reason when the SerpApi monthly pool is empty, else None."""
    if not _SERP_EXHAUSTED:
        reason = None
        try:
            import tomllib
            with open(ROOT / "config" / "settings.toml", "rb") as f:
                key = (tomllib.load(f).get("serpapi") or {}).get("api_key", "")
            key = os.environ.get("CLEARED_SERPAPI_KEY", "").strip() or key
            if key:
                with urllib.request.urlopen(
                        f"https://serpapi.com/account?api_key={key}",
                        timeout=15) as r:
                    account = json.load(r)
                if account.get("total_searches_left") == 0:
                    reason = (
                        "SerpApi monthly pool exhausted "
                        f"({account.get('this_month_usage')}/"
                        f"{account.get('searches_per_month')}) — "
                        "live cash fetches 429 until the month rolls")
        except Exception:
            reason = None
        _SERP_EXHAUSTED.append(reason)
    return _SERP_EXHAUSTED[0]


def skip_if_serp_exhausted(unexercised: str) -> None:
    """Degradation-aware skip, naming what the case could not exercise."""
    reason = serp_exhausted()
    if reason:
        pytest.skip(f"could not exercise {unexercised}: {reason}")


def seatsaero_backoff_armed() -> str | None:
    """v1.6 suite honesty: before attributing an empty award result to the
    provider ("thinned"), prove the backoff is NOT armed. A quota skip
    scored as a market condition corrupted skip labels in the v1.5-era
    runs — every thinning attribution must pass this gate first."""
    from datetime import datetime, timezone
    try:
        conn = sqlite3.connect(f"file:{DB_COPY}?mode=ro", uri=True)
    except sqlite3.OperationalError:
        return None
    try:
        row = conn.execute(
            "SELECT backoff_until, remaining FROM seatsaero_quota_state"
            " WHERE singleton=1").fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    if row and row[0]:
        try:
            until = datetime.fromisoformat(row[0])
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            if until > datetime.now(timezone.utc):
                return (f"seats.aero backoff armed until {row[0]}"
                        f" (remaining {row[1]})")
        except ValueError:
            pass
    return None


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when != "call" and not (rep.when == "setup" and rep.outcome != "passed"):
        return
    record = RESULTS.setdefault(item.nodeid, {})
    record["outcome"] = rep.outcome if rep.when == "call" else f"error({rep.outcome})"
    record["duration"] = round(getattr(rep, "duration", 0.0), 1)
    if rep.failed:
        record["longrepr"] = str(rep.longrepr)[-3000:]
    record["doc"] = (item.function.__doc__ or "").strip()


@pytest.fixture(autouse=True)
def _track_current_test(request):
    CURRENT_TEST[0] = request.node.nodeid
    yield


def pytest_collection_modifyitems(config, items):
    """QA_SHUFFLE_MODULES=<seed>: permute MODULE order while preserving each
    module's internal order. Flow blocks are explicit in-module sequences
    (the quota economics force shared live fixtures); the isolation rule this
    suite must prove is that CROSS-module order never matters (§3a — the F7
    starvation class). Intra-module shuffling would only prove flow blocks
    are flows."""
    if not LIVE_QA:
        # This hook sees the whole session's items; gate only this directory.
        qa_dir = Path(__file__).resolve().parent
        skip = pytest.mark.skip(
            reason="live QA spends real quota; set CLEARED_LIVE_QA=1 to run")
        for item in items:
            if qa_dir in Path(item.path).resolve().parents:
                item.add_marker(skip)
    seed = os.environ.get("QA_SHUFFLE_MODULES")
    if not seed:
        return
    import random
    groups: dict[str, list] = {}
    order: list[str] = []
    for item in items:
        key = item.nodeid.split("::", 1)[0]
        if key not in groups:
            groups[key] = []
            order.append(key)
    for item in items:
        groups[item.nodeid.split("::", 1)[0]].append(item)
    random.Random(seed).shuffle(order)
    items[:] = [item for key in order for item in groups[key]]
    print(f"\n[qa] module order shuffled (seed={seed}): "
          + " → ".join(k.rsplit('/', 1)[-1] for k in order))


def pytest_sessionfinish(session, exitstatus):
    if not LIVE_QA or not RESULTS:
        return  # never replace a real report with a skipped or empty run
    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / "results.json").write_text(json.dumps({
        "results": RESULTS, "console": CONSOLE_LOG, "gestures": GESTURE_LOG,
    }, indent=1))
    try:
        from tests.qa import report
        report.write_report(RESULTS, CONSOLE_LOG, GESTURE_LOG,
                            ROOT / "QA-REPORT.md")
    except Exception as exc:  # report generation must never mask results
        print(f"\n[qa] report generation failed: {exc}")


# ----------------------------------------------------------------- server

def _log_tail(log_path: Path | None) -> str:
    if log_path is None or not log_path.exists():
        return ""
    return "\n--- server log tail ---\n" + log_path.read_text(
        encoding="utf-8", errors="replace")[-3000:]


def _wait_health(base: str, timeout: float = 40.0,
                 proc: subprocess.Popen | None = None,
                 log_path: Path | None = None) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(
                f"server on {base} exited with code {proc.returncode}"
                + _log_tail(log_path))
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=3) as r:
                if r.status == 200:
                    return
        except Exception as exc:
            last = exc
        time.sleep(0.5)
    raise RuntimeError(f"server on {base} never became healthy: {last}"
                       + _log_tail(log_path))


def _spawn(port: int, extra_env: dict[str, str], log_path: Path) -> subprocess.Popen:
    if not LIVE_QA:
        raise RuntimeError("refusing to start a live QA server without "
                           "CLEARED_LIVE_QA=1")
    # A foreign server on this port would pass the health check and then be
    # driven by the tests against its own, non-isolated data.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError(f"port {port} is already in use")
    env = {
        **os.environ,
        "CLEARED_DB_PATH": str(DB_COPY),
        "CLEARED_SETTINGS_PATH": str(SETTINGS_COPY),
        "CLEARED_WATCH_DIR": str(WATCH_DIR),
        **extra_env,
    }
    with open(log_path, "w", encoding="utf-8") as log:
        return subprocess.Popen(
            [str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "app.main:app",
             "--port", str(port)],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def _app_mentions(name: str) -> bool:
    return any(name in p.read_text(encoding="utf-8", errors="replace")
               for p in (ROOT / "app").rglob("*.py"))


def _prepare_settings() -> None:
    """Copy the real settings into RUN_DIR and redirect the watch directory."""
    import tomllib
    if not _app_mentions("CLEARED_SETTINGS_PATH"):
        raise RuntimeError("app/ does not support CLEARED_SETTINGS_PATH; "
                           "refusing to run QA against the real config")
    WATCH_DIR.mkdir()
    SETTINGS_COPY.parent.mkdir()
    redirected = 0
    if SETTINGS_SOURCE.exists():
        text, redirected = re.subn(
            r"(?m)^([ \t]*watch_(?:dir|folder|path)[ \t]*=[ \t]*)[^\n]*$",
            lambda m: m.group(1) + json.dumps(str(WATCH_DIR)),
            SETTINGS_SOURCE.read_text(encoding="utf-8"))
        tomllib.loads(text)  # fail here, not inside the server
        SETTINGS_COPY.write_text(text, encoding="utf-8")
        SETTINGS_COPY.chmod(0o600)
    if not redirected and not _app_mentions("CLEARED_WATCH_DIR"):
        raise RuntimeError(
            "cannot isolate the watch directory: app/ does not read "
            "CLEARED_WATCH_DIR and settings.toml has no watch_dir key")


def _prepare_db() -> None:
    """Consistent DB copy with today's unattended jobs marked as done."""
    src = sqlite3.connect(f"file:{DB_SOURCE}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(DB_COPY)
        try:
            src.backup(dst)
            # Daily unattended jobs marked already-run TODAY so the boot
            # scheduler never fires a live sweep against real quota.
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
            for job in ("award_daily", "watch_reprice"):
                dst.execute(
                    "INSERT INTO award_job_runs(job_name, started_at,"
                    " finished_at, state, detail)"
                    " VALUES (?,?,?, 'succeeded', 'qa boot guard')",
                    (job, stamp, stamp))
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()


@pytest.fixture(scope="session")
def server():
    """Isolated DB/settings/watch copies + uvicorn on :8150 with real keys."""
    if not LIVE_QA:
        pytest.skip("live QA spends real quota; set CLEARED_LIVE_QA=1 to run")
    # Must not already exist: never adopt or delete a directory we didn't make.
    RUN_DIR.mkdir(mode=0o700)
    proc = None
    try:
        _prepare_settings()
        _prepare_db()
        proc = _spawn(PORT, {}, SERVER_LOG)
        _wait_health(BASE, proc=proc, log_path=SERVER_LOG)
        yield BASE
    finally:
        try:
            if proc is not None:
                _stop(proc)
        finally:
            # Removes the DB with its -wal/-shm, the settings copy and logs.
            shutil.rmtree(RUN_DIR)


@pytest.fixture(scope="session")
def env_server(server):
    """Second instance with CLEARED_SERPAPI_KEY set (env-override case)."""
    key = read_serpapi_key()
    if not key:
        pytest.skip("no serpapi key in settings.toml")
    log = RUN_DIR / "qa-server-env.log"
    proc = _spawn(ENV_PORT, {"CLEARED_SERPAPI_KEY": key}, log)
    try:
        _wait_health(f"http://127.0.0.1:{ENV_PORT}", proc=proc, log_path=log)
        yield f"http://127.0.0.1:{ENV_PORT}"
    finally:
        _stop(proc)


def read_serpapi_key() -> str:
    """Key from the file the QA server uses, else the real one (read-only)."""
    import tomllib
    path = SETTINGS_COPY if SETTINGS_COPY.exists() else SETTINGS_SOURCE
    if not path.exists():
        return ""
    with open(path, "rb") as f:
        return tomllib.load(f).get("serpapi", {}).get("api_key", "")


# ---------------------------------------------------------------- browser

@pytest.fixture(scope="session")
def playwright_browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=[
            "--disable-background-networking",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
        ])
        yield browser
        browser.close()


def _attach_console(page):
    def on_console(msg):
        if msg.type == "error":
            CONSOLE_LOG.append({"test": CURRENT_TEST[0], "kind": "console",
                                "text": msg.text[:500], "url": page.url})
    def on_pageerror(err):
        CONSOLE_LOG.append({"test": CURRENT_TEST[0], "kind": "pageerror",
                            "text": str(err)[:500], "url": page.url})
    page.on("console", on_console)
    page.on("pageerror", on_pageerror)


def _new_page(browser, **ctx_kwargs):
    context = browser.new_context(
        viewport={"width": 1440, "height": 940}, **ctx_kwargs)
    pg = context.new_page()
    _attach_console(pg)
    pg.goto(BASE)
    pg.wait_for_selector(".nav-item", timeout=15000)
    return context, pg


@pytest.fixture()
def page(server, playwright_browser):
    """Fresh context per test — the isolation default (FREEZE-03 §3a)."""
    context, pg = _new_page(playwright_browser)
    yield pg
    context.close()


def _restore_known_state(pg):
    """Shared pages hand later modules a known state: drawers closed, Today."""
    try:
        pg.keyboard.press("Escape")
        pg.click(".nav-item:has(.nav-label:text-is('Today'))", timeout=3000)
        pg.wait_for_timeout(200)
    except Exception:
        pass


@pytest.fixture(scope="module")
def mpage(server, playwright_browser):
    """Module-shared page for sequential flow blocks; restores state after."""
    context, pg = _new_page(playwright_browser)
    yield pg
    context.close()


@pytest.fixture(scope="session")
def spage(server, playwright_browser):
    """Session page that carries the one expensive live solve."""
    context, pg = _new_page(playwright_browser)
    yield pg
    context.close()


# NOTE on shared-page state: spage deliberately carries the solved RouteMaxx
# view ACROSS the rmx modules (the one expensive live solve); a blanket
# navigate-away-after-every-module fixture destroys that continuity and
# times out every case that reads the solved rows (learned the hard way in
# this suite's first run). Modules that park spage elsewhere must restore it
# themselves — F7 does exactly that after its Trips excursion.


# ---------------------------------------------------------------- shared state

@pytest.fixture(scope="session")
def shared():
    """Cross-module handoff (watch ids, trip ids, solve payloads)."""
    return {}


# ------------------------------------------------------------------ data

@pytest.fixture(scope="session")
def db(server):
    def _connect():
        conn = sqlite3.connect(DB_COPY, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn
    return _connect


def api(path: str, payload=None, method: str | None = None, base: str = BASE):
    body = None
    headers = {}
    if payload is not None:
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        base + path, data=body, headers=headers,
        method=method or ("POST" if payload is not None else "GET"))
    with urllib.request.urlopen(req, timeout=240) as r:
        text = r.read().decode()
    return json.loads(text) if text else None


@pytest.fixture(scope="session")
def seeds(server, db):
    """Deterministic data the dashboard/search cases rely on, created up
    front through real endpoints where one exists and direct inserts where
    the only writer is the ingest pipeline."""
    out = {}
    near = (date.today() + timedelta(days=9)).isoformat()
    later = (date.today() + timedelta(days=11)).isoformat()

    trip = api("/api/trips", {"name": "E2E Upcoming", "start_date": near,
                              "end_date": later, "party_size": 1})
    booking = api("/api/bookings", {"trip_id": trip["id"],
                                    "confirmation": "E2ETST", "total_paid": 940.0})
    seg_lh = api("/api/segments", {
        "booking_id": booking["id"], "departure_date": near,
        "flight_number": "LH455", "operating_carrier": "LH",
        "origin": "SFO", "destination": "FRA", "cabin": "business"})
    seg_ua = api("/api/segments", {
        "booking_id": booking["id"], "departure_date": later,
        "flight_number": "UA58", "operating_carrier": "UA",
        "origin": "FRA", "destination": "SFO", "cabin": "business"})
    out["trip_id"] = trip["id"]
    out["segment_ids"] = [seg_lh["id"], seg_ua["id"]]

    watch = api("/api/watches", {
        "origin": "SFO", "destination": "FRA", "departure_date": DATE_MAIN,
        "cabin": "business", "label": "E2E seeded watch",
        "award_alert_below": 90000,
        "original_query": {"mode": "award", "origin": "SFO",
                           "destination": "FRA", "date": DATE_MAIN,
                           "cabin": "business", "filters": {}},
        "detail": {
            "kind": "flight", "origin": "SFO", "destination": "FRA",
            "date": DATE_MAIN, "cabin": "business",
            "flight_numbers": ["UA58"], "airlines": ["United"],
            "aircraft": "777-300ER", "stops": 0, "often_delayed": False,
            "cash": {"price_usd": 2900.0, "price_level": "typical"},
            "award": {"source": "aeroplan", "mileage_cost": 70000,
                      "total_taxes": 111.0, "taxes_known": True,
                      "remaining_seats": 2, "cpp": 3.98},
            "upgrade": {"pz": None, "pn": None},
        },
        "tracked_axes": ["award", "cash"],
        "initial_snapshot": {
            "award": {"value": 88000, "detail": {"source": "aeroplan",
                                                 "taxes": 111.0,
                                                 "taxes_known": True,
                                                 "cpp": 3.1}},
            "cash": {"value": 3100.0, "detail": {"price_level": "high"}},
        }})
    out["seed_watch_id"] = watch["id"]

    conn = db()
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    earlier = time.strftime("%Y-%m-%dT%H:%M:%S+00:00",
                            time.gmtime(time.time() - 86400))
    for at, award_v, cash_v in ((earlier, 84000, 3050.0), (now, 70000, 2900.0)):
        conn.execute(
            "INSERT INTO watch_checks (watch_id, axis, checked_at, value, detail)"
            " VALUES (?,?,?,?,?)",
            (watch["id"], "award", at, award_v,
             json.dumps({"source": "aeroplan", "taxes": 111.0,
                         "taxes_known": True, "cpp": 3.98})))
        conn.execute(
            "INSERT INTO watch_checks (watch_id, axis, checked_at, value, detail)"
            " VALUES (?,?,?,?,?)",
            (watch["id"], "cash", at, cash_v,
             json.dumps({"price_level": "typical"})))
    conn.execute("UPDATE watches SET last_checked=? WHERE id=?", (now, watch["id"]))
    conn.execute(
        "INSERT INTO watch_alerts (watch_id, kind, threshold, value, fired_at)"
        " VALUES (?,?,?,?,?)", (watch["id"], "award_below", 90000, 70000, now))
    conn.execute(
        "INSERT INTO deal_observations (origin, destination, destination_city,"
        " price_usd, average_price_usd, discount_pct, airline, start_date,"
        " end_date, stops, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("SFO", "LIS", "Lisbon", 488.0, 890.0, 45, "TP", near, later, 0, now))
    conn.commit()
    conn.close()

    asset = api("/api/wallet/assets", {
        "program_code": "united", "program": "united", "kind": "pluspoints",
        "label": "E2E PlusPoints", "amount": 40,
        "unit": "pluspoints", "reason": "manual",
        "expires_on": (date.today() + timedelta(days=14)).isoformat()})
    out["asset_id"] = (asset or {}).get("id")
    return out


def ensure_planning_trip(seeds) -> int:
    """Make the 'E2E Search Trip' planning trip exist with ≥2 options via
    real endpoints — modules that read it must not depend on the search /
    watching modules having run first (cross-module order independence)."""
    from datetime import date as _date, timedelta as _td
    d2_date = (_date.today() + _td(days=45)).isoformat()
    trips = api("/api/trips")["trips"]
    trip = next((t for t in trips if t["name"] == "E2E Search Trip"), None)
    if trip is None:
        saved = api("/api/trips/options", {
            "trip_name": "E2E Search Trip", "direction": "outbound",
            "detail": {"kind": "flight", "origin": "SFO", "destination": "FRA",
                       "date": d2_date, "cabin": "business",
                       "flight_numbers": ["LH455"],
                       "award": {"source": "aeroplan", "mileage_cost": 70000,
                                 "total_taxes": 111.0, "taxes_known": True,
                                 "remaining_seats": 2},
                       "cash": {"price_usd": 2900.0}},
            "original_query": {"mode": "both", "origin": "SFO",
                               "destination": "FRA", "date": d2_date,
                               "cabin": "business", "filters": {}}})
        trip = next((t for t in api("/api/trips")["trips"]
                     if t["id"] == saved["trip"]["id"]), saved["trip"])
    if len(trip.get("options") or []) < 2 and (trip.get("status") or "") == "unconfirmed":
        api(f"/api/watches/{seeds['seed_watch_id']}/promote",
            {"trip_id": trip["id"]})
    return trip["id"]


def seed_award_row(conn, *, source, miles, taxes, taxes_known=1, origin="SFO",
                   destination="FRA", dep_date=None, cabin="J", seats=4,
                   flight_numbers=None):
    """Direct insert into latest_awards — the ingest pipeline is its only
    real writer. Fake sources survive live refreshes (refresh_search only
    replaces rows for the real sources it searched)."""
    dep_date = dep_date or DATE_SEED
    snapshot_id = conn.execute(
        "INSERT INTO snapshots (ingested_at, source, classes_present, file_count)"
        " VALUES (datetime('now'), 'seatsaero_api', 'J', 1)").lastrowid
    conn.execute(
        "INSERT OR REPLACE INTO latest_awards (source, origin, destination,"
        " departure_date, cabin, mileage_cost, total_taxes, taxes_known,"
        " remaining_seats, direct, raw_available, snapshot_id, seatsaero_id,"
        " flight_numbers) VALUES (?,?,?,?,?,?,?,?,?,1,1,?,?,?)",
        (source, origin, destination, dep_date, cabin, miles, taxes,
         taxes_known, seats, snapshot_id, f"qa-{source}-{miles}",
         json.dumps(flight_numbers) if flight_numbers else None))
    conn.commit()


# ----------------------------------------------------------- page helpers

def goto_view(page, label: str):
    """Navigate by clicking the rail item (the user's gesture)."""
    page.click(f".nav-item:has(.nav-label:text-is('{label}'))")
    page.wait_for_timeout(150)


def wait_h1(page, text: str, timeout=15000):
    page.wait_for_selector(f".view h1:text-is('{text}')", timeout=timeout)


def goto_rmx(page):
    page.click(".nav-item:has(.nav-label:text-is('RouteMaxx'))")
    page.wait_for_selector(".r2-qrow", timeout=15000)


def pick_airport(page, field_index: int, typed: str, suggestion_iata: str,
                 scope: str = ".r2-qrow--sr"):
    """THE mandated gesture on Search: type into an airport field, then
    CLICK the dropdown suggestion. Never tab-resolve."""
    inputs = page.locator(f"{scope} .ac-wrap .input--route")
    box = inputs.nth(field_index)
    box.click()
    box.fill("")
    box.press_sequentially(typed, delay=40)
    drop = page.locator(f"{scope} .ac-wrap").nth(field_index).locator(".ac-drop")
    drop.wait_for(state="visible", timeout=8000)
    item = drop.locator(f".ac-item:has(.ac-iata:text-is('{suggestion_iata}'))").first
    item.wait_for(state="visible", timeout=8000)
    item.click()
    log_gesture(f"typed {typed!r} → CLICKED suggestion {suggestion_iata} (no tab)")
    return box


def pick_airport_rmx(page, field_index: int, typed: str, suggestion_iata: str):
    """The same mandated gesture on the RouteMaxx endpoint fields."""
    wraps = page.locator(".r2-fld .ac-wrap")
    box = wraps.nth(field_index).locator("input")
    box.click()
    box.fill("")
    box.press_sequentially(typed, delay=40)
    drop = wraps.nth(field_index).locator(".ac-drop")
    drop.wait_for(state="visible", timeout=8000)
    item = drop.locator(f".ac-item:has(.ac-iata:text-is('{suggestion_iata}'))").first
    item.wait_for(state="visible", timeout=8000)
    item.click()
    log_gesture(f"typed {typed!r} → CLICKED suggestion {suggestion_iata} (no tab)")
    return box


MONTH_NAMES = ["January", "February", "March", "April", "May", "June",
               "July", "August", "September", "October", "November", "December"]


def pick_date(page, iso: str, scope: str = ".r2-qrow--sr"):
    """Open the shared r2 date picker, navigate to the month, CLICK the day."""
    from datetime import date as _date
    target = _date.fromisoformat(iso)
    page.locator(f"{scope} .r2-dpbtn").click()
    dp = page.locator(".r2-dp.open")
    dp.wait_for(state="visible", timeout=8000)
    want = target.year * 12 + target.month - 1
    for _ in range(36):
        name, year = dp.locator(".mo").inner_text().rsplit(" ", 1)
        cur = int(year) * 12 + MONTH_NAMES.index(name)
        if cur == want:
            break
        dp.locator("button[aria-label='next month']" if want > cur
                   else "button[aria-label='previous month']").click()
        page.wait_for_timeout(60)
    dp.locator(f".d:not(.mute):text-is('{target.day}')").first.click()
    page.wait_for_timeout(150)
    log_gesture(f"date picker → navigated to {want // 12}-{want % 12 + 1:02d}, "
                f"CLICKED day {target.day} ({iso})")


def hub_chips(page, cat: str):
    """[(iata, selected)] for one category panel ('dep'|'arr')."""
    chips = page.locator(f".r2-hcat.{cat} .r2-hub:not(.add)")
    out = []
    for i in range(chips.count()):
        c = chips.nth(i)
        out.append((c.inner_text().split("\n")[0][:3],
                    "off" not in (c.get_attribute("class") or "")))
    return out


def set_hub_selection(page, cat: str, wanted: set[str]):
    """Click chips (the user's gesture) until exactly `wanted` is selected."""
    for _ in range(20):
        changed = False
        for iata, selected in hub_chips(page, cat):
            should = iata in wanted
            if selected != should:
                page.locator(
                    f".r2-hcat.{cat} .r2-hub:not(.add)",
                    has_text=iata).first.click()
                page.wait_for_timeout(120)
                changed = True
                break
        if not changed:
            return
    raise AssertionError(f"could not settle {cat} selection to {wanted}")


def close_drawer(page):
    if page.locator(".drawer").count():
        page.keyboard.press("Escape")
        page.wait_for_selector(".drawer", state="detached", timeout=3000)


# ------------------------------------------------------------- contrast
# Both helpers resolve GRADIENT surfaces (linear-gradient buttons) by taking
# the WORST-case ratio across the gradient's stops — a backgroundColor-only
# reader scores an amber gradient button as ~1.05:1 (FQ-12).

_CONTRAST_CORE = """
  function parse(c) {
    const m = String(c).match(/rgba?\\(([^)]+)\\)/);
    if (!m) return null;
    const p = m[1].split(',').map(parseFloat);
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  }
  function gradientStops(node) {
    const img = getComputedStyle(node).backgroundImage || '';
    if (!img.includes('gradient')) return null;
    const stops = [...img.matchAll(/rgba?\\([^)]+\\)/g)].map((m) => parse(m[0]))
      .filter(Boolean).filter((c) => c.a > 0.01);
    return stops.length ? stops : null;
  }
  function blend(top, bot) {
    const a = top.a;
    return {r: top.r*a + bot.r*(1-a), g: top.g*a + bot.g*(1-a),
            b: top.b*a + bot.b*(1-a), a: 1};
  }
  function lum(c) {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055, 2.4); };
    return 0.2126*f(c.r) + 0.7152*f(c.g) + 0.0722*f(c.b);
  }
  function ratioOf(fg, bg) {
    const L1 = lum(fg), L2 = lum(bg);
    return (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
  }
  function backgroundsOf(el) {
    let node = el, acc = null;
    while (node && node !== document.documentElement) {
      const g = gradientStops(node);
      if (g) return g.map((s) => (acc ? blend(acc, s) : s));
      const c = parse(getComputedStyle(node).backgroundColor);
      if (c && c.a > 0.01) {
        if (c.a >= 1) return [acc ? blend(acc, c) : c];
        acc = acc ? blend(acc, c) : c;
      }
      node = node.parentElement;
    }
    const base = {r: 11, g: 14, b: 20, a: 1};
    return [acc ? blend(acc, base) : base];
  }
"""

# Object form: {ratio, color, bg, size, weight} — worst stop wins.
CONTRAST_JS = ("(el) => {" + _CONTRAST_CORE + """
  const cs = getComputedStyle(el);
  const fg = parse(cs.color);
  const bgs = backgroundsOf(el);
  let worst = null, worstBg = null;
  for (const bg of bgs) {
    const eff = fg.a < 1 ? blend(fg, bg) : fg;
    const r = ratioOf(eff, bg);
    if (worst === null || r < worst) { worst = r; worstBg = bg; }
  }
  return {ratio: worst, color: cs.color,
          bg: `rgb(${Math.round(worstBg.r)},${Math.round(worstBg.g)},${Math.round(worstBg.b)})`,
          size: cs.fontSize, weight: cs.fontWeight};
}""")

# Number form (legacy rmx2 consumers): worst-stop ratio, rounded.
CONTRAST_RATIO_JS = ("(el) => {" + _CONTRAST_CORE + """
  const cs = getComputedStyle(el);
  const fg = parse(cs.color);
  let worst = null;
  for (const bg of backgroundsOf(el)) {
    const eff = fg.a < 1 ? blend(fg, bg) : fg;
    const r = ratioOf(eff, bg);
    if (worst === null || r < worst) worst = r;
  }
  return Math.round(worst * 100) / 100;
}""")


# ------------------------------------------------------- the shared solve

SOLVE: dict = {}


def probe_solve_date(db) -> dict:
    """Live award space is date-patchy: probe ranges through the app's own
    award search, then pick a date where both hub directions have space."""
    start = (date.today() + timedelta(days=21)).isoformat()
    end = (date.today() + timedelta(days=70)).isoformat()
    for origin, dest in (("SFO", "EUR"), ("USA", "FRA")):
        try:
            api("/api/awards/search", {
                "origin": origin, "destination": dest,
                "start_date": start, "end_date": end,
                "cabins": "business,economy"})
        except Exception:
            pass
    conn = db()
    into_hubs = conn.execute(
        "SELECT departure_date, COUNT(*) n FROM latest_awards"
        " WHERE origin='SFO' AND destination IN ('LHR','AMS','CDG','FRA','MUC','ZRH')"
        " AND departure_date BETWEEN ? AND ? AND raw_available=1"
        " AND mileage_cost IS NOT NULL AND cabin IN ('J','F')"
        " GROUP BY departure_date", (start, end)).fetchall()
    ex_hubs = {r["departure_date"]: r["n"] for r in conn.execute(
        "SELECT departure_date, COUNT(*) n FROM latest_awards"
        " WHERE destination='FRA' AND origin IN ('LAX','ORD','DEN','SEA','JFK','EWR','IAD','BOS')"
        " AND departure_date BETWEEN ? AND ? AND raw_available=1"
        " AND mileage_cost IS NOT NULL GROUP BY departure_date", (start, end))}
    arr_hub_rows = conn.execute(
        "SELECT destination, departure_date FROM latest_awards"
        " WHERE origin='SFO' AND destination IN ('LHR','AMS','CDG','MUC','ZRH')"
        " AND departure_date BETWEEN ? AND ? AND raw_available=1"
        " AND mileage_cost IS NOT NULL AND cabin IN ('J','F')", (start, end)).fetchall()
    conn.close()
    best = None
    for row in into_hubs:
        d = row["departure_date"]
        score = row["n"] + 2 * ex_hubs.get(d, 0)
        if best is None or score > best[1]:
            best = (d, score)
    chosen = best[0] if best else (date.today() + timedelta(days=45)).isoformat()
    arr_hubs_with_space = sorted({r["destination"] for r in arr_hub_rows
                                  if r["departure_date"] == chosen})
    return {"date": chosen, "arr_hubs_with_space": arr_hubs_with_space}


@pytest.fixture(scope="session")
def solve(spage, db):
    """ONE full live solve, driven end-to-end as gestures on the session
    page; reused by every RouteMaxx block."""
    if SOLVE:
        return SOLVE
    probe = probe_solve_date(db)
    page = spage
    goto_rmx(page)
    pick_airport_rmx(page, 0, "San Francisco", "SFO")
    page.wait_for_selector(".r2-hcat.dep .r2-hub", timeout=15000)
    pick_airport_rmx(page, 1, "FRA", "FRA")
    page.wait_for_selector(".r2-hcat.arr .r2-hub", timeout=15000)

    target = probe["date"]
    page.evaluate(
        "(iso) => { state.rmx2.date = iso; setView('routemaxx'); }", target)
    page.wait_for_selector(".r2-qrow", timeout=10000)

    lh = page.locator(".r2-role").first
    for cabin in ("Business", "First"):
        box = lh.locator(".r2-opt.cb", has_text=cabin).first
        if "on" not in (box.get_attribute("class") or ""):
            box.click()
    for cabin in ("Economy", "Premium"):
        box = lh.locator(".r2-opt.cb", has_text=cabin).first
        if "on" in (box.get_attribute("class") or ""):
            box.click()
    log_gesture("long-haul cabins set to Business+First by clicking checkboxes")

    arr_pick = (probe["arr_hubs_with_space"] or ["LHR", "AMS"])[:2]
    if len(arr_pick) < 2:
        arr_pick = list(dict.fromkeys(arr_pick + ["LHR", "AMS"]))[:2]
    dep_all = [c for c, _ in hub_chips(page, "dep")]
    dep_pick = [h for h in ("LAX", "DEN", "ORD", "SEA") if h in dep_all][:2] \
        or dep_all[:2]
    set_hub_selection(page, "dep", set(dep_pick))
    set_hub_selection(page, "arr", set(arr_pick))
    log_gesture(f"hubs trimmed by clicking chips → dep {dep_pick} · arr {arr_pick}")

    page.locator(".r2-gobtn").click()
    page.wait_for_selector(".r2-rowc, .r2-zone .empty, .r2-zone .notice",
                           timeout=240000)
    result = page.evaluate("() => state.rmx2.result")
    query = page.evaluate("() => state.rmx2.lastQuery")
    SOLVE.update({"result": result, "query": query, "date": target,
                  "dep_pick": dep_pick, "arr_pick": arr_pick, "page": page})
    return SOLVE


def resolve_api(path, payload):
    return api(path, payload)
