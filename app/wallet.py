"""Local wallet, transfer, card, redemption, and status calculations.

The module contains no HTTP or background-job state.  Callers provide an
already configured SQLite connection and own the surrounding transaction.
Every monetary or points mutation and every calculation therefore happens on
the same local transaction as its audit row.
"""

from __future__ import annotations

import calendar
import json
import math
import statistics
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app import config, refdata


ASSET_REASONS = {
    "manual", "earn", "redemption", "transfer_in", "transfer_out", "expiry"
}
PERIOD_MONTHS = {"monthly": 1, "quarterly": 3, "semiannual": 6, "annual": 12}
POINT_KINDS = {"miles", "points", "pluspoints"}
CASH_KINDS = {"cash", "ffc", "etc"}
STATUS_KINDS = {"pqp", "pqf"}
MAX_PQF_PER_MONTH = 8.0
PROGRAMS = json.loads((config.ROOT / "config" / "programs.json").read_text())


class WalletError(ValueError):
    """A user-correctable wallet validation error."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now(now: datetime | None = None) -> str:
    return (now or utcnow()).isoformat()


def _as_date(value: str | date | datetime | None) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise WalletError(f"invalid date: {value}") from exc


def add_months(day: date, months: int) -> date:
    """Calendar-month arithmetic with end-of-month clamping."""
    zero_based = day.month - 1 + months
    year = day.year + zero_based // 12
    month = zero_based % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _program_code(value: str | None) -> str:
    return (value or "").strip().lower()


def _program(program_code: str) -> dict[str, Any]:
    row = PROGRAMS.get(_program_code(program_code), {})
    return row if isinstance(row, dict) else {}


def _default_pluspoints_expiry(as_of: date) -> date:
    this_year = date(as_of.year, 1, 31)
    return this_year if as_of <= this_year else date(as_of.year + 1, 1, 31)


def _computed_expiry(kind: str, program_code: str, last_activity: str | None,
                     supplied: str | None, as_of: date) -> str | None:
    if supplied:
        return _as_date(supplied).isoformat()
    if kind == "pluspoints":
        return _default_pluspoints_expiry(as_of).isoformat()
    # FFC and ETC dates mean begin-travel-by and cannot be inferred.
    if kind in {"ffc", "etc"}:
        raise WalletError(f"{kind.upper()} requires a begin-travel-by date")
    meta = _program(program_code)
    months = meta.get("expiry_months")
    if months and meta.get("activity_resets_clock") and last_activity:
        return add_months(_as_date(last_activity), int(months)).isoformat()
    return None


def _row(conn, table: str, row_id: int) -> dict[str, Any]:
    record = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
    if not record:
        raise WalletError(f"{table.rstrip('s')} {row_id} not found")
    return dict(record)


def _available_clause(as_of: date) -> tuple[str, tuple[str]]:
    return "(expires_on IS NULL OR expires_on >= ?)", (as_of.isoformat(),)


# -------------------------------------------------------------------- assets

def refresh_non_replenishable(conn, asset_id: int, *, as_of: date | None = None) -> bool:
    as_of = as_of or date.today()
    cutoff = add_months(as_of, -12).isoformat()
    earned = conn.execute(
        "SELECT 1 FROM asset_history WHERE asset_id=? AND reason='earn'"
        " AND delta>0 AND substr(recorded_at,1,10)>=? LIMIT 1",
        (asset_id, cutoff),
    ).fetchone()
    flag = not bool(earned)
    conn.execute("UPDATE assets SET non_replenishable=? WHERE id=?",
                 (int(flag), asset_id))
    return flag


def refresh_all_non_replenishable(conn, *, as_of: date | None = None) -> None:
    for row in conn.execute("SELECT id FROM assets"):
        refresh_non_replenishable(conn, row["id"], as_of=as_of)


def create_asset(conn, payload: dict[str, Any], *, now: datetime | None = None) -> dict:
    stamp = _iso_now(now)
    as_of = (now or utcnow()).date()
    kind = str(payload.get("kind") or "").strip().lower()
    label = str(payload.get("label") or "").strip()
    program_code = _program_code(payload.get("program_code") or payload.get("program"))
    if not kind or not label or not program_code:
        raise WalletError("kind, label, and program_code are required")
    amount = float(payload.get("amount", 0))
    if amount < 0:
        raise WalletError("asset amount cannot be negative")
    unit = str(payload.get("unit") or ("usd" if kind in CASH_KINDS else "points")).strip()
    last_activity = payload.get("last_activity")
    if last_activity:
        last_activity = _as_date(last_activity).isoformat()
    expires_on = _computed_expiry(kind, program_code, last_activity,
                                  payload.get("expires_on"), as_of)
    reason = str(payload.get("reason") or "manual")
    if reason not in ASSET_REASONS:
        raise WalletError(f"invalid asset history reason: {reason}")
    cur = conn.execute(
        "INSERT INTO assets (program_code,kind,label,program,amount,unit,expires_on,"
        "last_activity,reference,spend_down,non_replenishable,account_last4,updated_at,notes)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (program_code, kind, label, program_code, amount, unit, expires_on,
         last_activity, payload.get("reference"), int(bool(payload.get("spend_down"))),
         0, payload.get("account_last4"), stamp, payload.get("notes")),
    )
    conn.execute(
        "INSERT INTO asset_history (asset_id,amount,delta,reason,recorded_at)"
        " VALUES (?,?,?,?,?)", (cur.lastrowid, amount, amount, reason, stamp),
    )
    refresh_non_replenishable(conn, cur.lastrowid, as_of=as_of)
    return asset_detail(conn, cur.lastrowid, as_of=as_of)


def adjust_asset(conn, asset_id: int, *, amount: float | None = None,
                 delta: float | None = None, reason: str = "manual",
                 related_redemption_id: int | None = None,
                 recorded_at: datetime | None = None) -> dict:
    if (amount is None) == (delta is None):
        raise WalletError("provide exactly one of amount or delta")
    if reason not in ASSET_REASONS:
        raise WalletError(f"invalid asset history reason: {reason}")
    old = _row(conn, "assets", asset_id)
    new_amount = float(amount) if amount is not None else float(old["amount"]) + float(delta)
    if new_amount < -1e-9:
        raise WalletError(f"{old['label']} is short by {abs(new_amount):g}")
    new_amount = max(0.0, new_amount)
    change = new_amount - float(old["amount"])
    stamp = _iso_now(recorded_at)
    activity = old.get("last_activity")
    if reason in {"earn", "redemption", "transfer_in", "transfer_out"}:
        meta = _program(old.get("program_code"))
        if meta.get("activity_resets_clock"):
            activity = stamp[:10]
    expiry = old.get("expires_on")
    meta = _program(old.get("program_code"))
    if activity and meta.get("expiry_months") and meta.get("activity_resets_clock"):
        expiry = add_months(_as_date(activity), int(meta["expiry_months"])).isoformat()
    conn.execute(
        "UPDATE assets SET amount=?,last_activity=?,expires_on=?,updated_at=? WHERE id=?",
        (new_amount, activity, expiry, stamp, asset_id),
    )
    conn.execute(
        "INSERT INTO asset_history (asset_id,amount,delta,reason,"
        "related_redemption_id,recorded_at) VALUES (?,?,?,?,?,?)",
        (asset_id, new_amount, change, reason, related_redemption_id, stamp),
    )
    refresh_non_replenishable(conn, asset_id, as_of=(recorded_at or utcnow()).date())
    return asset_detail(conn, asset_id, as_of=(recorded_at or utcnow()).date())


def update_asset(conn, asset_id: int, patch: dict[str, Any], *,
                 now: datetime | None = None) -> dict:
    old = _row(conn, "assets", asset_id)
    patch = dict(patch)
    if "amount" in patch:
        if patch["amount"] is None:
            raise WalletError("asset amount cannot be null")
        adjust_asset(conn, asset_id, amount=float(patch.pop("amount")),
                     reason=str(patch.pop("reason", "manual")), recorded_at=now)
        old = _row(conn, "assets", asset_id)
    allowed = {"program_code", "kind", "label", "unit", "expires_on", "last_activity",
               "reference", "spend_down", "account_last4", "notes"}
    values = {k: v for k, v in patch.items() if k in allowed}
    for key in ("program_code", "kind", "label", "unit"):
        if key in values and values[key] is None:
            raise WalletError(f"{key} cannot be null")
    if "program_code" in values:
        values["program_code"] = _program_code(values["program_code"])
    if "kind" in values:
        values["kind"] = str(values["kind"]).lower()
    if "label" in values and not str(values["label"]).strip():
        raise WalletError("label cannot be empty")
    if "spend_down" in values:
        values["spend_down"] = int(bool(values["spend_down"]))
    if "last_activity" in values and values["last_activity"]:
        values["last_activity"] = _as_date(values["last_activity"]).isoformat()
    if "expires_on" in values and values["expires_on"]:
        values["expires_on"] = _as_date(values["expires_on"]).isoformat()
    if values:
        values["updated_at"] = _iso_now(now)
        columns = ",".join(f"{k}=?" for k in values)
        conn.execute(f"UPDATE assets SET {columns} WHERE id=?",
                     (*values.values(), asset_id))
    # Changing the activity date of an inactivity program recomputes expiry.
    current = _row(conn, "assets", asset_id)
    meta = _program(current.get("program_code"))
    if current.get("last_activity") and meta.get("expiry_months") \
            and meta.get("activity_resets_clock"):
        expiry = add_months(_as_date(current["last_activity"]),
                            int(meta["expiry_months"])).isoformat()
        conn.execute("UPDATE assets SET expires_on=? WHERE id=?", (expiry, asset_id))
    return asset_detail(conn, asset_id, as_of=(now or utcnow()).date())


def _asset_burn(conn, asset_id: int, amount: float, as_of: date) -> tuple[float, float | None]:
    first = conn.execute(
        "SELECT MIN(id) FROM asset_history WHERE asset_id=?", (asset_id,)
    ).fetchone()[0]
    cutoff = add_months(as_of, -6).isoformat()
    net = conn.execute(
        "SELECT COALESCE(SUM(delta),0) FROM asset_history WHERE asset_id=?"
        " AND id<>? AND substr(recorded_at,1,10)>=?",
        (asset_id, first or -1, cutoff),
    ).fetchone()[0]
    monthly_change = float(net or 0) / 6.0
    burn_rate = max(0.0, -monthly_change)
    runway = amount / burn_rate if burn_rate > 0 else None
    return round(burn_rate, 2), round(runway, 1) if runway is not None else None


def asset_detail(conn, asset_id: int, *, as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    asset = _row(conn, "assets", asset_id)
    histories = [dict(r) for r in conn.execute(
        "SELECT id,amount,delta,reason,related_redemption_id,recorded_at"
        " FROM asset_history WHERE asset_id=? ORDER BY recorded_at,id", (asset_id,)
    ).fetchall()]
    expiry = _as_date(asset.get("expires_on"))
    days = (expiry - as_of).days if expiry else None
    if days is None:
        state = "unknown"
    elif days < 0:
        state = "expired"
    elif days < 30:
        state = "critical"
    elif days <= 90:
        state = "warning"
    else:
        state = "normal"
    burn, runway = _asset_burn(conn, asset_id, float(asset["amount"]), as_of)
    asset.update({
        "days_to_expiry": days,
        "expiry_state": state,
        "archived": state == "expired",
        "history_count": len(histories),
        "history": histories,
        "sparkline": ([{"amount": h["amount"], "recorded_at": h["recorded_at"]}
                       for h in histories[-12:]] if len(histories) >= 3 else []),
        "burn_rate_monthly": burn,
        "runway_months": runway if asset.get("spend_down") else None,
    })
    return asset


def list_assets(conn, *, as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    refresh_all_non_replenishable(conn, as_of=as_of)
    rows = [asset_detail(conn, r["id"], as_of=as_of)
            for r in conn.execute("SELECT id FROM assets")]
    rows.sort(key=lambda a: (
        a["days_to_expiry"] is None,
        a["days_to_expiry"] if a["days_to_expiry"] is not None else 10**9,
        a["id"],
    ))
    return {
        "assets": [a for a in rows if not a["archived"]],
        "archive": [a for a in rows if a["archived"]],
    }


def delete_asset(conn, asset_id: int) -> None:
    _row(conn, "assets", asset_id)
    if conn.execute(
        "SELECT 1 FROM redemption_asset_allocations WHERE asset_id=? LIMIT 1", (asset_id,)
    ).fetchone():
        raise WalletError("asset is referenced by a redemption; archive it instead")
    conn.execute("DELETE FROM asset_history WHERE asset_id=?", (asset_id,))
    conn.execute("DELETE FROM assets WHERE id=?", (asset_id,))


# -------------------------------------------------------------- transfer graph

def _balances_by_program(conn, as_of: date) -> dict[str, float]:
    return {
        r["program_code"]: float(r["amount"])
        for r in conn.execute(
            "SELECT program_code,SUM(amount) AS amount FROM assets"
            " WHERE kind NOT IN ('pqp','pqf','cash','ffc','etc')"
            " AND (expires_on IS NULL OR expires_on>=?) GROUP BY program_code",
            (as_of.isoformat(),),
        )
    }


def _active_bonus(conn, from_program: str, to_program: str, as_of: date) -> dict | None:
    row = conn.execute(
        "SELECT * FROM transfer_bonuses WHERE from_program=? AND to_program=?"
        " AND ends_on>=? AND (starts_on IS NULL OR starts_on<=?)"
        " ORDER BY bonus_pct DESC, ends_on DESC LIMIT 1",
        (from_program, to_program, as_of.isoformat(), as_of.isoformat()),
    ).fetchone()
    return dict(row) if row else None


def transfer_paths(conn, target_program: str, amount: float, *,
                   as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    target = _program_code(target_program)
    required = float(amount)
    if not target or required <= 0:
        raise WalletError("target_program and a positive amount are required")
    balances = _balances_by_program(conn, as_of)
    direct = balances.get(target, 0.0)
    needed = max(0.0, required - direct)
    paths: list[dict[str, Any]] = [{
        "kind": "direct", "from_program": target, "to_program": target,
        "available": direct, "required": required, "covered": direct >= required,
        "shortfall": max(0.0, required - direct), "rank": 0,
    }]
    for record in conn.execute(
        "SELECT * FROM transfer_partners WHERE to_program=? AND active=1",
        (target,),
    ):
        partner = dict(record)
        source = partner["from_program"]
        ratio = float(partner["ratio"])
        bonus = _active_bonus(conn, source, target, as_of)
        bonus_pct = float(bonus["bonus_pct"]) if bonus else 0.0
        effective = ratio * (1.0 + bonus_pct)
        increment = int(_program(source).get("transfer_increment")
                        or partner.get("minimum") or 1)
        raw = needed / effective if effective > 0 else math.inf
        points_to_send = (math.ceil(raw / increment) * increment
                          if math.isfinite(raw) else None)
        if points_to_send is not None and partner.get("minimum"):
            points_to_send = max(points_to_send, int(partner["minimum"]))
            points_to_send = math.ceil(points_to_send / increment) * increment
        available = balances.get(source, 0.0)
        covered = points_to_send is not None and available >= points_to_send
        possible_target = direct + available * effective
        paths.append({
            "kind": "transfer", "from_program": source, "to_program": target,
            "available": available, "direct_balance": direct,
            "needed_after_direct": needed, "base_ratio": ratio,
            "bonus_pct": bonus_pct, "effective_ratio": effective,
            "points_to_send": points_to_send, "increment": increment,
            "minimum": partner.get("minimum"), "transfer_time": partner.get("transfer_time"),
            "covered": covered, "source_shortfall": (
                max(0.0, points_to_send - available) if points_to_send is not None else None),
            "target_shortfall": max(0.0, required - possible_target),
            "bonus": ({
                **bonus,
                "unverified": bool(bonus.get("is_targeted")
                                   and not bonus.get("verified_on_my_account")),
            } if bonus else None),
            "rank": 1 if covered else 2,
        })
    paths[1:] = sorted(paths[1:], key=lambda p: (
        not p["covered"], p["points_to_send"] if p["points_to_send"] is not None else math.inf,
        p["from_program"],
    ))
    direct_path = paths[0]
    covered_paths = [p for p in paths[1:] if p["covered"]]
    if direct_path["covered"]:
        status = "covered_directly"
        selected = direct_path
    elif covered_paths:
        selected = covered_paths[0]
        status = "covered_with_bonus" if selected["bonus_pct"] else "covered_by_transfer"
    else:
        selected = min(paths, key=lambda p: p.get("target_shortfall", p.get("shortfall", required)))
        status = "short"
    return {
        "target_program": target, "amount": required, "status": status,
        "selected_path": selected, "paths": paths,
        "disclaimer": "Transfer paths are costs and coverage, not a recommendation. Confirm an award before transferring.",
    }


def coverage(conn, target_program: str, amount: float, *,
             as_of: date | None = None) -> dict:
    result = transfer_paths(conn, target_program, amount, as_of=as_of)
    selected = result["selected_path"]
    shortfall = (selected.get("target_shortfall")
                 if result["status"] == "short" else 0.0)
    return {
        "target_program": result["target_program"], "amount": result["amount"],
        "status": result["status"], "shortfall": shortfall,
        "path": selected,
    }


def record_transfer(conn, payload: dict[str, Any], *, now: datetime | None = None) -> dict:
    stamp = _iso_now(now)
    source_program = _program_code(payload.get("from_program"))
    target_program = _program_code(payload.get("to_program"))
    sent = float(payload.get("points_sent") or 0)
    received = float(payload.get("miles_received") or 0)
    if not source_program or not target_program or sent <= 0 or received <= 0:
        raise WalletError("programs, points_sent, and miles_received are required")
    source_id = payload.get("from_asset_id")
    if source_id is None:
        row = conn.execute(
            "SELECT id FROM assets WHERE program_code=? AND amount>=?"
            " AND (expires_on IS NULL OR expires_on>=?)"
            " ORDER BY COALESCE(expires_on,'9999'),id LIMIT 1",
            (source_program, sent, stamp[:10]),
        ).fetchone()
        if not row:
            raise WalletError(f"no {source_program} balance can cover {sent:g}")
        source_id = row["id"]
    source = _row(conn, "assets", int(source_id))
    if _program_code(source.get("program_code")) != source_program:
        raise WalletError("source asset does not match from_program")
    target_id = payload.get("to_asset_id")
    if target_id is None:
        row = conn.execute(
            "SELECT id FROM assets WHERE program_code=? AND kind IN ('miles','points')"
            " ORDER BY id LIMIT 1", (target_program,),
        ).fetchone()
        if row:
            target_id = row["id"]
        else:
            created = create_asset(conn, {
                "program_code": target_program, "kind": "miles",
                "label": _program(target_program).get("name", target_program),
                "amount": 0, "unit": "miles", "last_activity": stamp[:10],
            }, now=now)
            target_id = created["id"]
    target = _row(conn, "assets", int(target_id))
    if _program_code(target.get("program_code")) != target_program:
        raise WalletError("target asset does not match to_program")
    cur = conn.execute(
        "INSERT INTO transfers (transferred_on,from_program,to_program,points_sent,"
        "miles_received,bonus_pct,from_asset_id,to_asset_id,notes) VALUES (?,?,?,?,?,?,?,?,?)",
        (str(payload.get("transferred_on") or stamp[:10]), source_program, target_program,
         sent, received, float(payload.get("bonus_pct") or 0), source_id, target_id,
         payload.get("notes")),
    )
    adjust_asset(conn, int(source_id), delta=-sent, reason="transfer_out", recorded_at=now)
    adjust_asset(conn, int(target_id), delta=received, reason="transfer_in", recorded_at=now)
    return _row(conn, "transfers", cur.lastrowid)


# ------------------------------------------------------------- redemptions

def compute_cpp(miles_spent: float, cash_paid: float,
                cash_alternative: float | None) -> float | None:
    if cash_alternative is None:
        return None
    if miles_spent <= 0:
        raise WalletError("miles_spent must be positive")
    return round((float(cash_alternative) - float(cash_paid or 0)) * 100.0
                 / float(miles_spent), 4)


def _allocate_redemption(conn, redemption_id: int, program_code: str,
                         miles: float, *, now: datetime | None = None,
                         asset_id: int | None = None) -> None:
    if asset_id is not None:
        candidates = [_row(conn, "assets", asset_id)]
    else:
        candidates = [dict(r) for r in conn.execute(
            "SELECT * FROM assets WHERE program_code=? AND kind IN ('miles','points')"
            " AND amount>0 AND (expires_on IS NULL OR expires_on>=?)"
            " ORDER BY COALESCE(expires_on,'9999'),id",
            (program_code, (now or utcnow()).date().isoformat()),
        )]
    if asset_id is not None and _program_code(candidates[0].get("program_code")) != program_code:
        raise WalletError("asset does not match redemption program")
    if sum(float(a["amount"]) for a in candidates) + 1e-9 < miles:
        raise WalletError(f"{program_code} balance is short by "
                          f"{miles - sum(float(a['amount']) for a in candidates):g}")
    remaining = miles
    for asset in candidates:
        used = min(float(asset["amount"]), remaining)
        if used <= 0:
            continue
        adjust_asset(conn, asset["id"], delta=-used, reason="redemption",
                     related_redemption_id=redemption_id, recorded_at=now)
        conn.execute(
            "INSERT INTO redemption_asset_allocations (redemption_id,asset_id,amount)"
            " VALUES (?,?,?)", (redemption_id, asset["id"], used),
        )
        remaining -= used
        if remaining <= 1e-9:
            break


def create_redemption(conn, payload: dict[str, Any], *, now: datetime | None = None) -> dict:
    program = _program_code(payload.get("program_code"))
    miles = float(payload.get("miles_spent") or 0)
    cash_paid = float(payload.get("cash_paid") or 0)
    alternative = payload.get("cash_alternative")
    description = str(payload.get("description") or "").strip()
    if not program or miles <= 0 or not description:
        raise WalletError("program_code, positive miles_spent, and description are required")
    cpp = compute_cpp(miles, cash_paid, alternative)
    deduct = bool(payload.get("deduct_balance", True))
    cur = conn.execute(
        "INSERT INTO redemptions (redeemed_on,program_code,miles_spent,cash_paid,"
        "cash_alternative,cpp,balance_deducted,description,booking_id,transfer_id,notes)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (str(payload.get("redeemed_on") or (now or utcnow()).date().isoformat()), program,
         miles, cash_paid, alternative, cpp, int(deduct), description,
         payload.get("booking_id"), payload.get("transfer_id"), payload.get("notes")),
    )
    if deduct:
        _allocate_redemption(conn, cur.lastrowid, program, miles, now=now,
                             asset_id=payload.get("asset_id"))
    return redemption_detail(conn, cur.lastrowid)


def _reverse_redemption(conn, redemption_id: int, *, now: datetime | None = None) -> None:
    for allocation in conn.execute(
        "SELECT asset_id,amount FROM redemption_asset_allocations WHERE redemption_id=?",
        (redemption_id,),
    ).fetchall():
        adjust_asset(conn, allocation["asset_id"], delta=float(allocation["amount"]),
                     reason="redemption", related_redemption_id=redemption_id,
                     recorded_at=now)
    conn.execute("DELETE FROM redemption_asset_allocations WHERE redemption_id=?",
                 (redemption_id,))


def update_redemption(conn, redemption_id: int, payload: dict[str, Any], *,
                      now: datetime | None = None) -> dict:
    old = _row(conn, "redemptions", redemption_id)
    _reverse_redemption(conn, redemption_id, now=now)
    merged = {**old, **payload}
    program = _program_code(merged.get("program_code"))
    miles = float(merged.get("miles_spent") or 0)
    cash_paid = float(merged.get("cash_paid") or 0)
    alternative = merged.get("cash_alternative")
    description = str(merged.get("description") or "").strip()
    if not program or miles <= 0 or not description:
        raise WalletError("program_code, positive miles_spent, and description are required")
    deduct = bool(merged.get("deduct_balance", merged.get("balance_deducted", True)))
    cpp = compute_cpp(miles, cash_paid, alternative)
    conn.execute(
        "UPDATE redemptions SET redeemed_on=?,program_code=?,miles_spent=?,cash_paid=?,"
        "cash_alternative=?,cpp=?,balance_deducted=?,description=?,booking_id=?,"
        "transfer_id=?,notes=? WHERE id=?",
        (merged["redeemed_on"], program, miles, cash_paid, alternative, cpp, int(deduct),
         description, merged.get("booking_id"), merged.get("transfer_id"),
         merged.get("notes"), redemption_id),
    )
    if deduct:
        _allocate_redemption(conn, redemption_id, program, miles, now=now,
                             asset_id=payload.get("asset_id"))
    return redemption_detail(conn, redemption_id)


def delete_redemption(conn, redemption_id: int, *, now: datetime | None = None) -> None:
    _row(conn, "redemptions", redemption_id)
    _reverse_redemption(conn, redemption_id, now=now)
    conn.execute("DELETE FROM redemptions WHERE id=?", (redemption_id,))


def redemption_detail(conn, redemption_id: int) -> dict:
    row = _row(conn, "redemptions", redemption_id)
    row["allocations"] = [dict(r) for r in conn.execute(
        "SELECT asset_id,amount FROM redemption_asset_allocations WHERE redemption_id=?"
        " ORDER BY asset_id", (redemption_id,),
    )]
    return row


def redemption_statistics(conn) -> dict:
    out: dict[str, Any] = {}
    programs = [r[0] for r in conn.execute(
        "SELECT DISTINCT program_code FROM redemptions ORDER BY program_code")]
    for program in programs:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM redemptions WHERE program_code=? ORDER BY redeemed_on,id",
            (program,),
        )]
        known = [r for r in rows if r["cpp"] is not None]
        count = len(rows)
        median = (round(statistics.median(float(r["cpp"]) for r in known), 4)
                  if len(known) >= 3 else None)
        best = max(known, key=lambda r: r["cpp"]) if known else None
        worst = min(known, key=lambda r: r["cpp"]) if known else None
        lifetime = sum(max(0.0, float(r["cash_alternative"]) - float(r["cash_paid"] or 0))
                       for r in rows if r["cash_alternative"] is not None)
        out[program] = {
            "count": count, "known_cpp_count": len(known), "median_cpp": median,
            "median_available": len(known) >= 3,
            "threshold_basis": "personal" if len(known) >= 5 else "generic",
            "best": ({"cpp": best["cpp"], "redeemed_on": best["redeemed_on"],
                      "description": best["description"]} if best else None),
            "worst": ({"cpp": worst["cpp"], "redeemed_on": worst["redeemed_on"],
                       "description": worst["description"]} if worst else None),
            "lifetime_value_extracted": round(lifetime, 2),
        }
    return out


# --------------------------------------------------------------------- cards

def _period_end(start: date, period: str) -> date:
    if period not in PERIOD_MONTHS:
        raise WalletError(f"invalid credit period: {period}")
    return add_months(start, PERIOD_MONTHS[period]) - timedelta(days=1)


def reset_credit_periods(conn, *, as_of: date | None = None,
                         now: datetime | None = None) -> int:
    as_of = as_of or date.today()
    count = 0
    for record in conn.execute(
        "SELECT * FROM card_credits WHERE auto_reset=1 ORDER BY id"
    ).fetchall():
        credit = dict(record)
        start = _as_date(credit["period_start"])
        used = float(credit["used_amount"] or 0)
        months = PERIOD_MONTHS.get(credit["period"])
        if not months:
            continue
        while add_months(start, months) <= as_of:
            next_start = add_months(start, months)
            conn.execute(
                "INSERT OR IGNORE INTO card_credit_history (card_credit_id,card_id,label,"
                "amount,period,period_start,period_end,used_amount,archived_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (credit["id"], credit["card_id"], credit["label"], credit["amount"],
                 credit["period"], start.isoformat(), (next_start - timedelta(days=1)).isoformat(),
                 used, _iso_now(now)),
            )
            count += 1
            start, used = next_start, 0.0
        if start.isoformat() != credit["period_start"]:
            conn.execute("UPDATE card_credits SET period_start=?,used_amount=0 WHERE id=?",
                         (start.isoformat(), credit["id"]))
    return count


def create_card(conn, payload: dict[str, Any]) -> dict:
    issuer = str(payload.get("issuer") or "").strip()
    name = str(payload.get("name") or "").strip()
    if not issuer or not name:
        raise WalletError("issuer and name are required")
    cur = conn.execute(
        "INSERT INTO cards (issuer,name,earns_program_code,opened_on,annual_fee,renews_on,"
        "status,welcome_bonus_amount,welcome_bonus_spend,welcome_bonus_deadline,"
        "welcome_bonus_progress,notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (issuer, name, _program_code(payload.get("earns_program_code")) or None,
         payload.get("opened_on"), payload.get("annual_fee"), payload.get("renews_on"),
         payload.get("status", "open"), payload.get("welcome_bonus_amount"),
         payload.get("welcome_bonus_spend"), payload.get("welcome_bonus_deadline"),
         payload.get("welcome_bonus_progress", 0), payload.get("notes")),
    )
    return card_detail(conn, cur.lastrowid)


def update_card(conn, card_id: int, patch: dict[str, Any]) -> dict:
    _row(conn, "cards", card_id)
    allowed = {"issuer", "name", "earns_program_code", "opened_on", "annual_fee",
               "renews_on", "status", "welcome_bonus_amount", "welcome_bonus_spend",
               "welcome_bonus_deadline", "welcome_bonus_progress", "notes"}
    values = {k: v for k, v in patch.items() if k in allowed}
    for key in ("issuer", "name"):
        if key in values and not str(values[key] or "").strip():
            raise WalletError(f"{key} cannot be empty")
    if "earns_program_code" in values:
        values["earns_program_code"] = _program_code(values["earns_program_code"]) or None
    if values:
        conn.execute("UPDATE cards SET " + ",".join(f"{k}=?" for k in values)
                     + " WHERE id=?", (*values.values(), card_id))
    return card_detail(conn, card_id)


def delete_card(conn, card_id: int) -> None:
    _row(conn, "cards", card_id)
    conn.execute("DELETE FROM card_credits WHERE card_id=?", (card_id,))
    conn.execute("DELETE FROM cards WHERE id=?", (card_id,))


def create_credit(conn, card_id: int, payload: dict[str, Any]) -> dict:
    _row(conn, "cards", card_id)
    label = str(payload.get("label") or "").strip()
    period = str(payload.get("period") or "").strip().lower()
    amount = float(payload.get("amount") or 0)
    if not label or period not in PERIOD_MONTHS or amount <= 0:
        raise WalletError("label, positive amount, and a valid period are required")
    start = _as_date(payload.get("period_start") or date.today()).isoformat()
    used = float(payload.get("used_amount") or 0)
    if used < 0 or used > amount:
        raise WalletError("used_amount must be between zero and the credit amount")
    cur = conn.execute(
        "INSERT INTO card_credits (card_id,label,amount,period,period_start,used_amount,auto_reset)"
        " VALUES (?,?,?,?,?,?,?)", (card_id, label, amount, period, start, used,
                                     int(bool(payload.get("auto_reset", True)))),
    )
    return credit_detail(conn, cur.lastrowid)


def update_credit(conn, credit_id: int, patch: dict[str, Any]) -> dict:
    old = _row(conn, "card_credits", credit_id)
    allowed = {"label", "amount", "period", "period_start", "used_amount", "auto_reset"}
    values = {k: v for k, v in patch.items() if k in allowed}
    merged = {**old, **values}
    if not str(merged.get("label") or "").strip() or not merged.get("period") \
            or merged.get("amount") is None or merged.get("used_amount") is None:
        raise WalletError("credit label, period, amount, and used_amount cannot be null")
    if merged["period"] not in PERIOD_MONTHS:
        raise WalletError("invalid credit period")
    if float(merged["used_amount"] or 0) < 0 or float(merged["used_amount"] or 0) > float(merged["amount"]):
        raise WalletError("used_amount must be between zero and the credit amount")
    if "period_start" in values:
        values["period_start"] = _as_date(values["period_start"]).isoformat()
    if "auto_reset" in values:
        values["auto_reset"] = int(bool(values["auto_reset"]))
    if values:
        conn.execute("UPDATE card_credits SET " + ",".join(f"{k}=?" for k in values)
                     + " WHERE id=?", (*values.values(), credit_id))
    return credit_detail(conn, credit_id)


def use_credit(conn, credit_id: int, amount: float, *, as_of: date | None = None) -> dict:
    reset_credit_periods(conn, as_of=as_of)
    credit = _row(conn, "card_credits", credit_id)
    new_used = float(credit["used_amount"] or 0) + float(amount)
    if amount <= 0 or new_used > float(credit["amount"]) + 1e-9:
        raise WalletError("credit use must be positive and cannot exceed the period amount")
    conn.execute("UPDATE card_credits SET used_amount=? WHERE id=?", (new_used, credit_id))
    return credit_detail(conn, credit_id)


def delete_credit(conn, credit_id: int) -> None:
    _row(conn, "card_credits", credit_id)
    conn.execute("DELETE FROM card_credits WHERE id=?", (credit_id,))


def credit_detail(conn, credit_id: int) -> dict:
    credit = _row(conn, "card_credits", credit_id)
    start = _as_date(credit["period_start"])
    credit["period_end"] = _period_end(start, credit["period"]).isoformat()
    credit["remaining"] = round(float(credit["amount"]) - float(credit["used_amount"] or 0), 2)
    credit["history"] = [dict(r) for r in conn.execute(
        "SELECT * FROM card_credit_history WHERE card_credit_id=? ORDER BY period_start DESC",
        (credit_id,),
    )]
    return credit


def _next_renewal(raw: str | None, as_of: date) -> date | None:
    renewal = _as_date(raw)
    if not renewal:
        return None
    while renewal < as_of:
        renewal = add_months(renewal, 12)
    return renewal


def card_detail(conn, card_id: int, *, as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    card = _row(conn, "cards", card_id)
    credits = [credit_detail(conn, r["id"]) for r in conn.execute(
        "SELECT id FROM card_credits WHERE card_id=? ORDER BY id", (card_id,))]
    cutoff = add_months(as_of, -12).isoformat()
    archived_used = conn.execute(
        "SELECT COALESCE(SUM(used_amount),0) FROM card_credit_history"
        " WHERE card_id=? AND period_end>=?", (card_id, cutoff),
    ).fetchone()[0]
    current_used = sum(float(c["used_amount"] or 0)
                       for c in credits if c["period_end"] >= cutoff)
    trailing = float(archived_used or 0) + current_used
    renewal = _next_renewal(card.get("renews_on"), as_of)
    renewal_days = (renewal - as_of).days if renewal else None
    alert = ("30_day" if renewal_days is not None and renewal_days <= 30
             else "60_day" if renewal_days is not None and renewal_days <= 60 else None)
    deadline = _as_date(card.get("welcome_bonus_deadline"))
    spend_remaining = max(0.0, float(card.get("welcome_bonus_spend") or 0)
                          - float(card.get("welcome_bonus_progress") or 0))
    days_bonus = max(0, (deadline - as_of).days) if deadline else None
    daily = (round(spend_remaining / max(days_bonus, 1), 2)
             if deadline and spend_remaining else 0.0 if deadline else None)
    card.update({
        "credits": credits, "credits_used_trailing_12m": round(trailing, 2),
        "net_annual_cost": round(float(card.get("annual_fee") or 0) - trailing, 2),
        "net_annual_cost_basis": "annual fee minus trailing-12-month credits used",
        "next_renewal": renewal.isoformat() if renewal else None,
        "renewal_days": renewal_days, "renewal_alert": alert,
        "welcome_spend_remaining": round(spend_remaining, 2),
        "welcome_days_remaining": days_bonus,
        "welcome_required_daily_spend": daily,
        "welcome_deadline_passed": bool(deadline and deadline < as_of and spend_remaining > 0),
    })
    return card


def list_cards(conn, *, as_of: date | None = None) -> list[dict]:
    as_of = as_of or date.today()
    reset_credit_periods(conn, as_of=as_of)
    return [card_detail(conn, r["id"], as_of=as_of) for r in conn.execute(
        "SELECT id FROM cards ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END,"
        " COALESCE(renews_on,'9999'),id")]


# -------------------------------------------------------------- status / value

def _target_from_settings() -> dict | None:
    values = config.load_settings().get("status", {})
    if not values:
        return None
    return {
        "id": None, "program": values.get("program", "united"),
        "tier": values.get("tier", "1K"),
        "qualification_year": values.get("qualification_year", date.today().year),
        "qualification_ends": values.get("qualification_ends"),
        "pqp_required": values.get("pqp_required"),
        "pqf_required": values.get("pqf_required"),
        "pqp_only_required": values.get("pqp_only_required"),
        "current_pqp": values.get("pqp_current"),
        "current_pqf": values.get("pqf_current"),
        "source": "settings",
    }


def get_status_target(conn) -> dict | None:
    row = conn.execute("SELECT * FROM status_targets ORDER BY id DESC LIMIT 1").fetchone()
    if row:
        return {**dict(row), "source": "database"}
    return _target_from_settings()


def set_status_target(conn, payload: dict[str, Any]) -> dict:
    program = _program_code(payload.get("program") or "united")
    tier = str(payload.get("tier") or "").strip()
    if not tier:
        raise WalletError("tier is required")
    conn.execute("DELETE FROM status_targets")
    cur = conn.execute(
        "INSERT INTO status_targets (program,tier,qualification_year,qualification_ends,"
        "pqp_required,pqf_required,pqp_only_required,current_pqp,current_pqf)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (program, tier, payload.get("qualification_year") or date.today().year,
         payload.get("qualification_ends"), payload.get("pqp_required"),
         payload.get("pqf_required"), payload.get("pqp_only_required"),
         payload.get("current_pqp"), payload.get("current_pqf")),
    )
    return _row(conn, "status_targets", cur.lastrowid)


def _projected_pqp(conn, as_of: date) -> dict:
    projected = 0.0
    partner: list[dict] = []
    for booking in conn.execute("SELECT * FROM bookings WHERE total_paid IS NOT NULL"):
        segments = [dict(s) for s in conn.execute(
            "SELECT * FROM segments WHERE booking_id=? AND departure_date>=? ORDER BY seq",
            (booking["id"], as_of.isoformat()),
        )]
        ua = [s for s in segments if not s.get("operating_carrier")
              or s["operating_carrier"].strip().upper() == "UA"]
        distances = {s["id"]: refdata.distance_km(conn, s["origin"], s["destination"])
                     or 1.0 for s in ua}
        total_distance = sum(distances.values()) or 0
        if total_distance:
            projected += float(booking["total_paid"]) * 0.9
        for segment in segments:
            carrier = (segment.get("operating_carrier") or "UA").strip().upper()
            if carrier != "UA":
                partner.append({
                    "segment_id": segment["id"], "flight_number": segment["flight_number"],
                    "carrier": carrier,
                    "note": "partner segment earns by fare-class formula; PQP is reduced or unknown",
                })
    return {
        "estimated_pqp": round(projected),
        "basis": "estimate: roughly 90% of paid fare allocated to future UA-operated segments by distance",
        "partner_segments": partner,
    }


def status_progress(conn, *, as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    target = get_status_target(conn)
    if not target:
        return {"target": None, "state": "not_configured"}
    pqp = target.get("current_pqp")
    pqf = target.get("current_pqf")
    if pqp is None:
        pqp = conn.execute("SELECT COALESCE(SUM(amount),0) FROM assets WHERE kind='pqp'").fetchone()[0]
    if pqf is None:
        pqf = conn.execute("SELECT COALESCE(SUM(amount),0) FROM assets WHERE kind='pqf'").fetchone()[0]
    pqp, pqf = int(pqp or 0), int(pqf or 0)
    end = (_as_date(target.get("qualification_ends"))
           or date(int(target.get("qualification_year") or as_of.year), 12, 31))
    days = max(0, (end - as_of).days)
    months = max(days / 30.44, 0.01)
    a_pqp_gap = max(0, int(target.get("pqp_required") or 0) - pqp)
    a_pqf_gap = max(0, int(target.get("pqf_required") or 0) - pqf)
    a_pqf_rate = a_pqf_gap / months
    path_a_exists = target.get("pqp_required") is not None and target.get("pqf_required") is not None
    a_reachable = bool(path_a_exists and (a_pqp_gap == 0 or days > 0)
                       and a_pqf_rate <= MAX_PQF_PER_MONTH)
    b_gap = max(0, int(target.get("pqp_only_required") or 0) - pqp)
    path_b_exists = target.get("pqp_only_required") is not None
    b_reachable = bool(path_b_exists and (b_gap == 0 or days > 0))
    path_a = {
        "name": "A", "requirements": "PQP and PQF", "pqp_gap": a_pqp_gap,
        "pqf_gap": a_pqf_gap, "required_pqp_per_month": round(a_pqp_gap / months),
        "required_pqf_per_month": round(a_pqf_rate, 2), "reachable": a_reachable,
    }
    path_b = {
        "name": "B", "requirements": "PQP only", "pqp_gap": b_gap,
        "pqf_gap": 0, "required_pqp_per_month": round(b_gap / months),
        "required_pqf_per_month": 0, "reachable": b_reachable,
    }
    if a_reachable:
        surfaced, reason = path_a, None
    elif path_b_exists:
        surfaced = path_b
        reason = (f"Path A needs {a_pqf_gap} more flight"
                  f"{'s' if a_pqf_gap != 1 else ''} — not reachable. "
                  "Showing the points-only path." if path_a_exists and a_pqf_gap else None)
    else:
        surfaced, reason = path_a, None
    projection = _projected_pqp(conn, as_of)
    projected_gap = max(0, surfaced["pqp_gap"] - projection["estimated_pqp"])
    return {
        "target": target, "current_pqp": pqp, "current_pqf": pqf,
        "qualification_ends": end.isoformat(), "days_remaining": days,
        "months_remaining": round(months, 1), "paths": {"A": path_a, "B": path_b},
        "surfaced_path": surfaced["name"], "surfaced_pqp_gap": surfaced["pqp_gap"],
        "reason": reason, "projected": projection,
        "required_pqp_per_month_after_booked": round(projected_gap / months),
    }


def net_position(conn, *, as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    refresh_all_non_replenishable(conn, as_of=as_of)
    stats = redemption_statistics(conn)
    default_cpp = float(config.load_settings().get("valuation", {}).get("default_cpp", 1.5))
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM assets WHERE expires_on IS NULL OR expires_on>=?",
        (as_of.isoformat(),),
    )]
    by_program: dict[str, dict[str, Any]] = {}
    total = at_risk = non_replenishable = 0.0
    for asset in rows:
        program = _program_code(asset.get("program_code"))
        kind = asset["kind"]
        amount = float(asset["amount"])
        if kind in STATUS_KINDS:
            value, basis = 0.0, "not valued"
        elif kind in CASH_KINDS or str(asset.get("unit", "")).lower() in {"usd", "dollars"}:
            value, basis = amount, "face value"
        else:
            personal = stats.get(program, {}).get("median_cpp")
            cpp = float(personal if personal is not None else default_cpp)
            value = amount * cpp / 100.0
            basis = (f"personal median {cpp:g} cpp" if personal is not None
                     else f"default {cpp:g} cpp")
        total += value
        days = ((_as_date(asset.get("expires_on")) - as_of).days
                if asset.get("expires_on") else None)
        if days is not None and days <= 90:
            at_risk += value
        if asset.get("non_replenishable"):
            non_replenishable += value
        entry = by_program.setdefault(program or kind, {
            "program_code": program or kind, "amount": 0.0, "value_usd": 0.0,
            "basis": basis,
        })
        entry["amount"] += amount
        entry["value_usd"] += value
        if entry["basis"] != basis:
            entry["basis"] = "mixed valuation basis"
    for row in by_program.values():
        row["amount"] = round(row["amount"], 2)
        row["value_usd"] = round(row["value_usd"], 2)
    return {
        "total_value_usd": round(total, 2),
        "at_risk_90_days_usd": round(at_risk, 2),
        "non_replenishable_usd": round(non_replenishable, 2),
        "programs": sorted(by_program.values(), key=lambda r: r["program_code"]),
    }


def record_upgrade_state(conn, segment_id: int, state: str, *,
                         target_class: str | None = None,
                         pluspoints_cost: int | None = None,
                         seats: int | None = None, balance: float | None = None,
                         now: datetime | None = None) -> bool:
    """Append an F4 change row only when the material derived state flips."""
    _row(conn, "segments", segment_id)
    prior = conn.execute(
        "SELECT state,target_class,pluspoints_cost,seats,balance FROM upgrade_state_history"
        " WHERE segment_id=? ORDER BY id DESC LIMIT 1", (segment_id,),
    ).fetchone()
    current = (state, target_class, pluspoints_cost, seats, balance)
    if prior and tuple(prior) == current:
        return False
    conn.execute(
        "UPDATE segments SET upgrade_target_class=?,upgrade_eligible=?,"
        "upgrade_pluspoints_cost=? WHERE id=?",
        (target_class, int(pluspoints_cost is not None), pluspoints_cost, segment_id),
    )
    conn.execute(
        "INSERT INTO upgrade_state_history (segment_id,state,target_class,pluspoints_cost,"
        "seats,balance,recorded_at) VALUES (?,?,?,?,?,?,?)",
        (segment_id, *current, _iso_now(now)),
    )
    return True


def wallet_summary(conn, *, as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    reset_credit_periods(conn, as_of=as_of)
    assets = list_assets(conn, as_of=as_of)
    redemptions = [dict(r) for r in conn.execute(
        "SELECT * FROM redemptions ORDER BY redeemed_on DESC,id DESC")]
    expiring = [a for a in assets["assets"]
                if a["days_to_expiry"] is not None and a["days_to_expiry"] <= 90]
    pluspoints = sum(float(a["amount"]) for a in assets["assets"]
                     if a["kind"] == "pluspoints")
    return {
        **assets, "expiring_under_90_days": expiring,
        "pluspoints_balance": pluspoints,
        "net_position": net_position(conn, as_of=as_of),
        "status": status_progress(conn, as_of=as_of),
        "cards": list_cards(conn, as_of=as_of),
        "redemptions": redemptions,
        "redemption_statistics": redemption_statistics(conn),
    }
