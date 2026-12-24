"""Seats.aero multi-city codes (TYO, EUR, QBA, …).

Award searches pass a code straight through — Seats.aero expands it
server-side in one call. Cash searches cannot (SerpApi has no such codes), so
the UI expands a code to its airports and fans out one call per airport,
warning with the exact count first. The code→airports table lives in
config/multicity_codes.json and is the single source of the expansion.
"""

import json
from functools import lru_cache

from app import config

CODES_PATH = config.ROOT / "config" / "multicity_codes.json"


@lru_cache(maxsize=1)
def codes() -> dict[str, dict]:
    """{code: {name, airports}} — uppercase keys, loaded once."""
    if not CODES_PATH.exists():
        return {}
    raw = json.loads(CODES_PATH.read_text())
    return {str(code).upper(): {"code": str(code).upper(),
                                "name": entry.get("name", ""),
                                "airports": [str(a).upper()
                                             for a in entry.get("airports", [])]}
            for code, entry in (raw.get("codes") or {}).items()}


def is_code(value: str | None) -> bool:
    return bool(value) and str(value).strip().upper() in codes()


def expand(value: str | None) -> list[str]:
    """A code's airports; a plain airport comes back as itself."""
    if not value:
        return []
    key = str(value).strip().upper()
    entry = codes().get(key)
    return list(entry["airports"]) if entry else [key]
