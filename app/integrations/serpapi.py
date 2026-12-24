"""Async SerpApi client: autocomplete, Google Flights, and Flights Deals.

Transport concerns live here — key resolution, caching, the browser
User-Agent, and the two response conventions that differ from Seats.aero:

- **Prices are DOLLARS as returned.** `2095` means $2,095. They are stored
  verbatim; there is no /100 anywhere in this module. (Seats.aero taxes are
  cents and are divided once, in awards.taxes_from_api — the opposite rule.)
- **`deep_search=true` is mandatory on every Flights call** or prices lag
  what Google shows, silently. This client forces it; it cannot be turned off
  by a caller.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from app import storage
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

BASE_URL = "https://serpapi.com/search"
# serpapi.com answered plain curl without a browser agent during the gate
# probe (JSON 401, no Cloudflare 1010), but the Seats.aero incident showed
# that the default python-httpx agent is the first thing an edge blocks.
# Sending a desktop agent costs nothing and removes the failure mode.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

CABIN_TRAVEL_CLASS = {"economy": 1, "premium_plus": 2, "business": 3, "first": 4}

# google_flights sort_by codes. Exposed names only — anything else is ignored
# and the engine's default ("top flights") applies.
SORT_BY = {"price": 2, "departure": 3, "arrival": 4, "duration": 5}

CACHE_TTL_HOURS = {"google_flights_autocomplete": 1.0,
                   "google_flights": 0.25, "google_flights_deals": 0.25,
                   "link": 0.25}

log = logging.getLogger("cleared.serpapi")


class SerpApiDisabled(RuntimeError):
    """No SerpApi key is configured; local and Seats.aero data remain usable."""

    def __init__(self):
        super().__init__(
            "Cash search not configured. Set [serpapi] api_key in Settings "
            "or the CLEARED_SERPAPI_KEY environment variable."
        )


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def resolve_api_key(settings: Mapping[str, Any] | None = None) -> str:
    """Env override first, then settings.toml. Never logged, never returned."""
    env = os.environ.get("CLEARED_SERPAPI_KEY", "").strip()
    if env:
        return env
    cfg = dict((settings or {}).get("serpapi", {}))
    return str(cfg.get("api_key", "")).strip()


def _cache_key(engine: str, params: Mapping[str, Any]) -> str:
    normal = {k: str(v) for k, v in sorted(params.items()) if v not in (None, "")}
    material = f"{engine}\n{urlencode(sorted(normal.items()))}".encode()
    return hashlib.sha256(material).hexdigest()


# Query params safe to show in diagnostics. SerpApi authenticates BY QUERY
# PARAM, so a raw URL is a credential; every error string this client emits
# is built from the redacted form instead — one choke point, nothing
# downstream can leak (v1.5 item 1). Allowlist, not denylist: an unknown
# param masks by default.
SAFE_QUERY_PARAMS = frozenset({
    "engine", "departure_id", "arrival_id", "outbound_date", "return_date",
    "travel_class", "type", "deep_search", "show_hidden", "currency",
    "sort_by", "exclude_basic", "gl", "hl", "q", "include_airlines",
    "no_cache", "async",
})


def redact_url(url: str | httpx.URL) -> str:
    """The URL with every non-allowlisted query param masked as ***."""
    parts = urlsplit(str(url))
    pairs = [(k, v if k in SAFE_QUERY_PARAMS else "***")
             for k, v in parse_qsl(parts.query, keep_blank_values=True)]
    return parts._replace(query=urlencode(pairs, safe="*")).geturl()


def _scrub_secret(text: str, secret: str) -> str:
    """Belt-and-braces: erase a literal secret from free text (e.g. a
    provider error message that echoes the request URL)."""
    return text.replace(secret, "***") if secret else text


class _HttpxRedactingFilter(logging.Filter):
    """httpx logs the FULL request URL at INFO ("HTTP Request: GET …") —
    with SerpApi that URL carries the api_key. Found by v1.5's failure-path
    test; scrubbed here rather than silencing the logger, so http tracing
    stays usable. Denylist of credential-shaped param NAMES — masking a
    non-credential by accident is safe, missing a credential is not."""

    _PATTERN = re.compile(
        r"((?:api_?key|token|secret|password|authorization)=)[^&\s\"']+",
        re.IGNORECASE)

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        scrubbed = self._PATTERN.sub(r"\1***", text)
        if scrubbed != text:
            record.msg = scrubbed
            record.args = ()
        return True


logging.getLogger("httpx").addFilter(_HttpxRedactingFilter())


class SerpApiClient:
    """One shared async HTTP client plus the durable serpapi_cache table."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        api_key: str = "",
        base_url: str = BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        now=utc_now,
    ):
        self.db_path = Path(db_path)
        self.api_key = api_key.strip()
        self.base_url = base_url
        self._now = now
        self._http = httpx.AsyncClient(
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            timeout=httpx.Timeout(45.0),
            transport=transport,
        )
        self.network_calls = 0
        # Identical requests that OVERLAP share one network fetch (v1.4
        # item 4: Refresh + other-currency fired the same forced cash call
        # twice 0.3 s apart). Entries live only while the fetch is in
        # flight — this is request coalescing, never a time-based cache, so
        # a forced refresh issued after completion always fires its own
        # call (decision 73: the nightly re-price never reads a stale fare).
        self._inflight: dict[str, asyncio.Future] = {}

    @classmethod
    def from_settings(cls, db_path: str | Path, settings: Mapping[str, Any],
                      **kwargs: Any) -> "SerpApiClient":
        return cls(db_path, api_key=resolve_api_key(settings), **kwargs)

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    async def aclose(self) -> None:
        await self._http.aclose()

    def _connect(self) -> sqlite3.Connection:
        from app import db
        return db.pooled_connection(self.db_path)

    # ------------------------------------------------------------------ cache

    def _cached(self, engine: str, params: Mapping[str, Any]) -> Any | None:
        key = _cache_key(engine, params)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT response_json, expires_at FROM serpapi_cache WHERE cache_key=?",
                (key,)).fetchone()
            if not row:
                return None
            try:
                expires = datetime.fromisoformat(row["expires_at"])
            except ValueError:
                expires = datetime.min.replace(tzinfo=timezone.utc)
            if expires <= self._now():
                conn.execute("DELETE FROM serpapi_cache WHERE cache_key=?", (key,))
                conn.commit()
                return None
            return storage.unpack(row["response_json"])
        finally:
            conn.close()

    def _write_cache(self, engine: str, params: Mapping[str, Any], payload: Any) -> None:
        ttl = timedelta(hours=CACHE_TTL_HOURS.get(engine, 0.25))
        now = self._now()
        # The key never enters the cache: params are canonicalised without it.
        stored = {k: str(v) for k, v in sorted(params.items())
                  if k != "api_key" and v not in (None, "")}
        conn = self._connect()
        try:
            conn.execute("DELETE FROM serpapi_cache WHERE expires_at <= ?", (_iso(self._now()),))
            conn.execute(
                "INSERT INTO serpapi_cache "
                "(cache_key,engine,params_json,response_json,fetched_at,expires_at) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET "
                "response_json=excluded.response_json,fetched_at=excluded.fetched_at,"
                "expires_at=excluded.expires_at",
                (_cache_key(engine, params), engine,
                 json.dumps(stored, sort_keys=True, separators=(",", ":")),
                 storage.pack(payload),
                 _iso(now), _iso(now + ttl)))
            conn.commit()
        finally:
            conn.close()

    # -------------------------------------------------------------- transport

    async def _get(self, engine: str, params: dict[str, Any], *,
                   force_refresh: bool = False) -> tuple[Any, bool]:
        """(payload, cache_hit). Raises SerpApiDisabled without a key."""
        clean = {k: v for k, v in params.items() if v not in (None, "")}
        if not force_refresh:
            cached = self._cached(engine, clean)
            if cached is not None:
                return cached, True
        if not self.enabled:
            raise SerpApiDisabled()
        # An identical fetch already on the wire answers this call too. The
        # in-flight result is provider-fresh, so it satisfies force_refresh;
        # reported as a cache hit because no new call was fired.
        key = _cache_key(engine, clean)
        pending = self._inflight.get(key)
        if pending is not None:
            return await asyncio.shield(pending), True
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._inflight[key] = fut
        try:
            self.network_calls += 1
            try:
                response = await self._http.get(
                    self.base_url, params={"engine": engine, **clean, "api_key": self.api_key})
            except httpx.HTTPError as exc:
                # Transport errors normally carry no URL, but nothing that
                # leaves this client may carry the key either way (v1.5).
                exc.args = tuple(
                    _scrub_secret(a, self.api_key) if isinstance(a, str) else a
                    for a in exc.args)
                raise
            log.info("engine=%s params=%s status=%s", engine,
                     json.dumps({k: str(v) for k, v in clean.items()}, sort_keys=True),
                     response.status_code)
            if response.is_error:
                # raise_for_status() would quote the full URL, and SerpApi
                # authenticates IN the URL — build the message from the
                # redacted form instead. Same phrasing httpx uses, so
                # consumers matching "429" etc. see no difference (v1.5).
                kind = "Client" if response.status_code < 500 else "Server"
                raise httpx.HTTPStatusError(
                    f"{kind} error '{response.status_code} "
                    f"{response.reason_phrase}' for url "
                    f"'{redact_url(response.request.url)}'",
                    request=response.request, response=response)
            payload = response.json()
            if isinstance(payload, dict) and payload.get("error"):
                raise httpx.HTTPStatusError(
                    _scrub_secret(str(payload["error"]), self.api_key),
                    request=response.request, response=response)
            self._write_cache(engine, clean, payload)
        except BaseException as exc:
            fut.set_exception(exc)
            fut.exception()  # joiners still raise; suppresses the unretrieved warning
            raise
        else:
            fut.set_result(payload)
            return payload, False
        finally:
            self._inflight.pop(key, None)

    # ---------------------------------------------------------------- engines

    async def flights(self, *, departure_id: str, arrival_id: str,
                      outbound_date: str, cabin: str = "business",
                      sort_by: str | None = None,
                      exclude_basic: bool = False,
                      force_refresh: bool = False) -> tuple[Any, bool]:
        """One cash search. type=2 (one-way) per the locked decision;
        deep_search AND show_hidden are forced — see the module docstring.

        show_hidden=true is Google's "View more flights": without it,
        near-duplicate itineraries (same route, similar time — exactly the
        ones with different PZ/PN upgrade space) are silently collapsed.

        exclude_basic is legal ONLY for US-domestic economy (the API
        restricts it to gl=us + economy); callers assert that context and
        this client sends gl=us alongside it.
        """
        params: dict[str, Any] = {
            "departure_id": departure_id.upper(),
            "arrival_id": arrival_id.upper(),
            "outbound_date": outbound_date,
            "travel_class": CABIN_TRAVEL_CLASS.get(cabin, 3),
            "type": 2,
            "deep_search": "true",
            "show_hidden": "true",
            "currency": "USD",
        }
        if sort_by and sort_by in SORT_BY:
            params["sort_by"] = SORT_BY[sort_by]
        if exclude_basic and CABIN_TRAVEL_CLASS.get(cabin, 3) == 1:
            params["exclude_basic"] = "true"
            params["gl"] = "us"
        return await self._get("google_flights", params,
                               force_refresh=force_refresh)

    async def deals(self, *, departure_id: str, trip_type: int = 2,
                    outbound_date: str | None = None,
                    return_date: str | None = None,
                    include_airlines: str | None = None,
                    force_refresh: bool = False) -> tuple[Any, bool]:
        return await self._get("google_flights_deals", {
            "departure_id": departure_id.upper(),
            "type": trip_type,
            "outbound_date": outbound_date,
            "return_date": return_date,
            "include_airlines": include_airlines,
            "currency": "USD",
        }, force_refresh=force_refresh)

    async def follow_link(self, serpapi_flight_link: str) -> tuple[Any, bool]:
        """Drill a deal via its embedded serpapi_flight_link.

        The link already carries deep_search=true (§S.1 rule 12); it is
        re-asserted here so a link that lost it cannot silently serve lagged
        prices. The api_key is appended at request time and never stored.
        """
        split = urlsplit(serpapi_flight_link)
        if split.hostname not in ("serpapi.com", "www.serpapi.com"):
            raise ValueError("not a serpapi.com link")
        params = dict(parse_qsl(split.query))
        params.pop("api_key", None)
        params["deep_search"] = "true"
        engine = params.pop("engine", "google_flights")
        return await self._get(engine if engine == "google_flights" else "link",
                               {"engine": engine, **params} if engine != "google_flights"
                               else params)


