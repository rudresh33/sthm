"""Self-contained offline HTML annotator generator for sentiment and link-audit worksheets."""

from __future__ import annotations

import csv
import hashlib
import html
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sthm.annotate.irr import CLASSES
from sthm.annotate.links import (
    LINK_AUDIT_WORKSHEET_COLUMNS,
    LINK_REASON_CODES,
    make_link_id,
)
from sthm.annotate.sample import BLINDED_WORKSHEET_COLUMNS
from sthm.annotate.ui_assets import CORE_JS, SVG_SPRITE, UI_JS, build_guide_html, build_theme_css
from sthm.scoring.common import atomic_replace

CSP_POLICY: str = (
    "default-src 'none'; "
    "connect-src 'none'; "
    "form-action 'none'; "
    "base-uri 'none'; "
    "img-src data: blob:; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'"
)

REASON_TAGS: tuple[str, ...] = LINK_REASON_CODES
LEGACY_REASON_TAGS: tuple[str, ...] = ("SUBSTANTIVE", "BULK", "QUOTED", "PASSING", "OTHER")
_REASON_SHORTCUTS: dict[str, str] = {
    "SUBSTANTIVE": "S",
    "BOT": "A",
    "KEY": "K",
    "QUOTED": "Q",
    "HIJACK": "H",
    "BULK": "B",
    "PASSING": "P",
    "OTHER": "O",
}

LINK_NO_REASON_DETAILS: tuple[tuple[str, str, str, str], ...] = (
    ("BOT", "A", "Automated notification", "Sent by a bot, build system, or JIRA notice."),
    ("KEY", "K", "Wrong ticket number", "The number does not exactly match this ticket."),
    (
        "QUOTED",
        "Q",
        "Quoted, footer, or bare link only",
        "Appears only in quoted replies, signatures, footers, or a URL line.",
    ),
    (
        "HIJACK",
        "H",
        "Subject only, different topic",
        "Subject mentions the ticket, but the message discusses something else.",
    ),
    (
        "BULK",
        "B",
        "Bulk list of tickets",
        "Appears in a list of 3 or more tickets with no individual discussion.",
    ),
    (
        "PASSING",
        "P",
        "Brief passing mention",
        'Cited only as an example, precedent, or "see also".',
    ),
)

SENTIMENT_ANOMALY_OPTIONS: tuple[tuple[str, str], ...] = (
    ("PREPROC", "Quoted text or signature left in message"),
    ("LANG", "Non-English text"),
    ("BOT", "Automated or bot message"),
)

DATA_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "mode",
        "sheet_name",
        "source_filename",
        "title",
        "dataset_hash",
        "columns",
        "items",
        "is_demo",
        "reason_tags",
        "label_options",
        "default_prefs",
    }
)

DEFAULT_PREFS: dict[str, Any] = {
    "theme": "paper",
    "text_size": "m",
    "typeface": "sans",
    "line_spacing": "roomy",
    "auto_advance": False,
    "rest_reminders": True,
    "guide_pinned": True,
}


def _mix_hex(fg_hex: str, bg_hex: str, alpha: float) -> str:
    fg = fg_hex.lstrip("#")
    bg = bg_hex.lstrip("#")
    rgb = [
        round(int(fg[i : i + 2], 16) * alpha + int(bg[i : i + 2], 16) * (1.0 - alpha))
        for i in (0, 2, 4)
    ]
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _build_theme_tokens() -> dict[str, dict[str, str]]:
    base: dict[str, dict[str, str]] = {
        "paper": {
            "canvas": "#F6F3EE",
            "surface": "#FDFCFA",
            "sunken": "#EFEBE4",
            "ink": "#231F1C",
            "ink2": "#5B544D",
            "muted": "#70685E",
            "accent": "#2E3F73",
            "on_accent": "#FFFFFF",
            "gold": "#A67C1F",
            "neg": "#9A4338",
            "neu": "#4F5B66",
            "pos": "#2F6B4F",
            "warn": "#8A5A00",
            "mark": "#F6E7B8",
            "on_tone": "#FFFFFF",
            "border": "#867F76",
            "hairline": "#DFD9CE",
            "glass": "rgba(253, 252, 250, 0.84)",
            "glass_sheet": "rgba(253, 252, 250, 0.94)",
            "glow": "rgba(46, 63, 115, 0.05)",
            "card_shadow": "0 1px 2px rgba(35, 31, 28, 0.06), 0 12px 32px rgba(35, 31, 28, 0.06)",
            "sel_bg": "rgba(46, 63, 115, 0.14)",
        },
        "linen": {
            "canvas": "#F1E8D8",
            "surface": "#FBF6EC",
            "sunken": "#E9DEC9",
            "ink": "#2E2A24",
            "ink2": "#5E5548",
            "muted": "#655C4E",
            "accent": "#2E3F73",
            "on_accent": "#FFFFFF",
            "gold": "#A67C1F",
            "neg": "#9A4338",
            "neu": "#4F5B66",
            "pos": "#2F6B4F",
            "warn": "#8A5A00",
            "mark": "#F0DCA0",
            "on_tone": "#FFFFFF",
            "border": "#817768",
            "hairline": "#DACDB6",
            "glass": "rgba(251, 246, 236, 0.86)",
            "glass_sheet": "rgba(251, 246, 236, 0.95)",
            "glow": "rgba(46, 63, 115, 0.045)",
            "card_shadow": "0 1px 2px rgba(46, 42, 36, 0.06), 0 12px 30px rgba(46, 42, 36, 0.06)",
            "sel_bg": "rgba(46, 63, 115, 0.14)",
        },
        "dusk": {
            "canvas": "#101216",
            "surface": "#1A1D23",
            "sunken": "#14161B",
            "ink": "#E8E6E1",
            "ink2": "#B9B5AC",
            "muted": "#8F8B83",
            "accent": "#AFC0FF",
            "on_accent": "#101216",
            "gold": "#D9B45F",
            "neg": "#E39A8E",
            "neu": "#AEB9C4",
            "pos": "#8FD0A8",
            "warn": "#E8B65A",
            "mark": "#554516",
            "on_tone": "#101216",
            "border": "#676C78",
            "hairline": "#2A2E38",
            "glass": "rgba(26, 29, 35, 0.86)",
            "glass_sheet": "rgba(26, 29, 35, 0.95)",
            "glow": "rgba(175, 192, 255, 0.055)",
            "card_shadow": "0 0 0 1px rgba(255, 255, 255, 0.05), 0 12px 28px rgba(0, 0, 0, 0.36)",
            "sel_bg": "rgba(175, 192, 255, 0.22)",
        },
    }
    for tok in base.values():
        surf = tok["surface"]
        for tone_key in ("accent", "gold", "neg", "neu", "pos", "warn"):
            tok[f"{tone_key}_tint"] = _mix_hex(tok[tone_key], surf, 0.10)
    return base


