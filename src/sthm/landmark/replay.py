"""Stdlib-only Jira Data Center reverse-replay engine for landmark state reconstruction."""

from __future__ import annotations

import itertools
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

type Ms = int
type Tok = tuple[str | None, str | None]  # (id, name)

DAY_MS = 86_400_000
SKEW_MS = 2_000
NULL_STRS = frozenset({None, ""})
NULL_RES_TOKENS = frozenset({"-1", "unresolved"})

TOK_FIELDS: tuple[str, ...] = ("status", "resolution", "priority", "issuetype", "project")
SETS: dict[str, str] = {
    "components": "comps",
    "fixversions": "fixv",
    "issuelinks": "links",
    "labels": "labels",
}
FEAT_SETS = frozenset({"components", "fixversions", "issuelinks"})
SCOPED_SETS = frozenset({"components", "fixversions"})
DEFAULT_INITIAL_STATUS = frozenset({"open"})
DEFAULT_QUAL_STATUS = frozenset({"in progress", "patch available", "resolved", "closed"})

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})\Z"
)
_LINK_KEY_TAIL_RE = re.compile(r"([A-Za-z][A-Za-z0-9_]*-\d+)\s*$")
_LINK_THIS_ISSUE_RE = re.compile(r"^this\s+issue\s+", re.IGNORECASE)
_DIGITS_TAIL_RE = re.compile(r"(\d+)\Z")

_FIELD_ALIASES: dict[str, str] = {
    "status": "status",
    "resolution": "resolution",
    "priority": "priority",
    "issuetype": "issuetype",
    "issue type": "issuetype",
    "project": "project",
    "key": "key",
    "assignee": "assignee",
    "reporter": "reporter",
    "summary": "summary",
    "description": "description",
    "component": "components",
    "components": "components",
    "fix version": "fixversions",
    "fix version/s": "fixversions",
    "fixversions": "fixversions",
    "link": "issuelinks",
    "issuelinks": "issuelinks",
    "labels": "labels",
}

STATS = SimpleNamespace(c06=Counter(), soft=Counter(), ignored_fields=Counter())


def reset_stats() -> None:
    """Reset module-level replay counters (primarily for deterministic tests)."""
    STATS.c06.clear()
    STATS.soft.clear()
    STATS.ignored_fields.clear()


STATS.reset = reset_stats


@dataclass(frozen=True, slots=True)
class Exclusion:
    """Canonical exclusion mapped to STHM ExclusionLedger rule IDs and stages."""

    rule_id: str
    stage: str
    sub: str

    @property
    def detail(self) -> str:
        """Return a short single-line machine string with zero raw text."""
        return f"sub={self.sub}"


EXCL_RESOLVED_T0 = Exclusion("C01_resolved_before_t0", "cohort", "resolved_at_t0")
EXCL_T0_TIE = Exclusion("C01_resolved_before_t0", "cohort", "t0_tie_progress")
EXCL_OUTSIDE_WINDOW = Exclusion("C02_outside_window", "cohort", "created_outside_window")
EXCL_NOT_FAMILY_T0 = Exclusion("C02_outside_window", "cohort", "not_in_family_at_t0")
EXCL_INCOMPLETE_FOLLOWUP = Exclusion("C03_incomplete_followup", "censor", "horizon_after_snapshot")
EXCL_INCOMPLETE_HISTORY = Exclusion("C04_incomplete_history", "cohort", "incomplete_history_flag")
EXCL_COMMENTS_TRUNCATED = Exclusion("C04_incomplete_history", "cohort", "comments_truncated")
EXCL_MOVED_DUPLICATE = Exclusion("C05_moved_duplicate", "dedup", "duplicate_issue_id")


def excl_c06(sub: str) -> Exclusion:
    """Build a canonical C06_replay_inconsistent exclusion with a sub-reason."""
    return Exclusion("C06_replay_inconsistent", "cohort", sub)


class Inconsistent(Exception):
    """Hard replay invariant violation routed to C06_replay_inconsistent."""

    def __init__(self, sub: str, **ctx: Any) -> None:
        super().__init__(sub)
        self.sub = sub
        self.ctx = ctx


@dataclass(frozen=True, slots=True)
class Item:
    """Normalized changelog item."""

    f: str
    a: str | None
    b: str | None
    a_s: str | None
    b_s: str | None


@dataclass(frozen=True, slots=True)
class Group:
    """Normalized changelog group."""

    ts: Ms
    gid: int
    items: tuple[Item, ...]


