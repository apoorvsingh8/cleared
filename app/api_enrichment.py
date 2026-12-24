"""Enrichment API (§4) + the §3 quota meter: read-only accessors over the
hand-maintained reference files and the app's own accumulated data. Every
static payload carries last_updated so the UI renders staleness."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Query

from app import db, enrichment

router = APIRouter(prefix="/api/enrichment", tags=["enrichment"])


def _db_path() -> Path:
    from app import main
    if main.DB_PATH is None:
        raise RuntimeError("application database is not initialised")
    return Path(main.DB_PATH)


def get_conn():
    return db.pooled_connection(_db_path())


@router.get("/bonuses")
def bonuses():
    return enrichment.all_bonuses()


@router.get("/bonus/{program}")
def bonus(program: str):
    return enrichment.bonus_for(program)


@router.get("/valuations")
def valuations():
    return enrichment.all_valuations()


@router.get("/valuation/{program}")
def one_valuation(program: str):
    return enrichment.valuation(program)


@router.get("/wallet-value")
def wallet_value():
    """Wallet net position, valuation basis labeled per program."""
    conn = get_conn()
    try:
        return enrichment.wallet_net_position(conn)
    finally:
        conn.close()


@router.get("/release/{program}")
def release(program: str):
    """Pattern fact from the release-schedule file, self-corrected from the
    app's own snapshots once the sample is large enough."""
    conn = get_conn()
    try:
        return enrichment.release_note(program, conn)
    finally:
        conn.close()


@router.get("/bonus-cross-check")
def bonus_cross_check():
    """C1 drift alarm, split per 2.1 F3: `agree` gates on `conflicts`
    (real value drift) only; `coverage` lists the expected one-sided
    entries between the two intentionally different-scope files."""
    return enrichment.bonus_files_cross_check()


@router.get("/surcharge/{program}")
def surcharge(program: str):
    conn = get_conn()
    try:
        return enrichment.surcharge_level(conn, program)
    finally:
        conn.close()


@router.get("/price-history")
def cash_price_history(origin: str, dest: str, cabin: str = "business",
                       date: str | None = Query(None)):
    conn = get_conn()
    try:
        return enrichment.price_history(conn, origin, dest, cabin, date)
    finally:
        conn.close()


@router.get("/seatmap")
def seatmap(flight: str, aircraft: str | None = None):
    return enrichment.aerolopa_link(flight, aircraft)


@router.get("/quota")
def quota():
    """awards_used / limit for the sync popover (§3 quota meter)."""
    from app.api_awards import get_awards_client
    return get_awards_client().quota_status()
