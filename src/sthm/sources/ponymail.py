"""Apache Pony Mail source adapter with active-month discovery, validation, and resume."""

from __future__ import annotations

import email.parser
import email.policy
import email.utils
import fnmatch
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from sthm.config import MailSourceConfig
from sthm.ledger import ExclusionLedger
from sthm.manifest import load_manifest, register_file
from sthm.sources.base import SnapshotMeta
from sthm.text.mbox_stream import iter_mbox_bytes, iter_mbox_messages
from sthm.text.mime_clean import normalize_message_id

RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
RETRYABLE_TRANSPORT_ERRORS: tuple[type[requests.RequestException], ...] = (
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
)
CURSOR_FILENAME = "_cursor.json"
MBOX_FILE_RE = re.compile(r"^(\d{4}-\d{2})\.mbox$")
_YM_RE = re.compile(r"^\d{4}-\d{2}$")


def _atomic_replace(tmp_path: Path, target_path: Path) -> None:
    try:
        os.replace(tmp_path, target_path)
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot replace {target_path}: close the file in any open program and retry."
        ) from exc


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(encoded)
    _atomic_replace(tmp_path, path)


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_bytes(data)
    _atomic_replace(tmp_path, path)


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


def parse_list_address(list_addr: str) -> tuple[str, str]:
    """Split ``local@domain`` into ``(local, domain)`` or raise ``ValueError``."""
    cleaned = list_addr.strip()
    if cleaned.count("@") != 1:
        raise ValueError(f"Mailing list address must be local@domain, got {list_addr!r}")
    local, domain = cleaned.split("@", 1)
    if not local or not domain:
        raise ValueError(f"Mailing list address has empty local or domain part: {list_addr!r}")
    return local, domain


def list_dir_name(list_addr: str) -> str:
    """Return canonical directory name ``<local>_<domain>`` for a mailing list."""
    local, domain = parse_list_address(list_addr)
    return f"{local}_{domain}".lower()


def check_never_fetch(list_addr: str, patterns: Sequence[str]) -> str | None:
    """Return matching exclusion glob pattern if ``list_addr`` is forbidden, else ``None``."""
    lowered = list_addr.strip().lower()
    for pat in patterns:
        cleaned_pat = pat.strip().lower()
        if cleaned_pat and fnmatch.fnmatchcase(lowered, cleaned_pat):
            return pat
    return None


def compute_semantic_sha256(identifiers: Sequence[str]) -> str:
    """Compute SHA-256 over sorted normalized message identifiers."""
    joined = "\n".join(sorted(identifiers))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def validate_mbox_payload(raw_bytes: bytes) -> tuple[bool, list[str], int]:
    """Validate HTTP 200 mbox bytes.

    Returns ``(is_empty, sorted_message_ids, message_count)``.
    Raises ``ValueError`` for non-empty payloads that do not start with ``b"From "``
    or contain no parseable ``Message-ID`` header (e.g., HTML error pages).
    """
    if not raw_bytes.strip():
        return True, [], 0
    if not raw_bytes.startswith(b"From "):
        raise ValueError("Invalid Pony Mail mbox payload: expected leading 'From ' line")

    parser = email.parser.BytesHeaderParser(policy=email.policy.default)
    msg_ids: list[str] = []
    msg_count = 0
    for msg_bytes in iter_mbox_bytes(raw_bytes, unescape_from=False):
        msg_count += 1
        headers = parser.parsebytes(msg_bytes)
        raw_mid = headers.get("Message-ID")
        norm_mid = normalize_message_id(str(raw_mid) if raw_mid is not None else None)
        if norm_mid is not None:
            msg_ids.append(norm_mid)

    if msg_count == 0 or not msg_ids:
        raise ValueError("Invalid Pony Mail mbox payload: no parseable Message-ID header found")
    return False, sorted(msg_ids), msg_count


