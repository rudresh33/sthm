"""Streaming O(1)-issue cohort admission, Model B projection, and audit writer."""

from __future__ import annotations

import gzip
import itertools
import json
import os
import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sthm import __version__
from sthm.config import StudyConfig
from sthm.landmark.labels import BOT_PR_RE, Label, label_issue
from sthm.landmark.replay import (
    DAY_MS,
    DEFAULT_QUAL_STATUS,
    EXCL_INCOMPLETE_FOLLOWUP,
    EXCL_INCOMPLETE_HISTORY,
    EXCL_MOVED_DUPLICATE,
    EXCL_NOT_FAMILY_T0,
    EXCL_OUTSIDE_WINDOW,
    EXCL_RESOLVED_T0,
    STATS,
    Ctx,
    Exclusion,
    Inconsistent,
    Ms,
    RawIssue,
    Replay,
    build_ctx,
    date_to_utc_ms,
    excl_c06,
    is_resolved,
    parse_issue,
    parse_ts,
    reverse_replay,
)
from sthm.ledger import ExclusionLedger
from sthm.manifest import get_git_provenance, load_manifest, register_file, sha256_file

MODEL_B: tuple[str, ...] = (
    "project",
    "issue_type",
    "priority_t0",
    "status_t0",
    "has_assignee_t0",
    "n_components_t0",
    "has_fix_version_t0",
    "n_issue_links_t0",
    "description_len_t0",
    "n_changelog_events_pre_t0",
    "days_since_last_changelog_event_t0",
    "reporter_prior_issues_asof_t0",
)

_PAGE_FILE_RE = re.compile(r"^page-(\d+)\.jsonl\.gz$")
_QUERY_PHASE = 0
_APPLY_PHASE = 1

type Ev = tuple[Ms, int, int, int, str | None]


def _atomic_replace(tmp_path: Path, target_path: Path) -> None:
    try:
        os.replace(tmp_path, target_path)
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot replace {target_path}: close the file in any open program and retry."
        ) from exc


