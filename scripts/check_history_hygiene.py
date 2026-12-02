#!/usr/bin/env python3
"""Zero-leak check for the git history.

Applies the shared rules (hygiene_rules.py) to every blob reachable from the
selected refs, so it reports leaks that were removed from the working tree but
are still recoverable from the history.

- Findings are grouped per blob (path@sha) and name only the rule, never the
  matched value.
- --baseline FILE lists blob ids whose findings are known and accepted (for
  example until a history rewrite). They are counted but do not fail the check,
  so any new leak is caught immediately. The check still fails when a baselined
  blob is current file content at the tip of the scanned refs: the baseline is
  meant for superseded versions only.

Exit codes: 0 clean, 1 findings, 2 usage error.
"""

from __future__ import annotations

import argparse
import collections
import pathlib
import subprocess
import sys

from hygiene_rules import BINARY_EXTENSIONS, check_filename, check_text

ALL_REFS = ["--all"]


class UsageError(Exception):
    """Bad invocation; the message is safe to print."""


def git(repo: pathlib.Path, *args: str, data: bytes | None = None) -> bytes:
    try:
        proc = subprocess.run(
            ["git", *args], cwd=repo, input=data, capture_output=True
        )
    except OSError as exc:
        raise UsageError(f"cannot run git in {repo}: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise UsageError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout


def reachable_blobs(repo: pathlib.Path, refs: list[str]) -> list[tuple[str, str]]:
    """Return (path, blob_id) for every blob reachable from refs."""
    path_of: dict[str, str] = {}
    listing = git(repo, "rev-list", "--objects", *refs).decode("utf-8", "replace")
    for line in listing.splitlines():
        object_id, _, path = line.partition(" ")
        path_of.setdefault(object_id, path)
    if not path_of:
        return []

    types = git(
        repo,
        "cat-file",
        "--batch-check",
        data=("\n".join(path_of) + "\n").encode(),
    )
    blobs: list[tuple[str, str]] = []
    for line in types.decode("utf-8", "replace").splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[1] == "blob":
            blobs.append((path_of[fields[0]], fields[0]))
    return blobs


def iter_blob_contents(repo: pathlib.Path, blob_ids: list[str]):
    """Yield the raw content of each blob, in the given order."""
    proc = subprocess.Popen(
        ["git", "cat-file", "--batch"],
        cwd=repo,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        for blob_id in blob_ids:
            proc.stdin.write(blob_id.encode("ascii") + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) < 3:
                raise UsageError(f"could not read blob {blob_id}")
            content = proc.stdout.read(int(header[2]))
            proc.stdout.read(1)  # newline git appends after every object
            yield content
    finally:
        proc.stdin.close()
        proc.stdout.close()
        proc.wait()


def scan_history(
    repo: pathlib.Path, refs: list[str]
) -> tuple[int, int, int, list[tuple[str, str, dict[str, int]]]]:
    """Scan every text blob reachable from refs.

    Returns (commit_count, blob_count, binary_skipped, findings) with findings
    as a list of (path, blob_id, {rule: hits}).
    """
    commit_count = int(git(repo, "rev-list", "--count", *refs).split()[0])
    blobs = reachable_blobs(repo, refs)
    findings: list[tuple[str, str, dict[str, int]]] = []
    binary_skipped = 0

    contents = iter_blob_contents(repo, [blob_id for _, blob_id in blobs])
    for (path, blob_id), content in zip(blobs, contents):
        if pathlib.PurePosixPath(path).suffix.lower() in BINARY_EXTENSIONS or b"\x00" in content:
            binary_skipped += 1
            continue
        hits = check_filename(path, pathlib.PurePosixPath(path))
        hits += check_text(path, content.decode("utf-8", "ignore"), [])
        rules = collections.Counter(item.rsplit(": ", 1)[-1] for item in hits)
        if rules:
            findings.append((path, blob_id, dict(rules)))
    return commit_count, len(blobs), binary_skipped, findings


def load_baseline(path: pathlib.Path) -> set[str]:
    """Read the accepted blob ids from a baseline file (# starts a comment)."""
    if not path.is_file():
        raise UsageError(f"baseline file not found: {path}")
    lines = path.read_text(encoding="utf-8").splitlines()
    return {line.strip() for line in lines if line.strip() and not line.startswith("#")}


def tip_blobs(repo: pathlib.Path, refs: list[str]) -> set[str]:
    """Blob ids that are still file content at the tip of the scanned refs."""
    tips = git(repo, "rev-parse", "--all", "HEAD").decode().split() if refs == ALL_REFS else refs
    ids: set[str] = set()
    for tip in tips:
        for entry in git(repo, "ls-tree", "-r", "-z", tip).split(b"\0"):
            fields = entry.partition(b"\t")[0].split()  # mode, type, object id
            if len(fields) == 3 and fields[1] == b"blob":
                ids.add(fields[2].decode())
    return ids


def run(
    repo: pathlib.Path,
    refs: list[str],
    baseline: set[str] | None = None,
    out=None,
) -> int:
    baseline = baseline or set()
    out = out if out is not None else sys.stdout
    commit_count, blob_count, binary_skipped, findings = scan_history(repo, refs)
    accepted = [item for item in findings if item[1] in baseline]
    new = [item for item in findings if item[1] not in baseline]
    live: list[tuple[str, str]] = []
    if accepted:
        tip = tip_blobs(repo, refs)
        live = sorted((path, blob_id) for path, blob_id, _ in accepted if blob_id in tip)

    print(
        f"Scanned {commit_count} commit(s) reachable from {' '.join(refs)}: "
        f"{blob_count} blob(s), {binary_skipped} skipped as binary.",
        file=out,
    )
    if accepted:
        print(f"Known findings accepted by baseline: {len(accepted)} blob(s).", file=out)
    if live:
        print(
            "History hygiene check FAILED: baselined blob(s) with known findings are "
            "current file content at the tip of the scanned refs:",
            file=out,
        )
        for path, blob_id in live:
            print(f"  - {path}@{blob_id[:12]}", file=out)
    if new:
        print(f"History hygiene check FAILED with findings in {len(new)} blob(s):", file=out)
        for path, blob_id, rules in sorted(new):
            summary = ", ".join(f"{rule} ({count} hit(s))" for rule, count in sorted(rules.items()))
            print(f"  - {path}@{blob_id[:12]}: {summary}", file=out)
        print(
            "Locate the commits with: git log --all --oneline --find-object=<blob-id>",
            file=out,
        )
    if live or new:
        return 1

    print(
        "History hygiene check PASSED: 0 new finding(s), no baselined finding is live.",
        file=out,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-leak check for the git history")
    parser.add_argument(
        "--repo",
        type=pathlib.Path,
        default=pathlib.Path.cwd(),
        help="repository to scan (default: current directory)",
    )
    parser.add_argument(
        "--ref",
        action="append",
        help="commit, branch or tag to scan; repeatable (default: all refs)",
    )
    parser.add_argument(
        "--baseline",
        type=pathlib.Path,
        help="file listing blob ids whose findings are accepted",
    )
    args = parser.parse_args(argv)
    try:
        baseline = load_baseline(args.baseline) if args.baseline else set()
        return run(args.repo, args.ref or ALL_REFS, baseline)
    except UsageError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
