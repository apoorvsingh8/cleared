"""Layer 1 · API contract — shapes, units, errors, quota, secrets.

Pins every Phase-2 fix from the freeze QA (FQ-01/02/03/05) plus the
contract cases the plan calls out. Deterministic except where marked LIVE
(single cash search, reused by I11).
"""
from __future__ import annotations

import json
from app import storage
import sqlite3
import tomllib
import urllib.error
import urllib.request

import pytest

from datetime import date, timedelta

from tests.qa.conftest import (  # noqa: E402
    BASE, DB_COPY, ROOT, api, seed_award_row, skip_if_serp_exhausted)
from tests.qa.conftest import SETTINGS_COPY

# Layer 1's live probes get their OWN date: banking cash data onto DATE_SEED
# changes the data shape the layer-2/3 seeded-scenario cases were built for
# (G4's "no same-cabin cash" drawer needs DATE_SEED to stay cash-free).
DATE_L1 = (date.today() + timedelta(days=47)).isoformat()


def api_raw(path, payload=None, method=None):
    """api() that returns (status, body) instead of raising on 4xx/5xx."""
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=body,
        headers={"Content-Type": "application/json"} if body else {},
        method=method or ("POST" if body is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read().decode() or "null")
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:2000]
        try:
            detail = json.loads(detail)
        except ValueError:
            pass
        return e.code, detail


def test_L1A1_route_inventory_from_router(server):
    """★ The endpoint inventory is derived from the router, not a list.
    The removed pin-creation endpoint must stay gone. v1.4 retired the
    caller-less surface (127 paths / 153 pairs after; was 136/164 at
    freeze) — those routes must stay gone too."""
    from app.main import app as fastapi_app
    routes = {(r.path, m) for r in fastapi_app.routes
              for m in getattr(r, "methods", []) if m not in ("HEAD", "OPTIONS")}
    assert len({p for p, _ in routes}) >= 125, "route inventory shrank unexpectedly"
    assert len(routes) >= 150, "method inventory shrank unexpectedly"
    assert ("/api/watches/pins", "POST") not in routes, \
        "caller-less pin-creation endpoint returned (v1.2/2.1 D4 regression)"
    assert ("/api/watches/pins/{pin_id}", "DELETE") in routes, \
        "historical-pin cleanup endpoint should remain"
    paths = {p for p, _ in routes}
    for gone in ("/api/routemaxx/solve", "/api/routemaxx/hubs",
                 "/api/routemaxx/hub", "/api/routemaxx/cost",
                 "/api/watchlist", "/api/watchlist/{entry_id}",
                 "/api/watchlist-rail", "/api/rail/personal",
                 "/api/dashboard"):
        assert gone not in paths, f"v1.4-retired route returned: {gone}"
    for kept in ("/api/band", "/api/observations", "/api/patterns",
                 "/api/inventory/flights", "/api/expert/awards",
                 "/api/expert/cash", "/api/routemaxx/solve2"):
        assert kept in paths, f"live-caller route missing: {kept}"


def test_FQ01_watch_requires_route_and_date(server):
    """POST /api/watches with an empty body is rejected, not stored."""
    status, body = api_raw("/api/watches", {}, "POST")
    assert status == 422, f"empty watch body must 422, got {status}: {body}"
    conn = sqlite3.connect(f"file:{DB_COPY}?mode=ro", uri=True)
    n_null = conn.execute(
        "SELECT COUNT(*) FROM watches WHERE origin IS NULL").fetchone()[0]
    conn.close()
    assert n_null == 0, "a NULL-route watch row was created"


def test_FQ02_same_airport_cash_fails_locally(server):
    """SFO→SFO fails with a local 422 — never a provider call, never a 502."""
    status, body = api_raw("/api/cash/search",
                           {"origin": "SFO", "destination": "SFO",
                            "date": DATE_L1, "cabin": "business"})
    assert status == 422, f"expected local 422, got {status}: {body}"


def test_FQ10_resolver_significance_within_name_tiers(server):
    """v1.3 FQ-10: name-tier matches rank intercontinental gateways first
    ('frank' → Frankfurt, not Frankfort's Capital City field), while the
    Bundle 5 tiers stay untouched — exact IATA is always top, so 'SFO' can
    never return Milan again."""
    def top(q):
        first = api(f"/api/airports/suggest?q={q}")["suggestions"][0]
        if first.get("type") == "region":
            return first["code"]
        return first["airports"][0]["iata"]
    assert top("frank") == "FRA", "gateway must lead the name tier"
    assert top("frankf") == "FRA"
    assert top("SFO") == "SFO", "Bundle 5 regression: exact IATA top"
    assert top("FRA") == "FRA", "Bundle 5 regression: exact IATA top"
    assert top("MEL") == "MEL", "exact IATA must outrank any name match"


