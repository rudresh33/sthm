"""Landmark outcome labeling strictly inside (t0, t0 + H]."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sthm.landmark.replay import (
    EXCL_COMMENTS_TRUNCATED,
    EXCL_T0_TIE,
    NULL_STRS,
    STATS,
    Ctx,
    Exclusion,
    Item,
    Ms,
    RawIssue,
    Replay,
    excl_c06,
    is_resolved,
    tok_eq,
)

BOT_PR_RE = re.compile(r"(?i)(opened|created) (a )?(new )?pull request")
K_STATUS = 1
K_RES = 2
K_ASSIGNEE = 4
K_BOT = 8


@dataclass(frozen=True, slots=True)
class Label:
    """Binary stalling outcome (y=1 stalled, y=0 progressed) with diagnostics."""

    y: int
    kinds: int
    n_qualifying: int
    first_qualifying_ms: Ms | None


def qual_kind(it: Item, ctx: Ctx, cfg: Any) -> int:
    """Return bitmask of qualifying progress for a single changelog item."""
    if it.f == "status":
        if tok_eq((it.a, it.a_s), (it.b, it.b_s)):
            return 0
        b_name = (it.b_s or "").casefold()
        if (it.b is not None and it.b in ctx.status_ids_qual) or b_name in cfg.qual_status:
            return K_STATUS
        return 0
    if it.f == "resolution" and getattr(cfg, "resolution_set", True):
        return K_RES if (it.b, it.b_s) != (None, None) else 0
    if it.f == "assignee" and getattr(cfg, "assignee_set_nonempty", True):
        if ctx.user(it.b) is not None or (it.b_s or "") not in NULL_STRS:
            return K_ASSIGNEE
        return 0
    return 0


def label_issue(iss: RawIssue, rp: Replay, cfg: Any, ctx: Ctx) -> Label | Exclusion:
    """Compute binary stalling label strictly over (t0, t0 + H] with R9 check."""
    if iss.cmt_total < 0 or len(iss.comments) != iss.cmt_total:
        return EXCL_COMMENTS_TRUNCATED

    t0 = cfg.t0(iss.created)
    h_end = cfg.h_end(iss.created)
    kinds = 0
    n_qual = 0
    first_qual: Ms | None = None

    for grp in iss.groups:
        grp_mask = 0
        for it in grp.items:
            grp_mask |= qual_kind(it, ctx, cfg)
        if grp_mask == 0:
            continue
        if grp.ts == t0:
            return EXCL_T0_TIE
        if t0 < grp.ts <= h_end:
            kinds |= grp_mask
            n_qual += 1
            first_qual = grp.ts if first_qual is None else min(first_qual, grp.ts)

    pr_bot_author = str(getattr(cfg, "pr_bot_author", "ASF GitHub Bot")).casefold()
    pr_bot_regex = getattr(cfg, "pr_bot_regex", BOT_PR_RE)

    for cmt in iss.comments:
        is_bot = (cmt.author is not None and ctx.user(cmt.author) in ctx.bot_uids) or (
            (cmt.author_display or "").casefold() == pr_bot_author
        )
        if is_bot and pr_bot_regex.search(cmt.body):
            if "reopened" in cmt.body.casefold():
                STATS.soft["bot_reopened_match"] += 1
            if cmt.ts == t0:
                return EXCL_T0_TIE
            if t0 < cmt.ts <= h_end:
                kinds |= K_BOT
                n_qual += 1
                first_qual = cmt.ts if first_qual is None else min(first_qual, cmt.ts)

    if kinds == 0 and is_resolved(rp.h):
        STATS.c06["label_state_conflict"] += 1
        return excl_c06("label_state_conflict")

    return Label(
        y=int(kinds == 0),
        kinds=kinds,
        n_qualifying=n_qual,
        first_qualifying_ms=first_qual,
    )
