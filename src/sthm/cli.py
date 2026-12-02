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


def _cmd_stub(args: argparse.Namespace) -> int:
    verb = getattr(args, "verb", "command")
    subverb = getattr(args, "subverb", None)
    label = f"{verb} {subverb}" if subverb else verb
    print(f"sthm {label} is not implemented in Phase 0.", file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI parser for all 7 sthm verbs."""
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

    build_features = build_sub.add_parser("features", help="Build features dataset")
    build_features.add_argument("--config", required=True, help="Study config YAML path")
    build_features.set_defaults(func=_cmd_stub)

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
    ann_p = subparsers.add_parser("annotate", help="Human annotation sampling and kappa tooling")
    ann_sub = ann_p.add_subparsers(dest="subverb", required=True)
    for target in ("sample", "import", "kappa", "links"):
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

    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point for the `sthm` CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
