"""Offline tests for VADER, mocked transformer scoring, verification, and notebook hygiene."""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sthm.cli import main
from sthm.manifest import load_manifest, register_file, save_manifest, verify_manifest
from sthm.scoring.common import (
    ROBERTA_REQUIRED_COLUMNS,
    VADER_REQUIRED_COLUMNS,
    ScoreVerificationError,
    truncate_scored_text,
    verify_scores_parquet,
)
from sthm.scoring.transformer import (
    MissingNlpDependenciesError,
    logits_to_score_columns,
    score_texts_transformer,
)


def _write_test_config(tmp_path: Path) -> Path:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "\n".join(
            [
                "schema_version: 1",
                "status: draft",
                "study_id: scoring-test",
                'snapshot_utc: "2026-12-03T00:00:00Z"',
                "seed: 20261202",
                "n_jobs: 2",
                "sources:",
                "  jira:",
                '    base_url: "https://issues.example.org/jira"',
                "    projects: [HADOOP]",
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
    return cfg_path


def _write_synthetic_texts(tmp_path: Path, rows: list[tuple[str, str]]) -> Path:
    texts_path = tmp_path / "data" / "interim" / "texts.parquet"
    texts_path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.table(
        {
            "uid": [uid for uid, _ in rows],
            "channel": ["email"] * len(rows),
            "source_id": [f"src-{uid}" for uid, _ in rows],
            "created_ms": [1704067200000 + i for i in range(len(rows))],
            "author_hash": [f"author-{i}" for i in range(len(rows))],
            "issue_key": ["HADOOP-1"] * len(rows),
            "cleaned_text": [text for _, text in rows],
            "n_chars": [len(text) for _, text in rows],
            "list_name": ["common-dev_example.org"] * len(rows),
        }
    )
    pq.write_table(table, texts_path)
    return texts_path


def _write_valid_roberta_table(texts_rows: list[tuple[str, str]], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = len(texts_rows)
    table = pa.table(
        {
            "uid": [uid for uid, _ in texts_rows],
            "model_id": ["cardiffnlp/twitter-roberta-base-sentiment-latest"] * n,
            "p_neg": [0.1] * n,
            "p_neu": [0.2] * n,
            "p_pos": [0.7] * n,
            "polarity": [0.6] * n,
            "pred_class": ["positive"] * n,
            "max_softmax_score": [0.7] * n,
            "n_chars_scored": [len(truncate_scored_text(t, 2000)) for _, t in texts_rows],
        }
    )
    pq.write_table(table, out_path)


def test_nlp_optional_dependencies_not_installed_locally() -> None:
    assert importlib.util.find_spec("torch") is None
    assert importlib.util.find_spec("transformers") is None

    importlib.import_module("sthm.scoring")
    importlib.import_module("sthm.scoring.transformer")
    assert "torch" not in sys.modules
    assert "transformers" not in sys.modules


def test_truncate_scored_text_edge_cases() -> None:
    assert truncate_scored_text("") == ""
    assert truncate_scored_text("hello world", max_chars=0) == ""
    with pytest.raises(ValueError, match="max_chars"):
        truncate_scored_text("hello", max_chars=-1)

    assert truncate_scored_text("hello world", max_chars=20) == "hello world"
    assert truncate_scored_text("hello world", max_chars=11) == "hello world"
    assert truncate_scored_text("hello world", max_chars=5) == "hello"
    assert truncate_scored_text("hello world", max_chars=8) == "hello"
    assert truncate_scored_text("hello   world", max_chars=7) == "hello"
    assert truncate_scored_text("alpha\tbeta\ngamma", max_chars=10) == "alpha\tbeta"
    assert truncate_scored_text("abcdefghij", max_chars=4) == "abcd"
    assert truncate_scored_text("   abcdefghij", max_chars=5) == "   ab"

    sample = "one two three four five six"
    once = truncate_scored_text(sample, max_chars=14)
    assert once == "one two three"
    assert truncate_scored_text(once, max_chars=14) == once


def test_vader_scoring_end_to_end_and_manifest_registration(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_test_config(tmp_path)
    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})

    neutral_prefix = ("updated build step " * 110).strip()
    assert len(neutral_prefix) > 2000
    long_text_with_late_negative = neutral_prefix + " horrible awful terrible disaster crash!"

    rows = [
        ("u0", "Awesome release! Everything works fast and cleanly."),
        ("u1", "Terrible broken failure, awful crash and completely useless!"),
        ("u2", "Updated configuration parameter for unit test run."),
        ("u3", ""),
        ("u4", long_text_with_late_negative),
    ]
    texts_path = _write_synthetic_texts(tmp_path, rows)
    texts_entry = register_file(
        manifest_path,
        texts_path,
        root=tmp_path,
        kind="interim_texts",
        command="pytest",
        rows=len(rows),
    )

    rc = main(
        [
            "score",
            "vader",
            "--config",
            str(cfg_path),
            "--batch-size",
            "2",
            "--root",
            str(tmp_path),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "STHM score vader OK" in captured.out
    assert "rows=5" in captured.out
    # Raw text must never be printed to stdout or stderr
    for forbidden_snippet in ("Awesome release", "Terrible broken", "horrible awful"):
        assert forbidden_snippet not in captured.out
        assert forbidden_snippet not in captured.err

    scores_path = tmp_path / "data" / "interim" / "scores_vader.parquet"
    assert scores_path.is_file()
    assert not list(scores_path.parent.glob("*.tmp"))

    table = pq.read_table(scores_path)
    assert tuple(table.column_names) == VADER_REQUIRED_COLUMNS
    assert table.column("uid").to_pylist() == ["u0", "u1", "u2", "u3", "u4"]
    assert set(table.column("model_id").to_pylist()) == {"vaderSentiment==3.3.2"}

    classes = table.column("pred_class").to_pylist()
    assert classes == ["positive", "negative", "neutral", "neutral", "neutral"]
    n_chars = table.column("n_chars_scored").to_pylist()
    assert n_chars[3] == 0
    assert 0 < n_chars[4] <= 2000

    manifest = load_manifest(manifest_path)
    by_path = {entry["path"]: entry for entry in manifest["entries"]}
    score_entry = by_path["data/interim/scores_vader.parquet"]
    assert score_entry["kind"] == "scores_vader"
    assert score_entry["rows"] == 5
    assert score_entry["inputs"] == [texts_entry["sha256"]]
    assert all(res.status == "OK" for res in verify_manifest(manifest_path, root=tmp_path))


def test_transformer_mocked_logit_pipeline_and_schema(tmp_path: Path) -> None:
    cols = logits_to_score_columns(
        [
            [4.0, 1.0, 0.0],
            [0.0, 5.0, 0.0],
            [-1.0, 0.0, 3.0],
            [1000.0, 999.0, 998.0],
        ]
    )
    assert cols["pred_class"] == ["negative", "neutral", "positive", "negative"]
    for idx in range(4):
        total = cols["p_neg"][idx] + cols["p_neu"][idx] + cols["p_pos"][idx]
        assert abs(total - 1.0) < 1e-12
        assert cols["polarity"][idx] == pytest.approx(cols["p_pos"][idx] - cols["p_neg"][idx])
        assert cols["max_softmax_score"][idx] == pytest.approx(
            max(cols["p_neg"][idx], cols["p_neu"][idx], cols["p_pos"][idx])
        )

    reordered = logits_to_score_columns(
        [[5.0, 0.0, 1.0]],
        id2label={0: "positive", 1: "negative", 2: "neutral"},
    )
    assert reordered["pred_class"] == ["positive"]
    assert reordered["p_pos"][0] > reordered["p_neu"][0] > reordered["p_neg"][0]

    long_tail = ("hello word " * 250).strip()
    rows = [
        ("u0", "Good patch"),
        ("u1", "Needs work"),
        ("u2", "Neutral note"),
        ("u3", long_tail),
    ]
    texts_path = _write_synthetic_texts(tmp_path, rows)
    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})

    seen_batches: list[list[str]] = []

    def fake_predict(batch_texts: Sequence[str]) -> list[list[float]]:
        batch_list = list(batch_texts)
        seen_batches.append(batch_list)
        out: list[list[float]] = []
        for item in batch_list:
            if "Good" in item:
                out.append([0.1, 0.3, 3.2])
            elif "Needs" in item:
                out.append([2.8, 0.4, 0.1])
            else:
                out.append([0.2, 2.5, 0.2])
        return out

    out_path = tmp_path / "data" / "interim" / "scores_roberta.parquet"
    summary = score_texts_transformer(
        texts_path,
        out_path,
        revision="rev123",
        batch_size=2,
        max_chars=2000,
        manifest_path=manifest_path,
        root=tmp_path,
        config_sha256="cfg999",
        predict_logits_fn=fake_predict,
    )

    assert len(seen_batches) == 2
    assert [len(b) for b in seen_batches] == [2, 2]
    assert len(seen_batches[1][1]) <= 2000
    assert summary["rows"] == 4
    assert summary["model_id"] == "cardiffnlp/twitter-roberta-base-sentiment-latest@rev123"
    assert summary["max_simplex_error"] < 1e-10

    table = pq.read_table(out_path)
    assert tuple(table.column_names) == ROBERTA_REQUIRED_COLUMNS
    assert table.column("uid").to_pylist() == ["u0", "u1", "u2", "u3"]
    assert table.column("pred_class").to_pylist() == ["positive", "negative", "neutral", "neutral"]
    assert table.column("n_chars_scored").to_pylist()[3] <= 2000

    verified = verify_scores_parquet(out_path, texts_path, expected_kind="roberta")
    assert verified["class_counts"] == {"negative": 1, "neutral": 2, "positive": 1}
    manifest = load_manifest(manifest_path)
    assert manifest["entries"][0]["kind"] == "scores_roberta"
    assert all(res.status == "OK" for res in verify_manifest(manifest_path, root=tmp_path))


def test_transformer_missing_nlp_dependencies_graceful_cli_exit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_test_config(tmp_path)
    texts_path = _write_synthetic_texts(tmp_path, [("u0", "Synthetic text.")])

    with pytest.raises(MissingNlpDependenciesError, match="score_transformer_colab.ipynb"):
        score_texts_transformer(texts_path, tmp_path / "scores_roberta.parquet")

    rc = main(
        [
            "score",
            "transformer",
            "--config",
            str(cfg_path),
            "--root",
            str(tmp_path),
        ]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "uv sync --extra nlp" in err
    assert "notebooks/score_transformer_colab.ipynb" in err


def test_score_verify_cli_and_invariants(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_test_config(tmp_path)
    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})

    rows = [("u0", "Alpha text"), ("u1", "Beta text"), ("u2", "Gamma text")]
    texts_path = _write_synthetic_texts(tmp_path, rows)
    valid_path = tmp_path / "data" / "interim" / "scores_roberta.parquet"
    _write_valid_roberta_table(rows, valid_path)

    rc_ok = main(
        [
            "score",
            "verify",
            "--config",
            str(cfg_path),
            "--scores",
            str(valid_path),
            "--kind",
            "roberta",
            "--root",
            str(tmp_path),
        ]
    )
    assert rc_ok == 0
    assert "STHM score verify OK (roberta)" in capsys.readouterr().out
    assert load_manifest(manifest_path)["entries"][0]["kind"] == "scores_roberta"

    base_dict: dict[str, list[Any]] = pq.read_table(valid_path).to_pydict()

    def _check_invalid(mutated: dict[str, list[Any]], name: str, expected_msg: str) -> None:
        bad_path = tmp_path / f"bad_{name}.parquet"
        pq.write_table(pa.table(mutated), bad_path)
        with pytest.raises(ScoreVerificationError, match=expected_msg):
            verify_scores_parquet(bad_path, texts_path, expected_kind="roberta")
        rc_bad = main(
            [
                "score",
                "verify",
                "--config",
                str(cfg_path),
                "--scores",
                str(bad_path),
                "--kind",
                "roberta",
                "--root",
                str(tmp_path),
            ]
        )
        assert rc_bad == 1

    # 1. Missing UID
    missing_uid = {k: v[:-1] for k, v in base_dict.items()}
    _check_invalid(missing_uid, "missing_uid", "missing=1")

    # 2. Extra UID
    extra_uid = {k: list(v) + [v[-1]] for k, v in base_dict.items()}
    extra_uid["uid"][-1] = "u_extra"
    _check_invalid(extra_uid, "extra_uid", "extra=1")

    # 3. Duplicate UID
    dup_uid = {k: list(v) for k, v in base_dict.items()}
    dup_uid["uid"][1] = "u0"
    _check_invalid(dup_uid, "dup_uid", "duplicate UIDs")

    # 4. Missing required column
    missing_col = {k: list(v) for k, v in base_dict.items() if k != "max_softmax_score"}
    _check_invalid(missing_col, "missing_col", "missing required columns")

    # 5. NaN in score
    nan_score = {k: list(v) for k, v in base_dict.items()}
    nan_score["polarity"][0] = float("nan")
    _check_invalid(nan_score, "nan_score", "NaN or infinite")

    # 6. Null in class
    null_class = {k: list(v) for k, v in base_dict.items()}
    null_class["pred_class"][1] = None
    _check_invalid(null_class, "null_class", "null values")

    # 7. Invalid pred_class
    bad_class = {k: list(v) for k, v in base_dict.items()}
    bad_class["pred_class"][0] = "very_positive"
    _check_invalid(bad_class, "bad_class", "Invalid pred_class")

    # 8. Broken probability simplex
    bad_simplex = {k: list(v) for k, v in base_dict.items()}
    bad_simplex["p_neg"][0] = 0.5
    bad_simplex["p_neu"][0] = 0.5
    bad_simplex["p_pos"][0] = 0.5
    _check_invalid(bad_simplex, "bad_simplex", "simplex check failed")

    # 9. Out-of-bounds max_softmax_score
    bad_mss = {k: list(v) for k, v in base_dict.items()}
    bad_mss["max_softmax_score"][2] = 1.05
    _check_invalid(bad_mss, "bad_mss", "max_softmax_score")


def test_colab_notebook_hygiene_and_truncation_parity(repo_root: Path) -> None:
    nb_path = repo_root / "notebooks" / "score_transformer_colab.ipynb"
    assert nb_path.is_file()
    raw_text = nb_path.read_text(encoding="utf-8")
    assert "\u2014" not in raw_text
    assert "\u2013" not in raw_text
    assert "calibrated confidence" not in raw_text.lower()

    notebook = json.loads(raw_text)
    assert notebook["nbformat"] == 4
    cells = notebook["cells"]
    assert len(cells) >= 5

    full_source = []
    truncate_ast: ast.FunctionDef | None = None
    for cell in cells:
        assert not cell.get("outputs")
        if cell.get("cell_type") == "code":
            assert cell.get("execution_count") is None
            src = "".join(cell.get("source", []))
            full_source.append(src)
            tree = ast.parse(src)
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name == "truncate_scored_text":
                    truncate_ast = node

    joined_src = "\n".join(full_source)
    assert "cardiffnlp/twitter-roberta-base-sentiment-latest" in joined_src
    assert "drive.mount" in joined_src
    assert "torch.float16" in joined_src
    assert truncate_ast is not None

    # Execute the notebook's truncate_scored_text implementation and compare with common.py
    module_ast = ast.Module(body=[truncate_ast], type_ignores=[])
    ast.fix_missing_locations(module_ast)
    ns: dict[str, Any] = {}
    exec(compile(module_ast, str(nb_path), "exec"), ns)
    nb_truncate = ns["truncate_scored_text"]

    test_cases = [
        ("", 2000),
        ("short text", 2000),
        ("hello world", 5),
        ("hello world", 8),
        ("hello   world", 7),
        ("alpha\tbeta\ngamma", 10),
        ("abcdefghij", 4),
        ("   abcdefghij", 5),
        (("word " * 500).strip(), 2000),
    ]
    for sample, limit in test_cases:
        assert nb_truncate(sample, limit) == truncate_scored_text(sample, limit)
