"""Offline tests for the self-contained HTML annotation UI, CSP, contrast, blinding, and core JS."""

from __future__ import annotations

import csv
import html.parser
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sthm.annotate.links import (
    LINK_AUDIT_WORKSHEET_COLUMNS,
    LINK_NO_DEFINITE_REASON_CODES,
    make_link_id,
)
from sthm.annotate.sample import BLINDED_WORKSHEET_COLUMNS
from sthm.annotate.ui import (
    CONTRAST_PAIRS,
    CSP_POLICY,
    DATA_PAYLOAD_KEYS,
    DEFAULT_PREFS,
    LINK_NO_REASON_DETAILS,
    REASON_TAGS,
    THEME_TOKENS,
    contrast_ratio,
    render_demo_annotator_html,
    render_link_annotator_html,
    render_sentiment_annotator_html,
)
from sthm.annotate.ui_assets import build_guide_html
from sthm.cli import main

_STHM_DATA_RE = re.compile(
    r'(<script\s+type="application/json"\s+id="sthm-data">)(.*?)(</script>)',
    re.DOTALL,
)
_STHM_CORE_RE = re.compile(r'<script\s+id="sthm-core">(.*?)</script>', re.DOTALL)

_BANNED_LEAKAGE_WORDS = (
    "link_type",
    "subject_key",
    "body_key",
    "sample_key",
    "link_sample_key",
    "vader",
    "roberta",
    "train",
    "val",
    "test",
    "embargo",
)
_BANNED_NETWORK_SUBSTRINGS = (
    "http://",
    "https://",
    "fetch(",
    "xmlhttprequest",
    "websocket",
    "sendbeacon",
    "@import",
    "<link",
    "src=",
)


class _ScriptAndMetaParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.html_attrs: dict[str, str | None] = {}
        self.meta_csp: list[str] = []
        self.sthm_data_blocks: list[str] = []
        self.roles: set[str] = set()
        self.links: list[str] = []
        self.elements_by_id: dict[str, dict[str, str | None]] = {}
        self._in_data_script = False
        self._data_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "html":
            self.html_attrs = attr_map
        if "role" in attr_map and attr_map["role"]:
            self.roles.add(attr_map["role"])
        if tag == "a" and "href" in attr_map and attr_map["href"]:
            self.links.append(attr_map["href"])
        if "id" in attr_map and attr_map["id"]:
            self.elements_by_id[attr_map["id"]] = attr_map
        if tag == "meta" and attr_map.get("http-equiv", "").lower() == "content-security-policy":
            self.meta_csp.append(attr_map.get("content") or "")
        if (
            tag == "script"
            and attr_map.get("id") == "sthm-data"
            and attr_map.get("type") == "application/json"
        ):
            self._in_data_script = True
            self._data_chunks = []

    def handle_data(self, data: str) -> None:
        if self._in_data_script:
            self._data_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_data_script:
            self.sthm_data_blocks.append("".join(self._data_chunks))
            self._in_data_script = False
            self._data_chunks = []


def _strip_data_block(html_text: str) -> str:
    return _STHM_DATA_RE.sub(r"\1\3", html_text)


def _assert_outside_data_clean(html_text: str) -> None:
    assert html_text.isascii()
    for dash in ("\u2013", "\u2014", "\u2212"):
        assert dash not in html_text

    outside = _strip_data_block(html_text)
    outside_low = outside.lower()
    for sub in _BANNED_NETWORK_SUBSTRINGS:
        assert sub not in outside_low, f"Forbidden network substring outside sthm-data: {sub}"

    for word in _BANNED_LEAKAGE_WORDS:
        matches = re.findall(rf"\b{re.escape(word)}\b", outside, flags=re.IGNORECASE)
        assert not matches, f"Forbidden leakage word outside sthm-data: {word}"


