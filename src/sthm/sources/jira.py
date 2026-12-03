"""Apache JIRA Data Center REST API v2 source adapter."""

from __future__ import annotations

import email.utils
import gzip
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from sthm.config import JiraSourceConfig
from sthm.ledger import ExclusionLedger
from sthm.manifest import register_file
from sthm.sources.base import SnapshotMeta

JIRA_ALLOWLIST_FIELDS: tuple[str, ...] = (
    "created",
    "status",
    "resolution",
    "priority",
    "issuetype",
    "project",
    "assignee",
    "reporter",
    "summary",
    "description",
    "components",
    "fixVersions",
    "issuelinks",
    "labels",
    "comment",
)
JIRA_FORBIDDEN_FIELDS: frozenset[str] = frozenset(
    {"watches", "votes", "updated", "resolutiondate", "subtasks"}
)
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
RETRYABLE_TRANSPORT_ERRORS: tuple[type[requests.RequestException], ...] = (
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
)
FIELDS_FILENAME = "_fields.json"
CURSOR_FILENAME = "_cursor.json"
PAGE_FILE_RE = re.compile(r"^page-(\d+)\.jsonl\.gz$")


def _atomic_replace(tmp_path: Path, target_path: Path) -> None:
    try:
        os.replace(tmp_path, target_path)
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot replace {target_path}: close the file in any open program and retry."
        ) from exc


def build_padded_jql(
    project: str,
    created_from: str,
    created_to: str,
    *,
    pad_days: int = 2,
) -> str:
    """Build deterministic JQL with +/- day padding and ASC ordering for frozen pagination."""
    if pad_days < 0:
        raise ValueError(f"pad_days must be >= 0, got {pad_days}")
    start_date = (date.fromisoformat(created_from) - timedelta(days=pad_days)).isoformat()
    end_exclusive = (date.fromisoformat(created_to) + timedelta(days=1 + pad_days)).isoformat()
    return (
        f'project = "{project}" '
        f'AND created >= "{start_date}" '
        f'AND created < "{end_exclusive}" '
        "ORDER BY created ASC, key ASC"
    )


def _parse_retry_after(value: str | None) -> float | None:
    """Parse HTTP Retry-After header (seconds or HTTP-date) into non-negative seconds."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        target = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    delta = (target - datetime.now(UTC)).total_seconds()
    return max(0.0, delta)


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(encoded)
    _atomic_replace(tmp_path, path)


def _write_jsonl_gz_atomic(path: Path, records: Sequence[dict[str, Any]]) -> None:
    """Write deterministic gzipped JSONL (mtime=0, sorted keys) atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    with tmp_path.open("wb") as raw_fh:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh, mtime=0) as gz_fh:
            for record in records:
                line = (
                    json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    + "\n"
                )
                gz_fh.write(line.encode("utf-8"))
    _atomic_replace(tmp_path, path)


def _check_completeness(issue: dict[str, Any]) -> tuple[bool, bool, str]:
    """Return `(changelog_ok, comment_ok, machine_detail)` for a JIRA issue payload."""
    issues_found: list[str] = []

    changelog = issue.get("changelog")
    changelog_ok = True
    if not isinstance(changelog, dict):
        changelog_ok = False
        issues_found.append("changelog=missing")
    elif "total" in changelog:
        histories = changelog.get("histories")
        hist_len = len(histories) if isinstance(histories, list) else -1
        total_hist = int(changelog["total"])
        if hist_len != total_hist:
            changelog_ok = False
            issues_found.append(f"changelog={hist_len}/{total_hist}")

    fields = issue.get("fields")
    comment_ok = True
    comment_block = fields.get("comment") if isinstance(fields, dict) else None
    if not isinstance(comment_block, dict):
        comment_ok = False
        issues_found.append("comment=missing")
    elif "total" in comment_block:
        comments = comment_block.get("comments")
        cmt_len = len(comments) if isinstance(comments, list) else -1
        total_cmt = int(comment_block["total"])
        if cmt_len != total_cmt:
            comment_ok = False
            issues_found.append(f"comment={cmt_len}/{total_cmt}")

    return changelog_ok, comment_ok, ",".join(issues_found)


def _list_page_files(raw_dir: Path) -> list[Path]:
    """List raw JIRA `.jsonl.gz` pages sorted by `(project_dir, numeric_startAt)`."""
    if not raw_dir.exists():
        return []
    found: list[tuple[str, int, Path]] = []
    for project_dir in sorted(raw_dir.iterdir(), key=lambda p: p.name):
        if not project_dir.is_dir():
            continue
        for item in project_dir.iterdir():
            if not item.is_file():
                continue
            match = PAGE_FILE_RE.match(item.name)
            if match is not None:
                found.append((project_dir.name, int(match.group(1)), item))
    found.sort(key=lambda tup: (tup[0], tup[1]))
    return [tup[2] for tup in found]


