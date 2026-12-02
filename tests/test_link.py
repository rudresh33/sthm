"""Offline tests for deterministic ticket linking, quote-only L01, and build texts E2E."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from sthm.cli import main
from sthm.config import load_config
from sthm.ledger import ExclusionLedger, read_parquet_ledger
from sthm.manifest import save_manifest, verify_manifest
from sthm.text.build import make_uid, run_build_texts
from sthm.text.link import TicketLink, extract_ticket_links


def test_direct_linking_precedence_alias_determinism_and_quote_only() -> None:
    ledger = ExclusionLedger(config_sha256="cfg1")
    res = extract_ticket_links(
        subject="[hdfs-10] Re: yarn-200 follow-up",
        cleaned_body="Also touches HDFS-10 and mapreduce-33 and hadoop-5.",
        quoted_body="> See HADOOP-9999 and HDFS-10 from earlier thread.",
        alias_map={"HDFS-10": "YARN-10"},
        ledger=ledger,
        uid="email-uid-1",
    )

    # HDFS-10 canonicalized to YARN-10 (subject_key wins over body_key)
    # HADOOP-9999 appeared ONLY in quote -> excluded and logged as L01
    # YARN-10 appeared in subject AND quote -> NOT logged as L01
    assert res.links == (
        TicketLink("HADOOP-5", "body_key"),
        TicketLink("MAPREDUCE-33", "body_key"),
        TicketLink("YARN-10", "subject_key"),
        TicketLink("YARN-200", "subject_key"),
    )
    assert res.quote_only_keys == ("HADOOP-9999",)
    assert len(ledger) == 1
    assert ledger.entries[0].rule_id == "L01_key_only_in_quote"
    assert ledger.entries[0].detail == "key=HADOOP-9999"


def _write_test_config(repo_root: Path, dst_path: Path) -> None:
    raw_cfg = (repo_root / "studies" / "hadoop_stalling" / "config.yaml").read_text(
        encoding="utf-8"
    )
    dst_path.write_text(raw_cfg, encoding="utf-8", newline="\n")


def _write_gzip_jsonl(path: Path, docs: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wb") as gz:
        for doc in docs:
            gz.write((json.dumps(doc) + "\n").encode("utf-8"))


def test_build_texts_end_to_end_offline(
    repo_root: Path,
    tmp_path: Path,
    edge_cases_mbox_path: Path,
    minimal_jira_issue_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = tmp_path / "config.yaml"
    _write_test_config(repo_root, cfg_path)
    cfg = load_config(cfg_path)

    # Set up raw mail with edge_cases.mbox under two lists to test cross-list dedup too
    raw_mail_dir = tmp_path / "data" / "raw" / "mail"
    list1_dir = raw_mail_dir / "common-dev_example.org"
    list2_dir = raw_mail_dir / "hdfs-dev_example.org"
    list1_dir.mkdir(parents=True, exist_ok=True)
    list2_dir.mkdir(parents=True, exist_ok=True)
    (list1_dir / "2023-01.mbox").write_bytes(edge_cases_mbox_path.read_bytes())
    # Cross-list duplicate of msg-001 plus one message referencing old moved key HDFS-55
    (list2_dir / "2023-01.mbox").write_bytes(
        b"From alice@example.org Mon Jan 02 10:00:00 2023\n"
        b"From: Alice <alice@example.org>\n"
        b"Date: Mon, 02 Jan 2023 10:00:00 +0000\n"
        b"Message-ID: <msg-001@example.org>\n"
        b"Subject: [HADOOP-1001] Cross-list duplicate\n"
        b"\n"
        b"Duplicate copy on second list.\n"
        b"\n"
        b"From bob@example.org Thu Jan 12 11:00:00 2023\n"
        b"From: Bob <bob@example.org>\n"
        b"Date: Thu, 12 Jan 2023 11:00:00 +0000\n"
        b"Message-ID: <msg-moved-55@example.org>\n"
        b"Subject: Moved ticket follow-up\n"
        b"\n"
        b"Please check HDFS-55 before merging.\n"
    )

    # Set up raw JIRA pages: issue_minimal.json + moved issue (HDFS-55 -> YARN-55)
    minimal_doc = json.loads(minimal_jira_issue_path.read_text(encoding="utf-8"))
    moved_doc = {
        "id": "13000099",
        "key": "YARN-55",
        "fields": {
            "comment": {
                "total": 1,
                "comments": [
                    {
                        "id": "20099",
                        "author": {"name": "JIRAUSER10003", "displayName": "Moved Human"},
                        "created": "2023-01-12T08:00:00.000+0000",
                        "body": "Human comment on moved issue <user@example.org>.",
                    }
                ],
            }
        },
        "changelog": {
            "total": 1,
            "histories": [
                {
                    "id": "30099",
                    "created": "2023-01-10T08:00:00.000+0000",
                    "items": [
                        {
                            "field": "Key",
                            "fromString": "HDFS-55",
                            "toString": "YARN-55",
                        }
                    ],
                }
            ],
        },
    }
    raw_jira_dir = tmp_path / "data" / "raw" / "jira"
    _write_gzip_jsonl(raw_jira_dir / "HADOOP" / "page-0.jsonl.gz", [minimal_doc])
    _write_gzip_jsonl(raw_jira_dir / "YARN" / "page-0.jsonl.gz", [moved_doc])

    # Pre-seed ledger.parquet with a cohort issue exclusion to test preservation
    pre_ledger = ExclusionLedger(config_sha256=cfg.config_sha256, git_commit="testsha")
    pre_ledger.record(
        entity_type="issue",
        entity_id="9999",
        stage="cohort",
        rule_id="C01_resolved_before_t0",
        detail="sub=resolved_at_t0",
    )
    pre_ledger.write_parquet(tmp_path / "data" / "processed" / "ledger.parquet")

    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})
    salt_path = tmp_path / "salt" / "local.salt"

    # Run via CLI with small batch_size=3 to exercise batched ParquetWriter
    rc = main(
        [
            "build",
            "texts",
            "--config",
            str(cfg_path),
            "--mail-dir",
            str(raw_mail_dir),
            "--jira-dir",
            str(raw_jira_dir),
            "--manifest",
            str(manifest_path),
            "--salt-path",
            str(salt_path),
            "--batch-size",
            "3",
            "--root",
            str(tmp_path),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "STHM build texts OK" in captured.out
    # Guard against printing raw email or comment text
    assert "Initial synthetic report" not in captured.out
    assert "Reproduced on synthetic unit harness" not in captured.out

    texts_table = pq.read_table(tmp_path / "data" / "interim" / "texts.parquet")
    texts_rows = texts_table.to_pylist()
    # 14 in edge_cases + 2 in second list = 16 raw emails:
    # dropped: msg-001 dup (1), msg-008 M02 (1), msg-012 M04 (1), cross-list dup (1) => 12 emails
    # JIRA comments: 2 in issue_minimal (1 human, 1 bot dropped) + 1 in moved_doc => 2 comments
    email_rows = [r for r in texts_rows if r["channel"] == "email"]
    jira_rows = [r for r in texts_rows if r["channel"] == "jira_comment"]
    assert len(email_rows) == 12
    assert len(jira_rows) == 2
    assert len(texts_rows) == 14

    # Verify schema columns and content
    expected_uid = make_uid("email", "<msg-001@example.org>")
    assert any(r["uid"] == expected_uid for r in email_rows)
    assert all(r["issue_key"] is None for r in email_rows)
    assert {r["issue_key"] for r in jira_rows} == {"HADOOP-1001", "YARN-55"}
    moved_comment = next(r for r in jira_rows if r["issue_key"] == "YARN-55")
    assert moved_comment["cleaned_text"] == "Human comment on moved issue <EMAIL>."
    assert moved_comment["n_chars"] == len(moved_comment["cleaned_text"])

    links_rows = pq.read_table(tmp_path / "data" / "interim" / "links.parquet").to_pylist()
    # msg-001 (subject), msg-002 (subject), msg-003 (body), msg-014 (subject) -> HADOOP-1001
    # msg-moved-55 (body) -> HDFS-55 canonicalized to YARN-55
    assert len(links_rows) == 5
    assert {r["ticket_key"] for r in links_rows} == {"HADOOP-1001", "YARN-55"}
    assert {r["link_type"] for r in links_rows} == {"subject_key", "body_key"}
    moved_uid = make_uid("email", "<msg-moved-55@example.org>")
    assert {
        "uid": moved_uid,
        "ticket_key": "YARN-55",
        "link_type": "body_key",
        "created_ms": 1673521200000,
    } in links_rows
    assert "HADOOP-9999" not in {r["ticket_key"] for r in links_rows}

    # Verify ledger preserves pre-existing cohort C01 row and records M02, M03, M04, M06, L01
    ledger_entries = read_parquet_ledger(tmp_path / "data" / "processed" / "ledger.parquet")
    rules = [e.rule_id for e in ledger_entries]
    assert "C01_resolved_before_t0" in rules
    assert "M02_date_out_of_bounds" in rules
    assert rules.count("M03_duplicate_message_id") == 2
    assert rules.count("M04_bot_sender") == 2
    assert "M06_undecodable_charset" in rules
    assert "L01_key_only_in_quote" in rules

    summary_json = json.loads(
        (tmp_path / "artifacts" / "ledger_summary.json").read_text(encoding="utf-8")
    )
    assert summary_json["by_rule_id"]["C01_resolved_before_t0"] == 1
    assert summary_json["by_rule_id"]["L01_key_only_in_quote"] == 1

    # Verify manifest entries are all OK
    verifications = verify_manifest(manifest_path, root=tmp_path)
    assert {v.path for v in verifications} == {
        "data/interim/links.parquet",
        "data/interim/texts.parquet",
        "data/processed/ledger.parquet",
    }
    assert all(v.status == "OK" for v in verifications)

    # Re-running build texts is idempotent on ledger counts
    summary_rerun = run_build_texts(
        cfg,
        raw_mail_dir=raw_mail_dir,
        raw_jira_dir=raw_jira_dir,
        root=tmp_path,
        manifest_path=manifest_path,
        salt_path=salt_path,
    )
    assert summary_rerun["ledger_total"] == len(ledger_entries)
