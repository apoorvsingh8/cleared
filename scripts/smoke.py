#!/usr/bin/env python3
"""Offline browser smoke test for a clean, isolated copy of the app.

Usage: python scripts/smoke.py [--screenshots DIR]

Requires the app's dependencies plus Playwright with Chromium installed.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import signal
import site
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
PUBLIC_DIRS = ("app", "static", "config")
VIEWS = ("Today", "Search", "RouteMaxx", "Watching", "Trips", "Wallet", "Settings")
EXTRA_TABS = ("Upgrades", "Discover")

STARTUP_TIMEOUT = 45.0
SETTLE_TIMEOUT = 20.0
QUIET_PERIOD = 0.4
UI_TIMEOUT_MS = 10_000

IGNORED = (
    ".*", "__pycache__", "*.pyc", "*.pyo", "node_modules",
    "settings.toml", "settings.local.toml", "secrets.toml", "secrets.json",
    "credentials.json", "*.pem", "*.key", "*.log",
    "*.db", "*.db-*", "*.sqlite", "*.sqlite-*", "*.sqlite3", "*.sqlite3-*",
    "*.duckdb", "*.duckdb.*",
)

# An allowlist also keeps unrelated credentials out of the server process.
ENV_ALLOWLIST = {
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "VIRTUAL_ENV",
    "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH",
}

# Numeric db-stats fields with these name parts are metadata, not row counts.
METADATA_PARTS = {
    "bytes", "byte", "size", "kb", "mb", "gb", "limit", "max", "min",
    "version", "schema", "quota", "retention", "days", "hours", "minutes",
    "seconds", "ms", "ttl", "page", "pages", "free", "capacity", "threshold",
    "elapsed", "timestamp", "ts", "year", "percent", "pct",
}


class SmokeFailure(Exception):
    """An expectation of the smoke test was not met."""


def check(condition, message: str) -> None:
    # Explicit rather than assert, so python -O cannot disable the test.
    if not condition:
        raise SmokeFailure(message)


def redact(text: str, work: Path | None = None) -> str:
    replacements = [(str(ROOT), "<repo>"), (str(Path.home()), "<home>")]
    if work is not None:
        replacements += [(str(work.resolve()), "<tmp>"), (str(work), "<tmp>")]
    for value, label in sorted(replacements, key=lambda r: len(r[0]), reverse=True):
        if len(value) > 1:
            text = text.replace(value, label)
    return text


# ------------------------------------------------------------- isolated copy

def ignore_private(directory: str, names: list[str]) -> set[str]:
    skipped = set()
    for name in names:
        matches = any(fnmatch.fnmatch(name.lower(), pat) for pat in IGNORED)
        # A symlink could pull real data from outside the public tree.
        if matches or (Path(directory) / name).is_symlink():
            skipped.add(name)
    return skipped


def copy_public_tree(project: Path) -> None:
    project.mkdir()
    for name in PUBLIC_DIRS:
        source = ROOT / name
        check(source.is_dir() and not source.is_symlink(),
              f"Required directory is missing or is a symlink: {name}/")
        shutil.copytree(source, project / name, ignore=ignore_private)
    check((project / "app" / "main.py").is_file(), "app/main.py was not copied")
    leaked = [
        path.relative_to(project).as_posix()
        for path in project.rglob("*")
        if path.is_symlink()
        or any(fnmatch.fnmatch(path.name.lower(), pat) for pat in IGNORED)
    ]
    check(not leaked, f"Private or cached files reached the copy: {leaked}")


def server_env(work: Path, project: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in ENV_ALLOWLIST}
    home, watch, data = work / "home", work / "watch", work / "data"
    for directory in (home, watch, data):
        directory.mkdir()
    database = data / "smoke.db"

    # Cover whichever database override the app source actually reads.
    names = {"CLEARED_DB", "CLEARED_DB_PATH"}
    for source in (project / "app").rglob("*.py"):
        names.update(re.findall(
            r"\bCLEARED_(?:[A-Z0-9]+_)*(?:DB|DATABASE)(?:_(?:PATH|FILE|URL))?\b",
            source.read_text(encoding="utf-8", errors="replace"),
        ))
    for name in names:
        env[name] = (
            f"sqlite:///{database.as_posix()}" if name.endswith("_URL")
            else str(database)
        )

    dead_proxy = "http://127.0.0.1:9"
    env.update({
        "CLEARED_WATCH_DIR": str(watch),
        "HOME": str(home),
        "USERPROFILE": str(home),
        # HOME is redirected, so keep user-installed dependencies importable.
        "PYTHONUSERBASE": site.getuserbase(),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        # Proxy-aware HTTP clients in the server fail fast instead of going out.
        "HTTP_PROXY": dead_proxy, "http_proxy": dead_proxy,
        "HTTPS_PROXY": dead_proxy, "https_proxy": dead_proxy,
        "ALL_PROXY": dead_proxy, "all_proxy": dead_proxy,
        "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
    })
    return env


# -------------------------------------------------------------------- server

def http_get(url: str, timeout: float = 5.0) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


class Server:
    """Runs uvicorn and guarantees that it is stopped on exit."""

    def __init__(self, project: Path, env: dict[str, str], log_path: Path):
        self.project, self.env, self.log_path = project, env, log_path
        self.process: subprocess.Popen | None = None
        self.origin = ""

    def __enter__(self) -> "Server":
        try:
            # Another process can take the port before uvicorn binds it: retry.
            for _ in range(3):
                if self._start():
                    return self
                if "address already in use" not in self.log().lower():
                    break
            raise SmokeFailure("Server exited during startup")
        except BaseException:
            stop(self.process)
            raise

    def __exit__(self, *_exc) -> None:
        stop(self.process)

    def _start(self) -> bool:
        port = free_port()
        self.origin = f"http://127.0.0.1:{port}"
        with self.log_path.open("wb") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app",
                 "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
                cwd=self.project, env=self.env,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                return False
            try:
                http_get(f"{self.origin}/api/db-stats", timeout=2)
            except OSError:
                time.sleep(0.1)
                continue
            # The process must survive too, or something else owns the port.
            time.sleep(0.1)
            return self.process.poll() is None
        raise SmokeFailure(f"Server was not ready within {STARTUP_TIMEOUT:.0f}s")

    def log(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""


# ----------------------------------------------------------------- API checks

def row_counts(value, path: str = ""):
    """Yield (path, number) for numeric fields that look like data counts."""
    if isinstance(value, dict):
        for key, child in value.items():
            parts = set(re.split(r"[^a-z0-9]+", str(key).lower()))
            if parts & METADATA_PARTS or (not path and key == "storage"):
                continue
            yield from row_counts(child, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from row_counts(child, f"{path}[{index}]")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield path, value


def check_api(origin: str) -> None:
    status, body = http_get(f"{origin}/api/db-stats")
    check(status == 200, f"/api/db-stats returned HTTP {status}")
    try:
        stats = json.loads(body)
    except ValueError as error:
        raise SmokeFailure("/api/db-stats did not return JSON") from error
    check(isinstance(stats, dict), "/api/db-stats is not a JSON object")
    check("storage" in stats, "/api/db-stats has no 'storage' field")
    check(stats["storage"] not in (None, "", {}, []),
          "/api/db-stats 'storage' field is empty")

    counts = list(row_counts(stats))
    populated = {path: number for path, number in counts if number != 0}
    check(not populated, f"Fresh database is not empty: {populated}")
    print(f"ok: db-stats has storage; {len(counts)} count field(s) are zero")

    status, _ = http_get(f"{origin}/api/__smoke_missing__")
    check(status < 500, f"Unknown API path returned HTTP {status}")
    print("ok: unknown API path does not cause a server error")


# ------------------------------------------------------------- browser checks

class Monitor:
    """Blocks external traffic and records browser-side failures."""

    def __init__(self, context, page, origin: str):
        self.page, self.origin = page, origin
        self.errors: list[str] = []
        self.blocked: set[str] = set()
        self.pending: set = set()
        self.last_activity = time.monotonic()

        context.route("**/*", self._route)
        if hasattr(context, "route_web_socket"):
            context.route_web_socket(
                lambda url: not self._is_local(url), self._block_socket)
        page.on("pageerror", lambda e: self.errors.append(f"page error: {e}"))
        page.on("crash", lambda *_: self.errors.append("page crashed"))
        page.on("request", self._started)
        page.on("response", self._response)
        page.on("requestfinished", self._ended)
        page.on("requestfailed", self._failed)

    def _is_local(self, url: str) -> bool:
        parsed = urlsplit(url)
        if parsed.scheme in {"data", "blob", "about"}:
            return True
        return (parsed.scheme in {"http", "ws"}
                and parsed.netloc == urlsplit(self.origin).netloc)

    def _route(self, route) -> None:
        url = route.request.url
        if self._is_local(url):
            route.continue_()
        else:
            self.blocked.add(urlsplit(url).hostname or "unknown")
            route.abort("blockedbyclient")

    def _block_socket(self, socket_route) -> None:
        self.blocked.add(urlsplit(socket_route.url).hostname or "unknown")
        socket_route.close()

    def _started(self, request) -> None:
        # An event stream stays open by design and would never settle.
        if request.resource_type != "eventsource":
            self.pending.add(request)
            self.last_activity = time.monotonic()

    def _ended(self, request) -> None:
        self.pending.discard(request)
        self.last_activity = time.monotonic()

    def _response(self, response) -> None:
        if self._is_local(response.url) and response.status >= 500:
            self.errors.append(
                f"HTTP {response.status}: {urlsplit(response.url).path}")

    def _failed(self, request) -> None:
        self._ended(request)
        reason = request.failure or "unknown"
        # Leaving a view may legitimately cancel its requests.
        if self._is_local(request.url) and "ERR_ABORTED" not in reason:
            self.errors.append(
                f"request failed: {urlsplit(request.url).path} ({reason})")

    def settle(self, where: str) -> None:
        # "networkidle" fires once per navigation, so it can't cover SPA clicks.
        start = time.monotonic()
        self.last_activity = start
        while self.pending or time.monotonic() - self.last_activity < QUIET_PERIOD:
            if time.monotonic() - start > SETTLE_TIMEOUT:
                paths = sorted({urlsplit(r.url).path for r in self.pending})
                raise SmokeFailure(f"{where}: requests did not settle: {paths}")
            self.page.wait_for_timeout(50)  # Also dispatches Playwright events.
        self.verify(where)

    def verify(self, where: str) -> None:
        check(not self.errors, f"{where}: " + "; ".join(self.errors))


def check_no_personal_paths(page, work: Path, where: str, strict=False) -> None:
    text = page.evaluate(
        """() => [document.body.innerText,
            ...Array.from(document.querySelectorAll('input, textarea'),
                          node => node.value)].join('\\n')""")
    temporary = {str(work), str(work.resolve())}
    if strict:
        check(not any(path in text for path in temporary),
              f"{where}: a temporary path would appear in the screenshot")
    for path in sorted(temporary, key=len, reverse=True):
        text = text.replace(path, "")
    personal = {str(ROOT), str(Path.home())}
    check(not any(len(path) > 1 and path in text for path in personal),
          f"{where}: a personal path is visible")


def nav_button(page, label: str):
    exact = re.compile(rf"^\s*{re.escape(label)}\s*$")
    return page.locator("#nav button.nav-item").filter(
        has=page.locator(".nav-label", has_text=exact))


def check_view(page, monitor: Monitor, work: Path, label: str) -> None:
    from playwright.sync_api import expect

    expect(nav_button(page, label)).to_have_attribute("aria-current", "page")
    expect(page.locator("#nav [aria-current='page']")).to_have_count(1)
    view = page.locator("#content > .view")
    expect(view).to_have_count(1)
    expect(view).to_have_text(re.compile(r"\S"))
    monitor.settle(label)
    expect(view).to_have_count(1)
    text = view.inner_text()
    check(text.strip(), f"{label}: view is blank")
    check("Failed to load" not in text, f"{label}: view shows a load failure")
    check_no_personal_paths(page, work, label)


def open_tab(page, monitor: Monitor, work: Path, label: str) -> None:
    from playwright.sync_api import expect

    # Badges are part of the button text, so match only the leading label.
    tab = page.locator("#content .tabs button.tab").filter(
        has_text=re.compile(rf"^\s*{re.escape(label)}"))
    expect(tab).to_have_count(1)
    tab.click()
    expect(tab).to_have_class(re.compile(r"(?:^|\s)tab--active(?:\s|$)"))
    expect(page.locator("#content .tabs .tab--active")).to_have_count(1)
    host = page.locator("#content .tabs + div")
    expect(host).to_have_text(re.compile(r"\S"))
    check_view(page, monitor, work, "Search")
    check(host.inner_text().strip(), f"Search/{label}: tab is blank")


def capture(page, work: Path, shots: Path, name: str) -> None:
    check_no_personal_paths(page, work, name, strict=True)
    page.evaluate("() => document.fonts.ready.then(() => true)")
    page.evaluate("() => window.scrollTo(0, 0)")
    page.screenshot(path=str(shots / name), animations="disabled")


def check_browser(origin: str, work: Path, shots: Path | None) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=[
            "--disable-background-networking",
            # Second barrier behind request routing: no external DNS.
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        try:
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                locale="en-US", timezone_id="UTC", service_workers="block",
            )
            context.set_default_timeout(UI_TIMEOUT_MS)
            expect.set_options(timeout=UI_TIMEOUT_MS)
            page = context.new_page()
            monitor = Monitor(context, page, origin)

            response = page.goto(origin, wait_until="domcontentloaded")
            check(response is not None and response.ok, "Index page did not load")
            expect(page.locator("#nav .nav-label")).to_have_text(list(VIEWS))
            check_view(page, monitor, work, "Today")
            print("ok: initial load; navigation lists exactly the seven views")

            for label in VIEWS:
                nav_button(page, label).click()
                check_view(page, monitor, work, label)
                if label == "Search":
                    expect(page.locator("#content h1")).to_have_text("Search")
                    if shots:
                        capture(page, work, shots, "search.png")
                    for tab in EXTRA_TABS:
                        open_tab(page, monitor, work, tab)
                        print(f"ok: Search tab {tab}")
                elif label == "RouteMaxx" and shots:
                    capture(page, work, shots, "routemaxx.png")
                print(f"ok: view {label}")

            # Do not wait between clicks: stale renders must not win.
            for label in ("Today", "Wallet", "Trips", "Search"):
                nav_button(page, label).click()
            check_view(page, monitor, work, "Search")
            expect(page.locator("#content h1")).to_have_text("Search")
            print("ok: rapid navigation ends on the last selected view")

            monitor.verify("Final check")
            if monitor.blocked:
                print("note: blocked external hosts: "
                      + ", ".join(sorted(monitor.blocked)))
        finally:
            browser.close()


# ---------------------------------------------------------------------- main

def run(screenshots: Path | None) -> int:
    with tempfile.TemporaryDirectory(
            prefix="cleared-smoke-", ignore_cleanup_errors=True) as temporary:
        work = Path(temporary)
        server: Server | None = None
        try:
            project = work / "project"
            copy_public_tree(project)
            env = server_env(work, project)
            shots = None
            if screenshots is not None:
                shots = work / "shots"
                shots.mkdir()

            server = Server(project, env, work / "server.log")
            with server:
                check_api(server.origin)
                check_browser(server.origin, work, shots)
                check(server.process.poll() is None, "Server exited during the test")

            # Publish only after every check passes, so a failure can't
            # replace good README images.
            if shots is not None:
                screenshots.mkdir(parents=True, exist_ok=True)
                for name in ("search.png", "routemaxx.png"):
                    shutil.copyfile(shots / name, screenshots / name)
                print("ok: wrote search.png and routemaxx.png")
        except Exception as error:
            print(redact(f"FAIL: {type(error).__name__}: {error}", work),
                  file=sys.stderr)
            tail = server.log().splitlines()[-40:] if server else []
            if tail:
                print("--- server log (tail) ---", file=sys.stderr)
                print(redact("\n".join(tail), work), file=sys.stderr)
            return 1
    print("PASS: offline smoke test")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the offline smoke test.")
    parser.add_argument(
        "--screenshots", type=Path, metavar="DIR",
        help="write search.png and routemaxx.png (desktop size) to DIR")
    args = parser.parse_args()

    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        print("FAIL: Playwright is missing. Run: python -m pip install playwright "
              "&& python -m playwright install chromium", file=sys.stderr)
        return 2

    # Turn SIGTERM into an exception so cleanup still runs.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        return run(args.screenshots)
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
