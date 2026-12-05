"""Stratified blinded link-precision audit sampling and Contingency C3 evaluation."""

from __future__ import annotations

import csv
import email.header
import email.parser
import gzip
import hashlib
import json
import math
import random
import re
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from sthm import __version__
from sthm.config import StudyConfig
from sthm.manifest import get_git_provenance
from sthm.scoring.common import DEFAULT_MAX_CHARS, atomic_replace, truncate_scored_text
from sthm.text.build import _list_mbox_files
from sthm.text.mbox_stream import iter_mbox_messages
from sthm.text.mime_clean import mask_emails, normalize_message_id, parse_email_message

MAX_SUBJECT_CHARS: int = 300
MAX_TICKET_DESC_CHARS: int = 500
VALID_LINK_TYPES: tuple[str, ...] = ("subject_key", "body_key")
VALID_LINK_TYPE_FILTERS: frozenset[str] = frozenset({"all", "subject_key", "body_key"})
ALLOWED_LINK_ERAS: frozenset[str] = frozenset({"train", "val", "embargo"})
LINK_REASON_CODES: tuple[str, ...] = (
    "SUBSTANTIVE",
    "BOT",
    "KEY",
    "QUOTED",
    "HIJACK",
    "BULK",
    "PASSING",
    "OTHER",
)
LINK_NO_DEFINITE_REASON_CODES: tuple[str, ...] = (
    "BOT",
    "KEY",
    "QUOTED",
    "HIJACK",
    "BULK",
    "PASSING",
)
LINK_AUDIT_WORKSHEET_COLUMNS: tuple[str, ...] = (
    "item_id",
    "link_id",
    "uid",
    "ticket_key",
    "ticket_title",
    "ticket_description_excerpt",
    "channel",
    "email_subject",
    "email_body",
    "is_true_link",
    "unsure",
    "reason_code",
    "note",
)
C3_PRECISION_THRESHOLD: float = 0.85

_WILSON_Z_95 = 1.959963984540054
_TRUE_TOKENS: frozenset[str] = frozenset({"true", "1", "yes", "y", "t"})
_FALSE_TOKENS: frozenset[str] = frozenset({"false", "0", "no", "n", "f"})
_MULTI_BLANK_RE = re.compile(r"\n{3,}")
_VALID_REASON_SET: frozenset[str] = frozenset(LINK_REASON_CODES)
_NO_DEF_REASON_SET: frozenset[str] = frozenset(LINK_NO_DEFINITE_REASON_CODES)


def make_link_id(uid: str, ticket_key: str) -> str:
    """Return a deterministic, blinded identifier for a ``(uid, ticket_key)`` pair."""
    material = f"{uid}|{ticket_key.strip().upper()}".encode()
    return "lnk_" + hashlib.sha256(material).hexdigest()[:12]


def validate_link_decision(
    *,
    is_true: bool,
    reason_code: Any,
    is_unsure: bool,
    row_idx: int,
) -> str:
    """Enforce consistency across ``is_true_link``, ``reason_code``, and ``unsure``."""
    rc = "" if reason_code is None else str(reason_code).strip().upper()
    if not rc:
        raise ValueError(f"Row {row_idx} is missing required 'reason_code' value")
    if rc not in _VALID_REASON_SET:
        raise ValueError(
            f"Row {row_idx} has unsupported 'reason_code' {rc!r}; "
            f"allowed: {list(LINK_REASON_CODES)}"
        )
    if is_true:
        if rc != "SUBSTANTIVE":
            raise ValueError(
                f"Row {row_idx}: 'is_true_link'=true requires 'reason_code'='SUBSTANTIVE', "
                f"got {rc!r}"
            )
        if is_unsure:
            raise ValueError(
                f"Row {row_idx}: 'is_true_link'=true with 'reason_code'='SUBSTANTIVE' "
                "requires 'unsure'=0"
            )
        return rc

    if rc == "OTHER":
        if not is_unsure:
            raise ValueError(
                f"Row {row_idx}: 'is_true_link'=false with 'reason_code'='OTHER' "
                "requires 'unsure'=1"
            )
        return rc

    if rc in _NO_DEF_REASON_SET:
        if is_unsure:
            raise ValueError(
                f"Row {row_idx}: 'is_true_link'=false with definite 'reason_code'={rc!r} "
                "requires 'unsure'=0"
            )
        return rc

    raise ValueError(f"Row {row_idx}: 'is_true_link'=false cannot use 'reason_code'={rc!r}")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    atomic_replace(tmp_path, path)