def _parse_active_months(
    payload: Any,
    date_from: str | None,
    date_to: str | None,
) -> list[str]:
    if not isinstance(payload, dict):
        raise ValueError("Invalid stats.json payload: expected JSON object")
    active = payload.get("active_months")
    if not isinstance(active, dict):
        raise ValueError("Invalid stats.json payload: missing 'active_months' mapping")

    from_ym = date_from[:7] if date_from else None
    to_ym = date_to[:7] if date_to else None

    months: list[str] = []
    for raw_ym, raw_count in active.items():
        ym = str(raw_ym).strip()
        if not _YM_RE.match(ym):
            continue
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            continue
        if count <= 0:
            continue
        if from_ym is not None and ym < from_ym:
            continue
        if to_ym is not None and ym > to_ym:
            continue
        months.append(ym)
    return sorted(set(months))


def _list_mbox_files(raw_dir: Path) -> list[tuple[str, str, Path]]:
    """Return sorted ``(list_dir_name, YYYY-MM, path)`` entries under ``raw_dir``."""
    if not raw_dir.exists():
        return []
    found: list[tuple[str, str, Path]] = []
    for list_dir in sorted(raw_dir.iterdir(), key=lambda p: p.name):
        if not list_dir.is_dir():
            continue
        for item in sorted(list_dir.iterdir(), key=lambda p: p.name):
            if not item.is_file():
                continue
            match = MBOX_FILE_RE.match(item.name)
            if match is not None:
                found.append((list_dir.name, match.group(1), item))
    return found


