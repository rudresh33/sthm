"""Offline tests for JiraAdapter, completeness fallback, cursor resume, and CLI wiring."""

from __future__ import annotations

import gzip
import json
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import requests

from sthm.cli import main
from sthm.config import JiraSourceConfig
from sthm.ledger import ExclusionLedger
from sthm.manifest import load_manifest, save_manifest, verify_manifest
from sthm.sources.jira import (
    JIRA_ALLOWLIST_FIELDS,
    JIRA_FORBIDDEN_FIELDS,
    JiraAdapter,
    _parse_retry_after,
    build_padded_jql,
)


def _make_issue(
    issue_id: str,
    key: str,
    created: str = "2023-01-05T10:00:00.000+0000",
    *,
    hist_total: int = 1,
    hist_count: int = 1,
    cmt_total: int = 1,
    cmt_count: int = 1,
) -> dict[str, Any]:
    histories = [
        {
            "id": f"h-{issue_id}-{idx}",
            "created": created,
            "items": [
                {
                    "field": "status",
                    "from": "1",
                    "fromString": "Open",
                    "to": "3",
                    "toString": "In Progress",
                }
            ],
        }
        for idx in range(hist_count)
    ]
    comments = [
        {
            "id": f"c-{issue_id}-{idx}",
            "author": {"name": f"JIRAUSER{idx}", "displayName": "Synthetic Dev"},
            "created": created,
            "body": f"Synthetic comment {idx} for {key}.",
        }
        for idx in range(cmt_count)
    ]
    return {
        "id": issue_id,
        "key": key,
        "fields": {
            "created": created,
            "status": {"name": "Open"},
            "resolution": None,
            "priority": {"name": "Major"},
            "issuetype": {"name": "Bug"},
            "project": {"key": key.split("-")[0]},
            "assignee": None,
            "reporter": {"name": "JIRAUSER100", "displayName": "Synthetic Reporter"},
            "summary": f"Synthetic summary for {key}",
            "description": f"Synthetic description for {key}",
            "components": [],
            "fixVersions": [],
            "issuelinks": [],
            "labels": [],
            "comment": {"total": cmt_total, "comments": comments},
        },
        "changelog": {"total": hist_total, "histories": histories},
    }


class FakeResponse:
    def __init__(
        self,
        status_code: int,
        payload: Any = None,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self) -> Any:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)  # type: ignore[arg-type]


RouteHandler = Callable[[str, dict[str, Any], dict[str, str]], FakeResponse]


class FakeSession:
    def __init__(self, handler: RouteHandler) -> None:
        self._handler = handler
        self.requests: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> FakeResponse:
        del timeout
        req_params = dict(params or {})
        req_headers = dict(headers or {})
        self.requests.append((url, req_params, req_headers))
        return self._handler(url, req_params, req_headers)


def _cfg(
    *,
    projects: tuple[str, ...] = ("HADOOP",),
    max_results: int = 100,
    request_interval_s: float = 0.0,
) -> JiraSourceConfig:
    return JiraSourceConfig(
        base_url="https://issues.example.org/jira",
        projects=projects,
        created_from="2023-01-01",
        created_to="2023-01-31",
        request_interval_s=request_interval_s,
        user_agent="sthm-test/0.1.0 (mailto:test@example.org)",
        max_results=max_results,
    )


def test_jql_padding_and_allowlist_exclude_forbidden_fields() -> None:
    jql = build_padded_jql("HADOOP", "2023-01-01", "2023-01-31", pad_days=2)
    assert jql == (
        'project = "HADOOP" AND created >= "2022-12-30" '
        'AND created < "2023-02-03" ORDER BY created ASC, key ASC'
    )
    assert set(JIRA_ALLOWLIST_FIELDS).isdisjoint(JIRA_FORBIDDEN_FIELDS)
    assert not any(f.startswith("customfield_") for f in JIRA_ALLOWLIST_FIELDS)


