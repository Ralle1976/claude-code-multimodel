"""Shared helpers for the unittest suite: script imports, leak samples, throwaway git repositories."""

from __future__ import annotations

import contextlib
import io
import pathlib
import shutil
import subprocess
import sys
import tempfile
from typing import Iterator

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

# Leak samples are assembled at runtime so the hygiene gates never flag this
# file. The gates report positions only, so the tests need real values.
LINUX_HOME = "/ho" + "me/alice"
MAC_HOME = "/Us" + "ers/alice"
WINDOWS_HOME = "C:" + "/Us" + "ers/alice"
DRIVE_MOUNT_HOME = "/mn" + "t/c/Us" + "ers/alice"
MAPPED_DRIVE = "G:" + "\\\\share"
GITHUB_TOKEN = "gh" + "p_" + "a" * 36
PRIVATE_KEY_BLOCK = "-----BEGIN " + "RSA PRIVATE KEY-----"
PRIVATE_IP = "192.168." + "7.42"
CO_AUTHOR_TRAILER = "Co-" + "Authored-By: somebody"

IDENTITY = {
    "user.name": "hygiene-test",
    "user.email": "hygiene-test" + "@" + "invalid.local",
    "commit.gpgsign": "false",
}


@contextlib.contextmanager
def captured() -> Iterator[tuple[io.StringIO, io.StringIO]]:
    """Capture stdout and stderr while the block runs."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


class TempRepo:
    """A throwaway git repository in a temporary directory."""

    def __init__(self) -> None:
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="hygiene-test-"))
        self.git("init", "-q")
        for key, value in IDENTITY.items():
            self.git("config", key, value)

    def git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args], cwd=self.root, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        if proc.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout.strip()

    def write(self, rel: str, content: str) -> pathlib.Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        return path

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
