"""FastAPI router and lifecycle hooks for Seats.aero-backed award features."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app import config, db
from app.integrations import ensure_schema
from app.integrations.awards import (
    award_scheduler,
    award_history,
    award_overlay,
    award_pricing,
    booked_segment_fallbacks,
    coverage_status,
    detect_devaluations,
    detect_mispricing,
    get_cash_fare,
    origin_arbitrage,
    refresh_coverage,
    refresh_search,
    run_booked_segment_refresh,
    run_route_coverage_refresh,
    run_reverse_reachability_refresh,
    run_spend_down_refresh,
    run_sweeps,
    run_watched_route_refresh,
    set_cash_fare,
)
from app.integrations.seatsaero import (
    QuotaBackoff,
    SeatsAeroClient,
    SeatsAeroDisabled,
)


router = APIRouter(prefix="/api/awards", tags=["awards"])
_client: SeatsAeroClient | None = None
_scheduler_task: asyncio.Task[None] | None = None
_scheduler_stop: asyncio.Event | None = None


def _db_path() -> Path:
    from app import main
    if main.DB_PATH is None:
        raise RuntimeError("application database is not initialised")
    return Path(main.DB_PATH)


def get_conn():
    return db.pooled_connection(_db_path())


def configure_awards(
    db_path: str | Path,
    settings: dict[str, Any] | None = None,
    **client_kwargs: Any,
) -> SeatsAeroClient:
    """Create the process-wide shared Partner API client."""

    global _client
    conn = db.pooled_connection(db_path)
    try:
        ensure_schema(conn)
    finally:
        conn.close()
    _client = SeatsAeroClient.from_settings(
        db_path, settings or config.load_settings(), **client_kwargs
    )
    return _client


def get_awards_client() -> SeatsAeroClient:
    global _client
    if _client is None:
        _client = configure_awards(_db_path())
    return _client


async def close_awards() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def start_awards_scheduler(
    db_path: str | Path,
    settings: dict[str, Any] | None = None,
    *,
    poll_seconds: float = 3600,
) -> asyncio.Task[None]:
    """Start the one process-wide unattended award scheduler."""

    global _scheduler_task, _scheduler_stop
    if _scheduler_task is not None and not _scheduler_task.done():
        return _scheduler_task
    loaded = settings or config.load_settings()
    client = _client or configure_awards(db_path, loaded)
    sources = list(loaded.get("seatsaero", {}).get("sources", [])) or _configured_sources()
    destination = str(loaded.get("seatsaero", {}).get("home_airport", "SFO"))
    _scheduler_stop = asyncio.Event()
    _scheduler_task = asyncio.create_task(
        award_scheduler(
            client, db_path, sources, config.ROOT / "config" / "sweeps.json",
            _scheduler_stop, destination=destination, poll_seconds=poll_seconds,
        ),
        name="cleared-award-scheduler",
    )
    return _scheduler_task


async def stop_awards_scheduler() -> None:
    global _scheduler_task, _scheduler_stop
    if _scheduler_stop is not None:
        _scheduler_stop.set()
    if _scheduler_task is not None:
        await _scheduler_task
    _scheduler_task = None
    _scheduler_stop = None


def _controlled(exc: Exception) -> dict[str, Any]:
    client = get_awards_client()
    if isinstance(exc, SeatsAeroDisabled):
        return {**client.status(), "skipped": True,
                "status": "skipped", "status_reason": str(exc)}
    if isinstance(exc, QuotaBackoff):
        return {**client.status(), "skipped": True, "message": str(exc),
                "status": "skipped", "status_reason": str(exc)}
    raise exc


def _upstream(exc: httpx.HTTPStatusError) -> HTTPException:
    return HTTPException(
        status_code=502,
        detail=f"Seats.aero returned {exc.response.status_code} for {exc.request.url.path}",
    )


class AwardSearchIn(BaseModel):
    origin: str = Field(min_length=3, max_length=64)
    destination: str = Field(min_length=3, max_length=64)
    date: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    cabins: str = "business"
    sources: list[str] | None = None
    party_size: int = Field(default=1, ge=1, le=9)
    include_trips: bool = True
    minify_trips: bool = True


class CashFareIn(BaseModel):
    flight: str | None = None
    flight_number: str | None = None
    date: str
    cabin: str
    cash_fare: float = Field(gt=0)
    currency: str = "USD"


class ArbitrageIn(BaseModel):
    destination: str
    start_date: str
    end_date: str | None = None
    position_from: str | None = None
    overnight_buffer: bool = False
    overnight_cost: float = 180
    default_cpp: float = 1.5


class ApiKeyIn(BaseModel):
    api_key: str = ""


def _configured_sources() -> list[str]:
    """§3: default every award search to ALL programs; settings may narrow."""
    from app.integrations.awards import ALL_PROGRAMS
    values = list(config.load_settings().get("seatsaero", {}).get("sources", []))
    return values or list(ALL_PROGRAMS)


@router.get("/status")
def awards_status():
    return get_awards_client().status()


@router.put("/key")
async def update_api_key(payload: ApiKeyIn):
    """Persist a local key (or clear it) without ever returning its value."""

    if os.environ.get("CLEARED_SEATSAERO_KEY"):
        return {**get_awards_client().status(),
                "message": "CLEARED_SEATSAERO_KEY overrides the saved key."}
    await stop_awards_scheduler()
    config.save_setting("seatsaero", "api_key", payload.api_key.strip())
    await close_awards()
    settings = config.load_settings()
    client = configure_awards(_db_path(), settings)
    start_awards_scheduler(_db_path(), settings)
    return client.status()


@router.get("/overlay")
def local_overlay(
    date: str = Query(...), origin: str = Query(...), dest: str = Query(...),
    party_size: int = Query(1, ge=1, le=9),
):
    """Local-only overlay: this endpoint never calls Seats.aero."""

    conn = get_conn()
    try:
        return award_overlay(conn, date, origin, dest, party_size=party_size)
    finally:
        conn.close()


@router.post("/search")
async def search_and_store(payload: AwardSearchIn):
    client = get_awards_client()
    sources = payload.sources or _configured_sources()
    conn = get_conn()
    try:
        start_date = payload.start_date or payload.date
        end_date = payload.end_date or payload.date or start_date
        render_date = payload.date or start_date
        try:
            result = await refresh_search(
                client, conn, origin=payload.origin, destination=payload.destination,
                sources=sources, start_date=start_date, end_date=end_date,
                cabins=payload.cabins,
            )
            first_cabin = next(
                (value.strip() for value in payload.cabins.split(",") if value.strip()),
                "business",
            )
            pricing = award_pricing(
                conn, render_date, payload.origin, payload.destination, first_cabin,
                party_size=payload.party_size,
            ) if render_date else {
                "rows": [], "party_size": payload.party_size,
                "hidden_by_party_size": 0, "cash_fare": None,
            }
            return {"enabled": True, **result, **pricing}
        except (SeatsAeroDisabled, QuotaBackoff) as exc:
            pricing = award_pricing(
                conn, render_date, payload.origin, payload.destination,
                payload.cabins.split(",", 1)[0], party_size=payload.party_size,
            ) if render_date else {
                "rows": [], "party_size": payload.party_size,
                "hidden_by_party_size": 0, "cash_fare": None,
            }
            return {**_controlled(exc), **pricing, "rows_written": 0, "network_calls": 0}
        except httpx.HTTPStatusError as exc:
            raise _upstream(exc) from exc
    finally:
        conn.close()


@router.get("/cash-fare")
def read_cash_fare(flight: str, date: str, cabin: str):
    conn = get_conn()
    try:
        return get_cash_fare(conn, flight, date, cabin) or {
            "flight_number": flight.upper(), "departure_date": date,
            "cabin": cabin, "cash_fare": None,
        }
    finally:
        conn.close()


@router.put("/cash-fare")
def write_cash_fare(payload: CashFareIn):
    flight = payload.flight_number or payload.flight
    if not flight:
        raise HTTPException(status_code=400, detail="flight or flight_number is required")
    conn = get_conn()
    try:
        return set_cash_fare(
            conn, flight, payload.date, payload.cabin,
            payload.cash_fare, payload.currency,
        )
    finally:
        conn.close()


@router.get("/pricing")
def local_pricing(
    date: str, origin: str, dest: str, cabin: str = "business",
    flight: str | None = None, party_size: int = Query(1, ge=1, le=9),
):
    conn = get_conn()
    try:
        return award_pricing(
            conn, date, origin, dest, cabin,
            flight_number=flight, party_size=party_size,
        )
    finally:
        conn.close()


@router.get("/history")
def local_history(source: str, origin: str, dest: str, cabin: str = "business"):
    conn = get_conn()
    try:
        return award_history(conn, source, origin, dest, cabin)
    finally:
        conn.close()


@router.get("/coverage")
def local_coverage(source: str, origin: str, dest: str):
    conn = get_conn()
    try:
        return coverage_status(conn, source, origin, dest)
    finally:
        conn.close()


@router.post("/coverage/refresh")
async def update_coverage(source: str):
    client = get_awards_client()
    conn = get_conn()
    try:
        try:
            return await refresh_coverage(client, conn, source, force=True)
        except (SeatsAeroDisabled, QuotaBackoff) as exc:
            return _controlled(exc)
        except httpx.HTTPStatusError as exc:
            raise _upstream(exc) from exc
    finally:
        conn.close()


@router.post("/arbitrage")
async def run_origin_arbitrage(payload: ArbitrageIn):
    client = get_awards_client()
    conn = get_conn()
    try:
        try:
            return await origin_arbitrage(
                client, conn, destination=payload.destination,
                start_date=payload.start_date, end_date=payload.end_date,
                position_from=payload.position_from,
                overnight_buffer=payload.overnight_buffer,
                overnight_cost=payload.overnight_cost,
                default_cpp=payload.default_cpp,
            )
        except (SeatsAeroDisabled, QuotaBackoff) as exc:
            return _controlled(exc)
        except httpx.HTTPStatusError as exc:
            raise _upstream(exc) from exc
    finally:
        conn.close()


@router.post("/jobs/sweeps")
async def run_continent_sweeps():
    client = get_awards_client()
    conn = get_conn()
    try:
        result = await run_sweeps(client, conn, config.ROOT / "config" / "sweeps.json")
        return result.__dict__
    finally:
        conn.close()


@router.post("/jobs/watched")
async def run_watched_awards():
    client = get_awards_client()
    conn = get_conn()
    try:
        return (await run_watched_route_refresh(
            client, conn, _configured_sources()
        )).__dict__
    finally:
        conn.close()


@router.post("/jobs/booked")
async def run_booked_awards():
    client = get_awards_client()
    conn = get_conn()
    try:
        return (await run_booked_segment_refresh(
            client, conn, _configured_sources()
        )).__dict__
    finally:
        conn.close()


@router.post("/jobs/coverage")
async def run_all_coverage():
    client = get_awards_client()
    conn = get_conn()
    try:
        return (await run_route_coverage_refresh(
            client, conn, _configured_sources()
        )).__dict__
    finally:
        conn.close()


@router.get("/fallbacks")
def segment_fallbacks():
    conn = get_conn()
    try:
        return {"fallbacks": booked_segment_fallbacks(conn)}
    finally:
        conn.close()


@router.post("/detect/mispricing")
def run_mispricing_detection(threshold: float = Query(0.40, ge=0, le=1)):
    conn = get_conn()
    try:
        return {"mispriced": detect_mispricing(conn, threshold)}
    finally:
        conn.close()


@router.get("/mispriced")
def list_mispriced(limit: int = Query(50, ge=1, le=500)):
    conn = get_conn()
    try:
        ensure_schema(conn)
        return {"mispriced": [dict(row) for row in conn.execute(
            "SELECT * FROM award_mispricing ORDER BY detected_at DESC LIMIT ?", (limit,)
        )]}
    finally:
        conn.close()


@router.post("/detect/devaluation")
def run_devaluation_detection(source: str):
    conn = get_conn()
    try:
        return detect_devaluations(conn, source)
    finally:
        conn.close()


@router.get("/devaluations")
def list_devaluations(limit: int = Query(50, ge=1, le=500)):
    conn = get_conn()
    try:
        ensure_schema(conn)
        return {"devaluations": [dict(row) for row in conn.execute(
            "SELECT * FROM award_devaluations ORDER BY detected_at DESC LIMIT ?", (limit,)
        )]}
    finally:
        conn.close()


@router.post("/verify")
async def verify_partner_shapes():
    client = get_awards_client()
    try:
        return await client.verification_calls()
    except (SeatsAeroDisabled, QuotaBackoff) as exc:
        return _controlled(exc)
    except httpx.HTTPStatusError as exc:
        raise _upstream(exc) from exc