def test_silent_page_cap_real_count_advancement_and_deterministic_gzip_manifest(
    tmp_path: Path,
) -> None:
    issues = [_make_issue(str(1000 + i), f"HADOOP-{i}") for i in range(1, 6)]
    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})

    def handler(url: str, params: dict[str, Any], headers: dict[str, str]) -> FakeResponse:
        assert headers["User-Agent"] == "sthm-test/0.1.0 (mailto:test@example.org)"
        if url.endswith("/rest/api/2/field"):
            return FakeResponse(200, [{"id": "priority", "name": "Priority"}])
        if url.endswith("/rest/api/2/search"):
            requested_fields = set(str(params["fields"]).split(","))
            assert requested_fields == set(JIRA_ALLOWLIST_FIELDS)
            assert requested_fields.isdisjoint(JIRA_FORBIDDEN_FIELDS)
            assert params["expand"] == "changelog"
            assert params["maxResults"] == 100
            start_at = int(params["startAt"])
            # Server silently caps page size to 2 despite maxResults=100
            return FakeResponse(
                200,
                {
                    "startAt": start_at,
                    "maxResults": 2,
                    "total": 5,
                    "issues": issues[start_at : start_at + 2],
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    session = FakeSession(handler)
    adapter = JiraAdapter(
        _cfg(max_results=100),
        snapshot_utc="2026-12-03T00:00:00Z",
        config_sha256="cfgsha1",
        manifest_path=manifest_path,
        repo_root=tmp_path,
        session=session,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    raw_dir = tmp_path / "data" / "raw" / "jira"
    meta = adapter.fetch(raw_dir)

    search_starts = [p["startAt"] for u, p, _ in session.requests if u.endswith("/search")]
    assert search_starts == [0, 2, 4]
    assert meta.record_count == 5
    assert meta.file_paths == (
        "_fields.json",
        "HADOOP/page-0.jsonl.gz",
        "HADOOP/page-2.jsonl.gz",
        "HADOOP/page-4.jsonl.gz",
    )
    assert (raw_dir / "_fields.json").is_file()
    assert not list(raw_dir.rglob("*.tmp"))

    # Verify deterministic gzip mtime=0 in header bytes 4..8
    page0 = raw_dir / "HADOOP" / "page-0.jsonl.gz"
    mtime = struct.unpack("<I", page0.read_bytes()[4:8])[0]
    assert mtime == 0

    # Manifest verification succeeds cleanly
    statuses = [res.status for res in verify_manifest(manifest_path, root=tmp_path)]
    assert statuses == ["OK", "OK", "OK", "OK"]
    manifest_data = load_manifest(manifest_path)
    assert manifest_data["entries"][0]["config_sha256"] == "cfgsha1"

    # Second fresh fetch produces byte-identical gzip output
    raw_dir_b = tmp_path / "data" / "raw" / "jira_b"
    adapter_b = JiraAdapter(
        _cfg(max_results=100),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=FakeSession(handler),  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    adapter_b.fetch(raw_dir_b)
    assert page0.read_bytes() == (raw_dir_b / "HADOOP" / "page-0.jsonl.gz").read_bytes()


def test_empty_page_stops_pagination_cleanly(tmp_path: Path) -> None:
    def handler(url: str, _params: dict[str, Any], _headers: dict[str, str]) -> FakeResponse:
        if url.endswith("/rest/api/2/field"):
            return FakeResponse(200, [])
        if url.endswith("/rest/api/2/search"):
            return FakeResponse(200, {"startAt": 0, "maxResults": 100, "total": 10, "issues": []})
        raise AssertionError(f"Unexpected URL: {url}")

    adapter = JiraAdapter(
        _cfg(),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=FakeSession(handler),  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    meta = adapter.fetch(tmp_path / "raw")
    assert meta.record_count == 0
    assert meta.file_paths == ("_fields.json",)


def test_truncated_changelog_and_comments_fallback_and_persistent_c04(tmp_path: Path) -> None:
    # HADOOP-1: truncated changelog (1/3) and truncated comments (1/4), recovered by fallback.
    # HADOOP-2: persistent truncation (1/5) -> _sthm_incomplete_history + C04 ledger entry.
    search_issue_1 = _make_issue(
        "2001", "HADOOP-1", hist_total=3, hist_count=1, cmt_total=4, cmt_count=1
    )
    full_issue_1 = _make_issue(
        "2001", "HADOOP-1", hist_total=3, hist_count=3, cmt_total=4, cmt_count=1
    )

    search_issue_2 = _make_issue(
        "2002", "HADOOP-2", hist_total=5, hist_count=1, cmt_total=1, cmt_count=1
    )
    still_trunc_2 = _make_issue(
        "2002", "HADOOP-2", hist_total=5, hist_count=1, cmt_total=1, cmt_count=1
    )

    all_comments_1 = _make_issue("2001", "HADOOP-1", cmt_total=4, cmt_count=4)["fields"]["comment"][
        "comments"
    ]

    def handler(url: str, params: dict[str, Any], _headers: dict[str, str]) -> FakeResponse:
        if url.endswith("/rest/api/2/field"):
            return FakeResponse(200, [])
        if url.endswith("/rest/api/2/search"):
            return FakeResponse(
                200,
                {
                    "startAt": 0,
                    "maxResults": 100,
                    "total": 2,
                    "issues": [search_issue_1, search_issue_2],
                },
            )
        if url.endswith("/rest/api/2/issue/HADOOP-1"):
            return FakeResponse(200, full_issue_1)
        if url.endswith("/rest/api/2/issue/HADOOP-1/comment"):
            c_start = int(params["startAt"])
            return FakeResponse(
                200,
                {
                    "startAt": c_start,
                    "maxResults": 2,
                    "total": 4,
                    "comments": all_comments_1[c_start : c_start + 2],
                },
            )
        if url.endswith("/rest/api/2/issue/HADOOP-2"):
            return FakeResponse(200, still_trunc_2)
        raise AssertionError(f"Unexpected URL: {url}")

    ledger = ExclusionLedger(config_sha256="cfgsha")
    adapter = JiraAdapter(
        _cfg(),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=FakeSession(handler),  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
        ledger=ledger,
    )
    raw_dir = tmp_path / "raw"
    adapter.fetch(raw_dir)
    records = list(adapter.iter_records(raw_dir))
    assert len(records) == 2

    rec1, rec2 = records
    assert "_sthm_incomplete_history" not in rec1
    assert len(rec1["changelog"]["histories"]) == 3
    assert len(rec1["fields"]["comment"]["comments"]) == 4

    assert rec2["_sthm_incomplete_history"] is True
    assert len(ledger.entries) == 1
    assert ledger.entries[0].rule_id == "C04_incomplete_history"
    assert ledger.entries[0].entity_id == "2002"
    assert ledger.entries[0].detail == "changelog=1/5"


def test_numeric_id_dedup_across_moved_issue_keys_and_numeric_page_sort(tmp_path: Path) -> None:
    # Create 11 issues across 2 projects where issue id "5001" moved from HADOOP-10 to HDFS-99
    hadoop_issues = [_make_issue(str(5000 + i), f"HADOOP-{i}") for i in range(1, 12)]
    moved_duplicate = _make_issue("5001", "HDFS-99")
    hdfs_unique = _make_issue("6001", "HDFS-1")

    def handler(url: str, params: dict[str, Any], _headers: dict[str, str]) -> FakeResponse:
        if url.endswith("/rest/api/2/field"):
            return FakeResponse(200, [])
        if url.endswith("/rest/api/2/search"):
            jql = str(params["jql"])
            start_at = int(params["startAt"])
            if 'project = "HADOOP"' in jql:
                return FakeResponse(
                    200,
                    {
                        "startAt": start_at,
                        "maxResults": 2,
                        "total": len(hadoop_issues),
                        "issues": hadoop_issues[start_at : start_at + 2],
                    },
                )
            if 'project = "HDFS"' in jql:
                return FakeResponse(
                    200,
                    {
                        "startAt": start_at,
                        "maxResults": 2,
                        "total": 2,
                        "issues": [moved_duplicate, hdfs_unique][start_at : start_at + 2],
                    },
                )
        raise AssertionError(f"Unexpected URL: {url}")

    ledger = ExclusionLedger(config_sha256="cfgsha")
    adapter = JiraAdapter(
        _cfg(projects=("HADOOP", "HDFS"), max_results=2),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=FakeSession(handler),  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
        ledger=ledger,
    )
    raw_dir = tmp_path / "raw"
    meta = adapter.fetch(raw_dir)
    # 11 unique from HADOOP + 1 unique from HDFS = 12
    assert meta.record_count == 12
    records = list(adapter.iter_records(raw_dir))
    assert len(records) == 12
    assert [r["key"] for r in records[:3]] == ["HADOOP-1", "HADOOP-2", "HADOOP-3"]
    # Verify numeric sort: page-2.jsonl.gz precedes page-10.jsonl.gz
    hadoop_pages = [p for p in meta.file_paths if p.startswith("HADOOP/")]
    assert hadoop_pages.index("HADOOP/page-2.jsonl.gz") < hadoop_pages.index(
        "HADOOP/page-10.jsonl.gz"
    )

    assert any(e.rule_id == "C05_moved_duplicate" and e.entity_id == "5001" for e in ledger.entries)


def test_resumable_cursor_after_connection_drop_and_max_pages(tmp_path: Path) -> None:
    issues = [_make_issue(str(7000 + i), f"HADOOP-{i}") for i in range(1, 5)]
    offline = {"down": True}

    def handler(url: str, params: dict[str, Any], _headers: dict[str, str]) -> FakeResponse:
        if url.endswith("/rest/api/2/field"):
            return FakeResponse(200, [{"id": "status"}])
        if url.endswith("/rest/api/2/search"):
            start_at = int(params["startAt"])
            if start_at == 2 and offline["down"]:
                raise requests.ConnectionError("Simulated Wi-Fi drop")
            return FakeResponse(
                200,
                {
                    "startAt": start_at,
                    "maxResults": 2,
                    "total": 4,
                    "issues": issues[start_at : start_at + 2],
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    raw_dir = tmp_path / "raw"
    session1 = FakeSession(handler)
    adapter1 = JiraAdapter(
        _cfg(max_results=2),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=session1,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    with pytest.raises(requests.ConnectionError):
        adapter1.fetch(raw_dir, resume=True)

    # Page 0 and _fields.json are already safely committed on disk
    assert (raw_dir / "_fields.json").is_file()
    assert (raw_dir / "HADOOP" / "page-0.jsonl.gz").is_file()

    # Restore connectivity and resume with max_pages=1 -> fetches only page-2
    offline["down"] = False
    session2 = FakeSession(handler)
    adapter2 = JiraAdapter(
        _cfg(max_results=2),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=session2,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
        max_pages=1,
    )
    meta2 = adapter2.fetch(raw_dir, resume=True)
    assert meta2.record_count == 4
    assert [u.rsplit("/", 1)[-1] for u, _, _ in session2.requests] == ["search"]
    assert session2.requests[0][1]["startAt"] == 2


def test_transport_errors_retry_with_backoff_and_exhaustion(tmp_path: Path) -> None:
    sleeps: list[float] = []
    attempts = {"search": 0}

    def transient_handler(
        url: str,
        _params: dict[str, Any],
        _headers: dict[str, str],
    ) -> FakeResponse:
        if url.endswith("/rest/api/2/field"):
            return FakeResponse(200, [])
        if url.endswith("/rest/api/2/search"):
            attempts["search"] += 1
            if attempts["search"] == 1:
                raise requests.exceptions.ChunkedEncodingError("Response ended prematurely")
            if attempts["search"] == 2:
                raise requests.exceptions.Timeout("Read timed out")
            return FakeResponse(
                200,
                {
                    "startAt": 0,
                    "maxResults": 100,
                    "total": 1,
                    "issues": [_make_issue("8101", "HADOOP-1")],
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    adapter = JiraAdapter(
        _cfg(request_interval_s=0.0),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=FakeSession(transient_handler),  # type: ignore[arg-type]
        sleep_fn=sleeps.append,
    )
    meta = adapter.fetch(tmp_path / "raw_ok")
    assert meta.record_count == 1
    assert attempts["search"] == 3
    assert sleeps == [1.0, 2.0]

    exhaust_sleeps: list[float] = []
    exhaust_calls = {"n": 0}

    def always_timeout(
        url: str,
        _params: dict[str, Any],
        _headers: dict[str, str],
    ) -> FakeResponse:
        if url.endswith("/rest/api/2/field"):
            return FakeResponse(200, [])
        exhaust_calls["n"] += 1
        raise requests.exceptions.Timeout("Persistent timeout")

    exhaust_adapter = JiraAdapter(
        _cfg(request_interval_s=0.0),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=FakeSession(always_timeout),  # type: ignore[arg-type]
        sleep_fn=exhaust_sleeps.append,
    )
    with pytest.raises(requests.exceptions.Timeout):
        exhaust_adapter.fetch(tmp_path / "raw_fail")
    assert exhaust_calls["n"] == 6
    assert exhaust_sleeps == [1.0, 2.0, 4.0, 8.0, 16.0]

    cap_sleeps: list[float] = []

    def always_chunked(
        url: str,
        _params: dict[str, Any],
        _headers: dict[str, str],
    ) -> FakeResponse:
        if url.endswith("/rest/api/2/field"):
            return FakeResponse(200, [])
        raise requests.exceptions.ChunkedEncodingError("Response ended prematurely")

    cap_adapter = JiraAdapter(
        _cfg(request_interval_s=0.0),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=FakeSession(always_chunked),  # type: ignore[arg-type]
        sleep_fn=cap_sleeps.append,
        max_retries=7,
    )
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        cap_adapter.fetch(tmp_path / "raw_cap")
    assert cap_sleeps == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0]


def test_rate_limit_429_retry_after_503_backoff_and_politeness_pacing(tmp_path: Path) -> None:
    sleeps: list[float] = []
    clock = {"now": 100.0}

    def fake_monotonic() -> float:
        return clock["now"]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    attempts = {"search": 0}

    def handler(url: str, _params: dict[str, Any], _headers: dict[str, str]) -> FakeResponse:
        if url.endswith("/rest/api/2/field"):
            return FakeResponse(200, [])
        if url.endswith("/rest/api/2/search"):
            attempts["search"] += 1
            if attempts["search"] == 1:
                return FakeResponse(429, headers={"Retry-After": "3"})
            if attempts["search"] == 2:
                return FakeResponse(503)
            return FakeResponse(
                200,
                {
                    "startAt": 0,
                    "maxResults": 100,
                    "total": 1,
                    "issues": [_make_issue("8001", "HADOOP-1")],
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    adapter = JiraAdapter(
        _cfg(request_interval_s=1.0),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=FakeSession(handler),  # type: ignore[arg-type]
        sleep_fn=fake_sleep,
        monotonic_fn=fake_monotonic,
        backoff_factor=0.5,
    )
    meta = adapter.fetch(tmp_path / "raw")
    assert meta.record_count == 1
    # Expected sleeps:
    # 1.0s before first search (pacing after /field),
    # 3.0s from 429 Retry-After,
    # 1.0s from 503 exponential backoff (0.5 * 2**1 = 1.0).
    assert sleeps == [1.0, 3.0, 1.0]

    # Verify default session builds urllib3.Retry adapter
    default_adapter = JiraAdapter(_cfg())
    https_adapter = default_adapter._session.get_adapter("https://issues.example.org")
    assert https_adapter.max_retries.status_forcelist == (429, 500, 502, 503, 504)
    assert https_adapter.max_retries.respect_retry_after_header is True

    # Verify HTTP-date Retry-After parsing (past date clamps to 0.0, future date > 0.0)
    assert _parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0.0
    assert _parse_retry_after("Wed, 21 Oct 2099 07:28:00 GMT") > 0.0


def test_cli_fetch_jira_offline_and_flag_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "\n".join(
            [
                "schema_version: 1",
                "status: draft",
                "study_id: cli-test",
                'snapshot_utc: "2026-12-03T00:00:00Z"',
                "seed: 1",
                "n_jobs: 2",
                "sources:",
                "  jira:",
                '    base_url: "https://issues.example.org/jira"',
                "    projects: [HADOOP, HDFS]",
                '    created_from: "2023-01-01"',
                '    created_to: "2023-01-31"',
                "    request_interval_s: 0.0",
                '    user_agent: "sthm-test/0.1.0 (mailto:test@example.org)"',
            ]
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})

    def handler(url: str, params: dict[str, Any], _headers: dict[str, str]) -> FakeResponse:
        if url.endswith("/rest/api/2/field"):
            return FakeResponse(200, [{"id": "status"}])
        if url.endswith("/rest/api/2/search"):
            assert 'project = "HDFS"' in str(params["jql"])
            return FakeResponse(
                200,
                {
                    "startAt": 0,
                    "maxResults": 100,
                    "total": 1,
                    "issues": [_make_issue("9001", "HDFS-1")],
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(
        JiraAdapter,
        "_build_session",
        lambda self: FakeSession(handler),  # type: ignore[assignment,return-value]
    )

    rc_bad_proj = main(
        [
            "fetch",
            "jira",
            "--config",
            str(cfg_path),
            "--projects",
            "UNKNOWN",
            "--root",
            str(tmp_path),
        ]
    )
    assert rc_bad_proj == 2

    rc_bad_pages = main(
        [
            "fetch",
            "jira",
            "--config",
            str(cfg_path),
            "--max-pages",
            "0",
            "--root",
            str(tmp_path),
        ]
    )
    assert rc_bad_pages == 2

    rc_ok = main(
        [
            "fetch",
            "jira",
            "--config",
            str(cfg_path),
            "--projects",
            "HDFS",
            "--max-pages",
            "1",
            "--root",
            str(tmp_path),
        ]
    )
    assert rc_ok == 0
    out = capsys.readouterr().out
    assert "STHM fetch jira OK" in out
    assert "records=1" in out

    page_path = tmp_path / "data" / "raw" / "jira" / "HDFS" / "page-0.jsonl.gz"
    with gzip.open(page_path, "rt", encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    assert len(rows) == 1
    assert rows[0]["key"] == "HDFS-1"
