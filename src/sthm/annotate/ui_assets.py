"""Static CSS, SVG sprite, pure core JS, UI controller JS, and Quick Guide assets."""

from __future__ import annotations

from collections.abc import Mapping


def build_theme_css(themes: Mapping[str, Mapping[str, str]]) -> str:
    """Emit CSS custom properties for Paper, Linen, Dusk, and Auto themes plus full stylesheet."""
    lines: list[str] = []

    def _emit_vars(selector: str, tok: Mapping[str, str], indent: str = "") -> None:
        lines.append(f"{indent}{selector} {{")
        ordered_keys = (
            "canvas",
            "surface",
            "sunken",
            "ink",
            "ink2",
            "muted",
            "accent",
            "on_accent",
            "gold",
            "neg",
            "neu",
            "pos",
            "warn",
            "mark",
            "on_tone",
            "border",
            "hairline",
            "accent_tint",
            "gold_tint",
            "neg_tint",
            "neu_tint",
            "pos_tint",
            "warn_tint",
            "glass",
            "glass_sheet",
            "glow",
            "card_shadow",
            "sel_bg",
        )
        for key in ordered_keys:
            css_name = key.replace("_", "-")
            lines.append(f"{indent}  --{css_name}: {tok[key]};")
        lines.append(f"{indent}}}")

    _emit_vars(':root, [data-theme="paper"], [data-theme="auto"]', themes["paper"])
    _emit_vars('[data-theme="linen"]', themes["linen"])
    _emit_vars('[data-theme="dusk"]', themes["dusk"])
    lines.append("@media (prefers-color-scheme: dark) {")
    _emit_vars('[data-theme="auto"]', themes["dusk"], indent="  ")
    lines.append("}")

    return "\n".join(lines) + "\n" + BASE_CSS


BASE_CSS = r"""
:root {
  --font-serif: "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif;
  --font-sans: ui-sans-serif, "Segoe UI Variable Text", "Segoe UI", system-ui,
    -apple-system, Roboto, "Helvetica Neue", Arial, sans-serif;
  --font-mono: ui-monospace, "Cascadia Code", Consolas, "SF Mono", Menlo, monospace;
  --ease: cubic-bezier(0.22, 1, 0.36, 1);
  --dur-fast: 120ms;
  --dur-mid: 200ms;
  --dur-slow: 360ms;
  --msg-size: 17px;
  --msg-lh: 1.65;
  --msg-font: var(--font-sans);
  --topbar-h: 60px;
}

[data-size="s"] { --msg-size: 15px; }
[data-size="m"] { --msg-size: 17px; }
[data-size="l"] { --msg-size: 19px; }
[data-size="xl"] { --msg-size: 22px; }
[data-spacing="cozy"] { --msg-lh: 1.5; }
[data-spacing="roomy"] { --msg-lh: 1.65; }
[data-face="sans"] { --msg-font: var(--font-sans); }
[data-face="serif"] { --msg-font: var(--font-serif); }
[data-face="mono"] { --msg-font: var(--font-mono); }

*, *::before, *::after { box-sizing: border-box; }

html {
  font-size: 16px;
  -webkit-text-size-adjust: 100%;
  accent-color: var(--accent);
}

body {
  margin: 0;
  min-height: 100vh;
  min-height: 100dvh;
  background-color: var(--canvas);
  background-image: radial-gradient(ellipse 900px 340px at 50% -60px, var(--glow), transparent 72%);
  background-repeat: no-repeat;
  color: var(--ink);
  font-family: var(--font-sans);
  font-size: 14px;
  line-height: 1.5;
  caret-color: var(--accent);
  overflow-x: hidden;
  transition: background-color var(--dur-mid) var(--ease), color var(--dur-mid) var(--ease);
}

::selection {
  background: var(--sel-bg);
  color: var(--ink);
}

::-webkit-scrollbar { width: 8px; height: 8px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb {
  background: var(--hairline);
  border-radius: 999px;
}
::-webkit-scrollbar-thumb:hover { background: var(--muted); }

:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

button, input, textarea {
  font-family: inherit;
  color: inherit;
  touch-action: manipulation;
}

button { cursor: pointer; }

.sprite-defs {
  position: absolute;
  width: 0;
  height: 0;
  overflow: hidden;
  pointer-events: none;
}

.icon {
  width: 16px;
  height: 16px;
  display: inline-block;
  flex-shrink: 0;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.hero-icon .icon {
  width: 20px;
  height: 20px;
}

.skip-link {
  position: absolute;
  left: -9999px;
  top: 8px;
  background: var(--accent);
  color: var(--on-accent);
  padding: 8px 16px;
  border-radius: 999px;
  font-weight: 600;
  font-size: 13px;
  z-index: 200;
  text-decoration: none;
}
.skip-link:focus { left: 16px; }

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

.hidden { display: none !important; }

/* Top bar */
.topbar {
  position: sticky;
  top: 0;
  z-index: 40;
  background: var(--surface);
  border-bottom: 1px solid var(--hairline);
  transition: opacity var(--dur-slow) var(--ease), background-color var(--dur-mid) var(--ease);
}

@supports ((-webkit-backdrop-filter: blur(12px)) or (backdrop-filter: blur(12px))) {
  .topbar {
    background: var(--glass);
    -webkit-backdrop-filter: blur(12px);
    backdrop-filter: blur(12px);
  }
}

.topbar-inner {
  max-width: 1280px;
  margin: 0 auto;
  min-height: var(--topbar-h);
  padding: 8px 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.brand-group {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.wordmark {
  font-family: var(--font-serif);
  font-size: 18px;
  font-weight: 700;
  letter-spacing: -0.01em;
  color: var(--ink);
}

.sheet-eyebrow {
  font-size: 12px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.12em;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 240px;
}

/* Segmented filter */
.seg-track {
  position: relative;
  display: inline-grid;
  grid-auto-flow: column;
  grid-auto-columns: 1fr;
  background: var(--sunken);
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 2px;
  gap: 2px;
}

.seg-thumb {
  position: absolute;
  top: 2px;
  bottom: 2px;
  left: 2px;
  background: var(--surface);
  border-radius: 999px;
  border: 1px solid var(--hairline);
  transition: transform var(--dur-mid) var(--ease), width var(--dur-mid) var(--ease);
  pointer-events: none;
}

.seg-btn {
  position: relative;
  z-index: 1;
  border: 0;
  background: transparent;
  padding: 4px 12px;
  min-height: 28px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  color: var(--ink2);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.seg-btn[aria-selected="true"] { color: var(--ink); }
.seg-btn::after {
  content: "";
  position: absolute;
  inset: -8px -2px;
}

.seg-count {
  color: var(--muted);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.top-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

/* Pill buttons & badges */
.pill {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 28px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid var(--hairline);
  background: var(--sunken);
  color: var(--ink2);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
  transition: background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

button.pill {
  border-color: var(--border);
  background: var(--surface);
  color: var(--ink);
}
button.pill::after {
  content: "";
  position: absolute;
  inset: -8px -4px;
}
button.pill:hover {
  background: var(--sunken);
  transform: translateY(-1px);
}
button.pill:active { transform: scale(0.98); }

button.pill-primary {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--on-accent);
}
button.pill-primary:hover { opacity: 0.94; background: var(--accent); }

.pill-ghost {
  background: transparent;
}

.pill-accent {
  background: var(--accent-tint);
  border-color: var(--accent);
  color: var(--accent);
}

.pill-gold {
  background: var(--gold-tint);
  border-color: var(--gold);
  color: var(--ink);
  font-family: var(--font-mono);
}

.pill-warn {
  background: var(--warn-tint);
  border-color: var(--warn);
  color: var(--warn);
}

.pill-pos {
  background: var(--pos-tint);
  border-color: var(--pos);
  color: var(--pos);
}

.pill-status .status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--muted);
}
.pill-status[data-state="labeled"] {
  background: var(--accent-tint);
  border-color: var(--accent);
  color: var(--accent);
}
.pill-status[data-state="labeled"] .status-dot { background: var(--accent); }
.pill-status[data-state="unsure"] {
  background: var(--warn-tint);
  border-color: var(--warn);
  color: var(--warn);
}
.pill-status[data-state="unsure"] .status-dot { background: var(--warn); }

.pill-toggle[aria-pressed="true"] {
  background: var(--warn);
  border-color: var(--warn);
  color: var(--on-tone);
}

.pill-reason[aria-pressed="true"] {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--on-accent);
}

/* Keycap */
.keycap {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 20px;
  padding: 0 5px;
  border-radius: 6px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  background: var(--surface);
  color: var(--ink2);
  border: 1px solid var(--border);
  border-bottom-width: 2px;
}

.hero-btn[aria-checked="true"] .keycap,
.pill-toggle[aria-pressed="true"] .keycap,
.pill-reason[aria-pressed="true"] .keycap {
  background: rgba(255, 255, 255, 0.2);
  color: inherit;
  border-color: rgba(255, 255, 255, 0.35);
}

@media (hover: none) {
  .keycap { display: none; }
}

/* Progress ribbon */
.ribbon-wrap {
  max-width: 1280px;
  margin: 0 auto;
  padding: 10px 20px 6px;
  display: flex;
  align-items: center;
  gap: 14px;
  transition: opacity var(--dur-slow) var(--ease);
}

.ribbon {
  flex: 1;
  display: grid;
  grid-template-columns: repeat(10, 1fr);
  gap: 2px;
  height: 4px;
  position: relative;
}

.ribbon-seg {
  background: var(--hairline);
  border-radius: 999px;
  overflow: hidden;
  position: relative;
}

.ribbon-fill {
  height: 100%;
  width: 0%;
  background: var(--accent);
  border-radius: 999px;
  transition: width var(--dur-mid) var(--ease);
}

.ribbon-seg.just-done .ribbon-fill {
  background: var(--gold);
  box-shadow: 0 0 8px var(--gold);
}

.ribbon.is-changing .ribbon-fill::after {
  content: "";
  position: absolute;
  right: 0;
  top: 0;
  bottom: 0;
  width: 6px;
  background: var(--gold);
  opacity: 0.7;
}

.ribbon.is-complete .ribbon-fill {
  background: var(--gold);
}

.ribbon-text {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink2);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* Status banners */
.banner-stack {
  max-width: 720px;
  margin: 6px auto 0;
  padding: 0 20px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 16px;
  border: 1px solid var(--warn);
  background: var(--warn-tint);
  color: var(--ink);
  font-size: 13px;
  flex-wrap: wrap;
}
.banner-info {
  border-color: var(--accent);
  background: var(--accent-tint);
}
.banner-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

/* Shell layout */
.workspace {
  max-width: 1280px;
  margin: 0 auto;
  padding: 12px 20px 36px;
  display: flex;
  align-items: flex-start;
  justify-content: center;
  gap: 28px;
}

.stage {
  width: 100%;
  max-width: 720px;
  min-width: 0;
}

/* Focus mode fades chrome after idle */
body.focus-mode.is-idle .topbar,
body.focus-mode.is-idle .ribbon-wrap,
body.focus-mode.is-idle .guide-rail {
  opacity: 0.25;
}

/* Card header meta row */
.card-meta-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
  min-height: 32px;
  flex-wrap: wrap;
}

.card-meta-pills {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.item-jump-btn {
  border: 1px solid transparent;
  background: transparent;
  padding: 4px 10px;
  min-height: 32px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 600;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  position: relative;
}
.item-jump-btn::after {
  content: "";
  position: absolute;
  inset: -6px -4px;
}
.item-jump-btn:hover {
  background: var(--sunken);
  color: var(--ink);
  border-color: var(--hairline);
}

.item-jump-input {
  width: 84px;
  height: 32px;
  padding: 0 10px;
  border-radius: 999px;
  border: 1px solid var(--accent);
  background: var(--surface);
  color: var(--ink);
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

/* Stable height message card */
.card {
  position: relative;
  background: var(--surface);
  border: 1px solid var(--hairline);
  border-radius: 24px;
  box-shadow: var(--card-shadow);
  overflow: hidden;
  display: flex;
  flex-direction: column;
  height: clamp(320px, 46vh, 440px);
  transition: opacity var(--dur-mid) var(--ease), transform var(--dur-mid) var(--ease);
}

.card::before {
  content: "";
  position: absolute;
  top: 0;
  left: 24px;
  right: 24px;
  height: 1px;
  background: rgba(255, 255, 255, 0.55);
  pointer-events: none;
}

[data-theme="dusk"] .card::before {
  background: rgba(255, 255, 255, 0.08);
}

.card.entering {
  animation: cardEnter var(--dur-mid) var(--ease);
}

@keyframes cardEnter {
  from { opacity: 0.4; transform: translateY(6px); }
  to { opacity: 1; transform: translateY(0); }
}

.ticket-pin {
  padding: 14px 28px 12px;
  border-bottom: 1px solid var(--hairline);
  background: var(--sunken);
  flex-shrink: 0;
}

.ticket-title {
  font-size: 15px;
  font-weight: 600;
  line-height: 1.35;
  color: var(--ink);
  word-break: break-word;
}

.ticket-desc {
  margin-top: 6px;
  max-height: 84px;
  overflow-y: auto;
  font-size: 13px;
  line-height: 1.45;
  color: var(--ink2);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.subject-pin {
  padding: 14px 28px 12px;
  border-bottom: 1px solid var(--hairline);
  background: var(--surface);
  flex-shrink: 0;
}

.eyebrow {
  font-size: 12px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.12em;
  color: var(--muted);
  margin-bottom: 4px;
}

.subject-text {
  font-family: var(--font-serif);
  font-size: 20px;
  line-height: 1.35;
  color: var(--ink);
  word-break: break-word;
}

.subject-empty {
  color: var(--muted);
  font-style: italic;
}

.card-scroll-wrap {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
}

.card-body {
  flex: 1;
  overflow-y: auto;
  padding: 24px 28px;
  font-family: var(--msg-font);
  font-size: var(--msg-size);
  line-height: var(--msg-lh);
  color: var(--ink);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  text-wrap: pretty;
}

.message-inner {
  max-width: 68ch;
  margin: 0 auto;
}

.scroll-fade-top,
.scroll-fade-bottom {
  position: absolute;
  left: 0;
  right: 0;
  height: 28px;
  pointer-events: none;
  opacity: 0;
  transition: opacity var(--dur-fast) var(--ease);
}
.scroll-fade-top {
  top: 0;
  background: linear-gradient(to bottom, var(--surface), transparent);
}
.scroll-fade-bottom {
  bottom: 0;
  background: linear-gradient(to top, var(--surface), transparent);
}
.card-scroll-wrap.has-top .scroll-fade-top { opacity: 1; }
.card-scroll-wrap.has-bottom .scroll-fade-bottom { opacity: 1; }

mark.key-mark {
  background: var(--mark);
  color: var(--ink);
  font-weight: 600;
  padding: 1px 4px;
  border-radius: 5px;
}

.auto-sweep {
  position: absolute;
  left: 0;
  bottom: 0;
  height: 2px;
  width: 0%;
  background: var(--accent);
  opacity: 0;
  pointer-events: none;
}
.auto-sweep.active {
  opacity: 1;
  width: 100%;
  transition: width 700ms linear;
}

/* Anchored label bar */
.action-dock {
  margin-top: 16px;
}

.hero-grid {
  display: grid;
  gap: 12px;
}
.hero-grid.cols-3 { grid-template-columns: repeat(3, 1fr); }
.hero-grid.cols-2 { grid-template-columns: repeat(2, 1fr); }

.hero-btn {
  position: relative;
  min-height: 68px;
  padding: 12px 16px;
  border-radius: 18px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--ink);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 15px;
  font-weight: 600;
  transition: transform var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease), box-shadow var(--dur-mid) var(--ease);
}

.hero-btn:hover { transform: translateY(-1px); }
.hero-btn:active { transform: scale(0.98); }

.hero-btn[data-tone="neg"] {
  background: var(--neg-tint);
  border-color: var(--neg);
  color: var(--neg);
}
.hero-btn[data-tone="neu"] {
  background: var(--neu-tint);
  border-color: var(--neu);
  color: var(--neu);
}
.hero-btn[data-tone="pos"] {
  background: var(--pos-tint);
  border-color: var(--pos);
  color: var(--pos);
}

.hero-btn[aria-checked="true"][data-tone="neg"] {
  background: var(--neg);
  border-color: var(--neg);
  color: var(--on-tone);
  box-shadow: 0 0 0 3px var(--neg-tint);
}
.hero-btn[aria-checked="true"][data-tone="neu"] {
  background: var(--neu);
  border-color: var(--neu);
  color: var(--on-tone);
  box-shadow: 0 0 0 3px var(--neu-tint);
}
.hero-btn[aria-checked="true"][data-tone="pos"] {
  background: var(--pos);
  border-color: var(--pos);
  color: var(--on-tone);
  box-shadow: 0 0 0 3px var(--pos-tint);
}

.hero-left {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}

.hero-check {
  opacity: 0;
  width: 18px;
  height: 18px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.hero-btn[aria-checked="true"] .hero-check {
  opacity: 1;
}
.hero-btn[aria-checked="true"] .check-path {
  stroke-dasharray: 24;
  stroke-dashoffset: 0;
  animation: drawCheck 180ms var(--ease);
}
@keyframes drawCheck {
  from { stroke-dashoffset: 24; }
  to { stroke-dashoffset: 0; }
}

.secondary-bar {
  margin-top: 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.secondary-left,
.secondary-nav {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.note-drawer {
  margin-top: 12px;
  padding: 12px 14px;
  border-radius: 16px;
  border: 1px solid var(--hairline);
  background: var(--surface);
}

.note-input {
  width: 100%;
  min-height: 52px;
  resize: vertical;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 8px 10px;
  background: var(--canvas);
  color: var(--ink);
  font-size: 14px;
  line-height: 1.45;
}

.note-hint {
  margin-top: 6px;
  font-size: 12px;
  color: var(--muted);
  display: flex;
  justify-content: space-between;
}

/* Empty filter / finish / welcome views */
.panel-card {
  background: var(--surface);
  border: 1px solid var(--hairline);
  border-radius: 24px;
  box-shadow: var(--card-shadow);
  padding: 32px 28px;
  text-align: center;
}

.display-title {
  font-family: var(--font-serif);
  font-size: 30px;
  line-height: 1.2;
  margin: 0 0 10px;
  color: var(--ink);
}

.lead-copy {
  font-size: 15px;
  color: var(--ink2);
  margin: 0 auto 20px;
  max-width: 52ch;
}

.gold-rule {
  height: 2px;
  width: 120px;
  margin: 14px auto 20px;
  background: var(--gold);
  border-radius: 999px;
  transform-origin: center;
  animation: drawRule var(--dur-slow) var(--ease);
}
@keyframes drawRule {
  from { transform: scaleX(0); opacity: 0; }
  to { transform: scaleX(1); opacity: 1; }
}

.step-row {
  display: flex;
  justify-content: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 18px;
}

/* Docked right Guide rail >= 1180px */
.guide-rail {
  width: 320px;
  flex-shrink: 0;
  background: var(--surface);
  border: 1px solid var(--hairline);
  border-radius: 24px;
  padding: 18px 18px 22px;
  max-height: calc(100vh - 110px);
  overflow-y: auto;
  transition: opacity var(--dur-slow) var(--ease);
}

@media (max-width: 1179px) {
  .guide-rail { display: none; }
}

.guide-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 12px;
}

.guide-title {
  font-family: var(--font-serif);
  font-size: 18px;
  font-weight: 700;
  margin: 0;
}

.guide-card {
  background: var(--sunken);
  border: 1px solid var(--hairline);
  border-radius: 16px;
  padding: 12px 14px;
  margin-bottom: 10px;
}
.guide-card h4 {
  margin: 0 0 6px;
  font-size: 13px;
  font-weight: 700;
  color: var(--ink);
  display: flex;
  align-items: center;
  gap: 6px;
}
.guide-card p, .guide-card li {
  margin: 0 0 6px;
  font-size: 13px;
  color: var(--ink2);
  line-height: 1.45;
}
.guide-card ul {
  margin: 4px 0 0;
  padding-left: 16px;
}

.guide-example {
  display: block;
  margin-top: 4px;
  padding: 6px 8px;
  border-radius: 10px;
  background: var(--surface);
  border: 1px solid var(--hairline);
  font-size: 12px;
  color: var(--ink);
}

.rule-pill {
  display: inline-block;
  padding: 1px 7px;
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 600;
  background: var(--surface);
  border: 1px solid var(--border);
  color: var(--ink);
  margin-right: 4px;
}

details.guide-acc {
  background: var(--sunken);
  border: 1px solid var(--hairline);
  border-radius: 16px;
  padding: 10px 14px;
}
details.guide-acc summary {
  cursor: pointer;
  font-size: 13px;
  font-weight: 700;
  color: var(--ink);
  min-height: 28px;
  display: flex;
  align-items: center;
}
.rule-list {
  margin: 8px 0 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.rule-list li {
  font-size: 13px;
  color: var(--ink2);
  line-height: 1.45;
}

/* Popover / Sheet / Dialog */
.backdrop {
  position: fixed;
  inset: 0;
  z-index: 80;
  background: rgba(16, 18, 22, 0.36);
  display: flex;
  justify-content: flex-end;
}

.sheet {
  width: min(440px, 100vw);
  height: 100%;
  background: var(--surface);
  border-left: 1px solid var(--hairline);
  padding: 20px 22px 28px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

@supports ((-webkit-backdrop-filter: blur(16px)) or (backdrop-filter: blur(16px))) {
  .sheet {
    background: var(--glass-sheet);
    -webkit-backdrop-filter: blur(16px);
    backdrop-filter: blur(16px);
  }
}

.sheet-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--hairline);
}

.sheet-title {
  font-family: var(--font-serif);
  font-size: 20px;
  font-weight: 700;
  margin: 0;
}

.setting-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.setting-label {
  font-size: 12px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.12em;
  color: var(--muted);
}
.option-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.toggle-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: 16px;
  background: var(--sunken);
  border: 1px solid var(--hairline);
}

.shortcut-table {
  width: 100%;
  border-collapse: collapse;
}
.shortcut-table td {
  padding: 6px 4px;
  border-bottom: 1px solid var(--hairline);
  font-size: 13px;
}
.shortcut-table td:last-child { text-align: right; }

/* Constellation overview grid */
.constellation-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(14px, 1fr));
  gap: 6px;
  padding: 8px 0;
}

.c-dot {
  position: relative;
  width: 12px;
  height: 12px;
  padding: 0;
  border-radius: 50%;
  border: 1px solid var(--border);
  background: var(--sunken);
  justify-self: center;
}
.c-dot::after {
  content: "";
  position: absolute;
  inset: -16px;
}
.c-dot[data-labeled="true"] {
  background: var(--accent);
  border-color: var(--accent);
}
[data-theme="dusk"] .c-dot[data-labeled="true"] {
  background: var(--gold);
  border-color: var(--gold);
}
.c-dot[data-unsure="true"] {
  box-shadow: 0 0 0 2px var(--warn);
}
.c-dot[data-current="true"] {
  box-shadow: 0 0 0 3px var(--surface), 0 0 0 5px var(--accent);
}
.constellation-grid.all-done .c-dot {
  animation: shimmerDot 2.2s var(--ease) infinite alternate;
}
@keyframes shimmerDot {
  from { opacity: 0.78; }
  to { opacity: 1; }
}

/* Toasts */
.toast-region {
  position: fixed;
  left: 50%;
  bottom: 22px;
  transform: translateX(-50%);
  z-index: 95;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  pointer-events: none;
  width: min(92vw, 480px);
}

.toast {
  pointer-events: auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 999px;
  background: var(--surface);
  border: 1px solid var(--border);
  box-shadow: var(--card-shadow);
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
  max-width: 100%;
}

/* Narrow / mobile */
@media (max-width: 767px) {
  .topbar-inner { padding: 8px 12px; }
  .ribbon-wrap { padding: 8px 12px 4px; }
  .workspace { padding: 8px 12px 150px; }
  .card { height: clamp(260px, 42vh, 380px); border-radius: 18px; }
  .card-body { padding: 18px 16px; }
  .subject-pin { padding: 14px 16px 12px; }
  .hero-grid.cols-3 { grid-template-columns: repeat(3, 1fr); gap: 8px; }
  .hero-btn {
    min-height: 60px;
    padding: 10px;
    font-size: 13px;
    justify-content: center;
  }
  .action-dock {
    position: sticky;
    bottom: 0;
    z-index: 30;
    background: var(--canvas);
    padding: 10px 0 calc(10px + env(safe-area-inset-bottom, 0px));
    border-top: 1px solid var(--hairline);
  }
  .backdrop {
    align-items: flex-end;
    justify-content: center;
  }
  .sheet {
    width: 100vw;
    height: auto;
    max-height: 82vh;
    border-left: 0;
    border-top: 1px solid var(--hairline);
    border-radius: 24px 24px 0 0;
    padding-bottom: calc(20px + env(safe-area-inset-bottom, 0px));
  }
  .toast-region { bottom: 96px; }
}

/* Reduced motion, high contrast, forced colors */
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: 1ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 1ms !important;
    scroll-behavior: auto !important;
  }
  .card.entering { animation: none; }
  .hero-btn:hover, .hero-btn:active, button.pill:hover, button.pill:active {
    transform: none;
  }
}

@media (prefers-contrast: more) {
  .card, .guide-rail, .sheet, .toast {
    border-width: 2px;
    border-color: var(--ink);
  }
  .hero-btn, button.pill, .seg-track {
    border-width: 2px;
  }
}

@media (forced-colors: active) {
  .card, .guide-rail, .sheet, .toast, .hero-btn, .pill, .seg-track, .banner {
    border: 1px solid ButtonText;
    forced-color-adjust: auto;
  }
  .hero-btn[aria-checked="true"],
  .pill-primary,
  .pill-toggle[aria-pressed="true"],
  .pill-reason[aria-pressed="true"] {
    background: Highlight;
    color: HighlightText;
    border-color: Highlight;
  }
  mark.key-mark {
    background: Mark;
    color: MarkText;
  }
  :focus-visible {
    outline: 2px solid Highlight;
  }
}
"""