@dataclass(frozen=True, slots=True)
class LandmarkCfg:
    """Landmark cohort, labeling, split-era, and replay audit parameters."""

    snapshot: Ms
    created_lo: Ms
    created_hi: Ms
    w_days: int = 14
    h_days: int = 90
    family: frozenset[str] = frozenset({"HADOOP", "HDFS", "YARN", "MAPREDUCE"})
    qual_status: frozenset[str] = DEFAULT_QUAL_STATUS
    resolution_set: bool = True
    assignee_set_nonempty: bool = True
    pr_bot_author: str = "ASF GitHub Bot"
    pr_bot_regex: re.Pattern[str] = BOT_PR_RE
    model_b_allowlist: tuple[str, ...] = MODEL_B
    val_start_ms: Ms | None = None
    test_start_ms: Ms | None = None
    embargo_ms: Ms = 90 * DAY_MS
    verify_rate: float = 0.02
    c06_budget: float = 0.02

    def __post_init__(self) -> None:
        if self.w_days < 0:
            raise ValueError(f"w_days must be >= 0, got {self.w_days}")
        if self.h_days <= 0:
            raise ValueError(f"h_days must be > 0, got {self.h_days}")
        if self.embargo_ms < self.h_days * DAY_MS:
            raise ValueError(
                f"embargo_days must be >= H_days ({self.h_days}), got {self.embargo_ms / DAY_MS:g}"
            )

    def t0(self, created: Ms) -> Ms:
        """Compute landmark timestamp t0 = created + W days."""
        return created + self.w_days * DAY_MS

    def h_end(self, created: Ms) -> Ms:
        """Compute horizon endpoint t0 + H days."""
        return self.t0(created) + self.h_days * DAY_MS

    def classify_era(self, t0_ms: Ms) -> str:
        """Classify a row into train, val, test, or embargo strictly from t0."""
        if self.test_start_ms is not None:
            if t0_ms >= self.test_start_ms:
                return "test"
            if t0_ms + self.embargo_ms >= self.test_start_ms:
                return "embargo"
        if self.val_start_ms is not None:
            if t0_ms >= self.val_start_ms:
                return "val"
            if t0_ms + self.embargo_ms >= self.val_start_ms:
                return "embargo"
        return "train"

    @classmethod
    def from_study_config(cls, cfg: StudyConfig) -> LandmarkCfg:
        """Construct LandmarkCfg from a validated StudyConfig with default-deny check."""
        raw = cfg.raw
        lm = raw.get("landmark") if isinstance(raw.get("landmark"), dict) else {}
        w_days = int(lm.get("W_days", 14))
        h_days = int(lm.get("H_days", 90))

        prog = lm.get("progress_events") if isinstance(lm.get("progress_events"), dict) else {}
        raw_statuses = prog.get("status_to")
        qual_status = (
            frozenset(str(s).casefold() for s in raw_statuses)
            if isinstance(raw_statuses, list) and raw_statuses
            else DEFAULT_QUAL_STATUS
        )
        resolution_set = bool(prog.get("resolution_set", True))
        assignee_set_nonempty = bool(prog.get("assignee_set_nonempty", True))

        bot_cfg = prog.get("pr_bot_comment") if isinstance(prog.get("pr_bot_comment"), dict) else {}
        pr_bot_author = str(bot_cfg.get("author", "ASF GitHub Bot"))
        raw_regex = bot_cfg.get("regex")
        pr_bot_regex = (
            re.compile(str(raw_regex), re.IGNORECASE) if isinstance(raw_regex, str) else BOT_PR_RE
        )

        features_raw = raw.get("features")
        model_b_allowlist = MODEL_B
        if isinstance(features_raw, dict):
            if features_raw.get("default") != "deny":
                raise ValueError("features.default must be 'deny'")
            raw_b = features_raw.get("model_B_structural")
            if isinstance(raw_b, list):
                unknown = [f for f in raw_b if f not in MODEL_B]
                if unknown:
                    raise ValueError(f"Unrecognized Model B fields not in allowlist: {unknown}")
                model_b_allowlist = tuple(str(f) for f in raw_b)

        split_raw = raw.get("split") if isinstance(raw.get("split"), dict) else {}
        train_end = split_raw.get("train_end")
        val_end = split_raw.get("val_end")
        embargo_days = int(split_raw.get("embargo_days", h_days))
        if embargo_days < h_days:
            raise ValueError(
                f"split.embargo_days ({embargo_days}) must be >= landmark.H_days ({h_days})"
            )
        val_start_ms = (
            date_to_utc_ms(str(train_end), end_of_day_exclusive=True)
            if isinstance(train_end, str) and train_end
            else None
        )
        test_start_ms = (
            date_to_utc_ms(str(val_end), end_of_day_exclusive=True)
            if isinstance(val_end, str) and val_end
            else None
        )

        return cls(
            snapshot=parse_ts(cfg.snapshot_utc),
            created_lo=date_to_utc_ms(cfg.jira.created_from),
            created_hi=date_to_utc_ms(cfg.jira.created_to, end_of_day_exclusive=True),
            w_days=w_days,
            h_days=h_days,
            family=frozenset(cfg.jira.projects),
            qual_status=qual_status,
            resolution_set=resolution_set,
            assignee_set_nonempty=assignee_set_nonempty,
            pr_bot_author=pr_bot_author,
            pr_bot_regex=pr_bot_regex,
            model_b_allowlist=model_b_allowlist,
            val_start_ms=val_start_ms,
            test_start_ms=test_start_ms,
            embargo_ms=embargo_days * DAY_MS,
        )


@dataclass(frozen=True, slots=True)
class Row:
    """Cohort row with bookkeeping metadata and the 12 allowlisted Model B features."""

    iid: int
    key_t0: str
    created: Ms
    t0: Ms
    project: str
    issue_type: str | None
    priority_t0: str | None
    status_t0: str | None
    has_assignee_t0: bool
    n_components_t0: int
    has_fix_version_t0: bool
    n_issue_links_t0: int
    description_len_t0: int
    n_changelog_events_pre_t0: int
    days_since_last_changelog_event_t0: float
    reporter_prior_issues_asof_t0: int = -1

    def x(self, allowlist: Sequence[str] = MODEL_B) -> dict[str, Any]:
        """Return default-deny Model B feature dictionary."""
        return {k: getattr(self, k) for k in allowlist if k in MODEL_B}


@dataclass(frozen=True, slots=True)
class Admit:
    """Admitted landmark issue carrying pre-sweep Row and Replay states."""

    row: Row
    rp: Replay