def test_L1C2_malformed_inputs_are_structured(server):
    """Invalid input never crashes: local reads answer structured-empty,
    writers answer 422."""
    status, body = api_raw("/api/awards/pricing?date=2026-13-99&origin=SFO&dest=FRA")
    assert status == 200 and body["rows"] == []
    status, body = api_raw("/api/awards/pricing?date=2026-09-06&origin=ZZZ&dest=QQQ")
    assert status == 200 and body["rows"] == []
    status, _ = api_raw("/api/routemaxx/solve2", {}, "POST")
    assert status == 422
    status, _ = api_raw("/api/trips", {}, "POST")
    assert status == 422


def test_L1C5_no_secret_leaves_the_api(server):
    """★ No full API key in any status/settings body; last-4 masks only.

    v1.5: as originally written this only exercised the SUCCESS path and
    passed while failed requests were quoting the key in their error
    strings. It now covers both halves; the failure half is deterministic
    (stubbed transport) — it must never depend on the provider happening
    to be down."""
    with open(SETTINGS_COPY, "rb") as f:
        cfg = tomllib.load(f)
    keys = [v.get("api_key", "") for v in
            (cfg.get("seatsaero", {}), cfg.get("serpapi", {}))]
    keys = [k for k in keys if len(k) > 8]
    for path in ("/api/settings", "/api/serp/status", "/api/awards/status",
                 "/api/health"):
        body = json.dumps(api(path))
        for key in keys:
            assert key not in body, f"full key leaked in {path}"
    serp = api("/api/serp/status")
    if cfg.get("serpapi", {}).get("api_key"):
        assert serp["key_last4"] == cfg["serpapi"]["api_key"][-4:]

    # ---- failure half (v1.5 item 4): a forced 429 builds its error from
    # the redacted URL — key absent, diagnostics intact.
    import asyncio
    import httpx
    from tempfile import TemporaryDirectory
    from pathlib import Path as _Path
    from app import db as app_db
    from app.integrations.serpapi import SerpApiClient

    canary = ("leak-canary-" + "0123456789abcdef" * 2)

    class Failing(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return httpx.Response(429, json={"error": "rate limited"},
                                  request=request)

    with TemporaryDirectory() as tmp:
        path = _Path(tmp) / "t.db"
        app_db.init_db(path)
        client = SerpApiClient(path, api_key=canary, transport=Failing())
        # force_refresh + failure → the client never opens a DB connection,
        # so no pool cleanup is needed (and none may run: the suite's own
        # pools are live in this process). The coroutine runs in its OWN
        # thread+loop — Playwright's sync API keeps a loop running in the
        # main thread, so run_until_complete here would crash under any
        # module order that runs a UI module first.
        import threading
        holder: dict = {}

        def _force_failure():
            try:
                asyncio.run(client.flights(
                    departure_id="SFO", arrival_id="FRA",
                    outbound_date="2027-01-15", cabin="business",
                    force_refresh=True))
            except httpx.HTTPStatusError as e:
                holder["exc"] = e

        worker = threading.Thread(target=_force_failure)
        worker.start()
        worker.join(30)
        exc = holder.get("exc")
        assert isinstance(exc, httpx.HTTPStatusError), \
            "stubbed 429 did not surface as an HTTPStatusError"
    text = str(exc)
    assert canary not in text, "credential in the failure-path error string"
    assert "api_key=***" in text, "redaction marker missing"
    for token in ("429", "google_flights", "SFO", "FRA"):
        assert token in text, f"failure diagnostic lost: {token}"


def test_L1C3_quota_meter_consistent(server):
    """★ I13: the two quota surfaces agree with each other and the header."""
    health = api("/api/health")["award_quota"]
    quota = api("/api/enrichment/quota")
    # /api/health caches its award block for 60s (documented; polled every
    # 10s per tab) while /api/enrichment/quota reads live. Used only grows
    # within a UTC day, so the cached surface may LAG the live one — it must
    # never be ahead of it.
    assert health["used"] <= quota["used"] + 2, \
        f"health quota ({health['used']}) AHEAD of live quota ({quota['used']})"
    assert quota["limit"] == 1000
    if quota.get("header_remaining") is not None:
        assert quota["used"] >= quota["limit"] - quota["header_remaining"] - 1


def test_FQ03_cash_fare_fx_at_the_edge(server):
    """★ I2: a known currency converts ONCE at the PUT edge and banks as
    USD; an unknown currency stays at face WITH its label and never enters
    cpp maths."""
    eur = api("/api/awards/cash-fare",
              {"flight_number": "QAFX1", "date": DATE_L1, "cabin": "business",
               "cash_fare": 1000.0, "currency": "EUR"}, "PUT")
    assert eur["currency"] == "USD", "EUR fare was not converted at the edge"
    assert eur["cash_fare"] != 1000.0, "EUR fare stored at face as USD"
    zzz = api("/api/awards/cash-fare",
              {"flight_number": "QAFX2", "date": DATE_L1, "cabin": "business",
               "cash_fare": 500.0, "currency": "ZZZ"}, "PUT")
    assert zzz["currency"] == "ZZZ" and zzz["cash_fare"] == 500.0, \
        "unknown currency must stay at labelled face — never an invented rate"
    conn = sqlite3.connect(DB_COPY)
    seed_award_row(conn, source="testfxpin", miles=50000, taxes=100.0, dep_date=DATE_L1,
                   flight_numbers=["QAFX2"])
    conn.close()
    pricing = api(f"/api/awards/pricing?date={DATE_L1}&origin=SFO&dest=FRA"
                  "&cabin=business&flight=QAFX2")
    row = next(r for r in pricing["rows"] if r["source"] == "testfxpin")
    assert row["cpp"] is None, \
        f"cpp {row['cpp']} computed from an unconverted ZZZ face value"


@pytest.mark.usefixtures("server")
class TestLiveCashUnits:
    """LIVE block: one real cash search proves I11 + the cache-hit rules."""

    def test_L1B3_I11_stored_rows_equal_raw_parse(self, db):
        """★ I11: rows stored == best_flights + other_flights of the raw
        payload, proven from serpapi_cache against cash_observations."""
        skip_if_serp_exhausted("the live cash fetch that I11 compares against")
        res = api("/api/cash/search", {"origin": "SFO", "destination": "FRA",
                                       "date": DATE_L1, "cabin": "business"})
        if res.get("dormant"):
            pytest.skip("SerpApi not configured")
        conn = db()
        cache = conn.execute(
            "SELECT response_json FROM serpapi_cache WHERE engine='google_flights'"
            " AND params_json LIKE ? AND params_json LIKE '%SFO%'"
            " AND params_json LIKE '%FRA%'"
            " ORDER BY fetched_at DESC LIMIT 1",
            (f"%{DATE_L1}%",)).fetchone()
        assert cache, "no cached raw payload for THIS search's route/date"
        raw = storage.unpack(cache["response_json"])
        n_raw = len(raw.get("best_flights") or []) + len(raw.get("other_flights") or [])
        assert len(res["rows"]) == n_raw, \
            f"response rows {len(res['rows'])} != raw parse {n_raw}"
        if res["rows_written"]:
            batch = conn.execute(
                "SELECT batch_key, COUNT(*) n FROM cash_observations"
                " WHERE origin='SFO' AND destination='FRA' AND departure_date=?"
                " GROUP BY batch_key ORDER BY MAX(fetched_at) DESC LIMIT 1",
                (DATE_L1,)).fetchone()
            assert batch["n"] == n_raw, \
                f"stored batch {batch['n']} != raw parse {n_raw}"
        conn.close()

    def test_FQ05_cache_hit_stores_no_new_observation(self, db):
        """A cache-hit re-serve is NOT an observation: no new batch, no
        fresh fetched_at stamped on old data."""
        skip_if_serp_exhausted("the fetch-then-cache-hit pair FQ-05 pins")
        conn = db()
        before = conn.execute(
            "SELECT COUNT(DISTINCT batch_key) FROM cash_observations"
            " WHERE origin='SFO' AND destination='FRA' AND departure_date=?",
            (DATE_L1,)).fetchone()[0]
        conn.close()
        res = api("/api/cash/search", {"origin": "SFO", "destination": "FRA",
                                       "date": DATE_L1, "cabin": "business"})
        if res.get("dormant"):
            pytest.skip("SerpApi not configured")
        assert res.get("cache_hit") is True, \
            "second identical search inside the TTL should be a cache hit"
        assert res.get("rows_written", 0) == 0
        conn = db()
        after = conn.execute(
            "SELECT COUNT(DISTINCT batch_key) FROM cash_observations"
            " WHERE origin='SFO' AND destination='FRA' AND departure_date=?",
            (DATE_L1,)).fetchone()[0]
        conn.close()
        assert after == before, "a cache hit wrote a new observation batch"
