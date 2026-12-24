"""Abstract ingester interface.

The CSV parser is the first implementation. Future sources (SerpApi, the
Seats.aero API, ...) implement the same three members and write to the same
snapshots/observations tables where the shape fits, or sibling tables where
it does not. Everything downstream filters on snapshots.source.
"""

from abc import ABC, abstractmethod

from app.models import IngestResult


class Ingester(ABC):
    source_name: str = "unknown"

    @abstractmethod
    def can_handle(self, path_or_config) -> bool:
        """Whether this ingester recognizes the given file path or config blob."""

    @abstractmethod
    def ingest(self, paths: list[str]) -> IngestResult:
        """Ingest a batch and return a summary. One call = one snapshot."""
