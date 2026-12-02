"""Structured exclusion ledger writer, summarizer, and Parquet serializer."""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sthm import __version__

LEDGER_SCHEMA_VERSION = 1

ENTITY_TYPES = frozenset({"issue", "message", "link", "feature"})
STAGES = frozenset({"fetch", "parse", "dedup", "bot_filter", "link", "cohort", "censor", "feature"})
CANONICAL_RULE_IDS = frozenset(
    {
        "C01_resolved_before_t0",
        "C02_outside_window",
        "C03_incomplete_followup",
        "C04_incomplete_history",
        "C05_moved_duplicate",
        "C06_replay_inconsistent",
        "M01_missing_date",
        "M02_date_out_of_bounds",
        "M03_duplicate_message_id",
        "M04_bot_sender",
        "M05_excluded_list",
        "M06_undecodable_charset",
        "L01_key_only_in_quote",
    }
)
LEDGER_COLUMNS = (
    "entity_type",
    "entity_id",
    "stage",
    "rule_id",
    "detail",
    "config_sha256",
    "sthm_version",
    "git_commit",
)
MAX_DETAIL_LEN = 200
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _atomic_replace(tmp_path: Path, target_path: Path) -> None:
    try:
        os.replace(tmp_path, target_path)
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot replace {target_path}: close the file in any open program and retry."
        ) from exc


@dataclass(frozen=True)
class LedgerEntry:
    """Single structured exclusion event with provenance and validated rule metadata."""

    entity_type: str
    entity_id: str
    stage: str
    rule_id: str
    detail: str
    config_sha256: str
    sthm_version: str
    git_commit: str

    def __post_init__(self) -> None:
        if self.entity_type not in ENTITY_TYPES:
            raise ValueError(
                f"Invalid entity_type {self.entity_type!r}; expected one of {sorted(ENTITY_TYPES)}"
            )
        if not isinstance(self.entity_id, str) or not self.entity_id.strip():
            raise ValueError("entity_id must be a non-empty string")
        if self.stage not in STAGES:
            raise ValueError(f"Invalid stage {self.stage!r}; expected one of {sorted(STAGES)}")
        if self.rule_id not in CANONICAL_RULE_IDS:
            raise ValueError(f"Invalid rule_id {self.rule_id!r}; expected a canonical STHM rule ID")
        if not isinstance(self.detail, str):
            raise ValueError("detail must be a string")
        if "\n" in self.detail or "\r" in self.detail:
            raise ValueError("detail must be a single-line short machine string")
        if len(self.detail) > MAX_DETAIL_LEN:
            raise ValueError(f"detail exceeds max length {MAX_DETAIL_LEN}")
        if _EMAIL_RE.search(self.detail) is not None:
            raise ValueError("detail must never contain email addresses or raw message text")

    def to_dict(self) -> dict[str, str]:
        """Return a column-ordered dictionary representation."""
        return {
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "stage": self.stage,
            "rule_id": self.rule_id,
            "detail": self.detail,
            "config_sha256": self.config_sha256,
            "sthm_version": self.sthm_version,
            "git_commit": self.git_commit,
        }


class ExclusionLedger:
    """In-memory collector and atomic writer for structured STHM exclusions."""

    def __init__(
        self,
        *,
        config_sha256: str,
        git_commit: str = "uncommitted",
        sthm_version: str = __version__,
    ) -> None:
        if not isinstance(config_sha256, str) or not config_sha256.strip():
            raise ValueError("config_sha256 must be a non-empty string")
        self.config_sha256 = config_sha256.strip()
        self.git_commit = git_commit.strip() if git_commit else "uncommitted"
        self.sthm_version = sthm_version.strip() if sthm_version else __version__
        self._entries: list[LedgerEntry] = []

    @property
    def entries(self) -> tuple[LedgerEntry, ...]:
        """Return immutable tuple of recorded ledger entries."""
        return tuple(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def record(
        self,
        *,
        entity_type: str,
        entity_id: str,
        stage: str,
        rule_id: str,
        detail: str = "",
    ) -> LedgerEntry:
        """Validate and append one exclusion entry."""
        entry = LedgerEntry(
            entity_type=entity_type,
            entity_id=entity_id,
            stage=stage,
            rule_id=rule_id,
            detail=detail,
            config_sha256=self.config_sha256,
            sthm_version=self.sthm_version,
            git_commit=self.git_commit,
        )
        self._entries.append(entry)
        return entry

    def summarize(self) -> dict[str, Any]:
        """Return sorted aggregate counts without any text-bearing detail strings."""
        by_rule = Counter(entry.rule_id for entry in self._entries)
        by_stage = Counter(entry.stage for entry in self._entries)
        by_entity = Counter(entry.entity_type for entry in self._entries)
        by_stage_rule: dict[str, dict[str, int]] = {}
        for entry in self._entries:
            stage_counts = by_stage_rule.setdefault(entry.stage, {})
            stage_counts[entry.rule_id] = stage_counts.get(entry.rule_id, 0) + 1

        return {
            "schema_version": LEDGER_SCHEMA_VERSION,
            "config_sha256": self.config_sha256,
            "sthm_version": self.sthm_version,
            "git_commit": self.git_commit,
            "total_exclusions": len(self._entries),
            "by_rule_id": {k: by_rule[k] for k in sorted(by_rule)},
            "by_stage": {k: by_stage[k] for k in sorted(by_stage)},
            "by_entity_type": {k: by_entity[k] for k in sorted(by_entity)},
            "by_stage_and_rule": {
                stage: {rule: by_stage_rule[stage][rule] for rule in sorted(by_stage_rule[stage])}
                for stage in sorted(by_stage_rule)
            },
        }

    def write_summary(self, path: Path) -> dict[str, Any]:
        """Write deterministic JSON summary atomically via tmp + os.replace."""
        summary = self.summarize()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(path.name + ".tmp")
        payload = json.dumps(summary, indent=2, sort_keys=True) + "\n"
        with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
        _atomic_replace(tmp_path, path)
        return summary

    def write_parquet(self, path: Path) -> Path:
        """Write all ledger rows to Parquet atomically via tmp + os.replace."""
        import pyarrow as pa
        import pyarrow.parquet as pq

        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(path.name + ".tmp")
        schema = pa.schema([(col, pa.string()) for col in LEDGER_COLUMNS])
        rows_by_col: dict[str, list[str]] = {col: [] for col in LEDGER_COLUMNS}
        for entry in self._entries:
            row = entry.to_dict()
            for col in LEDGER_COLUMNS:
                rows_by_col[col].append(row[col])
        table = pa.table(rows_by_col, schema=schema)
        pq.write_table(table, tmp_path)
        _atomic_replace(tmp_path, path)
        return path


def read_parquet_ledger(path: Path) -> list[LedgerEntry]:
    """Read a Parquet ledger file and validate each row as a LedgerEntry."""
    import pyarrow.parquet as pq

    table = pq.read_table(path)
    rows = table.to_pylist()
    return [LedgerEntry(**{col: str(row[col]) for col in LEDGER_COLUMNS}) for row in rows]
