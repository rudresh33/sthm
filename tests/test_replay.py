"""Offline unit and integration tests for Jira reverse-replay and cohort pipeline."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from sthm.cli import main
from sthm.landmark.cohort import LandmarkCfg, admit, run_build_cohort
from sthm.landmark.labels import label_issue
from sthm.landmark.replay import (
    DAY_MS,
    EXCL_MOVED_DUPLICATE,
    EXCL_NOT_FAMILY_T0,
    STATS,
    Exclusion,
    Inconsistent,
    build_ctx,
    parse_issue,
    parse_ts,
    reverse_replay,
)
from sthm.manifest import save_manifest, verify_manifest

C0 = 1_577_836_800_000  # 2020-01-01T00:00:00Z
CFG = LandmarkCfg(
    snapshot=C0 + 1000 * DAY_MS,
    created_lo=C0 - 30 * DAY_MS,
    created_hi=C0 + 400 * DAY_MS,
)
T0 = CFG.t0(C0)
HE = CFG.h_end(C0)


def _iso_ms(ms: int) -> str:
    from datetime import UTC, datetime

    dt = datetime.fromtimestamp(ms // 1000, UTC)
    return f"{dt:%Y-%m-%dT%H:%M:%S}.{ms % 1000:03d}+0000"


def _item(
    field: str,
    field_id: str,
    a: tuple[str | None, str | None] | None,
    b: tuple[str | None, str | None] | None,
    *,
    fieldtype: str | None = None,
) -> dict[str, Any]:
    a_id, a_s = a or (None, None)
    b_id, b_s = b or (None, None)
    out: dict[str, Any] = {
        "field": field,
        "fieldId": field_id,
        "from": a_id,
        "fromString": a_s,
        "to": b_id,
        "toString": b_s,
    }
    if fieldtype is not None:
        out["fieldtype"] = fieldtype
    return out


def _base_doc(
    *,
    iid: str = "100",
    key: str = "HDFS-100",
    created: str = "2020-01-01T00:00:00.000+0000",
    status: tuple[str | None, str | None] = ("1", "Open"),
    resolution: tuple[str | None, str | None] | None = None,
    priority: tuple[str | None, str | None] = ("3", "Major"),
    issuetype: tuple[str | None, str | None] = ("1", "Bug"),
    project: dict[str, Any] | None = None,
    assignee: dict[str, Any] | None = None,
    reporter: dict[str, Any] | None = None,
    summary: str = "Synthetic issue",
    description: str = "Synthetic description",
    components: list[dict[str, Any]] | None = None,
    fix_versions: list[dict[str, Any]] | None = None,
    issuelinks: list[dict[str, Any]] | None = None,
    labels: list[str] | None = None,
    histories: list[dict[str, Any]] | None = None,
    hist_total: int | None = None,
    comments: list[dict[str, Any]] | None = None,
    cmt_total: int | None = None,
) -> dict[str, Any]:
    proj_obj = project or {"id": "P1", "key": key.rsplit("-", 1)[0], "name": "HDFS"}
    rep_obj = reporter or {"key": "u1", "name": "u1", "displayName": "User One"}
    hist_list = list(histories or [])
    cmt_list = list(comments or [])
    return {
        "id": iid,
        "key": key,
        "fields": {
            "created": created,
            "status": {"id": status[0], "name": status[1]},
            "resolution": None
            if resolution is None
            else {"id": resolution[0], "name": resolution[1]},
            "priority": {"id": priority[0], "name": priority[1]},
            "issuetype": {"id": issuetype[0], "name": issuetype[1]},
            "project": proj_obj,
            "assignee": assignee,
            "reporter": rep_obj,
            "summary": summary,
            "description": description,
            "components": list(components or []),
            "fixVersions": list(fix_versions or []),
            "issuelinks": list(issuelinks or []),
            "labels": list(labels or []),
            "comment": {
                "total": len(cmt_list) if cmt_total is None else cmt_total,
                "comments": cmt_list,
            },
        },
        "changelog": {
            "total": len(hist_list) if hist_total is None else hist_total,
            "histories": hist_list,
        },
    }


def test_parse_ts_formats_offsets_and_rejects_naive() -> None:
    base = 1_577_836_800_000  # 2020-01-01T00:00:00.000Z
    assert parse_ts("2020-01-01T00:00:00Z") == base
    assert parse_ts("2020-01-01T00:00:00.5+0000") == base + 500
    assert parse_ts("2020-01-01T00:00:00.123999+00:00") == base + 123
    assert parse_ts("2020-01-01T05:30:00.000+0530") == base
    assert parse_ts("2019-12-31T20:00:00.000-04:00") == base

    for bad in (
        "2020-01-01T00:00:00",
        "2020-01-01 00:00:00Z",
        "2020-01-01T00:00:00z",
        "2020-02-30T00:00:00Z",
        "2020-01-01T00:00:00+2500",
        "not-a-timestamp",
    ):
        with pytest.raises(Inconsistent) as exc_info:
            parse_ts(bad)
        assert exc_info.value.sub == "ts_unparseable"


def test_ts_created_skew_tolerance_and_rejection() -> None:
    doc_ok = _base_doc(
        histories=[
            {
                "id": "10",
                "created": _iso_ms(C0 - 1500),
                "items": [_item("status", "status", ("1", "Open"), ("3", "In Progress"))],
            }
        ],
        status=("3", "In Progress"),
    )
    iss_ok = parse_issue(doc_ok)
    rp_ok = reverse_replay(iss_ok, T0, HE, build_ctx([iss_ok]), verify_forward=True)
    assert rp_ok.t0.status[1] == "In Progress"

    doc_bad = _base_doc(
        histories=[
            {
                "id": "10",
                "created": _iso_ms(C0 - 2500),
                "items": [_item("status", "status", ("1", "Open"), ("3", "In Progress"))],
            }
        ],
        status=("3", "In Progress"),
    )
    iss_bad = parse_issue(doc_bad)
    with pytest.raises(Inconsistent) as exc_info:
        reverse_replay(iss_bad, T0, HE, build_ctx([iss_bad]))
    assert exc_info.value.sub == "ts_before_created"


def test_scalar_id_first_resolution_null_likes_and_soft_text_drift() -> None:
    STATS.reset()
    doc = _base_doc(
        status=("3", "In Progress"),
        resolution=("-1", "Unresolved"),
        priority=("2", "Critical Renamed"),
        assignee={"key": "JIRAUSER9", "name": "JIRAUSER9", "displayName": "Dev"},
        description="  hello\r\nworld  ",
        histories=[
            {
                "id": "10",
                "created": _iso_ms(C0 + 2 * DAY_MS),
                "items": [
                    _item("priority", "priority", ("3", "Major"), ("2", "Critical")),
                    _item("description", "description", (None, "birth\r\ntext"), (None, "drifted")),
                    _item("assignee", "assignee", (None, None), ("jdoe", "Jane Doe")),
                ],
            },
            {
                "id": "20",
                "created": _iso_ms(C0 + 3 * DAY_MS),
                "items": [
                    _item("status", "status", ("1", "Open"), ("3", "In Progress")),
                    _item("resolution", "resolution", ("-1", "Unresolved"), (None, None)),
                ],
            },
        ],
    )
    iss = parse_issue(doc)
    ctx = build_ctx([iss])
    rp = reverse_replay(iss, T0, HE, ctx, verify_forward=True)
    assert rp.birth.priority == ("3", "Major")
    assert rp.t0.priority == ("2", "Critical Renamed")
    assert rp.t0.desc_len == len("hello\nworld")
    assert rp.birth.desc_len == len("birth\ntext")
    assert rp.t0.has_assignee is True
    assert rp.birth.has_assignee is False
    assert STATS.soft["identity_drift:assignee"] >= 1
    assert STATS.soft["text_drift:description"] >= 1


def test_multi_value_sets_dual_mode_labels_and_ignored_fields() -> None:
    STATS.reset()
    doc = _base_doc(
        components=[{"id": "10", "name": "c10"}, {"id": "20", "name": "c20"}],
        fix_versions=[{"id": "1", "name": "v1"}],
        issuelinks=[
            {
                "type": {"name": "Relates", "outward": "relates to", "inward": "is related to"},
                "outwardIssue": {"key": "HDFS-200"},
            }
        ],
        labels=["alpha", "beta"],
        histories=[
            {
                "id": "1",
                "created": _iso_ms(C0 + DAY_MS),
                "items": [
                    _item("Component", "components", None, ("10", "c10")),
                    _item("Component", "components", None, ("30", "c30")),
                    _item("Fix Version", "fixVersions", None, ("1", "v1")),
                    _item(
                        "Link", "issuelinks", None, ("HDFS-200", "This issue relates to HDFS-200")
                    ),
                    _item("labels", "labels", (None, "gamma"), (None, "alpha beta")),
                    _item("RemoteIssueLink", "RemoteIssueLink", None, ("99", "PR #99")),
                    _item("Parent", "Parent", None, ("HDFS-1", "HDFS-1")),
                    _item("Sprint", "Sprint", None, ("5", "Sprint 5")),
                    _item("Attachment", "Attachment", None, ("1", "patch.txt")),
                    _item("Workflow", "Workflow", ("w1", "W1"), ("w2", "W2")),
                    _item("Custom", "customfield_12345", None, ("1", "val"), fieldtype="custom"),
                ],
            },
            {
                "id": "2",
                "created": _iso_ms(C0 + 2 * DAY_MS),
                "items": [
                    _item("Component", "components", ("30", "c30"), None),
                    _item("Component", "components", None, ("20", "c20")),
                ],
            },
        ],
    )
    iss = parse_issue(doc)
    rp = reverse_replay(iss, T0, HE, build_ctx([iss]), verify_forward=True)
    assert rp.t0.n_comps == 2
    assert rp.t0.n_fixv == 1
    assert rp.t0.n_links == 1
    assert rp.birth.n_comps == 0
    assert rp.birth.n_links == 0
    assert STATS.ignored_fields["_ignored:remoteissuelink"] >= 1
    assert STATS.ignored_fields["_ignored:customfield"] >= 1


def test_set_impossible_states_raise_c06_subs() -> None:
    doc_rm = _base_doc(
        components=[{"id": "10", "name": "c10"}],
        histories=[
            {
                "id": "1",
                "created": _iso_ms(C0 + DAY_MS),
                "items": [_item("Component", "components", ("10", "c10"), None)],
            }
        ],
    )
    iss_rm = parse_issue(doc_rm)
    with pytest.raises(Inconsistent) as exc_rm:
        reverse_replay(iss_rm, T0, HE, build_ctx([iss_rm]))
    assert exc_rm.value.sub == "remove_inverse_present"

    doc_swap = _base_doc(
        components=[{"id": "10", "name": "c10"}],
        histories=[
            {
                "id": "1",
                "created": _iso_ms(C0 + DAY_MS),
                "items": [_item("Component", "components", ("10", "c10"), ("20", "c20"))],
            }
        ],
    )
    iss_swap = parse_issue(doc_swap)
    with pytest.raises(Inconsistent) as exc_swap:
        reverse_replay(iss_swap, T0, HE, build_ctx([iss_swap]))
    assert exc_swap.value.sub == "swap_inverse"

    doc_empty = _base_doc(
        histories=[
            {
                "id": "1",
                "created": _iso_ms(C0 + DAY_MS),
                "items": [_item("Component", "components", None, None)],
            }
        ],
    )
    iss_empty = parse_issue(doc_empty)
    with pytest.raises(Inconsistent) as exc_empty:
        reverse_replay(iss_empty, T0, HE, build_ctx([iss_empty]))
    assert exc_empty.value.sub == "empty_delta"


def test_moved_issues_alias_map_family_filter_and_conflict() -> None:
    # Issue moved INTO Hadoop family after t0 -> excluded by NOT_FAMILY_T0
    moved_in = parse_issue(
        _base_doc(
            iid="201",
            key="HADOOP-201",
            project={"id": "P_HADOOP", "key": "HADOOP"},
            histories=[
                {
                    "id": "10",
                    "created": _iso_ms(C0 + 25 * DAY_MS),
                    "items": [
                        _item("Key", "key", (None, "EXT-9"), (None, "HADOOP-201")),
                        _item("project", "project", ("P_EXT", "EXT"), ("P_HADOOP", "HADOOP")),
                    ],
                }
            ],
        )
    )
    # Issue moved across family projects with link target pointing to moved_in's old key
    linker = parse_issue(
        _base_doc(
            iid="202",
            key="YARN-50",
            project={"id": "P_YARN", "key": "YARN"},
            issuelinks=[
                {
                    "type": {"name": "Relates", "outward": "relates to", "inward": "relates to"},
                    "outwardIssue": {"key": "HADOOP-201"},
                }
            ],
            histories=[
                {
                    "id": "11",
                    "created": _iso_ms(C0 + 5 * DAY_MS),
                    "items": [
                        _item("Link", "issuelinks", None, ("EXT-9", "This issue relates to EXT-9"))
                    ],
                }
            ],
        )
    )
    ctx = build_ctx([moved_in, linker])
    assert ctx.canon("EXT-9") == "HADOOP-201"
    assert admit(moved_in, CFG, ctx) is EXCL_NOT_FAMILY_T0
    rp_linker = reverse_replay(linker, T0, HE, ctx, verify_forward=True)
    assert rp_linker.t0.n_links == 1
    assert rp_linker.birth.n_links == 0

    # Two distinct iids claiming the same historical key -> both flagged C06:alias_conflict
    dup_a = parse_issue(
        _base_doc(
            iid="301",
            key="HADOOP-301",
            histories=[
                {
                    "id": "1",
                    "created": _iso_ms(C0 + 2 * DAY_MS),
                    "items": [_item("Key", "key", (None, "SHARED-1"), (None, "HADOOP-301"))],
                }
            ],
        )
    )
    dup_b = parse_issue(
        _base_doc(
            iid="302",
            key="HDFS-302",
            histories=[
                {
                    "id": "1",
                    "created": _iso_ms(C0 + 3 * DAY_MS),
                    "items": [_item("Key", "key", (None, "SHARED-1"), (None, "HDFS-302"))],
                }
            ],
        )
    )
    ctx_dup = build_ctx([dup_a, dup_b])
    res_a = admit(dup_a, CFG, ctx_dup)
    res_b = admit(dup_b, CFG, ctx_dup)
    assert isinstance(res_a, Exclusion) and res_a.rule_id == "C06_replay_inconsistent"
    assert res_a.sub == "alias_conflict"
    assert isinstance(res_b, Exclusion) and res_b.rule_id == "C06_replay_inconsistent"
    assert res_b.sub == "alias_conflict"


def test_gdpr_uid_map_keeps_jirauser_opaque() -> None:
    doc = _base_doc(
        assignee={"key": "JIRAUSER55", "name": "JIRAUSER55", "displayName": "Same Display"},
        reporter={"key": "JIRAUSER55", "name": "JIRAUSER55", "displayName": "Same Display"},
        comments=[
            {
                "author": {"key": "JIRAUSER77", "name": "jdoe", "displayName": "Same Display"},
                "created": _iso_ms(C0 + 2 * DAY_MS),
                "body": "Comment from mapped user.",
            }
        ],
    )
    iss = parse_issue(doc)
    ctx = build_ctx([iss])
    assert ctx.user("JIRAUSER55") == "jirauser55"
    assert ctx.user("jdoe") == "jirauser77"
    assert ctx.user("JIRAUSER55") != ctx.user("jdoe")


def test_same_ms_numeric_gid_tie_reordering_and_ambiguity() -> None:
    # String gids "99" and "100" must sort numerically (99 < 100), not lexicographically
    doc_num = _base_doc(
        status=("3", "In Progress"),
        histories=[
            {
                "id": "99",
                "created": _iso_ms(C0 + 5 * DAY_MS),
                "items": [_item("status", "status", ("1", "Open"), ("4", "Reopened"))],
            },
            {
                "id": "100",
                "created": _iso_ms(C0 + 5 * DAY_MS),
                "items": [_item("status", "status", ("4", "Reopened"), ("3", "In Progress"))],
            },
        ],
    )
    iss_num = parse_issue(doc_num)
    rp_num = reverse_replay(iss_num, T0, HE, build_ctx([iss_num]), verify_forward=True)
    assert rp_num.t0.status == ("3", "In Progress")
    assert rp_num.birth.status == ("1", "Open")

    # Swapped gids at same ms where only 1 permutation closes the chain -> tie_reordered
    STATS.reset()
    doc_retry = _base_doc(
        status=("3", "In Progress"),
        histories=[
            {
                "id": "101",
                "created": _iso_ms(C0 + 5 * DAY_MS),
                "items": [_item("status", "status", ("4", "Reopened"), ("3", "In Progress"))],
            },
            {
                "id": "102",
                "created": _iso_ms(C0 + 5 * DAY_MS),
                "items": [_item("status", "status", ("1", "Open"), ("4", "Reopened"))],
            },
        ],
    )
    iss_retry = parse_issue(doc_retry)
    rp_retry = reverse_replay(iss_retry, T0, HE, build_ctx([iss_retry]), verify_forward=True)
    assert rp_retry.birth.status == ("1", "Open")
    assert STATS.soft["tie_reordered"] == 1

    # Duplicate cycle at same ms where 2 permutations produce valid chains -> tie_ambiguous
    doc_ambig = _base_doc(
        status=("1", "Open"),
        histories=[
            {
                "id": "201",
                "created": _iso_ms(C0 + 5 * DAY_MS),
                "items": [_item("status", "status", ("3", "In Progress"), ("1", "Open"))],
            },
            {
                "id": "202",
                "created": _iso_ms(C0 + 5 * DAY_MS),
                "items": [_item("status", "status", ("1", "Open"), ("3", "In Progress"))],
            },
            {
                "id": "203",
                "created": _iso_ms(C0 + 5 * DAY_MS),
                "items": [_item("status", "status", ("1", "Open"), ("3", "In Progress"))],
            },
            {
                "id": "204",
                "created": _iso_ms(C0 + 5 * DAY_MS),
                "items": [_item("status", "status", ("3", "In Progress"), ("1", "Open"))],
            },
        ],
    )
    iss_ambig = parse_issue(doc_ambig)
    with pytest.raises(Inconsistent) as exc_ambig:
        reverse_replay(iss_ambig, T0, HE, build_ctx([iss_ambig]))
    assert exc_ambig.value.sub == "tie_ambiguous"


def test_silent_drop_r5_issuelinks_not_exempted_by_move() -> None:
    doc_link_drop = _base_doc(
        key="HDFS-400",
        histories=[
            {
                "id": "1",
                "created": _iso_ms(C0 + 2 * DAY_MS),
                "items": [
                    _item("Link", "issuelinks", None, ("HDFS-99", "This issue relates to HDFS-99"))
                ],
            },
            {
                "id": "2",
                "created": _iso_ms(C0 + 5 * DAY_MS),
                "items": [
                    _item("Key", "key", (None, "HADOOP-400"), (None, "HDFS-400")),
                    _item("project", "project", ("P0", "HADOOP"), ("P1", "HDFS")),
                ],
            },
        ],
    )
    iss = parse_issue(doc_link_drop)
    # Key chain: HADOOP-400 -> HDFS-400; link drop is pre-t0 and issuelinks is not scoped
    with pytest.raises(Inconsistent) as exc_info:
        reverse_replay(iss, T0, HE, build_ctx([iss]))
    assert exc_info.value.sub == "silent_drop_pre_t0"


def test_minimal_fixture_replays_and_labels_cleanly(minimal_jira_issue_path: Path) -> None:
    doc = json.loads(minimal_jira_issue_path.read_text(encoding="utf-8"))
    iss = parse_issue(doc)
    ctx = build_ctx([iss])
    cfg = LandmarkCfg(
        snapshot=parse_ts("2023-06-01T00:00:00Z"),
        created_lo=parse_ts("2023-01-01T00:00:00Z"),
        created_hi=parse_ts("2023-02-01T00:00:00Z"),
    )
    adm = admit(iss, cfg, ctx, verify_forward=True)
    assert not isinstance(adm, Exclusion)
    assert adm.row.project == "HADOOP"
    assert adm.row.has_assignee_t0 is True
    lab = label_issue(iss, adm.rp, cfg, ctx)
    assert not isinstance(lab, Exclusion)
    assert lab.y == 0


def test_cli_build_cohort_splits_test_labels_safely(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "\n".join(
            [
                "schema_version: 1",
                "status: draft",
                "study_id: cli-cohort-test",
                'snapshot_utc: "2025-03-01T00:00:00Z"',
                "seed: 42",
                "n_jobs: 2",
                "sources:",
                "  jira:",
                '    base_url: "https://issues.example.org/jira"',
                "    projects: [HADOOP, HDFS, YARN, MAPREDUCE]",
                '    created_from: "2020-01-01"',
                '    created_to: "2024-12-31"',
                "    request_interval_s: 0.0",
                '    user_agent: "sthm-test/0.1.0 (mailto:test@example.org)"',
                "landmark:",
                "  W_days: 14",
                "  H_days: 90",
                "split:",
                '  train_end: "2022-06-30"',
                '  val_end: "2023-12-31"',
                "  embargo_days: 90",
                "features:",
                "  default: deny",
                "  model_B_structural:",
                "    - project",
                "    - issue_type",
                "    - priority_t0",
                "    - status_t0",
                "    - has_assignee_t0",
                "    - n_components_t0",
                "    - has_fix_version_t0",
                "    - n_issue_links_t0",
                "    - description_len_t0",
                "    - n_changelog_events_pre_t0",
                "    - days_since_last_changelog_event_t0",
                "    - reporter_prior_issues_asof_t0",
            ]
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})

    # Train (2021), val (2023), test (2024), C01, C03, C06, and C05 duplicate
    docs = [
        _base_doc(iid="1", key="HADOOP-1", created="2021-03-01T00:00:00.000+0000"),
        _base_doc(
            iid="2",
            key="HDFS-2",
            created="2023-03-01T00:00:00.000+0000",
            status=("3", "In Progress"),
            histories=[
                {
                    "id": "1",
                    "created": "2023-03-25T00:00:00.000+0000",
                    "items": [_item("status", "status", ("1", "Open"), ("3", "In Progress"))],
                }
            ],
        ),
        _base_doc(iid="3", key="YARN-3", created="2024-03-01T00:00:00.000+0000"),
        _base_doc(
            iid="4",
            key="HADOOP-4",
            created="2021-05-01T00:00:00.000+0000",
            status=("5", "Resolved"),
            resolution=("1", "Fixed"),
            histories=[
                {
                    "id": "1",
                    "created": "2021-05-03T00:00:00.000+0000",
                    "items": [
                        _item("status", "status", ("1", "Open"), ("5", "Resolved")),
                        _item("resolution", "resolution", None, ("1", "Fixed")),
                    ],
                }
            ],
        ),
        _base_doc(iid="5", key="HDFS-5", created="2024-12-15T00:00:00.000+0000"),
        _base_doc(
            iid="6",
            key="HADOOP-6",
            created="2021-06-01T00:00:00.000+0000",
            status=("3", "In Progress"),
            histories=[
                {
                    "id": "1",
                    "created": "2021-06-03T00:00:00.000+0000",
                    "items": [_item("status", "status", ("1", "Open"), ("999", "Wrong"))],
                }
            ],
        ),
        # Duplicate issue id to test C05_moved_duplicate in cohort build
        _base_doc(iid="1", key="HADOOP-1", created="2021-03-01T00:00:00.000+0000"),
    ]

    page_path = tmp_path / "data" / "raw" / "jira" / "HADOOP" / "page-0.jsonl.gz"
    page_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(page_path, "wb") as gz_fh:
        for d in docs:
            gz_fh.write((json.dumps(d) + "\n").encode("utf-8"))

    rc = main(
        [
            "build",
            "cohort",
            "--config",
            str(cfg_path),
            "--root",
            str(tmp_path),
        ]
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "STHM build cohort OK" in stdout
    assert "cohort=3 (train=1, val=1, test=1, embargo=0)" in stdout
    assert "test_stalled" not in stdout
    assert "val_stalled" not in stdout

    issues_table = pq.read_table(tmp_path / "data" / "interim" / "issues_t0.parquet").to_pylist()
    by_iid = {row["iid"]: row for row in issues_table}
    assert set(by_iid) == {1, 2, 3}
    assert by_iid[1]["split_era"] == "train" and by_iid[1]["y"] == 1
    assert by_iid[2]["split_era"] == "val" and by_iid[2]["y"] == 0
    assert by_iid[3]["split_era"] == "test"
    assert by_iid[3]["y"] is None
    assert by_iid[3]["qualifying_kinds"] is None
    assert by_iid[3]["n_qualifying"] is None
    assert by_iid[3]["first_qualifying_ms"] is None

    ledger_summary = json.loads(
        (tmp_path / "artifacts" / "ledger_summary.json").read_text(encoding="utf-8")
    )
    assert ledger_summary["by_rule_id"] == {
        "C01_resolved_before_t0": 1,
        "C03_incomplete_followup": 1,
        "C05_moved_duplicate": 1,
        "C06_replay_inconsistent": 1,
    }

    audit = json.loads((tmp_path / "artifacts" / "replay_audit.json").read_text(encoding="utf-8"))
    assert audit["c06_count"] == 1
    assert audit["era_row_counts"] == {"embargo": 0, "test": 1, "train": 1, "val": 1}
    assert audit["train_only_stalled_count"] == 1
    assert "test_stalled" not in json.dumps(audit)
    assert "val_stalled" not in json.dumps(audit)

    # Verify manifest entries cleanly without reading labels_test.parquet contents
    verifications = verify_manifest(manifest_path, root=tmp_path)
    assert [v.status for v in verifications] == ["OK", "OK", "OK"]
    assert EXCL_MOVED_DUPLICATE.rule_id == "C05_moved_duplicate"
    assert isinstance(run_build_cohort, object)