class JiraAdapter:
    """Polite, resumable, completeness-checked Apache JIRA REST API v2 adapter."""

    source_name: str = "jira"

    def __init__(
        self,
        config: JiraSourceConfig,
        *,
        snapshot_utc: str | None = None,
        config_sha256: str | None = None,
        manifest_path: Path | None = None,
        repo_root: Path | None = None,
        session: requests.Session | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        projects: Sequence[str] | None = None,
        max_pages: int | None = None,
        ledger: ExclusionLedger | None = None,
        max_retries: int = 5,
        backoff_factor: float = 1.0,
    ) -> None:
        for field in JIRA_ALLOWLIST_FIELDS:
            if field in JIRA_FORBIDDEN_FIELDS or field.startswith("customfield_"):
                raise ValueError(f"Allowlist contains forbidden JIRA field: {field!r}")
        if max_pages is not None and max_pages < 1:
            raise ValueError(f"max_pages must be >= 1, got {max_pages}")
        if max_retries < 0:
            raise ValueError(f"max_retries must be >= 0, got {max_retries}")

        if projects is not None:
            cleaned = tuple(p.strip() for p in projects if p.strip())
            if not cleaned:
                raise ValueError("projects override must contain at least one project key")
            self._projects = cleaned
        else:
            self._projects = config.projects

        self._config = config
        self._snapshot_utc = snapshot_utc or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._config_sha256 = config_sha256
        self._manifest_path = manifest_path
        self._repo_root = repo_root
        self._sleep_fn = sleep_fn
        self._monotonic_fn = monotonic_fn
        self._max_pages = max_pages
        self._ledger = ledger
        self._max_retries = max_retries
        self._backoff_factor = backoff_factor
        self._last_request_ts: float | None = None
        self._session = session if session is not None else self._build_session()

    def _build_session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update(
            {
                "User-Agent": self._config.user_agent,
                "Accept": "application/json",
            }
        )
        retry = Retry(
            total=self._max_retries,
            connect=self._max_retries,
            read=self._max_retries,
            status=self._max_retries,
            status_forcelist=tuple(sorted(RETRYABLE_STATUS_CODES)),
            backoff_factor=self._backoff_factor,
            respect_retry_after_header=True,
            allowed_methods=frozenset({"GET"}),
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def _pace(self) -> None:
        interval = self._config.request_interval_s
        if interval <= 0.0 or self._last_request_ts is None:
            return
        elapsed = self._monotonic_fn() - self._last_request_ts
        remaining = interval - elapsed
        if remaining > 0.0:
            self._sleep_fn(remaining)

    def _get_json(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        url = f"{self._config.base_url}{path}"
        headers = {
            "User-Agent": self._config.user_agent,
            "Accept": "application/json",
        }
        for attempt in range(self._max_retries + 1):
            self._pace()
            try:
                resp = self._session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self._config.timeout_s,
                )
            except RETRYABLE_TRANSPORT_ERRORS:
                self._last_request_ts = self._monotonic_fn()
                if attempt < self._max_retries:
                    delay = min(60.0, 2.0**attempt)
                    self._sleep_fn(delay)
                    continue
                raise
            self._last_request_ts = self._monotonic_fn()
            if resp.status_code in RETRYABLE_STATUS_CODES:
                if attempt < self._max_retries:
                    retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                    delay = (
                        retry_after
                        if retry_after is not None
                        else self._backoff_factor * (2**attempt)
                    )
                    self._sleep_fn(delay)
                    continue
                resp.raise_for_status()
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError(f"Exhausted retries requesting {path}")

    def _register_manifest_entry(
        self,
        file_path: Path,
        *,
        kind: str,
        rows: int | None = None,
    ) -> None:
        if self._manifest_path is None:
            return
        if self._repo_root is not None:
            root = self._repo_root
        elif self._manifest_path.parent.name == "data":
            root = self._manifest_path.resolve().parent.parent
        else:
            root = self._manifest_path.resolve().parent
        register_file(
            self._manifest_path,
            file_path,
            root=root,
            kind=kind,
            command="sthm fetch jira",
            rows=rows,
            config_sha256=self._config_sha256,
        )

    def _fetch_all_comments(self, issue_key: str) -> dict[str, Any]:
        """Paginate `/rest/api/2/issue/{key}/comment` until all comments are collected."""
        comments: list[dict[str, Any]] = []
        seen_comment_ids: set[str] = set()
        c_start = 0
        expected_total: int | None = None

        while True:
            payload = self._get_json(
                f"/rest/api/2/issue/{issue_key}/comment",
                params={"startAt": c_start, "maxResults": self._config.max_results},
            )
            page_comments = payload.get("comments") or []
            if "total" in payload:
                expected_total = int(payload["total"])
            if not page_comments:
                break
            for cmt in page_comments:
                cmt_id = cmt.get("id")
                if cmt_id is not None:
                    key = str(cmt_id)
                    if key in seen_comment_ids:
                        continue
                    seen_comment_ids.add(key)
                comments.append(cmt)
            c_start += len(page_comments)
            if expected_total is not None and c_start >= expected_total:
                break

        total_out = expected_total if expected_total is not None else len(comments)
        return {
            "total": total_out,
            "startAt": 0,
            "maxResults": len(comments),
            "comments": comments,
        }

    def _ensure_complete_issue(self, issue: dict[str, Any]) -> dict[str, Any]:
        """Verify changelog and comment counts; run per-issue fallback on truncation."""
        changelog_ok, comment_ok, detail = _check_completeness(issue)
        if changelog_ok and comment_ok:
            return issue

        issue_key = str(issue.get("key") or issue.get("id") or "")
        if not changelog_ok and issue_key:
            full_issue = self._get_json(
                f"/rest/api/2/issue/{issue_key}",
                params={
                    "expand": "changelog",
                    "fields": ",".join(JIRA_ALLOWLIST_FIELDS),
                },
            )
            if isinstance(full_issue.get("changelog"), dict):
                issue["changelog"] = full_issue["changelog"]
            full_fields = full_issue.get("fields")
            if isinstance(full_fields, dict) and isinstance(full_fields.get("comment"), dict):
                issue.setdefault("fields", {})
                if isinstance(issue["fields"], dict):
                    issue["fields"]["comment"] = full_fields["comment"]

        changelog_ok, comment_ok, detail = _check_completeness(issue)
        if not comment_ok and issue_key:
            issue.setdefault("fields", {})
            if isinstance(issue["fields"], dict):
                issue["fields"]["comment"] = self._fetch_all_comments(issue_key)

        changelog_ok, comment_ok, detail = _check_completeness(issue)
        if not (changelog_ok and comment_ok):
            issue["_sthm_incomplete_history"] = True
            if self._ledger is not None:
                self._ledger.record(
                    entity_type="issue",
                    entity_id=str(issue.get("id") or issue_key or "unknown"),
                    stage="fetch",
                    rule_id="C04_incomplete_history",
                    detail=detail,
                )
        return issue

    def _load_or_init_cursor(self, cursor_path: Path, *, resume: bool) -> dict[str, Any]:
        if resume and cursor_path.exists():
            data = json.loads(cursor_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("schema_version") == 1:
                data.setdefault("fields_fetched", False)
                data.setdefault("seen_ids", [])
                data.setdefault("projects", {})
                return data
        return {
            "schema_version": 1,
            "snapshot_utc": self._snapshot_utc,
            "fields_fetched": False,
            "seen_ids": [],
            "projects": {},
        }

    def fetch(self, out_dir: Path, *, resume: bool = True) -> SnapshotMeta:
        """Fetch JIRA fields and project pages into `out_dir`, resuming safely via cursor."""
        out_dir.mkdir(parents=True, exist_ok=True)
        cursor_path = out_dir / CURSOR_FILENAME
        cursor = self._load_or_init_cursor(cursor_path, resume=resume)
        seen_ids: set[str] = {str(x) for x in cursor.get("seen_ids", [])}

        fields_path = out_dir / FIELDS_FILENAME
        if not (resume and cursor.get("fields_fetched") and fields_path.exists()):
            fields_payload = self._get_json("/rest/api/2/field")
            _write_json_atomic(fields_path, fields_payload)
            field_rows = len(fields_payload) if isinstance(fields_payload, list) else None
            self._register_manifest_entry(fields_path, kind="raw_jira_fields", rows=field_rows)
            cursor["fields_fetched"] = True
            _write_json_atomic(cursor_path, cursor)

        fields_param = ",".join(JIRA_ALLOWLIST_FIELDS)
        projects_map: dict[str, Any] = cursor.setdefault("projects", {})

        for project in self._projects:
            proj_state = projects_map.setdefault(
                project,
                {"next_start_at": 0, "total": None, "completed": False, "pages": []},
            )
            if resume and proj_state.get("completed") is True:
                continue

            start_at = int(proj_state.get("next_start_at", 0)) if resume else 0
            if not resume:
                proj_state["completed"] = False
                proj_state["pages"] = []

            jql = build_padded_jql(
                project,
                self._config.created_from,
                self._config.created_to,
                pad_days=self._config.window_pad_days,
            )
            pages_this_run = 0

            while True:
                if self._max_pages is not None and pages_this_run >= self._max_pages:
                    break

                payload = self._get_json(
                    "/rest/api/2/search",
                    params={
                        "jql": jql,
                        "expand": "changelog",
                        "fields": fields_param,
                        "startAt": start_at,
                        "maxResults": self._config.max_results,
                    },
                )
                raw_issues = payload.get("issues") or []
                total = int(payload.get("total", 0))

                if not raw_issues:
                    proj_state["completed"] = True
                    proj_state["total"] = total
                    _write_json_atomic(cursor_path, cursor)
                    break

                page_issues: list[dict[str, Any]] = []
                for issue in raw_issues:
                    issue_id = str(issue["id"])
                    if issue_id in seen_ids:
                        if self._ledger is not None:
                            self._ledger.record(
                                entity_type="issue",
                                entity_id=issue_id,
                                stage="dedup",
                                rule_id="C05_moved_duplicate",
                                detail=f"key={issue.get('key', '')}",
                            )
                        continue
                    seen_ids.add(issue_id)
                    page_issues.append(self._ensure_complete_issue(issue))

                page_path = out_dir / project / f"page-{start_at}.jsonl.gz"
                _write_jsonl_gz_atomic(page_path, page_issues)
                self._register_manifest_entry(
                    page_path,
                    kind="raw_jira_page",
                    rows=len(page_issues),
                )

                start_at += len(raw_issues)
                rel_page = page_path.relative_to(out_dir).as_posix()
                pages_list = proj_state.setdefault("pages", [])
                if rel_page not in pages_list:
                    pages_list.append(rel_page)
                proj_state["next_start_at"] = start_at
                proj_state["total"] = total
                proj_state["completed"] = start_at >= total
                cursor["seen_ids"] = sorted(seen_ids)
                _write_json_atomic(cursor_path, cursor)

                pages_this_run += 1
                if start_at >= total:
                    break

        meta = self.snapshot_meta(out_dir)
        assert isinstance(meta, SnapshotMeta)
        return meta

    def iter_records(self, raw_dir: Path) -> Iterator[dict[str, Any]]:
        """Stream raw JIRA issue dicts line-by-line from `.jsonl.gz` pages with numeric id dedup."""
        seen_ids: set[str] = set()
        for page_path in _list_page_files(raw_dir):
            with gzip.open(page_path, "rt", encoding="utf-8") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    record = json.loads(stripped)
                    if "id" in record:
                        issue_id = str(record["id"])
                        if issue_id in seen_ids:
                            continue
                        seen_ids.add(issue_id)
                    yield record

    def snapshot_meta(self, raw_dir: Path) -> SnapshotMeta:
        """Compute SnapshotMeta over existing raw JIRA snapshot files under `raw_dir`."""
        rel_files: list[str] = []
        fields_path = raw_dir / FIELDS_FILENAME
        if fields_path.is_file():
            rel_files.append(FIELDS_FILENAME)
        for page_path in _list_page_files(raw_dir):
            rel_files.append(page_path.relative_to(raw_dir).as_posix())

        record_count = 0
        ids: list[str] = []
        for record in self.iter_records(raw_dir):
            record_count += 1
            if "id" in record:
                ids.append(str(record["id"]))

        semantic_digest = hashlib.sha256("\n".join(sorted(ids)).encode("utf-8")).hexdigest()

        snapshot_utc = self._snapshot_utc
        cursor_path = raw_dir / CURSOR_FILENAME
        if cursor_path.is_file():
            try:
                cursor_data = json.loads(cursor_path.read_text(encoding="utf-8"))
                if isinstance(cursor_data, dict) and isinstance(
                    cursor_data.get("snapshot_utc"), str
                ):
                    snapshot_utc = cursor_data["snapshot_utc"]
            except (OSError, json.JSONDecodeError):
                pass

        return SnapshotMeta(
            source_name=self.source_name,
            snapshot_utc=snapshot_utc,
            record_count=record_count,
            file_paths=tuple(rel_files),
            semantic_sha256=semantic_digest,
        )