SVG_SPRITE = """<svg aria-hidden="true" class="sprite-defs">
  <defs>
    <symbol id="icon-neg" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="9" />
      <path d="M8.5 10.5l3.5 3.5 3.5-3.5" />
    </symbol>
    <symbol id="icon-neu" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="9" />
      <path d="M8.5 12h7" />
    </symbol>
    <symbol id="icon-pos" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="9" />
      <path d="M8.5 13.5l3.5-3.5 3.5 3.5" />
    </symbol>
    <symbol id="icon-check" viewBox="0 0 24 24">
      <path class="check-path" d="M5 12.5l4.5 4.5L19 7.5" />
    </symbol>
    <symbol id="icon-cross" viewBox="0 0 24 24">
      <path d="M7 7l10 10M17 7L7 17" />
    </symbol>
    <symbol id="icon-flag" viewBox="0 0 24 24">
      <path d="M5 20V5m0 0h11l-2.2 4 2.2 4H5" />
    </symbol>
    <symbol id="icon-note" viewBox="0 0 24 24">
      <path d="M4 6h16M4 12h16M4 18h10" />
    </symbol>
    <symbol id="icon-prev" viewBox="0 0 24 24">
      <path d="M14.5 6.5L9 12l5.5 5.5" />
    </symbol>
    <symbol id="icon-next" viewBox="0 0 24 24">
      <path d="M9.5 6.5L15 12l-5.5 5.5" />
    </symbol>
    <symbol id="icon-download" viewBox="0 0 24 24">
      <path d="M12 4v11m0 0l-4-4m4 4l4-4M5 19h14" />
    </symbol>
    <symbol id="icon-grid" viewBox="0 0 24 24">
      <circle cx="6" cy="6" r="1.5" />
      <circle cx="12" cy="6" r="1.5" />
      <circle cx="18" cy="6" r="1.5" />
      <circle cx="6" cy="12" r="1.5" />
      <circle cx="12" cy="12" r="1.5" />
      <circle cx="18" cy="12" r="1.5" />
      <circle cx="6" cy="18" r="1.5" />
      <circle cx="12" cy="18" r="1.5" />
      <circle cx="18" cy="18" r="1.5" />
    </symbol>
    <symbol id="icon-book" viewBox="0 0 24 24">
      <path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v16H6.5A2.5 2.5 0 0 0 4 21.5zM4 5.5v16" />
    </symbol>
    <symbol id="icon-help" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="9" />
      <path d="M9.5 9.5a2.5 2.5 0 0 1 5 0c0 1.6-2.5 2-2.5 3.7M12 17h.01" />
    </symbol>
    <symbol id="icon-close" viewBox="0 0 24 24">
      <path d="M6 6l12 12M18 6L6 18" />
    </symbol>
    <symbol id="icon-undo" viewBox="0 0 24 24">
      <path d="M9 14L4 9l5-5M4 9h10.5a5.5 5.5 0 0 1 0 11H11" />
    </symbol>
  </defs>
</svg>"""