@dataclass(frozen=True, slots=True)
class Comment:
    """Allowlisted JIRA comment metadata (ts is strictly comment created time)."""

    ts: Ms
    author: str | None
    body: str
    author_display: str | None = None


@dataclass(frozen=True, slots=True)
class Snap:
    """Allowlisted snapshot projection at fetch time."""

    key: str
    pid: str | None
    tok: dict[str, Tok]
    assignee: str | None
    reporter: str | None
    summary: str
    desc: str
    sets: dict[str, frozenset[Any]]


@dataclass(frozen=True, slots=True)
class RawIssue:
    """Parsed allowlisted JIRA issue ready for Pass-0 context and reverse replay."""

    iid: int
    key: str
    created: Ms
    snap: Snap
    groups: tuple[Group, ...]
    hist_total: int
    comments: tuple[Comment, ...]
    cmt_total: int
    incomplete_history: bool = False
    user_pairs: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Frozen:
    """Immutable state snapshot at a landmark boundary."""

    key: str
    project_key: str
    issuetype: Tok
    status: Tok
    resolution: Tok
    priority: Tok
    reporter: str | None
    has_assignee: bool
    desc_len: int
    n_comps: int
    n_fixv: int
    n_links: int


@dataclass(frozen=True, slots=True)
class Quirk:
    """Non-fatal or deferred replay event tracked for R5 routing and R10 soft drift."""

    kind: str
    f: str
    elem: object
    ts: Ms


@dataclass(frozen=True, slots=True)
class Replay:
    """Complete reverse-replay result at t0, h_end, and birth."""

    t0: Frozen
    h: Frozen
    birth: Frozen
    ts_sorted: tuple[Ms, ...]
    quirks: tuple[Quirk, ...]


@dataclass(slots=True)
class Ctx:
    """Pass-0 cross-issue context, read-only during replay and labeling."""

    alias: dict[str, str]
    uid_map: dict[str, str]
    status_ids_qual: frozenset[str]
    bot_uids: frozenset[str]
    conflict_iids: frozenset[int] = frozenset()
    initial_status: frozenset[str] = DEFAULT_INITIAL_STATUS

    def canon(self, key: str) -> str:
        """Map any historical key alias to its canonical final key."""
        if key in self.alias:
            return self.alias[key]
        return self.alias.get(key.upper(), key)

    def user(self, raw_uid: str | None) -> str | None:
        """Canonicalize a user identifier while preserving opaque GDPR tokens."""
        if raw_uid is None or raw_uid == "":
            return None
        cf = raw_uid.casefold()
        return self.uid_map.get(cf, cf)


def norm(s: str | None) -> str:
    """Normalize line endings and outer whitespace for text length and soft drift."""
    return (s or "").replace("\r\n", "\n").strip()


def is_resolved(f: Frozen) -> bool:
    """Return True if frozen state is resolved or closed."""
    if f.resolution != (None, None):
        return True
    status_name = (f.status[1] or "").casefold()
    return status_name in {"resolved", "closed"}


def parse_ts(s: str) -> Ms:
    """Parse timezone-aware ISO-8601 timestamp into integer UTC epoch milliseconds."""
    if not isinstance(s, str):
        raise Inconsistent("ts_unparseable")
    match = _TS_RE.match(s)
    if match is None:
        raise Inconsistent("ts_unparseable")
    year_s, month_s, day_s, hour_s, min_s, sec_s, frac, tz = match.groups()
    try:
        dt = datetime(
            int(year_s),
            int(month_s),
            int(day_s),
            int(hour_s),
            int(min_s),
            int(sec_s),
            tzinfo=UTC,
        )
    except ValueError as exc:
        raise Inconsistent("ts_unparseable") from exc

    delta = dt - _EPOCH_UTC
    ms = (delta.days * 86_400 + delta.seconds) * 1000
    if frac:
        ms += int(frac[:3].ljust(3, "0"))

    if tz != "Z":
        tz_h = int(tz[1:3])
        tz_m = int(tz[-2:])
        if tz_h > 23 or tz_m > 59:
            raise Inconsistent("ts_unparseable")
        offset_ms = (tz_h * 60 + tz_m) * 60_000
        ms += offset_ms if tz[0] == "-" else -offset_ms
    return ms