def _write_jsonl_atomic(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    atomic_replace(tmp_path, path)


def _write_link_csv_atomic(path: Path, rows: Sequence[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=list(LINK_AUDIT_WORKSHEET_COLUMNS),
            lineterminator="\n",
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row[col] for col in LINK_AUDIT_WORKSHEET_COLUMNS})
    atomic_replace(tmp_path, path)


def _wilson_95_interval(successes: int, total: int) -> dict[str, float | None]:
    if total <= 0:
        return {"lower": None, "upper": None}
    p = successes / total
    z2 = _WILSON_Z_95 * _WILSON_Z_95
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (_WILSON_Z_95 * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return {
        "lower": max(0.0, center - half),
        "upper": min(1.0, center + half),
    }


def _allocate_stratum_quotas(capacities: dict[str, int], target: int) -> dict[str, int]:
    """Allocate `target` items across non-empty strata using water-filling."""
    keys = sorted(capacities)
    alloc: dict[str, int] = {k: 0 for k in keys}
    remaining = target
    while remaining > 0:
        active = [k for k in keys if alloc[k] < capacities[k]]
        if not active:
            break
        if remaining >= len(active):
            step = remaining // len(active)
            for k in active:
                add = min(step, capacities[k] - alloc[k])
                alloc[k] += add
                remaining -= add
        else:
            for k in active[:remaining]:
                alloc[k] += 1
                remaining -= 1
    return alloc


def _load_excluded_link_pairs(exclude_key_path: Path) -> set[tuple[str, str]]:
    if not exclude_key_path.is_file():
        raise FileNotFoundError(f"Exclude key file not found: {exclude_key_path}")
    excluded: set[tuple[str, str]] = set()
    with exclude_key_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            row = json.loads(stripped)
            uid_raw = row.get("uid")
            key_raw = row.get("ticket_key")
            if uid_raw is not None and key_raw is not None:
                excluded.add((str(uid_raw), str(key_raw).upper()))
    return excluded


def _decode_subject_header(raw_subject: Any, *, max_chars: int = MAX_SUBJECT_CHARS) -> str:
    """Decode RFC 2047 / folded Subject header, collapse whitespace, and truncate."""
    if raw_subject is None:
        return ""
    text = str(raw_subject)
    if not text:
        return ""
    parts: list[str] = []
    try:
        decoded_chunks = email.header.decode_header(text)
    except (ValueError, UnicodeDecodeError):
        decoded_chunks = [(text, None)]
    for chunk, charset in decoded_chunks:
        if isinstance(chunk, bytes):
            encoding = charset or "utf-8"
            try:
                parts.append(chunk.decode(encoding, errors="replace"))
            except (LookupError, UnicodeDecodeError):
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    collapsed = " ".join("".join(parts).split())
    return collapsed[:max_chars]


def _lookup_email_subjects(
    source_ids_by_uid: dict[str, str],
    mail_dir: Path | None,
    *,
    max_chars: int = MAX_SUBJECT_CHARS,
) -> dict[str, str]:
    """Stream .mbox archives and return Subject headers for requested source_ids only."""
    if mail_dir is None or not mail_dir.is_dir() or not source_ids_by_uid:
        return {}

    remaining: dict[str, list[str]] = defaultdict(list)
    for uid, source_id in source_ids_by_uid.items():
        if source_id:
            remaining[source_id].append(uid)
    if not remaining:
        return {}

    mbox_files = _list_mbox_files(mail_dir)
    if not mbox_files:
        return {}

    header_parser = email.parser.BytesHeaderParser()
    need_fallback = any(sid.startswith("fallback:") for sid in remaining)
    subjects_by_uid: dict[str, str] = {}

    for _list_name, mbox_path in mbox_files:
        if not remaining:
            break
        for raw_bytes in iter_mbox_messages(mbox_path):
            if not remaining:
                break
            msg = header_parser.parsebytes(raw_bytes)
            msg_id = normalize_message_id(msg.get("Message-ID"))
            matched_sid: str | None = None
            raw_subj = msg.get("Subject")
            if msg_id is not None and msg_id in remaining:
                matched_sid = msg_id
            elif msg_id is None and need_fallback:
                parsed = parse_email_message(raw_bytes)
                if parsed.dedup_key in remaining:
                    matched_sid = parsed.dedup_key
                    if raw_subj is None:
                        raw_subj = parsed.subject

            if matched_sid is not None:
                subject_str = _decode_subject_header(raw_subj, max_chars=max_chars)
                for uid in remaining.pop(matched_sid):
                    subjects_by_uid[uid] = subject_str
                if need_fallback:
                    need_fallback = any(sid.startswith("fallback:") for sid in remaining)

    return subjects_by_uid


def _clean_ticket_description(
    raw_desc: Any,
    *,
    max_chars: int = MAX_TICKET_DESC_CHARS,
) -> str:
    """Clean raw JIRA description text without leaking comments/status fields."""
    if raw_desc is None:
        return ""
    text = str(raw_desc).replace("\r\n", "\n").replace("\r", "\n")
    text = mask_emails(text)
    text = _MULTI_BLANK_RE.sub("\n\n", text).strip()
    if not text:
        return ""
    return truncate_scored_text(text, max_chars=max_chars)


def _iter_jira_issue_docs(jira_dir: Path) -> Iterator[dict[str, Any]]:
    """Stream raw JIRA issue JSON/JSONL records deterministically from ``jira_dir``."""
    files = sorted(
        (
            p
            for p in jira_dir.rglob("*")
            if p.is_file()
            and (p.name.endswith(".jsonl.gz") or p.suffix.lower() in {".jsonl", ".json"})
        ),
        key=lambda p: p.relative_to(jira_dir).as_posix(),
    )
    for path in files:
        if path.name.endswith(".jsonl.gz"):
            with gzip.open(path, "rb") as gz_fh:
                for raw_line in gz_fh:
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    doc = json.loads(stripped.decode("utf-8"))
                    if isinstance(doc, dict):
                        yield doc
        elif path.suffix.lower() == ".jsonl":
            with path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    doc = json.loads(stripped)
                    if isinstance(doc, dict):
                        yield doc
        elif path.suffix.lower() == ".json":
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                if isinstance(loaded.get("issues"), list):
                    for item in loaded["issues"]:
                        if isinstance(item, dict):
                            yield item
                else:
                    yield loaded
            elif isinstance(loaded, list):
                for item in loaded:
                    if isinstance(item, dict):
                        yield item


def _lookup_ticket_metadata(
    ticket_keys: set[str],
    jira_dir: Path | None,
    *,
    require_ticket_metadata: bool = True,
) -> dict[str, tuple[str, str]]:
    """Extract only ``fields.summary`` and ``fields.description`` for selected ``ticket_keys``."""
    requested = {str(k).strip().upper() for k in ticket_keys if str(k).strip()}
    if not requested:
        return {}

    found: dict[str, tuple[str, str]] = {}
    remaining = set(requested)
    if jira_dir is not None and jira_dir.is_dir():
        for doc in _iter_jira_issue_docs(jira_dir):
            if not remaining:
                break
            raw_key = doc.get("key")
            if raw_key is None:
                continue
            key_u = str(raw_key).strip().upper()
            if key_u not in remaining:
                continue
            fields = doc.get("fields")
            if not isinstance(fields, dict):
                continue
            raw_summary = fields.get("summary")
            title = " ".join(str(raw_summary).split()) if raw_summary is not None else ""
            if not title:
                continue
            desc_excerpt = _clean_ticket_description(fields.get("description"))
            found[key_u] = (title, desc_excerpt)
            remaining.discard(key_u)

    if require_ticket_metadata:
        unresolved = sorted(k for k in requested if k not in found or not found[k][0])
        if unresolved:
            raise ValueError(
                "Unresolved or empty ticket metadata for ticket keys: " + ", ".join(unresolved)
            )

    return {k: found.get(k, ("", "")) for k in requested}


def _make_link_sheet_rows(
    records: Sequence[tuple[str, str, str, str, str]],
    *,
    prefix: str,
    email_bodies: dict[str, str],
    email_subjects: dict[str, str],
    ticket_meta: dict[str, tuple[str, str]],
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for idx, (uid, ticket_key, _lt, _split_era, channel) in enumerate(records, start=1):
        title, desc = ticket_meta.get(ticket_key.upper(), ("", ""))
        rows.append(
            {
                "item_id": f"{prefix}-{idx:04d}",
                "link_id": make_link_id(uid, ticket_key),
                "uid": uid,
                "ticket_key": ticket_key,
                "ticket_title": title,
                "ticket_description_excerpt": desc,
                "channel": channel,
                "email_subject": email_subjects.get(uid, ""),
                "email_body": email_bodies[uid],
                "is_true_link": "",
                "unsure": "",
                "reason_code": "",
                "note": "",
            }
        )
    return rows


def sample_link_audit(
    study_cfg: StudyConfig,
    *,
    issues_path: Path | str,
    texts_path: Path | str,
    links_path: Path | str,
    out_dir: Path | str,
    n_total: int | None = None,
    n_double: int = 0,
    link_type: str = "all",
    exclude_key_path: Path | str | None = None,
    allowed_eras: Sequence[str] | None = None,
    seed: int | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
    mail_dir: Path | str | None = None,
    jira_dir: Path | str | None = None,
    require_ticket_metadata: bool = True,
    render_html: bool = True,
    batch_size: int = 10_000,
    root: Path | str | None = None,
) -> dict[str, Any]:
    """Draw deterministic stratified blinded link-audit sheets and a separate link key."""
    import pyarrow.parquet as pq

    val_cfg = study_cfg.raw.get("validation")
    link_cfg = val_cfg.get("link_audit") if isinstance(val_cfg, dict) else {}
    if not isinstance(link_cfg, dict):
        link_cfg = {}

    eff_total = int(link_cfg.get("n", 150)) if n_total is None else int(n_total)
    eff_eras = ("train", "val") if allowed_eras is None else tuple(str(era) for era in allowed_eras)
    eff_seed = study_cfg.seed if seed is None else int(seed)

    if link_type not in VALID_LINK_TYPE_FILTERS:
        raise ValueError(
            f"Unsupported link_type {link_type!r}; allowed: {sorted(VALID_LINK_TYPE_FILTERS)}"
        )
    if not eff_eras:
        raise ValueError("allowed_eras must contain at least one split era")
    if "test" in eff_eras:
        raise ValueError("Test-era links must never be sampled for link audit")
    bad_eras = [era for era in eff_eras if era not in ALLOWED_LINK_ERAS]
    if bad_eras:
        raise ValueError(
            f"Unsupported sampling eras {bad_eras}; allowed: {sorted(ALLOWED_LINK_ERAS)}"
        )
    if eff_total < 1:
        raise ValueError(f"n_total must be >= 1, got {eff_total}")
    eff_double = int(n_double)
    if eff_double < 0 or eff_double > eff_total:
        raise ValueError(
            f"n_double must satisfy 0 <= n_double <= n_total ({eff_total}), got {eff_double}"
        )
    if eff_double > 0 and (eff_total - eff_double) % 2 != 0:
        raise ValueError(
            f"When n_double > 0, (n_total - n_double) must be even; "
            f"got n_total={eff_total}, n_double={eff_double}"
        )
    if max_chars < 1:
        raise ValueError(f"max_chars must be >= 1, got {max_chars}")
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")

    issues_file = Path(issues_path)
    texts_file = Path(texts_path)
    links_file = Path(links_path)
    target_dir = Path(out_dir)

    for label, path in (
        ("issues_t0.parquet", issues_file),
        ("texts.parquet", texts_file),
        ("links.parquet", links_file),
    ):
        if not path.is_file():
            raise FileNotFoundError(f"Required input {label} not found at {path}")

    excluded_pairs: set[tuple[str, str]] = (
        _load_excluded_link_pairs(Path(exclude_key_path)) if exclude_key_path is not None else set()
    )

    issues_table = pq.read_table(issues_file, columns=["key_t0", "split_era"])
    era_set = set(eff_eras)
    era_by_key: dict[str, str] = {}
    test_keys: set[str] = set()
    for key_raw, era_raw in zip(
        issues_table.column("key_t0").to_pylist(),
        issues_table.column("split_era").to_pylist(),
        strict=True,
    ):
        if key_raw is None or era_raw is None:
            continue
        key_u = str(key_raw).upper()
        era_str = str(era_raw)
        if era_str == "test":
            test_keys.add(key_u)
        elif era_str in era_set:
            era_by_key[key_u] = era_str

    # Collect eligible links, strictly excluding test-era targets and optional excluded pairs.
    best_by_pair: dict[tuple[str, str], tuple[str, str]] = {}
    links_pf = pq.ParquetFile(links_file)
    for batch in links_pf.iter_batches(
        batch_size=batch_size,
        columns=["uid", "ticket_key", "link_type"],
    ):
        for uid_raw, key_raw, lt_raw in zip(
            batch.column(0).to_pylist(),
            batch.column(1).to_pylist(),
            batch.column(2).to_pylist(),
            strict=True,
        ):
            if uid_raw is None or key_raw is None or lt_raw is None:
                continue
            uid = str(uid_raw)
            ticket_key = str(key_raw).upper()
            lt = str(lt_raw)
            if lt not in VALID_LINK_TYPES:
                continue
            if ticket_key in test_keys:
                continue
            split_era = era_by_key.get(ticket_key)
            if split_era is None:
                continue
            pair = (uid, ticket_key)
            if pair in excluded_pairs:
                continue
            prev = best_by_pair.get(pair)
            if prev is None or (prev[0] != "subject_key" and lt == "subject_key"):
                best_by_pair[pair] = (lt, split_era)

    if link_type != "all":
        best_by_pair = {pair: info for pair, info in best_by_pair.items() if info[0] == link_type}

    candidate_uids = {pair[0] for pair in best_by_pair}
    channel_by_uid: dict[str, str] = {}
    texts_pf = pq.ParquetFile(texts_file)
    for batch in texts_pf.iter_batches(batch_size=batch_size, columns=["uid", "channel"]):
        for uid_raw, ch_raw in zip(
            batch.column(0).to_pylist(),
            batch.column(1).to_pylist(),
            strict=True,
        ):
            if uid_raw is None or ch_raw is None:
                continue
            uid = str(uid_raw)
            if uid in candidate_uids:
                channel_by_uid[uid] = str(ch_raw)

    by_stratum: dict[str, list[tuple[str, str, str, str, str]]] = defaultdict(list)
    for (uid, ticket_key), (lt, split_era) in sorted(best_by_pair.items()):
        channel = channel_by_uid.get(uid)
        if channel is None:
            continue
        by_stratum[lt].append((uid, ticket_key, lt, split_era, channel))

    frame_stratum_sizes = {lt: len(items) for lt, items in sorted(by_stratum.items())}
    eligible_total = sum(frame_stratum_sizes.values())
    if eligible_total == 0:
        raise ValueError("Zero eligible non-test links found for link audit sampling")
    if eff_total > eligible_total:
        raise ValueError(
            f"Requested n_total={eff_total} exceeds eligible link pool size {eligible_total}"
        )

    rng = random.Random(eff_seed)
    quotas = _allocate_stratum_quotas(frame_stratum_sizes, eff_total)
    selected: list[tuple[str, str, str, str, str]] = []
    for lt in sorted(quotas):
        quota = quotas[lt]
        if quota <= 0:
            continue
        bucket = sorted(by_stratum[lt], key=lambda item: (item[0], item[1]))
        rng.shuffle(bucket)
        selected.extend(bucket[:quota])

    rng.shuffle(selected)
    sample_stratum_counts = Counter(item[2] for item in selected)
    selected_uids = {item[0] for item in selected}
    selected_ticket_keys = {item[1] for item in selected}

    email_bodies: dict[str, str] = {}
    source_ids_by_uid: dict[str, str] = {}
    text_schema_names = set(texts_pf.schema_arrow.names)
    text_cols = ["uid", "cleaned_text"]
    has_source_id = "source_id" in text_schema_names
    has_channel_col = "channel" in text_schema_names
    if has_source_id:
        text_cols.append("source_id")
    if has_channel_col:
        text_cols.append("channel")

    for batch in texts_pf.iter_batches(batch_size=batch_size, columns=text_cols):
        uids_col = batch.column(0).to_pylist()
        texts_col = batch.column(1).to_pylist()
        col_idx = 2
        src_col = batch.column(col_idx).to_pylist() if has_source_id else [None] * len(uids_col)
        if has_source_id:
            col_idx += 1
        ch_col = batch.column(col_idx).to_pylist() if has_channel_col else ["email"] * len(uids_col)
        for uid_raw, text_raw, src_raw, ch_raw in zip(
            uids_col,
            texts_col,
            src_col,
            ch_col,
            strict=True,
        ):
            if uid_raw is None:
                continue
            uid = str(uid_raw)
            if uid in selected_uids:
                raw_text = "" if text_raw is None else str(text_raw)
                email_bodies[uid] = truncate_scored_text(raw_text, max_chars=max_chars)
                if src_raw is not None and (ch_raw is None or str(ch_raw) == "email"):
                    source_ids_by_uid[uid] = str(src_raw)

    missing_texts = len(selected_uids - email_bodies.keys())
    if missing_texts:
        raise ValueError(f"texts.parquet missing {missing_texts} selected link UIDs")

    mail_root = Path(mail_dir) if mail_dir is not None else None
    email_subjects = _lookup_email_subjects(
        source_ids_by_uid,
        mail_root,
        max_chars=MAX_SUBJECT_CHARS,
    )
    jira_root = Path(jira_dir) if jira_dir is not None else None
    ticket_meta = _lookup_ticket_metadata(
        selected_ticket_keys,
        jira_root,
        require_ticket_metadata=require_ticket_metadata,
    )

    sheet_rows = _make_link_sheet_rows(
        selected,
        prefix="LNK",
        email_bodies=email_bodies,
        email_subjects=email_subjects,
        ticket_meta=ticket_meta,
    )

    a1_rows: list[dict[str, str]] | None = None
    a2_rows: list[dict[str, str]] | None = None
    assignment_by_link_id: dict[str, str] = {}
    a1_id_by_link_id: dict[str, str] = {}
    a2_id_by_link_id: dict[str, str] = {}
    n_a1_only = 0
    n_a2_only = 0

    if eff_double > 0:
        sel_by_stratum: dict[str, list[tuple[str, str, str, str, str]]] = defaultdict(list)
        for rec in selected:
            sel_by_stratum[rec[2]].append(rec)
        double_quotas = _allocate_stratum_quotas(
            {lt: len(items) for lt, items in sel_by_stratum.items()},
            eff_double,
        )
        double_items: list[tuple[str, str, str, str, str]] = []
        single_pool: list[tuple[str, str, str, str, str]] = []
        for lt in sorted(sel_by_stratum):
            bucket = sorted(sel_by_stratum[lt], key=lambda rec: (rec[0], rec[1]))
            rng.shuffle(bucket)
            dq = double_quotas[lt]
            double_items.extend(bucket[:dq])
            single_pool.extend(bucket[dq:])

        single_pool.sort(key=lambda rec: (rec[0], rec[1]))
        rng.shuffle(single_pool)
        half = len(single_pool) // 2
        a1_only = single_pool[:half]
        a2_only = single_pool[half:]
        n_a1_only = len(a1_only)
        n_a2_only = len(a2_only)

        a1_selected = double_items + a1_only
        a2_selected = double_items + a2_only
        rng.shuffle(a1_selected)
        rng.shuffle(a2_selected)

        for rec in double_items:
            assignment_by_link_id[make_link_id(rec[0], rec[1])] = "double"
        for rec in a1_only:
            assignment_by_link_id[make_link_id(rec[0], rec[1])] = "a1_only"
        for rec in a2_only:
            assignment_by_link_id[make_link_id(rec[0], rec[1])] = "a2_only"

        a1_rows = _make_link_sheet_rows(
            a1_selected,
            prefix="A1",
            email_bodies=email_bodies,
            email_subjects=email_subjects,
            ticket_meta=ticket_meta,
        )
        a2_rows = _make_link_sheet_rows(
            a2_selected,
            prefix="A2",
            email_bodies=email_bodies,
            email_subjects=email_subjects,
            ticket_meta=ticket_meta,
        )
        for row in a1_rows:
            a1_id_by_link_id[row["link_id"]] = row["item_id"]
        for row in a2_rows:
            a2_id_by_link_id[row["link_id"]] = row["item_id"]

    key_rows: list[dict[str, Any]] = []
    for row, (uid, ticket_key, lt, split_era, _channel) in zip(sheet_rows, selected, strict=True):
        link_id = row["link_id"]
        key_entry: dict[str, Any] = {
            "item_id": row["item_id"],
            "link_id": link_id,
            "uid": uid,
            "ticket_key": ticket_key,
            "link_type": lt,
            "frame_stratum_size": int(frame_stratum_sizes[lt]),
            "sample_stratum_size": int(sample_stratum_counts[lt]),
            "split_era": split_era,
        }
        if eff_double > 0:
            key_entry["assignment"] = assignment_by_link_id[link_id]
            key_entry["a1_item_id"] = a1_id_by_link_id.get(link_id)
            key_entry["a2_item_id"] = a2_id_by_link_id.get(link_id)
        key_rows.append(key_entry)

    csv_path = target_dir / "link_audit_sheet.csv"
    jsonl_path = target_dir / "link_audit_sheet.jsonl"
    key_path = target_dir / "link_sample_key.jsonl"
    summary_path = target_dir / "link_sample_summary.json"

    _write_link_csv_atomic(csv_path, sheet_rows)
    _write_jsonl_atomic(jsonl_path, sheet_rows)
    _write_jsonl_atomic(key_path, key_rows)

    a1_csv_path = target_dir / "link_audit_a1.csv"
    a1_jsonl_path = target_dir / "link_audit_a1.jsonl"
    a2_csv_path = target_dir / "link_audit_a2.csv"
    a2_jsonl_path = target_dir / "link_audit_a2.jsonl"
    if a1_rows is not None and a2_rows is not None:
        _write_link_csv_atomic(a1_csv_path, a1_rows)
        _write_jsonl_atomic(a1_jsonl_path, a1_rows)
        _write_link_csv_atomic(a2_csv_path, a2_rows)
        _write_jsonl_atomic(a2_jsonl_path, a2_rows)

    ui_files: list[str] = []
    ui_html_path: Path | None = None
    if render_html:
        from sthm.annotate.ui import render_link_annotator_html

        ui_html_path = target_dir / "link_audit_app.html"
        render_link_annotator_html(
            csv_path,
            out_path=ui_html_path,
            sheet_name="link_audit_sheet",
        )
        ui_files.append(str(ui_html_path))
        if a1_rows is not None and a2_rows is not None:
            a1_app = target_dir / "link_audit_a1_app.html"
            a2_app = target_dir / "link_audit_a2_app.html"
            render_link_annotator_html(
                a1_csv_path,
                out_path=a1_app,
                sheet_name="link_audit_a1",
            )
            render_link_annotator_html(
                a2_csv_path,
                out_path=a2_app,
                sheet_name="link_audit_a2",
            )
            ui_files.extend([str(a1_app), str(a2_app)])

    git_root = Path(root).resolve() if root is not None else target_dir
    git_commit, _ = get_git_provenance(git_root)
    summary_payload: dict[str, Any] = {
        "schema_version": 1,
        "study_id": study_cfg.study_id,
        "config_sha256": study_cfg.config_sha256,
        "sthm_version": __version__,
        "git_commit": git_commit,
        "seed": eff_seed,
        "max_chars": max_chars,
        "link_type_filter": link_type,
        "excluded_prior_pairs": len(excluded_pairs),
        "allowed_eras": list(eff_eras),
        "eligible_frame_size": eligible_total,
        "frame_stratum_sizes": frame_stratum_sizes,
        "n_total": len(sheet_rows),
        "n_double": eff_double,
        "n_a1_only": n_a1_only,
        "n_a2_only": n_a2_only,
        "n_a1_total": len(a1_rows) if a1_rows is not None else 0,
        "n_a2_total": len(a2_rows) if a2_rows is not None else 0,
        "sample_stratum_counts": {
            k: int(sample_stratum_counts[k]) for k in sorted(sample_stratum_counts)
        },
        "key_path": str(key_path),
        "sheet_csv_path": str(csv_path),
        "sheet_jsonl_path": str(jsonl_path),
    }
    if a1_rows is not None and a2_rows is not None:
        summary_payload["a1_csv_path"] = str(a1_csv_path)
        summary_payload["a2_csv_path"] = str(a2_csv_path)
    if ui_html_path is not None:
        summary_payload["ui_app_path"] = str(ui_html_path)
        summary_payload["ui_files"] = ui_files
    _write_json_atomic(summary_path, summary_payload)
    return summary_payload


def _parse_bool_label(raw_val: Any, *, field_name: str, item_id: str) -> bool:
    if isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, int) and raw_val in (0, 1):
        return bool(raw_val)
    text = "" if raw_val is None else str(raw_val).strip().lower()
    if text in _TRUE_TOKENS:
        return True
    if text in _FALSE_TOKENS:
        return False
    raise ValueError(f"Invalid or missing {field_name!r} value {raw_val!r} for item {item_id!r}")


def _parse_optional_unsure(raw_val: Any, *, item_id: str) -> bool:
    if raw_val is None:
        return False
    if isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, int) and raw_val in (0, 1):
        return bool(raw_val)
    text = str(raw_val).strip().lower()
    if text == "":
        return False
    if text in _TRUE_TOKENS:
        return True
    if text in _FALSE_TOKENS:
        return False
    raise ValueError(f"Invalid 'unsure' value {raw_val!r} for item {item_id!r}")


def _load_completed_link_sheet(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"Link audit worksheet not found: {path}")
    suffix = path.suffix.lower()
    if suffix == ".jsonl":
        rows: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if stripped:
                    rows.append(json.loads(stripped))
        return rows
    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))
    raise ValueError(f"Unsupported worksheet extension {path.suffix!r}; expected .csv or .jsonl")


