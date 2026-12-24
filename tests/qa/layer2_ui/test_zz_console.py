"""G4 — zero console/page errors across every page and interaction the
suite performed. Runs last by filename.

STRICT gate: no allowlist. The old FARE_ORDER load-order allowlist was
removed in RMX 2.1 B1 after the root cause was fixed (app.js — the shared
core — now loads first, and boot() waits for DOMContentLoaded).
"""
from tests.qa.conftest import CONSOLE_LOG


def test_G4_no_console_errors():
    """G4: the suite's interactions produced ZERO console/page errors —
    strict, with no allowlisted exceptions (2.1 B1)."""
    assert not CONSOLE_LOG, "console errors seen:\n" + "\n".join(
        f"[{e['kind']}] {e['test']}: {e['text']}" for e in CONSOLE_LOG[:20])
