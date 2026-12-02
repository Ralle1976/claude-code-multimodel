#!/usr/bin/env python3
"""Generic public repository hygiene checker.

Scans the working tree for accidental leaks before commits or in CI:
- Secret/token formats and private key blocks
- Tracked .env files (excluding .env.example/.env.sample/.env.template)
- Tracked Python bytecode caches (*.pyc/*.pyo)
- Absolute local user/drive paths (Windows, WSL/MSYS drive mounts, Linux, macOS)
- Non-example RFC1918 private IPv4 addresses
- Generic AI/agent local configuration artifacts and trailers
- Optional extra denylist entries via HYGIENE_EXTRA_DENYLIST_FILE

The rules live in hygiene_rules.py and are shared with check_history_hygiene.py,
which applies them to every blob in the git history.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

from hygiene_rules import check_file_content, check_filename, load_extra_denylist

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def list_working_tree_files(root: pathlib.Path) -> list[pathlib.Path]:
    """List tracked and non-ignored untracked files via git, with rglob fallback."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=root,
            capture_output=True,
            check=True,
        )
        raw_items = proc.stdout.decode("utf-8", errors="replace").split("\0")
        files: list[pathlib.Path] = []
        # an unmerged path is listed once per index stage
        for item in dict.fromkeys(raw_items):
            if not item:
                continue
            p = root / item
            if p.is_file() and not p.is_symlink():
                files.append(p)
        return sorted(files)
    except Exception:
        skip_dirs = {".git", "node_modules", ".venv", "venv", "__pycache__"}
        files = []
        for p in sorted(root.rglob("*")):
            if any(part in skip_dirs for part in p.parts):
                continue
            if p.is_file() and not p.is_symlink():
                files.append(p)
        return files


def main(root: pathlib.Path | None = None) -> int:
    root = root or REPO_ROOT
    extra_rules = load_extra_denylist()
    files = list_working_tree_files(root)
    findings: list[str] = []

    for file_path in files:
        rel_posix = file_path.relative_to(root).as_posix()
        findings.extend(check_filename(rel_posix, file_path))
        findings.extend(check_file_content(rel_posix, file_path, extra_rules))

    if findings:
        print(f"Hygiene check FAILED with {len(findings)} finding(s):", file=sys.stderr)
        for item in findings:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print(f"Hygiene check PASSED: 0 findings across {len(files)} file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