THEME_TOKENS: dict[str, dict[str, str]] = _build_theme_tokens()

CONTRAST_PAIRS: tuple[tuple[str, str, float], ...] = (
    ("ink", "surface", 7.0),
    ("ink", "canvas", 7.0),
    ("ink", "sunken", 7.0),
    ("ink", "mark", 7.0),
    ("ink2", "surface", 4.5),
    ("ink2", "canvas", 4.5),
    ("ink2", "sunken", 4.5),
    ("muted", "surface", 4.5),
    ("muted", "canvas", 4.5),
    ("muted", "sunken", 4.5),
    ("accent", "surface", 4.5),
    ("accent", "canvas", 4.5),
    ("accent", "accent_tint", 4.5),
    ("on_accent", "accent", 4.5),
    ("neg", "neg_tint", 4.5),
    ("neu", "neu_tint", 4.5),
    ("pos", "pos_tint", 4.5),
    ("warn", "warn_tint", 4.5),
    ("on_tone", "neg", 4.5),
    ("on_tone", "neu", 4.5),
    ("on_tone", "pos", 4.5),
    ("on_tone", "warn", 4.5),
    ("border", "surface", 3.0),
    ("border", "canvas", 3.0),
    ("border", "sunken", 3.0),
)


def _srgb_channel(channel_int: int) -> float:
    c = channel_int / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.1 relative luminance for a #RRGGBB hex string."""
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.2126 * _srgb_channel(r) + 0.7152 * _srgb_channel(g) + 0.0722 * _srgb_channel(b)


def contrast_ratio(hex_a: str, hex_b: str) -> float:
    """Compute WCAG 2.1 contrast ratio between two #RRGGBB hex colors."""
    lum_a = relative_luminance(hex_a)
    lum_b = relative_luminance(hex_b)
    hi = max(lum_a, lum_b)
    lo = min(lum_a, lum_b)
    return (hi + 0.05) / (lo + 0.05)