def date_to_utc_ms(iso_date: str, *, end_of_day_exclusive: bool = False) -> Ms:
    """Convert YYYY-MM-DD date string to integer UTC epoch milliseconds."""
    parsed = date.fromisoformat(iso_date)
    dt = datetime(parsed.year, parsed.month, parsed.day, tzinfo=UTC)
    delta = dt - _EPOCH_UTC
    ms = (delta.days * 86_400 + delta.seconds) * 1000
    if end_of_day_exclusive:
        ms += DAY_MS
    return ms


def _str_or_none(val: Any) -> str | None:
    if val is None:
        return None
    text = str(val)
    return text if text != "" else None


def _norm_res_tok(raw_id: Any, raw_name: Any) -> Tok:
    i = _str_or_none(raw_id)
    s = _str_or_none(raw_name)
    if i is not None and i.casefold() in NULL_RES_TOKENS:
        i = None
    if s is not None and s.casefold() in NULL_RES_TOKENS:
        s = None
    return (i, s)


def _norm_link_stem(phrase: str) -> str:
    cleaned = _LINK_KEY_TAIL_RE.sub("", phrase).strip()
    cleaned = _LINK_THIS_ISSUE_RE.sub("", cleaned).strip()
    return cleaned.casefold()


def _parse_gid(raw_gid: Any, fallback_idx: int) -> int:
    if isinstance(raw_gid, int) and not isinstance(raw_gid, bool):
        return raw_gid
    if isinstance(raw_gid, str):
        stripped = raw_gid.strip()
        try:
            return int(stripped)
        except ValueError:
            match = _DIGITS_TAIL_RE.search(stripped)
            if match is not None:
                return int(match.group(1))
    return fallback_idx


def _canonical_item_field(raw_field: Any, raw_field_id: Any, raw_fieldtype: Any) -> str:
    fid = _str_or_none(raw_field_id) or ""
    ftype = (_str_or_none(raw_fieldtype) or "").casefold()
    if ftype == "custom" or fid.startswith("customfield_"):
        return "_ignored:customfield"
    f_cf = (_str_or_none(raw_field) or fid).casefold()
    if f_cf in _FIELD_ALIASES:
        return _FIELD_ALIASES[f_cf]
    fid_cf = fid.casefold()
    if fid_cf in _FIELD_ALIASES:
        return _FIELD_ALIASES[fid_cf]
    return f"_ignored:{f_cf or 'unknown'}"


def _extract_tok(obj: Any, *, is_resolution: bool = False, is_project: bool = False) -> Tok:
    if obj is None or not isinstance(obj, Mapping):
        return (None, None)
    raw_id = obj.get("id")
    raw_name = obj.get("name")
    if is_project and _str_or_none(raw_name) is None:
        raw_name = obj.get("key")
    if is_resolution:
        return _norm_res_tok(raw_id, raw_name)
    return (_str_or_none(raw_id), _str_or_none(raw_name))


def _extract_user(
    obj: Any,
    user_pairs: list[tuple[str, str]],
) -> tuple[str | None, str | None]:
    if obj is None or not isinstance(obj, Mapping):
        return None, None
    key = _str_or_none(obj.get("key"))
    name = _str_or_none(obj.get("name"))
    display = _str_or_none(obj.get("displayName"))
    primary = key or name
    if key is not None:
        user_pairs.append((key, key))
        if name is not None:
            user_pairs.append((name, key))
    elif name is not None:
        user_pairs.append((name, name))
    return primary, display


