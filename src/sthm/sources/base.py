"""SourceAdapter protocol and snapshot metadata contract."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class SnapshotMeta:
    """Immutable summary of a raw source snapshot."""

    source_name: str
    snapshot_utc: str
    record_count: int
    file_paths: tuple[str, ...]
    semantic_sha256: str | None = None


@runtime_checkable
class SourceAdapter(Protocol):
    """Protocol implemented by all raw data source adapters (e.g., JIRA, Pony Mail)."""

    source_name: str

    def fetch(self, out_dir: Path, *, resume: bool = True) -> SnapshotMeta:
        """Fetch raw source records into `out_dir`, resuming from disk cursor if enabled."""
        ...

    def iter_records(self, raw_dir: Path) -> Iterator[dict[str, Any]]:
        """Stream parsed raw records from `raw_dir` one record at a time."""
        ...

    def snapshot_meta(self, raw_dir: Path) -> SnapshotMeta:
        """Return metadata describing the existing raw snapshot under `raw_dir`."""
        ...