def test_render_html_structure_determinism_blinding_and_columns(tmp_path: Path) -> None:
    sent_csv = tmp_path / "sent.csv"
    with sent_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(BLINDED_WORKSHEET_COLUMNS), lineterminator="\n")
        writer.writeheader()
        writer.writerow(
            {
                "item_id": "ANN-0001",
                "uid": "u_s1",
                "channel": "email",
                "scored_text": "Neutral report with https://example.org and train val words.",
                "sentiment": "",
                "unsure": "",
                "note": "",
            }
        )

    out_a = tmp_path / "sub" / "sent_a.html"
    out_b = tmp_path / "sub" / "sent_b.html"
    res_a = render_sentiment_annotator_html(sent_csv, out_path=out_a, sheet_name="annotator_a1")
    res_b = render_sentiment_annotator_html(sent_csv, out_path=out_b, sheet_name="annotator_a1")
    html_a = out_a.read_text(encoding="ascii")
    assert html_a == out_b.read_text(encoding="ascii")
    assert res_a["dataset_hash"] == res_b["dataset_hash"]
    assert res_a["n_items"] == 1
    assert res_a["is_demo"] is False

    parser = _ScriptAndMetaParser()
    parser.feed(html_a)
    parser.close()
    assert parser.html_attrs.get("lang") == "en"
    assert parser.meta_csp == [CSP_POLICY]
    assert len(parser.sthm_data_blocks) == 1
    payload = json.loads(parser.sthm_data_blocks[0])
    assert frozenset(payload.keys()) == DATA_PAYLOAD_KEYS
    assert payload["columns"] == list(BLINDED_WORKSHEET_COLUMNS)
    assert "reason" not in payload["columns"]
    assert set(payload["items"][0].keys()).issubset(BLINDED_WORKSHEET_COLUMNS)
    _assert_outside_data_clean(html_a)

    # Canonical link schema with duplicate uids, unblinded extra columns stripped
    leaky_rows: list[dict[str, Any]] = [
        {
            "item_id": "LNK-0001",
            "link_id": make_link_id("u_shared", "YARN-6717"),
            "uid": "u_shared",
            "ticket_key": "YARN-6717",
            "ticket_title": "Queue weight scaling",
            "ticket_description_excerpt": "Details for YARN-6717.",
            "channel": "email",
            "email_subject": "Subject check",
            "email_body": "Discussing YARN-6717 and MAPREDUCE-6902.",
            "is_true_link": "",
            "unsure": "",
            "reason_code": "",
            "note": "",
            "link_type": "subject_key",
            "split_era": "val",
            "roberta_polarity": "0.99",
            "reason": "BULK",
        },
        {
            "item_id": "LNK-0002",
            "link_id": make_link_id("u_shared", "MAPREDUCE-6902"),
            "uid": "u_shared",
            "ticket_key": "MAPREDUCE-6902",
            "ticket_title": "Task priority hint",
            "ticket_description_excerpt": "",
            "channel": "email",
            "email_subject": "Subject check",
            "email_body": "Discussing YARN-6717 and MAPREDUCE-6902.",
            "is_true_link": "",
            "unsure": "",
            "reason_code": "",
            "note": "",
        },
    ]
    link_out = tmp_path / "link.html"
    render_link_annotator_html(leaky_rows, out_path=link_out, sheet_name="link_audit_sheet")
    link_html = link_out.read_text(encoding="ascii")
    link_parser = _ScriptAndMetaParser()
    link_parser.feed(link_html)
    link_parser.close()
    link_payload = json.loads(link_parser.sthm_data_blocks[0])
    assert frozenset(link_payload.keys()) == DATA_PAYLOAD_KEYS
    assert link_payload["columns"] == list(LINK_AUDIT_WORKSHEET_COLUMNS)
    assert len(link_payload["items"]) == 2
    assert "reason" not in link_payload["columns"]
    assert "link_type" not in link_payload["items"][0]
    assert "split_era" not in link_payload["items"][0]
    assert 'data-reason="HIJACK"' in link_html
    assert 'id="ticket-context-pin"' in link_html
    _assert_outside_data_clean(link_html)

    # Link sheet missing both email_subject, ticket metadata, reason_code, and note
    minimal_csv = tmp_path / "legacy_links.csv"
    with minimal_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=["item_id", "uid", "ticket_key", "channel", "scored_text", "is_true_link"],
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerow(
            {
                "item_id": "LNK-0001",
                "uid": "u_leg1",
                "ticket_key": "HADOOP-7",
                "channel": "email",
                "scored_text": "Patch for HADOOP-7 ready.",
                "is_true_link": "",
            }
        )
    min_out = tmp_path / "min_links.html"
    render_link_annotator_html(minimal_csv, out_path=min_out, sheet_name="legacy")
    min_html = min_out.read_text(encoding="ascii")
    min_parser = _ScriptAndMetaParser()
    min_parser.feed(min_html)
    min_parser.close()
    min_payload = json.loads(min_parser.sthm_data_blocks[0])
    assert "email_subject" not in min_payload["columns"]
    assert "note" not in min_payload["columns"]
    assert "unsure" not in min_payload["columns"]
    assert "reason_code" not in min_payload["columns"]
    assert "data-tag=" not in min_html
    assert "data-reason=" not in min_html
    assert "hidden" in (min_parser.elements_by_id["note-toggle-btn"].get("class") or "")
    assert "hidden" in (min_parser.elements_by_id["unsure-btn"].get("class") or "")

    # Verify simplified plain-English controls and clutter removal
    for plain_label in (
        "To do",
        "Text size",
        "Help",
        "Download my answers",
        "Something looks unusual?",
        "Next unanswered",
        "Previous",
        "Next item",
        "Saved on this device",
    ):
        assert plain_label in html_a
        assert plain_label in link_html
    assert 'id="constellation-btn"' not in html_a
    assert 'id="item-jump-btn"' not in html_a
    assert 'id="item-jump-input"' not in html_a
    for required_id in (
        "help-overview-btn",
        "sheet-constellation",
        "item-counter",
        "view-practice",
    ):
        assert required_id in parser.elements_by_id
    assert 'data-anomaly="PREPROC"' in html_a
    assert 'data-anomaly="LANG"' in html_a
    assert 'data-anomaly="BOT"' in html_a

    # Verify note hints, display toggles, card-body scroll, and resize listener
    sent_note_hint = (
        "Optional: tick any issue above, or note which rule guided a tricky call (such as R5)."
    )
    canon_links_note_hint = (
        "Optional note for unusual formatting or edge cases (max 140 characters)."
    )
    assert sent_note_hint in html_a
    assert canon_links_note_hint not in html_a
    assert canon_links_note_hint in link_html
    assert sent_note_hint not in link_html
    assert (
        "Judge only the author's own words. A bug or bad news is not negative. "
        "A polite thank-you is not positive."
    ) in html_a
    for subtitle in (
        "Clear frustration, annoyance, or a personal jab",
        "Facts, bugs, routine thanks, LGTM, or calm disagreement",
        "Strong praise, celebration, or relief",
    ):
        assert subtitle in html_a
    assert (
        "A person wrote it, and their own words discuss this ticket's work or status." in link_html
    )
    assert "If more than one reason fits, pick the first one in this list." in link_html
    assert "Bot messages are always Neutral (R11)" in html_a
    assert "Set automatically for non-English text" in html_a
    assert "function isTextEntryElement" in html_a
    assert "pill-toggle" not in (link_parser.elements_by_id["pref-auto-advance"].get("class") or "")
    assert "pill-toggle" not in (
        link_parser.elements_by_id["pref-rest-reminders"].get("class") or ""
    )
    assert 'msgInner.querySelector("mark.key-mark")' in link_html
    assert "cardBody.scrollTo" in link_html
    assert 'window.addEventListener("resize", renderFiltersAndRibbon)' in link_html


