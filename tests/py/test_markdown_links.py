"""Unit and end-to-end tests for the Markdown link check."""

import http.client
import unittest
import urllib.error
from unittest import mock

import helpers
import check_markdown_links as links
from markdown_links import (
    Worktree,
    classify,
    extract_links,
    heading_anchors,
    load_worktree,
    slug,
)

SAMPLE = "\n".join(
    [
        "# Title",  # 1
        "[inline](docs/a.md)",  # 2
        "[full][ref]",  # 3
        "[collapsed][]",  # 4
        "[shortcut]",  # 5
        "![image]",  # 6
        "<https://example.com/x>",  # 7
        '<a href="setup.html">x</a>',  # 8
        "[ref]: docs/b.md",  # 9
        "[collapsed]: docs/c.md",  # 10
        "[image]: img.png",  # 11
        "[^1]: footnote text",  # 12
        "A note[^1].",  # 13
        "```",  # 14
        "[fenced](missing.md)",  # 15
        "```",  # 16
        "and `[inline](missing.md)` stays code",  # 17
    ]
)


class ExtractLinks(unittest.TestCase):
    def test_link_forms(self):
        self.assertEqual(
            extract_links(SAMPLE),
            [
                (2, "docs/a.md"),
                (3, "docs/b.md"),
                (4, "docs/c.md"),
                (6, "img.png"),
                (7, "https://example.com/x"),
                (8, "setup.html"),
            ],
        )

    def test_labels_ignore_case_and_spacing(self):
        text = "[Guide][the   guide]\n[The   Guide]: docs/g.md\n"
        self.assertEqual(extract_links(text), [(1, "docs/g.md")])

    def test_heading_anchors(self):
        self.assertEqual(slug("What's new? (v2)"), "whats-new-v2")
        markdown = '# Title\n\n## Setup\n\n## Setup\n\n<a id="install"></a>\n'
        self.assertEqual(heading_anchors(markdown), {"title", "setup", "setup-1", "install"})
        # GitHub keeps letters with accents
        self.assertEqual(slug("Grundlagen: Übersicht"), "grundlagen-übersicht")


class Classify(unittest.TestCase):
    def setUp(self):
        self.tree = Worktree(
            files={"README.md", "docs/guide.md", "LICENSE"},
            gitlinks={"plugins/demo"},
            directories={"docs", "plugins"},
            markdown={"README.md": "# Home\n\n## Setup\n", "docs/guide.md": "# Guide\n"},
        )

    def test_working_links(self):
        for destination in (
            "LICENSE",
            "docs/guide.md",
            "docs/guide.md#guide",
            "docs/guide.md#L10-L20",
            "docs/../LICENSE",
        ):
            with self.subTest(destination=destination):
                self.assertEqual(classify("README.md", destination, self.tree), ("relative", None))

    def test_anchor_only_link(self):
        self.assertEqual(classify("README.md", "#setup", self.tree), ("anchor", None))
        self.assertEqual(
            classify("README.md", "#nope", self.tree),
            ("anchor", "anchor #nope not found in README.md"),
        )

    def test_broken_relative_links(self):
        self.assertEqual(
            classify("README.md", "missing.md", self.tree),
            ("relative", "target not found in the working tree"),
        )
        self.assertEqual(
            classify("README.md", "docs/guide.md#missing", self.tree),
            ("relative", "anchor #missing not found in docs/guide.md"),
        )
        self.assertEqual(
            classify("README.md", "../outside.md", self.tree),
            ("relative", "target is outside the repository"),
        )
        self.assertEqual(
            classify("docs/guide.md", "../README.md", self.tree), ("relative", None)
        )

    def test_submodule_and_external_links(self):
        self.assertEqual(classify("README.md", "plugins/demo/README.md", self.tree), ("submodule", None))
        for destination in ("https://example.org/a", "ftp://example.org/b", "//cdn.example.org/c.js"):
            with self.subTest(destination=destination):
                self.assertEqual(classify("README.md", destination, self.tree), ("external", None))


