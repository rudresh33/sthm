"""Study freeze validation and single-use sealed test-split unlock evaluator."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from sthm import __version__
from sthm.config import StudyConfig, configure_thread_limits, load_config, validate_config
from sthm.manifest import get_git_provenance, load_manifest, register_file, sha256_file
from sthm.modeling.eval import compute_binary_metrics
from sthm.modeling.split import extract_split_policy, validate_chronological_split
from sthm.modeling.train import (
    _compare_pair_across_learners,
    _extract_modeling_settings,
    compute_config_params_sha256,
)
from sthm.scoring.common import atomic_replace, resolve_input_sha256

_STATUS_DRAFT_RE = re.compile(r"(?m)^(status:\s*)draft(\s*(?:#.*)?)$")


class StudyFreezeError(RuntimeError):
    """Raised when pre-freeze checks block setting study config status to frozen."""


class TestUnlockError(RuntimeError):
    """Raised when sealed test evaluation preconditions or single-use lock checks fail."""

    __test__ = False


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    atomic_replace(tmp_path, path)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(text, encoding="utf-8", newline="\n")
    atomic_replace(tmp_path, path)


def _resolve_study_root(config_file: Path, root: Path | None) -> Path:
    if root is not None:
        return root.resolve()
    resolved_cfg = config_file.resolve()
    if resolved_cfg.parent.parent.name == "studies":
        return resolved_cfg.parents[2]
    return resolved_cfg.parent


def _resolve_against_root(raw_path: Path | str, root: Path) -> Path:
    candidate = Path(raw_path)
    return candidate if candidate.is_absolute() else root / candidate


def freeze_study(
    config_path: Path | str,
    *,
    root: Path | str | None = None,
    prereg_path: Path | str | None = None,
    replay_audit_path: Path | str | None = None,
    g2_audit_path: Path | str | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Check G1/G2/PREREG readiness and optionally flip config.yaml status to frozen."""
    cfg_file = Path(config_path)
    if not cfg_file.is_file():
        raise FileNotFoundError(f"Study config not found: {cfg_file}")
    cfg = load_config(cfg_file)
    resolved_root = _resolve_study_root(cfg_file, Path(root) if root is not None else None)

    prereg_file = (
        _resolve_against_root(prereg_path, resolved_root)
        if prereg_path is not None
        else cfg_file.resolve().parent / "PREREG.md"
    )
    replay_file = (
        _resolve_against_root(replay_audit_path, resolved_root)
        if replay_audit_path is not None
        else resolved_root / "artifacts" / "replay_audit.json"
    )
    g2_file = (
        _resolve_against_root(g2_audit_path, resolved_root)
        if g2_audit_path is not None
        else resolved_root / "artifacts" / "g2_train_audit.json"
    )

    blockers: list[str] = []
    warnings: list[str] = []
    checks: dict[str, bool] = {}

    checks["status_is_draft"] = cfg.status == "draft"
    if not checks["status_is_draft"]:
        blockers.append(f"config status must be 'draft', got {cfg.status!r}")

    try:
        extract_split_policy(cfg)
        checks["split_embargo_valid"] = True
    except ValueError as exc:
        checks["split_embargo_valid"] = False
        blockers.append(str(exc))

    g1_ok = False
    if not replay_file.is_file():
        blockers.append(f"Missing G1 replay audit at {replay_file}")
    else:
        replay_data = json.loads(replay_file.read_text(encoding="utf-8"))
        g1_ok = replay_data.get("g1_pass") is True
        if not g1_ok:
            blockers.append("G1 check g1_pass is not True in replay_audit.json")
        if replay_data.get("config_sha256") != cfg.config_sha256:
            warnings.append("replay_audit.json config_sha256 differs from current config.yaml")
    checks["g1_pass"] = g1_ok

    g2_ok = False
    test_null_ok = False
    if not g2_file.is_file():
        blockers.append(f"Missing G2 train audit at {g2_file}")
    else:
        g2_data = json.loads(g2_file.read_text(encoding="utf-8"))
        g2_ok = g2_data.get("g2_power_floor_pass") is True
        test_null_ok = g2_data.get("test_labels_preserved_null") is True
        if not g2_ok:
            blockers.append("G2 check g2_power_floor_pass is not True in g2_train_audit.json")
        if not test_null_ok:
            blockers.append(
                "G2 check test_labels_preserved_null is not True in g2_train_audit.json"
            )
        if g2_data.get("config_sha256") != cfg.config_sha256:
            warnings.append("g2_train_audit.json config_sha256 differs from current config.yaml")
    checks["g2_power_floor_pass"] = g2_ok
    checks["test_labels_preserved_null"] = test_null_ok

    cnt_rq1 = 0
    cnt_g2 = 0
    prereg_clean = False
    if not prereg_file.is_file():
        blockers.append(f"Missing PREREG.md at {prereg_file}")
    else:
        prereg_text = prereg_file.read_text(encoding="utf-8")
        cnt_rq1 = prereg_text.count("[PENDING_RQ1]")
        cnt_g2 = prereg_text.count("[PENDING_G2]")
        prereg_clean = cnt_rq1 == 0 and cnt_g2 == 0
        if not prereg_clean:
            blockers.append(
                f"PREREG.md retains unresolved markers: "
                f"[PENDING_RQ1]={cnt_rq1}, [PENDING_G2]={cnt_g2}"
            )
    checks["prereg_no_pending_markers"] = prereg_clean
    pending_markers = {"PENDING_RQ1": cnt_rq1, "PENDING_G2": cnt_g2}

    ready = len(blockers) == 0
    if not apply:
        return {
            "ready": ready,
            "applied": False,
            "status": cfg.status,
            "config_path": str(cfg_file),
            "config_sha256": cfg.config_sha256,
            "checks": checks,
            "pending_markers": pending_markers,
            "blockers": blockers,
            "warnings": warnings,
        }

    if not ready:
        raise StudyFreezeError("Cannot freeze study: " + "; ".join(blockers))

    raw_text = cfg_file.read_text(encoding="utf-8")
    updated_text, n_subs = _STATUS_DRAFT_RE.subn(r"\1frozen\2", raw_text, count=1)
    if n_subs != 1:
        raise StudyFreezeError("Unable to locate unique top-level 'status: draft' line in config")

    parsed = yaml.safe_load(updated_text)
    frozen_cfg = validate_config(parsed, source_path=cfg_file)
    if frozen_cfg.status != "frozen":
        raise StudyFreezeError("Failed to verify frozen status after YAML update")

    _write_text_atomic(cfg_file, updated_text)
    return {
        "ready": True,
        "applied": True,
        "status": frozen_cfg.status,
        "config_path": str(cfg_file),
        "previous_config_sha256": cfg.config_sha256,
        "frozen_config_sha256": frozen_cfg.config_sha256,
        "checks": checks,
        "pending_markers": pending_markers,
        "blockers": [],
        "warnings": warnings,
    }