def parse_issue(doc: Mapping[str, Any] | bytes | str) -> RawIssue:
    """Parse allowlisted JIRA fields only; forbidden fields are never dereferenced."""
    if isinstance(doc, bytes):
        parsed_doc: Any = json.loads(doc.decode("utf-8"))
    elif isinstance(doc, str):
        parsed_doc = json.loads(doc)
    else:
        parsed_doc = doc

    iid = int(parsed_doc["id"])
    key = str(parsed_doc["key"])
    incomplete_flag = parsed_doc.get("_sthm_incomplete_history") is True

    fields = parsed_doc["fields"]
    created = parse_ts(fields["created"])

    user_pairs: list[tuple[str, str]] = []

    proj_obj = fields.get("project")
    pid = _str_or_none(proj_obj.get("id")) if isinstance(proj_obj, Mapping) else None

    tok = {
        "status": _extract_tok(fields.get("status")),
        "resolution": _extract_tok(fields.get("resolution"), is_resolution=True),
        "priority": _extract_tok(fields.get("priority")),
        "issuetype": _extract_tok(fields.get("issuetype")),
        "project": _extract_tok(proj_obj, is_project=True),
    }

    assignee, _ = _extract_user(fields.get("assignee"), user_pairs)
    reporter, _ = _extract_user(fields.get("reporter"), user_pairs)
    summary = str(fields.get("summary") or "")
    desc = str(fields.get("description") or "")

    comps: set[str] = set()
    for comp in fields.get("components") or ():
        if isinstance(comp, Mapping):
            cid = _str_or_none(comp.get("id"))
            cname = _str_or_none(comp.get("name"))
            if cid is not None:
                comps.add(cid)
            elif cname is not None:
                comps.add(cname.casefold())

    fixv: set[str] = set()
    for ver in fields.get("fixVersions") or ():
        if isinstance(ver, Mapping):
            vid = _str_or_none(ver.get("id"))
            vname = _str_or_none(ver.get("name"))
            if vid is not None:
                fixv.add(vid)
            elif vname is not None:
                fixv.add(vname.casefold())

    links: set[tuple[str, str]] = set()
    for lnk in fields.get("issuelinks") or ():
        if not isinstance(lnk, Mapping):
            continue
        link_type = lnk.get("type")
        type_map = link_type if isinstance(link_type, Mapping) else {}
        outward = lnk.get("outwardIssue")
        inward = lnk.get("inwardIssue")
        if isinstance(outward, Mapping) and _str_or_none(outward.get("key")) is not None:
            other_key = str(outward["key"])
            phrase = (
                _str_or_none(type_map.get("outward")) or _str_or_none(type_map.get("name")) or ""
            )
            links.add((other_key, _norm_link_stem(phrase)))
        elif isinstance(inward, Mapping) and _str_or_none(inward.get("key")) is not None:
            other_key = str(inward["key"])
            phrase = (
                _str_or_none(type_map.get("inward")) or _str_or_none(type_map.get("name")) or ""
            )
            links.add((other_key, _norm_link_stem(phrase)))

    labels = frozenset(str(lbl) for lbl in (fields.get("labels") or ()) if str(lbl))

    snap = Snap(
        key=key,
        pid=pid,
        tok=tok,
        assignee=assignee,
        reporter=reporter,
        summary=summary,
        desc=desc,
        sets={
            "comps": frozenset(comps),
            "fixv": frozenset(fixv),
            "links": frozenset(links),
            "labels": labels,
        },
    )

    changelog = parsed_doc.get("changelog")
    if isinstance(changelog, Mapping):
        raw_histories = changelog.get("histories") or ()
        hist_total = int(changelog.get("total", len(raw_histories)))
    else:
        raw_histories = ()
        hist_total = -1
        incomplete_flag = True

    groups: list[Group] = []
    for idx, grp in enumerate(raw_histories):
        if not isinstance(grp, Mapping):
            continue
        g_ts = parse_ts(grp["created"])
        gid = _parse_gid(grp.get("id"), idx)
        items_list: list[Item] = []
        for raw_it in grp.get("items") or ():
            if not isinstance(raw_it, Mapping):
                continue
            canon_f = _canonical_item_field(
                raw_it.get("field"),
                raw_it.get("fieldId"),
                raw_it.get("fieldtype"),
            )
            if canon_f == "resolution":
                a, a_s = _norm_res_tok(raw_it.get("from"), raw_it.get("fromString"))
                b, b_s = _norm_res_tok(raw_it.get("to"), raw_it.get("toString"))
            else:
                a = _str_or_none(raw_it.get("from"))
                b = _str_or_none(raw_it.get("to"))
                a_s = _str_or_none(raw_it.get("fromString"))
                b_s = _str_or_none(raw_it.get("toString"))
            items_list.append(Item(f=canon_f, a=a, b=b, a_s=a_s, b_s=b_s))
        groups.append(Group(ts=g_ts, gid=gid, items=tuple(items_list)))

    cmt_block = fields.get("comment")
    if isinstance(cmt_block, Mapping):
        raw_cmts = cmt_block.get("comments") or ()
        cmt_total = int(cmt_block.get("total", len(raw_cmts)))
    else:
        raw_cmts = ()
        cmt_total = -1

    comments: list[Comment] = []
    for cmt in raw_cmts:
        if not isinstance(cmt, Mapping):
            continue
        c_ts = parse_ts(cmt["created"])
        c_author, c_display = _extract_user(cmt.get("author"), user_pairs)
        c_body = str(cmt.get("body") or "")
        comments.append(Comment(ts=c_ts, author=c_author, body=c_body, author_display=c_display))

    return RawIssue(
        iid=iid,
        key=key,
        created=created,
        snap=snap,
        groups=tuple(groups),
        hist_total=hist_total,
        comments=tuple(comments),
        cmt_total=cmt_total,
        incomplete_history=incomplete_flag,
        user_pairs=tuple(user_pairs),
    )


