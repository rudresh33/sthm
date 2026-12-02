"""Offline unit tests for study config validation and exclusion ledger serialization."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from sthm.config import (
    FORBIDDEN_JIRA_FIELDS,
    compute_config_sha256,
    configure_thread_limits,
    load_config,
    validate_config,
)
from sthm.ledger import (
    CANONICAL_RULE_IDS,
    ExclusionLedger,
    LedgerEntry,
    read_parquet_ledger,
)


def _minimal_raw_config() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": "draft",
        "study_id": "test-study-v1",
        "snapshot_utc": "2026-12-03T00:00:00Z",
        "seed": 42,
        "n_jobs": 2,
        "sources": {
            "jira": {
                "base_url": "https://issues.example.org/jira/",
                "projects": ["HADOOP", "HDFS"],
                "created_from": "2020-01-01",
                "created_to": "2020-12-31",
                "request_interval_s": 1.0,
                "user_agent": "sthm-test/0.1.0 (mailto:test@example.org)",
            }
        },
        "features": {
            "default": "deny",
            "model_A_communication": ["comment_count"],
            "model_B_structural": ["project", "status_t0"],
        },
    }


def test_load_real_hadoop_study_config(repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    cfg_path = repo_root / "studies" / "hadoop_stalling" / "config.yaml"
    cfg = load_config(cfg_path)
    assert cfg.schema_version == 1
    assert cfg.status == "draft"
    assert cfg.study_id == "hadoop-stalling-v1"
    assert cfg.snapshot_utc == "2026-12-03T00:00:00Z"
    assert cfg.n_jobs == 2
    assert cfg.jira.projects == ("HADOOP", "HDFS", "YARN", "MAPREDUCE")
    assert cfg.jira.created_from == "2017-01-01"
    assert cfg.jira.created_to == "2025-12-31"
    assert "rudreshbabanachari@gmail.com" in cfg.jira.user_agent
    assert len(cfg.config_sha256) == 64

    import os

    assert os.environ["OMP_NUM_THREADS"] == "2"


def test_config_sha256_is_deterministic_across_key_order_and_comments(tmp_path: Path) -> None:
    yaml_a = (
        "# comment one\n"
        "schema_version: 1\n"
        "status: draft\n"
        "study_id: s1\n"
        "snapshot_utc: '2026-12-03T00:00:00Z'\n"
        "seed: 7\n"
        "n_jobs: 2\n"
        "sources:\n"
        "  jira:\n"
        "    base_url: 'https://issues.example.org/jira'\n"
        "    projects: [HADOOP]\n"
        "    created_from: 2020-01-01\n"
        "    created_to: '2020-12-31'\n"
        "    user_agent: 'sthm-test (mailto:test@example.org)'\n"
    )
    yaml_b = (
        "n_jobs: 2\n"
        "seed: 7\n"
        "sources:\n"
        "  jira:\n"
        "    user_agent: 'sthm-test (mailto:test@example.org)'\n"
        "    created_to: 2020-12-31\n"
        "    created_from: '2020-01-01'\n"
        "    projects: [HADOOP]\n"
        "    base_url: 'https://issues.example.org/jira'\n"
        "snapshot_utc: '2026-12-03T00:00:00Z'\n"
        "study_id: s1\n"
        "status: draft\n"
        "schema_version: 1\n"
    )
    path_a = tmp_path / "a.yaml"
    path_b = tmp_path / "b.yaml"
    path_a.write_text(yaml_a, encoding="utf-8", newline="\n")
    path_b.write_text(yaml_b, encoding="utf-8", newline="\n")

    cfg_a = load_config(path_a)
    cfg_b = load_config(path_b)
    assert cfg_a.config_sha256 == cfg_b.config_sha256

    edited = yaml.safe_load(yaml_a)
    edited["seed"] = 8
    assert compute_config_sha256(edited) != cfg_a.config_sha256


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.update({"n_jobs": 4}),
        lambda d: d.update({"n_jobs": 0}),
        lambda d: d.update({"n_jobs": True}),
        lambda d: d.update({"schema_version": 2}),
        lambda d: d.update({"status": "invalid"}),
        lambda d: d.update({"snapshot_utc": "2026-12-03T00:00:00"}),
        lambda d: d["sources"]["jira"].update({"created_from": "2021-01-01"}),
        lambda d: d["sources"]["jira"].pop("user_agent"),
        lambda d: d["features"].update({"default": "allow"}),
        lambda d: d["features"]["model_B_structural"].append("watches"),
        lambda d: d["features"]["model_B_structural"].append("customfield_12345"),
    ],
)
def test_validate_config_rejects_invalid_inputs(mutator: Any) -> None:
    raw = _minimal_raw_config()
    mutator(raw)
    with pytest.raises(ValueError):
        validate_config(raw)


def test_configure_thread_limits_rejects_excess_threads() -> None:
    with pytest.raises(ValueError):
        configure_thread_limits(3)
    assert "watches" in FORBIDDEN_JIRA_FIELDS


def test_ledger_canonical_rules_summary_and_parquet_roundtrip(tmp_path: Path) -> None:
    assert len(CANONICAL_RULE_IDS) == 13
    expected_rules = {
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
    assert CANONICAL_RULE_IDS == expected_rules

    ledger = ExclusionLedger(config_sha256="abc123", git_commit="deadbee")
    ledger.record(
        entity_type="issue",
        entity_id="1001",
        stage="fetch",
        rule_id="C04_incomplete_history",
        detail="changelog=10/25",
    )
    ledger.record(
        entity_type="issue",
        entity_id="1002",
        stage="dedup",
        rule_id="C05_moved_duplicate",
        detail="key=HDFS-2",
    )

    summary_path = tmp_path / "artifacts" / "ledger_summary.json"
    summary = ledger.write_summary(summary_path)
    assert summary["total_exclusions"] == 2
    assert summary["by_rule_id"] == {"C04_incomplete_history": 1, "C05_moved_duplicate": 1}
    assert summary["by_stage"] == {"dedup": 1, "fetch": 1}
    raw_summary_bytes = summary_path.read_bytes()
    assert b"\r\n" not in raw_summary_bytes
    assert b"changelog=10/25" not in raw_summary_bytes
    assert not summary_path.with_name(summary_path.name + ".tmp").exists()

    parquet_path = tmp_path / "data" / "processed" / "ledger.parquet"
    ledger.write_parquet(parquet_path)
    loaded = read_parquet_ledger(parquet_path)
    assert loaded == list(ledger.entries)

    empty_ledger = ExclusionLedger(config_sha256="abc123", git_commit="deadbee")
    empty_pq = tmp_path / "data" / "processed" / "empty_ledger.parquet"
    empty_ledger.write_parquet(empty_pq)
    assert read_parquet_ledger(empty_pq) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {
            "entity_type": "ticket",
            "entity_id": "1",
            "stage": "fetch",
            "rule_id": "C04_incomplete_history",
            "detail": "",
        },
        {
            "entity_type": "issue",
            "entity_id": "1",
            "stage": "unknown",
            "rule_id": "C04_incomplete_history",
            "detail": "",
        },
        {
            "entity_type": "issue",
            "entity_id": "1",
            "stage": "fetch",
            "rule_id": "X99_unknown",
            "detail": "",
        },
        {
            "entity_type": "issue",
            "entity_id": "1",
            "stage": "fetch",
            "rule_id": "C04_incomplete_history",
            "detail": "line1\nline2",
        },
        {
            "entity_type": "issue",
            "entity_id": "1",
            "stage": "fetch",
            "rule_id": "C04_incomplete_history",
            "detail": "x" * 201,
        },
        {
            "entity_type": "issue",
            "entity_id": "1",
            "stage": "fetch",
            "rule_id": "C04_incomplete_history",
            "detail": "user@example.org wrote",
        },
    ],
)
def test_ledger_entry_rejects_invalid_or_text_leaking_values(kwargs: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        LedgerEntry(
            config_sha256="abc123",
            sthm_version="0.1.0",
            git_commit="deadbee",
            **kwargs,
        )
