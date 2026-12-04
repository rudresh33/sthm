"""Executable temporal leakage invariants (Invariants 1 through 4) with Poison guard."""

from __future__ import annotations

import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sthm.config import load_config
from sthm.features import ALL_FEATURE_COLUMNS, STRUCTURAL_FEATURES, VADER_FEATURES, build_features
from sthm.landmark.cohort import MODEL_B, Admit, LandmarkCfg, admit, build
from sthm.landmark.labels import label_issue
from sthm.landmark.replay import (
    DAY_MS,
    EXCL_RESOLVED_T0,
    EXCL_T0_TIE,
    Exclusion,
    Inconsistent,
    build_ctx,
    date_to_utc_ms,
    norm,
    parse_issue,
    reverse_replay,
)
from sthm.modeling import run_train_val

C0 = 1_577_836_800_000  # 2020-01-01T00:00:00Z
CFG = LandmarkCfg(
    snapshot=C0 + 1000 * DAY_MS,
    created_lo=C0 - 10 * DAY_MS,
    created_hi=C0 + 400 * DAY_MS,
)
T0 = CFG.t0(C0)
HE = CFG.h_end(C0)


def _iso(ms: int) -> str:
    dt = datetime.fromtimestamp(ms // 1000, UTC)
    return f"{dt:%Y-%m-%dT%H:%M:%S}.{ms % 1000:03d}+0000"


def _boom(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("forbidden field read")


class Poison:
    """Sentinel placed on forbidden JIRA fields; raises on any read or bool/eq check."""

    __getattribute__ = _boom
    __bool__ = _boom
    __eq__ = _boom
    __iter__ = _boom
    __len__ = _boom
    __getitem__ = _boom
    __hash__ = _boom


def _it(
    field: str,
    field_id: str,
    a: tuple[str | None, str | None] | None,
    b: tuple[str | None, str | None] | None,
) -> dict[str, object]:
    a_id, a_s = a or (None, None)
    b_id, b_s = b or (None, None)
    return {
        "field": field,
        "fieldId": field_id,
        "from": a_id,
        "fromString": a_s,
        "to": b_id,
        "toString": b_s,
    }


def _copy_st(st: dict[str, object]) -> dict[str, object]:
    return {
        "key": st["key"],
        "pid": st["pid"],
        "status": st["status"],
        "resolution": st["resolution"],
        "priority": st["priority"],
        "issuetype": st["issuetype"],
        "assignee": st["assignee"],
        "reporter": st["reporter"],
        "comps": dict(st["comps"]),  # type: ignore[arg-type]
        "fixv": dict(st["fixv"]),  # type: ignore[arg-type]
        "links": dict(st["links"]),  # type: ignore[arg-type]
        "desc": st["desc"],
    }


class Sim:
    """Independent forward JIRA issue simulator serving as oracle for replay tests."""

    def __init__(
        self, key: str = "HDFS-1", created: int = C0, pid: str = "P1", iid: int = 1
    ) -> None:
        self.created = created
        self.clock = created
        self.gid = 1000
        self.iid = iid
        self.hist: list[dict[str, object]] = []
        self.cm: list[dict[str, object]] = []
        self.marks: list[tuple[int, dict[str, object]]] = []
        self.rw: dict[str, str] = {}
        self.st: dict[str, object] = {
            "key": key,
            "pid": pid,
            "status": ("1", "Open"),
            "resolution": None,
            "priority": ("3", "Major"),
            "issuetype": ("1", "Bug"),
            "assignee": None,
            "reporter": "u1",
            "comps": {},
            "fixv": {},
            "links": {},
            "desc": "",
        }
        self.birth = _copy_st(self.st)

    def at(self, ms: int) -> Sim:
        assert ms >= self.clock
        self.clock = ms
        return self

    def _g(self, *items: dict[str, object]) -> Sim:
        self.gid += 1
        self.hist.append({"id": str(self.gid), "created": _iso(self.clock), "items": list(items)})
        self.marks.append((self.clock, _copy_st(self.st)))
        return self

    def set_tok(self, f: str, new: tuple[str, str]) -> Sim:
        old = self.st[f]
        if old == new:
            return self
        self.st[f] = new
        return self._g(_it(f, f, old, new))  # type: ignore[arg-type]

    def status(self, i: str, name: str) -> Sim:
        return self.set_tok("status", (i, name))

    def assign(self, user: str | None) -> Sim:
        old = self.st["assignee"]
        if old == user:
            return self
        self.st["assignee"] = user
        return self._g(
            _it(
                "assignee",
                "assignee",
                None if old is None else (str(old), str(old)),
                None if user is None else (user, user),
            )
        )

    def set_reporter(self, user: str | None) -> Sim:
        old = self.st["reporter"]
        if old == user:
            return self
        self.st["reporter"] = user
        return self._g(
            _it(
                "reporter",
                "reporter",
                None if old is None else (str(old), str(old)),
                None if user is None else (user, user),
            )
        )

    def resolve(self, res: tuple[str, str] = ("1", "Fixed")) -> Sim:
        old_s, old_r = self.st["status"], self.st["resolution"]
        self.st["status"] = ("5", "Resolved")
        self.st["resolution"] = res
        return self._g(
            _it("status", "status", old_s, ("5", "Resolved")),  # type: ignore[arg-type]
            _it("resolution", "resolution", old_r, res),  # type: ignore[arg-type]
        )

    def reopen(self) -> Sim:
        old_s, old_r = self.st["status"], self.st["resolution"]
        self.st["status"] = ("4", "Reopened")
        self.st["resolution"] = None
        return self._g(
            _it("status", "status", old_s, ("4", "Reopened")),  # type: ignore[arg-type]
            _it("resolution", "resolution", old_r, None),  # type: ignore[arg-type]
        )

    def _set(self, f: str, fid: str, target: dict[str, str], eid: str, name: str) -> Sim:
        add = eid not in target
        if add:
            target[eid] = name
            return self._g(_it(f, fid, None, (eid, name)))
        target.pop(eid)
        return self._g(_it(f, fid, (eid, name), None))

    def comp(self, idx: int) -> Sim:
        return self._set("Component", "components", self.st["comps"], str(idx), f"c{idx}")  # type: ignore[arg-type]

    def fixv(self, idx: int) -> Sim:
        return self._set("Fix Version", "fixVersions", self.st["fixv"], str(idx), f"v{idx}")  # type: ignore[arg-type]

    def link(self, key: str) -> Sim:
        return self._set(
            "Link",
            "issuelinks",
            self.st["links"],  # type: ignore[arg-type]
            key,
            f"This issue relates to {key}",
        )

    def swap_comp(self, old_idx: int, new_idx: int) -> Sim:
        comps: dict[str, str] = self.st["comps"]  # type: ignore[assignment]
        comps.pop(str(old_idx))
        comps[str(new_idx)] = f"c{new_idx}"
        return self._g(
            _it("Component", "components", (str(old_idx), f"c{old_idx}"), None),
            _it("Component", "components", None, (str(new_idx), f"c{new_idx}")),
        )

    def desc(self, text: str) -> Sim:
        old = str(self.st["desc"])
        if old == text:
            return self
        self.st["desc"] = text
        return self._g(_it("description", "description", (None, old), (None, text)))

    def move(self, key: str, pid: str, *, log: bool = True) -> Sim:
        old_k, old_p = str(self.st["key"]), str(self.st["pid"])
        self.st["key"] = key
        self.st["pid"] = pid
        items: list[dict[str, object]] = [
            _it("Key", "key", (None, old_k), (None, key)),
            _it("project", "project", (old_p, "p"), (pid, "p")),
        ]
        comps: dict[str, str] = self.st["comps"]  # type: ignore[assignment]
        if log:
            items.extend(_it("Component", "components", (e, n), None) for e, n in comps.items())
        self.st["comps"] = {}
        return self._g(*items)

    def bot_pr(self, text: str = "GitHub user x opened a new pull request #1") -> Sim:
        self.cm.append(
            {
                "author": {"name": "githubbot", "displayName": "ASF GitHub Bot"},
                "created": _iso(self.clock),
                "body": text,
                "updated": Poison(),
            }
        )
        return self

    def human_comment(self, text: str = "Checking logs on synthetic harness.") -> Sim:
        self.cm.append(
            {
                "author": {"name": "u2", "displayName": "User Two"},
                "created": _iso(self.clock),
                "body": text,
                "updated": Poison(),
            }
        )
        return self

    def drop(self, name: str, eid: str) -> Sim:
        target: dict[str, str] = self.st[name]  # type: ignore[assignment]
        target.pop(eid)
        self.marks.append((self.clock, _copy_st(self.st)))
        return self

    def rewrite_snapshot(self, field: str, value: str) -> Sim:
        self.rw[field] = value
        return self

    def truth(self, ms: int, side: str) -> dict[str, object]:
        ok = [m for c, m in self.marks if (c <= ms if side == "right" else c < ms)]
        return ok[-1] if ok else self.birth

    def doc(self) -> dict[str, object]:
        st = self.st

        def _tk(t: object) -> dict[str, object] | None:
            if t is None:
                return None
            tid, tname = t  # type: ignore[misc]
            return {"id": tid, "name": tname}

        def _us(field: str, val: object) -> dict[str, object] | None:
            if val is None:
                return None
            tok = self.rw.get(field, str(val))
            return {"name": tok, "key": tok}

        key_str = str(st["key"])
        comps: dict[str, str] = st["comps"]  # type: ignore[assignment]
        fixv: dict[str, str] = st["fixv"]  # type: ignore[assignment]
        links: dict[str, str] = st["links"]  # type: ignore[assignment]

        fields: dict[str, object] = {
            "created": _iso(self.created),
            "status": _tk(st["status"]),
            "resolution": _tk(st["resolution"]),
            "priority": _tk(st["priority"]),
            "issuetype": _tk(st["issuetype"]),
            "project": {"id": st["pid"], "key": key_str.rsplit("-", 1)[0]},
            "assignee": _us("assignee", st["assignee"]),
            "reporter": _us("reporter", st["reporter"]),
            "summary": "s",
            "description": st["desc"],
            "components": [{"id": i, "name": n} for i, n in comps.items()],
            "fixVersions": [{"id": i, "name": n} for i, n in fixv.items()],
            "issuelinks": [
                {
                    "type": {"name": "Relates", "outward": "relates to", "inward": "relates to"},
                    "outwardIssue": {"key": k},
                }
                for k in links
            ],
            "labels": [],
            "comment": {"total": len(self.cm), "comments": self.cm},
        }
        for forbidden in (
            "watches",
            "votes",
            "updated",
            "resolutiondate",
            "subtasks",
            "customfield_10100",
        ):
            fields[forbidden] = Poison()
        return {
            "id": str(self.iid),
            "key": key_str,
            "fields": fields,
            "changelog": {"total": len(self.hist), "histories": self.hist},
        }


def _proj(st: dict[str, object]) -> tuple[object, ...]:
    status_tok: tuple[str, str] = st["status"]  # type: ignore[assignment]
    return (
        st["key"],
        len(st["comps"]),  # type: ignore[arg-type]
        len(st["fixv"]),  # type: ignore[arg-type]
        len(st["links"]),  # type: ignore[arg-type]
        st["assignee"] is not None,
        status_tok[1],
        st["resolution"] is None,
        len(norm(str(st["desc"]))),
    )


def _projf(f: object) -> tuple[object, ...]:
    return (
        f.key,  # type: ignore[attr-defined]
        f.n_comps,  # type: ignore[attr-defined]
        f.n_fixv,  # type: ignore[attr-defined]
        f.n_links,  # type: ignore[attr-defined]
        f.has_assignee,  # type: ignore[attr-defined]
        f.status[1],  # type: ignore[attr-defined]
        f.resolution == (None, None),  # type: ignore[attr-defined]
        f.desc_len,  # type: ignore[attr-defined]
    )


def _run(sim: Sim) -> tuple[dict[str, object], object, object, object, object]:
    iss = parse_issue(sim.doc())
    ctx = build_ctx([iss])
    adm = admit(iss, CFG, ctx)
    assert isinstance(adm, Admit), adm
    return adm.row.x(), adm.rp, label_issue(iss, adm.rp, CFG, ctx), iss, ctx


_PRE = [
    lambda s, r: s.comp(r.randint(1, 5)),
    lambda s, r: s.assign(r.choice(["u2", None])),
    lambda s, r: s.desc("d" * r.randint(0, 60)),
    lambda s, r: s.link(f"HDFS-{r.randint(2, 9)}"),
    lambda s, r: s.status(*r.choice([("3", "In Progress"), ("1", "Open")])),
]
_FUT = _PRE + [
    lambda s, r: s.reopen() if s.st["resolution"] else s.resolve(),
    lambda s, r: s.fixv(r.randint(1, 3)),
    lambda s, r: s.bot_pr(),
    lambda s, r: (
        s.move(f"YARN-{r.randint(10, 99)}", "P3") if str(s.st["key"]).startswith("HDFS") else s
    ),
]


def _scenario(seed: int, fut: int = 0, tail: int = 0) -> Sim:
    sim = Sim()
    rng = random.Random(seed)
    for t_off in sorted(rng.sample(range(1, 12 * DAY_MS), rng.randint(0, 6))):
        sim.at(C0 + t_off)
        rng.choice(_PRE)(sim, rng)
    for idx, (lo, hi, k) in enumerate(((T0, HE, fut), (HE + 1, HE + 300 * DAY_MS, tail))):
        q_rng = random.Random(seed * 1009 + idx * 97 + k)
        for ts in sorted(q_rng.sample(range(lo, hi), q_rng.randint(0, 8))):
            sim.at(ts)
            q_rng.choice(_FUT)(sim, q_rng)
    return sim


# (1) Future-perturbation invariance: every ts >= t0 perturbed, features unchanged
def test_1_future_perturbation_invariance() -> None:
    for seed in range(30):
        a, b = _scenario(seed, 1, 1), _scenario(seed, 2, 2)
        (xa, ra, *_), (xb, rb, *_) = _run(a), _run(b)
        assert xa == xb, f"seed={seed}"
        assert ra.t0 == rb.t0 and ra.birth == rb.birth, f"seed={seed}"  # type: ignore[attr-defined]
        assert _projf(ra.t0) == _proj(a.truth(T0, "left")), f"seed={seed}"  # type: ignore[attr-defined]
        assert _projf(rb.t0) == _proj(b.truth(T0, "left")), f"seed={seed}"  # type: ignore[attr-defined]


@pytest.mark.slow
@pytest.mark.parametrize("seed", range(120))
def test_1_future_perturbation_stress_slow(seed: int) -> None:
    a, b = _scenario(seed, 1, 1), _scenario(seed, 2, 2)
    (xa, ra, *_), (xb, rb, *_) = _run(a), _run(b)
    assert xa == xb
    assert ra.t0 == rb.t0 and ra.birth == rb.birth  # type: ignore[attr-defined]


@pytest.mark.parametrize("delta,expected_n", [(-1, 1), (0, 0), (1, 0)])
def test_1b_boundary_ts_eq_t0(delta: int, expected_n: int) -> None:
    assert _run(Sim().at(T0 + delta).comp(8))[0]["n_components_t0"] == expected_n
    lab = _run(Sim().at(T0 + delta).assign("u2"))[2]
    assert (lab is EXCL_T0_TIE) is (delta == 0)


def test_1c_reporter_prior_strict_and_future_invariant() -> None:
    def prior(offs: list[int]) -> int:
        issues = [
            parse_issue(Sim(f"HDFS-{i}", created=C0 + off, iid=i).doc())
            for i, off in enumerate([0, *offs], 1)
        ]
        return {
            row.iid: row.reporter_prior_issues_asof_t0 for row, _ in build(lambda: issues, CFG)
        }[1]

    assert prior([]) == 0
    assert prior([-DAY_MS, -2 * DAY_MS]) == 2
    assert prior([14 * DAY_MS - 1]) == 1
    assert prior([14 * DAY_MS, 14 * DAY_MS + 1, 200 * DAY_MS]) == 0

    # Post-t0 reporter changes and GDPR rewrite on focal issue must not leak or go negative
    focal_gdpr = Sim("HDFS-1", created=C0, iid=1).rewrite_snapshot("reporter", "JIRAUSER99")
    other_pre_stay = Sim("HDFS-2", created=C0 - 3 * DAY_MS, iid=2)
    other_post = Sim("HDFS-3", created=C0 - DAY_MS, iid=3).at(C0 + 20 * DAY_MS).set_reporter("u9")
    other_pre_away = (
        Sim("HDFS-4", created=C0 - 2 * DAY_MS, iid=4).at(C0 + 2 * DAY_MS).set_reporter("u9")
    )
    issues = [
        parse_issue(s.doc()) for s in (focal_gdpr, other_pre_stay, other_post, other_pre_away)
    ]
    res = {row.iid: row.reporter_prior_issues_asof_t0 for row, _ in build(lambda: issues, CFG)}
    assert res[1] == 0
    assert res[3] == 1  # only other_pre_stay still belongs to u1 at other_post's t0


# (2) Post-horizon label invariance: every ts > t0 + H perturbed, label unchanged
def test_2_post_horizon_label_invariance() -> None:
    for seed in range(30):
        a, b = _scenario(seed, 5, 1), _scenario(seed, 5, 2)
        (_, ra, la, *_), (_, rb, lb, *_) = _run(a), _run(b)
        assert not isinstance(la, Exclusion) and la == lb, f"seed={seed}"
        assert ra.h == rb.h, f"seed={seed}"  # type: ignore[attr-defined]
        assert _projf(ra.h) == _proj(a.truth(HE, "right")), f"seed={seed}"  # type: ignore[attr-defined]


@pytest.mark.slow
@pytest.mark.parametrize("seed", range(120))
def test_2_post_horizon_stress_slow(seed: int) -> None:
    a, b = _scenario(seed, 5, 1), _scenario(seed, 5, 2)
    (_, ra, la, *_), (_, rb, lb, *_) = _run(a), _run(b)
    assert not isinstance(la, Exclusion) and la == lb
    assert ra.h == rb.h  # type: ignore[attr-defined]


@pytest.mark.parametrize("off,expected_y", [(0, 0), (1, 1)])
def test_2b_horizon_boundary_and_non_qualifying_events(off: int, expected_y: int) -> None:
    assert _run(Sim().at(HE + off).assign("u2"))[2].y == expected_y  # type: ignore[attr-defined]
    # Human comments and priority/description edits inside (t0, hE] never count as progress
    stalled = (
        Sim()
        .at(T0 + DAY_MS)
        .human_comment("Still investigating")
        .set_tok("priority", ("2", "Critical"))
        .desc("edited")
    )
    assert _run(stalled)[2].y == 1  # type: ignore[attr-defined]


# (3) Pre-t0 sensitivity: pre-t0 events move target feature, nothing else, and never label
_MUT = {
    "n_components_t0": lambda s: s.comp(9),
    "has_fix_version_t0": lambda s: s.fixv(9),
    "n_issue_links_t0": lambda s: s.link("HDFS-77"),
    "has_assignee_t0": lambda s: s.assign("u9"),
    "status_t0": lambda s: s.status("3", "In Progress"),
    "description_len_t0": lambda s: s.desc("y" * 41),
    "priority_t0": lambda s: s.set_tok("priority", ("2", "Critical")),
    "issue_type": lambda s: s.set_tok("issuetype", ("2", "Improvement")),
    "project": lambda s: s.move("YARN-2", "P3"),
}


def _mid(sim: Sim) -> Sim:
    return sim.at(T0 + DAY_MS).status("10002", "Patch Available").at(T0 + 5 * DAY_MS).assign("u2")


@pytest.mark.parametrize("name", _MUT)
def test_3_pre_t0_sensitivity(name: str) -> None:
    base = _mid(Sim())
    mut = _mid(_MUT[name](Sim().at(C0 + 13 * DAY_MS)))
    (xb, _, lb, *_), (xm, _, lm, *_) = _run(base), _run(mut)
    assert xb[name] != xm[name]
    free = set(MODEL_B) - {name, "n_changelog_events_pre_t0", "days_since_last_changelog_event_t0"}
    assert all(xb[k] == xm[k] for k in free)
    assert lb == lm


# (4) Creation-time round-trip consistency across edge cases + corruption routing -> C06
_SC = {
    "moved": lambda: (
        Sim("HADOOP-5", pid="P0")
        .at(C0 + 2 * DAY_MS)
        .comp(1)
        .at(C0 + 5 * DAY_MS)
        .move("HDFS-9", "P1")
        .at(C0 + 20 * DAY_MS)
        .comp(2)
        .at(C0 + 40 * DAY_MS)
        .move("YARN-3", "P2")
    ),
    "multi_comp": lambda: (
        Sim()
        .at(C0 + DAY_MS)
        .comp(1)
        .comp(2)
        .at(C0 + 3 * DAY_MS)
        .comp(1)
        .at(C0 + 9 * DAY_MS)
        .comp(3)
        .at(C0 + 30 * DAY_MS)
        .swap_comp(2, 4)
    ),
    "reopened": lambda: (
        Sim()
        .at(C0 + 3 * DAY_MS)
        .resolve()
        .at(C0 + 10 * DAY_MS)
        .reopen()
        .at(C0 + 50 * DAY_MS)
        .resolve()
        .at(C0 + 70 * DAY_MS)
        .reopen()
    ),
    "same_ms": lambda: (
        Sim()
        .at(C0 + 20 * DAY_MS)
        .status("3", "In Progress")
        .status("10002", "Patch Available")
        .status("1", "Open")
    ),
    "gdpr": lambda: (
        Sim().at(C0 + 2 * DAY_MS).assign("jdoe").rewrite_snapshot("assignee", "JIRAUSER9")
    ),
    "silent_post": lambda: (
        Sim().at(C0 + 30 * DAY_MS).fixv(1).at(C0 + 200 * DAY_MS).drop("fixv", "1")
    ),
}


@pytest.mark.parametrize("name", _SC)
def test_4_round_trip(name: str) -> None:
    sim = _SC[name]()
    iss = parse_issue(sim.doc())
    ctx = build_ctx([iss])
    rp = reverse_replay(iss, T0, HE, ctx, verify_forward=True)
    assert _projf(rp.birth) == _proj(sim.birth)
    assert _projf(rp.t0) == _proj(sim.truth(T0, "left"))
    if name != "silent_post":
        assert _projf(rp.h) == _proj(sim.truth(HE, "right"))


@pytest.mark.parametrize(
    "name,how",
    [("reopened", "flip_from"), ("multi_comp", "drop_group"), ("moved", "short_total")],
)
def test_4b_corruption_routes_to_c06(name: str, how: str) -> None:
    doc = _SC[name]().doc()
    histories: list[dict[str, object]] = doc["changelog"]["histories"]  # type: ignore[index]
    if how == "flip_from":
        item = next(
            it
            for grp in reversed(histories)
            for it in grp["items"]  # type: ignore[attr-defined]
            if it["field"] == "status"
        )
        item["from"] = "999"
    elif how == "drop_group":
        histories.pop(len(histories) // 2)
    else:
        doc["changelog"]["total"] += 1  # type: ignore[index]
    iss = parse_issue(doc)
    ctx = build_ctx([iss])
    with pytest.raises(Inconsistent):
        reverse_replay(iss, T0, HE, ctx)
    res = admit(iss, CFG, ctx)
    assert isinstance(res, Exclusion) and res.rule_id == "C06_replay_inconsistent"


def test_4c_silent_drop_routing_and_r9_label_conflict() -> None:
    ok = Sim().at(C0 + 30 * DAY_MS).fixv(1).at(C0 + 200 * DAY_MS).drop("fixv", "1")
    bad = Sim().at(C0 + 3 * DAY_MS).fixv(1).at(C0 + 200 * DAY_MS).drop("fixv", "1")
    mv = Sim().at(C0 + 3 * DAY_MS).comp(1).at(C0 + 5 * DAY_MS).move("HDFS-9", "P2", log=False)

    def _adm(sim: Sim) -> object:
        iss = parse_issue(sim.doc())
        return admit(iss, CFG, build_ctx([iss]))

    assert isinstance(_adm(ok), Admit)
    bad_res = _adm(bad)
    assert isinstance(bad_res, Exclusion) and bad_res.rule_id == "C06_replay_inconsistent"
    assert isinstance(_adm(mv), Admit)

    # R9: zero qualifying events in (t0, hE] while resolved at hE -> C06 label_state_conflict
    sim_r9 = Sim().at(C0 + 2 * DAY_MS).resolve()
    iss_r9 = parse_issue(sim_r9.doc())
    ctx_r9 = build_ctx([iss_r9])
    shifted_cfg = LandmarkCfg(
        snapshot=CFG.snapshot,
        created_lo=CFG.created_lo,
        created_hi=CFG.created_hi,
        w_days=5,
        h_days=90,
    )
    rp_r9 = reverse_replay(iss_r9, shifted_cfg.t0(C0), shifted_cfg.h_end(C0), ctx_r9)
    lab_r9 = label_issue(iss_r9, rp_r9, shifted_cfg, ctx_r9)
    assert isinstance(lab_r9, Exclusion)
    assert lab_r9.rule_id == "C06_replay_inconsistent"
    assert lab_r9.sub == "label_state_conflict"


def test_4d_resolved_pre_t0_reopened_post_t0_is_excluded() -> None:
    sim = Sim().at(C0 + 3 * DAY_MS).resolve().at(C0 + 20 * DAY_MS).reopen()
    assert sim.st["resolution"] is None
    iss = parse_issue(sim.doc())
    res = admit(iss, CFG, build_ctx([iss]))
    assert res is EXCL_RESOLVED_T0
    assert res.rule_id == "C01_resolved_before_t0"


def test_5_feature_assembly_future_perturbation_invariance(tmp_path: Path) -> None:
    """Invariant 5: feature table stays bit-identical under ts >= t0 comms perturbations."""
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "\n".join(
            [
                "schema_version: 1",
                "status: draft",
                "study_id: inv5-test",
                'snapshot_utc: "2026-12-03T00:00:00Z"',
                "seed: 7",
                "n_jobs: 2",
                "sources:",
                "  jira:",
                '    base_url: "https://issues.example.org/jira"',
                "    projects: [HDFS]",
                '    created_from: "2019-01-01"',
                '    created_to: "2021-12-31"',
                "    request_interval_s: 0.0",
                '    user_agent: "sthm-test/0.1.0 (mailto:test@example.org)"',
                "features:",
                "  default: deny",
                "  model_B_structural:",
                *[f"    - {col}" for col in MODEL_B],
            ]
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    study_cfg = load_config(cfg_path)

    sim = Sim("HDFS-10", created=C0, iid=10).at(C0 + 2 * DAY_MS).comp(1)
    iss = parse_issue(sim.doc())
    pairs = list(build(lambda: [iss], CFG))
    assert len(pairs) == 1
    row, lab = pairs[0]

    issues_path = tmp_path / "issues_t0.parquet"
    pq.write_table(
        pa.table(
            {
                "iid": pa.array([row.iid], type=pa.int64()),
                "key_t0": pa.array([row.key_t0], type=pa.string()),
                "created_ms": pa.array([row.created], type=pa.int64()),
                "t0_ms": pa.array([row.t0], type=pa.int64()),
                "split_era": pa.array(["train"], type=pa.string()),
                "project": pa.array([row.project], type=pa.string()),
                "issue_type": pa.array([row.issue_type], type=pa.string()),
                "priority_t0": pa.array([row.priority_t0], type=pa.string()),
                "status_t0": pa.array([row.status_t0], type=pa.string()),
                "has_assignee_t0": pa.array([row.has_assignee_t0], type=pa.bool_()),
                "n_components_t0": pa.array([row.n_components_t0], type=pa.int32()),
                "has_fix_version_t0": pa.array([row.has_fix_version_t0], type=pa.bool_()),
                "n_issue_links_t0": pa.array([row.n_issue_links_t0], type=pa.int32()),
                "description_len_t0": pa.array([row.description_len_t0], type=pa.int32()),
                "n_changelog_events_pre_t0": pa.array(
                    [row.n_changelog_events_pre_t0], type=pa.int32()
                ),
                "days_since_last_changelog_event_t0": pa.array(
                    [row.days_since_last_changelog_event_t0], type=pa.float64()
                ),
                "reporter_prior_issues_asof_t0": pa.array(
                    [row.reporter_prior_issues_asof_t0], type=pa.int32()
                ),
                "y": pa.array([lab.y], type=pa.int8()),
                "qualifying_kinds": pa.array([lab.kinds], type=pa.int8()),
                "n_qualifying": pa.array([lab.n_qualifying], type=pa.int32()),
                "first_qualifying_ms": pa.array([lab.first_qualifying_ms], type=pa.int64()),
            }
        ),
        issues_path,
    )

    def _run_case(name: str, extra_msgs: list[tuple[str, str, int]]) -> dict[str, object]:
        d = tmp_path / name
        d.mkdir(parents=True, exist_ok=True)
        msgs = [("u_pre", "jira_comment", row.t0 - 1), *extra_msgs]
        uids = [m[0] for m in msgs]
        channels = [m[1] for m in msgs]
        ts_list = [m[2] for m in msgs]
        pq.write_table(
            pa.table(
                {
                    "uid": pa.array(uids, type=pa.string()),
                    "channel": pa.array(channels, type=pa.string()),
                    "source_id": pa.array([f"10:{i}" for i in range(len(msgs))], type=pa.string()),
                    "created_ms": pa.array(ts_list, type=pa.int64()),
                    "author_hash": pa.array([f"a{i}" for i in range(len(msgs))], type=pa.string()),
                    "issue_key": pa.array(
                        ["HDFS-10" if ch == "jira_comment" else None for ch in channels],
                        type=pa.string(),
                    ),
                }
            ),
            d / "texts.parquet",
        )
        email_links = [m for m in msgs if m[1] == "email"]
        pq.write_table(
            pa.table(
                {
                    "uid": pa.array([m[0] for m in email_links], type=pa.string()),
                    "ticket_key": pa.array(["HDFS-10"] * len(email_links), type=pa.string()),
                    "created_ms": pa.array([m[2] for m in email_links], type=pa.int64()),
                }
            ),
            d / "links.parquet",
        )
        pq.write_table(
            pa.table(
                {
                    "uid": pa.array(uids, type=pa.string()),
                    "polarity": pa.array(
                        [0.25 if i == 0 else -0.9 for i in range(len(msgs))], type=pa.float64()
                    ),
                    "pred_class": pa.array(
                        ["positive" if i == 0 else "negative" for i in range(len(msgs))],
                        type=pa.string(),
                    ),
                }
            ),
            d / "vader.parquet",
        )
        pq.write_table(
            pa.table(
                {
                    "uid": pa.array(uids, type=pa.string()),
                    "polarity": pa.array(
                        [0.3 if i == 0 else -0.8 for i in range(len(msgs))], type=pa.float64()
                    ),
                    "pred_class": pa.array(
                        ["positive" if i == 0 else "negative" for i in range(len(msgs))],
                        type=pa.string(),
                    ),
                    "max_softmax_score": pa.array([0.85] * len(msgs), type=pa.float64()),
                }
            ),
            d / "roberta.parquet",
        )
        out_pq = d / "features_t0.parquet"
        build_features(
            study_cfg,
            issues_path=issues_path,
            texts_path=d / "texts.parquet",
            links_path=d / "links.parquet",
            vader_path=d / "vader.parquet",
            roberta_path=d / "roberta.parquet",
            out_path=out_pq,
            audit_out_path=d / "audit.json",
        )
        return pq.read_table(out_pq).to_pylist()[0]

    base_row = _run_case("base", [])
    fut_row = _run_case(
        "future",
        [("u_eq", "jira_comment", row.t0), ("u_fut_em", "email", row.t0 + DAY_MS)],
    )
    assert fut_row == base_row

    pre_row = _run_case("pre", [("u_pre2", "email", row.t0 - 2)])
    assert pre_row["n_comms_pre_t0"] == 2
    assert pre_row[VADER_FEATURES[0]] != base_row[VADER_FEATURES[0]]


def _write_inv6_config(tmp_path: Path) -> Path:
    cfg_path = tmp_path / "inv6_config.yaml"
    cfg_path.write_text(
        "\n".join(
            [
                "schema_version: 1",
                "status: draft",
                "study_id: inv6-test",
                'snapshot_utc: "2026-12-03T00:00:00Z"',
                "seed: 20261202",
                "n_jobs: 2",
                "sources:",
                "  jira:",
                '    base_url: "https://issues.example.org/jira"',
                "    projects: [HADOOP, HDFS, YARN, MAPREDUCE]",
                '    created_from: "2017-01-01"',
                '    created_to: "2025-12-31"',
                "    request_interval_s: 0.0",
                '    user_agent: "sthm-test/0.1.0 (mailto:test@example.org)"',
                "landmark:",
                "  W_days: 14",
                "  H_days: 90",
                "split:",
                '  train_end: "2022-06-30"',
                '  val_end: "2023-12-31"',
                "  embargo_days: 90",
                "features:",
                "  default: deny",
                "  model_B_structural:",
                *[f"    - {col}" for col in STRUCTURAL_FEATURES],
                "models:",
                "  learners: [logreg, hist_gbm]",
                "  grid:",
                "    logreg: {C: [0.1, 1.0]}",
                "    hist_gbm: {max_depth: [3], learning_rate: [0.05], max_iter: [10]}",
                "evaluation:",
                "  bootstrap: {B: 50, unit: ticket, stratified_by_label: true}",
            ]
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return cfg_path


def _write_inv6_features(path: Path, rows: list[dict[str, Any]]) -> None:
    schema = pa.schema(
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
            ("n_comms_pre_t0", pa.int32()),
            ("n_jira_comments_pre_t0", pa.int32()),
            ("n_emails_pre_t0", pa.int32()),
            ("has_pre_t0_comms", pa.bool_()),
            ("has_pre_t0_jira_comments", pa.bool_()),
            ("has_pre_t0_emails", pa.bool_()),
            ("n_unique_authors_pre_t0", pa.int32()),
            ("vader_polarity_mean", pa.float64()),
            ("vader_polarity_min", pa.float64()),
            ("vader_polarity_max", pa.float64()),
            ("vader_polarity_std", pa.float64()),
            ("vader_neg_share", pa.float64()),
            ("vader_pos_share", pa.float64()),
            ("roberta_polarity_mean", pa.float64()),
            ("roberta_polarity_min", pa.float64()),
            ("roberta_polarity_max", pa.float64()),
            ("roberta_polarity_std", pa.float64()),
            ("roberta_neg_share", pa.float64()),
            ("roberta_pos_share", pa.float64()),
            ("roberta_max_softmax_score_mean", pa.float64()),
            ("y", pa.int8()),
            ("qualifying_kinds", pa.int8()),
            ("n_qualifying", pa.int32()),
            ("first_qualifying_ms", pa.int64()),
        ]
    )
    arrays: list[pa.Array] = []
    for field in schema:
        vals = [r[field.name] for r in rows]
        if pa.types.is_floating(field.type):
            arrays.append(pa.array(vals, type=field.type, from_pandas=False))
        else:
            arrays.append(pa.array(vals, type=field.type))
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(arrays, schema=schema), path)


def _inv6_synthetic_rows() -> list[dict[str, Any]]:
    rng = np.random.default_rng(77)
    val_start_ms = date_to_utc_ms("2022-06-30", end_of_day_exclusive=True)
    test_start_ms = date_to_utc_ms("2023-12-31", end_of_day_exclusive=True)
    embargo_ms = 90 * DAY_MS

    rows: list[dict[str, Any]] = []
    iid = 5000
    specs = [
        ("train", 60, val_start_ms - embargo_ms - 360 * DAY_MS, val_start_ms - embargo_ms - DAY_MS),
        ("embargo", 4, val_start_ms - 80 * DAY_MS, val_start_ms - 5 * DAY_MS),
        ("val", 20, val_start_ms + DAY_MS, test_start_ms - embargo_ms - DAY_MS),
        ("test", 20, test_start_ms + DAY_MS, test_start_ms + 120 * DAY_MS),
    ]
    for era, count, lo_ms, hi_ms in specs:
        for i in range(count):
            iid += 1
            t0_ms = int(lo_ms + (i * (hi_ms - lo_ms)) // max(1, count - 1))
            has_comms = (i % 3) != 0
            days_idle = float(rng.uniform(0.5, 12.0))
            v_pol = float(rng.uniform(-0.8, 0.8)) if has_comms else float("nan")
            r_pol = (
                float(np.clip(v_pol + rng.normal(0.0, 0.1), -1.0, 1.0))
                if has_comms
                else float("nan")
            )
            y_val = int((days_idle - 4.0 - (2.0 * v_pol if has_comms else 0.0)) > 0.0)
            rows.append(
                {
                    "iid": iid,
                    "key_t0": f"HDFS-{iid}",
                    "created_ms": t0_ms - 14 * DAY_MS,
                    "t0_ms": t0_ms,
                    "split_era": era,
                    "project": ("HADOOP", "HDFS", "YARN", "MAPREDUCE")[i % 4],
                    "issue_type": ("Bug", "Improvement")[i % 2],
                    "priority_t0": ("Major", "Critical", None)[i % 3],
                    "status_t0": ("Open", "Reopened")[i % 2],
                    "has_assignee_t0": bool(i % 2 == 0),
                    "n_components_t0": i % 3,
                    "has_fix_version_t0": bool(i % 4 == 0),
                    "n_issue_links_t0": i % 2,
                    "description_len_t0": 50 + (i * 17) % 300,
                    "n_changelog_events_pre_t0": i % 6,
                    "days_since_last_changelog_event_t0": days_idle,
                    "reporter_prior_issues_asof_t0": i % 5,
                    "n_comms_pre_t0": 2 if has_comms else 0,
                    "n_jira_comments_pre_t0": 1 if has_comms else 0,
                    "n_emails_pre_t0": 1 if has_comms else 0,
                    "has_pre_t0_comms": bool(has_comms),
                    "has_pre_t0_jira_comments": bool(has_comms),
                    "has_pre_t0_emails": bool(has_comms),
                    "n_unique_authors_pre_t0": 2 if has_comms else 0,
                    "vader_polarity_mean": v_pol,
                    "vader_polarity_min": v_pol - 0.1 if has_comms else float("nan"),
                    "vader_polarity_max": v_pol + 0.1 if has_comms else float("nan"),
                    "vader_polarity_std": 0.1 if has_comms else float("nan"),
                    "vader_neg_share": 0.5 if has_comms else float("nan"),
                    "vader_pos_share": 0.5 if has_comms else float("nan"),
                    "roberta_polarity_mean": r_pol,
                    "roberta_polarity_min": r_pol - 0.1 if has_comms else float("nan"),
                    "roberta_polarity_max": r_pol + 0.1 if has_comms else float("nan"),
                    "roberta_polarity_std": 0.1 if has_comms else float("nan"),
                    "roberta_neg_share": 0.5 if has_comms else float("nan"),
                    "roberta_pos_share": 0.5 if has_comms else float("nan"),
                    "roberta_max_softmax_score_mean": 0.85 if has_comms else float("nan"),
                    "y": None if era == "test" else y_val,
                    "qualifying_kinds": None if era == "test" else (0 if y_val == 1 else 1),
                    "n_qualifying": None if era == "test" else (0 if y_val == 1 else 1),
                    "first_qualifying_ms": None
                    if era == "test"
                    else (None if y_val == 1 else t0_ms + 3 * DAY_MS),
                }
            )
    return rows


def test_6a_val_and_test_perturbation_invariance(tmp_path: Path) -> None:
    """Invariant 6a: extreme val/test perturbations yield bit-identical fitted models on train."""
    cfg = load_config(_write_inv6_config(tmp_path))
    base_rows = _inv6_synthetic_rows()
    pert_rows = [dict(r) for r in base_rows]

    for row in pert_rows:
        if row["split_era"] in {"val", "test"}:
            row["project"] = "PERTURBED_EXTREME_PROJ"
            row["priority_t0"] = "PERTURBED_EXTREME_PRIO"
            row["days_since_last_changelog_event_t0"] = 1e7
            row["description_len_t0"] = 999_999
            row["n_changelog_events_pre_t0"] = 888_888
            row["vader_polarity_mean"] = -1e7
            row["roberta_polarity_mean"] = 1e7
            if row["split_era"] == "val":
                row["y"] = 1 - int(row["y"])

    base_pq = tmp_path / "base" / "features_t0.parquet"
    pert_pq = tmp_path / "pert" / "features_t0.parquet"
    _write_inv6_features(base_pq, base_rows)
    _write_inv6_features(pert_pq, pert_rows)

    base_res = run_train_val(
        cfg,
        features_path=base_pq,
        models_dir=tmp_path / "base_models",
        out_path=tmp_path / "base_val_results.json",
        root=tmp_path,
    )
    pert_res = run_train_val(
        cfg,
        features_path=pert_pq,
        models_dir=tmp_path / "pert_models",
        out_path=tmp_path / "pert_val_results.json",
        root=tmp_path,
    )

    train_df = pq.read_table(base_pq).to_pandas()
    train_df = train_df[train_df["split_era"] == "train"].reset_index(drop=True)

    for b_key, b_entry in base_res["baselines"].items():
        m_base = joblib.load(tmp_path / b_entry["model_path"])
        m_pert = joblib.load(tmp_path / pert_res["baselines"][b_key]["model_path"])
        cols = list(b_entry["feature_columns"])
        assert np.array_equal(
            m_base.predict_proba(train_df.loc[:, cols]),
            m_pert.predict_proba(train_df.loc[:, cols]),
        )

    for m_key, m_entry in base_res["models"].items():
        p_entry = pert_res["models"][m_key]
        assert m_entry["best_params"] == p_entry["best_params"]
        assert m_entry["train_cv_ap"] == p_entry["train_cv_ap"]

        m_base = joblib.load(tmp_path / m_entry["model_path"])
        m_pert = joblib.load(tmp_path / p_entry["model_path"])
        cols = list(m_entry["feature_columns"])
        x_tr = train_df.loc[:, cols]
        assert np.array_equal(m_base.predict_proba(x_tr), m_pert.predict_proba(x_tr))

        # Inspect internal preprocessor statistics and estimator weights per fold
        for cal_b, cal_p in zip(
            m_base.calibrated_classifiers_,
            m_pert.calibrated_classifiers_,
            strict=True,
        ):
            pipe_b = cal_b.estimator
            pipe_p = cal_p.estimator
            prep_b = pipe_b.named_steps["prep"]
            prep_p = pipe_p.named_steps["prep"]
            if "cat" in prep_b.named_transformers_:
                ohe_b = prep_b.named_transformers_["cat"].named_steps["ohe"]
                ohe_p = prep_p.named_transformers_["cat"].named_steps["ohe"]
                for cats_b, cats_p in zip(ohe_b.categories_, ohe_p.categories_, strict=True):
                    assert np.array_equal(cats_b, cats_p)
            if m_entry["learner"] == "logreg":
                num_b = prep_b.named_transformers_["num"]
                num_p = prep_p.named_transformers_["num"]
                assert np.array_equal(
                    num_b.named_steps["imp"].statistics_,
                    num_p.named_steps["imp"].statistics_,
                    equal_nan=True,
                )
                assert np.array_equal(
                    num_b.named_steps["scaler"].mean_, num_p.named_steps["scaler"].mean_
                )
                assert np.array_equal(
                    num_b.named_steps["scaler"].scale_, num_p.named_steps["scaler"].scale_
                )
                assert np.array_equal(
                    pipe_b.named_steps["clf"].coef_, pipe_p.named_steps["clf"].coef_
                )
                assert np.array_equal(
                    pipe_b.named_steps["clf"].intercept_,
                    pipe_p.named_steps["clf"].intercept_,
                )
            else:
                assert np.array_equal(
                    pipe_b.named_steps["clf"].train_score_,
                    pipe_p.named_steps["clf"].train_score_,
                )
            for c_sub_b, c_sub_p in zip(cal_b.calibrators, cal_p.calibrators, strict=True):
                assert c_sub_b.a_ == c_sub_p.a_
                assert c_sub_b.b_ == c_sub_p.b_

    # Non-vacuous check: val perturbations changed validation AP metrics
    assert (
        base_res["models"]["model_C__logreg"]["val_metrics"]["average_precision"]
        != pert_res["models"]["model_C__logreg"]["val_metrics"]["average_precision"]
    )
    assert tuple(ALL_FEATURE_COLUMNS)


def test_6b_train_val_succeeds_without_labels_test(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invariant 6b: run_train_val succeeds when labels_test.parquet is absent or unreadable."""
    cfg = load_config(_write_inv6_config(tmp_path))
    features_pq = tmp_path / "data" / "processed" / "features_t0.parquet"
    _write_inv6_features(features_pq, _inv6_synthetic_rows())

    labels_test_path = tmp_path / "data" / "processed" / "labels_test.parquet"
    assert not labels_test_path.exists()

    # 1. Missing labels_test.parquet
    res_missing = run_train_val(
        cfg,
        features_path=features_pq,
        models_dir=tmp_path / "models_missing",
        out_path=tmp_path / "val_missing.json",
        root=tmp_path,
        model_names=("model_B", "model_C"),
    )
    assert "model_B__logreg" in res_missing["models"]

    # 2. Unreadable/corrupt labels_test.parquet + pq.read_table guard
    labels_test_path.parent.mkdir(parents=True, exist_ok=True)
    labels_test_path.write_bytes(b"corrupt-sentinel-must-never-be-read")

    orig_read_table = pq.read_table

    def _guard_read_table(source: Any, *args: Any, **kwargs: Any) -> Any:
        if "labels_test" in str(source):
            raise AssertionError("run_train_val must never read labels_test.parquet")
        return orig_read_table(source, *args, **kwargs)

    monkeypatch.setattr(pq, "read_table", _guard_read_table)

    res_corrupt = run_train_val(
        cfg,
        features_path=features_pq,
        models_dir=tmp_path / "models_corrupt",
        out_path=tmp_path / "val_corrupt.json",
        root=tmp_path,
        model_names=("model_B", "model_C"),
    )
    assert set(res_corrupt["models"]) == set(res_missing["models"])
    for key in res_missing["models"]:
        m_cor = res_corrupt["models"][key]
        m_mis = res_missing["models"][key]
        assert m_cor["model_sha256"] == m_mis["model_sha256"]
        assert m_cor["best_params"] == m_mis["best_params"]
        assert m_cor["val_metrics"] == m_mis["val_metrics"]
