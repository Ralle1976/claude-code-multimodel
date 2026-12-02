#!/usr/bin/env python3
"""Syntax check for every tracked script and data file.

- *.sh: bash -n
- *.cjs, *.js, *.mjs: node --check
- *.ts: Node strips the types and the result must parse as an ES module
- *.ps1: the PowerShell parser (Windows PowerShell 5.1 or PowerShell 7)
- *.py: compile()
- *.json: json.loads()

A gate whose interpreter is missing or too old is reported as skipped and does
not fail the check, so the same command works on a CI runner and on a
developer machine. CI pins the interpreter versions so nothing is skipped there.

Exit codes: 0 clean, 1 syntax error, 2 usage error.
"""

from __future__ import annotations

import argparse
import base64
import collections
import dataclasses
import json
import os
import pathlib
import shutil
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
# Newline separated absolute paths, in the order the gates report back.
FILES_ENV = "SYNTAX_CHECK_FILES"

# The Node and PowerShell gates print one "PASS <n>" or "FAIL <n>" line per
# file (n = index into FILES_ENV / argv), followed by indented detail lines.
TYPESCRIPT_CHECK = r"""
const { stripTypeScriptTypes } = require("node:module");
const fs = require("node:fs");
const vm = require("node:vm");
let failed = 0;
process.argv.slice(1).forEach((file, index) => {
  try {
    const source = fs.readFileSync(file, "utf8");
    new vm.SourceTextModule(stripTypeScriptTypes(source, { mode: "strip" }), { identifier: file });
    process.stdout.write(`PASS ${index}\n`);
  } catch (error) {
    failed++;
    process.stdout.write(`FAIL ${index}\n  ${String(error.message).replace(/\s+/g, " ").slice(0, 300)}\n`);
  }
});
process.exitCode = failed ? 1 : 0;
"""
POWERSHELL_CHECK = r"""
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$failed = 0
$index = 0
foreach ($file in (($env:SYNTAX_CHECK_FILES -split "`n") | Where-Object { $_ })) {
  $tokens = $null; $errors = $null
  [void][System.Management.Automation.Language.Parser]::ParseFile($file, [ref]$tokens, [ref]$errors)
  if ($errors.Count -eq 0) { Write-Output "PASS $index" }
  else {
    $failed++
    Write-Output "FAIL $index"
    foreach ($e in $errors) { Write-Output ("  L" + $e.Extent.StartLineNumber + ": " + $e.Message) }
  }
  $index++
}
if ($failed -gt 0) { exit 1 }
"""


@dataclasses.dataclass
class Gate:
    name: str
    files: list[str]
    checked: int = 0
    failures: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    skipped: str = ""


def tracked_files(root: pathlib.Path) -> list[str]:
    listing = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    return [path for path in listing.stdout.decode("utf-8", errors="surrogateescape").split("\0") if path]


def parse_report(text: str) -> tuple[int, list[list]]:
    """Split gate output into (passed count, [[file index, detail], ...])."""
    passed = 0
    failures: list[list] = []
    for line in text.splitlines():
        if line.startswith("PASS "):
            passed += 1
        elif line.startswith("FAIL "):
            failures.append([int(line[5:]), ""])
        elif failures and line.startswith("  "):
            failures[-1][1] += line.strip() + "\n"
    return passed, failures


def run_gate(gate: Gate, command: list[str], root: pathlib.Path, env: dict[str, str] | None = None) -> None:
    proc = subprocess.run(command, cwd=root, env=env, capture_output=True)
    passed, failures = parse_report(proc.stdout.decode("utf-8", errors="replace"))
    gate.checked = passed + len(failures)
    gate.failures = [(gate.files[index], detail.strip()) for index, detail in failures]
    if proc.returncode != 0 and not failures:
        # the interpreter bailed out before reporting a single file
        gate.failures = [("<gate>", proc.stderr.decode("utf-8", errors="replace").strip())]


def check_shell(root: pathlib.Path, files: list[str]) -> Gate:
    gate = Gate("bash -n", files)
    if not files:
        return gate
    if not shutil.which("bash"):
        gate.skipped = "bash is not installed"
        return gate
    for rel in files:
        gate.checked += 1
        proc = subprocess.run(["bash", "-n"], cwd=root, input=(root / rel).read_bytes(), capture_output=True)
        if proc.returncode != 0:
            gate.failures.append((rel, proc.stderr.decode("utf-8", errors="replace").strip()))
    return gate


