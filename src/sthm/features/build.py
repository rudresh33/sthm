"""Streaming, low-memory, leakage-safe feature table assembly for sthm build features."""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sthm import __version__
from sthm.config import FORBIDDEN_JIRA_FIELDS, VALID_LINK_TYPES, StudyConfig
from sthm.landmark.cohort import MODEL_B
from sthm.manifest import get_git_provenance, register_file
from sthm.scoring.common import (
    SIMPLEX_TOLERANCE,
    VALID_PRED_CLASSES,
    atomic_replace,
    resolve_input_sha256,
    resolve_repo_root,
)

METADATA_COLUMNS: tuple[str, ...] = ("iid", "key_t0", "created_ms", "t0_ms", "split_era")
LABEL_COLUMNS: tuple[str, ...] = ("y", "qualifying_kinds", "n_qualifying", "first_qualifying_ms")

# Model B: 12 allowlisted structural features reconstructed strictly at t0.
STRUCTURAL_FEATURES: tuple[str, ...] = MODEL_B

# Pre-t0 communication volume and participation features (strictly created_ms < t0_ms).
COMMS_VOLUME_FEATURES: tuple[str, ...] = (
    "n_comms_pre_t0",
    "n_jira_comments_pre_t0",
    "n_emails_pre_t0",
    "has_pre_t0_comms",
    "has_pre_t0_jira_comments",
    "has_pre_t0_emails",
    "n_unique_authors_pre_t0",
)

# Model C communication sentiment block (VADER). Undefined (NaN) when n_comms_pre_t0 == 0.
VADER_FEATURES: tuple[str, ...] = (
    "vader_polarity_mean",
    "vader_polarity_min",
    "vader_polarity_max",
    "vader_polarity_std",
    "vader_neg_share",
    "vader_pos_share",
)

# Model D communication sentiment block (RoBERTa). Undefined (NaN) when n_comms_pre_t0 == 0.
# Note: roberta_max_softmax_score_mean is raw softmax peak probability, never calibrated confidence.
ROBERTA_FEATURES: tuple[str, ...] = (
    "roberta_polarity_mean",
    "roberta_polarity_min",
    "roberta_polarity_max",
    "roberta_polarity_std",
    "roberta_neg_share",
    "roberta_pos_share",
    "roberta_max_softmax_score_mean",
)

MODEL_B_COLUMNS: tuple[str, ...] = STRUCTURAL_FEATURES
MODEL_C_VADER_COLUMNS: tuple[str, ...] = (
    STRUCTURAL_FEATURES + COMMS_VOLUME_FEATURES + VADER_FEATURES
)
MODEL_D_ROBERTA_COLUMNS: tuple[str, ...] = (
    STRUCTURAL_FEATURES + COMMS_VOLUME_FEATURES + ROBERTA_FEATURES
)
ALL_FEATURE_COLUMNS: tuple[str, ...] = (
    STRUCTURAL_FEATURES + COMMS_VOLUME_FEATURES + VADER_FEATURES + ROBERTA_FEATURES
)

DEFAULT_FEATURE_BATCH_SIZE = 10_000
_SOURCE_ID_IID_RE = re.compile(r"^(\d+):")
_WILSON_Z_95 = 1.959963984540054


def _is_missing_value(val: Any) -> bool:
    return val is None or (isinstance(val, float) and math.isnan(val))