def build_ctx(
    raw: Iterable[RawIssue],
    *,
    qual_status: frozenset[str] = DEFAULT_QUAL_STATUS,
    pr_bot_author: str = "ASF GitHub Bot",
) -> Ctx:
    """Pass-0 builder: moved-issue key alias map, GDPR uid_map, status IDs, and bot UIDs."""
    key_owners: dict[str, set[int]] = defaultdict(set)
    issue_hops: dict[int, tuple[str, list[tuple[str | None, str | None]]]] = {}
    uid_candidates: dict[str, set[str]] = defaultdict(set)
    status_ids_qual: set[str] = set()
    raw_bot_authors: set[str] = set()

    qual_cf = {s.casefold() for s in qual_status}
    bot_display_cf = pr_bot_author.casefold()

    for iss in raw:
        for src_u, dst_u in iss.user_pairs:
            uid_candidates[src_u.casefold()].add(dst_u.casefold())

        snap_status_id, snap_status_name = iss.snap.tok["status"]
        if snap_status_id and (snap_status_name or "").casefold() in qual_cf:
            status_ids_qual.add(snap_status_id)

        for c in iss.comments:
            if c.author and (c.author_display or "").casefold() == bot_display_cf:
                raw_bot_authors.add(c.author)

        hops: list[tuple[str | None, str | None]] = []
        key_owners[iss.key.upper()].add(iss.iid)

        for grp in sorted(iss.groups, key=lambda g: (g.ts, g.gid)):
            for it in grp.items:
                if it.f == "status":
                    if it.a and (it.a_s or "").casefold() in qual_cf:
                        status_ids_qual.add(it.a)
                    if it.b and (it.b_s or "").casefold() in qual_cf:
                        status_ids_qual.add(it.b)
                elif it.f == "key":
                    hops.append((it.a_s, it.b_s))
                    if it.a_s:
                        key_owners[it.a_s.upper()].add(iss.iid)
                    if it.b_s:
                        key_owners[it.b_s.upper()].add(iss.iid)
        if hops:
            issue_hops[iss.iid] = (iss.key, hops)

    conflict_iids: set[int] = set()
    for owners in key_owners.values():
        if len(owners) > 1:
            conflict_iids.update(owners)

    alias: dict[str, str] = {}
    for iid, (final_key, hops) in issue_hops.items():
        if iid in conflict_iids:
            continue
        valid_chain = True
        seen_in_issue: set[str] = set()
        for idx, (a_s, b_s) in enumerate(hops):
            if not a_s or not b_s:
                valid_chain = False
                break
            a_u, b_u = a_s.upper(), b_s.upper()
            if a_u in seen_in_issue or a_u == b_u:
                valid_chain = False
                break
            seen_in_issue.add(a_u)
            if idx > 0 and (hops[idx - 1][1] or "").upper() != a_u:
                valid_chain = False
                break
        if not valid_chain or (hops[-1][1] or "").upper() != final_key.upper():
            continue
        if final_key.upper() in seen_in_issue:
            conflict_iids.add(iid)
            continue
        for old_k, _ in hops:
            if old_k and old_k.upper() != final_key.upper():
                alias[old_k] = final_key
                alias[old_k.upper()] = final_key

    uid_map: dict[str, str] = {}
    for src_cf, dsts in uid_candidates.items():
        if len(dsts) == 1:
            uid_map[src_cf] = next(iter(dsts))

    bot_uids = frozenset(uid_map.get(u.casefold(), u.casefold()) for u in raw_bot_authors)

    return Ctx(
        alias=alias,
        uid_map=uid_map,
        status_ids_qual=frozenset(status_ids_qual),
        bot_uids=bot_uids,
        conflict_iids=frozenset(conflict_iids),
    )


