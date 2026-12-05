"""Deterministic stratified blinded annotation sampler for human sentiment validation."""

from __future__ import annotations

import csv
import json
import math
import random
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sthm import __version__
from sthm.config import StudyConfig
from sthm.manifest import get_git_provenance
from sthm.scoring.common import (
    DEFAULT_MAX_CHARS,
    VALID_PRED_CLASSES,
    atomic_replace,
    truncate_scored_text,
)

BLINDED_WORKSHEET_COLUMNS: tuple[str, ...] = (
    "item_id",
    "uid",
    "channel",
    "scored_text",
    "sentiment",
    "unsure",
    "note",
)
ALLOWED_SAMPLE_ERAS: frozenset[str] = frozenset({"train", "val", "embargo"})
_SOURCE_ID_IID_RE = re.compile(r"^(\d+):")


@dataclass(frozen=True, slots=True)
class _EligibleRecord:
    uid: str
    channel: str
    year: int
    split_era: str
    roberta_pred_class: str
    roberta_polarity: float
    roberta_max_softmax_score: float
    vader_pred_class: str
    vader_polarity: float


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


def _write_blinded_csv_atomic(path: Path, rows: Sequence[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=list(BLINDED_WORKSHEET_COLUMNS),
            lineterminator="\n",
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row[col] for col in BLINDED_WORKSHEET_COLUMNS})
    atomic_replace(tmp_path, path)


def _allocate_cell_quotas(
    capacities: dict[tuple[str, str], int], target: int
) -> dict[tuple[str, str], int]:
    """Allocate `target` items evenly across non-empty strata using water-filling."""
    keys = sorted(capacities)
    alloc: dict[tuple[str, str], int] = {k: 0 for k in keys}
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


def _allocate_year_quotas(by_year_counts: dict[int, int], target: int) -> dict[int, int]:
    """Proportionally allocate `target` items across year sub-strata (Hamilton rounding)."""
    if target <= 0:
        return {year: 0 for year in by_year_counts}
    total = sum(by_year_counts.values())
    if target > total:
        raise ValueError(f"Requested {target} items from cell of size {total}")

    years = sorted(by_year_counts)
    quotas: dict[int, int] = {}
    remainders: list[tuple[float, int]] = []
    used = 0
    for year in years:
        exact = target * (by_year_counts[year] / total)
        base = min(by_year_counts[year], int(math.floor(exact)))
        quotas[year] = base
        used += base
        remainders.append((exact - base, year))

    left = target - used
    if left > 0:
        # Sort descending by remainder, tie-breaking deterministically by ascending year.
        for _, year in sorted(remainders, key=lambda pair: (-pair[0], pair[1])):
            if left == 0:
                break
            if quotas[year] < by_year_counts[year]:
                quotas[year] += 1
                left -= 1
    return quotas


def _draw_stratified_subset(
    pool: Sequence[_EligibleRecord],
    total_k: int,
    rng: random.Random,
) -> tuple[list[_EligibleRecord], dict[str, int]]:
    """Draw `total_k` items stratified by `(channel, roberta_pred_class)` and `year`."""
    if total_k == 0:
        return [], {}

    by_cell: dict[tuple[str, str], dict[int, list[_EligibleRecord]]] = defaultdict(
        lambda: defaultdict(list)
    )
    cell_caps: dict[tuple[str, str], int] = Counter()
    for rec in pool:
        cell = (rec.channel, rec.roberta_pred_class)
        by_cell[cell][rec.year].append(rec)
        cell_caps[cell] += 1

    if total_k > sum(cell_caps.values()):
        raise ValueError(
            f"Requested {total_k} items, but only {sum(cell_caps.values())} eligible items exist"
        )

    cell_quotas = _allocate_cell_quotas(dict(cell_caps), total_k)
    selected: list[_EligibleRecord] = []
    for cell in sorted(cell_quotas):
        quota = cell_quotas[cell]
        if quota == 0:
            continue
        year_map = by_cell[cell]
        year_counts = {y: len(recs) for y, recs in year_map.items()}
        year_quotas = _allocate_year_quotas(year_counts, quota)
        for year in sorted(year_quotas):
            yq = year_quotas[year]
            if yq <= 0:
                continue
            bucket = sorted(year_map[year], key=lambda item: item.uid)
            rng.shuffle(bucket)
            selected.extend(bucket[:yq])

    frame_cell_sizes = {f"{ch}:{cls}": cnt for (ch, cls), cnt in sorted(cell_caps.items())}
    return selected, frame_cell_sizes