def admit(
    iss: RawIssue,
    cfg: LandmarkCfg,
    ctx: Ctx,
    *,
    verify_forward: bool | None = None,
) -> Admit | Exclusion:
    """Apply landmark window, follow-up censoring, replay consistency, and at-risk filters."""
    if iss.incomplete_history:
        return EXCL_INCOMPLETE_HISTORY
    if not (cfg.created_lo <= iss.created < cfg.created_hi):
        return EXCL_OUTSIDE_WINDOW

    t0 = cfg.t0(iss.created)
    h_end = cfg.h_end(iss.created)
    if h_end > cfg.snapshot:
        return EXCL_INCOMPLETE_FOLLOWUP

    if verify_forward is None:
        if cfg.verify_rate >= 1.0:
            do_verify = True
        elif cfg.verify_rate <= 0.0:
            do_verify = False
        else:
            stride = max(1, round(1.0 / cfg.verify_rate))
            do_verify = (iss.iid % stride) == 0
    else:
        do_verify = verify_forward

    try:
        rp = reverse_replay(iss, t0, h_end, ctx, verify_forward=do_verify)
    except Inconsistent as exc:
        STATS.c06[exc.sub] += 1
        return excl_c06(exc.sub)

    state_t0 = rp.t0
    if state_t0.project_key not in cfg.family:
        return EXCL_NOT_FAMILY_T0
    if is_resolved(state_t0):
        return EXCL_RESOLVED_T0

    idx = bisect_left(rp.ts_sorted, t0)
    last_ts = rp.ts_sorted[idx - 1] if idx > 0 else iss.created
    if last_ts >= t0:
        STATS.c06["anchor_math"] += 1
        return excl_c06("anchor_math")

    days_since_last = (t0 - last_ts) / DAY_MS
    row = Row(
        iid=iss.iid,
        key_t0=state_t0.key,
        created=iss.created,
        t0=t0,
        project=state_t0.project_key,
        issue_type=state_t0.issuetype[1],
        priority_t0=state_t0.priority[1],
        status_t0=state_t0.status[1],
        has_assignee_t0=state_t0.has_assignee,
        n_components_t0=state_t0.n_comps,
        has_fix_version_t0=state_t0.n_fixv > 0,
        n_issue_links_t0=state_t0.n_links,
        description_len_t0=state_t0.desc_len,
        n_changelog_events_pre_t0=idx,
        days_since_last_changelog_event_t0=days_since_last,
    )
    return Admit(row=row, rp=rp)


def reporter_events(iss: RawIssue, ctx: Ctx, seq: itertools.count[int]) -> list[Ev]:
    """Emit creation and changelog reporter APPLY events for chronological sweep."""
    if iss.incomplete_history or len(iss.groups) != iss.hist_total:
        return []
    chg = sorted(
        ((g.ts, g.gid, it) for g in iss.groups for it in g.items if it.f == "reporter"),
        key=lambda item: (item[0], item[1]),
    )
    r0 = ctx.user(chg[0][2].a) if chg else ctx.user(iss.snap.reporter)
    events: list[Ev] = [(iss.created, _APPLY_PHASE, next(seq), iss.iid, r0)]
    for ts, _, it in chg:
        events.append((ts, _APPLY_PHASE, next(seq), iss.iid, ctx.user(it.b)))
    return events


def reporter_prior_asof_t0(evs: list[Ev]) -> dict[int, int]:
    """Compute strictly pre-t0 reporter prior issue counts in one O(N) sweep."""
    evs.sort()
    owner: dict[int, str | None] = {}
    cnt: dict[str, int] = {}
    out: dict[int, int] = {}

    for _ts, phase, _seq, iid, user_tok in evs:
        if phase == _QUERY_PHASE:
            if user_tok is None:
                out[iid] = 0
            else:
                self_contrib = 1 if owner.get(iid) == user_tok else 0
                out[iid] = max(0, cnt.get(user_tok, 0) - self_contrib)
        else:
            old_owner = owner.get(iid)
            if old_owner is not None:
                cnt[old_owner] = cnt.get(old_owner, 0) - 1
            owner[iid] = user_tok
            if user_tok is not None:
                cnt[user_tok] = cnt.get(user_tok, 0) + 1

    return out


def _issue_project_hint(iss: RawIssue) -> str:
    return iss.key.rsplit("-", 1)[0] if "-" in iss.key else iss.key