@dataclass(slots=True)
class State:
    """Mutable replay state initialized from snapshot and inverted backward to birth."""

    key: str
    pid: str | None
    tok: dict[str, Tok]
    assignee: str | None
    reporter: str | None
    summary: str
    desc: str
    sets: dict[str, set[Any]]

    @classmethod
    def from_snap(cls, snap: Snap, ctx: Ctx) -> State:
        """Clone snapshot into mutable state with canonicalized users and link keys."""
        return cls(
            key=snap.key,
            pid=snap.pid,
            tok=dict(snap.tok),
            assignee=ctx.user(snap.assignee),
            reporter=ctx.user(snap.reporter),
            summary=snap.summary,
            desc=snap.desc,
            sets={
                "comps": set(snap.sets["comps"]),
                "fixv": set(snap.sets["fixv"]),
                "links": {(ctx.canon(k), stem) for (k, stem) in snap.sets["links"]},
                "labels": set(snap.sets["labels"]),
            },
        )

    def freeze(self) -> Frozen:
        """Freeze immutable boundary values without exposing raw text."""
        project_key = self.key.rsplit("-", 1)[0] if "-" in self.key else self.key
        return Frozen(
            key=self.key,
            project_key=project_key,
            issuetype=self.tok["issuetype"],
            status=self.tok["status"],
            resolution=self.tok["resolution"],
            priority=self.tok["priority"],
            reporter=self.reporter,
            has_assignee=self.assignee is not None,
            desc_len=len(norm(self.desc)),
            n_comps=len(self.sets["comps"]),
            n_fixv=len(self.sets["fixv"]),
            n_links=len(self.sets["links"]),
        )

    def matches(self, snap: Snap, ctx: Ctx, ignore: set[tuple[str, object]]) -> bool:
        """Verify hard forward round-trip match against snapshot modulo silent_drop elems."""
        snap_state = State.from_snap(snap, ctx)
        if self.key.casefold() != snap_state.key.casefold():
            return False
        for field in TOK_FIELDS:
            if not tok_eq(self.tok[field], snap_state.tok[field]):
                return False
        if (self.assignee is None) != (snap_state.assignee is None):
            return False
        if (self.reporter is None) != (snap_state.reporter is None):
            return False
        for field_name, set_key in (
            ("components", "comps"),
            ("fixversions", "fixv"),
            ("issuelinks", "links"),
        ):
            dropped = {elem for f, elem in ignore if f == field_name}
            if (self.sets[set_key] - dropped) != (snap_state.sets[set_key] - dropped):
                return False
        return True


def tok_eq(x: Tok, y: Tok) -> bool:
    """Compare (id, name) tokens: id-first, casefolded name fallback."""
    if x[0] and y[0]:
        return x[0] == y[0]
    return (x[1] or "").casefold() == (y[1] or "").casefold()


def elem(it: Item, side: str, ctx: Ctx) -> Any:
    """Extract canonical set-element identity or None if null-like."""
    i, s = (it.a, it.a_s) if side == "a" else (it.b, it.b_s)
    if i in NULL_STRS and s in NULL_STRS:
        return None
    if it.f == "issuelinks":
        raw_text = s or ""
        if i is not None and i != "":
            target_key = i
        else:
            match = _LINK_KEY_TAIL_RE.search(raw_text)
            target_key = match.group(1) if match is not None else ""
        return (ctx.canon(target_key), _norm_link_stem(raw_text))
    if i is not None and i != "":
        return i
    return s.casefold() if s is not None else None


def invert_set(
    st: State,
    it: Item,
    g: Group,
    ctx: Ctx,
    qk: list[Quirk],
    *,
    forward_drops: set[tuple[str, object]] | None = None,
) -> None:
    """Invert a single multi-value set delta item (or apply forward when forward_drops set)."""
    target_set = st.sets[SETS[it.f]]
    soft = it.f == "labels"

    def _bad(sub: str) -> None:
        if soft:
            qk.append(Quirk("soft", it.f, sub, g.ts))
            STATS.soft[f"labels:{sub}"] += 1
        else:
            raise Inconsistent(sub, gid=g.gid)

    a_str = (it.a_s or "").strip()
    b_str = (it.b_s or "").strip()
    if soft and ((a_str and b_str) or " " in a_str or " " in b_str):
        expected_b = set(b_str.split())
        if target_set != expected_b:
            qk.append(Quirk("soft", "labels", "labels_drift", g.ts))
            STATS.soft["labels_drift"] += 1
        target_set.clear()
        target_set.update(a_str.split())
        return

    a_elem = elem(it, "a", ctx)
    b_elem = elem(it, "b", ctx)

    if a_elem is None and b_elem is None:
        _bad("empty_delta")
        return

    if a_elem is None:
        if b_elem in target_set:
            target_set.remove(b_elem)
        elif forward_drops is not None and (it.f, b_elem) in forward_drops:
            return
        elif soft:
            qk.append(Quirk("soft", it.f, "labels_drift", g.ts))
            STATS.soft["labels_drift"] += 1
        else:
            qk.append(Quirk("silent_drop", it.f, b_elem, g.ts))
        return

    if b_elem is None:
        if a_elem in target_set:
            if forward_drops is not None and (it.f, a_elem) in forward_drops:
                return
            _bad("remove_inverse_present")
            return
        target_set.add(a_elem)
        return

    if b_elem in target_set and a_elem not in target_set:
        target_set.remove(b_elem)
        target_set.add(a_elem)
    elif forward_drops is not None and (it.f, b_elem) in forward_drops:
        target_set.discard(b_elem)
        target_set.add(a_elem)
    else:
        _bad("swap_inverse")


