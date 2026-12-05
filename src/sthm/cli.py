"""Command-line interface for sthm with lazy imports for fast startup."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

from sthm import __version__


def _cmd_demo(_args: argparse.Namespace) -> int:
    from sthm.demo import run_demo

    return run_demo()


def _cmd_verify(args: argparse.Namespace) -> int:
    from sthm.manifest import verify_manifest

    root = Path(args.root).resolve()
    manifest_path = Path(args.manifest)
    if not manifest_path.is_absolute():
        manifest_path = root / manifest_path

    results = verify_manifest(manifest_path, root=root)
    if not results:
        print(f"Manifest OK (0 entries) at {manifest_path}")
        return 0

    mismatches = 0
    for item in results:
        print(f"{item.status:8s} {item.path}")
        if item.status == "MISMATCH":
            mismatches += 1
    print(f"Verified {len(results)} entries ({mismatches} mismatches).")
    return 1 if mismatches else 0


def _cmd_nlp_score(args: argparse.Namespace) -> int:
    if (
        importlib.util.find_spec("torch") is None
        or importlib.util.find_spec("transformers") is None
    ):
        print(
            "Install sthm[nlp] (Colab) to run transformer scoring.",
            file=sys.stderr,
        )
        return 2
    print("sthm nlp score is scheduled for a later phase.", file=sys.stderr)
    return 2


def _cmd_fetch_jira(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.sources.jira import JiraAdapter

    root = Path(args.root).resolve()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = root / config_path
    cfg = load_config(config_path)

    selected_projects: tuple[str, ...] | None = None
    if args.projects is not None:
        requested = [item.strip() for item in str(args.projects).split(",") if item.strip()]
        if not requested:
            print("Error: --projects must specify at least one project key.", file=sys.stderr)
            return 2
        unknown = [p for p in requested if p not in cfg.jira.projects]
        if unknown:
            print(
                f"Error: unknown --projects {unknown}; allowed: {list(cfg.jira.projects)}.",
                file=sys.stderr,
            )
            return 2
        selected_projects = tuple(dict.fromkeys(requested))

    if args.max_pages is not None and args.max_pages < 1:
        print("Error: --max-pages must be >= 1.", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = root / out_dir

    manifest_path = Path(args.manifest)
    if not manifest_path.is_absolute():
        manifest_path = root / manifest_path

    adapter = JiraAdapter(
        cfg.jira,
        snapshot_utc=cfg.snapshot_utc,
        config_sha256=cfg.config_sha256,
        manifest_path=manifest_path,
        repo_root=root,
        projects=selected_projects,
        max_pages=args.max_pages,
    )
    meta = adapter.fetch(out_dir, resume=not args.no_resume)
    print(
        "STHM fetch jira OK | "
        f"records={meta.record_count} | "
        f"files={len(meta.file_paths)} | "
        f"snapshot_utc={meta.snapshot_utc}"
    )
    return 0


def _cmd_fetch_mail(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.sources.ponymail import PonyMailAdapter, check_never_fetch

    root = Path(args.root).resolve()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = root / config_path
    cfg = load_config(config_path)
    if cfg.mail is None:
        print("Error: sources.mail is not configured in study config.", file=sys.stderr)
        return 2

    selected_lists: tuple[str, ...] | None = None
    if args.lists is not None:
        requested = [item.strip() for item in str(args.lists).split(",") if item.strip()]
        if not requested:
            print("Error: --lists must specify at least one mailing list.", file=sys.stderr)
            return 2
        by_full = {addr.casefold(): addr for addr in cfg.mail.lists}
        by_local = {addr.split("@", 1)[0].casefold(): addr for addr in cfg.mail.lists}
        resolved: list[str] = []
        for item in requested:
            matched_pat = check_never_fetch(item, cfg.mail.never_fetch_patterns)
            if matched_pat is not None:
                print(
                    f"Error: list matches never_fetch_patterns ({matched_pat}).",
                    file=sys.stderr,
                )
                return 2
            match = by_full.get(item.casefold()) or by_local.get(item.casefold())
            if match is None:
                print(
                    f"Error: unknown --lists entry; allowed: {list(cfg.mail.lists)}.",
                    file=sys.stderr,
                )
                return 2
            resolved.append(match)
        selected_lists = tuple(dict.fromkeys(resolved))

    if args.max_months is not None and args.max_months < 1:
        print("Error: --max-months must be >= 1.", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = root / out_dir

    manifest_path = Path(args.manifest)
    if not manifest_path.is_absolute():
        manifest_path = root / manifest_path

    adapter = PonyMailAdapter(
        cfg.mail,
        snapshot_utc=cfg.snapshot_utc,
        config_sha256=cfg.config_sha256,
        manifest_path=manifest_path,
        repo_root=root,
        lists=selected_lists,
        max_months=args.max_months,
    )
    meta = adapter.fetch(out_dir, resume=not args.no_resume)
    print(
        "STHM fetch mail OK | "
        f"records={meta.record_count} | "
        f"files={len(meta.file_paths)} | "
        f"snapshot_utc={meta.snapshot_utc}"
    )
    return 0


def _cmd_build_texts(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.text.build import run_build_texts

    if args.batch_size < 1:
        print("Error: --batch-size must be >= 1.", file=sys.stderr)
        return 2

    root = Path(args.root).resolve()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = root / config_path
    cfg = load_config(config_path)

    mail_dir = Path(args.mail_dir)
    if not mail_dir.is_absolute():
        mail_dir = root / mail_dir

    jira_dir = Path(args.jira_dir)
    if not jira_dir.is_absolute():
        jira_dir = root / jira_dir

    manifest_path = Path(args.manifest)
    if not manifest_path.is_absolute():
        manifest_path = root / manifest_path

    salt_path: Path | None = None
    if args.salt_path is not None:
        salt_path = Path(args.salt_path)
        if not salt_path.is_absolute():
            salt_path = root / salt_path

    summary = run_build_texts(
        cfg,
        raw_mail_dir=mail_dir,
        raw_jira_dir=jira_dir,
        root=root,
        manifest_path=manifest_path,
        salt_path=salt_path,
        batch_size=args.batch_size,
    )
    print(
        "STHM build texts OK | "
        f"emails={summary['emails_kept']}/{summary['emails_raw']} | "
        f"jira_comments={summary['jira_comments_kept']}/{summary['jira_comments_raw']} | "
        f"texts={summary['texts_total']} | "
        f"links={summary['links_total']} | "
        f"new_exclusions={summary['new_exclusions']}"
    )
    return 0


def _cmd_build_cohort(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.landmark.cohort import run_build_cohort

    root = Path(args.root).resolve()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = root / config_path
    cfg = load_config(config_path)

    raw_dir = Path(args.raw_dir)
    if not raw_dir.is_absolute():
        raw_dir = root / raw_dir

    manifest_path = Path(args.manifest)
    if not manifest_path.is_absolute():
        manifest_path = root / manifest_path

    audit = run_build_cohort(
        cfg,
        raw_dir=raw_dir,
        root=root,
        manifest_path=manifest_path,
        force_overwrite_test_labels=args.force_overwrite_test_labels,
    )
    eras = audit["era_row_counts"]
    train_prev = audit["train_only_stalled_prevalence"]
    prev_str = f"{train_prev:.4f}" if isinstance(train_prev, float) else "n/a"
    print(
        "STHM build cohort OK | "
        f"raw={audit['total_raw_issues']} | "
        f"cohort={audit['admitted_cohort_total']} "
        f"(train={eras['train']}, val={eras['val']}, "
        f"test={eras['test']}, embargo={eras['embargo']}) | "
        f"c06_rate={audit['c06_rate']:.4f} | "
        f"train_stalled_prev={prev_str}"
    )
    return 0


def _resolve_path(raw_path: str, root: Path) -> Path:
    candidate = Path(raw_path)
    return candidate if candidate.is_absolute() else root / candidate


def _cmd_score_vader(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.scoring.vader import score_texts_vader

    if args.batch_size < 1:
        print("Error: --batch-size must be >= 1.", file=sys.stderr)
        return 2
    if args.max_chars < 1:
        print("Error: --max-chars must be >= 1.", file=sys.stderr)
        return 2

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    texts_path = _resolve_path(args.texts, root)
    out_path = _resolve_path(args.out, root)
    manifest_path = _resolve_path(args.manifest, root)

    if not texts_path.is_file():
        print(f"Error: texts parquet not found at {texts_path}", file=sys.stderr)
        return 2

    summary = score_texts_vader(
        texts_path,
        out_path,
        batch_size=args.batch_size,
        max_chars=args.max_chars,
        manifest_path=manifest_path,
        root=root,
        config_sha256=cfg.config_sha256,
    )
    counts = summary["class_counts"]
    mean_val = summary["mean_polarity"]
    mean_str = f"{mean_val:.4f}" if isinstance(mean_val, float) else "n/a"
    print(
        "STHM score vader OK | "
        f"rows={summary['rows']} | "
        f"neg={counts['negative']} neu={counts['neutral']} pos={counts['positive']} | "
        f"mean_polarity={mean_str} | "
        f"elapsed={summary['elapsed_s']:.2f}s"
    )
    return 0


def _cmd_score_transformer(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.scoring.transformer import MissingNlpDependenciesError, score_texts_transformer

    if args.batch_size < 1:
        print("Error: --batch-size must be >= 1.", file=sys.stderr)
        return 2
    if args.max_length < 1:
        print("Error: --max-length must be >= 1.", file=sys.stderr)
        return 2
    if args.max_chars < 1:
        print("Error: --max-chars must be >= 1.", file=sys.stderr)
        return 2

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    texts_path = _resolve_path(args.texts, root)
    out_path = _resolve_path(args.out, root)
    manifest_path = _resolve_path(args.manifest, root)

    try:
        summary = score_texts_transformer(
            texts_path,
            out_path,
            model_id=args.model_id,
            revision=args.revision,
            batch_size=args.batch_size,
            max_length=args.max_length,
            max_chars=args.max_chars,
            device=args.device,
            use_fp16_on_cuda=not args.no_fp16,
            manifest_path=manifest_path,
            root=root,
            config_sha256=cfg.config_sha256,
        )
    except MissingNlpDependenciesError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    counts = summary["class_counts"]
    mean_val = summary["mean_polarity"]
    mean_str = f"{mean_val:.4f}" if isinstance(mean_val, float) else "n/a"
    simplex_err = summary["max_simplex_error"]
    simplex_str = f"{simplex_err:.2e}" if isinstance(simplex_err, float) else "n/a"
    print(
        "STHM score transformer OK | "
        f"rows={summary['rows']} | "
        f"neg={counts['negative']} neu={counts['neutral']} pos={counts['positive']} | "
        f"mean_polarity={mean_str} | "
        f"max_simplex_err={simplex_str} | "
        f"elapsed={summary['elapsed_s']:.2f}s"
    )
    return 0


def _cmd_score_verify(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.scoring.common import (
        ScoreVerificationError,
        register_scores_in_manifest,
        verify_scores_parquet,
    )

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    scores_path = _resolve_path(args.scores, root)
    texts_path = _resolve_path(args.texts, root)
    manifest_path = _resolve_path(args.manifest, root)

    try:
        summary = verify_scores_parquet(scores_path, texts_path, expected_kind=args.kind)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except ScoreVerificationError as exc:
        print(f"Score verification failed: {exc}", file=sys.stderr)
        return 1

    register_scores_in_manifest(
        manifest_path,
        scores_path,
        texts_path=texts_path,
        root=root,
        kind=args.kind,
        command="sthm score verify",
        rows=int(summary["rows"]),
        config_sha256=cfg.config_sha256,
    )
    counts = summary["class_counts"]
    simplex_err = summary["max_simplex_error"]
    simplex_part = f" | max_simplex_err={simplex_err:.2e}" if isinstance(simplex_err, float) else ""
    print(
        f"STHM score verify OK ({args.kind}) | "
        f"rows={summary['rows']} | "
        f"neg={counts['negative']} neu={counts['neutral']} pos={counts['positive']}"
        f"{simplex_part}"
    )
    return 0


def _cmd_build_features(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.features.build import build_features

    if args.batch_size < 1:
        print("Error: --batch-size must be >= 1.", file=sys.stderr)
        return 2

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    summary = build_features(
        cfg,
        issues_path=_resolve_path(args.issues, root),
        texts_path=_resolve_path(args.texts, root),
        links_path=_resolve_path(args.links, root),
        vader_path=_resolve_path(args.vader, root),
        roberta_path=_resolve_path(args.roberta, root),
        out_path=_resolve_path(args.out, root),
        audit_out_path=_resolve_path(args.audit_out, root),
        manifest_path=_resolve_path(args.manifest, root),
        root=root,
        batch_size=args.batch_size,
    )
    audit = summary["audit"]
    eras = audit["non_label_era_row_counts"]
    train_prev = audit["train_stalled_prevalence"]
    prev_str = f"{train_prev:.4f}" if isinstance(train_prev, float) else "n/a"
    print(
        "STHM build features OK | "
        f"rows={summary['rows']} | "
        f"cols={summary['columns']} | "
        f"train={eras['train']} val={eras['val']} test={eras['test']} embargo={eras['embargo']} | "
        f"train_stalled_prev={prev_str}"
    )
    return 0


def _cmd_annotate_sample(args: argparse.Namespace) -> int:
    from sthm.annotate.sample import sample_annotation_sheets
    from sthm.config import load_config

    if args.batch_size < 1:
        print("Error: --batch-size must be >= 1.", file=sys.stderr)
        return 2
    if args.max_chars < 1:
        print("Error: --max-chars must be >= 1.", file=sys.stderr)
        return 2

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    summary = sample_annotation_sheets(
        cfg,
        issues_path=_resolve_path(args.issues, root),
        texts_path=_resolve_path(args.texts, root),
        links_path=_resolve_path(args.links, root),
        vader_path=_resolve_path(args.vader, root),
        roberta_path=_resolve_path(args.roberta, root),
        out_dir=_resolve_path(args.out_dir, root),
        n_total=args.n_total,
        n_double=args.n_double,
        n_calibration=args.n_calibration,
        seed=args.seed,
        max_chars=args.max_chars,
        render_html=not args.no_ui,
        batch_size=args.batch_size,
        root=root,
    )
    print(
        "STHM annotate sample OK | "
        f"frame={summary['eligible_frame_size']} | "
        f"main={summary['n_total']} | "
        f"double={summary['n_double']} | "
        f"calibration={summary['n_calibration']} | "
        f"seed={summary['seed']}"
    )
    return 0


def _cmd_annotate_irr(args: argparse.Namespace) -> int:
    from sthm.annotate.irr import evaluate_irr
    from sthm.config import load_config
    from sthm.manifest import get_git_provenance

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    git_commit, _ = get_git_provenance(root)
    report = evaluate_irr(
        annotator_a_path=_resolve_path(args.annotator_a, root),
        annotator_b_path=_resolve_path(args.annotator_b, root),
        out_path=_resolve_path(args.out, root),
        gold_path=_resolve_path(args.gold, root) if args.gold is not None else None,
        key_path=_resolve_path(args.key, root) if args.key is not None else None,
        vader_path=_resolve_path(args.vader, root) if args.vader is not None else None,
        roberta_path=_resolve_path(args.roberta, root) if args.roberta is not None else None,
        config_sha256=cfg.config_sha256,
        git_commit=git_commit,
    )
    irr = report["human_irr"]

    def _fmt(val: float | None) -> str:
        return f"{val:.4f}" if isinstance(val, float) else "n/a"

    parts = [
        "STHM annotate irr OK",
        f"n_double={report['n_double']}",
        f"agree={_fmt(irr['exact_agreement'])}",
        f"kappa={_fmt(irr['cohen_kappa'])}",
        f"alpha_nom={_fmt(irr['krippendorff_alpha_nominal'])}",
        f"alpha_ord={_fmt(irr['krippendorff_alpha_ordinal'])}",
    ]
    if report["vader_vs_human"] is not None:
        parts.append(f"vader_f1={report['vader_vs_human']['unweighted']['macro_f1']:.4f}")
    if report["roberta_vs_human"] is not None:
        parts.append(f"roberta_f1={report['roberta_vs_human']['unweighted']['macro_f1']:.4f}")
    print(" | ".join(parts))
    return 0


def _cmd_annotate_links_sample(args: argparse.Namespace) -> int:
    from sthm.annotate.links import sample_link_audit
    from sthm.config import load_config

    if args.batch_size < 1:
        print("Error: --batch-size must be >= 1.", file=sys.stderr)
        return 2
    if args.max_chars < 1:
        print("Error: --max-chars must be >= 1.", file=sys.stderr)
        return 2

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    summary = sample_link_audit(
        cfg,
        issues_path=_resolve_path(args.issues, root),
        texts_path=_resolve_path(args.texts, root),
        links_path=_resolve_path(args.links, root),
        out_dir=_resolve_path(args.out_dir, root),
        n_total=args.n_total,
        n_double=args.n_double,
        link_type=args.link_type,
        exclude_key_path=(
            _resolve_path(args.exclude_key, root) if args.exclude_key is not None else None
        ),
        seed=args.seed,
        max_chars=args.max_chars,
        mail_dir=_resolve_path(args.mail_dir, root),
        jira_dir=_resolve_path(args.jira_dir, root),
        require_ticket_metadata=not args.allow_missing_ticket_metadata,
        render_html=not args.no_ui,
        batch_size=args.batch_size,
        root=root,
    )
    strata = summary["sample_stratum_counts"]
    strata_str = ",".join(f"{k}={v}" for k, v in sorted(strata.items()))
    print(
        "STHM annotate links sample OK | "
        f"frame={summary['eligible_frame_size']} | "
        f"n_total={summary['n_total']} | "
        f"strata={strata_str} | "
        f"seed={summary['seed']}"
    )
    return 0


def _cmd_annotate_ui(args: argparse.Namespace) -> int:
    from sthm.annotate.ui import (
        render_demo_annotator_html,
        render_link_annotator_html,
        render_sentiment_annotator_html,
    )

    root = Path(args.root).resolve()
    out_path = _resolve_path(args.out, root)
    try:
        if args.demo:
            res = render_demo_annotator_html(args.mode, out_path=out_path, title=args.title)
        else:
            if args.sheet is None:
                print(
                    "Error: --sheet is required unless --demo is specified.",
                    file=sys.stderr,
                )
                return 2
            sheet_path = _resolve_path(args.sheet, root)
            sheet_name = sheet_path.stem
            if args.mode == "sentiment":
                res = render_sentiment_annotator_html(
                    sheet_path,
                    out_path=out_path,
                    sheet_name=sheet_name,
                    title=args.title,
                )
            else:
                res = render_link_annotator_html(
                    sheet_path,
                    out_path=out_path,
                    sheet_name=sheet_name,
                    title=args.title,
                )
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print(
        "STHM annotate ui OK | "
        f"out={res['out_path']} | "
        f"mode={res['mode']} | "
        f"n_items={res['n_items']} | "
        f"hash={res['dataset_hash']}"
    )
    return 0


def _cmd_annotate_links_eval(args: argparse.Namespace) -> int:
    from sthm.annotate.links import evaluate_link_audit
    from sthm.config import load_config
    from sthm.manifest import get_git_provenance

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    git_commit, _ = get_git_provenance(root)
    report = evaluate_link_audit(
        sheet_path=_resolve_path(args.sheet, root),
        key_path=_resolve_path(args.key, root),
        out_path=_resolve_path(args.out, root),
        config_sha256=cfg.config_sha256,
        git_commit=git_commit,
    )
    unw = report["unweighted"]["precision"]
    stw = report["stratum_weighted"]["precision"]
    print(
        "STHM annotate links eval OK | "
        f"n={report['n_evaluated']} | "
        f"unweighted={unw:.4f} | "
        f"stratum_weighted={stw:.4f} | "
        f"c3_triggered={report['c3_restrict_to_subject_key_triggered']}"
    )
    return 0


def _cmd_study_train_val(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.modeling.train import run_train_val

    if args.n_boot is not None and args.n_boot < 1:
        print("Error: --n-boot must be >= 1.", file=sys.stderr)
        return 2

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    res = run_train_val(
        cfg,
        features_path=_resolve_path(args.features, root),
        models_dir=_resolve_path(args.models_dir, root),
        out_path=_resolve_path(args.out, root),
        manifest_path=_resolve_path(args.manifest, root),
        root=root,
        n_boot=args.n_boot,
    )
    train_n = res["train_class_balance"]["n_train"]
    val_n = res["validation_class_balance"]["n_val"]
    parts = [
        "STHM study train-val OK",
        f"train={train_n}",
        f"val={val_n}",
        f"models={len(res['models'])}",
    ]
    for m_key in ("model_B__logreg", "model_C__logreg", "model_D__logreg"):
        if m_key in res["models"]:
            ap = res["models"][m_key]["val_metrics"]["average_precision"]
            if isinstance(ap, float):
                parts.append(f"{m_key}_ap={ap:.4f}")
    print(" | ".join(parts))
    return 0


def _cmd_study_freeze(args: argparse.Namespace) -> int:
    from sthm.modeling.study import StudyFreezeError, freeze_study

    root = Path(args.root).resolve()
    cfg_path = _resolve_path(args.config, root)
    try:
        res = freeze_study(
            cfg_path,
            root=root,
            prereg_path=args.prereg,
            replay_audit_path=args.replay_audit,
            g2_audit_path=args.g2_audit,
            apply=bool(args.apply),
        )
    except StudyFreezeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if res["applied"]:
        print(
            "STHM study freeze OK | "
            f"status={res['status']} | "
            f"config_sha256={res['frozen_config_sha256']}"
        )
        return 0

    checks = res["checks"]
    check_summary = ", ".join(f"{k}={v}" for k, v in sorted(checks.items()))
    print(
        f"STHM study freeze CHECK | ready={res['ready']} | status={res['status']} | {check_summary}"
    )
    for warn in res.get("warnings", []):
        print(f"Warning: {warn}")
    for blocker in res.get("blockers", []):
        print(f"Blocker: {blocker}", file=sys.stderr)
    return 0 if res["ready"] else 1


def _cmd_study_unlock_test(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.modeling.study import TestUnlockError, unlock_test

    if args.n_boot is not None and args.n_boot < 1:
        print("Error: --n-boot must be >= 1.", file=sys.stderr)
        return 2

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    try:
        res = unlock_test(
            cfg,
            features_path=_resolve_path(args.features, root),
            labels_test_path=_resolve_path(args.labels_test, root),
            val_results_path=_resolve_path(args.val_results, root),
            models_dir=_resolve_path(args.models_dir, root),
            out_path=_resolve_path(args.out, root),
            receipt_path=_resolve_path(args.receipt, root),
            manifest_path=_resolve_path(args.manifest, root),
            root=root,
            prereg_tag=args.prereg_tag,
            n_boot=args.n_boot,
        )
    except TestUnlockError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    n_test = res["test_class_balance"]["n_test"]
    parts = [
        "STHM study unlock-test OK",
        f"test={n_test}",
        f"models={len(res['models'])}",
    ]
    for m_key in ("model_B__logreg", "model_C__logreg", "model_D__logreg"):
        if m_key in res["models"]:
            ap = res["models"][m_key]["test_metrics"]["average_precision"]
            if isinstance(ap, float):
                parts.append(f"{m_key}_ap={ap:.4f}")
    print(" | ".join(parts))
    return 0


def _cmd_study_report(args: argparse.Namespace) -> int:
    from sthm.config import load_config
    from sthm.reporting.report import generate_study_report

    root = Path(args.root).resolve()
    cfg = load_config(_resolve_path(args.config, root))
    res = generate_study_report(
        cfg,
        out_dir=_resolve_path(args.out_dir, root),
        replay_audit_path=_resolve_path(args.replay_audit, root),
        ledger_summary_path=_resolve_path(args.ledger_summary, root),
        g2_audit_path=_resolve_path(args.g2_audit, root),
        irr_report_path=_resolve_path(args.irr_report, root),
        val_results_path=_resolve_path(args.val_results, root),
        test_results_path=_resolve_path(args.test_results, root),
        test_receipt_path=_resolve_path(args.test_receipt, root),
        manifest_path=_resolve_path(args.manifest, root),
        root=root,
        register_manifest=bool(args.register_manifest),
    )
    print(
        "STHM study report OK | "
        f"mode={res['mode']} | "
        f"tables={len(res['table_paths'])} | "
        f"figures={len(res['figure_paths'])} | "
        f"out={res['report_path']}"
    )
    return 0


def _cmd_stub(args: argparse.Namespace) -> int:
    verb = getattr(args, "verb", "command")
    subverb = getattr(args, "subverb", None)
    label = f"{verb} {subverb}" if subverb else verb
    print(f"sthm {label} is not implemented in Phase 0.", file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI parser for sthm."""
    parser = argparse.ArgumentParser(
        prog="sthm",
        description="Socio-Technical Health Monitor (leakage-free temporal prediction toolkit).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="verb", required=True)

    # 1. demo
    demo_p = subparsers.add_parser("demo", help="Run offline synthetic pipeline demo")
    demo_p.set_defaults(func=_cmd_demo)

    # 2. verify
    verify_p = subparsers.add_parser("verify", help="Verify SHA-256 hashes in data/manifest.json")
    verify_p.add_argument("--manifest", default="data/manifest.json", help="Path to manifest JSON")
    verify_p.add_argument("--root", default=".", help="Repository root for relative paths")
    verify_p.set_defaults(func=_cmd_verify)

    # 3. fetch
    fetch_p = subparsers.add_parser("fetch", help="Fetch raw Apache JIRA or Pony Mail data")
    fetch_sub = fetch_p.add_subparsers(dest="subverb", required=True)

    fetch_jira = fetch_sub.add_parser("jira", help="Fetch raw jira records")
    fetch_jira.add_argument("--config", required=True, help="Study config YAML path")
    fetch_jira.add_argument(
        "--projects",
        default=None,
        help="Optional comma-separated subset of projects from config",
    )
    fetch_jira.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Optional page cap per project for smoke tests",
    )
    fetch_jira.add_argument(
        "--out-dir",
        default="data/raw/jira",
        help="Output directory for raw JIRA snapshot",
    )
    fetch_jira.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    fetch_jira.add_argument("--root", default=".", help="Repository root for relative paths")
    fetch_jira.add_argument(
        "--no-resume",
        action="store_true",
        help="Ignore existing cursor state and start fetch from offset 0",
    )
    fetch_jira.set_defaults(func=_cmd_fetch_jira)

    fetch_mail = fetch_sub.add_parser("mail", help="Fetch raw mail records")
    fetch_mail.add_argument("--config", required=True, help="Study config YAML path")
    fetch_mail.add_argument(
        "--lists",
        default=None,
        help="Optional comma-separated subset of mailing lists from config",
    )
    fetch_mail.add_argument(
        "--max-months",
        type=int,
        default=None,
        help="Optional active-month cap per list for smoke tests",
    )
    fetch_mail.add_argument(
        "--out-dir",
        default="data/raw/mail",
        help="Output directory for raw Pony Mail mbox files",
    )
    fetch_mail.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    fetch_mail.add_argument("--root", default=".", help="Repository root for relative paths")
    fetch_mail.add_argument(
        "--no-resume",
        action="store_true",
        help="Ignore existing cursor state and re-fetch configured months",
    )
    fetch_mail.set_defaults(func=_cmd_fetch_mail)

    # 4. build
    build_p = subparsers.add_parser("build", help="Build derived tables from raw snapshots")
    build_sub = build_p.add_subparsers(dest="subverb", required=True)
    build_texts = build_sub.add_parser("texts", help="Build texts dataset")
    build_texts.add_argument("--config", required=True, help="Study config YAML path")
    build_texts.add_argument(
        "--mail-dir",
        default="data/raw/mail",
        help="Input directory for raw Pony Mail mbox files",
    )
    build_texts.add_argument(
        "--jira-dir",
        default="data/raw/jira",
        help="Input directory for raw JIRA snapshot",
    )
    build_texts.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    build_texts.add_argument(
        "--salt-path",
        default=None,
        help="Optional path to local HMAC salt file",
    )
    build_texts.add_argument(
        "--batch-size",
        type=int,
        default=5000,
        help="Parquet writer batch size (default 5000)",
    )
    build_texts.add_argument("--root", default=".", help="Repository root for relative paths")
    build_texts.set_defaults(func=_cmd_build_texts)

    build_cohort = build_sub.add_parser("cohort", help="Build cohort dataset")
    build_cohort.add_argument("--config", required=True, help="Study config YAML path")
    build_cohort.add_argument(
        "--raw-dir",
        default="data/raw/jira",
        help="Input directory for raw JIRA snapshot",
    )
    build_cohort.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    build_cohort.add_argument("--root", default=".", help="Repository root for relative paths")
    build_cohort.add_argument(
        "--force-overwrite-test-labels",
        action="store_true",
        help="Allow overwriting an already-registered data/processed/labels_test.parquet",
    )
    build_cohort.set_defaults(func=_cmd_build_cohort)

    build_features = build_sub.add_parser("features", help="Build leakage-safe feature table")
    build_features.add_argument("--config", required=True, help="Study config YAML path")
    build_features.add_argument(
        "--issues",
        default="data/interim/issues_t0.parquet",
        help="Input cohort issues_t0.parquet path",
    )
    build_features.add_argument(
        "--texts",
        default="data/interim/texts.parquet",
        help="Input unified texts.parquet path",
    )
    build_features.add_argument(
        "--links",
        default="data/interim/links.parquet",
        help="Input email-to-ticket links.parquet path",
    )
    build_features.add_argument(
        "--vader",
        default="data/interim/scores_vader.parquet",
        help="Input scores_vader.parquet path",
    )
    build_features.add_argument(
        "--roberta",
        default="data/interim/scores_roberta.parquet",
        help="Input scores_roberta.parquet path",
    )
    build_features.add_argument(
        "--out",
        default="data/processed/features_t0.parquet",
        help="Output features_t0.parquet path",
    )
    build_features.add_argument(
        "--audit-out",
        default="artifacts/g2_train_audit.json",
        help="Output train-only G2 audit JSON path",
    )
    build_features.add_argument(
        "--batch-size",
        type=int,
        default=10_000,
        help="Streaming parquet batch size (default 10000)",
    )
    build_features.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    build_features.add_argument("--root", default=".", help="Repository root for relative paths")
    build_features.set_defaults(func=_cmd_build_features)

    # 5. nlp
    nlp_p = subparsers.add_parser("nlp", help="Export, score, or ingest transformer NLP outputs")
    nlp_sub = nlp_p.add_subparsers(dest="subverb", required=True)
    nlp_export = nlp_sub.add_parser("export", help="Export deduplicated texts for Colab scoring")
    nlp_export.set_defaults(func=_cmd_stub)
    nlp_score = nlp_sub.add_parser("score", help="Score exported texts (requires sthm[nlp])")
    nlp_score.add_argument("--input", help="Input parquet file")
    nlp_score.add_argument("--print-provenance", help="Print provenance JSON")
    nlp_score.set_defaults(func=_cmd_nlp_score)
    nlp_ingest = nlp_sub.add_parser("ingest", help="Ingest scored parquet after hash check")
    nlp_ingest.set_defaults(func=_cmd_stub)

    # 6. annotate
    ann_p = subparsers.add_parser("annotate", help="Human annotation sampling and IRR tooling")
    ann_sub = ann_p.add_subparsers(dest="subverb", required=True)

    ann_sample = ann_sub.add_parser(
        "sample",
        help="Draw stratified blinded human annotation worksheets",
    )
    ann_sample.add_argument("--config", required=True, help="Study config YAML path")
    ann_sample.add_argument(
        "--issues",
        default="data/interim/issues_t0.parquet",
        help="Input cohort issues_t0.parquet path",
    )
    ann_sample.add_argument(
        "--texts",
        default="data/interim/texts.parquet",
        help="Input unified texts.parquet path",
    )
    ann_sample.add_argument(
        "--links",
        default="data/interim/links.parquet",
        help="Input email-to-ticket links.parquet path",
    )
    ann_sample.add_argument(
        "--vader",
        default="data/interim/scores_vader.parquet",
        help="Input scores_vader.parquet path",
    )
    ann_sample.add_argument(
        "--roberta",
        default="data/interim/scores_roberta.parquet",
        help="Input scores_roberta.parquet path",
    )
    ann_sample.add_argument(
        "--out-dir",
        default="data/annotation",
        help="Output directory for blinded worksheets and sample key",
    )
    ann_sample.add_argument("--n-total", type=int, default=None, help="Total main sample size")
    ann_sample.add_argument("--n-double", type=int, default=None, help="Double-annotated count")
    ann_sample.add_argument(
        "--n-calibration",
        type=int,
        default=None,
        help="Disjoint calibration sample size",
    )
    ann_sample.add_argument("--seed", type=int, default=None, help="Deterministic RNG seed")
    ann_sample.add_argument(
        "--max-chars",
        type=int,
        default=2000,
        help="Word-boundary truncation limit matching scored text (default 2000)",
    )
    ann_sample.add_argument(
        "--batch-size",
        type=int,
        default=10_000,
        help="Streaming parquet batch size (default 10000)",
    )
    ann_sample.add_argument(
        "--no-ui",
        action="store_true",
        help="Skip generating companion offline HTML annotator apps",
    )
    ann_sample.add_argument("--root", default=".", help="Repository root for relative paths")
    ann_sample.set_defaults(func=_cmd_annotate_sample)

    ann_irr = ann_sub.add_parser(
        "irr",
        help="Compute human IRR (Krippendorff alpha, Cohen kappa) and model macro-F1",
    )
    ann_irr.add_argument("--config", required=True, help="Study config YAML path")
    ann_irr.add_argument(
        "--annotator-a",
        required=True,
        help="Annotator A CSV or JSONL worksheet path",
    )
    ann_irr.add_argument(
        "--annotator-b",
        required=True,
        help="Annotator B CSV or JSONL worksheet path",
    )
    ann_irr.add_argument(
        "--gold",
        default=None,
        help="Optional adjudicated gold CSV or JSONL path",
    )
    ann_irr.add_argument(
        "--key",
        default=None,
        help="Optional sample_key.jsonl path with scorer predictions and strata",
    )
    ann_irr.add_argument(
        "--vader",
        default=None,
        help="Optional scores_vader.parquet path",
    )
    ann_irr.add_argument(
        "--roberta",
        default=None,
        help="Optional scores_roberta.parquet path",
    )
    ann_irr.add_argument(
        "--out",
        default="artifacts/irr_report.json",
        help="Output IRR JSON report path",
    )
    ann_irr.add_argument("--root", default=".", help="Repository root for relative paths")
    ann_irr.set_defaults(func=_cmd_annotate_irr)

    for target in ("import", "kappa"):
        p = ann_sub.add_parser(target, help=f"Annotation {target} command")
        p.set_defaults(func=_cmd_stub)

    ann_links = ann_sub.add_parser(
        "links",
        help="Sample or evaluate email-to-ticket link precision audit (Contingency C3)",
    )
    ann_links_sub = ann_links.add_subparsers(dest="links_subverb", required=True)

    links_sample = ann_links_sub.add_parser(
        "sample",
        help="Draw stratified blinded link-audit worksheet and separate sample key",
    )
    links_sample.add_argument("--config", required=True, help="Study config YAML path")
    links_sample.add_argument(
        "--issues",
        default="data/interim/issues_t0.parquet",
        help="Input cohort issues_t0.parquet path",
    )
    links_sample.add_argument(
        "--texts",
        default="data/interim/texts.parquet",
        help="Input unified texts.parquet path",
    )
    links_sample.add_argument(
        "--links",
        default="data/interim/links.parquet",
        help="Input email-to-ticket links.parquet path",
    )
    links_sample.add_argument(
        "--out-dir",
        default="data/annotation",
        help="Output directory for blinded link worksheet and link_sample_key.jsonl",
    )
    links_sample.add_argument("--n-total", type=int, default=None, help="Total links to sample")
    links_sample.add_argument(
        "--n-double",
        type=int,
        default=0,
        help="Double-annotated link count (default 0; when > 0, (n_total - n_double) must be even)",
    )
    links_sample.add_argument(
        "--link-type",
        choices=["all", "subject_key", "body_key"],
        default="all",
        help="Filter link_type stratum (use subject_key for Contingency C3 re-audit)",
    )
    links_sample.add_argument(
        "--exclude-key",
        default=None,
        help="Optional prior link_sample_key.jsonl path to exclude already-audited links",
    )
    links_sample.add_argument("--seed", type=int, default=None, help="Deterministic RNG seed")
    links_sample.add_argument(
        "--max-chars",
        type=int,
        default=2000,
        help="Word-boundary truncation limit matching scored text (default 2000)",
    )
    links_sample.add_argument(
        "--batch-size",
        type=int,
        default=10_000,
        help="Streaming parquet batch size (default 10000)",
    )
    links_sample.add_argument(
        "--mail-dir",
        default="data/raw/mail",
        help="Raw .mbox directory for email Subject lookup (optional; defaults to blank if absent)",
    )
    links_sample.add_argument(
        "--jira-dir",
        default="data/raw/jira",
        help="Raw JIRA JSON/JSONL directory for ticket title and description lookup",
    )
    links_sample.add_argument(
        "--allow-missing-ticket-metadata",
        action="store_true",
        help="Allow blank ticket metadata when a ticket key is missing from --jira-dir",
    )
    links_sample.add_argument(
        "--no-ui",
        action="store_true",
        help="Skip generating companion offline HTML annotator app",
    )
    links_sample.add_argument("--root", default=".", help="Repository root for relative paths")
    links_sample.set_defaults(func=_cmd_annotate_links_sample)

    links_eval = ann_links_sub.add_parser(
        "eval",
        help="Evaluate completed link-audit worksheet and check Contingency C3",
    )
    links_eval.add_argument("--config", required=True, help="Study config YAML path")
    links_eval.add_argument(
        "--sheet",
        required=True,
        help="Completed link_audit_sheet.csv or .jsonl path",
    )
    links_eval.add_argument(
        "--key",
        required=True,
        help="Matching link_sample_key.jsonl path",
    )
    links_eval.add_argument(
        "--out",
        default="artifacts/link_audit_report.json",
        help="Output link audit JSON report path",
    )
    links_eval.add_argument("--root", default=".", help="Repository root for relative paths")
    links_eval.set_defaults(func=_cmd_annotate_links_eval)

    ann_ui = ann_sub.add_parser(
        "ui",
        help="Render a standalone offline HTML annotator app from a worksheet or demo",
    )
    ann_ui.add_argument(
        "--sheet",
        default=None,
        help="Blinded CSV worksheet path (required unless --demo is set)",
    )
    ann_ui.add_argument(
        "--mode",
        required=True,
        choices=["sentiment", "links"],
        help="Annotation workflow mode",
    )
    ann_ui.add_argument("--out", required=True, help="Output HTML file path")
    ann_ui.add_argument("--title", default=None, help="Optional HTML document title")
    ann_ui.add_argument(
        "--demo",
        action="store_true",
        help="Render synthetic demo worksheet instead of reading --sheet",
    )
    ann_ui.add_argument("--root", default=".", help="Repository root for relative paths")
    ann_ui.set_defaults(func=_cmd_annotate_ui)

    # 7. study
    study_p = subparsers.add_parser("study", help="Run models, unlock test split, or build report")
    study_sub = study_p.add_subparsers(dest="subverb", required=True)
    study_run = study_sub.add_parser("run", help="Run study models on a split")
    study_run.add_argument("--split", required=True, choices=["val", "test"])
    study_run.add_argument("--config", required=True)
    study_run.set_defaults(func=_cmd_stub)

    study_train_val = study_sub.add_parser(
        "train-val",
        help="Train calibrated Model A/B/C/D on train and evaluate on validation",
    )
    study_train_val.add_argument("--config", required=True, help="Study config YAML path")
    study_train_val.add_argument(
        "--features",
        default="data/processed/features_t0.parquet",
        help="Input features_t0.parquet path",
    )
    study_train_val.add_argument(
        "--models-dir",
        default="artifacts/models",
        help="Output directory for persisted fitted joblib models",
    )
    study_train_val.add_argument(
        "--out",
        default="artifacts/val_results.json",
        help="Output validation results JSON path",
    )
    study_train_val.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    study_train_val.add_argument(
        "--n-boot",
        type=int,
        default=None,
        help="Optional override for paired bootstrap iterations (default from config)",
    )
    study_train_val.add_argument("--root", default=".", help="Repository root for relative paths")
    study_train_val.set_defaults(func=_cmd_study_train_val)

    study_freeze = study_sub.add_parser(
        "freeze",
        help="Check G1/G2/PREREG readiness and optionally freeze study config",
    )
    study_freeze.add_argument("--config", required=True, help="Study config YAML path")
    study_freeze.add_argument(
        "--prereg",
        default=None,
        help="Optional PREREG.md path (default: sibling of config.yaml)",
    )
    study_freeze.add_argument(
        "--replay-audit",
        default="artifacts/replay_audit.json",
        help="Path to G1 replay_audit.json",
    )
    study_freeze.add_argument(
        "--g2-audit",
        default="artifacts/g2_train_audit.json",
        help="Path to G2 g2_train_audit.json",
    )
    freeze_mode = study_freeze.add_mutually_exclusive_group()
    freeze_mode.add_argument(
        "--check-only",
        action="store_true",
        help="Check freeze readiness without modifying config.yaml (default)",
    )
    freeze_mode.add_argument(
        "--apply",
        action="store_true",
        help="Flip config.yaml status from draft to frozen if all checks pass",
    )
    study_freeze.add_argument("--root", default=".", help="Repository root for relative paths")
    study_freeze.set_defaults(func=_cmd_study_freeze)

    study_unlock = study_sub.add_parser("unlock-test", help="One-shot sealed test split evaluator")
    study_unlock.add_argument("--config", required=True, help="Study config YAML path")
    study_unlock.add_argument(
        "--prereg-tag",
        default=None,
        help="Optional git prereg tag required to be an ancestor of HEAD",
    )
    study_unlock.add_argument(
        "--features",
        default="data/processed/features_t0.parquet",
        help="Input features_t0.parquet path",
    )
    study_unlock.add_argument(
        "--labels-test",
        default="data/processed/labels_test.parquet",
        help="Sealed labels_test.parquet path",
    )
    study_unlock.add_argument(
        "--val-results",
        default="artifacts/val_results.json",
        help="Frozen validation results JSON path",
    )
    study_unlock.add_argument(
        "--models-dir",
        default="artifacts/models",
        help="Directory holding frozen joblib models",
    )
    study_unlock.add_argument(
        "--out",
        default="artifacts/test_results.json",
        help="Output sealed test results JSON path",
    )
    study_unlock.add_argument(
        "--receipt",
        default="artifacts/test_unlock_receipt.json",
        help="Output permanent single-use lock receipt JSON path",
    )
    study_unlock.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    study_unlock.add_argument(
        "--n-boot",
        type=int,
        default=None,
        help="Optional override for paired bootstrap iterations (default from config)",
    )
    study_unlock.add_argument("--root", default=".", help="Repository root for relative paths")
    study_unlock.set_defaults(func=_cmd_study_unlock_test)

    study_report = study_sub.add_parser(
        "report",
        help="Generate Markdown report, IEEE LaTeX tables, and SVG figures",
    )
    study_report.add_argument("--config", required=True, help="Study config YAML path")
    study_report.add_argument(
        "--out-dir",
        default="artifacts/report",
        help="Output directory for study_report.md, tables/*.tex, and figures/*.svg",
    )
    study_report.add_argument(
        "--replay-audit",
        default="artifacts/replay_audit.json",
        help="Path to G1 replay_audit.json",
    )
    study_report.add_argument(
        "--ledger-summary",
        default="artifacts/ledger_summary.json",
        help="Path to ledger_summary.json",
    )
    study_report.add_argument(
        "--g2-audit",
        default="artifacts/g2_train_audit.json",
        help="Path to G2 g2_train_audit.json",
    )
    study_report.add_argument(
        "--irr-report",
        default="artifacts/irr_report.json",
        help="Optional path to irr_report.json",
    )
    study_report.add_argument(
        "--val-results",
        default="artifacts/val_results.json",
        help="Optional path to val_results.json",
    )
    study_report.add_argument(
        "--test-results",
        default="artifacts/test_results.json",
        help="Optional path to test_results.json",
    )
    study_report.add_argument(
        "--test-receipt",
        default="artifacts/test_unlock_receipt.json",
        help="Optional path to test_unlock_receipt.json",
    )
    study_report.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    study_report.add_argument(
        "--register-manifest",
        action="store_true",
        help="Register generated report, table, and figure artifacts in data/manifest.json",
    )
    study_report.add_argument("--root", default=".", help="Repository root for relative paths")
    study_report.set_defaults(func=_cmd_study_report)

    # 8. score
    score_p = subparsers.add_parser(
        "score",
        help="Score texts with VADER or optional transformer and verify scores",
    )
    score_sub = score_p.add_subparsers(dest="subverb", required=True)

    score_vader = score_sub.add_parser("vader", help="Score texts.parquet locally with VADER")
    score_vader.add_argument("--config", required=True, help="Study config YAML path")
    score_vader.add_argument(
        "--texts",
        default="data/interim/texts.parquet",
        help="Input texts.parquet path",
    )
    score_vader.add_argument(
        "--out",
        default="data/interim/scores_vader.parquet",
        help="Output scores_vader.parquet path",
    )
    score_vader.add_argument(
        "--batch-size",
        type=int,
        default=5000,
        help="Streaming batch size (default 5000)",
    )
    score_vader.add_argument(
        "--max-chars",
        type=int,
        default=2000,
        help="Maximum characters per scored text (default 2000)",
    )
    score_vader.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    score_vader.add_argument("--root", default=".", help="Repository root for relative paths")
    score_vader.set_defaults(func=_cmd_score_vader)

    score_transformer = score_sub.add_parser(
        "transformer",
        help="Score texts.parquet with optional [nlp] transformer",
    )
    score_transformer.add_argument("--config", required=True, help="Study config YAML path")
    score_transformer.add_argument(
        "--texts",
        default="data/interim/texts.parquet",
        help="Input texts.parquet path",
    )
    score_transformer.add_argument(
        "--out",
        default="data/interim/scores_roberta.parquet",
        help="Output scores_roberta.parquet path",
    )
    score_transformer.add_argument(
        "--model-id",
        default="cardiffnlp/twitter-roberta-base-sentiment-latest",
        help="HuggingFace sentiment model identifier",
    )
    score_transformer.add_argument(
        "--revision",
        default=None,
        help="Optional HuggingFace commit revision",
    )
    score_transformer.add_argument(
        "--batch-size",
        type=int,
        default=64,
        help="Inference batch size (default 64)",
    )
    score_transformer.add_argument(
        "--max-length",
        type=int,
        default=512,
        help="Tokenizer max_length (default 512)",
    )
    score_transformer.add_argument(
        "--max-chars",
        type=int,
        default=2000,
        help="Maximum characters per scored text (default 2000)",
    )
    score_transformer.add_argument(
        "--device",
        default=None,
        help="Optional PyTorch device override (e.g. cuda or cpu)",
    )
    score_transformer.add_argument(
        "--no-fp16",
        action="store_true",
        help="Disable automatic fp16 autocast on CUDA",
    )
    score_transformer.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    score_transformer.add_argument("--root", default=".", help="Repository root for relative paths")
    score_transformer.set_defaults(func=_cmd_score_transformer)

    score_verify = score_sub.add_parser(
        "verify",
        help="Verify scores parquet invariants and register in manifest",
    )
    score_verify.add_argument("--config", required=True, help="Study config YAML path")
    score_verify.add_argument("--scores", required=True, help="Path to scores parquet file")
    score_verify.add_argument(
        "--kind",
        required=True,
        choices=["vader", "roberta"],
        help="Expected score schema kind",
    )
    score_verify.add_argument(
        "--texts",
        default="data/interim/texts.parquet",
        help="Input texts.parquet path",
    )
    score_verify.add_argument(
        "--manifest",
        default="data/manifest.json",
        help="Path to manifest JSON",
    )
    score_verify.add_argument("--root", default=".", help="Repository root for relative paths")
    score_verify.set_defaults(func=_cmd_score_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point for the `sthm` CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