CORE_JS = r"""
(function (root) {
  "use strict";

  var DEFAULT_REASON_TAGS = ["SUBSTANTIVE", "BULK", "QUOTED", "PASSING", "OTHER"];
  var LINK_REASON_CODES = [
    "SUBSTANTIVE", "BOT", "KEY", "QUOTED", "HIJACK", "BULK", "PASSING", "OTHER"
  ];
  var LINK_NO_DEFINITE_REASON_CODES = [
    "BOT", "KEY", "QUOTED", "HIJACK", "BULK", "PASSING"
  ];
  var SENTIMENT_LABELS = ["negative", "neutral", "positive"];
  var TRUE_TOKENS = { "true": true, "1": true, "yes": true, "y": true, "t": true };
  var FALSE_TOKENS = { "false": true, "0": true, "no": true, "n": true, "f": true };

  function stripBom(text) {
    if (!text) return "";
    return text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
  }

  function parseCsv(rawText) {
    var text = stripBom(String(rawText || ""));
    if (!text) return { headers: [], rows: [] };

    var records = [];
    var row = [];
    var field = "";
    var inQuotes = false;
    var i = 0;
    var n = text.length;

    while (i < n) {
      var ch = text.charAt(i);
      if (inQuotes) {
        if (ch === "\"") {
          if (i + 1 < n && text.charAt(i + 1) === "\"") {
            field += "\"";
            i += 2;
          } else {
            inQuotes = false;
            i += 1;
          }
        } else {
          field += ch;
          i += 1;
        }
      } else {
        if (ch === "\"" && field.length === 0) {
          inQuotes = true;
          i += 1;
        } else if (ch === ",") {
          row.push(field);
          field = "";
          i += 1;
        } else if (ch === "\r") {
          row.push(field);
          records.push(row);
          row = [];
          field = "";
          if (i + 1 < n && text.charAt(i + 1) === "\n") {
            i += 2;
          } else {
            i += 1;
          }
        } else if (ch === "\n") {
          row.push(field);
          records.push(row);
          row = [];
          field = "";
          i += 1;
        } else {
          field += ch;
          i += 1;
        }
      }
    }

    if (inQuotes || field.length > 0 || row.length > 0) {
      row.push(field);
      records.push(row);
    }

    if (records.length === 0) return { headers: [], rows: [] };
    var headers = records[0];
    var outRows = [];
    for (var r = 1; r < records.length; r += 1) {
      var cells = records[r];
      if (cells.length === 1 && cells[0] === "" && r === records.length - 1) {
        continue;
      }
      var obj = {};
      for (var c = 0; c < headers.length; c += 1) {
        obj[headers[c]] = c < cells.length ? cells[c] : "";
      }
      outRows.push(obj);
    }
    return { headers: headers, rows: outRows };
  }

  function escapeCsvCell(raw) {
    var str = raw === null || raw === undefined ? "" : String(raw);
    if (
      str.indexOf(",") !== -1 ||
      str.indexOf("\"") !== -1 ||
      str.indexOf("\r") !== -1 ||
      str.indexOf("\n") !== -1
    ) {
      return "\"" + str.replace(/"/g, "\"\"") + "\"";
    }
    return str;
  }

  function serializeCsv(columns, rows) {
    var lines = [];
    var headerCells = [];
    for (var c = 0; c < columns.length; c += 1) {
      headerCells.push(escapeCsvCell(columns[c]));
    }
    lines.push(headerCells.join(","));

    for (var r = 0; r < rows.length; r += 1) {
      var item = rows[r];
      var cells = [];
      for (var k = 0; k < columns.length; k += 1) {
        var col = columns[k];
        cells.push(escapeCsvCell(Object.prototype.hasOwnProperty.call(item, col) ? item[col] : ""));
      }
      lines.push(cells.join(","));
    }
    return lines.join("\r\n") + "\r\n";
  }

  function isKeyBoundaryChar(ch) {
    if (!ch) return false;
    return /[A-Za-z0-9_]/.exec(ch) !== null;
  }

  function splitTicketMatches(text, ticketKey) {
    var str = String(text || "");
    var key = String(ticketKey || "").trim();
    if (!key) {
      return { segments: [{ text: str, match: false }], count: 0 };
    }
    var escaped = key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    var re = new RegExp(escaped, "gi");
    var segments = [];
    var cursor = 0;
    var count = 0;
    var m;

    while ((m = re.exec(str)) !== null) {
      var start = m.index;
      var matched = m[0];
      if (matched.length === 0) {
        re.lastIndex += 1;
        continue;
      }
      var end = start + matched.length;
      var prev = start > 0 ? str.charAt(start - 1) : "";
      var next = end < str.length ? str.charAt(end) : "";
      if (!isKeyBoundaryChar(prev) && !isKeyBoundaryChar(next)) {
        if (start > cursor) {
          segments.push({ text: str.slice(cursor, start), match: false });
        }
        segments.push({ text: matched, match: true });
        cursor = end;
        count += 1;
      }
    }
    if (cursor < str.length) {
      segments.push({ text: str.slice(cursor), match: false });
    }
    if (segments.length === 0) {
      segments.push({ text: str, match: false });
    }
    return { segments: segments, count: count };
  }

  function parseNoteTags(noteText, allowedTags) {
    var raw = noteText === null || noteText === undefined ? "" : String(noteText);
    var ordered = allowedTags && allowedTags.length ? allowedTags : DEFAULT_REASON_TAGS;
    var allowedMap = {};
    for (var i = 0; i < ordered.length; i += 1) {
      allowedMap[ordered[i]] = true;
    }

    var found = [];
    var seen = {};
    var idx = 0;
    var n = raw.length;

    while (idx < n) {
      var scan = idx;
      while (scan < n && (raw.charAt(scan) === " " || raw.charAt(scan) === "\t")) {
        scan += 1;
      }
      if (scan >= n || raw.charAt(scan) !== "[") break;
      var closeIdx = raw.indexOf("]", scan + 1);
      if (closeIdx === -1) break;
      var candidate = raw.slice(scan + 1, closeIdx);
      if (!allowedMap[candidate]) break;
      if (!seen[candidate]) {
        seen[candidate] = true;
        found.push(candidate);
      }
      idx = closeIdx + 1;
      if (idx < n && (raw.charAt(idx) === " " || raw.charAt(idx) === "\t")) {
        idx += 1;
      }
    }

    var canonical = [];
    for (var j = 0; j < ordered.length; j += 1) {
      if (seen[ordered[j]]) canonical.push(ordered[j]);
    }
    var rest = found.length > 0 ? raw.slice(idx) : raw;
    return { tags: canonical, freeText: rest };
  }

  function composeNoteTags(tags, freeText, orderedTags) {
    var ordered = orderedTags && orderedTags.length ? orderedTags : DEFAULT_REASON_TAGS;
    var tagSet = {};
    var tagList = tags || [];
    for (var i = 0; i < tagList.length; i += 1) {
      tagSet[tagList[i]] = true;
    }
    var prefixParts = [];
    for (var j = 0; j < ordered.length; j += 1) {
      if (tagSet[ordered[j]]) {
        prefixParts.push("[" + ordered[j] + "]");
      }
    }
    var body = freeText === null || freeText === undefined ? "" : String(freeText);
    if (prefixParts.length === 0) return body;
    var prefix = prefixParts.join(" ");
    if (!body) return prefix;
    return prefix + " " + body;
  }

  function makeStateKey(sheetName, datasetHash) {
    return "sthm:annot:" + String(sheetName || "sheet") + ":" + String(datasetHash || "0");
  }

  function makePrefsKey() {
    return "sthm:annot:prefs:v1";
  }

  function createStorageAdapter(storageOrGetter) {
    function resolveStore() {
      if (typeof storageOrGetter === "function") {
        return storageOrGetter();
      }
      return storageOrGetter;
    }

    function get(key) {
      try {
        var store = resolveStore();
        if (!store || typeof store.getItem !== "function") {
          return { ok: false, value: null, error: "storage_unavailable" };
        }
        return { ok: true, value: store.getItem(key), error: null };
      } catch (_err) {
        return { ok: false, value: null, error: "storage_error" };
      }
    }

    function set(key, value) {
      try {
        var store = resolveStore();
        if (!store || typeof store.setItem !== "function") {
          return { ok: false, value: null, error: "storage_unavailable" };
        }
        store.setItem(key, String(value));
        return { ok: true, value: String(value), error: null };
      } catch (_err) {
        return { ok: false, value: null, error: "storage_error" };
      }
    }

    function remove(key) {
      try {
        var store = resolveStore();
        if (!store || typeof store.removeItem !== "function") {
          return { ok: false, value: null, error: "storage_unavailable" };
        }
        store.removeItem(key);
        return { ok: true, value: null, error: null };
      } catch (_err) {
        return { ok: false, value: null, error: "storage_error" };
      }
    }

    return { get: get, set: set, remove: remove };
  }

  function normalizeLabelValue(mode, raw) {
    var trimmed = raw === null || raw === undefined ? "" : String(raw).trim().toLowerCase();
    if (!trimmed) return "";
    if (mode === "sentiment") {
      for (var i = 0; i < SENTIMENT_LABELS.length; i += 1) {
        if (SENTIMENT_LABELS[i] === trimmed) return trimmed;
      }
      return null;
    }
    if (mode === "links") {
      if (TRUE_TOKENS[trimmed]) return "true";
      if (FALSE_TOKENS[trimmed]) return "false";
      return null;
    }
    return null;
  }

  function normalizeUnsureValue(raw) {
    var trimmed = raw === null || raw === undefined ? "" : String(raw).trim().toLowerCase();
    if (!trimmed) return "";
    if (TRUE_TOKENS[trimmed]) return "1";
    if (FALSE_TOKENS[trimmed]) return "0";
    return null;
  }

  function hasCol(columns, col) {
    return columns.indexOf(col) !== -1;
  }

  function getRowKey(rowObj, mode) {
    if (!rowObj) return "";
    var itemId = rowObj.item_id === null || rowObj.item_id === undefined
      ? ""
      : String(rowObj.item_id).trim();
    if (itemId) return itemId;
    var linkId = rowObj.link_id === null || rowObj.link_id === undefined
      ? ""
      : String(rowObj.link_id).trim();
    if (linkId) return linkId;
    var uid = rowObj.uid === null || rowObj.uid === undefined ? "" : String(rowObj.uid).trim();
    var tkey = rowObj.ticket_key === null || rowObj.ticket_key === undefined
      ? ""
      : String(rowObj.ticket_key).trim().toUpperCase();
    if (mode === "links" && uid && tkey) {
      return uid + "|" + tkey;
    }
    return uid;
  }

  function normalizeReasonCode(raw) {
    var trimmed = raw === null || raw === undefined ? "" : String(raw).trim().toUpperCase();
    if (!trimmed) return "";
    for (var i = 0; i < LINK_REASON_CODES.length; i += 1) {
      if (LINK_REASON_CODES[i] === trimmed) return trimmed;
    }
    return null;
  }

  function isDefiniteNoReason(code) {
    for (var i = 0; i < LINK_NO_DEFINITE_REASON_CODES.length; i += 1) {
      if (LINK_NO_DEFINITE_REASON_CODES[i] === code) return true;
    }
    return false;
  }

  function validateLinkDecision(label, reasonCode, unsure) {
    var lbl = label ? String(label).trim().toLowerCase() : "";
    var rc = reasonCode ? String(reasonCode).trim().toUpperCase() : "";
    var u = unsure === "1" ? "1" : (unsure === "0" ? "0" : "");
    if (!lbl && !rc && (!u || u === "0")) {
      return { status: "blank", isValid: false, error: null };
    }
    if (!lbl) {
      return { status: "invalid", isValid: false, error: "Missing is_true_link decision." };
    }
    if (!rc) {
      return { status: "invalid", isValid: false, error: "Missing reason_code value." };
    }
    if (normalizeReasonCode(rc) === null) {
      return { status: "invalid", isValid: false, error: "Unsupported reason_code value." };
    }
    var uFlag = u === "1" ? "1" : "0";
    if (lbl === "true") {
      if (rc !== "SUBSTANTIVE") {
        return {
          status: "invalid",
          isValid: false,
          error: "is_true_link=true requires reason_code=SUBSTANTIVE."
        };
      }
      if (uFlag !== "0") {
        return {
          status: "invalid",
          isValid: false,
          error: "is_true_link=true with SUBSTANTIVE requires unsure=0."
        };
      }
      return { status: "complete", isValid: true, error: null };
    }
    if (lbl === "false") {
      if (rc === "OTHER") {
        if (uFlag !== "1") {
          return {
            status: "invalid",
            isValid: false,
            error: "is_true_link=false with OTHER requires unsure=1."
          };
        }
        return { status: "complete", isValid: true, error: null };
      }
      if (isDefiniteNoReason(rc)) {
        if (uFlag !== "0") {
          return {
            status: "invalid",
            isValid: false,
            error: "Definite reason_code requires unsure=0."
          };
        }
        return { status: "complete", isValid: true, error: null };
      }
      return {
        status: "invalid",
        isValid: false,
        error: "is_true_link=false cannot use reason_code=SUBSTANTIVE."
      };
    }
    return { status: "invalid", isValid: false, error: "Invalid is_true_link value." };
  }

  function isItemComplete(dataset, st) {
    if (!st) return false;
    var mode = dataset ? dataset.mode : "";
    var cols = dataset ? (dataset.columns || []) : [];
    if (mode === "links" && hasCol(cols, "reason_code")) {
      return validateLinkDecision(st.label, st.reason_code, st.unsure).isValid;
    }
    return Boolean(st.label);
  }

  function extractItemStateFromRow(dataset, rowObj) {
    var mode = dataset.mode;
    var columns = dataset.columns || [];
    var labelCol = mode === "sentiment" ? "sentiment" : "is_true_link";
    var rawLabel = Object.prototype.hasOwnProperty.call(rowObj, labelCol) ? rowObj[labelCol] : "";
    var normLabel = normalizeLabelValue(mode, rawLabel);
    var unsure = "";
    if (hasCol(columns, "unsure") && Object.prototype.hasOwnProperty.call(rowObj, "unsure")) {
      var u = normalizeUnsureValue(rowObj.unsure);
      unsure = u === null ? "" : u;
    }
    var reasonCode = "";
    var hasReasonCol = mode === "links" && hasCol(columns, "reason_code");
    if (hasReasonCol && Object.prototype.hasOwnProperty.call(rowObj, "reason_code")) {
      var rc = normalizeReasonCode(rowObj.reason_code);
      reasonCode = rc === null ? "" : rc;
    }
    var tags = [];
    var freeNote = "";
    if (hasCol(columns, "note") && Object.prototype.hasOwnProperty.call(rowObj, "note")) {
      var rawNote = String(rowObj.note || "");
      if (mode === "links" && !hasReasonCol) {
        var parsedNote = parseNoteTags(rawNote, dataset.reason_tags);
        tags = parsedNote.tags;
        freeNote = parsedNote.freeText;
      } else {
        freeNote = rawNote;
      }
    }
    return {
      label: normLabel === null ? "" : normLabel,
      unsure: unsure,
      reason_code: reasonCode,
      tags: tags,
      note: freeNote
    };
  }

  function cloneStateMap(stateMap) {
    var out = {};
    var keys = Object.keys(stateMap || {});
    for (var i = 0; i < keys.length; i += 1) {
      var k = keys[i];
      var s = stateMap[k];
      out[k] = {
        label: s.label || "",
        unsure: s.unsure || "",
        reason_code: s.reason_code || "",
        tags: (s.tags || []).slice(),
        note: s.note || ""
      };
    }
    return out;
  }

  function resolveResumeMatchIndex(csvRow, mode, maps) {
    var itemId = String(csvRow.item_id || "").trim();
    var linkId = String(csvRow.link_id || "").trim();
    var uid = String(csvRow.uid || "").trim();
    var tkey = String(csvRow.ticket_key || "").trim().toUpperCase();
    if (itemId && maps.hasItemId) {
      if (!Object.prototype.hasOwnProperty.call(maps.byItemId, itemId)) {
        return { ok: false, keyName: "item_id" };
      }
      return { ok: true, idx: maps.byItemId[itemId], matchToken: "item:" + itemId };
    }
    if (linkId && maps.hasLinkId) {
      if (!Object.prototype.hasOwnProperty.call(maps.byLinkId, linkId)) {
        return { ok: false, keyName: "link_id" };
      }
      return { ok: true, idx: maps.byLinkId[linkId], matchToken: "link:" + linkId };
    }
    if (
      mode === "links" &&
      uid &&
      tkey &&
      Object.prototype.hasOwnProperty.call(maps.byPair, uid + "|" + tkey)
    ) {
      var pairKey = uid + "|" + tkey;
      return { ok: true, idx: maps.byPair[pairKey], matchToken: "pair:" + pairKey };
    }
    if (mode === "sentiment" && uid && Object.prototype.hasOwnProperty.call(maps.byUid, uid)) {
      return { ok: true, idx: maps.byUid[uid], matchToken: "uid:" + uid };
    }
    var missName = maps.hasItemId ? "item_id" : (mode === "links" ? "link_id" : "uid");
    return { ok: false, keyName: missName };
  }

  function mergeResumeCsv(dataset, currentStates, csvText) {
    var parsed = parseCsv(csvText);
    var headers = parsed.headers || [];
    var rows = parsed.rows || [];
    if (headers.length === 0 || rows.length === 0) {
      return { ok: false, error: "This CSV file appears empty." };
    }

    var mode = dataset.mode;
    var columns = dataset.columns || [];
    var hasItemCol = hasCol(columns, "item_id") && headers.indexOf("item_id") !== -1;
    var hasLinkCol = hasCol(columns, "link_id") && headers.indexOf("link_id") !== -1;
    if (!hasItemCol && !hasLinkCol && headers.indexOf("uid") === -1) {
      return { ok: false, error: "CSV is missing required identifier columns (item_id or uid)." };
    }

    var labelHeader = null;
    var candidates = mode === "sentiment"
      ? ["sentiment", "gold_label", "label"]
      : ["is_true_link", "link_ok"];
    for (var c = 0; c < candidates.length; c += 1) {
      if (headers.indexOf(candidates[c]) !== -1) {
        labelHeader = candidates[c];
        break;
      }
    }
    if (!labelHeader) {
      return { ok: false, error: "CSV does not match this study's label column." };
    }

    var items = dataset.items || [];
    var maps = {
      hasItemId: hasCol(columns, "item_id"),
      hasLinkId: hasCol(columns, "link_id"),
      byItemId: {},
      byLinkId: {},
      byPair: {},
      byUid: {}
    };
    for (var idx = 0; idx < items.length; idx += 1) {
      var dsItem = items[idx];
      if (dsItem.item_id) maps.byItemId[String(dsItem.item_id).trim()] = idx;
      if (dsItem.link_id) maps.byLinkId[String(dsItem.link_id).trim()] = idx;
      if (dsItem.uid && dsItem.ticket_key) {
        var pk = String(dsItem.uid).trim() + "|" + String(dsItem.ticket_key).trim().toUpperCase();
        maps.byPair[pk] = idx;
      }
      if (dsItem.uid && mode === "sentiment") {
        maps.byUid[String(dsItem.uid).trim()] = idx;
      }
    }

    var hasUnsure = headers.indexOf("unsure") !== -1 && hasCol(columns, "unsure");
    var hasReasonCode = (
      mode === "links" && headers.indexOf("reason_code") !== -1 && hasCol(columns, "reason_code")
    );
    var useLegacyNoteTags = mode === "links" && !hasCol(columns, "reason_code");
    var hasNote = headers.indexOf("note") !== -1 && hasCol(columns, "note");
    var fillBlanksStates = cloneStateMap(currentStates);
    var useCsvStates = cloneStateMap(currentStates);
    var filledCount = 0;
    var conflictCount = 0;
    var unchangedCount = 0;
    var matchedCount = 0;
    var conflicts = [];
    var seenTokens = {};

    for (var r = 0; r < rows.length; r += 1) {
      var csvRow = rows[r];
      var resolved = resolveResumeMatchIndex(csvRow, mode, maps);
      if (!resolved.ok) {
        return {
          ok: false,
          error: "Row " + String(r + 1) + " has a " + resolved.keyName + " not in this worksheet."
        };
      }
      if (seenTokens[resolved.matchToken]) {
        return {
          ok: false,
          error: "Row " + String(r + 1) + " duplicates " + resolved.keyName + " in the CSV."
        };
      }
      seenTokens[resolved.matchToken] = true;
      matchedCount += 1;

      var targetItem = items[resolved.idx];
      var rowKey = getRowKey(targetItem, mode);
      var csvUid = String(csvRow.uid || "").trim();
      var targetUid = String(targetItem.uid || "").trim();
      if (headers.indexOf("uid") !== -1 && csvUid && csvUid !== targetUid) {
        return { ok: false, error: "Row " + String(r + 1) + " has mismatched uid." };
      }
      var csvTkey = String(csvRow.ticket_key || "").trim().toUpperCase();
      if (
        mode === "links" &&
        headers.indexOf("ticket_key") !== -1 &&
        csvTkey &&
        csvTkey !== String(targetItem.ticket_key || "").trim().toUpperCase()
      ) {
        return { ok: false, error: "Row " + String(r + 1) + " has mismatched ticket_key." };
      }

      var normLabel = normalizeLabelValue(mode, csvRow[labelHeader]);
      if (normLabel === null) {
        return {
          ok: false,
          error: "Row " + String(r + 1) + " has an invalid value in " + labelHeader + "."
        };
      }

      var normUnsure = "";
      if (hasUnsure) {
        normUnsure = normalizeUnsureValue(csvRow.unsure);
        if (normUnsure === null) {
          return {
            ok: false,
            error: "Row " + String(r + 1) + " has an invalid value in unsure."
          };
        }
      }

      var normReason = "";
      if (hasReasonCode) {
        normReason = normalizeReasonCode(csvRow.reason_code);
        if (normReason === null) {
          return {
            ok: false,
            error: "Row " + String(r + 1) + " has an invalid value in reason_code."
          };
        }
        var decisionCheck = validateLinkDecision(normLabel, normReason, normUnsure);
        if (decisionCheck.status === "invalid") {
          return {
            ok: false,
            error: "Row " + String(r + 1) + ": " + decisionCheck.error
          };
        }
      }

      var nextTags = [];
      var nextNote = "";
      if (hasNote) {
        var rawNote = String(csvRow.note || "");
        if (useLegacyNoteTags) {
          var pn = parseNoteTags(rawNote, dataset.reason_tags);
          nextTags = pn.tags;
          nextNote = pn.freeText;
        } else {
          nextNote = rawNote;
        }
      }

      var cur = currentStates[rowKey] || {
        label: "", unsure: "", reason_code: "", tags: [], note: ""
      };
      var csvNonEmpty = Boolean(
        normLabel || normUnsure || normReason || nextTags.length > 0 || nextNote
      );
      var curNonEmpty = Boolean(
        cur.label || cur.unsure || cur.reason_code || (cur.tags && cur.tags.length > 0) || cur.note
      );
      var mergedTags = nextTags.length > 0 ? nextTags : (cur.tags || []).slice();

      var nextRc = normReason || cur.reason_code || "";
      if (csvNonEmpty) {
        useCsvStates[rowKey] = {
          label: normLabel || cur.label || "",
          unsure: hasUnsure ? (normUnsure || cur.unsure || "") : (cur.unsure || ""),
          reason_code: hasReasonCode ? nextRc : (cur.reason_code || ""),
          tags: hasNote ? mergedTags : (cur.tags || []).slice(),
          note: hasNote ? (nextNote || cur.note || "") : (cur.note || "")
        };
      }

      var curComplete = isItemComplete(dataset, cur);
      var csvComplete = hasReasonCode
        ? validateLinkDecision(normLabel, normReason, normUnsure).isValid
        : Boolean(normLabel);
      var differs = (
        cur.label !== normLabel ||
        (hasReasonCode && cur.reason_code !== normReason) ||
        (hasUnsure && normLabel && (cur.unsure || "0") !== (normUnsure || "0"))
      );

      if (!curComplete && csvComplete) {
        fillBlanksStates[rowKey] = {
          label: normLabel,
          unsure: hasUnsure ? (normUnsure || cur.unsure || "") : (cur.unsure || ""),
          reason_code: hasReasonCode ? normReason : (cur.reason_code || ""),
          tags: hasNote ? mergedTags : (cur.tags || []).slice(),
          note: hasNote ? (nextNote || cur.note || "") : (cur.note || "")
        };
        filledCount += 1;
      } else if (curComplete && csvComplete && differs) {
        conflictCount += 1;
        conflicts.push(resolved.idx + 1);
      } else if (!curNonEmpty && csvNonEmpty) {
        fillBlanksStates[rowKey] = {
          label: normLabel,
          unsure: hasUnsure ? normUnsure : (cur.unsure || ""),
          reason_code: hasReasonCode ? normReason : (cur.reason_code || ""),
          tags: hasNote ? nextTags : (cur.tags || []).slice(),
          note: hasNote ? nextNote : (cur.note || "")
        };
        filledCount += 1;
      } else {
        unchangedCount += 1;
      }
    }

    return {
      ok: true,
      matchedCount: matchedCount,
      filledCount: filledCount,
      conflictCount: conflictCount,
      unchangedCount: unchangedCount,
      conflicts: conflicts,
      fillBlanksStates: fillBlanksStates,
      useCsvStates: useCsvStates
    };
  }

  function computeProgress(items, states, dataset) {
    var total = items ? items.length : 0;
    var mode = dataset ? dataset.mode : "";
    var labeled = 0;
    var unsure = 0;
    for (var i = 0; i < total; i += 1) {
      var rk = getRowKey(items[i], mode);
      var st = states[rk] || (items[i].uid ? states[items[i].uid] : null);
      var complete = dataset ? isItemComplete(dataset, st) : Boolean(st && st.label);
      if (complete) {
        labeled += 1;
      }
      if (st && st.unsure === "1") {
        unsure += 1;
      }
    }
    return {
      total: total,
      labeled: labeled,
      unlabeled: total - labeled,
      unsure: unsure
    };
  }

  function buildExportRows(dataset, states) {
    var columns = dataset.columns || [];
    var items = dataset.items || [];
    var mode = dataset.mode;
    var labelCol = mode === "sentiment" ? "sentiment" : "is_true_link";
    var hasUnsure = hasCol(columns, "unsure");
    var hasReasonCode = mode === "links" && hasCol(columns, "reason_code");
    var hasNote = hasCol(columns, "note");
    var out = [];

    for (var i = 0; i < items.length; i += 1) {
      var src = items[i];
      var rk = getRowKey(src, mode);
      var st = states[rk] || {
        label: "", unsure: "", reason_code: "", tags: [], note: ""
      };
      var rowObj = {};
      for (var c = 0; c < columns.length; c += 1) {
        var col = columns[c];
        if (col === labelCol) {
          rowObj[col] = st.label || "";
        } else if (col === "unsure" && hasUnsure) {
          rowObj[col] = st.unsure === "1" ? "1" : (st.label ? "0" : (st.unsure || ""));
        } else if (col === "reason_code" && hasReasonCode) {
          rowObj[col] = st.reason_code || "";
        } else if (col === "note" && hasNote) {
          rowObj[col] = (mode === "links" && !hasReasonCode)
            ? composeNoteTags(st.tags || [], st.note || "", dataset.reason_tags)
            : (st.note || "");
        } else {
          rowObj[col] = Object.prototype.hasOwnProperty.call(src, col) ? src[col] : "";
        }
      }
      out.push(rowObj);
    }
    return out;
  }

  function formatExportFilename(sourceFilename, isPartial) {
    var base = String(sourceFilename || "worksheet.csv");
    if (!isPartial) return base;
    var dotIdx = base.lastIndexOf(".");
    if (dotIdx > 0) {
      return base.slice(0, dotIdx) + "_partial" + base.slice(dotIdx);
    }
    return base + "_partial.csv";
  }

  var STHMCore = {
    DEFAULT_REASON_TAGS: DEFAULT_REASON_TAGS,
    LINK_REASON_CODES: LINK_REASON_CODES,
    LINK_NO_DEFINITE_REASON_CODES: LINK_NO_DEFINITE_REASON_CODES,
    SENTIMENT_LABELS: SENTIMENT_LABELS,
    getRowKey: getRowKey,
    normalizeReasonCode: normalizeReasonCode,
    validateLinkDecision: validateLinkDecision,
    isItemComplete: isItemComplete,
    parseCsv: parseCsv,
    serializeCsv: serializeCsv,
    splitTicketMatches: splitTicketMatches,
    parseNoteTags: parseNoteTags,
    composeNoteTags: composeNoteTags,
    makeStateKey: makeStateKey,
    makePrefsKey: makePrefsKey,
    createStorageAdapter: createStorageAdapter,
    normalizeLabelValue: normalizeLabelValue,
    normalizeUnsureValue: normalizeUnsureValue,
    extractItemStateFromRow: extractItemStateFromRow,
    mergeResumeCsv: mergeResumeCsv,
    computeProgress: computeProgress,
    buildExportRows: buildExportRows,
    formatExportFilename: formatExportFilename
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = STHMCore;
  } else if (typeof root !== "undefined") {
    root.STHMCore = STHMCore;
  }
})(typeof window !== "undefined" ? window : globalThis);
"""


