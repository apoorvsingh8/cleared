"""Plain dataclasses passed between the parser, pipeline, and API."""

from dataclasses import dataclass, field


@dataclass(slots=True)
class ParsedRow:
    departure_date: str          # YYYY-MM-DD
    flight_number: str           # e.g. UA249
    aircraft: str | None         # full display name, e.g. "Boeing 737 MAX 8"
    origin: str                  # IATA
    destination: str             # IATA
    fare_class: str              # from the inventory column prefix
    seats: int
    last_seen_raw: str | None    # original relative string
    last_seen_at: str | None     # resolved ISO8601 (coarse)


@dataclass(slots=True)
class ParsedFile:
    path: str
    filename_class: str | None   # fare class parsed from the filename
    file_mtime: str              # ISO8601 UTC
    content_hash: str
    # Non-blank source data rows, before validation.  Reconciliation is:
    # observations == SUM(source_rows) - SUM(skipped).
    source_rows: int = 0
    rows: list[ParsedRow] = field(default_factory=list)
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class IngestResult:
    snapshot_id: int | None      # None only when there were no files to ingest
    files: int = 0
    rows: int = 0
    skipped: int = 0             # malformed rows skipped within the files
    classes_present: str = ""
    message: str = ""