def test_adversarial_escaping_and_demo_renders(tmp_path: Path) -> None:
    adv_text = (
        "Breakout </script><!-- hi --> &amp; line\u2028sep \U0001f642\n"
        "Em\u2014dash and en\u2013dash CRLF next:\r\n"
        + ("A" * 1950)
        + "\n"
        + "\n".join(f"Line {i}" for i in range(1, 69))
    )
    adv_rows = [
        {
            "item_id": "ANN-0001",
            "uid": "u_adv",
            "channel": "jira_comment",
            "scored_text": adv_text,
            "sentiment": "",
            "unsure": "",
            "note": "",
        }
    ]
    out_html = tmp_path / "adv.html"
    render_sentiment_annotator_html(adv_rows, out_path=out_html, sheet_name="adv_sheet")
    raw_html = out_html.read_text(encoding="ascii")
    _assert_outside_data_clean(raw_html)
    assert "</script>" not in _STHM_DATA_RE.search(raw_html).group(2)  # type: ignore[union-attr]

    parser = _ScriptAndMetaParser()
    parser.feed(raw_html)
    parser.close()
    payload = json.loads(parser.sthm_data_blocks[0])
    assert payload["items"][0]["scored_text"] == adv_text

    # Render both synthetic demo modes and check hygiene + network scans
    demo_sent = tmp_path / "demo_sent.html"
    demo_links = tmp_path / "demo_links.html"
    res_s = render_demo_annotator_html("sentiment", out_path=demo_sent)
    res_l = render_demo_annotator_html("links", out_path=demo_links)
    assert res_s["is_demo"] is True and res_s["n_items"] >= 10
    assert res_l["is_demo"] is True and res_l["n_items"] >= 8
    _assert_outside_data_clean(demo_sent.read_text(encoding="ascii"))
    _assert_outside_data_clean(demo_links.read_text(encoding="ascii"))