def _json_for_html_script(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def _load_worksheet_input(
    source: Path | str | Sequence[Mapping[str, Any]],
    *,
    mode: str,
    allowed_columns: tuple[str, ...],
    required_columns: tuple[str, ...],
    default_filename: str,
) -> tuple[tuple[str, ...], list[dict[str, str]], str]:
    if isinstance(source, (Path, str)):
        csv_path = Path(source)
        if not csv_path.is_file():
            raise FileNotFoundError(f"Worksheet CSV not found: {csv_path}")
        if csv_path.suffix.lower() != ".csv":
            raise ValueError(f"Expected a .csv worksheet file, got {csv_path.suffix!r}")
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            fieldnames = list(reader.fieldnames or [])
            raw_rows = list(reader)
        source_filename = csv_path.name
    else:
        raw_rows = [{str(k): "" if v is None else str(v) for k, v in r.items()} for r in source]
        seen_fields: list[str] = []
        seen_set: set[str] = set()
        for row in raw_rows:
            for k in row:
                if k not in seen_set:
                    seen_set.add(k)
                    seen_fields.append(k)
        fieldnames = seen_fields
        source_filename = default_filename

    if not raw_rows:
        raise ValueError("Worksheet contains zero rows")

    field_set = set(fieldnames)
    missing_req = [col for col in required_columns if col not in field_set]
    if missing_req:
        raise ValueError(f"Worksheet missing required columns: {missing_req}")
    if mode == "links" and "email_body" not in field_set and "scored_text" not in field_set:
        raise ValueError("Worksheet missing required body column ('email_body' or 'scored_text')")

    if mode == "links" and "email_body" not in field_set and "scored_text" in field_set:
        col_order = ["scored_text" if col == "email_body" else col for col in allowed_columns]
        columns = tuple(col for col in col_order if col in field_set)
    else:
        columns = tuple(col for col in allowed_columns if col in field_set)

    has_item_id = "item_id" in columns
    has_link_id = "link_id" in columns
    sanitized_rows: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    for row_idx, raw_row in enumerate(raw_rows):
        uid_val = str(raw_row.get("uid") or "").strip()
        if not uid_val:
            raise ValueError(f"Worksheet row {row_idx} is missing required column 'uid'")

        if has_item_id:
            row_key = str(raw_row.get("item_id") or "").strip()
            key_col_name = "item_id"
        elif has_link_id:
            row_key = str(raw_row.get("link_id") or "").strip()
            key_col_name = "link_id"
        elif mode == "links":
            tkey = str(raw_row.get("ticket_key") or "").strip().upper()
            row_key = f"{uid_val}|{tkey}"
            key_col_name = "uid+ticket_key"
        else:
            row_key = uid_val
            key_col_name = "uid"

        if not row_key:
            raise ValueError(f"Worksheet row {row_idx} is missing required column {key_col_name!r}")
        if row_key in seen_keys:
            raise ValueError(f"Duplicate {key_col_name!r} detected at worksheet row {row_idx}")
        seen_keys.add(row_key)
        sanitized_rows.append(
            {
                col: ("" if raw_row.get(col) is None else str(raw_row.get(col, "")))
                for col in columns
            }
        )
    return columns, sanitized_rows, source_filename


def _render_label_buttons_html(label_options: Sequence[Mapping[str, str]]) -> str:
    cols_cls = "cols-3" if len(label_options) == 3 else "cols-2"
    parts: list[str] = [
        f'<div id="label-group" class="hero-grid {cols_cls}" '
        f'role="radiogroup" aria-label="Primary label">'
    ]
    for idx, opt in enumerate(label_options):
        tabindex = "0" if idx == 0 else "-1"
        val_attr = html.escape(opt["value"], quote=True)
        lbl_txt = html.escape(opt["label"], quote=False)
        sub_txt = html.escape(opt.get("subtitle", ""), quote=False)
        key_txt = html.escape(opt["keycap"], quote=False)
        tone = html.escape(opt["tone"], quote=True)
        icon_id = html.escape(opt["icon"], quote=True)
        reason_map = opt.get("reason_map", "")
        reason_attr = (
            f' data-reason-map="{html.escape(reason_map, quote=True)}"' if reason_map else ""
        )
        sub_html = f'<span class="hero-sub">{sub_txt}</span>' if sub_txt else ""
        parts.append(
            f'<button type="button" class="hero-btn" role="radio" aria-checked="false" '
            f'tabindex="{tabindex}" data-value="{val_attr}" data-tone="{tone}"{reason_attr}>'
            f'<span class="hero-left">'
            f'<span class="hero-icon"><svg class="icon" aria-hidden="true">'
            f'<use href="#{icon_id}"/></svg></span>'
            f'<span class="hero-text"><span class="hero-label">{lbl_txt}</span>'
            f"{sub_html}</span>"
            f"</span>"
            f'<span class="hero-right">'
            f'<span class="hero-check"><svg class="icon" aria-hidden="true">'
            f'<use href="#icon-check"/></svg></span>'
            f'<span class="keycap">{key_txt}</span>'
            f"</span>"
            f"</button>"
        )
    parts.append("</div>")
    return "\n".join(parts)


def _render_reason_pills_html(
    mode: str,
    *,
    has_reason_code: bool,
    has_note: bool,
) -> str:
    if mode != "links":
        return '<div id="reason-tags-row" class="hidden"></div>'
    if has_reason_code:
        cards = [
            '<div id="reason-tags-row" class="reason-panel hidden" '
            'role="group" aria-label="Reason this email is not about this ticket">',
            '<div class="reason-panel-title">'
            "Why is this email not about this ticket? Choose one:</div>",
            '<div class="reason-panel-hint">'
            "If more than one reason fits, pick the first one in this list.</div>",
            '<div class="reason-grid">',
        ]
        for code, kcap, label, desc in LINK_NO_REASON_DETAILS:
            esc_lbl = html.escape(label, quote=False)
            esc_desc = html.escape(desc, quote=False)
            esc_title = html.escape(desc, quote=True)
            cards.append(
                f'<button type="button" class="reason-card pill-reason" aria-pressed="false" '
                f'data-reason="{code}" title="{esc_title}">'
                f'<span class="reason-card-head">'
                f'<span class="reason-card-title">{esc_lbl}</span>'
                f'<span class="keycap">{kcap}</span>'
                f"</span>"
                f'<span class="reason-card-desc">{esc_desc}</span>'
                f"</button>"
            )
        cards.append("</div>")
        cards.append("</div>")
        return "\n".join(cards)
    if has_note:
        pills = [
            '<div id="reason-tags-row" class="secondary-left" '
            'role="group" aria-label="Link reason tags">'
        ]
        for tag in LEGACY_REASON_TAGS:
            kcap = _REASON_SHORTCUTS[tag]
            pills.append(
                f'<button type="button" class="pill pill-reason" aria-pressed="false" '
                f'data-tag="{tag}">'
                f'<span>{tag}</span><span class="keycap">{kcap}</span></button>'
            )
        pills.append("</div>")
        return "\n".join(pills)
    return '<div id="reason-tags-row" class="hidden"></div>'


def _render_sentiment_anomalies_html(mode: str, *, has_note: bool) -> str:
    if mode != "sentiment" or not has_note:
        return ""
    items = [
        '<div id="sentiment-anomaly-group" class="anomaly-group" '
        'role="group" aria-label="Unusual message flags">'
    ]
    for code, label in SENTIMENT_ANOMALY_OPTIONS:
        esc_label = html.escape(label, quote=False)
        items.append(
            f'<label class="anomaly-option">'
            f'<input type="checkbox" class="anomaly-check" data-anomaly="{code}">'
            f"<span>{esc_label}</span>"
            f"</label>"
        )
    items.append("</div>")
    return "\n".join(items)


def _render_shortcuts_rows(mode: str, *, has_reason_code: bool = True) -> str:
    if mode == "sentiment":
        rows = [
            ("Negative", "1"),
            ("Neutral", "2"),
            ("Positive", "3"),
            ("I am not sure about this one", "U"),
            ("Open note / unusual options", "/"),
            ("Previous / Next item", "ArrowLeft / ArrowRight"),
            ("Next unanswered", "Shift+ArrowRight"),
            ("Undo last action", "Z or Ctrl+Z"),
            ("Toggle Guide", "G"),
            ("Worksheet overview", "C"),
            ("Focus mode", "F"),
            ("Cycle theme", "T"),
            ("Open Help", "?"),
        ]
    else:
        reason_rows = (
            [(label, kcap) for _code, kcap, label, _desc in LINK_NO_REASON_DETAILS]
            if has_reason_code
            else [(f"{tag} reason pill", _REASON_SHORTCUTS[tag]) for tag in LEGACY_REASON_TAGS]
        )
        rows = [
            ("Yes, it discusses this ticket", "Y"),
            ("No, not about this ticket", "N"),
            ("I cannot tell from the information provided", "U"),
            *reason_rows,
            ("Open note", "/"),
            ("Previous / Next item", "ArrowLeft / ArrowRight"),
            ("Next unanswered", "Shift+ArrowRight"),
            ("Undo last action", "Z or Ctrl+Z"),
            ("Toggle Guide", "G"),
            ("Worksheet overview", "C"),
            ("Focus mode", "F"),
            ("Cycle theme", "T"),
            ("Open Help", "?"),
        ]
    return "\n".join(
        f"<tr><td>{html.escape(label)}</td>"
        f'<td><span class="keycap">{html.escape(key)}</span></td></tr>'
        for label, key in rows
    )


def _assemble_html(payload: dict[str, Any]) -> str:
    assert frozenset(payload.keys()) == DATA_PAYLOAD_KEYS
    mode = str(payload["mode"])
    columns = set(payload["columns"])
    has_note = "note" in columns
    has_unsure = "unsure" in columns
    has_reason_code = "reason_code" in columns
    page_title = html.escape(str(payload["title"]), quote=False)
    sheet_eyebrow = html.escape(str(payload["sheet_name"]), quote=False)
    css_text = build_theme_css(THEME_TOKENS)
    guide_html = build_guide_html(mode)
    label_buttons_html = _render_label_buttons_html(payload["label_options"])
    reason_pills_html = _render_reason_pills_html(
        mode,
        has_reason_code=has_reason_code,
        has_note=has_note,
    )
    sentiment_anomalies_html = _render_sentiment_anomalies_html(mode, has_note=has_note)
    shortcut_rows_html = _render_shortcuts_rows(mode, has_reason_code=has_reason_code)
    unsure_cls = "pill pill-toggle" if has_unsure else "pill pill-toggle hidden"
    unsure_label = (
        "I cannot tell from the information provided"
        if mode == "links"
        else "I am not sure about this one"
    )
    unsure_reason_attr = ' data-reason-map="OTHER"' if mode == "links" and has_reason_code else ""
    note_btn_cls = "pill" if has_note else "pill hidden"
    canonical_link_reason_block = reason_pills_html if (mode == "links" and has_reason_code) else ""
    legacy_link_reason_block = (
        reason_pills_html if (mode == "links" and not has_reason_code) else ""
    )
    if mode == "sentiment":
        decision_prompt_html = (
            '<p id="decision-prompt" class="decision-prompt">'
            "How would you describe the author's tone?</p>"
            '<p class="decision-helper">Judge only the author\'s own words. '
            "A bug or bad news is not negative. A polite thank-you is not positive.</p>"
        )
    else:
        decision_prompt_html = (
            '<p id="decision-prompt" class="decision-prompt">'
            "Does this email discuss the ticket shown above?</p>"
            '<p class="decision-helper">You are not judging whether the fix is right, '
            "only whether this email actually discusses the ticket.</p>"
        )
    if mode == "sentiment":
        note_hint = (
            "Optional: tick any issue above, or note which rule guided a tricky call (such as R5)."
        )
    elif has_reason_code:
        note_hint = "Optional note for unusual formatting or edge cases (max 140 characters)."
    else:
        note_hint = "Reason pills save automatically; add any extra context if helpful."
    data_json = _json_for_html_script(payload)

    ribbon_segments = "\n".join(
        '<div class="ribbon-seg"><div class="ribbon-fill"></div></div>' for _ in range(10)
    )

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="paper" data-size="m" data-face="sans" data-spacing="roomy">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="Content-Security-Policy" content="{html.escape(CSP_POLICY, quote=True)}">
  <title>{page_title}</title>
  <style>
{css_text}
  </style>
</head>
<body>
  <a class="skip-link" href="#main-card">Skip to message</a>
  {SVG_SPRITE}

  <div id="app-shell">
    <header class="topbar">
      <div class="topbar-inner">
        <div class="brand-group">
          <span class="wordmark">sthm</span>
          <span class="sheet-eyebrow">{sheet_eyebrow}</span>
          <span id="demo-pill" class="pill pill-accent hidden">Demo</span>
        </div>

        <div class="seg-track" role="tablist" aria-label="Filter items">
          <div id="seg-thumb" class="seg-thumb"></div>
          <button type="button" class="seg-btn" role="tab" aria-selected="true"
            data-filter="all">
            <span>All</span><span id="count-all" class="seg-count">0</span>
          </button>
          <button type="button" class="seg-btn" role="tab" aria-selected="false"
            data-filter="unlabeled">
            <span>To do</span><span id="count-unlabeled" class="seg-count">0</span>
          </button>
          <button type="button" class="seg-btn" role="tab" aria-selected="false"
            data-filter="unsure">
            <span>Unsure</span><span id="count-unsure" class="seg-count">0</span>
          </button>
        </div>

        <div class="top-actions">
          <span id="saved-pill" class="pill" aria-live="polite">Saved on this device</span>
          <button type="button" id="display-btn" class="pill" title="Text size and theme">
            <span>Text size</span>
          </button>
          <button type="button" id="guide-btn" class="pill" title="Quick guide (G)">
            <svg class="icon" aria-hidden="true"><use href="#icon-book"/></svg>
            <span>Guide</span>
          </button>
          <button type="button" id="help-btn" class="pill" title="Help and settings (?)">
            <svg class="icon" aria-hidden="true"><use href="#icon-help"/></svg>
            <span>Help</span>
          </button>
          <button type="button" id="export-btn" class="pill pill-primary">
            <svg class="icon" aria-hidden="true"><use href="#icon-download"/></svg>
            <span>Download my answers</span>
          </button>
        </div>
      </div>
    </header>

    <div class="ribbon-wrap">
      <div id="progress-ribbon" class="ribbon" role="progressbar"
        aria-label="Labeling progress" aria-valuemin="0" aria-valuenow="0" aria-valuemax="0">
        {ribbon_segments}
      </div>
      <span id="ribbon-text" class="ribbon-text" aria-live="polite">0 / 0 answered</span>
    </div>

    <div class="banner-stack">
      <div id="storage-banner" class="banner hidden" role="status">
        <span>Auto-save is off in this browser. Download a backup now and then.</span>
        <div class="banner-actions">
          <button type="button" id="storage-download-btn" class="pill">Download backup</button>
        </div>
      </div>

      <div id="tab-banner" class="banner banner-info hidden" role="status">
        <span>Newer progress was saved in another tab for this worksheet.</span>
        <div class="banner-actions">
          <button type="button" id="tab-reload-btn" class="pill pill-accent">Reload latest</button>
          <button type="button" id="tab-dismiss-btn" class="pill">Dismiss</button>
        </div>
      </div>

      <div id="export-warn-banner" class="banner hidden" role="status">
        <span id="export-warn-msg">Some items still need an answer.</span>
        <div class="banner-actions">
          <button type="button" id="export-jump-btn" class="pill">Jump to first unanswered</button>
          <button type="button" id="export-partial-btn" class="pill pill-warn">
            Download partial answers
          </button>
          <button type="button" id="export-warn-dismiss" class="pill pill-ghost">Cancel</button>
        </div>
      </div>

      <div id="rest-banner" class="banner banner-info hidden" role="status">
        <span>Good moment to rest your eyes. Look at something far away for 20 seconds.</span>
        <div class="banner-actions">
          <button type="button" id="rest-keep-btn" class="pill pill-accent">Keep going</button>
          <button type="button" id="rest-later-btn" class="pill">Remind me later</button>
        </div>
      </div>
    </div>

    <main class="workspace">
      <section class="stage">
        <div id="view-welcome" class="panel-card">
          <h1 id="welcome-heading" class="display-title">Welcome.</h1>
          <p id="welcome-sub" class="lead-copy"></p>
          <div class="step-row">
            <span class="pill">1. Read</span>
            <span class="pill">2. Choose</span>
            <span class="pill">3. Saves on this device</span>
          </div>
          <p id="welcome-estimate" class="lead-copy">
            Work at your own pace, for example 20 to 30 items at a time.
            Your progress saves automatically on this device so you can close this tab
            and continue anytime.
          </p>
          <div class="protocol-box">
            <strong>Before you begin:</strong>
            <ul>
              <li>Use your own human judgment (no AI tools).</li>
              <li>Work independently without discussing items with others.</li>
              <li>Do not search online for the original message or ticket.</li>
            </ul>
          </div>
          <p class="lead-copy" style="font-size:13px;">
            Keep using this same browser in one tab.
            When finished, click Download my answers to save your CSV.
          </p>
          <div id="welcome-actions" class="step-row"></div>
        </div>

        <div id="view-practice" class="hidden">
          <div class="practice-head">
            <div class="card-meta-pills">
              <span class="pill pill-accent">Practice (not saved)</span>
              <span id="practice-counter" class="item-counter">Example 1 of 4</span>
            </div>
            <button type="button" id="practice-skip-btn" class="pill">
              Skip to real items
            </button>
          </div>

          <article id="practice-card" class="card practice-card" tabindex="-1">
            <div id="practice-ticket-pin" class="ticket-pin hidden">
              <div class="ticket-pin-head">
                <span class="eyebrow">Ticket being checked</span>
                <span id="practice-ticket-badge" class="pill pill-gold"></span>
              </div>
              <div id="practice-ticket-title" class="ticket-title"></div>
            </div>
            <div id="practice-subject-pin" class="subject-pin hidden">
              <div class="eyebrow">Email subject</div>
              <div id="practice-subject-text" class="subject-text"></div>
            </div>
            <div id="practice-body-header" class="body-eyebrow-bar hidden">
              <div class="eyebrow">Email message</div>
            </div>
            <div class="card-scroll-wrap">
              <div class="card-body">
                <div id="practice-body-text" class="message-inner"></div>
              </div>
            </div>
          </article>

          <div class="action-dock">
            <p id="practice-prompt" class="decision-prompt"></p>
            <div id="practice-actions" class="hero-grid cols-2"></div>
            <div id="practice-reasons" class="reason-panel hidden"></div>
            <div id="practice-feedback" class="banner banner-info hidden" role="status"
              style="margin-top:12px;">
              <span id="practice-feedback-text"></span>
              <div class="banner-actions">
                <button type="button" id="practice-next-btn" class="pill pill-primary">
                  Next example
                </button>
              </div>
            </div>
          </div>
        </div>

        <div id="view-labeling" class="hidden">
          <div id="empty-filter-box" class="panel-card hidden">
            <h2 class="display-title" style="font-size:24px;">Nothing in this filter.</h2>
            <p class="lead-copy">No items match the current view.</p>
            <button type="button" id="empty-reset-btn" class="pill pill-primary">
              Show all items
            </button>
          </div>

          <div id="active-card-box">
            <div class="card-meta-row">
              <div id="card-meta-pills" class="card-meta-pills"></div>
              <span id="item-counter" class="item-counter">Message 1 of 1</span>
            </div>

            <article id="main-card" class="card" tabindex="-1">
              <div id="ticket-context-pin" class="ticket-pin hidden">
                <div class="ticket-pin-head">
                  <span class="eyebrow">Ticket being checked</span>
                  <span id="ticket-key-badge" class="pill pill-gold"></span>
                </div>
                <div id="ticket-title" class="ticket-title"></div>
                <div id="ticket-desc" class="ticket-desc"></div>
              </div>
              <div id="subject-pin" class="subject-pin hidden">
                <div class="eyebrow">Email subject</div>
                <div id="subject-text" class="subject-text"></div>
              </div>
              <div id="email-body-pin" class="body-eyebrow-bar hidden">
                <div class="eyebrow">Email message</div>
              </div>
              <div id="card-scroll-wrap" class="card-scroll-wrap">
                <div id="card-body" class="card-body">
                  <div id="message-inner" class="message-inner"></div>
                </div>
                <div class="scroll-fade-top" aria-hidden="true"></div>
                <div class="scroll-fade-bottom" aria-hidden="true"></div>
              </div>
              <div id="auto-sweep" class="auto-sweep" aria-hidden="true"></div>
            </article>

            <div class="action-dock">
              {decision_prompt_html}
              {label_buttons_html}
              <div id="bot-lock-hint" class="inline-lock-hint hidden" role="status">
                Bot messages are always Neutral (R11)
              </div>
              {canonical_link_reason_block}

              <div class="secondary-bar">
                <div class="secondary-left">
                  <button type="button" id="unsure-btn" class="{unsure_cls}"
                    aria-pressed="false"{unsure_reason_attr}>
                    <svg class="icon" aria-hidden="true"><use href="#icon-flag"/></svg>
                    <span>{unsure_label}</span>
                    <span class="keycap">U</span>
                  </button>
                  <span id="lang-lock-hint" class="inline-lock-hint inline-lock-chip hidden"
                    role="status">Set automatically for non-English text</span>
                  {legacy_link_reason_block}
                  <button type="button" id="note-toggle-btn" class="{note_btn_cls}">
                    <svg class="icon" aria-hidden="true"><use href="#icon-note"/></svg>
                    <span id="note-toggle-label">Something looks unusual?</span>
                    <span class="keycap">/</span>
                  </button>
                </div>

                <div class="secondary-nav">
                  <button type="button" id="prev-btn" class="pill">
                    <svg class="icon" aria-hidden="true"><use href="#icon-prev"/></svg>
                    <span>Previous</span>
                  </button>
                  <button type="button" id="next-btn" class="pill">
                    <span>Next item</span>
                    <svg class="icon" aria-hidden="true"><use href="#icon-next"/></svg>
                  </button>
                  <button type="button" id="next-unlabeled-btn" class="pill pill-accent">
                    <span>Next unanswered</span>
                  </button>
                </div>
              </div>

              <div id="note-drawer" class="note-drawer hidden">
                {sentiment_anomalies_html}
                <label class="sr-only" for="note-input">Optional annotation note</label>
                <textarea id="note-input" class="note-input" maxlength="140"
                  placeholder="Optional note (max 140 chars; Esc for shortcuts)"></textarea>
                <div class="note-hint">
                  <span>{note_hint}</span>
                  <span id="note-count">0 / 140</span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div id="view-finish" class="panel-card hidden">
          <h1 id="finish-heading" class="display-title">All answered.</h1>
          <div class="gold-rule" aria-hidden="true"></div>
          <div id="finish-pills" class="step-row"></div>
          <p class="lead-copy">
            Download your answers below, then attach and return the downloaded file
            to whoever shared this worksheet with you.
          </p>
          <div class="step-row">
            <button type="button" id="finish-download-btn" class="pill pill-primary">
              <svg class="icon" aria-hidden="true"><use href="#icon-download"/></svg>
              <span>Download my answers</span>
            </button>
            <button type="button" id="finish-review-btn" class="pill">Review answers</button>
          </div>
        </div>
      </section>

      <aside id="guide-rail" class="guide-rail" aria-label="Quick codebook guide">
        <div class="guide-head">
          <h2 class="guide-title">Quick Guide</h2>
          <button type="button" id="rail-close-btn" class="pill pill-ghost" aria-label="Hide guide">
            <svg class="icon" aria-hidden="true"><use href="#icon-close"/></svg>
          </button>
        </div>
        <div id="guide-rail-body">{guide_html}</div>
      </aside>
    </main>
  </div>

  <!-- Sheets -->
  <div id="sheet-display" class="backdrop hidden"
    role="dialog" aria-modal="true" aria-labelledby="display-title">
    <div class="sheet">
      <div class="sheet-head">
        <h2 id="display-title" class="sheet-title">Text size</h2>
        <button type="button" class="pill" data-close-sheet="true" aria-label="Close text size">
          <svg class="icon" aria-hidden="true"><use href="#icon-close"/></svg>
        </button>
      </div>
      <div class="setting-group">
        <span class="setting-label">Text size</span>
        <div class="option-row">
          <button type="button" class="pill" data-pref="text_size" data-opt="s">S</button>
          <button type="button" class="pill" data-pref="text_size" data-opt="m">M</button>
          <button type="button" class="pill" data-pref="text_size" data-opt="l">L</button>
          <button type="button" class="pill" data-pref="text_size" data-opt="xl">XL</button>
        </div>
      </div>
      <div class="setting-group">
        <span class="setting-label">Theme</span>
        <div class="option-row">
          <button type="button" class="pill" data-pref="theme" data-opt="paper">Paper</button>
          <button type="button" class="pill" data-pref="theme" data-opt="linen">Linen</button>
          <button type="button" class="pill" data-pref="theme" data-opt="dusk">Dusk</button>
          <button type="button" class="pill" data-pref="theme" data-opt="auto">Auto</button>
        </div>
      </div>
      <div class="option-row">
        <button type="button" id="more-settings-btn" class="pill pill-accent">
          More settings
        </button>
      </div>
    </div>
  </div>

  <div id="sheet-guide" class="backdrop hidden"
    role="dialog" aria-modal="true" aria-labelledby="guide-sheet-title">
    <div class="sheet">
      <div class="sheet-head">
        <h2 id="guide-sheet-title" class="sheet-title">Quick Guide</h2>
        <button type="button" class="pill" data-close-sheet="true" aria-label="Close guide sheet">
          <svg class="icon" aria-hidden="true"><use href="#icon-close"/></svg>
        </button>
      </div>
      <div id="guide-sheet-body"></div>
    </div>
  </div>

  <div id="sheet-constellation" class="backdrop hidden"
    role="dialog" aria-modal="true" aria-labelledby="constellation-title">
    <div class="sheet">
      <div class="sheet-head">
        <h2 id="constellation-title" class="sheet-title">Worksheet overview</h2>
        <button type="button" class="pill" data-close-sheet="true" aria-label="Close overview">
          <svg class="icon" aria-hidden="true"><use href="#icon-close"/></svg>
        </button>
      </div>
      <p style="margin:0;font-size:13px;color:var(--ink2);">
        Lit dot = answered, ring = unsure, halo = current item. Click any dot to open it.
      </p>
      <div id="constellation-grid" class="constellation-grid"></div>
    </div>
  </div>

  <div id="sheet-help" class="backdrop hidden"
    role="dialog" aria-modal="true" aria-labelledby="help-title">
    <div class="sheet">
      <div class="sheet-head">
        <h2 id="help-title" class="sheet-title">Help &amp; Settings</h2>
        <button type="button" class="pill" data-close-sheet="true" aria-label="Close help">
          <svg class="icon" aria-hidden="true"><use href="#icon-close"/></svg>
        </button>
      </div>
      <div class="setting-group">
        <span class="setting-label">Navigation &amp; practice</span>
        <div class="option-row">
          <button type="button" id="help-overview-btn" class="pill">
            <svg class="icon" aria-hidden="true"><use href="#icon-grid"/></svg>
            <span>Worksheet overview</span>
          </button>
          <button type="button" id="help-practice-btn" class="pill">
            Try 4 quick practice examples
          </button>
          <button type="button" id="show-welcome-btn" class="pill">Show welcome screen</button>
        </div>
      </div>
      <div class="setting-group">
        <span class="setting-label">Theme</span>
        <div class="option-row">
          <button type="button" class="pill" data-pref="theme" data-opt="paper">Paper</button>
          <button type="button" class="pill" data-pref="theme" data-opt="linen">Linen</button>
          <button type="button" class="pill" data-pref="theme" data-opt="dusk">Dusk</button>
          <button type="button" class="pill" data-pref="theme" data-opt="auto">Auto</button>
        </div>
      </div>
      <div class="setting-group">
        <span class="setting-label">Text size</span>
        <div class="option-row">
          <button type="button" class="pill" data-pref="text_size" data-opt="s">S</button>
          <button type="button" class="pill" data-pref="text_size" data-opt="m">M</button>
          <button type="button" class="pill" data-pref="text_size" data-opt="l">L</button>
          <button type="button" class="pill" data-pref="text_size" data-opt="xl">XL</button>
        </div>
      </div>
      <div class="setting-group">
        <span class="setting-label">Typeface</span>
        <div class="option-row">
          <button type="button" class="pill" data-pref="typeface" data-opt="sans">Sans</button>
          <button type="button" class="pill" data-pref="typeface" data-opt="serif">Serif</button>
          <button type="button" class="pill" data-pref="typeface" data-opt="mono">Mono</button>
        </div>
      </div>
      <div class="setting-group">
        <span class="setting-label">Line spacing</span>
        <div class="option-row">
          <button type="button" class="pill" data-pref="line_spacing" data-opt="cozy">Cozy</button>
          <button type="button" class="pill" data-pref="line_spacing" data-opt="roomy">
            Roomy
          </button>
        </div>
      </div>
      <div class="toggle-row">
        <div>
          <div style="font-weight:600;font-size:13px;">Gentle auto-advance</div>
          <div style="font-size:12px;color:var(--muted);">
            Move to next unanswered 700ms after answering
          </div>
        </div>
        <button type="button" id="pref-auto-advance" class="pill"
          aria-pressed="false">Off</button>
      </div>
      <div class="toggle-row">
        <div>
          <div style="font-weight:600;font-size:13px;">Rest reminders</div>
          <div style="font-size:12px;color:var(--muted);">Gentle nudge after 20 minutes</div>
        </div>
        <button type="button" id="pref-rest-reminders" class="pill pill-primary"
          aria-pressed="true">On</button>
      </div>
      <div class="setting-group">
        <span class="setting-label">Resume from CSV</span>
        <p style="margin:0;font-size:13px;color:var(--ink2);">
          Load a partially completed CSV matching this worksheet to continue where you left off.
        </p>
        <input type="file" id="resume-file-input" accept=".csv,text/csv" class="hidden">
        <div class="option-row">
          <button type="button" id="resume-trigger-btn" class="pill pill-accent">
            Load CSV to resume
          </button>
        </div>
        <div id="resume-error" class="banner hidden" role="status"></div>
      </div>
      <details class="guide-acc">
        <summary>Keyboard shortcuts (optional)</summary>
        <table class="shortcut-table" style="margin-top:8px;">
          <tbody>{shortcut_rows_html}</tbody>
        </table>
      </details>
    </div>
  </div>

  <div id="sheet-conflict" class="backdrop hidden"
    role="dialog" aria-modal="true" aria-labelledby="conflict-title">
    <div class="sheet">
      <div class="sheet-head">
        <h2 id="conflict-title" class="sheet-title">Resolve CSV Differences</h2>
        <button type="button" class="pill" data-close-sheet="true"
          aria-label="Close conflict sheet">
          <svg class="icon" aria-hidden="true"><use href="#icon-close"/></svg>
        </button>
      </div>
      <p id="conflict-summary" style="margin:0;font-size:14px;color:var(--ink2);"></p>
      <div class="option-row">
        <button type="button" id="conflict-use-csv" class="pill pill-primary">Use CSV</button>
        <button type="button" id="conflict-keep-browser" class="pill">Keep this browser</button>
        <button type="button" id="conflict-cancel" class="pill pill-ghost">Cancel</button>
      </div>
    </div>
  </div>

  <div id="toast-region" class="toast-region" role="status" aria-live="polite"></div>

  <script type="application/json" id="sthm-data">{data_json}</script>
  <script id="sthm-core">
{CORE_JS}
  </script>
  <script id="sthm-ui">
{UI_JS}
  </script>
</body>
</html>
"""


def _render_annotator_html(
    source: Path | str | Sequence[Mapping[str, Any]],
    *,
    mode: str,
    out_path: Path | str,
    sheet_name: str,
    title: str | None = None,
    source_filename: str | None = None,
    is_demo: bool = False,
) -> dict[str, Any]:
    if mode not in ("sentiment", "links"):
        raise ValueError(f"Unsupported annotator mode {mode!r}; expected 'sentiment' or 'links'")
    if not sheet_name.strip():
        raise ValueError("sheet_name must be a non-empty string")

    if mode == "sentiment":
        allowed_cols = BLINDED_WORKSHEET_COLUMNS
        required_cols = ("uid", "scored_text", "sentiment")
        default_fname = f"{sheet_name}.csv"
        label_options = [
            {
                "value": CLASSES[0],
                "label": "Negative",
                "subtitle": "Clear frustration, annoyance, or a personal jab",
                "keycap": "1",
                "tone": "neg",
                "icon": "icon-neg",
            },
            {
                "value": CLASSES[1],
                "label": "Neutral",
                "subtitle": "Facts, bugs, routine thanks, LGTM, or calm disagreement",
                "keycap": "2",
                "tone": "neu",
                "icon": "icon-neu",
            },
            {
                "value": CLASSES[2],
                "label": "Positive",
                "subtitle": "Strong praise, celebration, or relief",
                "keycap": "3",
                "tone": "pos",
                "icon": "icon-pos",
            },
        ]
        reason_tags: list[str] = []
    else:
        allowed_cols = LINK_AUDIT_WORKSHEET_COLUMNS
        required_cols = ("uid", "ticket_key", "is_true_link")
        default_fname = f"{sheet_name}.csv"
        label_options = [
            {
                "value": "true",
                "label": "Yes, it discusses this ticket",
                "subtitle": (
                    "A person wrote it, and their own words discuss this ticket's work or status."
                ),
                "keycap": "Y",
                "tone": "pos",
                "icon": "icon-check",
                "reason_map": "SUBSTANTIVE",
            },
            {
                "value": "false",
                "label": "No, not about this ticket",
                "subtitle": "The ticket number is incidental, quoted, automated, or unrelated.",
                "keycap": "N",
                "tone": "neg",
                "icon": "icon-cross",
            },
        ]

    columns, items, detected_filename = _load_worksheet_input(
        source,
        mode=mode,
        allowed_columns=allowed_cols,
        required_columns=required_cols,
        default_filename=default_fname,
    )
    if mode == "sentiment":
        reason_tags = []
    elif "reason_code" in columns:
        reason_tags = list(LINK_REASON_CODES)
    else:
        reason_tags = list(LEGACY_REASON_TAGS)
    resolved_filename = source_filename or detected_filename
    resolved_title = title or f"sthm - {sheet_name}"

    canonical_bytes = json.dumps(
        {"mode": mode, "columns": list(columns), "items": items},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    dataset_hash = hashlib.sha256(canonical_bytes).hexdigest()[:12]

    payload: dict[str, Any] = {
        "schema_version": 1,
        "mode": mode,
        "sheet_name": sheet_name,
        "source_filename": resolved_filename,
        "title": resolved_title,
        "dataset_hash": dataset_hash,
        "columns": list(columns),
        "items": items,
        "is_demo": bool(is_demo),
        "reason_tags": reason_tags,
        "label_options": label_options,
        "default_prefs": dict(DEFAULT_PREFS),
    }

    html_doc = _assemble_html(payload)
    if not html_doc.isascii():
        raise ValueError("Generated annotator HTML must be pure 7-bit ASCII")

    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = out_file.with_name(out_file.name + ".tmp")
    with tmp_file.open("w", encoding="ascii", newline="\n") as fh:
        fh.write(html_doc)
    atomic_replace(tmp_file, out_file)

    return {
        "out_path": str(out_file),
        "mode": mode,
        "sheet_name": sheet_name,
        "n_items": len(items),
        "dataset_hash": dataset_hash,
        "is_demo": bool(is_demo),
    }


def render_sentiment_annotator_html(
    source: Path | str | Sequence[Mapping[str, Any]],
    *,
    out_path: Path | str,
    sheet_name: str,
    title: str | None = None,
    source_filename: str | None = None,
    is_demo: bool = False,
) -> dict[str, Any]:
    """Build a standalone offline HTML app for a blinded sentiment worksheet."""
    return _render_annotator_html(
        source,
        mode="sentiment",
        out_path=out_path,
        sheet_name=sheet_name,
        title=title,
        source_filename=source_filename,
        is_demo=is_demo,
    )


def render_link_annotator_html(
    source: Path | str | Sequence[Mapping[str, Any]],
    *,
    out_path: Path | str,
    sheet_name: str,
    title: str | None = None,
    source_filename: str | None = None,
    is_demo: bool = False,
) -> dict[str, Any]:
    """Build a standalone offline HTML app for a blinded link-audit worksheet."""
    return _render_annotator_html(
        source,
        mode="links",
        out_path=out_path,
        sheet_name=sheet_name,
        title=title,
        source_filename=source_filename,
        is_demo=is_demo,
    )


def build_demo_sentiment_rows() -> list[dict[str, str]]:
    """Build a synthetic sentiment worksheet exercising UI edge cases."""
    long_lines = "\n".join(
        f"Log line {idx:02d}: block verification step completed cleanly in worker pool."
        for idx in range(1, 63)
    )
    unbroken = "https://issues.example.org/browse/HADOOP-90001?" + ("token=" + "a" * 160)
    rows_raw = [
        (
            "jira_comment",
            "Yetus reports -1 overall: -1 unit timed out after 600s. Re-triggering build.",
        ),
        (
            "email",
            "Very frustrating to debug on startup\u2014the parser drops errors\u2013see \U0001f642."
            + "\r\nLine 2\u2028Line 3 literally escaped: </script><!-- probe &amp; verify -->",
        ),
        (
            "jira_comment",
            "Excellent work on this cleanup! Huge relief to have the deadlock isolated cleanly.",
        ),
        ("email", f"Long log snippet below for review:\n{long_lines}"),
        (
            "jira_comment",
            "Code snippet mentions fetch(url) plus train and val helpers:\n[CODE]\n"
            "function loadBatch(train, val) { return fetch('/api/example'); }\n[/CODE]",
        ),
        ("email", f"Very long unbroken URL stays inert plain text:\n{unbroken}"),
        ("jira_comment", "-1 on locking across RPC. Please move the network call outside."),
        ("email", "Thanks for checking the edge case, LGTM!"),
        ("jira_comment", "Great, another flaky check failure on a docs-only patch. Love that."),
        ("email", "[CODE]\njava.io.IOException: Pipeline interrupted at DataStreamer.run\n[/CODE]"),
        ("jira_comment", "Caf\u00e9 benchmark na\u00efve baseline ran cleanly with zero retries."),
        ("email", "Did you even read the previous review? Same style issues three times now."),
        ("jira_comment", "Unfortunately backporting requires a manual step in release docs."),
        ("email", "Uploaded patch v4, rebased cleanly onto branch head."),
    ]
    out: list[dict[str, str]] = []
    for idx, (channel, text) in enumerate(rows_raw, start=1):
        out.append(
            {
                "item_id": f"DEMO-S-{idx:04d}",
                "uid": f"demo_sent_{idx:04d}",
                "channel": channel,
                "scored_text": text,
                "sentiment": "",
                "unsure": "",
                "note": "",
            }
        )
    return out


def build_demo_link_rows() -> list[dict[str, str]]:
    """Build a synthetic canonical link-audit worksheet with duplicate-UID pairs."""
    rows_raw = [
        (
            "demo_link_pair_1",
            "YARN-96717",
            "Make capacity scheduler leaf queue weight scaling explicit",
            "Users configure relative queue weights without clear documentation on "
            "effective min/max limits across nested partitions.",
            "email",
            "Re: [DISCUSS] Scheduler weights for YARN-96717 and MAPREDUCE-96902",
            "In YARN-96717 we updated leaf queue scaling so partition percentages stay "
            "monotonic under load.\n"
            "Briefly touched MAPREDUCE-96902 as background for job prioritization.",
        ),
        (
            "demo_link_pair_1",
            "MAPREDUCE-96902",
            "Expose map task priority hints in JobConf",
            "Allow applications to pass integer priority hints to MRAppMaster.",
            "email",
            "Re: [DISCUSS] Scheduler weights for YARN-96717 and MAPREDUCE-96902",
            "In YARN-96717 we updated leaf queue scaling so partition percentages stay "
            "monotonic under load.\n"
            "Briefly touched MAPREDUCE-96902 as background for job prioritization.",
        ),
        (
            "demo_link_pair_2",
            "HADOOP-90001",
            "Reduce lock hold time inside Configuration reload",
            "Hold reader lock only when swapping parsed property tables in memory.",
            "email",
            "Re: HADOOP-90001 lock contention benchmark on 200 threads",
            "Benchmarked the v2 patch on HADOOP-90001 and latency dropped cleanly.\n"
            "Do not confuse with HADOOP-900012 or MYHADOOP-90001 in related notes.",
        ),
        (
            "demo_link_pair_2",
            "HADOOP-90002",
            "Add reload metric counter for Configuration updates",
            None,
            "email",
            "Re: HADOOP-90001 lock contention benchmark on 200 threads",
            "Benchmarked the v2 patch on HADOOP-90001 and latency dropped cleanly.\n"
            "We saw a related counter issue in HADOOP-90002 last year as precedent.",
        ),
        (
            "demo_link_pair_3",
            "HDFS-90321",
            "Fix DataNode block scanner checksum log throttle",
            "Limit noisy warn logs when scanning slow spinning disks.",
            "email",
            "Re: HDFS-90321 checksum failure",
            "Community meetup shifts to Thursday\u2014please reply with dietary notes.\r\n"
            "Literal </script> <!-- safe --> &amp; escaped properly.",
        ),
        (
            "demo_link_pair_3",
            "YARN-90789",
            "Avoid RM state-store double write on recovery",
            "Skip redundant znode update during standby failover.",
            "email",
            "Re: HDFS-90321 checksum failure",
            "Included issues in RC summary: HDFS-90101, MAPREDUCE-90202, YARN-90789, YARN-90790.",
        ),
        (
            "demo_link_single_4",
            "HADOOP-90456",
            "Improve retry backoff logging in RPC client",
            "Log elapsed wait interval cleanly at debug level.",
            "email",
            "",
            "No subject line above. Saw a similar symptom in hadoop-90456: worth comparing.\n"
            "See https://issues.example.org/browse/HADOOP-90456 and fetch(docs) helper.",
        ),
        (
            "demo_link_single_5",
            "HADOOP-90900",
            "Adjust socket buffer alignment in IPC server",
            "Reduce GC pressure for medium-sized RPC payloads.",
            "email",
            "Pipeline metrics discussion for train and val windows",
            "\n".join(f"Line {i:02d}: normal status note." for i in range(1, 58))
            + "\nLate mention of HADOOP-90900 with a concrete buffer patch proposal.",
        ),
        (
            "demo_link_single_6",
            "MAPREDUCE-90444",
            "Harden shuffle fetcher timeout calculation",
            "Clamp read timeout lower bound to five seconds.",
            "email",
            "Follow-up on MAPREDUCE-90444 shuffle retry",
            "Tested patch v3 on MAPREDUCE-90444; retry storm is resolved when timeout >= 5s.",
        ),
        (
            "demo_link_single_7",
            "YARN-90888",
            "Cap fair scheduler weight ratio across leaf queues",
            "Prevent single queue starvation when weights span orders of magnitude.",
            "email",
            "Clarification on YARN-90888 fair scheduler weights",
            "Can we cap weight ratios in YARN-90888 before cutting the next release?",
        ),
    ]
    out: list[dict[str, str]] = []
    for idx, (uid, tkey, title, desc, channel, subj, body) in enumerate(rows_raw, start=1):
        out.append(
            {
                "item_id": f"DEMO-L-{idx:04d}",
                "link_id": make_link_id(uid, tkey),
                "uid": uid,
                "ticket_key": tkey,
                "ticket_title": title,
                "ticket_description_excerpt": "" if desc is None else desc,
                "channel": channel,
                "email_subject": subj,
                "email_body": body,
                "is_true_link": "",
                "unsure": "",
                "reason_code": "",
                "note": "",
            }
        )
    return out


def render_demo_annotator_html(
    mode: str,
    *,
    out_path: Path | str,
    title: str | None = None,
) -> dict[str, Any]:
    """Render an offline synthetic demo HTML annotator app."""
    if mode == "sentiment":
        return render_sentiment_annotator_html(
            build_demo_sentiment_rows(),
            out_path=out_path,
            sheet_name="demo_sentiment",
            title=title or "sthm - Demo Sentiment",
            source_filename="demo_sentiment.csv",
            is_demo=True,
        )
    if mode == "links":
        return render_link_annotator_html(
            build_demo_link_rows(),
            out_path=out_path,
            sheet_name="demo_links",
            title=title or "sthm - Demo Link Audit",
            source_filename="demo_links.csv",
            is_demo=True,
        )
    raise ValueError(f"Unsupported demo mode {mode!r}; expected 'sentiment' or 'links'")