def _collect_eligible_message_metadata(
    *,
    issues_path: Path,
    texts_path: Path,
    links_path: Path,
    eras: Sequence[str],
    batch_size: int,
) -> dict[str, tuple[str, int, str]]:
    """Build deterministic map `uid -> (channel, created_ms, split_era)` excluding test era."""
    import pyarrow.parquet as pq

    issues_table = pq.read_table(issues_path, columns=["iid", "key_t0", "t0_ms", "split_era"])
    era_set = set(eras)

    target_key_map: dict[str, tuple[int, str]] = {}
    target_iid_map: dict[int, tuple[int, str]] = {}
    test_keys: set[str] = set()
    test_iids: set[int] = set()

    iids = issues_table.column("iid").to_pylist()
    keys = issues_table.column("key_t0").to_pylist()
    t0s = issues_table.column("t0_ms").to_pylist()
    split_eras = issues_table.column("split_era").to_pylist()

    for iid_raw, key_raw, t0_raw, era_raw in zip(iids, keys, t0s, split_eras, strict=True):
        if iid_raw is None or key_raw is None or t0_raw is None or era_raw is None:
            continue
        iid = int(iid_raw)
        key_u = str(key_raw).upper()
        t0_ms = int(t0_raw)
        era = str(era_raw)
        if era == "test":
            test_keys.add(key_u)
            test_iids.add(iid)
        elif era in era_set:
            target_key_map[key_u] = (t0_ms, era)
            target_iid_map[iid] = (t0_ms, era)

    links_pf = pq.ParquetFile(links_path)
    target_email_links: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    test_linked_uids: set[str] = set()
    for batch in links_pf.iter_batches(
        batch_size=batch_size,
        columns=["uid", "ticket_key", "created_ms"],
    ):
        for uid_raw, key_raw, ts_raw in zip(
            batch.column(0).to_pylist(),
            batch.column(1).to_pylist(),
            batch.column(2).to_pylist(),
            strict=True,
        ):
            if uid_raw is None or key_raw is None or ts_raw is None:
                continue
            uid = str(uid_raw)
            key_u = str(key_raw).upper()
            if key_u in test_keys:
                test_linked_uids.add(uid)
            target = target_key_map.get(key_u)
            if target is not None:
                t0_ms, era = target
                target_email_links[uid].append((int(ts_raw), t0_ms, era))

    texts_pf = pq.ParquetFile(texts_path)
    eligible: dict[str, tuple[str, int, str]] = {}
    for batch in texts_pf.iter_batches(
        batch_size=batch_size,
        columns=["uid", "channel", "source_id", "created_ms", "issue_key"],
    ):
        for uid_raw, ch_raw, src_raw, ts_raw, ik_raw in zip(
            batch.column(0).to_pylist(),
            batch.column(1).to_pylist(),
            batch.column(2).to_pylist(),
            batch.column(3).to_pylist(),
            batch.column(4).to_pylist(),
            strict=True,
        ):
            if uid_raw is None or ch_raw is None or ts_raw is None:
                continue
            uid = str(uid_raw)
            channel = str(ch_raw)
            msg_ts = int(ts_raw)

            if channel == "jira_comment":
                key_u = str(ik_raw).upper() if ik_raw is not None else ""
                match = _SOURCE_ID_IID_RE.match(str(src_raw)) if src_raw is not None else None
                iid_val = int(match.group(1)) if match is not None else None
                if key_u in test_keys or (iid_val is not None and iid_val in test_iids):
                    continue
                target = target_key_map.get(key_u)
                if target is None and iid_val is not None:
                    target = target_iid_map.get(iid_val)
                if target is None:
                    continue
                t0_ms, era = target
                if msg_ts < t0_ms:
                    eligible[uid] = ("jira_comment", msg_ts, era)
            elif channel == "email":
                if uid in test_linked_uids:
                    continue
                matches = [
                    (t0_ms, era)
                    for link_ts, t0_ms, era in target_email_links.get(uid, ())
                    if msg_ts < t0_ms and link_ts < t0_ms
                ]
                if not matches:
                    continue
                matches.sort(key=lambda pair: (pair[0], pair[1]))
                eligible[uid] = ("email", msg_ts, matches[0][1])

    return eligible