def _wilson_95_interval(successes: int, total: int) -> tuple[float | None, float | None]:
    if total <= 0:
        return None, None
    p = successes / total
    z2 = _WILSON_Z_95 * _WILSON_Z_95
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (_WILSON_Z_95 * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    atomic_replace(tmp_path, path)


def _validate_feature_policy(study_cfg: StudyConfig, issue_columns: Sequence[str]) -> None:
    features_raw = study_cfg.raw.get("features")
    if not isinstance(features_raw, dict):
        raise ValueError("Study config must define a features mapping")
    if features_raw.get("default") != "deny":
        raise ValueError("features.default must be 'deny'")

    raw_b = features_raw.get("model_B_structural")
    if isinstance(raw_b, list):
        unknown_b = [col for col in raw_b if col not in STRUCTURAL_FEATURES]
        if unknown_b:
            raise ValueError(f"Unrecognized Model B fields not in allowlist: {unknown_b}")

    for col in issue_columns:
        if col in FORBIDDEN_JIRA_FIELDS or col.startswith("customfield_"):
            raise ValueError(f"Forbidden field {col!r} found in issues_t0.parquet")

    required_issue_cols = METADATA_COLUMNS + STRUCTURAL_FEATURES + LABEL_COLUMNS
    col_set = set(issue_columns)
    missing = [col for col in required_issue_cols if col not in col_set]
    if missing:
        raise ValueError(f"issues_t0.parquet missing required columns: {missing}")


def _validate_test_labels_null(
    eras: Sequence[str | None],
    label_columns: dict[str, Sequence[Any]],
) -> None:
    for idx, era in enumerate(eras):
        if era != "test":
            continue
        for col_name, values in label_columns.items():
            if values[idx] is not None:
                raise ValueError(
                    f"Test-era label column {col_name!r} is non-null at row {idx}; "
                    "test labels must stay sealed."
                )


def _load_email_links(
    links_path: Path,
    key_to_idx: dict[str, int],
    *,
    allowed_link_types: Sequence[str] = VALID_LINK_TYPES,
    batch_size: int,
) -> dict[str, list[tuple[int, int]]]:
    import pyarrow.parquet as pq

    allowed_set = set(allowed_link_types)
    if not allowed_set or not allowed_set.issubset(VALID_LINK_TYPES):
        raise ValueError(
            f"Unsupported allowed_link_types {list(allowed_link_types)!r}; "
            f"expected non-empty subset of {list(VALID_LINK_TYPES)}"
        )

    links_pf = pq.ParquetFile(links_path)
    schema_names = set(links_pf.schema_arrow.names)
    for req in ("uid", "ticket_key", "created_ms"):
        if req not in schema_names:
            raise ValueError(f"links.parquet missing required column {req!r}")

    has_link_type = "link_type" in schema_names
    if not has_link_type and allowed_set != set(VALID_LINK_TYPES):
        raise ValueError(
            "links.parquet missing required column 'link_type' for allowed_link_types filtering"
        )

    cols = ["uid", "ticket_key", "created_ms"] + (["link_type"] if has_link_type else [])
    email_links: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for batch in links_pf.iter_batches(batch_size=batch_size, columns=cols):
        uids = batch.column(0).to_pylist()
        keys = batch.column(1).to_pylist()
        created_list = batch.column(2).to_pylist()
        types_list = batch.column(3).to_pylist() if has_link_type else [None] * len(uids)
        for uid, ticket_key, created_ms, lt_raw in zip(
            uids, keys, created_list, types_list, strict=True
        ):
            if uid is None or ticket_key is None or created_ms is None:
                continue
            if has_link_type and (lt_raw is None or str(lt_raw) not in allowed_set):
                continue
            row_idx = key_to_idx.get(str(ticket_key).upper())
            if row_idx is not None:
                email_links[str(uid)].append((row_idx, int(created_ms)))
    return email_links


def _collect_pre_t0_messages(
    texts_path: Path,
    *,
    key_to_idx: dict[str, int],
    iid_to_idx: dict[int, int],
    t0_by_idx: Sequence[int],
    email_links_by_uid: dict[str, list[tuple[int, int]]],
    batch_size: int,
) -> tuple[dict[int, dict[str, tuple[str, str]]], set[str]]:
    """Stream metadata columns only from texts.parquet and keep strictly created_ms < t0_ms."""
    import pyarrow.parquet as pq

    texts_pf = pq.ParquetFile(texts_path)
    schema_names = set(texts_pf.schema_arrow.names)
    req_cols = ["uid", "channel", "source_id", "created_ms", "author_hash", "issue_key"]
    missing = [col for col in req_cols if col not in schema_names]
    if missing:
        raise ValueError(f"texts.parquet missing required columns: {missing}")

    issue_msgs: dict[int, dict[str, tuple[str, str]]] = defaultdict(dict)
    needed_uids: set[str] = set()

    for batch in texts_pf.iter_batches(batch_size=batch_size, columns=req_cols):
        uids = batch.column(0).to_pylist()
        channels = batch.column(1).to_pylist()
        source_ids = batch.column(2).to_pylist()
        created_list = batch.column(3).to_pylist()
        authors = batch.column(4).to_pylist()
        issue_keys = batch.column(5).to_pylist()

        for uid_raw, ch_raw, src_raw, ts_raw, auth_raw, ik_raw in zip(
            uids, channels, source_ids, created_list, authors, issue_keys, strict=True
        ):
            if uid_raw is None or ch_raw is None or ts_raw is None:
                continue
            uid = str(uid_raw)
            channel = str(ch_raw)
            msg_ts = int(ts_raw)
            author_hash = str(auth_raw) if auth_raw is not None else ""

            if channel == "jira_comment":
                row_idx: int | None = None
                if ik_raw is not None:
                    row_idx = key_to_idx.get(str(ik_raw).upper())
                if row_idx is None and src_raw is not None:
                    match = _SOURCE_ID_IID_RE.match(str(src_raw))
                    if match is not None:
                        row_idx = iid_to_idx.get(int(match.group(1)))
                if row_idx is None:
                    continue
                if msg_ts < t0_by_idx[row_idx]:
                    issue_msgs[row_idx][uid] = ("jira_comment", author_hash)
                    needed_uids.add(uid)
            elif channel == "email":
                for row_idx, link_ts in email_links_by_uid.get(uid, ()):
                    t0_ms = t0_by_idx[row_idx]
                    if msg_ts < t0_ms and link_ts < t0_ms:
                        issue_msgs[row_idx][uid] = ("email", author_hash)
                        needed_uids.add(uid)

    return issue_msgs, needed_uids


def _load_filtered_vader_scores(
    vader_path: Path,
    needed_uids: set[str],
    *,
    batch_size: int,
) -> dict[str, tuple[float, str]]:
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(vader_path)
    schema_names = set(pf.schema_arrow.names)
    for req in ("uid", "polarity", "pred_class"):
        if req not in schema_names:
            raise ValueError(f"scores_vader.parquet missing required column {req!r}")

    seen_uids: set[str] = set()
    scores: dict[str, tuple[float, str]] = {}
    for batch in pf.iter_batches(batch_size=batch_size, columns=["uid", "polarity", "pred_class"]):
        uids = batch.column(0).to_pylist()
        polarities = batch.column(1).to_pylist()
        pred_classes = batch.column(2).to_pylist()
        for uid_raw, pol_raw, cls_raw in zip(uids, polarities, pred_classes, strict=True):
            if uid_raw is None or pol_raw is None or cls_raw is None:
                raise ValueError("scores_vader.parquet contains null values in required columns")
            uid = str(uid_raw)
            if uid in seen_uids:
                raise ValueError(f"scores_vader.parquet contains duplicate uid {uid!r}")
            seen_uids.add(uid)

            pol = float(pol_raw)
            if (
                not math.isfinite(pol)
                or pol < -1.0 - SIMPLEX_TOLERANCE
                or pol > 1.0 + SIMPLEX_TOLERANCE
            ):
                raise ValueError(f"scores_vader.parquet has invalid polarity for uid {uid!r}")
            pred_cls = str(cls_raw)
            if pred_cls not in VALID_PRED_CLASSES:
                raise ValueError(f"scores_vader.parquet has invalid pred_class {pred_cls!r}")

            if uid in needed_uids:
                scores[uid] = (pol, pred_cls)

    missing_count = len(needed_uids - scores.keys())
    if missing_count:
        raise ValueError(f"scores_vader.parquet missing {missing_count} pre-t0 message UIDs")
    return scores


def _load_filtered_roberta_scores(
    roberta_path: Path,
    needed_uids: set[str],
    *,
    batch_size: int,
) -> dict[str, tuple[float, str, float]]:
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(roberta_path)
    schema_names = set(pf.schema_arrow.names)
    for req in ("uid", "polarity", "pred_class", "max_softmax_score"):
        if req not in schema_names:
            raise ValueError(f"scores_roberta.parquet missing required column {req!r}")

    seen_uids: set[str] = set()
    scores: dict[str, tuple[float, str, float]] = {}
    for batch in pf.iter_batches(
        batch_size=batch_size,
        columns=["uid", "polarity", "pred_class", "max_softmax_score"],
    ):
        uids = batch.column(0).to_pylist()
        polarities = batch.column(1).to_pylist()
        pred_classes = batch.column(2).to_pylist()
        max_softmaxes = batch.column(3).to_pylist()
        for uid_raw, pol_raw, cls_raw, mss_raw in zip(
            uids, polarities, pred_classes, max_softmaxes, strict=True
        ):
            if uid_raw is None or pol_raw is None or cls_raw is None or mss_raw is None:
                raise ValueError("scores_roberta.parquet contains null values in required columns")
            uid = str(uid_raw)
            if uid in seen_uids:
                raise ValueError(f"scores_roberta.parquet contains duplicate uid {uid!r}")
            seen_uids.add(uid)

            pol = float(pol_raw)
            mss = float(mss_raw)
            if (
                not math.isfinite(pol)
                or pol < -1.0 - SIMPLEX_TOLERANCE
                or pol > 1.0 + SIMPLEX_TOLERANCE
            ):
                raise ValueError(f"scores_roberta.parquet has invalid polarity for uid {uid!r}")
            if not math.isfinite(mss) or mss < 0.0 or mss > 1.0 + SIMPLEX_TOLERANCE:
                raise ValueError(
                    f"scores_roberta.parquet has invalid max_softmax_score for uid {uid!r}"
                )
            pred_cls = str(cls_raw)
            if pred_cls not in VALID_PRED_CLASSES:
                raise ValueError(f"scores_roberta.parquet has invalid pred_class {pred_cls!r}")

            if uid in needed_uids:
                scores[uid] = (pol, pred_cls, mss)

    missing_count = len(needed_uids - scores.keys())
    if missing_count:
        raise ValueError(f"scores_roberta.parquet missing {missing_count} pre-t0 message UIDs")
    return scores


def _summarize_polarity_block(values: Sequence[float]) -> tuple[float, float, float, float]:
    n = len(values)
    mean_val = sum(values) / n
    min_val = min(values)
    max_val = max(values)
    if n == 1:
        return mean_val, min_val, max_val, 0.0
    var = sum((val - mean_val) ** 2 for val in values) / n
    return mean_val, min_val, max_val, math.sqrt(max(0.0, var))


def _compute_g2_train_audit(
    *,
    study_cfg: StudyConfig,
    git_commit: str,
    split_eras: Sequence[str],
    y_col: Sequence[int | None],
    feature_cols: dict[str, Sequence[Any]],
    allowed_link_types: Sequence[str] = VALID_LINK_TYPES,
) -> dict[str, Any]:
    """Summarize strictly train-era label/feature diagnostics plus label-free era row counts."""
    n_total = len(split_eras)
    era_counts: Counter[str] = Counter(split_eras)
    train_indices = [idx for idx, era in enumerate(split_eras) if era == "train"]
    n_train = len(train_indices)

    train_stalled = 0
    for idx in train_indices:
        y_val = y_col[idx]
        if y_val is None:
            raise ValueError(f"Train-era label y is null at row {idx}")
        if int(y_val) == 1:
            train_stalled += 1

    train_prev = round(train_stalled / n_train, 6) if n_train else None
    p_lo, p_hi = _wilson_95_interval(train_stalled, n_train)
    n_test = era_counts.get("test", 0)

    val_cfg = study_cfg.raw.get("validation")
    power_floor = 100
    if isinstance(val_cfg, dict) and val_cfg.get("power_floor_min_test_positives") is not None:
        power_floor = int(val_cfg["power_floor_min_test_positives"])

    proj_point = round(n_test * (train_stalled / n_train), 2) if n_train else None
    proj_lo = round(n_test * p_lo, 2) if p_lo is not None else None
    power_floor_pass = bool(proj_lo is not None and proj_lo >= power_floor)

    has_any = feature_cols["has_pre_t0_comms"]
    has_jc = feature_cols["has_pre_t0_jira_comments"]
    has_em = feature_cols["has_pre_t0_emails"]
    n_any_cnt = sum(1 for idx in train_indices if bool(has_any[idx]))
    n_jc_cnt = sum(1 for idx in train_indices if bool(has_jc[idx]))
    n_em_cnt = sum(1 for idx in train_indices if bool(has_em[idx]))
    n_both_cnt = sum(1 for idx in train_indices if bool(has_jc[idx]) and bool(has_em[idx]))

    def _cov_entry(count: int) -> dict[str, Any]:
        return {
            "count": count,
            "rate": round(count / n_train, 6) if n_train else None,
        }

    tot_comms = sum(int(feature_cols["n_comms_pre_t0"][idx]) for idx in train_indices)
    tot_jc = sum(int(feature_cols["n_jira_comments_pre_t0"][idx]) for idx in train_indices)
    tot_em = sum(int(feature_cols["n_emails_pre_t0"][idx]) for idx in train_indices)

    missingness: dict[str, dict[str, Any]] = {}
    for col in ALL_FEATURE_COLUMNS:
        vals = feature_cols[col]
        miss_cnt = sum(1 for idx in train_indices if _is_missing_value(vals[idx]))
        missingness[col] = {
            "missing_count": miss_cnt,
            "missing_rate": round(miss_cnt / n_train, 6) if n_train else None,
        }

    return {
        "schema_version": 1,
        "study_id": study_cfg.study_id,
        "config_sha256": study_cfg.config_sha256,
        "sthm_version": __version__,
        "git_commit": git_commit,
        "total_cohort_rows": n_total,
        "non_label_era_row_counts": {
            era: era_counts.get(era, 0) for era in ("train", "val", "test", "embargo")
        },
        "train_row_count": n_train,
        "train_stalled_count": train_stalled,
        "train_stalled_prevalence": train_prev,
        "train_stalled_prevalence_wilson_95": {
            "lower": round(p_lo, 6) if p_lo is not None else None,
            "upper": round(p_hi, 6) if p_hi is not None else None,
        },
        "power_floor_min_test_positives": power_floor,
        "projected_test_positives_point": proj_point,
        "projected_test_positives_wilson_lo": proj_lo,
        "g2_power_floor_pass": power_floor_pass,
        "train_pre_t0_comms_coverage": {
            "any_channel": _cov_entry(n_any_cnt),
            "jira_comment": _cov_entry(n_jc_cnt),
            "email": _cov_entry(n_em_cnt),
            "both_channels": _cov_entry(n_both_cnt),
        },
        "train_pre_t0_message_totals": {
            "total": tot_comms,
            "jira_comment": tot_jc,
            "email": tot_em,
        },
        "train_feature_missingness": missingness,
        "feature_blocks": {
            "structural": list(STRUCTURAL_FEATURES),
            "comms_volume": list(COMMS_VOLUME_FEATURES),
            "vader": list(VADER_FEATURES),
            "roberta": list(ROBERTA_FEATURES),
        },
        "allowed_link_types": list(allowed_link_types),
        "std_ddof": 0,
        "test_labels_preserved_null": True,
    }


def build_features(
    study_cfg: StudyConfig,
    *,
    issues_path: Path | str,
    texts_path: Path | str,
    links_path: Path | str,
    vader_path: Path | str,
    roberta_path: Path | str,
    out_path: Path | str,
    audit_out_path: Path | str,
    manifest_path: Path | str | None = None,
    root: Path | str | None = None,
    batch_size: int = DEFAULT_FEATURE_BATCH_SIZE,
) -> dict[str, Any]:
    """Assemble leakage-safe features_t0.parquet and train-only g2_train_audit.json."""
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")

    issues_file = Path(issues_path)
    texts_file = Path(texts_path)
    links_file = Path(links_path)
    vader_file = Path(vader_path)
    roberta_file = Path(roberta_path)
    out_file = Path(out_path)
    audit_file = Path(audit_out_path)

    for label, path in (
        ("issues_t0.parquet", issues_file),
        ("texts.parquet", texts_file),
        ("links.parquet", links_file),
        ("scores_vader.parquet", vader_file),
        ("scores_roberta.parquet", roberta_file),
    ):
        if not path.is_file():
            raise FileNotFoundError(f"Required input {label} not found at {path}")

    import pyarrow as pa
    import pyarrow.parquet as pq

    issues_schema = pq.read_schema(issues_file)
    _validate_feature_policy(study_cfg, issues_schema.names)

    issues_table = pq.read_table(issues_file)
    n_rows = issues_table.num_rows

    meta_cols = {col: issues_table.column(col).to_pylist() for col in METADATA_COLUMNS}
    struct_cols = {col: issues_table.column(col).to_pylist() for col in STRUCTURAL_FEATURES}
    label_cols = {col: issues_table.column(col).to_pylist() for col in LABEL_COLUMNS}

    _validate_test_labels_null(meta_cols["split_era"], label_cols)

    key_to_idx: dict[str, int] = {}
    iid_to_idx: dict[int, int] = {}
    t0_by_idx: list[int] = [0] * n_rows
    for idx in range(n_rows):
        iid_val = int(meta_cols["iid"][idx])
        key_val = str(meta_cols["key_t0"][idx]).upper()
        t0_val = int(meta_cols["t0_ms"][idx])
        iid_to_idx[iid_val] = idx
        key_to_idx[key_val] = idx
        t0_by_idx[idx] = t0_val

    allowed_link_types = study_cfg.linking.allowed_link_types
    email_links_by_uid = _load_email_links(
        links_file,
        key_to_idx,
        allowed_link_types=allowed_link_types,
        batch_size=batch_size,
    )
    issue_msgs, needed_uids = _collect_pre_t0_messages(
        texts_file,
        key_to_idx=key_to_idx,
        iid_to_idx=iid_to_idx,
        t0_by_idx=t0_by_idx,
        email_links_by_uid=email_links_by_uid,
        batch_size=batch_size,
    )

    vader_scores = _load_filtered_vader_scores(vader_file, needed_uids, batch_size=batch_size)
    roberta_scores = _load_filtered_roberta_scores(roberta_file, needed_uids, batch_size=batch_size)

    nan_val = float("nan")
    comms_cols: dict[str, list[Any]] = {
        col: [] for col in COMMS_VOLUME_FEATURES + VADER_FEATURES + ROBERTA_FEATURES
    }

    for idx in range(n_rows):
        msgs = issue_msgs.get(idx)
        if not msgs:
            comms_cols["n_comms_pre_t0"].append(0)
            comms_cols["n_jira_comments_pre_t0"].append(0)
            comms_cols["n_emails_pre_t0"].append(0)
            comms_cols["has_pre_t0_comms"].append(False)
            comms_cols["has_pre_t0_jira_comments"].append(False)
            comms_cols["has_pre_t0_emails"].append(False)
            comms_cols["n_unique_authors_pre_t0"].append(0)
            for col in VADER_FEATURES + ROBERTA_FEATURES:
                comms_cols[col].append(nan_val)
            continue

        n_jc = sum(1 for ch, _ in msgs.values() if ch == "jira_comment")
        n_em = sum(1 for ch, _ in msgs.values() if ch == "email")
        n_tot = len(msgs)
        authors = {auth for _, auth in msgs.values() if auth}

        comms_cols["n_comms_pre_t0"].append(n_tot)
        comms_cols["n_jira_comments_pre_t0"].append(n_jc)
        comms_cols["n_emails_pre_t0"].append(n_em)
        comms_cols["has_pre_t0_comms"].append(True)
        comms_cols["has_pre_t0_jira_comments"].append(n_jc > 0)
        comms_cols["has_pre_t0_emails"].append(n_em > 0)
        comms_cols["n_unique_authors_pre_t0"].append(len(authors))

        v_pols: list[float] = []
        v_neg = 0
        v_pos = 0
        r_pols: list[float] = []
        r_neg = 0
        r_pos = 0
        r_mss: list[float] = []

        for uid in msgs:
            v_pol, v_cls = vader_scores[uid]
            v_pols.append(v_pol)
            if v_cls == "negative":
                v_neg += 1
            elif v_cls == "positive":
                v_pos += 1

            r_pol, r_cls, mss = roberta_scores[uid]
            r_pols.append(r_pol)
            r_mss.append(mss)
            if r_cls == "negative":
                r_neg += 1
            elif r_cls == "positive":
                r_pos += 1

        v_mean, v_min, v_max, v_std = _summarize_polarity_block(v_pols)
        comms_cols["vader_polarity_mean"].append(v_mean)
        comms_cols["vader_polarity_min"].append(v_min)
        comms_cols["vader_polarity_max"].append(v_max)
        comms_cols["vader_polarity_std"].append(v_std)
        comms_cols["vader_neg_share"].append(v_neg / n_tot)
        comms_cols["vader_pos_share"].append(v_pos / n_tot)

        r_mean, r_min, r_max, r_std = _summarize_polarity_block(r_pols)
        comms_cols["roberta_polarity_mean"].append(r_mean)
        comms_cols["roberta_polarity_min"].append(r_min)
        comms_cols["roberta_polarity_max"].append(r_max)
        comms_cols["roberta_polarity_std"].append(r_std)
        comms_cols["roberta_neg_share"].append(r_neg / n_tot)
        comms_cols["roberta_pos_share"].append(r_pos / n_tot)
        comms_cols["roberta_max_softmax_score_mean"].append(sum(r_mss) / n_tot)

    out_fields: list[pa.Field] = [issues_schema.field(col) for col in METADATA_COLUMNS]
    out_fields.extend(issues_schema.field(col) for col in STRUCTURAL_FEATURES)
    out_fields.extend(
        [
            pa.field("n_comms_pre_t0", pa.int32()),
            pa.field("n_jira_comments_pre_t0", pa.int32()),
            pa.field("n_emails_pre_t0", pa.int32()),
            pa.field("has_pre_t0_comms", pa.bool_()),
            pa.field("has_pre_t0_jira_comments", pa.bool_()),
            pa.field("has_pre_t0_emails", pa.bool_()),
            pa.field("n_unique_authors_pre_t0", pa.int32()),
        ]
    )
    out_fields.extend(pa.field(col, pa.float64()) for col in VADER_FEATURES + ROBERTA_FEATURES)
    out_fields.extend(issues_schema.field(col) for col in LABEL_COLUMNS)
    out_schema = pa.schema(out_fields)

    all_arrays: list[pa.Array] = []
    for col in METADATA_COLUMNS:
        all_arrays.append(pa.array(meta_cols[col], type=out_schema.field(col).type))
    for col in STRUCTURAL_FEATURES:
        all_arrays.append(pa.array(struct_cols[col], type=out_schema.field(col).type))
    for col in COMMS_VOLUME_FEATURES:
        all_arrays.append(pa.array(comms_cols[col], type=out_schema.field(col).type))
    for col in VADER_FEATURES + ROBERTA_FEATURES:
        # Preserve IEEE NaN instead of converting NaN to Arrow null.
        all_arrays.append(pa.array(comms_cols[col], type=pa.float64(), from_pandas=False))
    for col in LABEL_COLUMNS:
        all_arrays.append(pa.array(label_cols[col], type=out_schema.field(col).type))

    out_table = pa.table(all_arrays, schema=out_schema)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_file.with_name(out_file.name + ".tmp")
    pq.write_table(out_table, tmp_out)
    atomic_replace(tmp_out, out_file)

    manifest_file = Path(manifest_path) if manifest_path is not None else None
    resolved_root = (
        resolve_repo_root(manifest_file, Path(root) if root is not None else None)
        if manifest_file is not None
        else (Path(root).resolve() if root is not None else Path.cwd())
    )
    git_commit, _ = get_git_provenance(resolved_root)

    combined_feature_cols: dict[str, Sequence[Any]] = {**struct_cols, **comms_cols}
    audit_payload = _compute_g2_train_audit(
        study_cfg=study_cfg,
        git_commit=git_commit,
        split_eras=[str(e) for e in meta_cols["split_era"]],
        y_col=label_cols["y"],
        feature_cols=combined_feature_cols,
        allowed_link_types=allowed_link_types,
    )
    _write_json_atomic(audit_file, audit_payload)

    manifest_entry: dict[str, Any] | None = None
    if manifest_file is not None:
        input_hashes = [
            resolve_input_sha256(path, manifest_file, resolved_root)
            for path in (issues_file, texts_file, links_file, vader_file, roberta_file)
        ]
        manifest_entry = register_file(
            manifest_file,
            out_file,
            root=resolved_root,
            kind="processed_features_t0",
            command="sthm build features",
            rows=n_rows,
            config_sha256=study_cfg.config_sha256,
            inputs=input_hashes,
        )

    return {
        "out_path": str(out_file),
        "audit_out_path": str(audit_file),
        "rows": n_rows,
        "columns": len(out_schema),
        "manifest_entry": manifest_entry,
        "audit": audit_payload,
    }
