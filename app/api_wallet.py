"""HTTP surface for the local Cleared wallet domain.

Mount ``router`` once from ``app.main``.  The prefix is intentionally scoped
under ``/api/wallet`` so the richer PRD wallet can coexist with the legacy
``/api/assets`` routes while the client migrates.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app import db, wallet


router = APIRouter(prefix="/api/wallet", tags=["wallet"])


def get_conn():
    from app import main
    return db.pooled_connection(main.DB_PATH)


def _call(fn: Callable, *, write: bool = False):
    conn = get_conn()
    try:
        result = fn(conn)
        if write:
            conn.commit()
        return result
    except wallet.WalletError as exc:
        conn.rollback()
        message = str(exc)
        status = 404 if message.endswith("not found") else 400
        raise HTTPException(status, message) from exc
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise HTTPException(409, "wallet record is still referenced") from exc
    finally:
        conn.close()


class AssetCreate(BaseModel):
    program_code: str
    kind: str
    label: str
    amount: float = Field(ge=0)
    unit: str | None = None
    expires_on: str | None = None
    last_activity: str | None = None
    reference: str | None = None
    spend_down: bool = False
    account_last4: str | None = None
    notes: str | None = None
    reason: str = "manual"


class AssetPatch(BaseModel):
    program_code: str | None = None
    kind: str | None = None
    label: str | None = None
    amount: float | None = Field(default=None, ge=0)
    unit: str | None = None
    expires_on: str | None = None
    last_activity: str | None = None
    reference: str | None = None
    spend_down: bool | None = None
    account_last4: str | None = None
    notes: str | None = None
    reason: str | None = None


class AssetAdjustment(BaseModel):
    amount: float | None = Field(default=None, ge=0)
    delta: float | None = None
    reason: str = "manual"


class TransferCreate(BaseModel):
    transferred_on: str | None = None
    from_program: str
    to_program: str
    points_sent: float = Field(gt=0)
    miles_received: float = Field(gt=0)
    bonus_pct: float = Field(default=0, ge=0)
    from_asset_id: int | None = None
    to_asset_id: int | None = None
    notes: str | None = None


class RedemptionCreate(BaseModel):
    redeemed_on: str | None = None
    program_code: str
    miles_spent: float = Field(gt=0)
    cash_paid: float = Field(default=0, ge=0)
    cash_alternative: float | None = Field(default=None, ge=0)
    description: str
    booking_id: int | None = None
    transfer_id: int | None = None
    asset_id: int | None = None
    deduct_balance: bool = True
    notes: str | None = None


class RedemptionPatch(BaseModel):
    redeemed_on: str | None = None
    program_code: str | None = None
    miles_spent: float | None = Field(default=None, gt=0)
    cash_paid: float | None = Field(default=None, ge=0)
    cash_alternative: float | None = Field(default=None, ge=0)
    description: str | None = None
    booking_id: int | None = None
    transfer_id: int | None = None
    asset_id: int | None = None
    deduct_balance: bool | None = None
    notes: str | None = None


class CardCreate(BaseModel):
    issuer: str
    name: str
    earns_program_code: str | None = None
    opened_on: str | None = None
    annual_fee: float | None = Field(default=None, ge=0)
    renews_on: str | None = None
    status: str = "open"
    welcome_bonus_amount: float | None = Field(default=None, ge=0)
    welcome_bonus_spend: float | None = Field(default=None, ge=0)
    welcome_bonus_deadline: str | None = None
    welcome_bonus_progress: float = Field(default=0, ge=0)
    notes: str | None = None


class CardPatch(BaseModel):
    issuer: str | None = None
    name: str | None = None
    earns_program_code: str | None = None
    opened_on: str | None = None
    annual_fee: float | None = Field(default=None, ge=0)
    renews_on: str | None = None
    status: str | None = None
    welcome_bonus_amount: float | None = Field(default=None, ge=0)
    welcome_bonus_spend: float | None = Field(default=None, ge=0)
    welcome_bonus_deadline: str | None = None
    welcome_bonus_progress: float | None = Field(default=None, ge=0)
    notes: str | None = None


class CreditCreate(BaseModel):
    label: str
    amount: float = Field(gt=0)
    period: str
    period_start: str | None = None
    used_amount: float = Field(default=0, ge=0)
    auto_reset: bool = True


class CreditPatch(BaseModel):
    label: str | None = None
    amount: float | None = Field(default=None, gt=0)
    period: str | None = None
    period_start: str | None = None
    used_amount: float | None = Field(default=None, ge=0)
    auto_reset: bool | None = None


class CreditUse(BaseModel):
    amount: float = Field(gt=0)


class StatusTarget(BaseModel):
    program: str = "united"
    tier: str
    qualification_year: int | None = None
    qualification_ends: str | None = None
    pqp_required: int | None = Field(default=None, ge=0)
    pqf_required: int | None = Field(default=None, ge=0)
    pqp_only_required: int | None = Field(default=None, ge=0)
    current_pqp: int | None = Field(default=None, ge=0)
    current_pqf: int | None = Field(default=None, ge=0)


class UpgradeState(BaseModel):
    segment_id: int
    state: str
    target_class: str | None = None
    pluspoints_cost: int | None = Field(default=None, ge=0)
    seats: int | None = Field(default=None, ge=0)
    balance: float | None = Field(default=None, ge=0)


@router.get("/summary")
def summary(as_of: date | None = None):
    return _call(lambda conn: wallet.wallet_summary(conn, as_of=as_of), write=True)


@router.get("/assets")
def assets(as_of: date | None = None):
    return _call(lambda conn: wallet.list_assets(conn, as_of=as_of), write=True)


@router.post("/assets", status_code=201)
def asset_create(payload: AssetCreate):
    return _call(lambda conn: wallet.create_asset(conn, payload.model_dump()), write=True)


@router.get("/assets/{asset_id}")
def asset_get(asset_id: int, as_of: date | None = None):
    return _call(lambda conn: wallet.asset_detail(conn, asset_id, as_of=as_of))


@router.patch("/assets/{asset_id}")
def asset_patch(asset_id: int, payload: AssetPatch):
    values = payload.model_dump(exclude_unset=True)
    return _call(lambda conn: wallet.update_asset(conn, asset_id, values), write=True)


@router.delete("/assets/{asset_id}")
def asset_delete(asset_id: int):
    def operation(conn):
        wallet.delete_asset(conn, asset_id)
        return {"deleted": asset_id}
    return _call(operation, write=True)


@router.post("/assets/{asset_id}/adjustments")
def asset_adjust(asset_id: int, payload: AssetAdjustment):
    return _call(lambda conn: wallet.adjust_asset(
        conn, asset_id, amount=payload.amount, delta=payload.delta, reason=payload.reason,
    ), write=True)


@router.get("/transfer-paths")
def paths(target_program: str, amount: float = Query(gt=0), as_of: date | None = None):
    return _call(lambda conn: wallet.transfer_paths(
        conn, target_program, amount, as_of=as_of))


@router.get("/coverage")
def coverage(target_program: str, amount: float = Query(gt=0), as_of: date | None = None):
    return _call(lambda conn: wallet.coverage(conn, target_program, amount, as_of=as_of))


@router.get("/transfers")
def transfers():
    return _call(lambda conn: {"transfers": [dict(r) for r in conn.execute(
        "SELECT * FROM transfers ORDER BY transferred_on DESC,id DESC")]})


@router.post("/transfers", status_code=201)
def transfer_create(payload: TransferCreate):
    return _call(lambda conn: wallet.record_transfer(conn, payload.model_dump()), write=True)


@router.get("/redemptions")
def redemptions():
    return _call(lambda conn: {
        "redemptions": [wallet.redemption_detail(conn, r["id"]) for r in conn.execute(
            "SELECT id FROM redemptions ORDER BY redeemed_on DESC,id DESC")],
        "statistics": wallet.redemption_statistics(conn),
    })


@router.post("/redemptions", status_code=201)
def redemption_create(payload: RedemptionCreate):
    return _call(lambda conn: wallet.create_redemption(conn, payload.model_dump()), write=True)


@router.get("/redemptions/{redemption_id}")
def redemption_get(redemption_id: int):
    return _call(lambda conn: wallet.redemption_detail(conn, redemption_id))


@router.patch("/redemptions/{redemption_id}")
def redemption_patch(redemption_id: int, payload: RedemptionPatch):
    values = payload.model_dump(exclude_unset=True)
    return _call(lambda conn: wallet.update_redemption(conn, redemption_id, values), write=True)


@router.delete("/redemptions/{redemption_id}")
def redemption_delete(redemption_id: int):
    def operation(conn):
        wallet.delete_redemption(conn, redemption_id)
        return {"deleted": redemption_id}
    return _call(operation, write=True)


@router.get("/cards")
def cards(as_of: date | None = None):
    return _call(lambda conn: {"cards": wallet.list_cards(conn, as_of=as_of)}, write=True)


@router.post("/cards", status_code=201)
def card_create(payload: CardCreate):
    return _call(lambda conn: wallet.create_card(conn, payload.model_dump()), write=True)


@router.get("/cards/{card_id}")
def card_get(card_id: int, as_of: date | None = None):
    return _call(lambda conn: wallet.card_detail(conn, card_id, as_of=as_of))


@router.patch("/cards/{card_id}")
def card_patch(card_id: int, payload: CardPatch):
    values = payload.model_dump(exclude_unset=True)
    return _call(lambda conn: wallet.update_card(conn, card_id, values), write=True)


@router.delete("/cards/{card_id}")
def card_delete(card_id: int):
    def operation(conn):
        wallet.delete_card(conn, card_id)
        return {"deleted": card_id}
    return _call(operation, write=True)


@router.post("/cards/{card_id}/credits", status_code=201)
def credit_create(card_id: int, payload: CreditCreate):
    return _call(lambda conn: wallet.create_credit(conn, card_id, payload.model_dump()),
                 write=True)


@router.get("/credits/{credit_id}")
def credit_get(credit_id: int):
    return _call(lambda conn: wallet.credit_detail(conn, credit_id))


@router.patch("/credits/{credit_id}")
def credit_patch(credit_id: int, payload: CreditPatch):
    values = payload.model_dump(exclude_unset=True)
    return _call(lambda conn: wallet.update_credit(conn, credit_id, values), write=True)


@router.delete("/credits/{credit_id}")
def credit_delete(credit_id: int):
    def operation(conn):
        wallet.delete_credit(conn, credit_id)
        return {"deleted": credit_id}
    return _call(operation, write=True)


@router.post("/credits/{credit_id}/use")
def credit_use(credit_id: int, payload: CreditUse, as_of: date | None = None):
    return _call(lambda conn: wallet.use_credit(conn, credit_id, payload.amount, as_of=as_of),
                 write=True)


@router.get("/net-position")
def net_position(as_of: date | None = None):
    return _call(lambda conn: wallet.net_position(conn, as_of=as_of))


@router.get("/status")
def status(as_of: date | None = None):
    return _call(lambda conn: wallet.status_progress(conn, as_of=as_of))


@router.put("/status")
def status_put(payload: StatusTarget, as_of: date | None = None):
    def operation(conn):
        wallet.set_status_target(conn, payload.model_dump())
        return wallet.status_progress(conn, as_of=as_of)
    return _call(operation, write=True)


@router.get("/upgrade-states/{segment_id}")
def upgrade_states(segment_id: int):
    return _call(lambda conn: {"history": [dict(r) for r in conn.execute(
        "SELECT * FROM upgrade_state_history WHERE segment_id=? ORDER BY recorded_at,id",
        (segment_id,))]})


@router.post("/upgrade-states", status_code=201)
def upgrade_state(payload: UpgradeState):
    def operation(conn):
        inserted = wallet.record_upgrade_state(conn, **payload.model_dump())
        return {"inserted": inserted}
    return _call(operation, write=True)