def _issue_year_hint(created_ms: Ms) -> str:
    return str(datetime.fromtimestamp(created_ms // 1000, tz=UTC).year)


class _AuditAccumulator:
    """Collect split-safe replay diagnostics and C06 rates by project, year, and decile."""

    def __init__(self, *, c06_budget: float) -> None:
        self.c06_budget = c06_budget
        self.total_raw_issues = 0
        self.replayed_issues = 0
        self.c06_count = 0
        self.c06_by_sub: Counter[str] = Counter()
        self.proj_tot: Counter[str] = Counter()
        self.proj_c06: Counter[str] = Counter()
        self.year_tot: Counter[str] = Counter()
        self.year_c06: Counter[str] = Counter()
        self.py_tot: Counter[str] = Counter()
        self.py_c06: Counter[str] = Counter()
        self.pre_t0_samples: list[tuple[int, bool]] = []

    def record_replayed(
        self,
        *,
        project: str,
        year: str,
        n_pre_t0: int,
        c06_sub: str | None,
    ) -> None:
        self.replayed_issues += 1
        self.proj_tot[project] += 1
        self.year_tot[year] += 1
        py_key = f"{project}/{year}"
        self.py_tot[py_key] += 1
        is_bad = c06_sub is not None
        if is_bad:
            self.c06_count += 1
            self.c06_by_sub[c06_sub] += 1
            self.proj_c06[project] += 1
            self.year_c06[year] += 1
            self.py_c06[py_key] += 1
        self.pre_t0_samples.append((n_pre_t0, is_bad))

    @staticmethod
    def _stratum_table(tot: Counter[str], bad: Counter[str]) -> dict[str, dict[str, Any]]:
        table: dict[str, dict[str, Any]] = {}
        for key in sorted(tot):
            n_tot = tot[key]
            n_bad = bad.get(key, 0)
            table[key] = {
                "total": n_tot,
                "c06": n_bad,
                "rate": round(n_bad / n_tot, 6) if n_tot else 0.0,
            }
        return table

    def _decile_table(self) -> dict[str, dict[str, Any]]:
        if not self.pre_t0_samples:
            return {}
        ordered = sorted(self.pre_t0_samples, key=lambda pair: pair[0])
        n = len(ordered)
        n_buckets = min(10, n)
        table: dict[str, dict[str, Any]] = {}
        for b_idx in range(n_buckets):
            lo = (b_idx * n) // n_buckets
            hi = ((b_idx + 1) * n) // n_buckets
            chunk = ordered[lo:hi]
            n_bad = sum(1 for _, is_bad in chunk if is_bad)
            table[f"d{b_idx}"] = {
                "min_events": chunk[0][0],
                "max_events": chunk[-1][0],
                "total": len(chunk),
                "c06": n_bad,
                "rate": round(n_bad / len(chunk), 6),
            }
        return table

    def finalize(
        self,
        *,
        cfg: LandmarkCfg,
        rows_labels: Sequence[tuple[Row, Label]],
        config_sha256: str,
        git_commit: str,
    ) -> dict[str, Any]:
        era_counts: Counter[str] = Counter()
        train_total = 0
        train_stalled = 0
        for row, lab in rows_labels:
            era = cfg.classify_era(row.t0)
            era_counts[era] += 1
            if era == "train":
                train_total += 1
                if lab.y == 1:
                    train_stalled += 1

        by_py = self._stratum_table(self.py_tot, self.py_c06)
        overall_rate = self.c06_count / self.replayed_issues if self.replayed_issues else 0.0
        g1_pass = overall_rate <= self.c06_budget and all(
            entry["rate"] <= self.c06_budget for entry in by_py.values()
        )

        return {
            "schema_version": 1,
            "config_sha256": config_sha256,
            "sthm_version": __version__,
            "git_commit": git_commit,
            "total_raw_issues": self.total_raw_issues,
            "replayed_issues": self.replayed_issues,
            "admitted_cohort_total": len(rows_labels),
            "c06_count": self.c06_count,
            "c06_rate": round(overall_rate, 6),
            "roundtrip_pass_rate": round(1.0 - overall_rate, 6) if self.replayed_issues else 1.0,
            "c06_budget": self.c06_budget,
            "g1_pass": g1_pass,
            "c06_by_sub_reason": {k: self.c06_by_sub[k] for k in sorted(self.c06_by_sub)},
            "c06_by_project": self._stratum_table(self.proj_tot, self.proj_c06),
            "c06_by_year": self._stratum_table(self.year_tot, self.year_c06),
            "c06_by_project_and_year": by_py,
            "c06_by_pre_t0_decile": self._decile_table(),
            "soft_drift_counts": {k: STATS.soft[k] for k in sorted(STATS.soft)},
            "era_row_counts": {
                era: era_counts.get(era, 0) for era in ("train", "val", "test", "embargo")
            },
            "train_only_stalled_count": train_stalled,
            "train_only_stalled_prevalence": (
                round(train_stalled / train_total, 6) if train_total else None
            ),
        }


def _dedup_raw(raw: Iterable[RawIssue]) -> Iterator[RawIssue]:
    seen: set[int] = set()
    for iss in raw:
        if iss.iid in seen:
            continue
        seen.add(iss.iid)
        yield iss


def build_cohort_pairs(
    raw: Callable[[], Iterable[RawIssue]],
    cfg: LandmarkCfg,
    *,
    ledger: ExclusionLedger | None = None,
    config_sha256: str = "unconfigured",
    git_commit: str = "uncommitted",
) -> tuple[list[tuple[Row, Label]], dict[str, Any]]:
    """Stream issues in two passes to build cohort (Row, Label) pairs and G1 audit dict."""
    STATS.reset()
    ctx = build_ctx(
        _dedup_raw(raw()),
        qual_status=cfg.qual_status,
        pr_bot_author=cfg.pr_bot_author,
    )
    seq = itertools.count()
    evs: list[Ev] = []
    keep: list[tuple[Row, Label]] = []
    seen_ids: set[int] = set()
    audit = _AuditAccumulator(c06_budget=cfg.c06_budget)

    for iss in raw():
        if iss.iid in seen_ids:
            if ledger is not None:
                ledger.record(
                    entity_type="issue",
                    entity_id=str(iss.iid),
                    stage=EXCL_MOVED_DUPLICATE.stage,
                    rule_id=EXCL_MOVED_DUPLICATE.rule_id,
                    detail=EXCL_MOVED_DUPLICATE.detail,
                )
            continue
        seen_ids.add(iss.iid)
        audit.total_raw_issues += 1

        evs.extend(reporter_events(iss, ctx, seq))
        res = admit(iss, cfg, ctx)

        proj_hint = _issue_project_hint(iss)
        year_hint = _issue_year_hint(iss.created)
        t0_ms = cfg.t0(iss.created)
        pre_n = sum(1 for grp in iss.groups if grp.ts < t0_ms)

        if isinstance(res, Exclusion):
            if res.rule_id == "C06_replay_inconsistent":
                audit.record_replayed(
                    project=proj_hint,
                    year=year_hint,
                    n_pre_t0=pre_n,
                    c06_sub=res.sub,
                )
            if ledger is not None:
                ledger.record(
                    entity_type="issue",
                    entity_id=str(iss.iid),
                    stage=res.stage,
                    rule_id=res.rule_id,
                    detail=res.detail,
                )
            continue

        lab = label_issue(iss, res.rp, cfg, ctx)
        if isinstance(lab, Exclusion):
            c06_sub = lab.sub if lab.rule_id == "C06_replay_inconsistent" else None
            audit.record_replayed(
                project=res.row.project,
                year=year_hint,
                n_pre_t0=res.row.n_changelog_events_pre_t0,
                c06_sub=c06_sub,
            )
            if ledger is not None:
                ledger.record(
                    entity_type="issue",
                    entity_id=str(iss.iid),
                    stage=lab.stage,
                    rule_id=lab.rule_id,
                    detail=lab.detail,
                )
            continue

        audit.record_replayed(
            project=res.row.project,
            year=year_hint,
            n_pre_t0=res.row.n_changelog_events_pre_t0,
            c06_sub=None,
        )
        evs.append((res.row.t0, _QUERY_PHASE, next(seq), iss.iid, res.rp.t0.reporter))
        keep.append((res.row, lab))

    prior = reporter_prior_asof_t0(evs)
    final_pairs = [
        (replace(row, reporter_prior_issues_asof_t0=prior[row.iid]), lab) for row, lab in keep
    ]
    audit_dict = audit.finalize(
        cfg=cfg,
        rows_labels=final_pairs,
        config_sha256=config_sha256,
        git_commit=git_commit,
    )
    return final_pairs, audit_dict


def build(
    raw: Callable[[], Iterable[RawIssue]],
    cfg: LandmarkCfg,
    *,
    ledger: ExclusionLedger | None = None,
) -> Iterator[tuple[Row, Label]]:
    """Build cohort (Row, Label) stream with strictly pre-t0 reporter_prior_issues_asof_t0."""
    pairs, _ = build_cohort_pairs(raw, cfg, ledger=ledger)
    return iter(pairs)


def _list_raw_page_files(raw_dir: Path) -> list[Path]:
    if not raw_dir.exists():
        return []
    found: list[tuple[str, int, Path]] = []
    for project_dir in sorted(raw_dir.iterdir(), key=lambda p: p.name):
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


def _iter_parsed_pages(
    page_files: Sequence[Path],
    *,
    ledger: ExclusionLedger | None = None,
    on_parse_c06: Callable[[str, str], None] | None = None,
) -> Iterator[RawIssue]:
    seen_parse_err_ids: set[str] = set()
    for page_path in page_files:
        with gzip.open(page_path, "rb") as gz_fh:
            for line_bytes in gz_fh:
                stripped = line_bytes.strip()
                if not stripped:
                    continue
                doc = json.loads(stripped.decode("utf-8"))
                try:
                    yield parse_issue(doc)
                except Inconsistent as exc:
                    raw_id = str(doc.get("id") or "unknown")
                    if raw_id in seen_parse_err_ids:
                        continue
                    seen_parse_err_ids.add(raw_id)
                    if on_parse_c06 is not None:
                        raw_key = str(doc.get("key") or "UNKNOWN")
                        proj_hint = raw_key.rsplit("-", 1)[0] if "-" in raw_key else raw_key
                        on_parse_c06(proj_hint, exc.sub)
                    if ledger is not None:
                        ledger.record(
                            entity_type="issue",
                            entity_id=raw_id,
                            stage="parse",
                            rule_id="C06_replay_inconsistent",
                            detail=f"sub={exc.sub}",
                        )


def _write_cohort_parquets(
    pairs: Sequence[tuple[Row, Label]],
    cfg: LandmarkCfg,
    issues_path: Path,
    test_labels_path: Path,
) -> tuple[int, int]:
    """Write issues_t0.parquet (nulling test labels) and sealed labels_test.parquet."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    issues_schema = pa.schema(
        [
            ("iid", pa.int64()),
            ("key_t0", pa.string()),
            ("created_ms", pa.int64()),
            ("t0_ms", pa.int64()),
            ("split_era", pa.string()),
            ("project", pa.string()),
            ("issue_type", pa.string()),
            ("priority_t0", pa.string()),
            ("status_t0", pa.string()),
            ("has_assignee_t0", pa.bool_()),
            ("n_components_t0", pa.int32()),
            ("has_fix_version_t0", pa.bool_()),
            ("n_issue_links_t0", pa.int32()),
            ("description_len_t0", pa.int32()),
            ("n_changelog_events_pre_t0", pa.int32()),
            ("days_since_last_changelog_event_t0", pa.float64()),
            ("reporter_prior_issues_asof_t0", pa.int32()),
            ("y", pa.int8()),
            ("qualifying_kinds", pa.int8()),
            ("n_qualifying", pa.int32()),
            ("first_qualifying_ms", pa.int64()),
        ]
    )
    cols: dict[str, list[Any]] = {field.name: [] for field in issues_schema}
    test_cols: dict[str, list[Any]] = {"iid": [], "key_t0": [], "t0_ms": [], "y": []}

    for row, lab in pairs:
        era = cfg.classify_era(row.t0)
        cols["iid"].append(row.iid)
        cols["key_t0"].append(row.key_t0)
        cols["created_ms"].append(row.created)
        cols["t0_ms"].append(row.t0)
        cols["split_era"].append(era)
        cols["project"].append(row.project)
        cols["issue_type"].append(row.issue_type)
        cols["priority_t0"].append(row.priority_t0)
        cols["status_t0"].append(row.status_t0)
        cols["has_assignee_t0"].append(row.has_assignee_t0)
        cols["n_components_t0"].append(row.n_components_t0)
        cols["has_fix_version_t0"].append(row.has_fix_version_t0)
        cols["n_issue_links_t0"].append(row.n_issue_links_t0)
        cols["description_len_t0"].append(row.description_len_t0)
        cols["n_changelog_events_pre_t0"].append(row.n_changelog_events_pre_t0)
        cols["days_since_last_changelog_event_t0"].append(row.days_since_last_changelog_event_t0)
        cols["reporter_prior_issues_asof_t0"].append(row.reporter_prior_issues_asof_t0)

        if era == "test":
            cols["y"].append(None)
            cols["qualifying_kinds"].append(None)
            cols["n_qualifying"].append(None)
            cols["first_qualifying_ms"].append(None)
            test_cols["iid"].append(row.iid)
            test_cols["key_t0"].append(row.key_t0)
            test_cols["t0_ms"].append(row.t0)
            test_cols["y"].append(lab.y)
        else:
            cols["y"].append(lab.y)
            cols["qualifying_kinds"].append(lab.kinds)
            cols["n_qualifying"].append(lab.n_qualifying)
            cols["first_qualifying_ms"].append(lab.first_qualifying_ms)

    issues_path.parent.mkdir(parents=True, exist_ok=True)
    issues_tmp = issues_path.with_name(issues_path.name + ".tmp")
    pq.write_table(pa.table(cols, schema=issues_schema), issues_tmp)
    _atomic_replace(issues_tmp, issues_path)

    test_schema = pa.schema(
        [
            ("iid", pa.int64()),
            ("key_t0", pa.string()),
            ("t0_ms", pa.int64()),
            ("y", pa.int8()),
        ]
    )
    test_labels_path.parent.mkdir(parents=True, exist_ok=True)
    test_tmp = test_labels_path.with_name(test_labels_path.name + ".tmp")
    pq.write_table(pa.table(test_cols, schema=test_schema), test_tmp)
    _atomic_replace(test_tmp, test_labels_path)

    return len(pairs), len(test_cols["iid"])


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    _atomic_replace(tmp_path, path)


def _input_sha256s(page_files: Sequence[Path], manifest_path: Path, root: Path) -> list[str]:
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
    for path in page_files:
        try:
            rel = path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            rel = ""
        hashes.append(by_rel.get(rel) or sha256_file(path))
    return hashes


def _check_test_labels_overwrite_guard(
    root: Path,
    manifest_path: Path,
    labels_test_path: Path,
    *,
    force_overwrite_test_labels: bool,
) -> None:
    if force_overwrite_test_labels or not manifest_path.is_file():
        return
    resolved_root = root.resolve()
    try:
        rel_labels_test = labels_test_path.resolve().relative_to(resolved_root).as_posix()
    except ValueError:
        rel_labels_test = "data/processed/labels_test.parquet"
    manifest = load_manifest(manifest_path)
    for entry in manifest.get("entries", []):
        if entry.get("path") == rel_labels_test or entry.get("kind") == "labels_test":
            raise FileExistsError(
                "Refusing to overwrite already-registered data/processed/labels_test.parquet; "
                "pass force_overwrite_test_labels=True to override."
            )


def run_build_cohort(
    study_cfg: StudyConfig,
    *,
    raw_dir: Path,
    root: Path,
    manifest_path: Path,
    force_overwrite_test_labels: bool = False,
) -> dict[str, Any]:
    """Build cohort Parquet outputs, ledger, G1 replay audit, and manifest entries."""
    lm_cfg = LandmarkCfg.from_study_config(study_cfg)
    labels_test_path = root / "data" / "processed" / "labels_test.parquet"
    _check_test_labels_overwrite_guard(
        root,
        manifest_path,
        labels_test_path,
        force_overwrite_test_labels=force_overwrite_test_labels,
    )
    git_commit, _ = get_git_provenance(root)
    ledger = ExclusionLedger(config_sha256=study_cfg.config_sha256, git_commit=git_commit)

    page_files = _list_raw_page_files(raw_dir)
    if not page_files:
        raise FileNotFoundError(f"No raw JIRA page-*.jsonl.gz files found in {raw_dir}")

    parse_c06_events: list[tuple[str, str]] = []

    def _pass0_raw() -> Iterable[RawIssue]:
        return _iter_parsed_pages(page_files)

    def _pass1_raw() -> Iterable[RawIssue]:
        return _iter_parsed_pages(
            page_files,
            ledger=ledger,
            on_parse_c06=lambda proj, sub: parse_c06_events.append((proj, sub)),
        )

    STATS.reset()
    ctx = build_ctx(
        _dedup_raw(_pass0_raw()),
        qual_status=lm_cfg.qual_status,
        pr_bot_author=lm_cfg.pr_bot_author,
    )
    seq = itertools.count()
    evs: list[Ev] = []
    keep: list[tuple[Row, Label]] = []
    seen_ids: set[int] = set()
    audit = _AuditAccumulator(c06_budget=lm_cfg.c06_budget)

    for iss in _pass1_raw():
        if iss.iid in seen_ids:
            ledger.record(
                entity_type="issue",
                entity_id=str(iss.iid),
                stage=EXCL_MOVED_DUPLICATE.stage,
                rule_id=EXCL_MOVED_DUPLICATE.rule_id,
                detail=EXCL_MOVED_DUPLICATE.detail,
            )
            continue
        seen_ids.add(iss.iid)
        audit.total_raw_issues += 1

        evs.extend(reporter_events(iss, ctx, seq))
        res = admit(iss, lm_cfg, ctx)

        proj_hint = _issue_project_hint(iss)
        year_hint = _issue_year_hint(iss.created)
        t0_ms = lm_cfg.t0(iss.created)
        pre_n = sum(1 for grp in iss.groups if grp.ts < t0_ms)

        if isinstance(res, Exclusion):
            if res.rule_id == "C06_replay_inconsistent":
                audit.record_replayed(
                    project=proj_hint,
                    year=year_hint,
                    n_pre_t0=pre_n,
                    c06_sub=res.sub,
                )
            ledger.record(
                entity_type="issue",
                entity_id=str(iss.iid),
                stage=res.stage,
                rule_id=res.rule_id,
                detail=res.detail,
            )
            continue

        lab = label_issue(iss, res.rp, lm_cfg, ctx)
        if isinstance(lab, Exclusion):
            c06_sub = lab.sub if lab.rule_id == "C06_replay_inconsistent" else None
            audit.record_replayed(
                project=res.row.project,
                year=year_hint,
                n_pre_t0=res.row.n_changelog_events_pre_t0,
                c06_sub=c06_sub,
            )
            ledger.record(
                entity_type="issue",
                entity_id=str(iss.iid),
                stage=lab.stage,
                rule_id=lab.rule_id,
                detail=lab.detail,
            )
            continue

        audit.record_replayed(
            project=res.row.project,
            year=year_hint,
            n_pre_t0=res.row.n_changelog_events_pre_t0,
            c06_sub=None,
        )
        evs.append((res.row.t0, _QUERY_PHASE, next(seq), iss.iid, res.rp.t0.reporter))
        keep.append((res.row, lab))

    for proj_hint, sub in parse_c06_events:
        audit.total_raw_issues += 1
        audit.record_replayed(project=proj_hint, year="unknown", n_pre_t0=0, c06_sub=sub)

    prior = reporter_prior_asof_t0(evs)
    pairs = [(replace(row, reporter_prior_issues_asof_t0=prior[row.iid]), lab) for row, lab in keep]

    issues_path = root / "data" / "interim" / "issues_t0.parquet"
    labels_test_path = root / "data" / "processed" / "labels_test.parquet"
    ledger_parquet_path = root / "data" / "processed" / "ledger.parquet"
    ledger_summary_path = root / "artifacts" / "ledger_summary.json"
    replay_audit_path = root / "artifacts" / "replay_audit.json"

    n_cohort, n_test = _write_cohort_parquets(pairs, lm_cfg, issues_path, labels_test_path)
    ledger.write_parquet(ledger_parquet_path)
    ledger.write_summary(ledger_summary_path)

    audit_dict = audit.finalize(
        cfg=lm_cfg,
        rows_labels=pairs,
        config_sha256=study_cfg.config_sha256,
        git_commit=git_commit,
    )
    _write_json_atomic(replay_audit_path, audit_dict)

    input_hashes = _input_sha256s(page_files, manifest_path, root)
    register_file(
        manifest_path,
        issues_path,
        root=root,
        kind="cohort_issues_t0",
        command="sthm build cohort",
        rows=n_cohort,
        config_sha256=study_cfg.config_sha256,
        inputs=input_hashes,
    )
    register_file(
        manifest_path,
        labels_test_path,
        root=root,
        kind="labels_test",
        command="sthm build cohort",
        rows=n_test,
        config_sha256=study_cfg.config_sha256,
        inputs=input_hashes,
    )
    register_file(
        manifest_path,
        ledger_parquet_path,
        root=root,
        kind="exclusion_ledger",
        command="sthm build cohort",
        rows=len(ledger),
        config_sha256=study_cfg.config_sha256,
        inputs=input_hashes,
    )

    return audit_dict