def check_node(root: pathlib.Path, files: list[str]) -> Gate:
    gate = Gate("node --check", files)
    if not files:
        return gate
    if not shutil.which("node"):
        gate.skipped = "node is not installed"
        return gate
    for rel in files:
        gate.checked += 1
        proc = subprocess.run(["node", "--check", str(root / rel)], cwd=root, capture_output=True)
        if proc.returncode != 0:
            gate.failures.append((rel, proc.stderr.decode("utf-8", errors="replace").strip()))
    return gate


def node_has_type_stripping() -> bool:
    probe = "process.exit(typeof require('node:module').stripTypeScriptTypes === 'function' ? 0 : 3)"
    return shutil.which("node") is not None and subprocess.run(["node", "-e", probe], capture_output=True).returncode == 0


def check_typescript(root: pathlib.Path, files: list[str]) -> Gate:
    gate = Gate("typescript", files)
    if not files:
        return gate
    if not node_has_type_stripping():
        gate.skipped = "node is not installed or older than 22.13"
        return gate
    command = ["node", "--no-warnings", "--experimental-vm-modules", "-e", TYPESCRIPT_CHECK, "--"]
    run_gate(gate, command + [str(root / rel) for rel in files], root)
    return gate


def check_powershell(root: pathlib.Path, files: list[str]) -> Gate:
    gate = Gate("powershell", files)
    exe = shutil.which("pwsh") or shutil.which("powershell")
    if not files:
        return gate
    if not exe:
        gate.skipped = "pwsh/powershell is not installed"
        return gate
    # -File cannot be combined with a script passed inline, so the file list
    # travels in the environment instead of as arguments.
    command = [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand",
               base64.b64encode(POWERSHELL_CHECK.encode("utf-16-le")).decode("ascii")]
    env = dict(os.environ, **{FILES_ENV: "\n".join(str(root / rel) for rel in files)})
    run_gate(gate, command, root, env)
    return gate


def check_python(root: pathlib.Path, files: list[str]) -> Gate:
    gate = Gate("python compile", files)
    for rel in files:
        gate.checked += 1
        try:
            compile((root / rel).read_bytes(), rel, "exec")
        except (SyntaxError, ValueError) as error:
            gate.failures.append((rel, f"{error.__class__.__name__}: {error}"))
    return gate


def check_json(root: pathlib.Path, files: list[str]) -> Gate:
    gate = Gate("json", files)
    for rel in files:
        gate.checked += 1
        try:
            json.loads((root / rel).read_bytes())
        except ValueError as error:
            gate.failures.append((rel, f"{error.__class__.__name__}: {error}"))
    return gate


def run(root: pathlib.Path, out=None) -> int:
    out = out if out is not None else sys.stdout
    by_suffix: dict[str, list[str]] = collections.defaultdict(list)
    for rel in tracked_files(root):
        by_suffix[pathlib.PurePosixPath(rel).suffix.lower()].append(rel)
    gates = [
        check_shell(root, by_suffix[".sh"]),
        check_node(root, [rel for suffix in (".cjs", ".js", ".mjs") for rel in by_suffix[suffix]]),
        check_typescript(root, by_suffix[".ts"]),
        check_powershell(root, by_suffix[".ps1"]),
        check_python(root, by_suffix[".py"]),
        check_json(root, by_suffix[".json"]),
    ]
    checked = sum(gate.checked for gate in gates)
    failures = [(gate.name, rel, detail) for gate in gates for rel, detail in gate.failures]
    skipped = ", ".join(f"{gate.name} ({gate.skipped})" for gate in gates if gate.skipped)
    summary = ", ".join(f"{gate.name} {gate.checked}" for gate in gates)

    status = f"FAILED with {len(failures)} error(s)" if failures else "PASSED"
    print(f"Syntax check {status}: {checked} file(s): {summary}.", file=out)
    if skipped:
        print(f"Skipped gate(s): {skipped}.", file=out)
    for name, rel, detail in failures:
        print(f"  - {rel} [{name}]", file=out)
        for line in detail.splitlines():
            print(f"      {line}", file=out)
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Syntax check for every tracked script and data file.")
    parser.add_argument("--repo", type=pathlib.Path, default=REPO_ROOT,
                        help="repository to check (default: the repository this script belongs to)")
    args = parser.parse_args(argv)
    if not args.repo.is_dir():
        print(f"Usage error: not a directory: {args.repo}", file=sys.stderr)
        return 2
    return run(args.repo)


if __name__ == "__main__":
    sys.exit(main())