def invert_item(
    st: State,
    it: Item,
    g: Group,
    ctx: Ctx,
    qk: list[Quirk],
    *,
    forward_drops: set[tuple[str, object]] | None = None,
) -> None:
    """Invert a single changelog item against mutable State."""
    f = it.f
    if f in TOK_FIELDS:
        if not tok_eq(st.tok[f], (it.b, it.b_s)):
            raise Inconsistent(f"scalar_chain:{f}", gid=g.gid)
        st.tok[f] = (it.a, it.a_s)
        if f == "project":
            st.pid = it.a
    elif f == "key":
        if st.key.casefold() != (it.b_s or "").casefold() or not it.a_s:
            raise Inconsistent("key_chain", gid=g.gid)
        st.key = it.a_s
    elif f in ("assignee", "reporter"):
        cur = getattr(st, f)
        b_user = ctx.user(it.b)
        if (cur is None) != (b_user is None):
            raise Inconsistent(f"scalar_chain:{f}", gid=g.gid)
        if cur is not None and b_user is not None and cur != b_user:
            qk.append(Quirk("soft", f, "identity_drift", g.ts))
            STATS.soft[f"identity_drift:{f}"] += 1
        setattr(st, f, ctx.user(it.a))
    elif f == "description":
        if norm(st.desc) != norm(it.b_s):
            qk.append(Quirk("soft", "description", "text_drift", g.ts))
            STATS.soft["text_drift:description"] += 1
        st.desc = it.a_s or ""
    elif f == "summary":
        if norm(st.summary) != norm(it.b_s):
            qk.append(Quirk("soft", "summary", "text_drift", g.ts))
            STATS.soft["text_drift:summary"] += 1
        st.summary = it.a_s or ""
    elif f in SETS:
        invert_set(st, it, g, ctx, qk, forward_drops=forward_drops)
    else:
        STATS.ignored_fields[f] += 1


def route_quirks(qk: list[Quirk], t0: Ms, move_ts: list[Ms]) -> None:
    """Apply R5 silent_drop routing rules."""
    for q in qk:
        if q.kind != "silent_drop" or q.f not in FEAT_SETS or q.ts >= t0:
            continue
        if q.f in SCOPED_SETS and any(q.ts < m_ts < t0 for m_ts in move_ts):
            continue
        raise Inconsistent("silent_drop_pre_t0", f=q.f, ts=q.ts)


def check_birth(birth: Frozen, iss: RawIssue, ctx: Ctx) -> None:
    """Verify R6 birth domain invariants and acyclic key hops."""
    if birth.resolution != (None, None):
        raise Inconsistent("birth_resolution")
    status_name = (birth.status[1] or "").casefold()
    if status_name not in ctx.initial_status:
        raise Inconsistent("birth_status")
    seen_keys: set[str] = {iss.key.upper()}
    for grp in sorted(iss.groups, key=lambda g: (g.ts, g.gid)):
        for it in grp.items:
            if it.f == "key":
                if not it.a_s or not it.b_s:
                    raise Inconsistent("key_chain", gid=grp.gid)
                a_u = it.a_s.upper()
                if a_u in seen_keys:
                    raise Inconsistent("key_chain", gid=grp.gid)
                seen_keys.add(a_u)


def forward_identity(
    st: State,
    gs: list[Group],
    snap: Snap,
    ctx: Ctx,
    qk: list[Quirk],
) -> None:
    """Verify R7 forward re-application from birth reproduces snapshot hard state."""
    dropped = {(q.f, q.elem) for q in qk if q.kind == "silent_drop"}
    dummy_qk: list[Quirk] = []
    for grp in gs:
        for it in grp.items:
            swapped = Item(f=it.f, a=it.b, b=it.a, a_s=it.b_s, b_s=it.a_s)
            invert_item(st, swapped, grp, ctx, dummy_qk, forward_drops=dropped)
    if not st.matches(snap, ctx, dropped):
        raise Inconsistent("roundtrip_mismatch")


