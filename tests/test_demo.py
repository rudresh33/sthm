"""Tests for the synthetic demo pipeline, CLI verbs, and SourceAdapter contract."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sthm.cli import build_parser, main
from sthm.demo import iter_mbox_messages, run_demo_pipeline
from sthm.sources.base import SnapshotMeta, SourceAdapter


class _DummyAdapter:
    source_name = "dummy"

    def fetch(self, out_dir: Path, *, resume: bool = True) -> SnapshotMeta:
        return SnapshotMeta(
            source_name=self.source_name,
            snapshot_utc="2026-12-02T00:00:00Z",
            record_count=0,
            file_paths=(),
        )

    def iter_records(self, raw_dir: Path) -> Iterator[dict[str, Any]]:
        yield from ()

    def snapshot_meta(self, raw_dir: Path) -> SnapshotMeta:
        return self.fetch(raw_dir)


def test_demo_pipeline_runs_offline(fixtures_dir: Path, edge_cases_mbox_path: Path) -> None:
    raw_messages = iter_mbox_messages(edge_cases_mbox_path)
    assert len(raw_messages) == 14

    summary = run_demo_pipeline(fixtures_root=fixtures_dir)
    assert summary["mbox_messages_parsed"] == 14
    assert summary["issue_key"] == "HADOOP-1001"
    assert summary["issue_changelog_histories"] == 2
    assert summary["issue_comments"] == 2
    assert summary["manifest_status"] == "OK"
    assert 0.0 <= summary["synthetic_lr_ap"] <= 1.0


def test_cli_demo_prints_no_raw_text_or_dashes(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["demo"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "STHM demo OK" in captured.out
    assert "\u2014" not in captured.out
    assert "\u2013" not in captured.out
    assert "example.org" not in captured.out


def test_cli_has_expected_verbs() -> None:
    parser = build_parser()
    subparsers_action = next(
        action for action in parser._actions if getattr(action, "choices", None) is not None
    )
    assert set(subparsers_action.choices.keys()) == {
        "demo",
        "fetch",
        "build",
        "verify",
        "nlp",
        "annotate",
        "score",
        "study",
    }


def test_source_adapter_protocol_runtime_check() -> None:
    adapter = _DummyAdapter()
    assert isinstance(adapter, SourceAdapter)