# ------------------------------------------------------------- normalisation

def _num(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalise_flights(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten a google_flights response into rows the Search page renders.

    `price` fields are dollars and pass through untouched.
    """
    rows: list[dict[str, Any]] = []
    for bucket in ("best_flights", "other_flights"):
        for option in payload.get(bucket) or []:
            legs = option.get("flights") or []
            if not legs:
                continue
            rows.append({
                "flight_numbers": [leg.get("flight_number") for leg in legs
                                   if leg.get("flight_number")],
                "airlines": sorted({leg.get("airline") for leg in legs
                                    if leg.get("airline")}),
                "aircraft": legs[0].get("airplane"),
                "departs_at": (legs[0].get("departure_airport") or {}).get("time"),
                "arrives_at": (legs[-1].get("arrival_airport") or {}).get("time"),
                "origin": (legs[0].get("departure_airport") or {}).get("id"),
                "destination": (legs[-1].get("arrival_airport") or {}).get("id"),
                "stops": max(0, len(legs) - 1),
                "duration_minutes": option.get("total_duration"),
                "price_usd": _num(option.get("price")),   # dollars, verbatim
                "booking_token": option.get("booking_token"),
                "often_delayed": any(leg.get("often_delayed_by_over_30_min")
                                     for leg in legs),
                # §4.6 on-time facts, per segment and rolled up. A leg-level
                # `overnight` is a red-eye flight; a layover-level one is an
                # overnight connection — both matter, both are surfaced.
                "overnight": (any(leg.get("overnight") for leg in legs)
                              or any(lay.get("overnight")
                                     for lay in option.get("layovers") or [])),
                "segments": [{
                    "flight_number": leg.get("flight_number"),
                    "often_delayed": bool(leg.get("often_delayed_by_over_30_min")),
                    "overnight": bool(leg.get("overnight")),
                } for leg in legs],
                # Layover facts for the max-layover / overnight filters.
                # None when nonstop or unreported — absent is not zero.
                "layover_minutes": (max((lay.get("duration") or 0)
                                        for lay in option.get("layovers") or [])
                                    if option.get("layovers") else None),
                "overnight_layover": any(lay.get("overnight")
                                         for lay in option.get("layovers") or []),
                "best": bucket == "best_flights",
            })
    insights_raw = payload.get("price_insights")
    insights = None
    if isinstance(insights_raw, dict) and insights_raw.get("price_level"):
        # price_insights may be absent (§S.1 rule 15): pass None through and
        # let the UI hide the Google-signal cell rather than fabricate one.
        typical = insights_raw.get("typical_price_range") or [None, None]
        insights = {
            "lowest_price": _num(insights_raw.get("lowest_price")),
            "price_level": insights_raw.get("price_level"),
            "typical_low": _num(typical[0] if len(typical) > 0 else None),
            "typical_high": _num(typical[1] if len(typical) > 1 else None),
            # §4.4 — the free per-route history series Google already sent:
            # [[unix_ts, dollars], ...]. Absent stays None.
            "history": ([[int(point[0]), _num(point[1])]
                         for point in insights_raw.get("price_history") or []
                         if isinstance(point, (list, tuple)) and len(point) >= 2]
                        or None),
        }
    return {"rows": rows, "price_insights": insights}


def store_cash_observation(conn: sqlite3.Connection, *, origin: str,
                           destination: str, departure_date: str, cabin: str,
                           normalised: Mapping[str, Any]) -> dict[str, Any]:
    """Persist EVERY parsed flight option plus the Google signal.

    §1 completeness invariant: rows written == flights parsed from
    best_flights + other_flights. Storing only the cheapest silently drops
    the near-duplicate flights whose PZ/PN upgrade space differs — the exact
    flights this app exists to compare. Dollars in, dollars stored.

    Returns {observation_id, rows_written, batch_key} — observation_id is
    the cheapest priced row (the pre-existing single-row meaning).
    """
    rows = list(normalised.get("rows", []))
    insights = normalised.get("price_insights") or {}
    stamp = _iso(utc_now())
    batch_key = hashlib.sha256(
        f"{origin.upper()}|{destination.upper()}|{departure_date}|{cabin}|{stamp}"
        .encode()).hexdigest()[:16]
    best_id: int | None = None
    best_price: float | None = None
    for row in rows:
        cur = conn.execute(
            "INSERT INTO cash_observations (origin,destination,departure_date,cabin,"
            "flight_numbers,operating_carriers,price_usd,booking_method,fare_brand,"
            "seats_remaining,price_level,typical_low,typical_high,fetched_at,"
            "departs_at,arrives_at,stops,duration_minutes,often_delayed,overnight,"
            "is_best,batch_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (origin.upper(), destination.upper(), departure_date, cabin,
             json.dumps(row.get("flight_numbers")),
             json.dumps(row.get("airlines")),
             row.get("price_usd"),
             "booking_token" if row.get("booking_token") else None,
             None, None,
             insights.get("price_level"),
             insights.get("typical_low"), insights.get("typical_high"),
             stamp,
             row.get("departs_at"), row.get("arrives_at"),
             row.get("stops"), row.get("duration_minutes"),
             int(bool(row.get("often_delayed"))),
             int(bool(row.get("overnight"))),
             int(bool(row.get("best"))), batch_key))
        price = row.get("price_usd")
        if price is not None and (best_price is None or price < best_price):
            best_price = price
            best_id = int(cur.lastrowid)
    if not rows:
        # An observed-empty result is still an observation (0, not —): one
        # priceless marker row records that the query ran and found nothing.
        cur = conn.execute(
            "INSERT INTO cash_observations (origin,destination,departure_date,cabin,"
            "flight_numbers,operating_carriers,price_usd,booking_method,fare_brand,"
            "seats_remaining,price_level,typical_low,typical_high,fetched_at,"
            "is_best,batch_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (origin.upper(), destination.upper(), departure_date, cabin,
             None, None, None, None, None, None,
             insights.get("price_level"),
             insights.get("typical_low"), insights.get("typical_high"),
             stamp, 0, batch_key))
        best_id = int(cur.lastrowid)
    if insights.get("history"):
        conn.execute(
            "INSERT INTO cash_price_history (origin,destination,cabin,"
            "departure_date,series_json,price_level,typical_low,typical_high,"
            "fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (origin.upper(), destination.upper(), cabin, departure_date,
             json.dumps(insights["history"], separators=(",", ":")),
             insights.get("price_level"), insights.get("typical_low"),
             insights.get("typical_high"), stamp))
    conn.commit()
    return {"observation_id": best_id,
            "rows_written": len(rows),
            "batch_key": batch_key}


def normalise_deals(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Deals rows. average_price / discount_percentage are OPTIONAL (§S.1
    rule 13): absent stays None and the UI renders nothing for them."""
    out = []
    raw = payload.get("deals")
    if isinstance(raw, dict):
        raw = raw.get("deals") or raw.get("results") or []
    for deal in raw or []:
        flight = deal.get("flight") or {}
        destination = (deal.get("destination") or flight.get("arrival_id")
                       or deal.get("arrival_id"))
        iata = None
        city = None
        if isinstance(destination, dict):
            iata = destination.get("id") or destination.get("airport_code")
            city = destination.get("name") or destination.get("city")
        elif destination:
            iata = str(destination)
        dates = deal.get("dates") or {}
        out.append({
            "destination": (iata or "").upper() or None,
            "destination_city": city,
            "price_usd": _num(deal.get("price")),               # dollars, verbatim
            "average_price_usd": _num(deal.get("average_price")),
            "discount_pct": (int(deal["discount_percentage"])
                             if deal.get("discount_percentage") not in (None, "")
                             else None),
            "airline": deal.get("airline") or (flight.get("airline") if isinstance(flight, dict) else None),
            "start_date": dates.get("outbound") or deal.get("outbound_date") or dates.get("start"),
            "end_date": dates.get("return") or deal.get("return_date") or dates.get("end"),
            "stops": (int(deal["stops"]) if deal.get("stops") not in (None, "") else None),
            "serpapi_flight_link": deal.get("serpapi_flight_link"),
        })
    return [d for d in out if d["destination"] and d["price_usd"] is not None]


def store_deal_observations(conn: sqlite3.Connection, origin: str,
                            deals: list[Mapping[str, Any]]) -> int:
    stamp = _iso(utc_now())
    conn.executemany(
        "INSERT INTO deal_observations (origin,destination,destination_city,"
        "price_usd,average_price_usd,discount_pct,airline,start_date,end_date,"
        "stops,serpapi_flight_link,fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(origin.upper(), d["destination"], d.get("destination_city"),
          d.get("price_usd"), d.get("average_price_usd"), d.get("discount_pct"),
          d.get("airline"), d.get("start_date"), d.get("end_date"),
          d.get("stops"), d.get("serpapi_flight_link"), stamp)
         for d in deals])
    conn.commit()
    return len(deals)
