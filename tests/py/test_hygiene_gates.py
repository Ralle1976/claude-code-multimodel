"""End-to-end tests for the working tree and history hygiene gates."""

import pathlib
import subprocess
import unittest

import helpers
import check_history_hygiene as history
import check_public_hygiene

PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


class WorktreeGate(unittest.TestCase):
    def setUp(self):
        self.repo = helpers.TempRepo()
        self.addCleanup(self.repo.cleanup)

    def run_gate(self) -> tuple[int, str, str]:
        with helpers.captured() as (out, err):
            code = check_public_hygiene.main(self.repo.root)
        return code, out.getvalue(), err.getvalue()

    def test_clean_tree_passes(self):
        self.repo.write("README.md", "# Demo\n\nSee /home/user/project for the layout.\n")
        self.repo.commit("init")
        code, out, err = self.run_gate()
        self.assertEqual(code, 0, err)
        self.assertIn("Hygiene check PASSED: 0 findings across 1 file(s).", out)

    def test_leak_is_not_echoed(self):
        self.repo.write("README.md", "# Demo\n")
        self.repo.write("notes.md", f"token={helpers.GITHUB_TOKEN}\nclone {helpers.LINUX_HOME}\n")
        self.repo.write(".env", "MODE=test\n")
        self.repo.commit("init")
        code, out, err = self.run_gate()
        self.assertEqual(code, 1, out)
        self.assertIn("Hygiene check FAILED with 3 finding(s):", err)
        self.assertIn("notes.md:1: potential secret (github-token)", err)
        self.assertIn("notes.md:2: absolute Linux home path", err)
        self.assertIn(".env: forbidden environment file", err)
        self.assertNotIn(helpers.GITHUB_TOKEN, err)

    def test_unmerged_path_listed_once(self):
        self.repo.write("README.md", "# Demo\n")
        self.repo.commit("init")
        blob = self.repo.git("rev-parse", "HEAD:README.md")
        # stages 1-3 in place of stage 0, as after a conflicting merge
        self.repo.git("update-index", "--force-remove", "README.md")
        entries = "".join(f"100644 {blob} {stage}\tREADME.md\n" for stage in (1, 2, 3))
        subprocess.run(["git", "update-index", "--index-info"], cwd=self.repo.root,
                       input=entries.encode(), check=True, capture_output=True)
        code, out, err = self.run_gate()
        self.assertEqual(code, 0, err)
        self.assertIn("Hygiene check PASSED: 0 findings across 1 file(s).", out)


class HistoryGate(unittest.TestCase):
    def setUp(self):
        self.repo = helpers.TempRepo()
        self.addCleanup(self.repo.cleanup)

    def add_removed_leak(self) -> str:
        """Commit a leaky notes.md, then a clean version; return the leaky blob id."""
        self.repo.write("notes.md", f"path = {helpers.LINUX_HOME}\n")
        self.repo.commit("add leaky notes")
        leaky_blob = self.repo.git("rev-parse", "HEAD:notes.md")
        self.repo.write("notes.md", "path = /home/user/project\n")
        self.repo.commit("sanitize notes")
        return leaky_blob

    def run_gate(self, baseline=None) -> tuple[int, str]:
        with helpers.captured() as (out, _):
            code = history.run(self.repo.root, ["HEAD"], baseline, out=out)
        return code, out.getvalue()

    def test_removed_leak_is_still_found(self):
        leaky_blob = self.add_removed_leak()
        (self.repo.root / "logo.png").write_bytes(PNG_HEADER)
        self.repo.commit("add logo")
        code, out = self.run_gate()
        self.assertEqual(code, 1, out)
        self.assertIn("Scanned 3 commit(s) reachable from HEAD: 3 blob(s), 1 skipped as binary.", out)
        self.assertIn(f"  - notes.md@{leaky_blob[:12]}: absolute Linux home path (1 hit(s))", out)
        self.assertNotIn("alice", out)

    def test_baseline_covers_superseded_blobs_only(self):
        leaky_blob = self.add_removed_leak()
        code, out = self.run_gate({leaky_blob})
        self.assertEqual(code, 0, out)
        self.assertIn("Known findings accepted by baseline: 1 blob(s).", out)
        self.assertIn("History hygiene check PASSED: 0 new finding(s), no baselined finding is live.", out)

        # a different new leak is not covered
        self.repo.write("token.txt", f"{helpers.GITHUB_TOKEN}\n")
        self.repo.commit("add token")
        code, out = self.run_gate({leaky_blob})
        self.assertEqual(code, 1, out)
        self.assertIn("History hygiene check FAILED with findings in 1 blob(s):", out)
        self.assertIn("potential secret (github-token)", out)

        # the baselined content coming back as current file content is not accepted
        self.repo.write("token.txt", "cleaned\n")
        self.repo.write("notes.md", f"path = {helpers.LINUX_HOME}\n")
        self.repo.commit("reintroduce leak")
        code, out = self.run_gate({leaky_blob})
        self.assertEqual(code, 1, out)
        self.assertIn(
            "baselined blob(s) with known findings are current file content at the tip", out
        )
        self.assertIn(f"  - notes.md@{leaky_blob[:12]}", out)

    def test_clean_history_passes(self):
        self.repo.write("README.md", "# Clean\n\n/home/user/project\n")
        self.repo.commit("init")
        code, out = self.run_gate()
        self.assertEqual(code, 0, out)
        self.assertIn("History hygiene check PASSED", out)

    def test_load_baseline(self):
        baseline = self.repo.write("baseline.txt", "# comment\n\nabc123\n  def456  \n")
        self.assertEqual(history.load_baseline(baseline), {"abc123", "def456"})
        with self.assertRaises(history.UsageError):
            history.load_baseline(self.repo.root / "missing.txt")

    def test_main_exit_codes(self):
        leaky_blob = self.add_removed_leak()
        baseline = self.repo.write("baseline.txt", f"# accepted\n{leaky_blob}\n")
        with helpers.captured():
            self.assertEqual(history.main(["--repo", str(self.repo.root)]), 1)
            self.assertEqual(
                history.main(["--repo", str(self.repo.root), "--baseline", str(baseline)]), 0
            )
            self.assertEqual(history.main(["--repo", str(self.repo.root / "missing")]), 2)


if __name__ == "__main__":
    unittest.main()