def test_wcag_contrast_accessibility_and_guide_guards(tmp_path: Path) -> None:
    for theme_name, tok in THEME_TOKENS.items():
        for fg_key, bg_key, min_ratio in CONTRAST_PAIRS:
            ratio = contrast_ratio(tok[fg_key], tok[bg_key])
            assert ratio >= min_ratio, (
                f"Theme {theme_name!r} failed {fg_key}/{bg_key}: {ratio:.2f} < {min_ratio}"
            )

    assert DEFAULT_PREFS["auto_advance"] is False

    out_s = tmp_path / "s_guard.html"
    out_l = tmp_path / "l_guard.html"
    render_demo_annotator_html("sentiment", out_path=out_s)
    render_demo_annotator_html("links", out_path=out_l)
    html_s = out_s.read_text(encoding="ascii")
    html_l = out_l.read_text(encoding="ascii")

    assert "prefers-reduced-motion" in html_s
    assert "forced-colors" in html_s
    assert 'lang="en"' in html_s
    assert 'href="#main-card"' in html_s
    assert "most messages are neutral" not in html_s.lower()
    assert "estimated time" not in html_s.lower()
    assert "no AI tools" in html_s
    assert "independently" in html_s
    assert "Do not search online" in html_s

    parser = _ScriptAndMetaParser()
    parser.feed(html_s)
    parser.close()
    for req_role in ("tablist", "radiogroup", "progressbar", "status"):
        assert req_role in parser.roles
    assert "#main-card" in parser.links
    assert "view-practice" in parser.elements_by_id

    payload_s = json.loads(parser.sthm_data_blocks[0])
    sent_uids = {item["uid"] for item in payload_s["items"]}
    assert "The service crashes during startup with a null configuration." not in {
        item["scored_text"] for item in payload_s["items"]
    }
    assert len(sent_uids) == 14

    sent_guide = build_guide_html("sentiment")
    assert "most messages are neutral" not in sent_guide.lower()
    assert "hedged regret" in sent_guide.lower()
    assert "unfortunately" in sent_guide.lower()
    assert "intended polarity" in sent_guide.lower()
    assert "sarcasm" in sent_guide.lower()
    assert "<summary>Worked examples (15)</summary>" in sent_guide
    assert "<summary>Full rulebook (optional reference)</summary>" in sent_guide
    assert '<details class="guide-acc" open>' not in sent_guide
    for idx in range(1, 13):
        assert f"R{idx}" in sent_guide
    assert "[~name]" in sent_guide
    assert "{color:...}" in sent_guide
    assert "{code}" in sent_guide
    assert "Thanks for the great work, Sunil!" in sent_guide
    assert "technical problem" in sent_guide.lower()
    assert "frustration" in sent_guide.lower()

    link_guide = build_guide_html("links")
    assert (
        "A person wrote it, and their own words discuss this ticket's work or status." in link_guide
    )
    assert "[jira]" in link_guide
    assert "visible subject and body automation markers" in link_guide
    assert "<summary>Worked examples (5)</summary>" in link_guide
    assert "<summary>Full rulebook (optional reference)</summary>" in link_guide
    assert '<details class="guide-acc" open>' not in link_guide
    for idx in range(1, 9):
        assert f"L{idx}" in link_guide
    for tag in REASON_TAGS:
        assert tag in link_guide

    low_num_pat = re.compile(r"\b(?:HADOOP|HDFS|YARN|MAPREDUCE)-\d{1,4}\b")
    assert low_num_pat.findall(html_s) == []
    assert low_num_pat.findall(html_l) == []
    assert "HADOOP-90001" in html_l
    assert "HADOOP-900012" in html_l
    assert "MYHADOOP-90001" in html_l
    assert "HDFS-90204" in html_l

    assert 'data-reason-map="SUBSTANTIVE"' in html_l
    assert 'data-reason-map="OTHER"' in html_l
    assert "I cannot tell from the information provided" in html_l
    for code, _shortcut, plain_lbl, plain_desc in LINK_NO_REASON_DETAILS:
        assert f'data-reason="{code}"' in html_l
        assert f'<span class="reason-card-title">{plain_lbl}</span>' in html_l
        assert f'<span class="reason-card-desc">{plain_desc}</span>' in html_l

    l_parser = _ScriptAndMetaParser()
    l_parser.feed(html_l)
    l_parser.close()
    assert "view-practice" in l_parser.elements_by_id
    payload_l = json.loads(l_parser.sthm_data_blocks[0])
    assert "HDFS-90204" not in {item["ticket_key"] for item in payload_l["items"]}


