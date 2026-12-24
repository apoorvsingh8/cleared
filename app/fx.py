"""Static FX rates: native -> USD multipliers for non-USD award taxes.

The platform rule (Bundle 4): all comparison, ranking, sorting, and "best"
selection use USD-converted amounts — never a foreign currency's face
number. Conversion happens ONCE, at the provider edge, immediately after the
cents->dollars division; everything downstream is USD. The original billed
amount/currency are retained for display only.

config/fx_rates.json is a static maintained file (same pattern as
valuations/bonuses), scraped from Frankfurter/ECB reference rates. If a
currency is missing, sum at face value and LABEL it — never invent a rate.
"""

from __future__ import annotations

import json
from functools import lru_cache

from app import config

RATES_PATH = config.ROOT / "config" / "fx_rates.json"


@lru_cache(maxsize=1)
def _file() -> dict:
    if not RATES_PATH.exists():
        return {"rates": {}, "_meta": {}}
    return json.loads(RATES_PATH.read_text())


def rates() -> dict[str, float]:
    return {str(k).upper(): float(v) for k, v in (_file().get("rates") or {}).items()}


def last_updated() -> str | None:
    return (_file().get("_meta") or {}).get("last_updated")


def to_usd(amount: float | None, currency: str | None) -> dict:
    """Convert a native-major-unit amount to USD, once.

    Returns {'usd', 'native', 'currency', 'rate', 'converted'}.
    - USD (or no amount): passthrough, converted=True trivially for USD.
    - Known currency: usd = round(native * rate, 2), converted=True.
    - Unknown currency: usd stays the FACE value, converted=False — callers
      must keep the '(billed X, summed at face)' label for this case only.
    """
    code = (currency or "USD").strip().upper()
    if amount is None:
        return {"usd": None, "native": None, "currency": code,
                "rate": None, "converted": code == "USD"}
    if code == "USD":
        return {"usd": float(amount), "native": float(amount), "currency": "USD",
                "rate": 1.0, "converted": True}
    rate = rates().get(code)
    if rate is None:
        return {"usd": float(amount), "native": float(amount), "currency": code,
                "rate": None, "converted": False}
    return {"usd": round(float(amount) * rate, 2), "native": float(amount),
            "currency": code, "rate": rate, "converted": True}
