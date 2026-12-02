"""Tests for the syntax gate runner."""

import shutil
import unittest
from unittest import mock

import helpers
import check_syntax as syntax

# one file that parses and one that does not, per interpreter
SAMPLES = {
    ".sh": ("exit 0\n", "if [ then\n"),
    ".js": ("VALUE = 1;\n", "const = ;\n"),
    ".ts": ("const answer: number = 1;\n", "const answer: number = ;\n"),
    ".ps1": ('Write-Output "ok"\n', "if ( { }\n"),
}


class ReportParsing(unittest.TestCase):
    def test_parse_report(self):
        report = "PASS 0\nFAIL 1\n  first detail\n  second detail\nPASS 2\n"
        self.assertEqual(syntax.parse_report(report), (2, [[1, "first detail\nsecond detail\n"]]))


class ToolGates(unittest.TestCase):
    """The gates that call an interpreter, each with one passing and one broken file."""

    def setUp(self):
        self.repo = helpers.TempRepo()
        self.addCleanup(self.repo.cleanup)
        for suffix, (good, bad) in SAMPLES.items():
            self.repo.write(f"good{suffix}", good)
            self.repo.write(f"bad{suffix}", bad)

    def assert_fails_on_bad(self, check, suffix):
        good, bad = f"good{suffix}", f"bad{suffix}"
        gate = check(self.repo.root, [good, bad])
        self.assertEqual((gate.checked, gate.skipped), (2, ""), gate.failures)
        self.assertEqual([rel for rel, _ in gate.failures], [bad])

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    def test_shell(self):
        self.assert_fails_on_bad(syntax.check_shell, ".sh")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_node(self):
        self.assert_fails_on_bad(syntax.check_node, ".js")

    @unittest.skipUnless(syntax.node_has_type_stripping(), "node without type stripping")
    def test_typescript(self):
        self.assert_fails_on_bad(syntax.check_typescript, ".ts")

    @unittest.skipUnless(shutil.which("pwsh") or shutil.which("powershell"), "PowerShell is not installed")
    def test_powershell(self):
        self.assert_fails_on_bad(syntax.check_powershell, ".ps1")


class MissingTools(unittest.TestCase):
    def test_missing_tools_skip(self):
        repo = helpers.TempRepo()
        self.addCleanup(repo.cleanup)
        for suffix, (good, _) in SAMPLES.items():
            repo.write(f"tool{suffix}", good)
        repo.commit("init")
        with mock.patch.object(syntax.shutil, "which", return_value=None), helpers.captured() as (out, _):
            code = syntax.run(repo.root, out=out)
        self.assertEqual(code, 0)
        self.assertIn("Syntax check PASSED: 0 file(s)", out.getvalue())
        self.assertIn(
            "Skipped gate(s): bash -n (bash is not installed), node --check (node is not installed), "
            "typescript (node is not installed or older than 22.13), "
            "powershell (pwsh/powershell is not installed).",
            out.getvalue(),
        )


class InProcessGates(unittest.TestCase):
    def setUp(self):
        self.repo = helpers.TempRepo()
        self.addCleanup(self.repo.cleanup)

    def test_python_gate(self):
        self.repo.write("good.py", "VALUE = 1\n")
        self.repo.write("bad.py", "def broken(:\n")
        gate = syntax.check_python(self.repo.root, ["good.py", "bad.py"])
        self.assertEqual((gate.checked, gate.skipped), (2, ""))
        self.assertEqual([rel for rel, _ in gate.failures], ["bad.py"])
        self.assertIn("SyntaxError", gate.failures[0][1])

    def test_json_gate(self):
        self.repo.write("good.json", '{"a": 1}\n')
        self.repo.write("bad.json", '{"a": 1,,}\n')
        gate = syntax.check_json(self.repo.root, ["good.json", "bad.json"])
        self.assertEqual(gate.checked, 2)
        self.assertEqual([rel for rel, _ in gate.failures], ["bad.json"])
        self.assertIn("JSONDecodeError", gate.failures[0][1])


class GateRun(unittest.TestCase):
    def setUp(self):
        self.repo = helpers.TempRepo()
        self.addCleanup(self.repo.cleanup)

    def run_gate(self) -> tuple[int, str]:
        with helpers.captured() as (out, _):
            code = syntax.run(self.repo.root, out=out)
        return code, out.getvalue()

    def test_clean_files_pass(self):
        self.repo.write("tool.py", "VALUE = 1\n")
        self.repo.write("data.json", "{}\n")
        self.repo.commit("init")
        code, out = self.run_gate()
        self.assertEqual(code, 0, out)
        self.assertIn("Syntax check PASSED: 2 file(s)", out)
        self.assertIn("python compile 1, json 1.", out)

    def test_broken_file_fails(self):
        self.repo.write("bad.json", '{"a": 1,,}\n')
        self.repo.commit("init")
        code, out = self.run_gate()
        self.assertEqual(code, 1, out)
        self.assertIn("Syntax check FAILED with 1 error(s): 1 file(s)", out)
        self.assertIn("  - bad.json [json]", out)
        self.assertIn("JSONDecodeError", out)

    def test_main_usage_error(self):
        with helpers.captured() as (_, err):
            self.assertEqual(syntax.main(["--repo", str(self.repo.root / "missing")]), 2)
        self.assertIn("Usage error", err.getvalue())


if __name__ == "__main__":
    unittest.main()