def _verify_prereg_tag_ancestor(root: Path, prereg_tag: str) -> None:
    try:
        tag_proc = subprocess.run(
            ["git", "rev-parse", "--verify", f"refs/tags/{prereg_tag}"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if tag_proc.returncode != 0:
            raise TestUnlockError(f"Git tag {prereg_tag!r} does not exist in {root}")
        anc_proc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", f"refs/tags/{prereg_tag}", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if anc_proc.returncode != 0:
            raise TestUnlockError(f"HEAD does not descend from tag {prereg_tag!r}")
    except (OSError, subprocess.SubprocessError) as exc:
        raise TestUnlockError(f"Failed to verify git tag {prereg_tag!r}: {exc}") from exc


def _resolve_saved_model_path(
    model_path_str: str,
    *,
    models_dir: Path,
    root: Path,
) -> Path:
    rel_candidate = Path(model_path_str)
    if not rel_candidate.is_absolute():
        rooted = root / rel_candidate
        if rooted.is_file():
            return rooted
    in_models_dir = models_dir / rel_candidate.name
    if in_models_dir.is_file():
        return in_models_dir
    if rel_candidate.is_file():
        return rel_candidate
    raise TestUnlockError(f"Missing frozen model artifact: {model_path_str}")


def _repo_rel_or_name(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def unlock_test(
    study_cfg: StudyConfig,
    *,
    features_path: Path | str,
    labels_test_path: Path | str,
    val_results_path: Path | str,
    models_dir: Path | str,
    out_path: Path | str,
    receipt_path: Path | str,
    manifest_path: Path | str,
    root: Path | str,
    prereg_tag: str | None = None,
    n_boot: int | None = None,
    allow_dirty: bool = False,
) -> dict[str, Any]:
    """Single-use sealed test evaluator guarded by frozen status, manifest SHA, and receipt."""
    configure_thread_limits(study_cfg.n_jobs)

    import joblib
    import pyarrow.parquet as pq

    resolved_root = Path(root).resolve()
    features_file = Path(features_path)
    labels_test_file = Path(labels_test_path)
    val_results_file = Path(val_results_path)
    models_base_dir = Path(models_dir)
    out_file = Path(out_path)
    receipt_file = Path(receipt_path)
    manifest_file = Path(manifest_path)

    # All guardrails below run strictly before reading labels_test.parquet contents.
    if study_cfg.status != "frozen":
        raise TestUnlockError(
            f"Refusing unlock-test: config status must be 'frozen', got {study_cfg.status!r}."
        )
    if out_file.exists():
        raise TestUnlockError(
            f"Refusing unlock-test: {out_file} already exists (single-use sealed test lock)."
        )
    if receipt_file.exists():
        raise TestUnlockError(
            f"Refusing unlock-test: lock receipt {receipt_file} already exists "
            "(single-use sealed test lock)."
        )

    has_git = (resolved_root / ".git").exists()
    if has_git:
        git_commit, git_dirty = get_git_provenance(resolved_root)
        if not allow_dirty and git_dirty:
            raise TestUnlockError(
                "Refusing unlock-test on dirty git working tree; commit or clean changes first."
            )
        if prereg_tag is not None:
            _verify_prereg_tag_ancestor(resolved_root, prereg_tag)
    else:
        git_commit, git_dirty = "uncommitted", False

    if not manifest_file.is_file():
        raise TestUnlockError(f"Manifest file not found: {manifest_file}")
    manifest = load_manifest(manifest_file)
    rel_out = _repo_rel_or_name(out_file, resolved_root)
    rel_receipt = _repo_rel_or_name(receipt_file, resolved_root)
    for entry in manifest.get("entries", []):
        if entry.get("kind") in {"test_results", "test_unlock_receipt"} or entry.get("path") in {
            rel_out,
            rel_receipt,
        }:
            raise TestUnlockError(
                "Refusing unlock-test: manifest already records a sealed test unlock entry "
                "(single-use sealed test lock)."
            )

    if not labels_test_file.is_file():
        raise TestUnlockError(f"Sealed labels file not found: {labels_test_file}")

    rel_labels = _repo_rel_or_name(labels_test_file, resolved_root)
    label_entries = [
        entry for entry in manifest.get("entries", []) if entry.get("path") == rel_labels
    ]
    if not label_entries:
        raise TestUnlockError(
            f"Sealed labels path {rel_labels!r} is not registered in {manifest_file}"
        )
    expected_labels_sha = str(label_entries[0].get("sha256", ""))
    actual_labels_sha = sha256_file(labels_test_file)
    if actual_labels_sha != expected_labels_sha:
        raise TestUnlockError(
            f"SHA-256 mismatch for {rel_labels}: expected {expected_labels_sha}, "
            f"got {actual_labels_sha}"
        )

    if not val_results_file.is_file():
        raise TestUnlockError(f"Validation results file not found: {val_results_file}")
    rel_val = _repo_rel_or_name(val_results_file, resolved_root)
    val_entries = [entry for entry in manifest.get("entries", []) if entry.get("path") == rel_val]
    if not val_entries:
        raise TestUnlockError(
            f"Validation results path {rel_val!r} is not registered in {manifest_file}"
        )
    expected_val_sha = str(val_entries[0].get("sha256", ""))
    actual_val_sha = sha256_file(val_results_file)
    if actual_val_sha != expected_val_sha:
        raise TestUnlockError(
            f"SHA-256 mismatch for {rel_val}: expected {expected_val_sha}, got {actual_val_sha}"
        )

    val_results = json.loads(val_results_file.read_text(encoding="utf-8"))
    if val_results.get("study_id") != study_cfg.study_id:
        raise TestUnlockError(
            f"val_results.json study_id ({val_results.get('study_id')!r}) "
            f"does not match config ({study_cfg.study_id!r})"
        )
    expected_params_sha = compute_config_params_sha256(study_cfg)
    if val_results.get("config_params_sha256") != expected_params_sha:
        raise TestUnlockError(
            "val_results.json config_params_sha256 does not match current study config parameters"
        )

    if not features_file.is_file():
        raise TestUnlockError(f"Features parquet not found: {features_file}")
    features_sha = resolve_input_sha256(features_file, manifest_file, resolved_root)
    if features_sha != val_results.get("features_sha256"):
        raise TestUnlockError("features_t0.parquet SHA-256 does not match val_results.json")

    baseline_model_files: dict[str, Path] = {}
    for b_key, b_entry in val_results.get("baselines", {}).items():
        b_path = _resolve_saved_model_path(
            str(b_entry["model_path"]),
            models_dir=models_base_dir,
            root=resolved_root,
        )
        if sha256_file(b_path) != str(b_entry["model_sha256"]):
            raise TestUnlockError(f"Frozen baseline SHA-256 mismatch for {b_key}")
        baseline_model_files[b_key] = b_path

    ablation_model_files: dict[str, Path] = {}
    for m_key, m_entry in val_results.get("models", {}).items():
        m_path = _resolve_saved_model_path(
            str(m_entry["model_path"]),
            models_dir=models_base_dir,
            root=resolved_root,
        )
        if sha256_file(m_path) != str(m_entry["model_sha256"]):
            raise TestUnlockError(f"Frozen model SHA-256 mismatch for {m_key}")
        ablation_model_files[m_key] = m_path

    features_df = pq.read_table(features_file).to_pandas()
    split = validate_chronological_split(
        study_cfg,
        features_df,
        require_train=True,
        require_val=True,
        require_test=True,
    )
    test_df = features_df.iloc[split.test_idx].reset_index(drop=True)

    # All lock and integrity checks succeeded; perform single-use read of sealed test labels.
    labels_df = pq.read_table(labels_test_file).to_pandas()
    for req_col in ("iid", "t0_ms", "y"):
        if req_col not in labels_df.columns:
            raise TestUnlockError(f"labels_test.parquet missing required column {req_col!r}")
        if labels_df[req_col].isna().any():
            raise TestUnlockError(f"labels_test.parquet contains nulls in {req_col!r}")

    if len(labels_df) != len(test_df):
        raise TestUnlockError(
            f"labels_test.parquet row count ({len(labels_df)}) != "
            f"features test era count ({len(test_df)})"
        )

    label_lookup: dict[int, tuple[int, int]] = {}
    for iid_val, t0_val, y_val in zip(
        labels_df["iid"].to_numpy(dtype=np.int64),
        labels_df["t0_ms"].to_numpy(dtype=np.int64),
        labels_df["y"].to_numpy(dtype=np.int64),
        strict=True,
    ):
        iid_int = int(iid_val)
        if iid_int in label_lookup:
            raise TestUnlockError(f"labels_test.parquet contains duplicate iid {iid_int}")
        if int(y_val) not in (0, 1):
            raise TestUnlockError(f"labels_test.parquet contains non-binary label {y_val}")
        label_lookup[iid_int] = (int(t0_val), int(y_val))

    test_iids = test_df["iid"].to_numpy(dtype=np.int64)
    test_t0s = test_df["t0_ms"].to_numpy(dtype=np.int64)
    if set(label_lookup) != set(test_iids.tolist()):
        raise TestUnlockError("labels_test.parquet iid set does not match features test era")

    aligned_y: list[int] = []
    for iid_val, feat_t0 in zip(test_iids, test_t0s, strict=True):
        lbl_t0, lbl_y = label_lookup[int(iid_val)]
        if lbl_t0 != int(feat_t0):
            raise TestUnlockError(f"t0_ms mismatch between features and labels_test for {iid_val}")
        aligned_y.append(lbl_y)
    y_test = np.asarray(aligned_y, dtype=np.int64)

    settings = _extract_modeling_settings(study_cfg, n_boot_override=n_boot)

    baseline_test_entries: dict[str, Any] = {}
    for b_key, b_entry in val_results.get("baselines", {}).items():
        feat_cols = list(b_entry["feature_columns"])
        frozen_thresh = float(b_entry["val_metrics"]["threshold"])
        model = joblib.load(baseline_model_files[b_key])
        p_test = model.predict_proba(test_df.loc[:, feat_cols])[:, 1]
        baseline_test_entries[b_key] = {
            "feature_columns": feat_cols,
            "frozen_val_threshold": frozen_thresh,
            "test_metrics": compute_binary_metrics(y_test, p_test, threshold=frozen_thresh),
        }

    test_preds_by_key: dict[str, np.ndarray] = {}
    model_test_entries: dict[str, Any] = {}
    for m_key, m_entry in val_results.get("models", {}).items():
        feat_cols = list(m_entry["feature_columns"])
        frozen_thresh = float(m_entry["val_metrics"]["threshold"])
        model = joblib.load(ablation_model_files[m_key])
        p_test = model.predict_proba(test_df.loc[:, feat_cols])[:, 1]
        test_preds_by_key[m_key] = p_test
        model_test_entries[m_key] = {
            "model_name": m_entry["model_name"],
            "learner": m_entry["learner"],
            "feature_columns": feat_cols,
            "best_params": m_entry["best_params"],
            "frozen_val_threshold": frozen_thresh,
            "test_metrics": compute_binary_metrics(y_test, p_test, threshold=frozen_thresh),
        }

    comparisons: dict[str, Any] = {}
    for cand_model, ref_model in (
        ("model_C", "model_B"),
        ("model_D", "model_B"),
        ("model_A_vader", "model_B"),
        ("model_A_roberta", "model_B"),
    ):
        comp = _compare_pair_across_learners(
            y_val=y_test,
            preds_by_key=test_preds_by_key,
            cand_model=cand_model,
            ref_model=ref_model,
            learners=settings["learners"],
            n_boot=settings["n_boot"],
            seed=study_cfg.seed,
            alpha=settings["alpha"],
            sesoi=settings["sesoi"],
            stratified=settings["stratified"],
        )
        if comp is not None:
            comparisons[f"{cand_model}_vs_{ref_model}"] = comp

    n_test = int(len(y_test))
    n_test_pos = int(np.count_nonzero(y_test == 1))
    val_results_sha = sha256_file(val_results_file)
    unlocked_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    test_results: dict[str, Any] = {
        "schema_version": 1,
        "study_id": study_cfg.study_id,
        "config_sha256": study_cfg.config_sha256,
        "sthm_version": __version__,
        "git_commit": git_commit,
        "prereg_tag": prereg_tag,
        "unlocked_utc": unlocked_utc,
        "seed": study_cfg.seed,
        "features_sha256": features_sha,
        "labels_test_sha256": actual_labels_sha,
        "val_results_sha256": val_results_sha,
        "test_class_balance": {
            "n_test": n_test,
            "n_positive": n_test_pos,
            "n_negative": n_test - n_test_pos,
            "prevalence": float(n_test_pos / n_test),
        },
        "baselines": baseline_test_entries,
        "models": model_test_entries,
        "comparisons": comparisons,
    }
    _write_json_atomic(out_file, test_results)
    test_results_sha = sha256_file(out_file)

    receipt_payload: dict[str, Any] = {
        "schema_version": 1,
        "unlocked_utc": unlocked_utc,
        "study_id": study_cfg.study_id,
        "prereg_tag": prereg_tag,
        "git_commit": git_commit,
        "git_dirty": git_dirty,
        "config_sha256": study_cfg.config_sha256,
        "labels_test_sha256": actual_labels_sha,
        "features_sha256": features_sha,
        "val_results_sha256": val_results_sha,
        "test_results_sha256": test_results_sha,
        "n_test_rows": n_test,
        "n_test_positives": n_test_pos,
    }
    _write_json_atomic(receipt_file, receipt_payload)

    register_file(
        manifest_file,
        out_file,
        root=resolved_root,
        kind="test_results",
        command="sthm study unlock-test",
        rows=n_test,
        config_sha256=study_cfg.config_sha256,
        inputs=[features_sha, actual_labels_sha, val_results_sha],
    )
    register_file(
        manifest_file,
        receipt_file,
        root=resolved_root,
        kind="test_unlock_receipt",
        command="sthm study unlock-test",
        rows=1,
        config_sha256=study_cfg.config_sha256,
        inputs=[test_results_sha, actual_labels_sha],
    )

    return test_results
