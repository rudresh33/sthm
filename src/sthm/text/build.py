"""Streaming unified builder for data/interim/texts.parquet and data/interim/links.parquet."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sthm.config import StudyConfig
from sthm.landmark.replay import Inconsistent, parse_ts
from sthm.ledger import ExclusionLedger, read_parquet_ledger
from sthm.manifest import get_git_provenance, load_manifest, register_file, sha256_file
from sthm.text.bots import (
    DEFAULT_BOT_SENDERS,
    DEFAULT_DROP_SUBJECT_PREFIXES,
    check_email_bot,
    check_jira_comment_bot,
)
from sthm.text.link import extract_ticket_links
from sthm.text.mbox_stream import iter_mbox_messages
from sthm.text.mime_clean import (
    clean_jira_comment_text,
    load_or_create_salt,
    parse_email_message,
    pseudonymize_author,
)

DEFAULT_BATCH_SIZE = 5000
_ARCHIVE_MONTH_STEM_RE = re.compile(r"^\d{4}-\d{2}$")
_PAGE_FILE_RE = re.compile(r"^page-(\d+)\.jsonl\.gz$")


def _atomic_replace(tmp_path: Path, target_path: Path) -> None:
    try:
        os.replace(tmp_path, target_path)
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot replace {target_path}: close the file in any open program and retry."
        ) from exc


def make_uid(channel: str, source_id: str) -> str:
    """Compute deterministic SHA-256 UID over ``channel:source_id``."""
    return hashlib.sha256(f"{channel}:{source_id}".encode()).hexdigest()


def _list_mbox_files(raw_mail_dir: Path) -> list[tuple[str, Path]]:
    """Return sorted ``(list_name, mbox_path)`` pairs under ``raw_mail_dir``."""
    if not raw_mail_dir.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for entry in sorted(raw_mail_dir.iterdir(), key=lambda p: p.name):
        if entry.is_dir():
            for child in sorted(entry.iterdir(), key=lambda p: p.name):
                if child.is_file() and child.suffix.lower() == ".mbox":
                    found.append((entry.name, child))
        elif entry.is_file() and entry.suffix.lower() == ".mbox":
            found.append((entry.stem, entry))
    return found


def _list_jira_page_files(raw_jira_dir: Path) -> list[Path]:
    """Return raw JIRA ``.jsonl.gz`` page paths sorted by ``(project_dir, startAt)``."""
    if not raw_jira_dir.is_dir():
        return []
    found: list[tuple[str, int, Path]] = []
    for project_dir in sorted(raw_jira_dir.iterdir(), key=lambda p: p.name):
        if not project_dir.is_dir():
            continue
        for item in project_dir.iterdir():
            if not item.is_file():
                continue
            match = _PAGE_FILE_RE.match(item.name)
            if match is not None:
                found.append((project_dir.name, int(match.group(1)), item))
    found.sort(key=lambda tup: (tup[0], tup[1]))
    return [tup[2] for tup in found]


def build_key_alias_map(raw_jira_dir: Path) -> dict[str, str]:
    """Build conflict-free moved-issue key alias map ``OLD_KEY -> FINAL_KEY``."""
    page_files = _list_jira_page_files(raw_jira_dir)
    if not page_files:
        return {}

    seen_ids: set[str] = set()
    key_owners: dict[str, set[str]] = defaultdict(set)
    issue_hops: dict[str, tuple[str, list[tuple[int, int, str | None, str | None]]]] = {}

    for page_path in page_files:
        with gzip.open(page_path, "rb") as gz_fh:
            for raw_line in gz_fh:
                stripped = raw_line.strip()
                if not stripped:
                    continue
                doc = json.loads(stripped.decode("utf-8"))
                issue_id = str(doc.get("id") or "")
                final_key = str(doc.get("key") or "").upper()
                if not issue_id or not final_key or issue_id in seen_ids:
                    continue
                seen_ids.add(issue_id)
                key_owners[final_key].add(issue_id)

                hops: list[tuple[int, int, str | None, str | None]] = []
                changelog = doc.get("changelog")
                histories = changelog.get("histories") if isinstance(changelog, dict) else ()
                for hist in histories or ():
                    if not isinstance(hist, dict):
                        continue
                    try:
                        ts = parse_ts(str(hist.get("created") or ""))
                    except Inconsistent:
                        ts = 0
                    try:
                        gid = int(hist.get("id") or 0)
                    except (TypeError, ValueError):
                        gid = 0
                    for item in hist.get("items") or ():
                        if not isinstance(item, dict):
                            continue
                        if str(item.get("field") or "").casefold() == "key":
                            a_s = item.get("fromString")
                            b_s = item.get("toString")
                            hops.append(
                                (
                                    ts,
                                    gid,
                                    str(a_s) if a_s is not None else None,
                                    str(b_s) if b_s is not None else None,
                                )
                            )
                            if a_s:
                                key_owners[str(a_s).upper()].add(issue_id)
                            if b_s:
                                key_owners[str(b_s).upper()].add(issue_id)
                if hops:
                    hops.sort(key=lambda tup: (tup[0], tup[1]))
                    issue_hops[issue_id] = (final_key, hops)

    conflict_ids: set[str] = set()
    for owners in key_owners.values():
        if len(owners) > 1:
            conflict_ids.update(owners)

    alias: dict[str, str] = {}
    for issue_id, (final_key, hops) in issue_hops.items():
        if issue_id in conflict_ids:
            continue
        valid_chain = True
        seen_old: set[str] = set()
        for idx, (_, _, a_s, b_s) in enumerate(hops):
            if not a_s or not b_s:
                valid_chain = False
                break
            a_u, b_u = a_s.upper(), b_s.upper()
            if a_u in seen_old or a_u == b_u:
                valid_chain = False
                break
            seen_old.add(a_u)
            if idx > 0 and (hops[idx - 1][3] or "").upper() != a_u:
                valid_chain = False
                break
        if not valid_chain or (hops[-1][3] or "").upper() != final_key:
            continue
        if final_key in seen_old:
            continue
        for _, _, old_k, _ in hops:
            if old_k and old_k.upper() != final_key:
                alias[old_k.upper()] = final_key
    return alias


class _BatchedParquetSink:
    """Bounded-memory batched ``ParquetWriter`` with atomic temp-file replacement."""

    def __init__(self, target_path: Path, schema: Any, *, batch_size: int = DEFAULT_BATCH_SIZE):
        if batch_size < 1:
            raise ValueError(f"batch_size must be >= 1, got {batch_size}")
        self._target_path = target_path
        self._tmp_path = target_path.with_name(target_path.name + ".tmp")
        self._schema = schema
        self._batch_size = batch_size
        self._col_names = [field.name for field in schema]
        self._buffer: dict[str, list[Any]] = {name: [] for name in self._col_names}
        self._buf_len = 0
        self._total_rows = 0
        self._writer: Any = None
        self._target_path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, row: dict[str, Any]) -> None:
        for name in self._col_names:
            self._buffer[name].append(row[name])
        self._buf_len += 1
        self._total_rows += 1
        if self._buf_len >= self._batch_size:
            self._flush()

    def _flush(self) -> None:
        import pyarrow as pa
        import pyarrow.parquet as pq

        if self._writer is None:
            self._writer = pq.ParquetWriter(self._tmp_path, self._schema)
        if self._buf_len > 0:
            table = pa.table(self._buffer, schema=self._schema)
            self._writer.write_table(table)
            self._buffer = {name: [] for name in self._col_names}
            self._buf_len = 0

    def close(self) -> int:
        import pyarrow as pa
        import pyarrow.parquet as pq

        if self._buf_len > 0 or self._writer is None:
            if self._writer is None:
                self._writer = pq.ParquetWriter(self._tmp_path, self._schema)
            if self._buf_len > 0:
                table = pa.table(self._buffer, schema=self._schema)
                self._writer.write_table(table)
                self._buffer = {name: [] for name in self._col_names}
                self._buf_len = 0
            elif self._total_rows == 0:
                empty_table = pa.table(self._buffer, schema=self._schema)
                self._writer.write_table(empty_table)

        if self._writer is not None:
            self._writer.close()
            self._writer = None
        _atomic_replace(self._tmp_path, self._target_path)
        return self._total_rows

    def abort(self) -> None:
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass
            self._writer = None
        if self._tmp_path.exists():
            try:
                self._tmp_path.unlink()
            except OSError:
                pass


def _input_sha256s(
    input_files: Sequence[Path],
    manifest_path: Path,
    root: Path,
) -> list[str]:
    resolved_root = root.resolve()
    by_rel: dict[str, str] = {}
    if manifest_path.is_file():
        manifest = load_manifest(manifest_path)
        for entry in manifest.get("entries", []):
            rel = str(entry.get("path", ""))
            sha = str(entry.get("sha256", ""))
            if rel and sha:
                by_rel[rel] = sha

    hashes: list[str] = []
    for path in input_files:
        try:
            rel = path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            rel = ""
        hashes.append(by_rel.get(rel) or sha256_file(path))
    return hashes


def _merge_and_write_ledger(
    ledger_parquet_path: Path,
    ledger_summary_path: Path,
    new_ledger: ExclusionLedger,
) -> ExclusionLedger:
    """Preserve non-text/link exclusions (e.g. cohort issues) when refreshing text/link rows."""
    merged = ExclusionLedger(
        config_sha256=new_ledger.config_sha256,
        git_commit=new_ledger.git_commit,
        sthm_version=new_ledger.sthm_version,
    )
    if ledger_parquet_path.is_file():
        for existing in read_parquet_ledger(ledger_parquet_path):
            if existing.entity_type not in {"message", "link"}:
                merged.record(
                    entity_type=existing.entity_type,
                    entity_id=existing.entity_id,
                    stage=existing.stage,
                    rule_id=existing.rule_id,
                    detail=existing.detail,
                )
    for entry in new_ledger.entries:
        merged.record(
            entity_type=entry.entity_type,
            entity_id=entry.entity_id,
            stage=entry.stage,
            rule_id=entry.rule_id,
            detail=entry.detail,
        )
    merged.write_parquet(ledger_parquet_path)
    merged.write_summary(ledger_summary_path)
    return merged


def run_build_texts(
    study_cfg: StudyConfig,
    *,
    raw_mail_dir: Path,
    raw_jira_dir: Path,
    root: Path,
    manifest_path: Path,
    salt_path: Path | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> dict[str, Any]:
    """Stream raw mbox files and JIRA comments into unified texts.parquet and links.parquet."""
    import pyarrow as pa

    texts_schema = pa.schema(
        [
            ("uid", pa.string()),
            ("channel", pa.string()),
            ("source_id", pa.string()),
            ("created_ms", pa.int64()),
            ("author_hash", pa.string()),
            ("issue_key", pa.string()),
            ("cleaned_text", pa.string()),
            ("n_chars", pa.int32()),
            ("list_name", pa.string()),
        ]
    )
    links_schema = pa.schema(
        [
            ("uid", pa.string()),
            ("ticket_key", pa.string()),
            ("link_type", pa.string()),
            ("created_ms", pa.int64()),
        ]
    )

    drop_prefixes = (
        study_cfg.mail.drop_subject_prefixes
        if study_cfg.mail is not None
        else DEFAULT_DROP_SUBJECT_PREFIXES
    )
    bot_senders = study_cfg.mail.bot_senders if study_cfg.mail is not None else DEFAULT_BOT_SENDERS
    projects = study_cfg.jira.projects

    salt = load_or_create_salt(salt_path)
    git_commit, _ = get_git_provenance(root)
    ledger = ExclusionLedger(config_sha256=study_cfg.config_sha256, git_commit=git_commit)

    mbox_files = _list_mbox_files(raw_mail_dir)
    jira_pages = _list_jira_page_files(raw_jira_dir)
    alias_map = build_key_alias_map(raw_jira_dir)

    texts_path = root / "data" / "interim" / "texts.parquet"
    links_path = root / "data" / "interim" / "links.parquet"
    ledger_parquet_path = root / "data" / "processed" / "ledger.parquet"
    ledger_summary_path = root / "artifacts" / "ledger_summary.json"

    texts_sink = _BatchedParquetSink(texts_path, texts_schema, batch_size=batch_size)
    links_sink = _BatchedParquetSink(links_path, links_schema, batch_size=batch_size)

    seen_email_keys: set[str] = set()
    email_raw_count = 0
    email_kept_count = 0
    jira_comment_raw_count = 0
    jira_comment_kept_count = 0
    link_count = 0

    try:
        for list_name, mbox_path in mbox_files:
            stem = mbox_path.stem
            archive_month = stem if _ARCHIVE_MONTH_STEM_RE.match(stem) else None
            for raw_bytes in iter_mbox_messages(mbox_path):
                email_raw_count += 1
                parsed = parse_email_message(raw_bytes, archive_month=archive_month)
                uid = make_uid("email", parsed.dedup_key)

                if parsed.charset_fallback:
                    ledger.record(
                        entity_type="message",
                        entity_id=uid,
                        stage="parse",
                        rule_id="M06_undecodable_charset",
                        detail=parsed.charset_detail,
                    )

                if parsed.date_error is not None or parsed.created_ms is None:
                    rule_id = parsed.date_error or "M01_missing_date"
                    ledger.record(
                        entity_type="message",
                        entity_id=uid,
                        stage="parse",
                        rule_id=rule_id,
                        detail=f"list={list_name}",
                    )
                    continue

                bot_res = check_email_bot(
                    parsed.subject,
                    parsed.sender_raw,
                    parsed.sender_display,
                    drop_subject_prefixes=drop_prefixes,
                    bot_senders=bot_senders,
                )
                if bot_res.is_bot:
                    ledger.record(
                        entity_type="message",
                        entity_id=uid,
                        stage="bot_filter",
                        rule_id="M04_bot_sender",
                        detail=f"reason={bot_res.reason}",
                    )
                    continue

                if parsed.dedup_key in seen_email_keys:
                    ledger.record(
                        entity_type="message",
                        entity_id=uid,
                        stage="dedup",
                        rule_id="M03_duplicate_message_id",
                        detail=f"list={list_name}",
                    )
                    continue
                seen_email_keys.add(parsed.dedup_key)

                link_res = extract_ticket_links(
                    subject=parsed.subject,
                    cleaned_body=parsed.cleaned_text,
                    quoted_body=parsed.quoted_text,
                    alias_map=alias_map,
                    projects=projects,
                    ledger=ledger,
                    uid=uid,
                )
                for link in link_res.links:
                    links_sink.append(
                        {
                            "uid": uid,
                            "ticket_key": link.ticket_key,
                            "link_type": link.link_type,
                            "created_ms": parsed.created_ms,
                        }
                    )
                    link_count += 1

                author_id = parsed.sender_raw or parsed.sender_display or "unknown"
                texts_sink.append(
                    {
                        "uid": uid,
                        "channel": "email",
                        "source_id": parsed.dedup_key,
                        "created_ms": parsed.created_ms,
                        "author_hash": pseudonymize_author(author_id, salt),
                        "issue_key": None,
                        "cleaned_text": parsed.cleaned_text,
                        "n_chars": parsed.n_chars,
                        "list_name": list_name,
                    }
                )
                email_kept_count += 1

        seen_issue_ids: set[str] = set()
        for page_path in jira_pages:
            with gzip.open(page_path, "rb") as gz_fh:
                for raw_line in gz_fh:
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    doc = json.loads(stripped.decode("utf-8"))
                    issue_id = str(doc.get("id") or "")
                    if not issue_id or issue_id in seen_issue_ids:
                        continue
                    seen_issue_ids.add(issue_id)

                    raw_key = str(doc.get("key") or "").upper()
                    issue_key = alias_map.get(raw_key, raw_key) if raw_key else None
                    fields = doc.get("fields")
                    if not isinstance(fields, dict):
                        continue
                    comment_block = fields.get("comment")
                    if not isinstance(comment_block, dict):
                        continue
                    comments = comment_block.get("comments") or ()
                    for cmt in comments:
                        if not isinstance(cmt, dict):
                            continue
                        jira_comment_raw_count += 1
                        comment_id = str(cmt.get("id") or "")
                        source_id = f"{issue_id}:{comment_id}"
                        uid = make_uid("jira_comment", source_id)

                        author = cmt.get("author")
                        if isinstance(author, dict):
                            author_name = str(author.get("name") or "")
                            author_key = str(author.get("key") or "")
                            author_display = str(author.get("displayName") or "")
                        else:
                            author_name = ""
                            author_key = ""
                            author_display = ""

                        bot_res = check_jira_comment_bot(
                            author_name or author_key,
                            author_display,
                            bot_senders=bot_senders,
                        )
                        if bot_res.is_bot:
                            ledger.record(
                                entity_type="message",
                                entity_id=uid,
                                stage="bot_filter",
                                rule_id="M04_bot_sender",
                                detail="reason=jira_bot_comment",
                            )
                            continue

                        created_raw = cmt.get("created")
                        try:
                            created_ms = parse_ts(str(created_raw or ""))
                        except Inconsistent:
                            ledger.record(
                                entity_type="message",
                                entity_id=uid,
                                stage="parse",
                                rule_id="M01_missing_date",
                                detail="channel=jira_comment",
                            )
                            continue

                        cleaned_comment = clean_jira_comment_text(str(cmt.get("body") or ""))
                        raw_author = (
                            author_name or author_key or author_display or "unknown"
                        ).strip()
                        texts_sink.append(
                            {
                                "uid": uid,
                                "channel": "jira_comment",
                                "source_id": source_id,
                                "created_ms": created_ms,
                                "author_hash": pseudonymize_author(raw_author, salt),
                                "issue_key": issue_key,
                                "cleaned_text": cleaned_comment,
                                "n_chars": len(cleaned_comment),
                                "list_name": None,
                            }
                        )
                        jira_comment_kept_count += 1
    except Exception:
        texts_sink.abort()
        links_sink.abort()
        raise

    n_texts = texts_sink.close()
    n_links = links_sink.close()
    merged_ledger = _merge_and_write_ledger(ledger_parquet_path, ledger_summary_path, ledger)

    input_files = [path for _, path in mbox_files] + list(jira_pages)
    input_hashes = _input_sha256s(input_files, manifest_path, root)

    register_file(
        manifest_path,
        texts_path,
        root=root,
        kind="interim_texts",
        command="sthm build texts",
        rows=n_texts,
        config_sha256=study_cfg.config_sha256,
        inputs=input_hashes,
    )
    register_file(
        manifest_path,
        links_path,
        root=root,
        kind="interim_links",
        command="sthm build texts",
        rows=n_links,
        config_sha256=study_cfg.config_sha256,
        inputs=input_hashes,
    )
    register_file(
        manifest_path,
        ledger_parquet_path,
        root=root,
        kind="exclusion_ledger",
        command="sthm build texts",
        rows=len(merged_ledger),
        config_sha256=study_cfg.config_sha256,
        inputs=input_hashes,
    )

    return {
        "mbox_files": len(mbox_files),
        "jira_pages": len(jira_pages),
        "emails_raw": email_raw_count,
        "emails_kept": email_kept_count,
        "jira_comments_raw": jira_comment_raw_count,
        "jira_comments_kept": jira_comment_kept_count,
        "texts_total": n_texts,
        "links_total": link_count,
        "new_exclusions": len(ledger),
        "ledger_total": len(merged_ledger),
    }
