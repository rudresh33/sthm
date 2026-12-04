"""Repository hygiene tests: raw-data guards, fixture domains, notebook outputs, language."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

RAW_EXTENSIONS = {".mbox", ".eml", ".parquet", ".gz"}
BINARY_EXTENSIONS = {
    ".mbox",
    ".eml",
    ".parquet",
    ".gz",
    ".joblib",
    ".png",
    ".jpg",
    ".jpeg",
    ".ico",
    ".pyc",
}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
BANNED_CAUSAL_RE = re.compile(
    r"\b(?:causes|caused|causing|drives|driven\s+by|leads\s+to|led\s+to|impact\s+of|effect\s+of)\b",
    re.IGNORECASE,
)


def _repo_files(repo_root: Path) -> list[Path]:
    """List tracked and non-ignored repo files without failing when git index is empty."""
    files: set[Path] = set()
    for args in (
        ["git", "ls-files"],
        ["git", "ls-files", "--others", "--exclude-standard"],
    ):
        proc = subprocess.run(
            args,
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                rel = line.strip()
                if rel:
                    candidate = repo_root / rel
                    if candidate.is_file():
                        files.add(candidate)

    if not files:
        for candidate in repo_root.rglob("*"):
            if not candidate.is_file():
                continue
            rel_parts = candidate.relative_to(repo_root).parts
            if any(
                part in {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache"}
                for part in rel_parts
            ):
                continue
            if (
                rel_parts[0] == "data"
                and candidate.relative_to(repo_root).as_posix() != "data/manifest.json"
            ):
                continue
            files.add(candidate)
    return sorted(files)


def test_no_raw_data_tracked(repo_root: Path) -> None:
    violations: list[str] = []
    for path in _repo_files(repo_root):
        rel = path.relative_to(repo_root).as_posix()
        is_fixture = rel.startswith("tests/fixtures/")
        if not is_fixture and (path.suffix.lower() in RAW_EXTENSIONS or rel.endswith(".jsonl.gz")):
            violations.append(rel)
        if rel.startswith("data/") and rel != "data/manifest.json":
            violations.append(rel)
    assert not violations, f"Raw or unignored data files present: {violations}"


def test_fixtures_only_example_domains(fixtures_dir: Path) -> None:
    bad_domains: list[tuple[str, str]] = []
    for path in sorted(fixtures_dir.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        for domain in EMAIL_RE.findall(text):
            low = domain.lower()
            if not (
                low in {"example.org", "example.com"}
                or low.endswith((".example.org", ".example.com"))
            ):
                bad_domains.append((path.relative_to(fixtures_dir).as_posix(), domain))
    assert not bad_domains, f"Non-example domains found in fixtures: {bad_domains}"


def test_notebooks_have_empty_outputs(repo_root: Path) -> None:
    for nb_path in sorted(repo_root.rglob("*.ipynb")):
        if ".venv" in nb_path.parts or ".ipynb_checkpoints" in nb_path.parts:
            continue
        notebook = json.loads(nb_path.read_text(encoding="utf-8"))
        for idx, cell in enumerate(notebook.get("cells", [])):
            assert not cell.get("outputs"), f"{nb_path} cell {idx} has non-empty outputs"


def test_no_em_or_en_dashes(repo_root: Path) -> None:
    offenders: list[str] = []
    for path in _repo_files(repo_root):
        if path.suffix.lower() in BINARY_EXTENSIONS or path.name == "uv.lock":
            continue
        text = path.read_text(encoding="utf-8")
        if "\u2014" in text or "\u2013" in text:
            offenders.append(path.relative_to(repo_root).as_posix())
    assert not offenders, f"Em-dash or en-dash found in: {offenders}"


def test_docs_language(repo_root: Path) -> None:
    candidates: list[Path] = []
    for fixed in ("README.md", "artifacts/report.md"):
        p = repo_root / fixed
        if p.is_file():
            candidates.append(p)
    for folder in ("docs", "studies"):
        base = repo_root / folder
        if base.is_dir():
            candidates.extend(sorted(base.rglob("*.md")))

    for path in candidates:
        raw = path.read_text(encoding="utf-8")
        assert "\u2014" not in raw and "\u2013" not in raw, f"Dash violation in {path}"
        cleaned = re.sub(r"\beffect\s+size\b", "effect_size", raw, flags=re.IGNORECASE)
        match = BANNED_CAUSAL_RE.search(cleaned)
        assert match is None, f"Banned causal phrasing {match.group(0)!r} in {path}"