def _scan(
    iss: RawIssue,
    gs: list[Group],
    t0: Ms,
    h_end: Ms,
    ctx: Ctx,
    verify_forward: bool,
) -> Replay:
    if gs and gs[0].ts < iss.created - SKEW_MS:
        raise Inconsistent("ts_before_created")

    st = State.from_snap(iss.snap, ctx)
    qk: list[Quirk] = []
    out: dict[str, Frozen] = {}
    i = len(gs)

    for cut, tag in ((h_end, "h"), (t0 - 1, "t0"), (None, "birth")):
        while i and (cut is None or gs[i - 1].ts > cut):
            i -= 1
            grp = gs[i]
            for it in reversed(grp.items):
                invert_item(st, it, grp, ctx, qk)
        out[tag] = st.freeze()

    check_birth(out["birth"], iss, ctx)
    move_ts = [g.ts for g in gs if any(x.f == "key" for x in g.items)]
    route_quirks(qk, t0, move_ts)
    if verify_forward:
        forward_identity(st, gs, iss.snap, ctx, qk)

    return Replay(
        t0=out["t0"],
        h=out["h"],
        birth=out["birth"],
        ts_sorted=tuple(g.ts for g in gs),
        quirks=tuple(qk),
    )


def _group_fields(grp: Group) -> set[str]:
    return {it.f for it in grp.items if not it.f.startswith("_ignored:")}


def _preserves_independent_order(perm: tuple[Group, ...], field_sets: dict[int, set[str]]) -> bool:
    """Keep relative gid order between groups that touch disjoint fields."""
    for idx_i in range(len(perm)):
        gi = perm[idx_i]
        fi = field_sets[gi.gid]
        for idx_j in range(idx_i + 1, len(perm)):
            gj = perm[idx_j]
            if gi.gid > gj.gid and fi.isdisjoint(field_sets[gj.gid]):
                return False
    return True


def _retry_same_ms_bucket(
    iss: RawIssue,
    gs: list[Group],
    t0: Ms,
    h_end: Ms,
    ctx: Ctx,
    verify_forward: bool,
    err: Inconsistent,
) -> Replay | None:
    gid = err.ctx.get("gid")
    if gid is None:
        return None
    pos = next((idx for idx, g in enumerate(gs) if g.gid == gid), None)
    if pos is None:
        return None

    target_ts = gs[pos].ts
    lo = pos
    while lo > 0 and gs[lo - 1].ts == target_ts:
        lo -= 1
    hi = pos + 1
    while hi < len(gs) and gs[hi].ts == target_ts:
        hi += 1

    bucket_len = hi - lo
    if bucket_len < 2:
        return None
    if bucket_len > 4:
        raise Inconsistent("tie_ambiguous", gid=gid) from err

    bucket = gs[lo:hi]
    field_sets = {g.gid: _group_fields(g) for g in bucket}
    valid_replays: list[Replay] = []

    for perm in itertools.permutations(bucket):
        if list(perm) == bucket:
            continue
        if not _preserves_independent_order(perm, field_sets):
            continue
        candidate = gs[:lo] + list(perm) + gs[hi:]
        try:
            rp = _scan(iss, candidate, t0, h_end, ctx, verify_forward)
        except Inconsistent:
            continue
        valid_replays.append(rp)
        if len(valid_replays) > 1:
            raise Inconsistent("tie_ambiguous", gid=gid) from err

    if len(valid_replays) == 1:
        STATS.soft["tie_reordered"] += 1
        return valid_replays[0]
    return None


def reverse_replay(
    iss: RawIssue,
    t0: Ms,
    h_end: Ms,
    ctx: Ctx,
    *,
    verify_forward: bool = False,
) -> Replay:
    """Reverse-replay an issue from fetch snapshot back to h_end, t0-1ms, and birth."""
    if iss.iid in ctx.conflict_iids:
        raise Inconsistent("alias_conflict")
    if iss.incomplete_history or len(iss.groups) != iss.hist_total:
        raise Inconsistent("changelog_truncated")

    gs = sorted(iss.groups, key=lambda g: (g.ts, g.gid))
    try:
        return _scan(iss, gs, t0, h_end, ctx, verify_forward)
    except Inconsistent as err:
        retried = _retry_same_ms_bucket(iss, gs, t0, h_end, ctx, verify_forward, err)
        if retried is not None:
            return retried
        raise