def _load_link_key(
    path: Path,
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[tuple[str, str], dict[str, Any]],
]:
    if not path.is_file():
        raise FileNotFoundError(f"Link sample key not found: {path}")
    by_item_id: dict[str, dict[str, Any]] = {}
    by_link_id: dict[str, dict[str, Any]] = {}
    by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            row = json.loads(stripped)
            for id_col in ("item_id", "a1_item_id", "a2_item_id"):
                val = row.get(id_col)
                if val is not None and str(val).strip():
                    by_item_id[str(val).strip()] = row
            link_id = row.get("link_id")
            if link_id is not None and str(link_id).strip():
                by_link_id[str(link_id).strip()] = row
            uid_val = row.get("uid")
            tkey_val = row.get("ticket_key")
            if uid_val is not None and tkey_val is not None:
                uid_clean = str(uid_val).strip()
                tkey_clean = str(tkey_val).strip().upper()
                if uid_clean and tkey_clean:
                    by_pair[(uid_clean, tkey_clean)] = row
    return by_item_id, by_link_id, by_pair


def _compute_precision_bundle(
    records: Sequence[tuple[str, bool, int]],
) -> dict[str, Any]:
    n_total = len(records)
    n_true = sum(1 for _, is_true, _ in records if is_true)
    unw_prec = (n_true / n_total) if n_total > 0 else None

    by_stratum_items: dict[str, list[bool]] = defaultdict(list)
    frame_sizes: dict[str, int] = {}
    for lt, is_true, frame_n in records:
        by_stratum_items[lt].append(is_true)
        frame_sizes[lt] = frame_n

    total_frame = sum(frame_sizes.values())
    by_stratum: dict[str, dict[str, Any]] = {}
    weighted_prec = 0.0
    weighted_var = 0.0

    for lt in sorted(by_stratum_items):
        vals = by_stratum_items[lt]
        n_s = len(vals)
        k_s = sum(1 for v in vals if v)
        p_s = k_s / n_s
        w_s = (frame_sizes[lt] / total_frame) if total_frame > 0 else (1.0 / len(by_stratum_items))
        weighted_prec += w_s * p_s
        weighted_var += (w_s * w_s) * (p_s * (1.0 - p_s) / n_s)
        by_stratum[lt] = {
            "n_evaluated": n_s,
            "n_true": k_s,
            "precision": p_s,
            "wilson_95": _wilson_95_interval(k_s, n_s),
            "frame_stratum_size": int(frame_sizes[lt]),
            "stratum_weight": w_s,
        }

    se = math.sqrt(max(0.0, weighted_var)) if n_total > 0 else 0.0
    return {
        "unweighted": {
            "n_evaluated": n_total,
            "n_true": n_true,
            "precision": unw_prec,
            "wilson_95": _wilson_95_interval(n_true, n_total),
        },
        "by_stratum": by_stratum,
        "stratum_weighted": {
            "precision": weighted_prec if n_total > 0 else None,
            "se": se if n_total > 0 else None,
            "ci_95": (
                {
                    "lower": max(0.0, weighted_prec - _WILSON_Z_95 * se),
                    "upper": min(1.0, weighted_prec + _WILSON_Z_95 * se),
                }
                if n_total > 0
                else {"lower": None, "upper": None}
            ),
        },
    }


