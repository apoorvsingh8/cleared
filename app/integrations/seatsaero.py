"""Async Seats.aero Partner API client.

Transport concerns stay here: authentication, SQLite caching, quota backoff,
retry policy, logging, pagination, and response-envelope tolerance.  Award
normalisation and persistence live in :mod:`app.integrations.awards`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from app import storage
import logging
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Mapping
from urllib.parse import urlencode

import httpx

from .schema import ensure_schema


BASE_URL = "https://seats.aero/partnerapi"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
UNKNOWN_TAX_SOURCES = frozenset({"turkish", "singapore"})
REMAINING_HEADERS = (
    "x-ratelimit-remaining",
    "x-ratelimit-remaining-requests",
    "x-ratelimit-remaining-day",
    "x-rate-limit-remaining",
    "remaining-calls",
)

# The provider's daily pool refreshes at UTC midnight; 00:05 adds slack for
# clock skew. Both the quota backoff and the solve-result cache (D1: cache
# and quota expire together) key their day boundary off this one constant.
QUOTA_RESET_UTC_HOUR = 0
QUOTA_RESET_UTC_MINUTE = 5


class SeatsAeroDisabled(RuntimeError):
    """The local API key is empty; CSV-backed functionality remains usable."""


class QuotaBackoff(RuntimeError):
    """A deliberate local pause before the remote daily limit is exhausted."""

    def __init__(self, remaining: int | None, backoff_until: str | None):
        self.remaining = remaining
        self.backoff_until = backoff_until
        super().__init__(
            f"Seats.aero quota low: {remaining if remaining is not None else 'unknown'} "
            f"calls remaining; paused until {backoff_until or 'quota reset'}"
        )


@dataclass(frozen=True)
class PageResult:
    data: Any
    headers: Mapping[str, str]
    cache_hit: bool
    endpoint: str
    params: Mapping[str, str]


@dataclass(frozen=True)
class PaginatedResult:
    """A paginated fetch AND its outcome (v1.6 contract).

    `status` is the load-bearing field: "searched" means every page the
    provider offered was fetched — the ONLY state whose empty `items` may
    be read as "none exists". "partial" keeps everything fetched before a
    mid-pagination interruption (a later page's quota backoff must never
    discard pages already paid for). Callers that need skip/failed states
    layer them on top; this type never leaves with data silently dropped.
    """

    items: list[dict[str, Any]]
    pages: int
    network_calls: int
    cache_hits: int
    status: str = "searched"          # "searched" | "partial"
    reason: str | None = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).astimezone(timezone.utc)


def _normalise_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, set, frozenset)):
        return ",".join(str(v) for v in value)
    return str(value)


def canonical_params(params: Mapping[str, Any] | None) -> dict[str, str]:
    """Return the complete, deterministic parameter set used for caching."""

    return {
        str(key): _normalise_value(value)
        for key, value in sorted((params or {}).items(), key=lambda pair: str(pair[0]))
        if value is not None and value != ""
    }


def canonical_cache_key(endpoint: str, params: Mapping[str, Any] | None) -> str:
    normal = canonical_params(params)
    query = urlencode(sorted(normal.items()))
    material = f"GET\n{endpoint.lstrip('/')}\n{query}".encode()
    return hashlib.sha256(material).hexdigest()


def response_items(payload: Any) -> list[dict[str, Any]]:
    """Extract result rows from known and case-varied Seats.aero envelopes."""

    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    keys = (
        "data", "Data", "results", "Results", "availability", "Availability",
        "routes", "Routes", "destinations", "Destinations", "items", "Items",
    )
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            nested = response_items(value)
            if nested:
                return nested
    # A trips response can be a single object rather than an envelope.
    if any(key in payload for key in ("ID", "Id", "id", "OriginAirport", "Route")):
        return [payload]
    return []


def response_has_more(payload: Any) -> bool | None:
    """The provider's own "are there more pages" signal; None when absent.

    Both /search and /availability carry `hasMore` (verified on live cached
    responses, v1.6). Seats.aero also returns a `cursor` on the FINAL page,
    so cursor presence is NOT a continuation signal — keying on it caused a
    guaranteed wasted page-2 call per search (v1.6 defect 2)."""
    if not isinstance(payload, dict):
        return None
    for key in ("hasMore", "HasMore", "has_more"):
        if key in payload and payload[key] is not None:
            return bool(payload[key])
    return None


def response_cursor(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return None
    for key in ("cursor", "Cursor", "next_cursor", "NextCursor", "nextCursor"):
        if key in payload and payload[key] not in (None, ""):
            return payload[key]
    for key in ("meta", "Meta", "pagination", "Pagination"):
        nested = payload.get(key)
        found = response_cursor(nested)
        if found is not None:
            return found
    return None


def _remaining_from_headers(headers: Mapping[str, str]) -> int | None:
    lowered = {str(k).lower(): v for k, v in headers.items()}
    for key in REMAINING_HEADERS:
        raw = lowered.get(key)
        if raw is None:
            continue
        try:
            return int(float(str(raw).strip()))
        except ValueError:
            continue
    return None


def _api_logger(path: Path) -> logging.Logger:
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("cleared.seatsaero")
    logger.setLevel(logging.INFO)
    resolved = path.resolve()
    if not any(
        isinstance(handler, logging.FileHandler)
        and Path(handler.baseFilename).resolve() == resolved
        for handler in logger.handlers
    ):
        from logging.handlers import RotatingFileHandler
        handler = RotatingFileHandler(resolved, maxBytes=2**20, backupCount=2)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    return logger


class SeatsAeroClient:
    """One shared async HTTP client plus a durable per-request SQLite cache."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        api_key: str = "",
        base_url: str = BASE_URL,
        cache_ttl_hours: float = 6,
        backoff_below_remaining: int = 50,
        daily_quota: int = 1000,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = utc_now,
        log_path: str | Path | None = None,
    ):
        self.db_path = Path(db_path)
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.cache_ttl = timedelta(hours=cache_ttl_hours)
        self.backoff_below_remaining = int(backoff_below_remaining)
        self.daily_quota = int(daily_quota)
        self._sleep = sleep
        self._now = now
        # seats.aero sits behind Cloudflare, which rejects httpx's default
        # "python-httpx/x.y" agent with a 403 error 1010 (browser-integrity
        # block, not an auth failure) before the request ever reaches the API.
        # A normal browser agent is the whole difference between 403 and 200.
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if self.api_key:
            headers["Partner-Authorization"] = self.api_key
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=httpx.Timeout(30.0),
            transport=transport,
        )
        self.log = _api_logger(Path(log_path) if log_path else self.db_path.parent / "api.log")
        self.network_calls = 0
        # v1.6 pre-flight: while a deferral context is open, headers record
        # remaining/observed_at but backoff arming waits for .apply()
        self._defer_arming = False
        self._deferred_remaining: int | None = None
        self._prepare_schema()

    @classmethod
    def from_settings(
        cls,
        db_path: str | Path,
        settings: Mapping[str, Any],
        **kwargs: Any,
    ) -> "SeatsAeroClient":
        cfg = dict(settings.get("seatsaero", {}))
        key = os.environ.get("CLEARED_SEATSAERO_KEY", "").strip() or str(
            cfg.get("api_key", "")
        ).strip()
        return cls(
            db_path,
            api_key=key,
            base_url=str(cfg.get("base_url", BASE_URL)),
            cache_ttl_hours=float(cfg.get("cache_ttl_hours", 6)),
            backoff_below_remaining=int(cfg.get("backoff_below_remaining", 50)),
            daily_quota=int(cfg.get("daily_quota", 1000)),
            **kwargs,
        )

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    async def aclose(self) -> None:
        await self._http.aclose()

    def _connect(self) -> sqlite3.Connection:
        # Reuse the application's bounded pool.  Besides avoiding one raw
        # connection per cache lookup, this applies WAL/NORMAL/cache/temp/mmap
        # pragmas consistently with every other reader and writer.
        from app import db
        return db.pooled_connection(self.db_path)

    def _prepare_schema(self) -> None:
        conn = self._connect()
        try:
            ensure_schema(conn)
        finally:
            conn.close()

    def quota_state(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT remaining, observed_at, backoff_until "
                "FROM seatsaero_quota_state WHERE singleton=1"
            ).fetchone()
            return dict(row) if row else {
                "remaining": None, "observed_at": None, "backoff_until": None
            }
        finally:
            conn.close()

    def _count_call(self) -> None:
        day = self._now().date().isoformat()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO seatsaero_daily_usage(day,calls) VALUES (?,1) "
                "ON CONFLICT(day) DO UPDATE SET calls=calls+1", (day,))
            conn.commit()
        finally:
            conn.close()

    def quota_status(self) -> dict[str, Any]:
        """{used, limit} for the UI's sync popover (§3 quota meter).

        `used` is the local per-UTC-day network-call count, cross-checked
        against the rate-limit header when one was observed today; the
        larger (more conservative) of the two wins.
        """
        day = self._now().date().isoformat()
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT calls FROM seatsaero_daily_usage WHERE day=?", (day,)
            ).fetchone()
        finally:
            conn.close()
        used = int(row["calls"]) if row else 0
        state = self.quota_state()
        remaining = state.get("remaining")
        observed = _parse_iso(state.get("observed_at"))
        if remaining is not None and observed and observed.date().isoformat() == day:
            used = max(used, self.daily_quota - int(remaining))
        return {
            "used": used,
            "limit": self.daily_quota,
            "remaining": max(0, self.daily_quota - used),
            "header_remaining": remaining,
            # When the last provider response predates today's local calls the
            # stamp is older than the count — the error is in the stale
            # direction, never the live one.
            "observed_at": state.get("observed_at"),
            "backoff_until": state.get("backoff_until"),
        }

    def status(self) -> dict[str, Any]:
        quota = self.quota_state()
        return {
            "enabled": self.enabled,
            "message": (
                "Seats.aero API ready."
                if self.enabled
                else "Seats.aero API disabled. Add [seatsaero] api_key in Settings; CSV data remains available."
            ),
            # Masked last-4 only — the full key never leaves this process.
            "key_last4": self.api_key[-4:] if self.enabled else None,
            "key_source": ("env" if os.environ.get("CLEARED_SEATSAERO_KEY", "").strip()
                           else "settings" if self.enabled else None),
            "quota": self.quota_status(),
            **quota,
        }

    def _cached(self, endpoint: str, params: Mapping[str, str]) -> PageResult | None:
        key = canonical_cache_key(endpoint, params)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT response_json, response_headers_json, expires_at "
                "FROM seatsaero_api_cache WHERE cache_key=?", (key,)
            ).fetchone()
            if not row or (_parse_iso(row["expires_at"]) or datetime.min.replace(
                    tzinfo=timezone.utc)) <= self._now():
                if row:
                    conn.execute("DELETE FROM seatsaero_api_cache WHERE cache_key=?", (key,))
                    conn.commit()
                return None
            return PageResult(
                data=storage.unpack(row["response_json"]),
                headers=json.loads(row["response_headers_json"]),
                cache_hit=True,
                endpoint=endpoint,
                params=params,
            )
        finally:
            conn.close()

    def _write_cache(
        self,
        endpoint: str,
        params: Mapping[str, str],
        payload: Any,
        headers: Mapping[str, str],
    ) -> None:
        now = self._now()
        conn = self._connect()
        try:
            conn.execute("DELETE FROM seatsaero_api_cache WHERE expires_at <= ?", (_iso(self._now()),))
            conn.execute(
                "INSERT INTO seatsaero_api_cache "
                "(cache_key,endpoint,params_json,response_json,response_headers_json,fetched_at,expires_at) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET "
                "response_json=excluded.response_json,response_headers_json=excluded.response_headers_json,"
                "fetched_at=excluded.fetched_at,expires_at=excluded.expires_at",
                (
                    canonical_cache_key(endpoint, params), endpoint,
                    json.dumps(params, sort_keys=True, separators=(",", ":")),
                    storage.pack(payload),
                    json.dumps(dict(headers), separators=(",", ":")),
                    _iso(now), _iso(now + self.cache_ttl),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def _record_quota(self, remaining: int | None) -> None:
        if remaining is None:
            return
        if self._defer_arming:
            # v1.6 Change 2 (pre-flight ordering): remaining + observed_at
            # are recorded, but backoff ARMING is deferred so the caller can
            # read the header and make its go/no-go decision BEFORE the
            # backoff can poison the very solve the probe exists to clear.
            self._deferred_remaining = remaining
            now = self._now()
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO seatsaero_quota_state "
                    "(singleton,remaining,observed_at,backoff_until) VALUES (1,?,?,NULL) "
                    "ON CONFLICT(singleton) DO UPDATE SET remaining=excluded.remaining,"
                    "observed_at=excluded.observed_at",
                    (remaining, _iso(now)),
                )
                conn.commit()
            finally:
                conn.close()
            return
        self._apply_backoff(remaining)

    def _apply_backoff(self, remaining: int) -> None:
        """The arming half of quota recording — runs immediately in normal
        operation, or via `_ArmingDeferral.apply()` after a pre-flight
        decision (v1.6)."""
        now = self._now()
        backoff_until = None
        if remaining < self.backoff_below_remaining:
            tomorrow = (now + timedelta(days=1)).date()
            backoff_until = datetime(
                tomorrow.year, tomorrow.month, tomorrow.day,
                QUOTA_RESET_UTC_HOUR, QUOTA_RESET_UTC_MINUTE, tzinfo=timezone.utc
            )
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO seatsaero_quota_state "
                "(singleton,remaining,observed_at,backoff_until) VALUES (1,?,?,?) "
                "ON CONFLICT(singleton) DO UPDATE SET remaining=excluded.remaining,"
                "observed_at=excluded.observed_at,backoff_until=excluded.backoff_until",
                (remaining, _iso(now), _iso(backoff_until) if backoff_until else None),
            )
            conn.commit()
        finally:
            conn.close()

    def defer_backoff_arming(self) -> "_ArmingDeferral":
        """v1.6 pre-flight support: inside the returned context, response
        headers still record remaining/observed_at but the backoff cannot
        arm; the caller reads `.remaining`, decides, then calls `.apply()`.
        Read header → decide → arm, in that order, guaranteed."""
        return _ArmingDeferral(self)

    def _check_backoff(self) -> None:
        # v1.6: inside a pre-flight deferral the protection still BEHAVES
        # (a low header stops further pages of the probe itself) — only the
        # durable arming waits for the caller's decision (Change 2). Without
        # this, a probe against an hasMore-chain could paginate unboundedly.
        if (self._defer_arming and self._deferred_remaining is not None
                and self._deferred_remaining < self.backoff_below_remaining):
            raise QuotaBackoff(self._deferred_remaining, None)
        state = self.quota_state()
        until = _parse_iso(state.get("backoff_until"))
        if until and until > self._now():
            raise QuotaBackoff(state.get("remaining"), state.get("backoff_until"))

    async def get_json(
        self,
        endpoint: str,
        params: Mapping[str, Any] | None = None,
        *,
        force_refresh: bool = False,
    ) -> PageResult:
        """GET one response, with the exact cache/retry/quota policy."""

        endpoint = "/" + endpoint.lstrip("/")
        normal = canonical_params(params)
        if not force_refresh:
            cached = self._cached(endpoint, normal)
            if cached:
                self.log.info("endpoint=%s params=%s cache=hit remaining=%s",
                              endpoint, json.dumps(normal, sort_keys=True),
                              self.quota_state().get("remaining"))
                return cached
        if not self.enabled:
            raise SeatsAeroDisabled(
                "Seats.aero API disabled. Add [seatsaero] api_key in Settings; CSV data remains available."
            )
        self._check_backoff()

        response: httpx.Response | None = None
        for attempt in range(2):
            self.network_calls += 1
            self._count_call()
            response = await self._http.get(endpoint, params=normal)
            remaining = _remaining_from_headers(response.headers)
            self._record_quota(remaining)
            self.log.info(
                "endpoint=%s params=%s cache=miss status=%s remaining=%s attempt=%s",
                endpoint, json.dumps(normal, sort_keys=True), response.status_code,
                remaining, attempt + 1,
            )
            if response.status_code >= 500 and attempt == 0:
                await self._sleep(2)
                continue
            # This is deliberately immediate for every 4xx; no retry branch.
            response.raise_for_status()
            break
        assert response is not None
        response.raise_for_status()
        payload = response.json()
        headers = {key.lower(): value for key, value in response.headers.items()}
        self._write_cache(endpoint, normal, payload, headers)
        return PageResult(payload, headers, False, endpoint, normal)

    async def paginate(
        self,
        endpoint: str,
        params: Mapping[str, Any] | None = None,
        *,
        take: int = 1000,
        force_refresh: bool = False,
        max_pages: int = 100,
    ) -> PaginatedResult:
        """Paginate with both cursor and skip, deduplicating on response ``ID``."""

        base = dict(params or {})
        base["take"] = min(1000, max(10, int(base.get("take", take))))
        cursor: Any = None
        skip = int(base.pop("skip", 0) or 0)
        seen_ids: set[str] = set()
        seen_page_keys: set[tuple[str, int]] = set()
        items: list[dict[str, Any]] = []
        cache_hits = 0
        calls_before = self.network_calls
        pages = 0

        status = "searched"
        reason: str | None = None
        while pages < max_pages:
            page_params = dict(base)
            page_params["skip"] = skip
            if cursor is not None:
                page_params["cursor"] = cursor
            page_key = (str(cursor), skip)
            if page_key in seen_page_keys:
                break
            seen_page_keys.add(page_key)
            try:
                result = await self.get_json(
                    endpoint, page_params, force_refresh=force_refresh
                )
            except QuotaBackoff as exc:
                if items:
                    # v1.6 defect 3: a later page's backoff must return the
                    # pages already fetched and paid for, never discard them.
                    status, reason = "partial", str(exc)
                    break
                raise
            pages += 1
            cache_hits += int(result.cache_hit)
            batch = response_items(result.data)
            for item in batch:
                item_id = item.get("ID", item.get("Id", item.get("id")))
                if item_id is not None:
                    identity = str(item_id)
                    if identity in seen_ids:
                        continue
                    seen_ids.add(identity)
                items.append(item)
            has_more = response_has_more(result.data)
            next_cursor = response_cursor(result.data)
            if not batch:
                if has_more is True:
                    # bailing on an empty page to avoid a loop, but the
                    # provider promised more — this fetch is NOT complete
                    status = "partial"
                    reason = "provider returned an empty page while promising more"
                break
            if has_more is False:
                # v1.6 defect 2: the provider says this was the last page.
                # A cursor is present even on final pages — it is an ordering
                # anchor, not a continuation signal.
                break
            if next_cursor is None:
                break
            skip += len(batch)
            # Seats.aero's cursor is the first page's ordering anchor; keep it
            # fixed while skip advances through subsequent pages.
            if cursor is None:
                cursor = next_cursor

        return PaginatedResult(
            items=items,
            pages=pages,
            network_calls=self.network_calls - calls_before,
            cache_hits=cache_hits,
            status=status,
            reason=reason,
        )

    async def search(self, **params: Any) -> PaginatedResult:
        return await self.paginate("/search", params)

    async def availability(self, **params: Any) -> PaginatedResult:
        return await self.paginate("/availability", params)

    async def routes(self, source: str, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        result = await self.get_json("/routes", {"source": source}, force_refresh=force_refresh)
        return response_items(result.data)

    async def destinations(
        self, *, origin_airport: str | None = None,
        destination_airport: str | None = None, force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        if bool(origin_airport) == bool(destination_airport):
            raise ValueError("provide exactly one of origin_airport or destination_airport")
        result = await self.get_json(
            "/destinations",
            {"origin_airport": origin_airport, "destination_airport": destination_airport},
            force_refresh=force_refresh,
        )
        return response_items(result.data)

    async def trips(self, availability_id: str, *, include_filtered: bool = False) -> Any:
        return (await self.get_json(
            f"/trips/{availability_id}", {"include_filtered": include_filtered}
        )).data

    async def verification_calls(self) -> dict[str, Any]:
        """Run the three PRD §5.4 probes exactly once each, bypassing cache."""

        if not self.enabled:
            return {"enabled": False, "message": self.status()["message"], "calls": []}
        calls_before = self.network_calls
        multi = await self.get_json("/search", {
            "origin_airport": "LIS,WAW,ATH", "destination_airport": "SFO",
            "cabins": "business", "take": 1000,
        }, force_refresh=True)
        multi_rows = response_items(multi.data)
        origins = sorted({
            str(row.get("OriginAirport", row.get("origin_airport", row.get("Origin", "")))).upper()
            for row in multi_rows
            if row.get("OriginAirport", row.get("origin_airport", row.get("Origin")))
        })

        turkish = await self.get_json("/search", {
            "origin_airport": "SFO", "destination_airport": "FRA",
            "cabins": "business", "sources": "turkish", "take": 1000,
        }, force_refresh=True)
        turkish_rows = response_items(turkish.data)
        tax_values: list[Any] = []
        for row in turkish_rows:
            for key, value in row.items():
                if "tax" in key.lower():
                    tax_values.append(value)

        destinations = await self.get_json(
            "/destinations", {"destination_airport": "SFO"}, force_refresh=True
        )
        destination_rows = response_items(destinations.data)
        return {
            "enabled": True,
            "network_calls": self.network_calls - calls_before,
            "calls": [
                {
                    "name": "multi_origin",
                    "rows": len(multi_rows), "origins": origins,
                    "more_than_one_origin": len(origins) > 1,
                },
                {
                    "name": "turkish_taxes",
                    "rows": len(turkish_rows), "tax_values": tax_values[:20],
                    "absent_or_zero": not tax_values or all(v in (None, 0, "", "0") for v in tax_values),
                },
                {
                    "name": "destinations_reverse",
                    "rows": len(destination_rows),
                    "sample_keys": sorted(destination_rows[0]) if destination_rows else [],
                },
            ],
        }


def joined_codes(values: Iterable[str]) -> str:
    """Canonical comma list used by all multi-airport/program calls."""

    return ",".join(dict.fromkeys(v.strip().lower() for v in values if v and v.strip()))


class _ArmingDeferral:
    """v1.6 pre-flight ordering (Change 2): read header → decide → arm.

    While open, `_record_quota` stores remaining/observed_at but does NOT
    arm the backoff; `.remaining` exposes the freshest header for the
    go/no-go decision; `.apply()` then runs the real arming path. Exiting
    the context without `.apply()` leaves the pool state recorded but the
    protection un-armed — callers must always apply after deciding."""

    def __init__(self, client: SeatsAeroClient):
        self.client = client

    def __enter__(self) -> "_ArmingDeferral":
        self.client._defer_arming = True
        self.client._deferred_remaining = None
        return self

    def __exit__(self, *exc) -> bool:
        self.client._defer_arming = False
        return False

    @property
    def remaining(self) -> int | None:
        return self.client._deferred_remaining

    def apply(self) -> None:
        if self.client._deferred_remaining is not None:
            self.client._apply_backoff(self.client._deferred_remaining)
