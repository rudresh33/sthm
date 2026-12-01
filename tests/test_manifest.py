"""Tests for SHA-256 manifest registration, verification, and mismatch detection."""

from __future__ import annotations

import hashlib
from pathlib import Path

from sthm.cli import main
from sthm.manifest import (
    load_manifest,
    register_file,
    save_manifest,
    sha256_file,
    verify_manifest,
)


def test_sha256_file_matches_hashlib(tmp_path: Path) -> None:
    target = tmp_path / "payload.bin"
    raw = b"sthm-manifest-check-" * 100
    target.write_bytes(raw)
    assert sha256_file(target, chunk_size=64) == hashlib.sha256(raw).hexdigest()


def test_register_and_verify_ok_absent_and_mismatch(tmp_path: Path) -> None:
    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})

    artifact_b = tmp_path / "data" / "interim" / "b.json"
    artifact_a = tmp_path / "data" / "interim" / "a.json"
    artifact_b.parent.mkdir(parents=True, exist_ok=True)
    artifact_b.write_text('{"b": 2}\n', encoding="utf-8", newline="\n")
    artifact_a.write_text('{"a": 1}\n', encoding="utf-8", newline="\n")

    entry_b = register_file(
        manifest_path,
        artifact_b,
        root=tmp_path,
        kind="test_json",
        command="pytest",
        rows=1,
    )
    entry_a = register_file(
        manifest_path,
        artifact_a,
        root=tmp_path,
        kind="test_json",
        command="pytest",
        rows=1,
    )
    assert entry_b["path"] == "data/interim/b.json"
    assert entry_a["path"] == "data/interim/a.json"

    loaded = load_manifest(manifest_path)
    assert [e["path"] for e in loaded["entries"]] == [
        "data/interim/a.json",
        "data/interim/b.json",
    ]
    assert b"\r\n" not in manifest_path.read_bytes()

    results = verify_manifest(manifest_path, root=tmp_path)
    assert [r.status for r in results] == ["OK", "OK"]

    # Delete artifact_a -> ABSENT (still exits 0 via CLI)
    artifact_a.unlink()
    results_absent = verify_manifest(manifest_path, root=tmp_path)
    assert [r.status for r in results_absent] == ["ABSENT", "OK"]
    assert main(["verify", "--manifest", str(manifest_path), "--root", str(tmp_path)]) == 0

    # Tamper with artifact_b -> MISMATCH (exits 1 via CLI)
    artifact_b.write_text('{"b": 999}\n', encoding="utf-8", newline="\n")
    results_mismatch = verify_manifest(manifest_path, root=tmp_path)
    assert [r.status for r in results_mismatch] == ["ABSENT", "MISMATCH"]
    assert main(["verify", "--manifest", str(manifest_path), "--root", str(tmp_path)]) == 1


def test_repo_manifest_verifies_cleanly(repo_root: Path) -> None:
    manifest_path = repo_root / "data" / "manifest.json"
    assert main(["verify", "--manifest", str(manifest_path), "--root", str(repo_root)]) == 0