class PonyMailAdapter:
    """Polite, resumable, validated Apache Pony Mail source adapter."""

    source_name: str = "ponymail"

    def __init__(
        self,
        config: MailSourceConfig,
        *,
        snapshot_utc: str | None = None,
        config_sha256: str | None = None,
        manifest_path: Path | None = None,
        repo_root: Path | None = None,
        session: requests.Session | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        lists: Sequence[str] | None = None,
        max_months: int | None = None,
        ledger: ExclusionLedger | None = None,
        max_retries: int = 5,
        backoff_factor: float = 1.0,
    ) -> None:
        if max_months is not None and max_months < 1:
            raise ValueError(f"max_months must be >= 1, got {max_months}")
        if max_retries < 0:
            raise ValueError(f"max_retries must be >= 0, got {max_retries}")

        if lists is not None:
            cleaned = tuple(addr.strip() for addr in lists if addr.strip())
            if not cleaned:
                raise ValueError("lists override must contain at least one list address")
            selected_lists = cleaned
        else:
            selected_lists = config.lists

        if not selected_lists:
            raise ValueError("At least one mailing list must be configured")

        for addr in selected_lists:
            parse_list_address(addr)
            matched_pat = check_never_fetch(addr, config.never_fetch_patterns)
            if matched_pat is not None:
                if ledger is not None:
                    ledger.record(
                        entity_type="message",
                        entity_id=list_dir_name(addr),
                        stage="fetch",
                        rule_id="M05_excluded_list",
                        detail=f"pattern={matched_pat}",
                    )
                raise ValueError(
                    f"Mailing list {addr!r} matches never_fetch_patterns ({matched_pat!r})"
                )

        self._config = config
        self._lists = selected_lists
        self._snapshot_utc = snapshot_utc or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._config_sha256 = config_sha256
        self._manifest_path = manifest_path
        self._repo_root = repo_root
        self._sleep_fn = sleep_fn
        self._monotonic_fn = monotonic_fn
        self._max_months = max_months
        self._ledger = ledger
        self._max_retries = max_retries
        self._backoff_factor = backoff_factor
        self._last_request_ts: float | None = None
        self._session = session if session is not None else self._build_session()

    def _build_session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update({"User-Agent": self._config.user_agent})
        retry = Retry(
            total=self._max_retries,
            connect=self._max_retries,
            read=self._max_retries,
            status=self._max_retries,
            status_forcelist=tuple(sorted(RETRYABLE_STATUS_CODES)),
            backoff_factor=self._backoff_factor,
            respect_retry_after_header=True,
            allowed_methods=frozenset({"GET", "POST"}),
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

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> requests.Response:
        url = f"{self._config.base_url.rstrip('/')}{path}"
        headers = {"User-Agent": self._config.user_agent}
        for attempt in range(self._max_retries + 1):
            self._pace()
            try:
                if method == "POST":
                    resp = self._session.post(
                        url,
                        json=json_body,
                        headers=headers,
                        timeout=self._config.timeout_s,
                    )
                else:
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
            return resp
        raise RuntimeError(f"Exhausted retries requesting {path}")

    def _resolve_root(self) -> Path:
        if self._repo_root is not None:
            return self._repo_root.resolve()
        if self._manifest_path is not None:
            resolved = self._manifest_path.resolve()
            if resolved.parent.name == "data":
                return resolved.parent.parent
            return resolved.parent
        return Path.cwd().resolve()

    def _load_manifest_paths(self) -> set[str]:
        if self._manifest_path is None or not self._manifest_path.is_file():
            return set()
        manifest = load_manifest(self._manifest_path)
        return {str(entry.get("path", "")) for entry in manifest.get("entries", [])}

    def _register_mbox_entry(
        self,
        file_path: Path,
        *,
        rows: int,
        semantic_sha256: str,
    ) -> None:
        if self._manifest_path is None:
            return
        register_file(
            self._manifest_path,
            file_path,
            root=self._resolve_root(),
            kind="raw_mail_mbox",
            command="sthm fetch mail",
            rows=rows,
            config_sha256=self._config_sha256,
            semantic_sha256=semantic_sha256,
        )

    def _discover_active_months(self, list_local: str, domain: str) -> list[str]:
        anchor_ym = self._config.date_to[:7] if self._config.date_to else self._snapshot_utc[:7]
        resp = self._request(
            "POST",
            "/api/stats.json",
            json_body={
                "list": list_local,
                "domain": domain,
                "d": anchor_ym,
                "quick": True,
            },
        )
        return _parse_active_months(
            resp.json(),
            self._config.date_from,
            self._config.date_to,
        )

    def _load_or_init_cursor(self, cursor_path: Path, *, resume: bool) -> dict[str, Any]:
        if resume and cursor_path.is_file():
            data = json.loads(cursor_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("schema_version") == 1:
                data.setdefault("lists", {})
                return data
        return {
            "schema_version": 1,
            "snapshot_utc": self._snapshot_utc,
            "lists": {},
        }

    def _is_closed_month(self, ym: str) -> bool:
        return ym < self._snapshot_utc[:7]

    def _can_skip_list(
        self,
        list_state: dict[str, Any],
        out_dir: Path,
        dir_name: str,
        manifest_paths: set[str],
        root: Path,
    ) -> bool:
        if list_state.get("completed") is not True:
            return False
        active_months = list_state.get("active_months")
        fetched = set(list_state.get("fetched_months", []))
        empty = set(list_state.get("empty_months", []))
        if not isinstance(active_months, list):
            return False
        for ym in active_months:
            if not self._is_closed_month(str(ym)):
                return False
            if ym in empty:
                continue
            if ym not in fetched:
                return False
            target = out_dir / dir_name / f"{ym}.mbox"
            if not target.is_file():
                return False
            if self._manifest_path is not None:
                rel = target.resolve().relative_to(root).as_posix()
                if rel not in manifest_paths:
                    return False
        return True

    def fetch(self, out_dir: Path, *, resume: bool = True) -> SnapshotMeta:
        """Fetch raw mbox files per active month into ``out_dir``, resuming safely."""
        out_dir.mkdir(parents=True, exist_ok=True)
        cursor_path = out_dir / CURSOR_FILENAME
        cursor = self._load_or_init_cursor(cursor_path, resume=resume)
        lists_map: dict[str, Any] = cursor.setdefault("lists", {})
        manifest_paths = self._load_manifest_paths()
        root = self._resolve_root()

        for list_addr in self._lists:
            local, domain = parse_list_address(list_addr)
            dir_name = list_dir_name(list_addr)
            list_state = lists_map.setdefault(
                dir_name,
                {
                    "address": list_addr,
                    "active_months": None,
                    "fetched_months": [],
                    "empty_months": [],
                    "completed": False,
                },
            )
            if not resume:
                list_state["active_months"] = None
                list_state["fetched_months"] = []
                list_state["empty_months"] = []
                list_state["completed"] = False

            if resume and self._can_skip_list(list_state, out_dir, dir_name, manifest_paths, root):
                continue

            cached_active = list_state.get("active_months")
            if resume and isinstance(cached_active, list):
                active_months = [str(m) for m in cached_active]
            else:
                active_months = self._discover_active_months(local, domain)
                list_state["active_months"] = active_months
                _write_json_atomic(cursor_path, cursor)

            fetched_set = set(str(m) for m in list_state.get("fetched_months", []))
            empty_set = set(str(m) for m in list_state.get("empty_months", []))
            months_fetched_this_run = 0

            for ym in active_months:
                target = out_dir / dir_name / f"{ym}.mbox"
                if resume and self._is_closed_month(ym):
                    if ym in empty_set:
                        continue
                    if target.is_file():
                        if self._manifest_path is not None:
                            rel = target.resolve().relative_to(root).as_posix()
                            already_registered = rel in manifest_paths
                        else:
                            already_registered = ym in fetched_set
                        if already_registered:
                            fetched_set.add(ym)
                            continue

                if self._max_months is not None and months_fetched_this_run >= self._max_months:
                    break

                resp = self._request(
                    "GET",
                    "/api/mbox.lua",
                    params={"list": local, "domain": domain, "date": ym},
                )
                months_fetched_this_run += 1
                raw_bytes = resp.content
                is_empty, msg_ids, msg_count = validate_mbox_payload(raw_bytes)
                if is_empty:
                    empty_set.add(ym)
                    list_state["empty_months"] = sorted(empty_set)
                    _write_json_atomic(cursor_path, cursor)
                    continue

                _write_bytes_atomic(target, raw_bytes)
                semantic_digest = compute_semantic_sha256(msg_ids)
                self._register_mbox_entry(
                    target,
                    rows=msg_count,
                    semantic_sha256=semantic_digest,
                )
                if self._manifest_path is not None:
                    manifest_paths.add(target.resolve().relative_to(root).as_posix())
                fetched_set.add(ym)
                list_state["fetched_months"] = sorted(fetched_set)
                _write_json_atomic(cursor_path, cursor)

            all_done = all(ym in fetched_set or ym in empty_set for ym in active_months)
            list_state["fetched_months"] = sorted(fetched_set)
            list_state["empty_months"] = sorted(empty_set)
            list_state["completed"] = all_done
            _write_json_atomic(cursor_path, cursor)

        return self.snapshot_meta(out_dir)

    def iter_records(self, raw_dir: Path) -> Iterator[dict[str, Any]]:
        """Stream parsed raw mbox message records one message at a time."""
        header_parser = email.parser.BytesHeaderParser(policy=email.policy.default)
        for list_name, ym, mbox_path in _list_mbox_files(raw_dir):
            for raw_bytes in iter_mbox_messages(mbox_path, unescape_from=False):
                headers = header_parser.parsebytes(raw_bytes)
                raw_mid = headers.get("Message-ID")
                norm_mid = normalize_message_id(str(raw_mid) if raw_mid is not None else None)
                record_id = norm_mid or f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
                yield {
                    "id": record_id,
                    "list_name": list_name,
                    "archive_month": ym,
                    "message_id": norm_mid,
                    "raw_bytes": raw_bytes,
                }

    def snapshot_meta(self, raw_dir: Path) -> SnapshotMeta:
        """Compute SnapshotMeta over existing raw mbox files under ``raw_dir``."""
        rel_files = [
            mbox_path.relative_to(raw_dir).as_posix()
            for _, _, mbox_path in _list_mbox_files(raw_dir)
        ]

        record_count = 0
        ids: list[str] = []
        for record in self.iter_records(raw_dir):
            record_count += 1
            ids.append(str(record["id"]))

        semantic_digest = compute_semantic_sha256(ids)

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