@pytest.mark.skipif(shutil.which("node") is None, reason="node executable not on PATH")
def test_node_core_js_csv_highlight_notes_resume_and_storage(tmp_path: Path) -> None:
    demo_links = tmp_path / "demo_links.html"
    render_demo_annotator_html("links", out_path=demo_links)
    raw_html = demo_links.read_text(encoding="ascii")
    match = _STHM_CORE_RE.search(raw_html)
    assert match is not None

    core_js_path = tmp_path / "core.js"
    core_js_path.write_text(match.group(1), encoding="utf-8", newline="\n")

    # Tricky rows with 3 duplicate-uid pairs serialized and verified end-to-end
    tricky_rows = [
        {
            "item_id": "LNK-0001",
            "link_id": make_link_id("dup_uid_1", "YARN-6717"),
            "uid": "dup_uid_1",
            "ticket_key": "YARN-6717",
            "ticket_title": "Queue weights",
            "ticket_description_excerpt": "Desc 1",
            "channel": "email",
            "email_subject": 'Re: "Quoted, subject" check',
            "email_body": 'Line A\nLine B, with comma and "quotes"\r\nand caf\u00e9',
            "is_true_link": "true",
            "unsure": "0",
            "reason_code": "SUBSTANTIVE",
            "note": "Keep [CODE] in middle",
        },
        {
            "item_id": "LNK-0002",
            "link_id": make_link_id("dup_uid_1", "MAPREDUCE-6902"),
            "uid": "dup_uid_1",
            "ticket_key": "MAPREDUCE-6902",
            "ticket_title": "Map hints",
            "ticket_description_excerpt": "",
            "channel": "email",
            "email_subject": 'Re: "Quoted, subject" check',
            "email_body": 'Line A\nLine B, with comma and "quotes"\r\nand caf\u00e9',
            "is_true_link": "false",
            "unsure": "0",
            "reason_code": "PASSING",
            "note": "Passing only",
        },
        {
            "item_id": "LNK-0003",
            "link_id": make_link_id("dup_uid_2", "HADOOP-10"),
            "uid": "dup_uid_2",
            "ticket_key": "HADOOP-10",
            "ticket_title": "Title 3",
            "ticket_description_excerpt": "Desc 3",
            "channel": "email",
            "email_subject": "",
            "email_body": "Simple body 2.",
            "is_true_link": "false",
            "unsure": "1",
            "reason_code": "OTHER",
            "note": "",
        },
        {
            "item_id": "LNK-0004",
            "link_id": make_link_id("dup_uid_2", "HADOOP-11"),
            "uid": "dup_uid_2",
            "ticket_key": "HADOOP-11",
            "ticket_title": "Title 4",
            "ticket_description_excerpt": "",
            "channel": "email",
            "email_subject": "",
            "email_body": "Simple body 2.",
            "is_true_link": "false",
            "unsure": "0",
            "reason_code": "BULK",
            "note": "Second half of pair 2",
        },
        {
            "item_id": "LNK-0005",
            "link_id": make_link_id("dup_uid_3", "HDFS-20"),
            "uid": "dup_uid_3",
            "ticket_key": "HDFS-20",
            "ticket_title": "Title 5",
            "ticket_description_excerpt": "",
            "channel": "email",
            "email_subject": "Hijacked subject",
            "email_body": "Unrelated coffee chat.",
            "is_true_link": "false",
            "unsure": "0",
            "reason_code": "HIJACK",
            "note": "",
        },
        {
            "item_id": "LNK-0006",
            "link_id": make_link_id("dup_uid_3", "HDFS-21"),
            "uid": "dup_uid_3",
            "ticket_key": "HDFS-21",
            "ticket_title": "Title 6",
            "ticket_description_excerpt": "",
            "channel": "email",
            "email_subject": "Bot alert",
            "email_body": "Automated report.",
            "is_true_link": "false",
            "unsure": "0",
            "reason_code": "BOT",
            "note": "",
        },
    ]

    py_csv_path = tmp_path / "py_roundtrip.csv"
    with py_csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=list(LINK_AUDIT_WORKSHEET_COLUMNS), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(tricky_rows)
    py_csv_with_bom = py_csv_path.read_text(encoding="utf-8")

    js_runner = tmp_path / "run_checks.js"
    js_runner.write_text(
        """
const assert = require("assert");
const fs = require("fs");
const Core = require(process.argv[2]);
const pyCsv = fs.readFileSync(process.argv[3], "utf8");
const expectedRows = JSON.parse(fs.readFileSync(process.argv[4], "utf8"));
const cols = JSON.parse(fs.readFileSync(process.argv[5], "utf8"));
const noDefReasons = JSON.parse(fs.readFileSync(process.argv[7], "utf8"));

// 1. Parse Python-written UTF-8-BOM CSV cleanly
const parsedFromPy = Core.parseCsv(pyCsv);
assert.deepStrictEqual(parsedFromPy.headers, cols);
assert.strictEqual(parsedFromPy.rows.length, expectedRows.length);
assert.strictEqual(parsedFromPy.rows[0].email_subject, expectedRows[0].email_subject);
assert.strictEqual(parsedFromPy.rows[0].email_body, expectedRows[0].email_body);

// 2. Serialize to strict CRLF RFC 4180 CSV and verify item_id independence
const ds = {
  mode: "links",
  columns: cols,
  reason_tags: Core.LINK_REASON_CODES,
  items: expectedRows
};
const initStates = {};
for (const row of expectedRows) {
  initStates[Core.getRowKey(row, "links")] = Core.extractItemStateFromRow(ds, row);
}
assert.strictEqual(Object.keys(initStates).length, 6);
assert.strictEqual(initStates["LNK-0001"].label, "true");
assert.strictEqual(initStates["LNK-0001"].reason_code, "SUBSTANTIVE");
assert.strictEqual(initStates["LNK-0002"].label, "false");
assert.strictEqual(initStates["LNK-0002"].reason_code, "PASSING");
assert.strictEqual(initStates["LNK-0003"].unsure, "1");
assert.strictEqual(initStates["LNK-0004"].reason_code, "BULK");
const progAll = Core.computeProgress(ds.items, initStates, ds);
assert.strictEqual(progAll.total, 6);
assert.strictEqual(progAll.labeled, 6);
assert.strictEqual(progAll.unsure, 1);

const exportRows = Core.buildExportRows(ds, initStates);
assert.strictEqual(exportRows[0].note, "Keep [CODE] in middle");
assert.strictEqual(exportRows[1].note, "Passing only");
const serialized = Core.serializeCsv(cols, exportRows);
assert.ok(serialized.indexOf("\\r\\n") !== -1);
fs.writeFileSync(process.argv[6], serialized, "utf8");

// 3. Ticket-key highlight boundaries + regex metacharacters + case-insensitive
const h1 = Core.splitTicketMatches(
  "See HADOOP-123, HADOOP-1234, MYHADOOP-123, and hadoop-123:",
  "HADOOP-123"
);
assert.strictEqual(h1.count, 2);
const matchedPieces = h1.segments.filter((s) => s.match).map((s) => s.text);
assert.deepStrictEqual(matchedPieces, ["HADOOP-123", "hadoop-123"]);

const hMeta = Core.splitTicketMatches("Check C++ (PROJ+1.2) vs PROJ+1.20", "PROJ+1.2");
assert.strictEqual(hMeta.count, 1);

// 4. Legacy note tags round-trip preserving non-leading [brackets] and later [BULK]
const n1 = Core.parseNoteTags("[QUOTED] [BULK] free [CODE] then [BULK] end");
assert.deepStrictEqual(n1.tags, ["BULK", "QUOTED"]);
assert.strictEqual(n1.freeText, "free [CODE] then [BULK] end");
assert.strictEqual(
  Core.composeNoteTags(n1.tags, n1.freeText),
  "[BULK] [QUOTED] free [CODE] then [BULK] end"
);
const nPlain = Core.parseNoteTags("Note starting with [CODE] plain");
assert.deepStrictEqual(nPlain.tags, []);
assert.strictEqual(nPlain.freeText, "Note starting with [CODE] plain");

// 5. Bidirectional reason_code matrix in validateLinkDecision, computeProgress, mergeResumeCsv
assert.strictEqual(Core.validateLinkDecision("true", "SUBSTANTIVE", "0").isValid, true);
for (const rc of noDefReasons) {
  assert.strictEqual(Core.validateLinkDecision("false", rc, "0").isValid, true);
}
assert.strictEqual(Core.validateLinkDecision("false", "OTHER", "1").isValid, true);

const invalidCases = [
  ["true", "SUBSTANTIVE", "1"],
  ["true", "BOT", "0"],
  ["true", "OTHER", "1"],
  ["true", "", "0"],
  ["false", "SUBSTANTIVE", "0"],
  ["false", "BULK", "1"],
  ["false", "OTHER", "0"],
  ["false", "", "0"]
];
for (const [lbl, rc, u] of invalidCases) {
  assert.strictEqual(Core.validateLinkDecision(lbl, rc, u).isValid, false);
  const badCsv = "item_id,uid,ticket_key,is_true_link,unsure,reason_code\\n" +
    `LNK-0001,dup_uid_1,YARN-6717,${lbl},${u},${rc}\\n`;
  const badRes = Core.mergeResumeCsv(ds, initStates, badCsv);
  assert.strictEqual(badRes.ok, false);
}

// 6. Resume merge matches by item_id, accepts dup uids, rejects dup item_id
const curStates = {
  "LNK-0001": { label: "false", unsure: "0", reason_code: "BULK", tags: [], note: "" },
  "LNK-0002": { label: "", unsure: "", reason_code: "", tags: [], note: "" },
  "LNK-0003": { label: "", unsure: "", reason_code: "", tags: [], note: "" },
  "LNK-0004": { label: "", unsure: "", reason_code: "", tags: [], note: "" },
  "LNK-0005": { label: "", unsure: "", reason_code: "", tags: [], note: "" },
  "LNK-0006": { label: "", unsure: "", reason_code: "", tags: [], note: "" }
};
const merged = Core.mergeResumeCsv(ds, curStates, serialized);
assert.strictEqual(merged.ok, true);
assert.strictEqual(merged.conflictCount, 1);
assert.strictEqual(merged.filledCount, 5);
assert.strictEqual(merged.fillBlanksStates["LNK-0001"].reason_code, "BULK");
assert.strictEqual(merged.fillBlanksStates["LNK-0002"].reason_code, "PASSING");
assert.strictEqual(merged.useCsvStates["LNK-0001"].reason_code, "SUBSTANTIVE");
assert.strictEqual(merged.useCsvStates["LNK-0001"].note, "Keep [CODE] in middle");

const dupItemCsv = "item_id,uid,ticket_key,is_true_link,unsure,reason_code\\n" +
  "LNK-0001,dup_uid_1,YARN-6717,true,0,SUBSTANTIVE\\n" +
  "LNK-0001,dup_uid_1,YARN-6717,true,0,SUBSTANTIVE\\n";
assert.strictEqual(Core.mergeResumeCsv(ds, curStates, dupItemCsv).ok, false);

const badMerge = Core.mergeResumeCsv(
  ds,
  curStates,
  "item_id,uid,is_true_link,unsure,reason_code\\nLNK-9999,unknown_uid,true,0,SUBSTANTIVE\\n"
);
assert.strictEqual(badMerge.ok, false);

// 7. Throw-safe storage adapter
const throwingStore = Core.createStorageAdapter(function () {
  return {
    getItem: function () { throw new Error("SecurityError"); },
    setItem: function () { throw new Error("QuotaExceededError"); },
    removeItem: function () { throw new Error("SecurityError"); }
  };
});
assert.strictEqual(throwingStore.get("k").ok, false);
assert.strictEqual(throwingStore.set("k", "v").ok, false);
assert.strictEqual(throwingStore.remove("k").ok, false);
const getterThrows = Core.createStorageAdapter(function () { throw new Error("blocked"); });
assert.strictEqual(getterThrows.get("k").ok, false);

// 8. Sentiment anomaly codes round-trip in note column without extra CSV columns
const p1 = Core.parseSentimentNoteCodes("bot preproc extra detail on R5");
assert.deepStrictEqual(p1.codes, ["PREPROC", "BOT"]);
assert.strictEqual(p1.freeText, "extra detail on R5");
assert.strictEqual(
  Core.composeSentimentNoteCodes(p1.codes, p1.freeText),
  "PREPROC BOT extra detail on R5"
);
const p2 = Core.parseSentimentNoteCodes("[LANG]; [PREPROC]: non-english quote");
assert.deepStrictEqual(p2.codes, ["PREPROC", "LANG"]);
assert.strictEqual(p2.freeText, "non-english quote");
const p3 = Core.parseSentimentNoteCodes("Mentioned BOT later in R5 note");
assert.deepStrictEqual(p3.codes, []);
assert.strictEqual(p3.freeText, "Mentioned BOT later in R5 note");

const sentCols = ["item_id", "uid", "channel", "scored_text", "sentiment", "unsure", "note"];
const sentDs = {
  mode: "sentiment",
  columns: sentCols,
  items: [
    {
      item_id: "ANN-0001",
      uid: "u_sent_1",
      channel: "email",
      scored_text: "Log text.",
      sentiment: "neutral",
      unsure: "1",
      note: "BOT PREPROC quoted notice"
    }
  ]
};
const sentState = {
  "ANN-0001": Core.extractItemStateFromRow(sentDs, sentDs.items[0])
};
assert.deepStrictEqual(sentState["ANN-0001"].anomaly_codes, ["PREPROC", "BOT"]);
assert.strictEqual(sentState["ANN-0001"].note, "quoted notice");
const sentExport = Core.buildExportRows(sentDs, sentState);
assert.strictEqual(sentExport[0].note, "PREPROC BOT quoted notice");
const sentCsv = Core.serializeCsv(sentCols, sentExport);
const blankSentState = {
  "ANN-0001": { label: "", unsure: "", reason_code: "", tags: [], anomaly_codes: [], note: "" }
};
const sentMerged = Core.mergeResumeCsv(sentDs, blankSentState, sentCsv);
assert.strictEqual(sentMerged.ok, true);
assert.deepStrictEqual(sentMerged.useCsvStates["ANN-0001"].anomaly_codes, ["PREPROC", "BOT"]);
assert.strictEqual(sentMerged.useCsvStates["ANN-0001"].note, "quoted notice");

// 9. Strict 4-point R11 repair (repairSentimentR11, resume, export) & stamped filename format
const r11Bot = Core.repairSentimentR11({
  label: "negative",
  unsure: "0",
  reason_code: "",
  tags: [],
  anomaly_codes: ["BOT"],
  note: ""
});
assert.strictEqual(r11Bot.changed, true);
assert.strictEqual(r11Bot.state.label, "neutral");

const r11Lang = Core.repairSentimentR11({
  label: "positive",
  unsure: "0",
  reason_code: "",
  tags: [],
  anomaly_codes: ["LANG"],
  note: ""
});
assert.strictEqual(r11Lang.changed, true);
assert.strictEqual(r11Lang.state.unsure, "1");
assert.strictEqual(r11Lang.state.label, "positive");

const r11Clean = Core.repairSentimentR11({
  label: "neutral",
  unsure: "1",
  reason_code: "",
  tags: [],
  anomaly_codes: ["BOT", "LANG"],
  note: ""
});
assert.strictEqual(r11Clean.changed, false);

const mismatchCsv = [
  "item_id,uid,channel,scored_text,sentiment,unsure,note",
  "ANN-0001,u_sent_1,email,Log text.,negative,0,BOT LANG bad flags"
].join("\\n") + "\\n";
const repairedResume = Core.mergeResumeCsv(sentDs, blankSentState, mismatchCsv);
assert.strictEqual(repairedResume.ok, true);
assert.strictEqual(repairedResume.r11RepairedCount, 1);
assert.strictEqual(repairedResume.useCsvStates["ANN-0001"].label, "neutral");
assert.strictEqual(repairedResume.useCsvStates["ANN-0001"].unsure, "1");
assert.strictEqual(repairedResume.fillBlanksStates["ANN-0001"].label, "neutral");
assert.strictEqual(repairedResume.fillBlanksStates["ANN-0001"].unsure, "1");

const dirtyExportStates = {
  "ANN-0001": {
    label: "positive",
    unsure: "0",
    reason_code: "",
    tags: [],
    anomaly_codes: ["BOT", "LANG"],
    note: "extra"
  }
};
const repairedExport = Core.buildExportRows(sentDs, dirtyExportStates);
assert.strictEqual(repairedExport[0].sentiment, "neutral");
assert.strictEqual(repairedExport[0].unsure, "1");
assert.strictEqual(repairedExport[0].note, "LANG BOT extra");

assert.strictEqual(
  Core.formatExportFilename("annotator_a1.csv", false, "9ade37ec8f19", "20261205"),
  "annotator_a1_9ade37ec_20261205.csv"
);
assert.strictEqual(
  Core.formatExportFilename("annotator_a1.csv", true, "9ade37ec8f19", "20261205"),
  "annotator_a1_9ade37ec_20261205_partial.csv"
);
assert.strictEqual(Core.formatExportFilename("worksheet.csv", false), "worksheet.csv");
assert.strictEqual(Core.formatExportFilename("worksheet.csv", true), "worksheet_partial.csv");
console.log("NODE_CORE_OK");
""",
        encoding="utf-8",
        newline="\n",
    )

    expected_json = tmp_path / "expected_rows.json"
    expected_json.write_text(json.dumps(tricky_rows), encoding="utf-8", newline="\n")
    cols_json = tmp_path / "cols.json"
    cols_json.write_text(
        json.dumps(list(LINK_AUDIT_WORKSHEET_COLUMNS)), encoding="utf-8", newline="\n"
    )
    nodef_json = tmp_path / "nodef.json"
    nodef_json.write_text(
        json.dumps(list(LINK_NO_DEFINITE_REASON_CODES)), encoding="utf-8", newline="\n"
    )
    js_csv_out = tmp_path / "js_serialized.csv"

    proc = subprocess.run(
        [
            "node",
            str(js_runner),
            str(core_js_path),
            str(py_csv_path),
            str(expected_json),
            str(cols_json),
            str(js_csv_out),
            str(nodef_json),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed: {proc.stderr}\n{proc.stdout}"
    assert "NODE_CORE_OK" in proc.stdout
    assert len(py_csv_with_bom) > 0

    with js_csv_out.open("r", encoding="utf-8", newline="") as fh:
        roundtrip_rows = list(csv.DictReader(fh))
    assert roundtrip_rows == tricky_rows


def test_annotate_ui_cli_and_error_safety(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sentinel = "SENTINEL_CELL_TEXT_DO_NOT_ECHO"
    csv_path = tmp_path / "sheet.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(BLINDED_WORKSHEET_COLUMNS), lineterminator="\n")
        writer.writeheader()
        writer.writerow(
            {
                "item_id": "A1-0001",
                "uid": "u_cli",
                "channel": "email",
                "scored_text": sentinel,
                "sentiment": "",
                "unsure": "",
                "note": "",
            }
        )

    out_html = tmp_path / "out_ui.html"
    rc = main(
        [
            "annotate",
            "ui",
            "--sheet",
            str(csv_path),
            "--mode",
            "sentiment",
            "--out",
            str(out_html),
            "--root",
            str(tmp_path),
        ]
    )
    assert rc == 0
    cap = capsys.readouterr()
    assert "STHM annotate ui OK" in cap.out
    assert sentinel not in cap.out
    assert sentinel not in cap.err
    assert out_html.is_file()

    demo_out = tmp_path / "demo_cli.html"
    rc_demo = main(
        [
            "annotate",
            "ui",
            "--demo",
            "--mode",
            "links",
            "--out",
            str(demo_out),
            "--root",
            str(tmp_path),
        ]
    )
    assert rc_demo == 0
    assert demo_out.is_file()

    # Missing sheet fails cleanly with exit code 2
    rc_missing = main(
        [
            "annotate",
            "ui",
            "--sheet",
            str(tmp_path / "missing.csv"),
            "--mode",
            "sentiment",
            "--out",
            str(tmp_path / "never.html"),
            "--root",
            str(tmp_path),
        ]
    )
    assert rc_missing == 2

    # Bad label header / malformed sheet fails without echoing cell text
    bad_csv = tmp_path / "bad_sheet.csv"
    bad_csv.write_text(f"uid,scored_text\nu_bad,{sentinel}\n", encoding="utf-8", newline="\n")
    rc_bad = main(
        [
            "annotate",
            "ui",
            "--sheet",
            str(bad_csv),
            "--mode",
            "sentiment",
            "--out",
            str(tmp_path / "never2.html"),
            "--root",
            str(tmp_path),
        ]
    )
    assert rc_bad == 2
    bad_cap = capsys.readouterr()
    assert sentinel not in bad_cap.out
    assert sentinel not in bad_cap.err

    # Invalid mode fails cleanly in CLI parser and Python API without echoing text
    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "annotate",
                "ui",
                "--demo",
                "--mode",
                "invalid_mode",
                "--out",
                str(tmp_path / "never3.html"),
            ]
        )
    assert exc_info.value.code == 2
    with pytest.raises(ValueError, match="Unsupported demo mode"):
        render_demo_annotator_html("invalid_mode", out_path=tmp_path / "never4.html")


def test_src_and_tests_contain_zero_dashes() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    forbidden = ("\u2013", "\u2014", "\u2212")
    for folder in (repo_root / "src", repo_root / "tests"):
        for py_file in folder.rglob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            for ch in forbidden:
                assert ch not in content, f"Forbidden dash U+{ord(ch):04X} found in {py_file}"
