"""Link extraction and classification for the Markdown link check.

Every link falls into exactly one kind:
- relative: a path inside the working tree, with an optional fragment
- anchor: a fragment-only link into the same file
- submodule: a path below a submodule root, which is not checked out here
- external: a destination with a URL scheme or a protocol-relative one
"""

from __future__ import annotations

import collections
import dataclasses
import pathlib
import posixpath
import re
import subprocess
import urllib.parse

GITLINK_MODE = "160000"


class UsageError(Exception):
    """Bad invocation; the message is safe to print."""


@dataclasses.dataclass
class Worktree:
    """What git lists in the working tree, plus the text of the Markdown files."""

    files: set[str]
    gitlinks: set[str]
    directories: set[str]
    markdown: dict[str, str]


def git_paths(root: pathlib.Path) -> list[tuple[str, str]]:
    """Return (mode, path) for tracked and non-ignored untracked files."""
    try:
        listing = subprocess.run(
            ["git", "ls-files", "--stage", "--others", "--exclude-standard", "-z"],
            cwd=root,
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise UsageError(f"cannot list files with git in {root}: {exc}") from exc
    entries = []
    for item in listing.decode("utf-8", errors="replace").split("\0"):
        if not item:
            continue
        # "mode sha stage\tpath" for tracked entries, the bare path for untracked ones
        meta, _, path = item.partition("\t")
        entries.append((meta.split()[0], path) if path else ("", item))
    return entries


def load_worktree(root: pathlib.Path) -> Worktree:
    files: set[str] = set()
    gitlinks: set[str] = set()
    for mode, path in git_paths(root):
        (gitlinks if mode == GITLINK_MODE else files).add(path)
    directories = {
        parent.as_posix()
        for path in files | gitlinks
        for parent in pathlib.PurePosixPath(path).parents
        if parent != pathlib.PurePosixPath(".")
    }
    markdown = {}
    for path in sorted(files):
        if not path.lower().endswith(".md"):
            continue
        try:
            markdown[path] = (root / path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise UsageError(f"cannot read {path}: git lists it, the working tree does not ({exc.strerror})") from exc
    return Worktree(files, gitlinks, directories, markdown)


LABEL = r"(?:\\.|[^\]\\])*"
DESTINATION = r"(?:<[^<>\s]*>|(?:\\.|[^()\s]|\([^()\s]*\))*)"
INLINE_LINK_RX = re.compile(
    rf"!?\[{LABEL}\]\(\s*(?P<destination>{DESTINATION})"
    rf"(?:\s+(?:\"[^\"<>]*\"|'[^'<>]*'))?\s*\)"
)
DEFINITION_RX = re.compile(
    rf"^[ \t]{{0,3}}(?P<ref>\[(?P<id>{LABEL})\]):[ \t]*(?P<destination><[^<>\s]*>|\S+)",
    re.MULTILINE,
)
REFERENCE_RX = re.compile(rf"!?\[(?P<label>{LABEL})\](?P<ref>\[(?P<id>{LABEL})\])")
# A shortcut label stays on one line; a lone "[" without "]" must not swallow
# the next line.
SHORTCUT_RX = re.compile(r"(?<!\\)\[(?P<id>(?:\\.|[^\]\\])*)\](?![\(\[])")
HTML_LINK_RX = re.compile(
    r"\b(?:href|src)[ \t]*=[ \t]*[\"'](?P<destination>[^\"']+)[\"']", re.IGNORECASE
)
AUTOLINK_RX = re.compile(r"<(?P<destination>[A-Za-z][A-Za-z0-9+.-]*:[^<>\s]+)>")
HTML_ID_RX = re.compile(r"\b(?:id|name)[ \t]*=[ \t]*[\"']([^\"']+)[\"']")
HEADING_RX = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$")
SCHEME_RX = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
LINE_ANCHOR_RX = re.compile(r"L\d+(?:-L\d+)?")


def strip_code(text: str) -> str:
    """Blank out fenced blocks and inline code, keeping every character in place."""
    lines: list[str] = []
    fence: str | None = None
    for line in text.split("\n"):
        marker = re.match(r"^[ \t]{0,3}(`{3,}|~{3,})", line)
        if fence is not None:
            lines.append("")
            closes = marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence)
            if closes:
                fence = None
        elif marker:
            fence = marker.group(1)
            lines.append("")
        else:
            lines.append(re.sub(r"`+[^`]*`+", lambda m: " " * len(m.group(0)), line))
    return "\n".join(lines)


def slug(title: str) -> str:
    """GitHub-style heading anchor: lowercase, punctuation dropped, spaces as dashes."""
    title = title.replace("`", "").lower()
    return re.sub(r"[^\w\s-]", "", title).strip().replace(" ", "-")


def heading_anchors(markdown: str) -> set[str]:
    anchors: set[str] = set(HTML_ID_RX.findall(markdown))
    seen: collections.Counter[str] = collections.Counter()
    for line in markdown.split("\n"):
        heading = HEADING_RX.match(line)
        if heading:
            base = slug(heading.group(1))
            anchors.add(f"{base}-{seen[base]}" if seen[base] else base)
            seen[base] += 1
    return anchors


def normalize_label(label: str) -> str:
    return re.sub(r"\s+", " ", label).strip().lower()


def extract_links(text: str) -> list[tuple[int, str]]:
    """Return (line number, destination) for every link in Markdown text."""
    text = strip_code(text)
    # [^id]: is a footnote definition, not a link definition.
    definitions = {
        normalize_label(m.group("id")): m.group("destination")
        for m in DEFINITION_RX.finditer(text)
        if not m.group("id").startswith("^")
    }
    found: list[tuple[int, str]] = []

    def add(match: re.Match, destination: str) -> None:
        if destination.startswith("<") and destination.endswith(">"):
            destination = destination[1:-1]
        if destination:
            found.append((text.count("\n", 0, match.start()) + 1, destination))

    for match in INLINE_LINK_RX.finditer(text):
        add(match, match.group("destination"))
    references = list(REFERENCE_RX.finditer(text))
    for match in references:
        add(match, definitions.get(normalize_label(match.group("id") or match.group("label")), ""))
    # The [id] half of a full reference link and the [id] of a definition line
    # are not shortcut links of their own.
    taken = {match.span("ref") for match in references}
    taken.update(match.span("ref") for match in DEFINITION_RX.finditer(text))
    for match in SHORTCUT_RX.finditer(text):
        if match.span() not in taken:
            add(match, definitions.get(normalize_label(match.group("id")), ""))
    for match in HTML_LINK_RX.finditer(text):
        add(match, match.group("destination"))
    for match in AUTOLINK_RX.finditer(text):
        add(match, match.group("destination"))
    found.sort()  # document order, not grouped by link form
    return found


def classify(source: str, destination: str, tree: Worktree) -> tuple[str, str | None]:
    """Return (kind, reason); the reason is set only when the link is broken."""
    if SCHEME_RX.match(destination) or destination.startswith("//"):
        return "external", None

    path, _, fragment = destination.partition("#")
    path = urllib.parse.unquote(path)
    fragment = urllib.parse.unquote(fragment)
    target = source
    if path:
        target = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
        if target.startswith(".."):
            return "relative", "target is outside the repository"
        if any(target == link or target.startswith(link + "/") for link in tree.gitlinks):
            return "submodule", None
        if target not in tree.files and target not in tree.directories:
            return "relative", "target not found in the working tree"

    kind = "anchor" if not path else "relative"
    target_text = tree.markdown.get(target)
    if fragment and target_text is not None and not LINE_ANCHOR_RX.fullmatch(fragment):
        if fragment not in heading_anchors(target_text):
            return kind, f"anchor #{fragment} not found in {target}"
    return kind, None