UI_JS = r"""
(function () {
  "use strict";

  var Core = window.STHMCore;
  var dataNode = document.getElementById("sthm-data");
  if (!Core || !dataNode) return;
  var dataset = JSON.parse(dataNode.textContent || "{}");

  var stateKey = Core.makeStateKey(dataset.sheet_name, dataset.dataset_hash);
  var prefsKey = Core.makePrefsKey();
  var storage = Core.createStorageAdapter(function () {
    return window.localStorage;
  });

  function copyDefaults() {
    var d = dataset.default_prefs || {};
    return {
      theme: d.theme || "paper",
      text_size: d.text_size || "m",
      typeface: d.typeface || "sans",
      line_spacing: d.line_spacing || "roomy",
      auto_advance: Boolean(d.auto_advance),
      rest_reminders: d.rest_reminders !== false,
      guide_pinned: d.guide_pinned !== false
    };
  }

  var prefs = copyDefaults();
  var itemStates = {};
  var currentIndex = 0;
  var activeFilter = "all";
  var undoStack = [];
  var autoAdvanceTimer = null;
  var lastMilestones = { 25: false, 50: false, 75: false, 100: false };
  var storageBroken = false;
  var hasRealSave = false;
  var lastSavedTime = "";
  var focusMode = false;
  var idleTimer = null;
  var restSeconds = 0;
  var restSnoozedUntil = 0;
  var lastFocusBeforeDialog = null;
  var pendingConflictMerge = null;
  var viewMode = "welcome";

  function hasCol(name) {
    return (dataset.columns || []).indexOf(name) !== -1;
  }

  function rowKeyForItem(item) {
    return Core.getRowKey(item, dataset.mode);
  }

  function initStatesFromDataset() {
    var items = dataset.items || [];
    for (var i = 0; i < items.length; i += 1) {
      var item = items[i];
      itemStates[rowKeyForItem(item)] = Core.extractItemStateFromRow(dataset, item);
    }
  }

  function loadPersistedState() {
    var prefRes = storage.get(prefsKey);
    if (!prefRes.ok) {
      storageBroken = true;
    } else if (prefRes.value) {
      try {
        var parsedPrefs = JSON.parse(prefRes.value);
        if (parsedPrefs && typeof parsedPrefs === "object") {
          var keys = Object.keys(prefs);
          for (var i = 0; i < keys.length; i += 1) {
            if (Object.prototype.hasOwnProperty.call(parsedPrefs, keys[i])) {
              prefs[keys[i]] = parsedPrefs[keys[i]];
            }
          }
        }
      } catch (_e) {}
    }

    var stateRes = storage.get(stateKey);
    if (!stateRes.ok) {
      storageBroken = true;
      return false;
    }
    if (!stateRes.value) return false;
    try {
      var saved = JSON.parse(stateRes.value);
      if (saved && saved.states && typeof saved.states === "object") {
        var rowKeys = Object.keys(saved.states);
        for (var j = 0; j < rowKeys.length; j += 1) {
          var rk = rowKeys[j];
          if (Object.prototype.hasOwnProperty.call(itemStates, rk)) {
            var entry = saved.states[rk];
            itemStates[rk] = {
              label: entry.label || "",
              unsure: entry.unsure || "",
              reason_code: entry.reason_code || "",
              tags: Array.isArray(entry.tags) ? entry.tags.slice() : [],
              note: entry.note || ""
            };
          }
        }
        if (
          typeof saved.lastIndex === "number" &&
          saved.lastIndex >= 0 &&
          saved.lastIndex < dataset.items.length
        ) {
          currentIndex = saved.lastIndex;
        }
        if (saved.lastSavedTime) {
          lastSavedTime = String(saved.lastSavedTime);
          hasRealSave = true;
        }
        return true;
      }
    } catch (_err) {}
    return false;
  }

  function formatClockNow() {
    var d = new Date();
    var hh = String(d.getHours()).padStart(2, "0");
    var mm = String(d.getMinutes()).padStart(2, "0");
    return hh + ":" + mm;
  }

  function persistState() {
    var nowStr = formatClockNow();
    var payload = JSON.stringify({
      lastIndex: currentIndex,
      lastSavedTime: nowStr,
      states: itemStates
    });
    var res = storage.set(stateKey, payload);
    if (!res.ok) {
      storageBroken = true;
      renderSaveStatus();
      return false;
    }
    storageBroken = false;
    hasRealSave = true;
    lastSavedTime = nowStr;
    renderSaveStatus();
    return true;
  }

  function persistPrefs() {
    var res = storage.set(prefsKey, JSON.stringify(prefs));
    if (!res.ok) {
      storageBroken = true;
      renderSaveStatus();
    }
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function clearChildren(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function applyPrefs() {
    var rootEl = document.documentElement;
    rootEl.setAttribute("data-theme", prefs.theme);
    rootEl.setAttribute("data-size", prefs.text_size);
    rootEl.setAttribute("data-face", prefs.typeface);
    rootEl.setAttribute("data-spacing", prefs.line_spacing);
    var rail = document.getElementById("guide-rail");
    if (rail) {
      rail.classList.toggle("hidden", !prefs.guide_pinned);
    }
  }

  function getFilteredIndices(filterName) {
    var items = dataset.items || [];
    var out = [];
    for (var i = 0; i < items.length; i += 1) {
      var st = itemStates[rowKeyForItem(items[i])] || { label: "", unsure: "", reason_code: "" };
      if (filterName === "unlabeled") {
        if (!Core.isItemComplete(dataset, st)) out.push(i);
      } else if (filterName === "unsure") {
        if (st.unsure === "1") out.push(i);
      } else {
        out.push(i);
      }
    }
    return out;
  }

  function findNextUnlabeled(fromIdx) {
    var list = getFilteredIndices(activeFilter);
    if (list.length === 0) return -1;
    var n = dataset.items.length;
    for (var step = 1; step <= n; step += 1) {
      var candidate = (fromIdx + step) % n;
      if (list.indexOf(candidate) !== -1) {
        var st = itemStates[rowKeyForItem(dataset.items[candidate])];
        if (!Core.isItemComplete(dataset, st)) return candidate;
      }
    }
    return -1;
  }

  function renderSaveStatus() {
    var pill = document.getElementById("saved-pill");
    var banner = document.getElementById("storage-banner");
    if (!pill || !banner) return;
    if (storageBroken) {
      pill.textContent = "Auto-save off";
      pill.className = "pill pill-warn";
      pill.classList.remove("hidden");
      banner.classList.remove("hidden");
    } else if (hasRealSave) {
      pill.textContent = "Saved " + lastSavedTime;
      pill.className = "pill";
      pill.classList.remove("hidden");
      banner.classList.add("hidden");
    } else {
      pill.classList.add("hidden");
      banner.classList.add("hidden");
    }
  }

  function renderFiltersAndRibbon() {
    var prog = Core.computeProgress(dataset.items || [], itemStates, dataset);
    var cAll = document.getElementById("count-all");
    var cUnlab = document.getElementById("count-unlabeled");
    var cUnsure = document.getElementById("count-unsure");
    if (cAll) cAll.textContent = String(prog.total);
    if (cUnlab) cUnlab.textContent = String(prog.unlabeled);
    if (cUnsure) cUnsure.textContent = String(prog.unsure);

    var tabButtons = document.querySelectorAll(".seg-btn");
    var thumb = document.getElementById("seg-thumb");
    for (var i = 0; i < tabButtons.length; i += 1) {
      var btn = tabButtons[i];
      var selected = btn.getAttribute("data-filter") === activeFilter;
      btn.setAttribute("aria-selected", selected ? "true" : "false");
      if (selected && thumb) {
        thumb.style.width = btn.offsetWidth + "px";
        thumb.style.transform = "translateX(" + (btn.offsetLeft - 2) + "px)";
      }
    }

    var bar = document.getElementById("progress-ribbon");
    var rText = document.getElementById("ribbon-text");
    if (bar && rText) {
      var pct = prog.total > 0 ? (prog.labeled / prog.total) * 100 : 0;
      bar.setAttribute("aria-valuenow", String(prog.labeled));
      bar.setAttribute("aria-valuemax", String(prog.total));
      bar.classList.toggle("is-complete", prog.total > 0 && prog.labeled === prog.total);
      var segs = bar.querySelectorAll(".ribbon-seg");
      for (var s = 0; s < segs.length; s += 1) {
        var low = s * 10;
        var localPct = Math.max(0, Math.min(100, (pct - low) * 10));
        var fill = segs[s].querySelector(".ribbon-fill");
        if (fill) fill.style.width = localPct.toFixed(1) + "%";
        var justDone = (
          localPct >= 100 && pct < 100 && Math.floor(pct / 10) === s + 1
        );
        segs[s].classList.toggle("just-done", justDone);
      }
      rText.textContent = String(prog.labeled) + " / " + String(prog.total) + " labeled";
    }
  }

  function appendHighlightedText(parentNode, text, ticketKey, shouldMark) {
    clearChildren(parentNode);
    if (!shouldMark || !ticketKey) {
      parentNode.textContent = text;
      return 0;
    }
    var split = Core.splitTicketMatches(text, ticketKey);
    for (var i = 0; i < split.segments.length; i += 1) {
      var seg = split.segments[i];
      if (seg.match) {
        var mark = el("mark", "key-mark", seg.text);
        parentNode.appendChild(mark);
      } else {
        parentNode.appendChild(document.createTextNode(seg.text));
      }
    }
    return split.count;
  }

  function updateScrollCues() {
    var wrap = document.getElementById("card-scroll-wrap");
    var body = document.getElementById("card-body");
    if (!wrap || !body) return;
    var topMore = body.scrollTop > 6;
    var bottomMore = body.scrollTop + body.clientHeight < body.scrollHeight - 6;
    wrap.classList.toggle("has-top", topMore);
    wrap.classList.toggle("has-bottom", bottomMore);
  }

  function humanChannelLabel(raw) {
    if (raw === "email") return "mailing list";
    if (raw === "jira_comment") return "JIRA comment";
    return String(raw || "");
  }

  function renderCurrentCard(animate, keepCurrent) {
    var stageLabeling = document.getElementById("view-labeling");
    var stageWelcome = document.getElementById("view-welcome");
    var stageFinish = document.getElementById("view-finish");
    stageWelcome.classList.toggle("hidden", viewMode !== "welcome");
    stageLabeling.classList.toggle("hidden", viewMode !== "labeling");
    stageFinish.classList.toggle("hidden", viewMode !== "finish");

    if (viewMode === "welcome") {
      renderWelcome();
      return;
    }
    if (viewMode === "finish") {
      renderFinish();
      return;
    }

    var filtered = getFilteredIndices(activeFilter);
    var emptyView = document.getElementById("empty-filter-box");
    var activeBox = document.getElementById("active-card-box");
    if (!keepCurrent && filtered.length === 0 && activeFilter !== "all") {
      emptyView.classList.remove("hidden");
      activeBox.classList.add("hidden");
      return;
    }
    emptyView.classList.add("hidden");
    activeBox.classList.remove("hidden");

    var item = dataset.items[currentIndex];
    var st = itemStates[rowKeyForItem(item)] || {
      label: "", unsure: "", reason_code: "", tags: [], note: ""
    };

    var metaPills = document.getElementById("card-meta-pills");
    clearChildren(metaPills);

    if (dataset.mode === "links") {
      metaPills.appendChild(el("span", "pill pill-gold", String(item.ticket_key || "")));
    }
    var matchPlaceholder = null;
    if (dataset.mode === "links") {
      matchPlaceholder = el("span", "pill", "0 mentions");
      metaPills.appendChild(matchPlaceholder);
    }
    if (hasCol("channel") && item.channel) {
      metaPills.appendChild(el("span", "pill", humanChannelLabel(item.channel)));
    }
    var bodyRaw = Object.prototype.hasOwnProperty.call(item, "email_body")
      ? String(item.email_body || "")
      : String(item.scored_text || "");
    if (dataset.mode === "sentiment") {
      var lineCount = bodyRaw.split("\n").length;
      metaPills.appendChild(
        el("span", "pill", String(lineCount) + (lineCount === 1 ? " line" : " lines"))
      );
    }

    var completeNow = Core.isItemComplete(dataset, st);
    var statusState = st.unsure === "1" ? "unsure" : (completeNow ? "labeled" : "unlabeled");
    var statusText = st.unsure === "1"
      ? "Unsure"
      : (completeNow ? "Labeled" : (st.label ? "Needs reason" : "Unlabeled"));
    var statusPill = el("span", "pill pill-status");
    statusPill.setAttribute("data-state", statusState);
    statusPill.appendChild(el("span", "status-dot"));
    statusPill.appendChild(document.createTextNode(statusText));
    metaPills.appendChild(statusPill);

    var jumpBtn = document.getElementById("item-jump-btn");
    if (jumpBtn) {
      jumpBtn.textContent = "Item " + String(currentIndex + 1);
    }

    var ticketPin = document.getElementById("ticket-context-pin");
    var ticketTitleEl = document.getElementById("ticket-title");
    var ticketDescEl = document.getElementById("ticket-desc");
    var hasTicketMeta = dataset.mode === "links" && (
      hasCol("ticket_title") || hasCol("ticket_description_excerpt")
    );
    if (ticketPin && ticketTitleEl && ticketDescEl) {
      if (hasTicketMeta) {
        ticketPin.classList.remove("hidden");
        var titleStr = String(item.ticket_title || "");
        var descStr = String(item.ticket_description_excerpt || "");
        ticketTitleEl.textContent = titleStr;
        ticketTitleEl.classList.toggle("hidden", !titleStr);
        ticketDescEl.textContent = descStr;
        ticketDescEl.classList.toggle("hidden", !descStr.trim());
      } else {
        ticketPin.classList.add("hidden");
      }
    }

    var subjPin = document.getElementById("subject-pin");
    var subjText = document.getElementById("subject-text");
    var totalMatches = 0;
    if (dataset.mode === "links" && hasCol("email_subject")) {
      subjPin.classList.remove("hidden");
      var rawSubj = String(item.email_subject || "");
      if (!rawSubj.trim()) {
        clearChildren(subjText);
        subjText.classList.add("subject-empty");
        subjText.textContent = "No subject line";
      } else {
        subjText.classList.remove("subject-empty");
        totalMatches += appendHighlightedText(subjText, rawSubj, item.ticket_key, true);
      }
    } else {
      subjPin.classList.add("hidden");
    }

    var msgInner = document.getElementById("message-inner");
    totalMatches += appendHighlightedText(
      msgInner,
      bodyRaw,
      item.ticket_key,
      dataset.mode === "links"
    );
    if (matchPlaceholder) {
      matchPlaceholder.textContent =
        String(totalMatches) + (totalMatches === 1 ? " mention" : " mentions");
    }

    var card = document.getElementById("main-card");
    if (animate) {
      card.classList.remove("entering");
      void card.offsetWidth;
      card.classList.add("entering");
    }

    var cardBody = document.getElementById("card-body");
    cardBody.scrollTop = 0;
    if (dataset.mode === "links") {
      var firstMark = msgInner.querySelector("mark.key-mark");
      if (firstMark) {
        var markRect = firstMark.getBoundingClientRect();
        var bodyRect = cardBody.getBoundingClientRect();
        var targetTop = Math.max(
          0,
          cardBody.scrollTop + (markRect.top - bodyRect.top) - cardBody.clientHeight * 0.35
        );
        var reduceMotion = Boolean(
          window.matchMedia &&
          window.matchMedia("(prefers-reduced-motion: reduce)").matches
        );
        if (typeof cardBody.scrollTo === "function") {
          cardBody.scrollTo({ top: targetTop, behavior: reduceMotion ? "auto" : "smooth" });
        } else {
          cardBody.scrollTop = targetTop;
        }
      }
    }
    requestAnimationFrame(updateScrollCues);

    var radios = document.querySelectorAll(".hero-btn");
    for (var r = 0; r < radios.length; r += 1) {
      var rb = radios[r];
      var isChecked = rb.getAttribute("data-value") === st.label;
      rb.setAttribute("aria-checked", isChecked ? "true" : "false");
      rb.setAttribute("tabindex", isChecked || (!st.label && r === 0) ? "0" : "-1");
    }

    var unsureBtn = document.getElementById("unsure-btn");
    if (unsureBtn) {
      unsureBtn.classList.toggle("hidden", !hasCol("unsure"));
      unsureBtn.setAttribute("aria-pressed", st.unsure === "1" ? "true" : "false");
    }

    var noteToggle = document.getElementById("note-toggle-btn");
    var noteDrawer = document.getElementById("note-drawer");
    var noteInput = document.getElementById("note-input");
    var hasNoteCol = hasCol("note");
    if (noteToggle) noteToggle.classList.toggle("hidden", !hasNoteCol);
    if (noteInput) {
      noteInput.value = st.note || "";
      updateNoteCounter();
    }
    updateNoteButtonState(st.note);
    if (!hasNoteCol && noteDrawer) {
      noteDrawer.classList.add("hidden");
    }

    var reasonRow = document.getElementById("reason-tags-row");
    if (reasonRow) {
      var hasReasonCol = dataset.mode === "links" && hasCol("reason_code");
      var showReasonRow = hasReasonCol || (dataset.mode === "links" && hasNoteCol);
      reasonRow.classList.toggle("hidden", !showReasonRow);
      var rButtons = reasonRow.querySelectorAll(".pill-reason");
      for (var p = 0; p < rButtons.length; p += 1) {
        if (hasReasonCol) {
          var rc = rButtons[p].getAttribute("data-reason");
          rButtons[p].setAttribute("aria-pressed", st.reason_code === rc ? "true" : "false");
        } else {
          var tag = rButtons[p].getAttribute("data-tag");
          var active = (st.tags || []).indexOf(tag) !== -1;
          rButtons[p].setAttribute("aria-pressed", active ? "true" : "false");
        }
      }
    }
  }

  function renderWelcome() {
    var prog = Core.computeProgress(dataset.items || [], itemStates, dataset);
    var heading = document.getElementById("welcome-heading");
    var sub = document.getElementById("welcome-sub");
    var actions = document.getElementById("welcome-actions");
    var n = dataset.items.length;
    var lowMin = Math.max(1, Math.round(n * 0.25));
    var highMin = Math.max(lowMin + 1, Math.round(n * 0.5));
    var est = document.getElementById("welcome-estimate");
    if (est) {
      est.textContent =
        "Estimated time: about " + lowMin + " to " + highMin +
        " minutes, in as many sittings as you like.";
    }

    clearChildren(actions);
    if (prog.labeled > 0) {
      heading.textContent = "Welcome back.";
      sub.textContent =
        "You are at item " + String(currentIndex + 1) + " of " + String(n) +
        " (" + String(prog.labeled) + " labeled so far).";
      var btnCont = el("button", "pill pill-primary", "Continue");
      btnCont.type = "button";
      btnCont.addEventListener("click", function () {
        viewMode = "labeling";
        renderCurrentCard(true);
      });
      var btnUnlab = el("button", "pill", "Next unlabeled");
      btnUnlab.type = "button";
      btnUnlab.addEventListener("click", function () {
        var nextIdx = findNextUnlabeled(currentIndex - 1);
        if (nextIdx !== -1) currentIndex = nextIdx;
        viewMode = "labeling";
        renderCurrentCard(true);
      });
      actions.appendChild(btnCont);
      actions.appendChild(btnUnlab);
    } else {
      var hr = new Date().getHours();
      var greet = hr < 12 ? "Good morning." : (hr < 17 ? "Good afternoon." : "Good evening.");
      heading.textContent = greet;
      sub.textContent =
        "Ready when you are. There are " + String(n) +
        " items in " + String(dataset.sheet_name) + ".";
      var btnBegin = el("button", "pill pill-primary", "Begin");
      btnBegin.type = "button";
      btnBegin.addEventListener("click", function () {
        viewMode = "labeling";
        renderCurrentCard(true);
      });
      actions.appendChild(btnBegin);
    }
  }

  function renderFinish() {
    var prog = Core.computeProgress(dataset.items || [], itemStates, dataset);
    var head = document.getElementById("finish-heading");
    var stats = document.getElementById("finish-pills");
    if (head) head.textContent = "All " + String(prog.total) + " labeled.";
    clearChildren(stats);
    stats.appendChild(el("span", "pill pill-pos", String(prog.labeled) + " labeled"));
    stats.appendChild(el("span", "pill pill-warn", String(prog.unsure) + " flagged unsure"));
    var savedLbl = storageBroken ? "In memory only" : "Saved on this device";
    stats.appendChild(el("span", "pill", savedLbl));
  }

  function showToast(text, actionLabel, onAction) {
    var region = document.getElementById("toast-region");
    if (!region) return;
    clearChildren(region);
    var toast = el("div", "toast");
    toast.appendChild(el("span", "", text));
    if (actionLabel && onAction) {
      var act = el("button", "pill pill-accent", actionLabel);
      act.type = "button";
      act.addEventListener("click", function () {
        clearChildren(region);
        onAction();
      });
      toast.appendChild(act);
    }
    region.appendChild(toast);
    setTimeout(function () {
      if (toast.parentNode === region) {
        region.removeChild(toast);
      }
    }, 4000);
  }

  function cancelAutoAdvance() {
    if (autoAdvanceTimer) {
      clearTimeout(autoAdvanceTimer);
      autoAdvanceTimer = null;
    }
    var sweep = document.getElementById("auto-sweep");
    if (sweep) sweep.classList.remove("active");
  }

  function checkMilestones(prevLabeled, nextLabeled, total) {
    if (total <= 0 || nextLabeled <= prevLabeled) return;
    var pct = Math.floor((nextLabeled / total) * 100);
    if (nextLabeled === total && !lastMilestones[100]) {
      lastMilestones[100] = true;
      showToast("All " + String(total) + " labeled. Thank you.", "See summary", function () {
        viewMode = "finish";
        renderCurrentCard(false);
      });
    } else if (pct >= 75 && !lastMilestones[75]) {
      lastMilestones[75] = true;
      showToast("Three quarters done", "Save backup", function () { exportCsv(false); });
    } else if (pct >= 50 && !lastMilestones[50]) {
      lastMilestones[50] = true;
      showToast("Halfway there", "Save backup", function () { exportCsv(false); });
    } else if (pct >= 25 && !lastMilestones[25]) {
      lastMilestones[25] = true;
      showToast("A quarter of the way");
    }
  }

  function pushUndo(rk, snapshot) {
    undoStack.push({
      rowKey: rk,
      index: currentIndex,
      state: {
        label: snapshot.label || "",
        unsure: snapshot.unsure || "",
        reason_code: snapshot.reason_code || "",
        tags: (snapshot.tags || []).slice(),
        note: snapshot.note || ""
      }
    });
    if (undoStack.length > 20) undoStack.shift();
  }

  function runUndo() {
    cancelAutoAdvance();
    if (undoStack.length === 0) {
      showToast("Nothing to undo");
      return;
    }
    var prev = undoStack.pop();
    itemStates[prev.rowKey] = prev.state;
    currentIndex = prev.index;
    viewMode = "labeling";
    persistState();
    renderFiltersAndRibbon();
    renderCurrentCard(false);
    showToast("Undid change to Item " + String(currentIndex + 1));
  }

  function flashChangingRibbon() {
    var ribbon = document.getElementById("progress-ribbon");
    if (!ribbon) return;
    ribbon.classList.add("is-changing");
    setTimeout(function () {
      ribbon.classList.remove("is-changing");
    }, 350);
  }

  function labelWordForToast(value) {
    var opts = dataset.label_options || [];
    for (var i = 0; i < opts.length; i += 1) {
      if (opts[i].value === value) return opts[i].label;
    }
    return value;
  }

  function setLabel(newValue) {
    cancelAutoAdvance();
    var item = dataset.items[currentIndex];
    var rk = rowKeyForItem(item);
    var cur = itemStates[rk];
    var prevProg = Core.computeProgress(dataset.items, itemStates, dataset);
    pushUndo(rk, cur);
    cur.label = newValue;
    if (dataset.mode === "links" && hasCol("reason_code")) {
      if (newValue === "true") {
        cur.reason_code = "SUBSTANTIVE";
        cur.unsure = "0";
      } else {
        if (cur.reason_code === "SUBSTANTIVE") cur.reason_code = "";
        cur.unsure = cur.reason_code === "OTHER" ? "1" : "0";
      }
    } else if (hasCol("unsure") && !cur.unsure) {
      cur.unsure = "0";
    }
    persistState();
    flashChangingRibbon();
    var nextProg = Core.computeProgress(dataset.items, itemStates, dataset);
    renderFiltersAndRibbon();
    renderCurrentCard(false, true);

    var completeNow = Core.isItemComplete(dataset, cur);
    if (nextProg.labeled === nextProg.total && prevProg.labeled < nextProg.total) {
      checkMilestones(prevProg.labeled, nextProg.labeled, nextProg.total);
    } else {
      var msg = (dataset.mode === "links" && hasCol("reason_code") && !completeNow)
        ? "Item " + String(currentIndex + 1) + " set to No. Pick a reason code."
        : "Item " + String(currentIndex + 1) + " set to " + labelWordForToast(newValue) + ".";
      showToast(msg, "Undo", runUndo);
      checkMilestones(prevProg.labeled, nextProg.labeled, nextProg.total);
    }

    if (prefs.auto_advance && completeNow && nextProg.unlabeled > 0) {
      var sweep = document.getElementById("auto-sweep");
      if (sweep) {
        sweep.classList.remove("active");
        void sweep.offsetWidth;
        sweep.classList.add("active");
      }
      autoAdvanceTimer = setTimeout(function () {
        autoAdvanceTimer = null;
        if (sweep) sweep.classList.remove("active");
        goNextUnlabeled(true);
      }, 700);
    }
  }

  function toggleUnsure() {
    cancelAutoAdvance();
    if (!hasCol("unsure")) return;
    var item = dataset.items[currentIndex];
    var rk = rowKeyForItem(item);
    var cur = itemStates[rk];
    var prevProg = Core.computeProgress(dataset.items, itemStates, dataset);
    pushUndo(rk, cur);
    if (dataset.mode === "links" && hasCol("reason_code")) {
      if (cur.unsure !== "1") {
        cur.label = "false";
        cur.reason_code = "OTHER";
        cur.unsure = "1";
      } else {
        cur.unsure = "0";
        if (cur.reason_code === "OTHER") cur.reason_code = "";
      }
    } else {
      cur.unsure = cur.unsure === "1" ? "0" : "1";
    }
    persistState();
    var nextProg = Core.computeProgress(dataset.items, itemStates, dataset);
    renderFiltersAndRibbon();
    renderCurrentCard(false, true);
    checkMilestones(prevProg.labeled, nextProg.labeled, nextProg.total);
  }

  function selectReasonCode(code) {
    cancelAutoAdvance();
    if (dataset.mode !== "links" || !hasCol("reason_code")) return;
    var item = dataset.items[currentIndex];
    var rk = rowKeyForItem(item);
    var cur = itemStates[rk];
    var prevProg = Core.computeProgress(dataset.items, itemStates, dataset);
    pushUndo(rk, cur);
    if (code === "SUBSTANTIVE") {
      cur.label = "true";
      cur.reason_code = "SUBSTANTIVE";
      cur.unsure = "0";
    } else if (code === "OTHER") {
      cur.label = "false";
      cur.reason_code = "OTHER";
      cur.unsure = "1";
    } else {
      cur.label = "false";
      cur.reason_code = code;
      cur.unsure = "0";
    }
    persistState();
    flashChangingRibbon();
    var nextProg = Core.computeProgress(dataset.items, itemStates, dataset);
    renderFiltersAndRibbon();
    renderCurrentCard(false, true);
    if (nextProg.labeled === nextProg.total && prevProg.labeled < nextProg.total) {
      checkMilestones(prevProg.labeled, nextProg.labeled, nextProg.total);
    } else {
      showToast("Item " + String(currentIndex + 1) + ": " + code + ".", "Undo", runUndo);
      checkMilestones(prevProg.labeled, nextProg.labeled, nextProg.total);
    }
  }

  function toggleReasonTag(tag) {
    cancelAutoAdvance();
    if (dataset.mode !== "links" || !hasCol("note")) return;
    var item = dataset.items[currentIndex];
    var rk = rowKeyForItem(item);
    var cur = itemStates[rk];
    pushUndo(rk, cur);
    var pos = cur.tags.indexOf(tag);
    if (pos === -1) cur.tags.push(tag);
    else cur.tags.splice(pos, 1);
    persistState();
    renderCurrentCard(false, true);
  }

  function updateNoteButtonState(noteText) {
    var btn = document.getElementById("note-toggle-btn");
    var lbl = document.getElementById("note-toggle-label");
    var hasText = Boolean(String(noteText || "").trim());
    if (btn) btn.classList.toggle("pill-accent", hasText);
    if (lbl) lbl.textContent = hasText ? "Note (saved)" : "+ Note";
  }

  function updateNoteCounter() {
    var noteInput = document.getElementById("note-input");
    var counter = document.getElementById("note-count");
    if (noteInput && counter) {
      counter.textContent = String(noteInput.value.length) + " / 140";
    }
  }

  function goRelative(delta) {
    cancelAutoAdvance();
    var list = getFilteredIndices(activeFilter);
    var pos = list.indexOf(currentIndex);
    if (
      delta > 0 &&
      Core.computeProgress(dataset.items, itemStates, dataset).unlabeled === 0 &&
      (list.length === 0 || pos === list.length - 1)
    ) {
      viewMode = "finish";
      renderCurrentCard(false);
      return;
    }
    if (list.length === 0) return;
    var nextPos = pos === -1 ? 0 : (pos + delta + list.length) % list.length;
    currentIndex = list[nextPos];
    persistState();
    renderCurrentCard(true);
  }

  function goNextUnlabeled(fromAutoAdvance) {
    cancelAutoAdvance();
    var nextIdx = findNextUnlabeled(currentIndex);
    if (nextIdx === -1) {
      var prog = Core.computeProgress(dataset.items, itemStates, dataset);
      if (!fromAutoAdvance && prog.unlabeled === 0) {
        viewMode = "finish";
        renderCurrentCard(false);
      } else {
        showToast("No unlabeled items remaining in this view");
      }
      return;
    }
    currentIndex = nextIdx;
    persistState();
    renderCurrentCard(true);
  }

  function exportCsv(allowCheck) {
    var prog = Core.computeProgress(dataset.items, itemStates, dataset);
    var partial = prog.unlabeled > 0;
    if (allowCheck && partial) {
      var warnBanner = document.getElementById("export-warn-banner");
      var warnMsg = document.getElementById("export-warn-msg");
      if (warnMsg) {
        warnMsg.textContent =
          String(prog.unlabeled) +
          (prog.unlabeled === 1 ? " item still needs a label" : " items still need a label");
      }
      if (warnBanner) warnBanner.classList.remove("hidden");
      return;
    }
    var rows = Core.buildExportRows(dataset, itemStates);
    var csvString = Core.serializeCsv(dataset.columns, rows);
    var fname = Core.formatExportFilename(dataset.source_filename, partial);
    var blob = new Blob([csvString], { type: "text/csv;charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var link = el("a");
    link.href = url;
    link.download = fname;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(function () {
      URL.revokeObjectURL(url);
    }, 1000);
    var wb = document.getElementById("export-warn-banner");
    if (wb) wb.classList.add("hidden");
    showToast("Downloaded " + fname);
  }

  function openSheet(id) {
    lastFocusBeforeDialog = document.activeElement;
    var sheets = document.querySelectorAll(".backdrop");
    for (var i = 0; i < sheets.length; i += 1) {
      sheets[i].classList.add("hidden");
    }
    var target = document.getElementById(id);
    if (!target) return;
    if (id === "sheet-constellation") renderConstellation();
    target.classList.remove("hidden");
    var firstFocus = target.querySelector("button, input, [tabindex]");
    if (firstFocus) firstFocus.focus();
  }

  function closeAllSheets() {
    var sheets = document.querySelectorAll(".backdrop");
    for (var i = 0; i < sheets.length; i += 1) {
      sheets[i].classList.add("hidden");
    }
    if (lastFocusBeforeDialog && typeof lastFocusBeforeDialog.focus === "function") {
      lastFocusBeforeDialog.focus();
      lastFocusBeforeDialog = null;
    }
  }

  function isSheetOpen() {
    var sheets = document.querySelectorAll(".backdrop");
    for (var i = 0; i < sheets.length; i += 1) {
      if (!sheets[i].classList.contains("hidden")) return true;
    }
    return false;
  }

  function renderConstellation() {
    var grid = document.getElementById("constellation-grid");
    if (!grid) return;
    clearChildren(grid);
    var prog = Core.computeProgress(dataset.items, itemStates, dataset);
    grid.classList.toggle("all-done", prog.total > 0 && prog.labeled === prog.total);
    for (var i = 0; i < dataset.items.length; i += 1) {
      var st = itemStates[rowKeyForItem(dataset.items[i])] || {};
      var isComplete = Core.isItemComplete(dataset, st);
      var dot = el("button", "c-dot");
      dot.type = "button";
      dot.setAttribute(
        "aria-label",
        "Item " + String(i + 1) + (isComplete ? ", labeled" : ", unlabeled")
      );
      dot.setAttribute("data-labeled", isComplete ? "true" : "false");
      dot.setAttribute("data-unsure", st.unsure === "1" ? "true" : "false");
      dot.setAttribute("data-current", i === currentIndex ? "true" : "false");
      dot.setAttribute("data-idx", String(i));
      dot.addEventListener("click", function () {
        currentIndex = Number(this.getAttribute("data-idx"));
        viewMode = "labeling";
        closeAllSheets();
        persistState();
        renderCurrentCard(true);
      });
      grid.appendChild(dot);
    }
  }

  function setupDisplayBindings() {
    var sheet = document.getElementById("sheet-display");
    if (!sheet) return;
    function syncButtons() {
      var opts = sheet.querySelectorAll("[data-pref]");
      for (var i = 0; i < opts.length; i += 1) {
        var b = opts[i];
        var k = b.getAttribute("data-pref");
        var v = b.getAttribute("data-opt");
        var active = String(prefs[k]) === String(v);
        b.classList.toggle("pill-primary", active);
        b.setAttribute("aria-pressed", active ? "true" : "false");
      }
      var aa = document.getElementById("pref-auto-advance");
      if (aa) {
        var aaOn = Boolean(prefs.auto_advance);
        aa.setAttribute("aria-pressed", aaOn ? "true" : "false");
        aa.classList.toggle("pill-primary", aaOn);
        aa.textContent = aaOn ? "On" : "Off";
      }
      var rr = document.getElementById("pref-rest-reminders");
      if (rr) {
        var rrOn = Boolean(prefs.rest_reminders);
        rr.setAttribute("aria-pressed", rrOn ? "true" : "false");
        rr.classList.toggle("pill-primary", rrOn);
        rr.textContent = rrOn ? "On" : "Off";
      }
    }
    sheet.addEventListener("click", function (ev) {
      var btn = ev.target.closest("[data-pref]");
      if (btn) {
        prefs[btn.getAttribute("data-pref")] = btn.getAttribute("data-opt");
        applyPrefs();
        persistPrefs();
        syncButtons();
      }
    });
    document.getElementById("pref-auto-advance").addEventListener("click", function () {
      prefs.auto_advance = !prefs.auto_advance;
      persistPrefs();
      syncButtons();
    });
    document.getElementById("pref-rest-reminders").addEventListener("click", function () {
      prefs.rest_reminders = !prefs.rest_reminders;
      persistPrefs();
      syncButtons();
    });
    syncButtons();
  }

  function setupResumeFlow() {
    var input = document.getElementById("resume-file-input");
    var errBox = document.getElementById("resume-error");
    document.getElementById("resume-trigger-btn").addEventListener("click", function () {
      errBox.classList.add("hidden");
      input.value = "";
      input.click();
    });
    input.addEventListener("change", function () {
      var file = input.files && input.files[0];
      if (!file) return;
      var reader = new FileReader();
      reader.onload = function () {
        var merged = Core.mergeResumeCsv(dataset, itemStates, String(reader.result || ""));
        if (!merged.ok) {
          errBox.textContent = merged.error;
          errBox.classList.remove("hidden");
          return;
        }
        if (merged.conflictCount > 0) {
          pendingConflictMerge = merged;
          document.getElementById("conflict-summary").textContent =
            "Found " + String(merged.conflictCount) + " conflicting labels (" +
            String(merged.filledCount) + " blank items ready to fill).";
          openSheet("sheet-conflict");
        } else {
          itemStates = merged.fillBlanksStates;
          persistState();
          renderFiltersAndRibbon();
          closeAllSheets();
          viewMode = "labeling";
          renderCurrentCard(false);
          showToast("Loaded CSV (" + String(merged.filledCount) + " items filled)");
        }
      };
      reader.readAsText(file, "utf-8");
    });

    document.getElementById("conflict-use-csv").addEventListener("click", function () {
      if (!pendingConflictMerge) return;
      itemStates = pendingConflictMerge.useCsvStates;
      pendingConflictMerge = null;
      persistState();
      renderFiltersAndRibbon();
      closeAllSheets();
      viewMode = "labeling";
      renderCurrentCard(false);
      showToast("Applied labels from CSV");
    });
    document.getElementById("conflict-keep-browser").addEventListener("click", function () {
      if (!pendingConflictMerge) return;
      itemStates = pendingConflictMerge.fillBlanksStates;
      pendingConflictMerge = null;
      persistState();
      renderFiltersAndRibbon();
      closeAllSheets();
      viewMode = "labeling";
      renderCurrentCard(false);
      showToast("Kept browser labels and filled blanks");
    });
    document.getElementById("conflict-cancel").addEventListener("click", function () {
      pendingConflictMerge = null;
      closeAllSheets();
    });
  }

  function resetIdleFocus() {
    if (!focusMode) return;
    document.body.classList.remove("is-idle");
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = setTimeout(function () {
      if (focusMode && !isSheetOpen()) {
        document.body.classList.add("is-idle");
      }
    }, 4000);
  }

  function toggleFocusMode() {
    focusMode = !focusMode;
    document.body.classList.toggle("focus-mode", focusMode);
    if (!focusMode) {
      document.body.classList.remove("is-idle");
      if (idleTimer) clearTimeout(idleTimer);
    } else {
      resetIdleFocus();
    }
    showToast(focusMode ? "Focus mode on (F to exit)" : "Focus mode off");
  }

  function setupEvents() {
    document.querySelector(".seg-track").addEventListener("click", function (ev) {
      var btn = ev.target.closest(".seg-btn");
      if (!btn) return;
      activeFilter = btn.getAttribute("data-filter");
      renderFiltersAndRibbon();
      if (viewMode === "labeling") {
        var matching = getFilteredIndices(activeFilter);
        if (matching.length > 0 && matching.indexOf(currentIndex) === -1) {
          currentIndex = matching[0];
        }
        renderCurrentCard(false, false);
      }
    });

    var heroRadios = document.querySelectorAll(".hero-btn");
    for (var i = 0; i < heroRadios.length; i += 1) {
      heroRadios[i].addEventListener("click", function () {
        setLabel(this.getAttribute("data-value"));
      });
    }

    var unsureBtn = document.getElementById("unsure-btn");
    if (unsureBtn) unsureBtn.addEventListener("click", toggleUnsure);

    var rButtons = document.querySelectorAll(".pill-reason");
    for (var j = 0; j < rButtons.length; j += 1) {
      rButtons[j].addEventListener("click", function () {
        if (hasCol("reason_code")) {
          selectReasonCode(this.getAttribute("data-reason"));
        } else {
          toggleReasonTag(this.getAttribute("data-tag"));
        }
      });
    }

    var noteToggleBtn = document.getElementById("note-toggle-btn");
    if (noteToggleBtn) {
      noteToggleBtn.addEventListener("click", function () {
        cancelAutoAdvance();
        var drawer = document.getElementById("note-drawer");
        var open = drawer.classList.contains("hidden");
        drawer.classList.toggle("hidden", !open);
        var ni = document.getElementById("note-input");
        if (open && ni) ni.focus();
      });
    }

    var noteInput = document.getElementById("note-input");
    if (noteInput) {
      noteInput.addEventListener("focus", cancelAutoAdvance);
      noteInput.addEventListener("input", function () {
        var item = dataset.items[currentIndex];
        itemStates[rowKeyForItem(item)].note = noteInput.value;
        updateNoteCounter();
        updateNoteButtonState(noteInput.value);
        persistState();
      });
      noteInput.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape") {
          ev.stopPropagation();
          noteInput.blur();
        }
      });
    }

    document.getElementById("prev-btn").addEventListener("click", function () { goRelative(-1); });
    document.getElementById("next-btn").addEventListener("click", function () { goRelative(1); });
    document.getElementById("next-unlabeled-btn").addEventListener("click", function () {
      goNextUnlabeled(false);
    });
    document.getElementById("empty-reset-btn").addEventListener("click", function () {
      activeFilter = "all";
      renderFiltersAndRibbon();
      renderCurrentCard(false);
    });

    var cardBody = document.getElementById("card-body");
    cardBody.addEventListener("scroll", updateScrollCues);

    var jumpBtn = document.getElementById("item-jump-btn");
    var jumpInput = document.getElementById("item-jump-input");
    jumpBtn.addEventListener("click", function () {
      jumpBtn.classList.add("hidden");
      jumpInput.classList.remove("hidden");
      jumpInput.value = String(currentIndex + 1);
      jumpInput.focus();
      jumpInput.select();
    });
    function closeJump(commit) {
      if (commit) {
        var parsed = parseInt(jumpInput.value, 10);
        if (!isNaN(parsed) && parsed >= 1 && parsed <= dataset.items.length) {
          currentIndex = parsed - 1;
          persistState();
        }
      }
      jumpInput.classList.add("hidden");
      jumpBtn.classList.remove("hidden");
      renderCurrentCard(false);
    }
    jumpInput.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); closeJump(true); }
      if (ev.key === "Escape") { ev.preventDefault(); closeJump(false); }
    });
    jumpInput.addEventListener("blur", function () { closeJump(false); });

    document.getElementById("display-btn").addEventListener("click", function () {
      openSheet("sheet-display");
    });
    document.getElementById("guide-btn").addEventListener("click", function () {
      if (window.innerWidth >= 1180) {
        prefs.guide_pinned = !prefs.guide_pinned;
        applyPrefs();
        persistPrefs();
      } else {
        openSheet("sheet-guide");
      }
    });
    document.getElementById("rail-close-btn").addEventListener("click", function () {
      prefs.guide_pinned = false;
      applyPrefs();
      persistPrefs();
    });
    document.getElementById("constellation-btn").addEventListener("click", function () {
      openSheet("sheet-constellation");
    });
    document.getElementById("help-btn").addEventListener("click", function () {
      openSheet("sheet-help");
    });
    document.getElementById("export-btn").addEventListener("click", function () {
      var prog = Core.computeProgress(dataset.items, itemStates, dataset);
      if (prog.unlabeled === 0) {
        viewMode = "finish";
        renderCurrentCard(false);
        exportCsv(false);
      } else {
        exportCsv(true);
      }
    });

    document.getElementById("finish-download-btn").addEventListener("click", function () {
      exportCsv(false);
    });
    document.getElementById("finish-review-btn").addEventListener("click", function () {
      viewMode = "labeling";
      renderCurrentCard(false);
    });

    document.getElementById("export-jump-btn").addEventListener("click", function () {
      document.getElementById("export-warn-banner").classList.add("hidden");
      activeFilter = "all";
      renderFiltersAndRibbon();
      viewMode = "labeling";
      goNextUnlabeled(false);
    });
    document.getElementById("export-partial-btn").addEventListener("click", function () {
      exportCsv(false);
    });
    document.getElementById("export-warn-dismiss").addEventListener("click", function () {
      document.getElementById("export-warn-banner").classList.add("hidden");
    });

    document.getElementById("storage-download-btn").addEventListener("click", function () {
      exportCsv(false);
    });
    document.getElementById("show-welcome-btn").addEventListener("click", function () {
      closeAllSheets();
      viewMode = "welcome";
      renderCurrentCard(false);
    });

    document.getElementById("rest-keep-btn").addEventListener("click", function () {
      document.getElementById("rest-banner").classList.add("hidden");
      restSeconds = 0;
    });
    document.getElementById("rest-later-btn").addEventListener("click", function () {
      document.getElementById("rest-banner").classList.add("hidden");
      restSnoozedUntil = Date.now() + 600000;
    });

    var backdrops = document.querySelectorAll(".backdrop");
    for (var b = 0; b < backdrops.length; b += 1) {
      backdrops[b].addEventListener("click", function (ev) {
        if (ev.target === this) closeAllSheets();
      });
    }
    var closeButtons = document.querySelectorAll("[data-close-sheet]");
    for (var cb = 0; cb < closeButtons.length; cb += 1) {
      closeButtons[cb].addEventListener("click", closeAllSheets);
    }

    try {
      window.addEventListener("storage", function (ev) {
        if (ev && ev.key === stateKey && ev.newValue) {
          document.getElementById("tab-banner").classList.remove("hidden");
        }
      });
    } catch (_e) {}

    document.getElementById("tab-reload-btn").addEventListener("click", function () {
      document.getElementById("tab-banner").classList.add("hidden");
      loadPersistedState();
      renderFiltersAndRibbon();
      renderCurrentCard(false);
      showToast("Reloaded latest saved progress");
    });
    document.getElementById("tab-dismiss-btn").addEventListener("click", function () {
      document.getElementById("tab-banner").classList.add("hidden");
    });

    document.addEventListener("mousemove", resetIdleFocus);
    window.addEventListener("resize", renderFiltersAndRibbon);
    document.addEventListener("keydown", function (ev) {
      resetIdleFocus();
      if (isSheetOpen()) {
        if (ev.key === "Escape") {
          ev.preventDefault();
          closeAllSheets();
          return;
        }
        if (ev.key === "Tab") {
          var openBackdrop = document.querySelector(".backdrop:not(.hidden)");
          if (openBackdrop) {
            var focusables = openBackdrop.querySelectorAll(
              "button:not([disabled]), input:not([disabled]), " +
              "textarea:not([disabled]), summary, [tabindex]:not([tabindex='-1'])"
            );
            var visible = [];
            for (var fi = 0; fi < focusables.length; fi += 1) {
              if (focusables[fi].offsetParent !== null) visible.push(focusables[fi]);
            }
            if (visible.length > 0) {
              var firstEl = visible[0];
              var lastEl = visible[visible.length - 1];
              if (ev.shiftKey && document.activeElement === firstEl) {
                ev.preventDefault();
                lastEl.focus();
              } else if (!ev.shiftKey && document.activeElement === lastEl) {
                ev.preventDefault();
                firstEl.focus();
              }
            }
          }
        }
        return;
      }

      var target = ev.target;
      var inInput = target && (target.tagName === "TEXTAREA" || target.tagName === "INPUT");
      if (inInput) return;

      if (target && target.classList && target.classList.contains("hero-btn")) {
        if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
          ev.preventDefault();
          var radios = Array.prototype.slice.call(document.querySelectorAll(".hero-btn"));
          var curIdx = radios.indexOf(target);
          if (curIdx !== -1 && radios.length > 0) {
            var step = ev.key === "ArrowDown" ? 1 : -1;
            var nextRadio = radios[(curIdx + step + radios.length) % radios.length];
            for (var ri = 0; ri < radios.length; ri += 1) {
              radios[ri].setAttribute("tabindex", radios[ri] === nextRadio ? "0" : "-1");
            }
            nextRadio.focus();
          }
          return;
        }
      }

      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z") {
        ev.preventDefault();
        runUndo();
        return;
      }
      if (ev.ctrlKey || ev.altKey || ev.metaKey) return;

      var k = ev.key;
      var low = k.toLowerCase();

      if (viewMode === "labeling") {
        if (dataset.mode === "sentiment") {
          if (k === "1") { ev.preventDefault(); setLabel("negative"); return; }
          if (k === "2") { ev.preventDefault(); setLabel("neutral"); return; }
          if (k === "3") { ev.preventDefault(); setLabel("positive"); return; }
        } else {
          if (low === "y") { ev.preventDefault(); setLabel("true"); return; }
          if (low === "n") { ev.preventDefault(); setLabel("false"); return; }
          if (hasCol("reason_code")) {
            if (low === "s") { ev.preventDefault(); selectReasonCode("SUBSTANTIVE"); return; }
            if (low === "a") { ev.preventDefault(); selectReasonCode("BOT"); return; }
            if (low === "k") { ev.preventDefault(); selectReasonCode("KEY"); return; }
            if (low === "q") { ev.preventDefault(); selectReasonCode("QUOTED"); return; }
            if (low === "h") { ev.preventDefault(); selectReasonCode("HIJACK"); return; }
            if (low === "b") { ev.preventDefault(); selectReasonCode("BULK"); return; }
            if (low === "p") { ev.preventDefault(); selectReasonCode("PASSING"); return; }
            if (low === "o") { ev.preventDefault(); selectReasonCode("OTHER"); return; }
          } else {
            if (low === "s") { ev.preventDefault(); toggleReasonTag("SUBSTANTIVE"); return; }
            if (low === "b") { ev.preventDefault(); toggleReasonTag("BULK"); return; }
            if (low === "q") { ev.preventDefault(); toggleReasonTag("QUOTED"); return; }
            if (low === "p") { ev.preventDefault(); toggleReasonTag("PASSING"); return; }
            if (low === "o") { ev.preventDefault(); toggleReasonTag("OTHER"); return; }
          }
        }
        if (low === "u") { ev.preventDefault(); toggleUnsure(); return; }
        if (k === "ArrowLeft") { ev.preventDefault(); goRelative(-1); return; }
        if (k === "ArrowRight" && ev.shiftKey) {
          ev.preventDefault();
          goNextUnlabeled(false);
          return;
        }
        if (k === "ArrowRight") { ev.preventDefault(); goRelative(1); return; }
        if (k === "/") {
          ev.preventDefault();
          if (hasCol("note")) {
            document.getElementById("note-drawer").classList.remove("hidden");
            noteInput.focus();
          }
          return;
        }
      }

      if (low === "z") { ev.preventDefault(); runUndo(); return; }
      if (k === "?") { ev.preventDefault(); openSheet("sheet-help"); return; }
      if (low === "g") {
        ev.preventDefault();
        if (window.innerWidth >= 1180) {
          prefs.guide_pinned = !prefs.guide_pinned;
          applyPrefs();
          persistPrefs();
        } else {
          openSheet("sheet-guide");
        }
        return;
      }
      if (low === "c") { ev.preventDefault(); openSheet("sheet-constellation"); return; }
      if (low === "f") { ev.preventDefault(); toggleFocusMode(); return; }
      if (low === "t") {
        ev.preventDefault();
        var order = ["paper", "linen", "dusk", "auto"];
        var next = order[(order.indexOf(prefs.theme) + 1) % order.length];
        prefs.theme = next;
        applyPrefs();
        persistPrefs();
        showToast("Theme: " + next);
      }
    });

    setInterval(function () {
      if (viewMode !== "labeling" || !prefs.rest_reminders) return;
      if (Date.now() < restSnoozedUntil) return;
      restSeconds += 15;
      if (restSeconds >= 1200) {
        document.getElementById("rest-banner").classList.remove("hidden");
      }
    }, 15000);
  }

  function bootstrap() {
    initStatesFromDataset();
    var hadSaved = loadPersistedState();
    applyPrefs();
    renderSaveStatus();
    renderFiltersAndRibbon();
    setupDisplayBindings();
    setupResumeFlow();
    setupEvents();

    var prog = Core.computeProgress(dataset.items || [], itemStates, dataset);
    if (prog.total > 0 && prog.labeled === prog.total) {
      lastMilestones = { 25: true, 50: true, 75: true, 100: true };
    }
    viewMode = hadSaved ? "welcome" : "welcome";
    renderCurrentCard(false);
    document.getElementById("demo-pill").classList.toggle("hidden", !dataset.is_demo);
    var railUse = document.getElementById("guide-rail-body");
    var sheetUse = document.getElementById("guide-sheet-body");
    if (railUse && sheetUse) {
      clearChildren(sheetUse);
      for (var ci = 0; ci < railUse.childNodes.length; ci += 1) {
        sheetUse.appendChild(railUse.childNodes[ci].cloneNode(true));
      }
    }
    var appShell = document.getElementById("app-shell");
    if (appShell) {
      appShell.dataset.ready = "true";
    }
  }

  bootstrap();
})();
"""