class CheckWorktree(unittest.TestCase):
    def test_broken_links_and_counts(self):
        tree = Worktree(
            files={"README.md", "docs/guide.md", "LICENSE"},
            gitlinks={"plugins/demo"},
            directories={"docs", "plugins"},
            markdown={
                "README.md": (
                    "[guide](docs/guide.md#missing)\n[license](LICENSE)\n"
                    "[demo](plugins/demo/README.md)\n"
                ),
                "docs/guide.md": "# Guide\n",
            },
        )
        broken, counts, external = links.check_worktree(tree)
        self.assertEqual(
            broken, [("README.md", 1, "docs/guide.md#missing", "anchor #missing not found in docs/guide.md")]
        )
        self.assertEqual(counts, {"relative": 2, "submodule": 1})
        self.assertEqual(external, [])

    def test_external_groups_by_status(self):
        statuses = {
            "https://a.example/ok": 200,
            "https://a.example/gone": 404,
            "https://a.example/login": 401,
            "https://a.example/flaky": 503,
            "https://a.example/down": None,
        }
        with mock.patch.object(links, "fetch", side_effect=statuses.__getitem__):
            result = links.check_external(list(statuses))
        self.assertEqual(
            result,
            {
                "ok": ["https://a.example/ok"],
                "broken": ["https://a.example/gone"],
                "unverifiable": [
                    "https://a.example/login",
                    "https://a.example/flaky",
                    "https://a.example/down",
                ],
            },
        )

    def test_fetch_reports_unreachable(self):
        errors = [
            OSError("connection reset"),
            urllib.error.URLError("no route"),
            http.client.BadStatusLine("garbage"),
            ValueError("bad header"),
        ]
        for error in errors:
            patch = mock.patch.object(links.urllib.request, "urlopen", side_effect=error)
            with self.subTest(error=type(error).__name__), patch:
                self.assertIsNone(links.fetch("https://a.example/x"))


class LinkGate(unittest.TestCase):
    def setUp(self):
        self.repo = helpers.TempRepo()
        self.addCleanup(self.repo.cleanup)

    def run_gate(self) -> tuple[int, str]:
        with helpers.captured() as (out, _):
            code = links.run(self.repo.root, out=out)
        return code, out.getvalue()

    def test_broken_link_fails(self):
        # untracked on purpose: a new file must be checked before it is staged
        self.repo.write("README.md", "# Demo\n\nSee [the guide](docs/missing.md).\n")
        code, out = self.run_gate()
        self.assertEqual(code, 1, out)
        self.assertIn("Link check FAILED with 1 broken link(s):", out)
        self.assertIn("  - README.md:3: target not found in the working tree -> docs/missing.md", out)

    def test_clean_links_pass(self):
        self.repo.write("README.md", "# Demo\n\n[guide](docs/guide.md) and [top](#demo).\n")
        self.repo.write("docs/guide.md", "# Guide\n")
        self.repo.commit("init")
        code, out = self.run_gate()
        self.assertEqual(code, 0, out)
        self.assertIn(
            "Link check PASSED: 2 link(s) across 2 Markdown file(s): "
            "1 relative, 1 anchor, 0 submodule, 0 external.",
            out,
        )

    def test_missing_file_is_usage_error(self):
        self.repo.write("README.md", "# Demo\n")
        self.repo.commit("init")
        (self.repo.root / "README.md").unlink()
        with helpers.captured() as (_, err):
            self.assertEqual(links.main(["--repo", str(self.repo.root)]), 2)
        self.assertIn("ERROR: cannot read README.md", err.getvalue())

    def test_main_usage_error(self):
        with helpers.captured() as (_, err):
            self.assertEqual(links.main(["--repo", str(self.repo.root / "missing")]), 2)
        self.assertIn("ERROR:", err.getvalue())
        with self.assertRaises(Exception):
            load_worktree(self.repo.root / "missing")


if __name__ == "__main__":
    unittest.main()
