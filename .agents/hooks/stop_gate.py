"""Stop hook gate for STHM: runs ruff check and pytest -x on code changes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

GATE_TIMEOUT_SECONDS = 60
TAIL_LINES = 40


def _emit(payload: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _run_cmd(cmd: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return proc.returncode, combined.strip()


def _tail(text: str, n: int = TAIL_LINES) -> str:
    lines = text.splitlines()
    return "\n".join(lines[-n:]) if lines else "(no output)"


def main() -> int:
    raw = sys.stdin.read().strip()
    data: dict[str, object] = {}
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except json.JSONDecodeError:
            data = {}

    if data.get("continuationActive") is True:
        _emit({})
        return 0

    repo_root = Path(__file__).resolve().parents[2]
    os.chdir(repo_root)

    status_code, status_out = _run_cmd(
        ["git", "status", "--porcelain", "--", "src", "tests", "pyproject.toml"],
        cwd=repo_root,
        timeout=15,
    )
    if status_code != 0 or not status_out.strip():
        _emit({})
        return 0

    checks = [
        [sys.executable, "-m", "ruff", "check", "src", "tests"],
        [sys.executable, "-m", "pytest", "-x"],
    ]
    for cmd in checks:
        try:
            rc, output = _run_cmd(cmd, cwd=repo_root, timeout=GATE_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _emit(
                {
                    "decision": "continue",
                    "reason": f"STHM gate failed, fix before finishing:\nTimed out: {' '.join(cmd)}",
                }
            )
            return 0
        if rc != 0:
            _emit(
                {
                    "decision": "continue",
                    "reason": f"STHM gate failed, fix before finishing:\n{_tail(output)}",
                }
            )
            return 0

    _emit({})
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # pragma: no cover - defensive hook fallback
        sys.stderr.write(f"stop_gate internal error: {exc}\n")
        _emit({})
        raise SystemExit(0)
