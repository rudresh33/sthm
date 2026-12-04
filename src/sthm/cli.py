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

    for target in ("import", "kappa", "links"):
        p = ann_sub.add_parser(target, help=f"Annotation {target} command")
        p.set_defaults(func=_cmd_stub)

    # 7. study
    study_p = subparsers.add_parser("study", help="Run models, unlock test split, or build report")
    study_sub = study_p.add_subparsers(dest="subverb", required=True)
    study_run = study_sub.add_parser("run", help="Run study models on a split")
    study_run.add_argument("--split", required=True, choices=["val", "test"])
    study_run.add_argument("--config", required=True)
    study_run.set_defaults(func=_cmd_stub)

    study_unlock = study_sub.add_parser("unlock-test", help="One-shot test split unlock")
    study_unlock.add_argument("--prereg-tag", required=True)
    study_unlock.add_argument("--config", required=True)
    study_unlock.set_defaults(func=_cmd_stub)

    study_report = study_sub.add_parser("report", help="Generate static study report")
    study_report.add_argument("--config", required=True)
    study_report.set_defaults(func=_cmd_stub)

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
