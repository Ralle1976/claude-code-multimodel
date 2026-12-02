"""Unit tests for the shared hygiene rules (scripts/hygiene_rules.py)."""

import os
import pathlib
import tempfile
import unittest
from unittest import mock

import helpers
from hygiene_rules import check_filename, check_text, load_extra_denylist


class FilenameRules(unittest.TestCase):
    def test_environment_files(self):
        self.assertEqual(
            check_filename(".env", pathlib.PurePosixPath(".env")),
            [".env: forbidden environment file"],
        )
        self.assertEqual(
            check_filename("config/.env.prod", pathlib.PurePosixPath("config/.env.prod")),
            ["config/.env.prod: forbidden environment file"],
        )
        for allowed in (".env.example", ".env.sample", ".env.template"):
            self.assertEqual(check_filename(allowed, pathlib.PurePosixPath(allowed)), [])

    def test_local_agent_artifacts(self):
        for name in ("AGENTS.md", "docs/CLAUDE.local.md", "id_ed25519", ".cursorrules"):
            findings = check_filename(name, pathlib.PurePosixPath(name))
            self.assertEqual(len(findings), 1, name)
            self.assertTrue(findings[0].endswith("forbidden local/agent artifact filename"))

    def test_bytecode_and_key_files(self):
        self.assertEqual(
            check_filename("__pycache__/x.pyc", pathlib.PurePosixPath("__pycache__/x.pyc")),
            ["__pycache__/x.pyc: tracked Python bytecode cache"],
        )
        self.assertEqual(
            check_filename("certs/server.pem", pathlib.PurePosixPath("certs/server.pem")),
            ["certs/server.pem: forbidden private key/certificate file"],
        )
        self.assertEqual(
            check_filename("certs/server.example.pem", pathlib.PurePosixPath("certs/server.example.pem")),
            [],
        )


class TextRules(unittest.TestCase):
    def test_placeholders_are_clean(self):
        clean = (
            "deploy as /home/user/app and /Users/runner/x\n"
            "host 192.168.1.1, net 10.0.0.0/8, also 192.168.999.1 (not an address)\n"
        )
        self.assertEqual(check_text("a.md", clean, []), [])

    def test_local_paths_are_reported_by_rule_only(self):
        for sample, rule in (
            (helpers.LINUX_HOME, "absolute Linux home path"),
            (helpers.MAC_HOME, "absolute macOS home path"),
            (helpers.WINDOWS_HOME, "absolute Windows user path"),
            (helpers.WINDOWS_HOME.replace("/", "\\"), "absolute Windows user path"),
            (helpers.DRIVE_MOUNT_HOME, "absolute Windows user path (drive mount)"),
            (helpers.MAPPED_DRIVE, "absolute local drive path"),
        ):
            with self.subTest(rule=rule):
                findings = check_text("notes.md", "clone " + sample + " here", [])
                self.assertEqual(findings, ["notes.md:1: " + rule])

    def test_secrets_are_reported_by_rule_only(self):
        text = f"token={helpers.GITHUB_TOKEN}\nkey\n{helpers.PRIVATE_KEY_BLOCK}\nMIIB\n"
        findings = check_text("config.txt", text, [])
        self.assertEqual(
            findings,
            [
                "config.txt:1: potential secret (github-token)",
                "config.txt:3: potential secret (private-key-block)",
            ],
        )
        self.assertNotIn("a" * 20, "\n".join(findings))

    def test_placeholder_api_key_is_allowed(self):
        key = "sk-" + "proj-" + "example" * 6
        self.assertEqual(check_text("a.txt", key, []), [])

    def test_private_ip_and_commit_trailer(self):
        text = f"host {helpers.PRIVATE_IP}\n{helpers.CO_AUTHOR_TRAILER}\n"
        self.assertEqual(
            check_text("a.md", text, []),
            ["a.md:1: non-example private IPv4 address", "a.md:2: commit trailer artifact"],
        )

    def test_extra_denylist(self):
        with tempfile.TemporaryDirectory() as tmp:
            denylist = pathlib.Path(tmp) / "deny.txt"
            denylist.write_text(
                "# comment\n\nregex:internal-[a-z]+\nacme-internal-host\n", encoding="utf-8"
            )
            with mock.patch.dict(os.environ, {"HYGIENE_EXTRA_DENYLIST_FILE": str(denylist)}):
                rules = load_extra_denylist()
                findings = check_text("plan.md", "internal-review-deny on acme-internal-host\n", rules)
        self.assertEqual([name for name, _ in rules], ["extra-denylist:3", "extra-denylist:4"])
        self.assertEqual(
            findings,
            ["plan.md:1: matched extra-denylist:3", "plan.md:1: matched extra-denylist:4"],
        )

    def test_extra_denylist_must_exist(self):
        with mock.patch.dict(os.environ, {"HYGIENE_EXTRA_DENYLIST_FILE": "missing-denylist.txt"}):
            with helpers.captured(), self.assertRaises(SystemExit) as raised:
                load_extra_denylist()
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