def evaluate_link_audit(
    *,
    sheet_path: Path | str,
    key_path: Path | str,
    out_path: Path | str,
    config_sha256: str = "unconfigured",
    git_commit: str = "uncommitted",
    c3_threshold: float = C3_PRECISION_THRESHOLD,
) -> dict[str, Any]:
    """Compute unweighted, per-stratum, and stratum-weighted precision plus Contingency C3 check."""
    sheet_rows = _load_completed_link_sheet(Path(sheet_path))
    by_item_id, by_link_id, by_pair = _load_link_key(Path(key_path))
    if not sheet_rows:
        raise ValueError("Link audit worksheet contains zero rows")

    has_reason_code_col = any("reason_code" in r for r in sheet_rows)
    seen_row_ids: set[str] = set()
    seen_canonical_ids: set[str] = set()
    all_records: list[tuple[str, bool, int]] = []
    certain_records: list[tuple[str, bool, int]] = []
    n_unsure = 0
    reason_overall: Counter[str] = Counter()
    reason_by_stratum: dict[str, Counter[str]] = defaultdict(Counter)

    for idx, row in enumerate(sheet_rows):
        raw_item_id = row.get("item_id")
        raw_link_id = row.get("link_id")
        item_id = "" if raw_item_id is None else str(raw_item_id).strip()
        link_id = "" if raw_link_id is None else str(raw_link_id).strip()
        uid_str = "" if row.get("uid") is None else str(row.get("uid")).strip()
        tkey_upper = (
            "" if row.get("ticket_key") is None else str(row.get("ticket_key")).strip().upper()
        )
        pair_token = f"{uid_str}|{tkey_upper}" if (uid_str and tkey_upper) else ""
        row_token = link_id or item_id or pair_token
        if not row_token:
            raise ValueError(f"Missing item_id at worksheet row {idx}")

        if row_token in seen_row_ids:
            raise ValueError(f"Duplicate item_id {row_token!r} in worksheet")
        seen_row_ids.add(row_token)

        key_entry: dict[str, Any] | None = None
        if link_id and by_link_id:
            key_entry = by_link_id.get(link_id)
        if key_entry is None and item_id:
            key_entry = by_item_id.get(item_id)
        if key_entry is None and uid_str and tkey_upper:
            key_entry = by_pair.get((uid_str, tkey_upper))
        if key_entry is None:
            raise ValueError(f"Unknown item_id {row_token!r} not present in {key_path}")

        canonical_id = str(key_entry["item_id"])
        if canonical_id in seen_canonical_ids:
            raise ValueError(f"Duplicate item_id {canonical_id!r} in worksheet")
        seen_canonical_ids.add(canonical_id)

        if link_id and key_entry.get("link_id") and link_id != str(key_entry["link_id"]):
            raise ValueError(f"link_id mismatch at worksheet row {idx}")
        if row.get("uid") is not None and str(row["uid"]).strip() != str(key_entry["uid"]):
            raise ValueError(f"UID mismatch for item_id {item_id or link_id!r}")
        if (
            row.get("ticket_key") is not None
            and str(row["ticket_key"]).strip().upper() != str(key_entry["ticket_key"]).upper()
        ):
            raise ValueError(f"ticket_key mismatch for item_id {item_id or link_id!r}")

        if "is_true_link" in row:
            raw_label = row["is_true_link"]
            label_field = "is_true_link"
        elif "link_ok" in row:
            raw_label = row["link_ok"]
            label_field = "link_ok"
        else:
            raise ValueError("Worksheet missing required 'is_true_link' (or 'link_ok') column")

        is_true = _parse_bool_label(
            raw_label,
            field_name=label_field,
            item_id=item_id or link_id,
        )
        is_unsure = _parse_optional_unsure(row.get("unsure"), item_id=item_id or link_id)

        lt = str(key_entry["link_type"])
        if has_reason_code_col:
            rc = validate_link_decision(
                is_true=is_true,
                reason_code=row.get("reason_code"),
                is_unsure=is_unsure,
                row_idx=idx,
            )
            reason_overall[rc] += 1
            reason_by_stratum[lt][rc] += 1

        frame_n = int(key_entry["frame_stratum_size"])
        rec = (lt, is_true, frame_n)
        all_records.append(rec)
        if is_unsure:
            n_unsure += 1
        else:
            certain_records.append(rec)

    primary_bundle = _compute_precision_bundle(all_records)
    weighted_prec = float(primary_bundle["stratum_weighted"]["precision"])
    c3_triggered = bool(weighted_prec < c3_threshold)
    c3_action = (
        "restrict_to_subject_key_and_reaudit_100" if c3_triggered else "keep_subject_and_body_links"
    )

    excl_unsure_bundle = _compute_precision_bundle(certain_records) if certain_records else None
    reason_counts_payload: dict[str, Any] | None = None
    if has_reason_code_col:
        reason_counts_payload = {
            "overall": {code: int(reason_overall.get(code, 0)) for code in LINK_REASON_CODES},
            "by_stratum": {
                lt: {code: int(reason_by_stratum[lt].get(code, 0)) for code in LINK_REASON_CODES}
                for lt in sorted(reason_by_stratum)
            },
        }

    report: dict[str, Any] = {
        "schema_version": 1,
        "config_sha256": config_sha256,
        "sthm_version": __version__,
        "git_commit": git_commit,
        "n_evaluated": len(all_records),
        "n_unsure": n_unsure,
        "unweighted": primary_bundle["unweighted"],
        "by_stratum": primary_bundle["by_stratum"],
        "stratum_weighted": primary_bundle["stratum_weighted"],
        "excluding_unsure": excl_unsure_bundle,
        "reason_code_counts": reason_counts_payload,
        "c3_threshold": float(c3_threshold),
        "c3_restrict_to_subject_key_triggered": c3_triggered,
        "c3_recommended_action": c3_action,
    }
    _write_json_atomic(Path(out_path), report)
    return report