def _load_scores_for_eligible(
    *,
    vader_path: Path,
    roberta_path: Path,
    eligible_meta: dict[str, tuple[str, int, str]],
    batch_size: int,
) -> list[_EligibleRecord]:
    import pyarrow.parquet as pq

    eligible_uids = set(eligible_meta)

    vader_map: dict[str, tuple[float, str]] = {}
    vader_pf = pq.ParquetFile(vader_path)
    for batch in vader_pf.iter_batches(
        batch_size=batch_size,
        columns=["uid", "polarity", "pred_class"],
    ):
        for uid_raw, pol_raw, cls_raw in zip(
            batch.column(0).to_pylist(),
            batch.column(1).to_pylist(),
            batch.column(2).to_pylist(),
            strict=True,
        ):
            if uid_raw is None:
                continue
            uid = str(uid_raw)
            if uid not in eligible_uids:
                continue
            pred_cls = str(cls_raw)
            if pred_cls not in VALID_PRED_CLASSES:
                raise ValueError(f"Invalid VADER pred_class {pred_cls!r} for uid {uid!r}")
            vader_map[uid] = (float(pol_raw), pred_cls)

    roberta_map: dict[str, tuple[float, str, float]] = {}
    roberta_pf = pq.ParquetFile(roberta_path)
    for batch in roberta_pf.iter_batches(
        batch_size=batch_size,
        columns=["uid", "polarity", "pred_class", "max_softmax_score"],
    ):
        for uid_raw, pol_raw, cls_raw, mss_raw in zip(
            batch.column(0).to_pylist(),
            batch.column(1).to_pylist(),
            batch.column(2).to_pylist(),
            batch.column(3).to_pylist(),
            strict=True,
        ):
            if uid_raw is None:
                continue
            uid = str(uid_raw)
            if uid not in eligible_uids:
                continue
            pred_cls = str(cls_raw)
            if pred_cls not in VALID_PRED_CLASSES:
                raise ValueError(f"Invalid RoBERTa pred_class {pred_cls!r} for uid {uid!r}")
            roberta_map[uid] = (float(pol_raw), pred_cls, float(mss_raw))

    if len(vader_map) != len(eligible_uids):
        missing = len(eligible_uids - vader_map.keys())
        raise ValueError(f"scores_vader.parquet missing {missing} eligible UIDs")
    if len(roberta_map) != len(eligible_uids):
        missing = len(eligible_uids - roberta_map.keys())
        raise ValueError(f"scores_roberta.parquet missing {missing} eligible UIDs")

    records: list[_EligibleRecord] = []
    for uid in sorted(eligible_uids):
        channel, created_ms, split_era = eligible_meta[uid]
        year = datetime.fromtimestamp(created_ms // 1000, tz=UTC).year
        v_pol, v_cls = vader_map[uid]
        r_pol, r_cls, r_mss = roberta_map[uid]
        records.append(
            _EligibleRecord(
                uid=uid,
                channel=channel,
                year=year,
                split_era=split_era,
                roberta_pred_class=r_cls,
                roberta_polarity=r_pol,
                roberta_max_softmax_score=r_mss,
                vader_pred_class=v_cls,
                vader_polarity=v_pol,
            )
        )
    return records


def _load_truncated_texts(
    texts_path: Path,
    selected_uids: set[str],
    *,
    max_chars: int,
    batch_size: int,
) -> dict[str, str]:
    import pyarrow.parquet as pq

    texts_pf = pq.ParquetFile(texts_path)
    out: dict[str, str] = {}
    for batch in texts_pf.iter_batches(batch_size=batch_size, columns=["uid", "cleaned_text"]):
        for uid_raw, text_raw in zip(
            batch.column(0).to_pylist(), batch.column(1).to_pylist(), strict=True
        ):
            if uid_raw is None:
                continue
            uid = str(uid_raw)
            if uid in selected_uids:
                raw_text = "" if text_raw is None else str(text_raw)
                out[uid] = truncate_scored_text(raw_text, max_chars=max_chars)
    missing = len(selected_uids - out.keys())
    if missing:
        raise ValueError(f"texts.parquet missing {missing} selected UIDs on second pass")
    return out


def _make_blinded_rows(
    records: Sequence[_EligibleRecord],
    *,
    prefix: str,
    scored_texts: dict[str, str],
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for idx, rec in enumerate(records, start=1):
        rows.append(
            {
                "item_id": f"{prefix}-{idx:04d}",
                "uid": rec.uid,
                "channel": rec.channel,
                "scored_text": scored_texts[rec.uid],
                "sentiment": "",
                "unsure": "",
                "note": "",
            }
        )
    return rows


def sample_annotation_sheets(
    study_cfg: StudyConfig,
    *,
    issues_path: Path | str,
    texts_path: Path | str,
    links_path: Path | str,
    vader_path: Path | str,
    roberta_path: Path | str,
    out_dir: Path | str,
    n_total: int | None = None,
    n_double: int | None = None,
    n_calibration: int | None = None,
    eras: Sequence[str] | None = None,
    seed: int | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
    render_html: bool = True,
    batch_size: int = 10_000,
    root: Path | str | None = None,
) -> dict[str, Any]:
    """Draw deterministic stratified blinded annotation worksheets and a separate scoring key."""
    val_cfg = study_cfg.raw.get("validation")
    sent_cfg = val_cfg.get("sentiment") if isinstance(val_cfg, dict) else {}
    if not isinstance(sent_cfg, dict):
        sent_cfg = {}

    eff_total = int(sent_cfg.get("n_total", 300)) if n_total is None else int(n_total)
    eff_double = int(sent_cfg.get("n_double", 200)) if n_double is None else int(n_double)
    eff_cal = (
        int(sent_cfg.get("n_calibration", 30)) if n_calibration is None else int(n_calibration)
    )
    eff_eras = (
        tuple(str(e) for e in sent_cfg.get("eras", ("train", "val")))
        if eras is None
        else tuple(str(e) for e in eras)
    )
    eff_seed = study_cfg.seed if seed is None else int(seed)

    if not eff_eras:
        raise ValueError("eras must contain at least one split era")
    if "test" in eff_eras:
        raise ValueError("Test-era messages must never be sampled for annotation")
    bad_eras = [e for e in eff_eras if e not in ALLOWED_SAMPLE_ERAS]
    if bad_eras:
        raise ValueError(
            f"Unsupported sampling eras {bad_eras}; allowed: {sorted(ALLOWED_SAMPLE_ERAS)}"
        )
    if eff_total < 1:
        raise ValueError(f"n_total must be >= 1, got {eff_total}")
    if not (0 <= eff_double <= eff_total):
        raise ValueError(
            f"n_double must satisfy 0 <= n_double <= n_total ({eff_total}), got {eff_double}"
        )
    if eff_cal < 0:
        raise ValueError(f"n_calibration must be >= 0, got {eff_cal}")
    if max_chars < 1:
        raise ValueError(f"max_chars must be >= 1, got {max_chars}")
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")

    issues_file = Path(issues_path)
    texts_file = Path(texts_path)
    links_file = Path(links_path)
    vader_file = Path(vader_path)
    roberta_file = Path(roberta_path)
    target_dir = Path(out_dir)

    for label, path in (
        ("issues_t0.parquet", issues_file),
        ("texts.parquet", texts_file),
        ("links.parquet", links_file),
        ("scores_vader.parquet", vader_file),
        ("scores_roberta.parquet", roberta_file),
    ):
        if not path.is_file():
            raise FileNotFoundError(f"Required input {label} not found at {path}")

    eligible_meta = _collect_eligible_message_metadata(
        issues_path=issues_file,
        texts_path=texts_file,
        links_path=links_file,
        eras=eff_eras,
        batch_size=batch_size,
    )
    pool = _load_scores_for_eligible(
        vader_path=vader_file,
        roberta_path=roberta_file,
        eligible_meta=eligible_meta,
        batch_size=batch_size,
    )
    if eff_cal + eff_total > len(pool):
        raise ValueError(
            f"Requested n_calibration + n_total = {eff_cal + eff_total} exceeds eligible frame "
            f"size {len(pool)}"
        )

    rng = random.Random(eff_seed)
    calibration_items, frame_cell_sizes_all = _draw_stratified_subset(pool, eff_cal, rng)
    cal_uids = {item.uid for item in calibration_items}
    remaining_pool = [rec for rec in pool if rec.uid not in cal_uids]

    # Compute exact frame cell sizes over the full pre-main eligible pool for strata reporting.
    full_cell_counts = Counter(f"{rec.channel}:{rec.roberta_pred_class}" for rec in pool)
    main_items, main_pool_cell_sizes = _draw_stratified_subset(remaining_pool, eff_total, rng)
    if not frame_cell_sizes_all:
        frame_cell_sizes_all = dict(sorted(full_cell_counts.items()))
    del main_pool_cell_sizes

    by_cell_main: dict[tuple[str, str], list[_EligibleRecord]] = defaultdict(list)
    for rec in main_items:
        by_cell_main[(rec.channel, rec.roberta_pred_class)].append(rec)
    main_caps = {cell: len(items) for cell, items in by_cell_main.items()}
    double_quotas = _allocate_cell_quotas(main_caps, eff_double)

    double_items: list[_EligibleRecord] = []
    single_pool: list[_EligibleRecord] = []
    for cell in sorted(by_cell_main):
        items = sorted(by_cell_main[cell], key=lambda item: item.uid)
        rng.shuffle(items)
        dq = double_quotas[cell]
        double_items.extend(items[:dq])
        single_pool.extend(items[dq:])

    single_pool.sort(key=lambda item: item.uid)
    rng.shuffle(single_pool)
    n_a1_single = (len(single_pool) + 1) // 2
    a1_only = single_pool[:n_a1_single]
    a2_only = single_pool[n_a1_single:]

    assignment_by_uid: dict[str, str] = {}
    for rec in double_items:
        assignment_by_uid[rec.uid] = "double"
    for rec in a1_only:
        assignment_by_uid[rec.uid] = "a1_only"
    for rec in a2_only:
        assignment_by_uid[rec.uid] = "a2_only"

    main_shuffled = list(main_items)
    a1_shuffled = double_items + a1_only
    a2_shuffled = double_items + a2_only
    cal_shuffled = list(calibration_items)

    rng.shuffle(main_shuffled)
    rng.shuffle(a1_shuffled)
    rng.shuffle(a2_shuffled)
    rng.shuffle(cal_shuffled)

    selected_uids = {rec.uid for rec in main_shuffled} | {rec.uid for rec in cal_shuffled}
    scored_texts = _load_truncated_texts(
        texts_file,
        selected_uids,
        max_chars=max_chars,
        batch_size=batch_size,
    )

    main_rows = _make_blinded_rows(main_shuffled, prefix="ANN", scored_texts=scored_texts)
    a1_rows = _make_blinded_rows(a1_shuffled, prefix="A1", scored_texts=scored_texts)
    a2_rows = _make_blinded_rows(a2_shuffled, prefix="A2", scored_texts=scored_texts)

    _write_blinded_csv_atomic(target_dir / "main_blinded.csv", main_rows)
    _write_jsonl_atomic(target_dir / "main_blinded.jsonl", main_rows)
    _write_blinded_csv_atomic(target_dir / "annotator_a1.csv", a1_rows)
    _write_jsonl_atomic(target_dir / "annotator_a1.jsonl", a1_rows)
    _write_blinded_csv_atomic(target_dir / "annotator_a2.csv", a2_rows)
    _write_jsonl_atomic(target_dir / "annotator_a2.jsonl", a2_rows)

    written_files = [
        str(target_dir / "main_blinded.csv"),
        str(target_dir / "main_blinded.jsonl"),
        str(target_dir / "annotator_a1.csv"),
        str(target_dir / "annotator_a1.jsonl"),
        str(target_dir / "annotator_a2.csv"),
        str(target_dir / "annotator_a2.jsonl"),
    ]
    if eff_cal > 0:
        cal_rows = _make_blinded_rows(cal_shuffled, prefix="CAL", scored_texts=scored_texts)
        _write_blinded_csv_atomic(target_dir / "calibration_blinded.csv", cal_rows)
        _write_jsonl_atomic(target_dir / "calibration_blinded.jsonl", cal_rows)
        written_files.extend(
            [
                str(target_dir / "calibration_blinded.csv"),
                str(target_dir / "calibration_blinded.jsonl"),
            ]
        )

    key_rows: list[dict[str, Any]] = []
    for split_name, rec_list in (("calibration", cal_shuffled), ("main", main_shuffled)):
        for rec in sorted(rec_list, key=lambda item: item.uid):
            cell_key = f"{rec.channel}:{rec.roberta_pred_class}"
            key_rows.append(
                {
                    "uid": rec.uid,
                    "split": split_name,
                    "assignment": (
                        "calibration" if split_name == "calibration" else assignment_by_uid[rec.uid]
                    ),
                    "channel": rec.channel,
                    "year": rec.year,
                    "split_era": rec.split_era,
                    "stratum_cell": cell_key,
                    "frame_cell_size": int(full_cell_counts[cell_key]),
                    "vader_pred_class": rec.vader_pred_class,
                    "vader_polarity": rec.vader_polarity,
                    "roberta_pred_class": rec.roberta_pred_class,
                    "roberta_polarity": rec.roberta_polarity,
                    "roberta_max_softmax_score": rec.roberta_max_softmax_score,
                }
            )
    key_path = target_dir / "sample_key.jsonl"
    _write_jsonl_atomic(key_path, key_rows)

    main_cell_counts = Counter(f"{rec.channel}:{rec.roberta_pred_class}" for rec in main_shuffled)
    cal_cell_counts = Counter(f"{rec.channel}:{rec.roberta_pred_class}" for rec in cal_shuffled)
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
        "eras": list(eff_eras),
        "eligible_frame_size": len(pool),
        "frame_cell_sizes": dict(sorted(full_cell_counts.items())),
        "n_calibration": len(cal_shuffled),
        "n_total": len(main_shuffled),
        "n_double": len(double_items),
        "n_a1_only": len(a1_only),
        "n_a2_only": len(a2_only),
        "n_a1_total": len(a1_shuffled),
        "n_a2_total": len(a2_shuffled),
        "main_cell_counts": dict(sorted(main_cell_counts.items())),
        "calibration_cell_counts": dict(sorted(cal_cell_counts.items())),
        "key_path": str(key_path),
        "blinded_files": written_files,
    }
    summary_path = target_dir / "sample_summary.json"
    _write_json_atomic(summary_path, summary_payload)

    if render_html:
        from sthm.annotate.ui import render_sentiment_annotator_html

        ui_targets = [
            (target_dir / "annotator_a1.csv", target_dir / "annotator_a1_app.html", "annotator_a1"),
            (target_dir / "annotator_a2.csv", target_dir / "annotator_a2_app.html", "annotator_a2"),
        ]
        if eff_cal > 0:
            ui_targets.append(
                (
                    target_dir / "calibration_blinded.csv",
                    target_dir / "calibration_app.html",
                    "calibration_blinded",
                )
            )
        ui_files: list[str] = []
        for csv_src, html_dst, s_name in ui_targets:
            render_sentiment_annotator_html(
                csv_src,
                out_path=html_dst,
                sheet_name=s_name,
            )
            ui_files.append(str(html_dst))
        summary_payload["ui_files"] = ui_files

    return summary_payload