def build_guide_html(mode: str) -> str:
    """Return static Quick Guide markup aligned with CODEBOOK.md (no user text)."""
    if mode == "sentiment":
        return """
<div class="guide-card">
  <h4>Neutral</h4>
  <p>Matter-of-fact bug reports, status updates, questions, logs, and technical description.</p>
  <span class="guide-example">
    Yetus reports -1 unit: BlockManager timed out after 600s; re-running build.
  </span>
  <span class="guide-example">
    -1 on holding the namespace lock across RPC; please move it outside.
  </span>
  <span class="guide-example">Thanks for the patch, LGTM.</span>
</div>
<div class="guide-card">
  <h4>Negative</h4>
  <p>
    Genuine developer frustration, impatience, blunt criticism, sarcasm, or regret.
    No profanity needed.
  </p>
  <span class="guide-example">
    NodeManager crashes again on startup. Very frustrating to debug; logs show nothing.
  </span>
  <span class="guide-example">
    The same style errors are back a third time. Please stop wasting reviewers time.
  </span>
  <span class="guide-example">Great, another flaky check failure on a docs change. Love that.</span>
</div>
<div class="guide-card">
  <h4>Positive</h4>
  <p>Genuine warmth, appreciation for exceptional effort, celebration, or strong praise.</p>
  <span class="guide-example">
    Excellent work on this release candidate; the docs are in much better shape.
  </span>
  <span class="guide-example">
    Great catch! Huge relief to finally isolate this race over the weekend.
  </span>
</div>
<details class="guide-acc">
  <summary>Edge cases (R1 to R12)</summary>
  <ul class="rule-list">
    <li><span class="rule-pill">R1</span> Clean first: ignore residual quoted lines,
      signatures, footers, diffs, and bot blocks.</li>
    <li><span class="rule-pill">R2</span> No prose left (only code, stack trace,
      diff, URL list, or "done"): neutral.</li>
    <li><span class="rule-pill">R3</span> Technical vocabulary (fail, crash, hang,
      corrupt, regression, Yetus -1): neutral.</li>
    <li><span class="rule-pill">R4</span> Formulae (thanks, LGTM, +1,
      "sorry for the delay", sign-offs): neutral.</li>
    <li><span class="rule-pill">R5</span> Constructive critique and hedged regret
      ("unfortunately") stay neutral.</li>
    <li><span class="rule-pill">R6</span> Negative threshold: explicit frustration,
      rebuke, repeated-neglect grievance, or accusatory question.</li>
    <li><span class="rule-pill">R7</span> Positive threshold: strong praise,
      exceptional-effort thanks, relief/congrats, or 2+ intensity cues.</li>
    <li><span class="rule-pill">R8</span> Sarcasm and irony: label intended polarity
      when a contradiction cue exists; else unsure=1.</li>
    <li><span class="rule-pill">R9</span> Mixed polarity: stronger explicit emotion
      wins; if tied, neutral plus unsure=1.</li>
    <li><span class="rule-pill">R10</span> Emoticons/emoji break ties only;
      never create polarity alone.</li>
    <li><span class="rule-pill">R11</span> Residual noise note codes: PREPROC
      (quotes left), BOT (bot slipped through, neutral), LANG (non-English, unsure=1).</li>
    <li><span class="rule-pill">R12</span> Always give a best-guess sentiment label;
      unsure is a flag, never a fourth class.</li>
  </ul>
</details>
"""
    return """
<div class="guide-card">
  <h4>True link when</h4>
  <p><span class="rule-pill">L3</span> The email has its own prose that reports, asks,
    proposes, or evaluates something about this ticket's content or status
    (patch, design, bug, backport, revert, assignment, release inclusion).</p>
</div>
<div class="guide-card">
  <h4>False positive when</h4>
  <ul>
    <li><span class="rule-pill">L1</span> Automated sender (JIRA notice, QA bot,
      GitHub bot, Jenkins, dependabot).</li>
    <li><span class="rule-pill">L2</span> The key does not exactly match the candidate
      ticket (extra digits or different project).</li>
    <li><span class="rule-pill">L6</span> Key appears only in quoted reply text,
      signature/footer, or bare URL line.</li>
    <li><span class="rule-pill">L7</span> Subject mentions the key but body discusses
      another topic (thread reuse).</li>
    <li><span class="rule-pill">L4</span> Key sits in a list of 3+ keys with no
      per-key prose (changelog, release vote).</li>
    <li><span class="rule-pill">L5</span> Cited only as precedent or "see also" with
      nothing said about this ticket itself.</li>
    <li><span class="rule-pill">L8</span> Still undecided after reading available
      context: No, plus unsure=1.</li>
  </ul>
</div>
<details class="guide-acc" open>
  <summary>Reason codes (reason_code column)</summary>
  <ul class="rule-list">
    <li><span class="rule-pill">SUBSTANTIVE</span> Yes, own prose discusses this ticket (L3).</li>
    <li><span class="rule-pill">BOT</span> No, automated bot sender (L1).</li>
    <li><span class="rule-pill">KEY</span> No, key digits or project mismatch (L2).</li>
    <li><span class="rule-pill">QUOTED</span> No, only in quote, signature, or bare URL (L6).</li>
    <li><span class="rule-pill">HIJACK</span> No, subject mentions key, body is off-topic (L7).</li>
    <li><span class="rule-pill">BULK</span> No, multi-key list, changelog,
      or release vote (L4).</li>
    <li><span class="rule-pill">PASSING</span> No, brief precedent or
      "see also" mention only (L5).</li>
    <li><span class="rule-pill">OTHER</span> No + unsure=1, undecided after context check (L8).</li>
  </ul>
</details>
"""
