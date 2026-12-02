"""SHA-256 provenance manifest registration and verification."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from sthm import __version__

CHUNK_SIZE = 1024 * 1024  # 1 MB chunks
SCHEMA_VERSION = 1

VerifyStatus = Literal["OK", "ABSENT", "MISMATCH"]


@dataclass(frozen=True)
class VerifyResult:
    """Verification outcome for a single manifest entry."""

    path: str
    status: VerifyStatus
    expected_sha256: str
    actual_sha256: str | None = None


def sha256_file(path: Path, chunk_size: int = CHUNK_SIZE) -> str:
    """Return lowercase hex SHA-256 digest of `path`, read in `chunk_size` chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(manifest_path: Path) -> dict[str, Any]:
    """Load and validate a manifest JSON file."""
    if not manifest_path.exists():
        return {"schema_version": SCHEMA_VERSION, "entries": []}
    raw = manifest_path.read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Unsupported manifest schema in {manifest_path}")
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise ValueError(f"Manifest entries must be a list in {manifest_path}")
    return data


def save_manifest(manifest_path: Path, data: dict[str, Any]) -> None:
    """Sort entries by path, pretty-print with sorted keys, and replace atomically."""
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    normalized = {
        "schema_version": SCHEMA_VERSION,
        "entries": sorted(data.get("entries", []), key=lambda item: str(item["path"])),
    }
    payload = json.dumps(normalized, indent=2, sort_keys=True) + "\n"
    tmp_path = manifest_path.with_name(manifest_path.name + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(payload)
    try:
        os.replace(tmp_path, manifest_path)
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot replace {manifest_path}: close the file in any open program and retry."
        ) from exc


def get_git_provenance(repo_root: Path) -> tuple[str, bool]:
    """Return `(short_commit_or_uncommitted, is_dirty)` without failing on fresh repos."""
    if not (repo_root.resolve() / ".git").exists():
        return "uncommitted", True
    try:
        rev = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        commit = rev.stdout.strip() if rev.returncode == 0 and rev.stdout.strip() else "uncommitted"

        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        dirty = bool(status.stdout.strip()) if status.returncode == 0 else True
        return commit, dirty
    except (OSError, subprocess.SubprocessError):
        return "uncommitted", True


def _repo_relative_posix(file_path: Path, root: Path) -> str:
    resolved_root = root.resolve()
    resolved_file = file_path.resolve()
    try:
        rel = resolved_file.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"Path {file_path} is outside repository root {root}") from exc
    return rel.as_posix()


def register_file(
    manifest_path: Path,
    file_path: Path,
    *,
    root: Path,
    kind: str,
    command: str,
    rows: int | None = None,
    config_sha256: str | None = None,
    inputs: list[str] | None = None,
    semantic_sha256: str | None = None,
) -> dict[str, Any]:
    """Hash `file_path` in 1 MB chunks and upsert its provenance entry in `manifest_path`."""
    rel_path = _repo_relative_posix(file_path, root)
    digest = sha256_file(file_path)
    size_bytes = file_path.stat().st_size
    git_commit, git_dirty = get_git_provenance(root)

    entry: dict[str, Any] = {
        "bytes": size_bytes,
        "config_sha256": config_sha256,
        "created_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "inputs": list(inputs or []),
        "kind": kind,
        "path": rel_path,
        "produced_by": {
            "command": command,
            "git_commit": git_commit,
            "git_dirty": git_dirty,
            "sthm_version": __version__,
        },
        "rows": rows,
        "semantic_sha256": semantic_sha256,
        "sha256": digest,
    }

    manifest = load_manifest(manifest_path)
    entries = [item for item in manifest["entries"] if item.get("path") != rel_path]
    entries.append(entry)
    manifest["entries"] = entries
    save_manifest(manifest_path, manifest)
    return entry


def verify_manifest(manifest_path: Path, *, root: Path) -> list[VerifyResult]:
    """Re-hash every entry in `manifest_path` and report OK, ABSENT, or MISMATCH."""
    manifest = load_manifest(manifest_path)
    resolved_root = root.resolve()
    results: list[VerifyResult] = []
    for entry in manifest["entries"]:
        rel_path = str(entry["path"])
        expected = str(entry["sha256"])
        target = (resolved_root / rel_path).resolve()
        try:
            target.relative_to(resolved_root)
        except ValueError as exc:
            raise ValueError(f"Manifest entry escapes root: {rel_path}") from exc

        if not target.exists():
            results.append(
                VerifyResult(
                    path=rel_path,
                    status="ABSENT",
                    expected_sha256=expected,
                    actual_sha256=None,
                )
            )
            continue

        actual = sha256_file(target)
        status: VerifyStatus = "OK" if actual == expected else "MISMATCH"
        results.append(
            VerifyResult(
                path=rel_path,
                status=status,
                expected_sha256=expected,
                actual_sha256=actual,
            )
        )
    return results
