#!/usr/bin/env python3
"""Link check for the Markdown files in the working tree.

Relative links must resolve to a file or directory git knows about, so a
fresh clone can follow them. A fragment that points into a Markdown file must
match one of its heading anchors (GitHub slugs, best effort). Links into a
submodule are counted but not resolved.

External links are only requested with --external. Statuses that say nothing
about the link (401, 403, 408, 429, 5xx, network errors) are reported as
unverifiable instead of broken.

Exit codes: 0 clean, 1 broken link(s), 2 usage error.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import http.client
import pathlib
import sys
import urllib.error
import urllib.request

from markdown_links import (
    UsageError,
    Worktree,
    classify,
    extract_links,
    load_worktree,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
USER_AGENT = "claude-code-multimodel-link-check"
FETCH_TIMEOUT = 20
UNVERIFIABLE_STATUSES = {401, 403, 408, 429}

Broken = tuple[str, int, str, str]


def check_worktree(
    tree: Worktree,
) -> tuple[list[Broken], collections.Counter, list[str]]:
    """Return (broken links, link counts per kind, unique external destinations)."""
    broken: list[Broken] = []
    counts: collections.Counter = collections.Counter()
    external: list[str] = []
    seen: set[Broken] = set()
    for source in sorted(tree.markdown):
        for line_no, destination in extract_links(tree.markdown[source]):
            if (source, line_no, destination) in seen:
                continue
            seen.add((source, line_no, destination))
            kind, reason = classify(source, destination, tree)
            counts[kind] += 1
            if reason:
                broken.append((source, line_no, destination, reason))
            elif kind == "external" and destination not in external:
                external.append(destination)
    return broken, counts, external


def fetch(url: str) -> int | None:
    """HTTP status of url; None when the server could not be reached."""
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-4095"}
    )
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return None


def check_external(urls: list[str]) -> dict[str, list[str]]:
    """Group external destinations by result: ok, broken, unverifiable."""
    result: dict[str, list[str]] = {"ok": [], "broken": [], "unverifiable": []}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for url, status in zip(urls, pool.map(fetch, urls)):
            if status is None or status in UNVERIFIABLE_STATUSES or status >= 500:
                result["unverifiable"].append(url)
            elif status >= 400:
                result["broken"].append(url)
            else:
                result["ok"].append(url)
    return result


def run(root: pathlib.Path, external: bool = False, out=None) -> int:
    out = out if out is not None else sys.stdout
    tree = load_worktree(root)
    broken, counts, external_urls = check_worktree(tree)
    findings = [
        f"{source}:{line_no}: {reason} -> {destination}"
        for source, line_no, destination, reason in broken
    ]

    if external:
        result = check_external(external_urls)
        findings += [f"external link returns an error status -> {url}" for url in result["broken"]]
        print(
            f"External links: {len(result['ok'])} ok, {len(result['broken'])} broken, "
            f"{len(result['unverifiable'])} unverifiable.",
            file=out,
        )
        for url in result["unverifiable"]:
            print(f"  ? {url}", file=out)

    if findings:
        print(f"Link check FAILED with {len(findings)} broken link(s):", file=out)
        for item in findings:
            print(f"  - {item}", file=out)
        return 1

    print(
        f"Link check PASSED: {sum(counts.values())} link(s) across "
        f"{len(tree.markdown)} Markdown file(s): "
        f"{counts['relative']} relative, {counts['anchor']} anchor, "
        f"{counts['submodule']} submodule, {counts['external']} external.",
        file=out,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Link check for the Markdown files")
    parser.add_argument(
        "--repo",
        type=pathlib.Path,
        default=REPO_ROOT,
        help="repository to check (default: the one this script belongs to)",
    )
    parser.add_argument(
        "--external",
        action="store_true",
        help="also request external links (needs network access)",
    )
    args = parser.parse_args(argv)
    try:
        return run(args.repo, external=args.external)
    except UsageError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
