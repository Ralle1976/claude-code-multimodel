"""Behavioural tests for the shell scripts, run against a fake HOME and fake CLIs."""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

import helpers

BASH = shutil.which("bash")


def posix(path: pathlib.Path) -> str:
    """Path in the /c/... form that MSYS bash expects on Windows."""
    text = str(path)
    if os.name == "nt":
        return "/" + text[0].lower() + text[2:].replace("\\", "/")
    return text


FAKE_TOOLS = {
    "codex": 'echo "codex-fake 1.0.0"\n',
    "gemini": 'echo "gemini-fake 1.0.0"\n',
    # resolves but fails, like the Windows Store alias for python3
    "python3": "exit 9009\n",
    "python": f'exec "{posix(pathlib.Path(sys.executable))}" "$@"\n',
    # the command under test is not logged in, so it exits non-zero
    "node": 'cat > /dev/null\nexit "${FAKE_NODE_EXIT:-1}"\n',
}
BROKEN = "exit 9009\n"


def bash_env(home: pathlib.Path, tools: pathlib.Path) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("BASH_ENV", None)
    env["HOME"] = posix(home)
    system_dirs = [] if os.name == "nt" else ["/usr/local/bin", "/usr/bin", "/bin"]
    env["PATH"] = os.pathsep.join([str(tools), os.path.dirname(BASH), *system_dirs])
    return env


@unittest.skipUnless(BASH, "bash is not installed")
class ShellScriptCase(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp(prefix="shell-test-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.tools = self.home / "bin"
        self.tools.mkdir()

    def bash(self, *args: str, tools=None, **env_overrides) -> subprocess.CompletedProcess:
        for path in self.tools.iterdir():
            path.unlink()
        for name, body in (FAKE_TOOLS if tools is None else tools).items():
            path = self.tools / name
            path.write_text("#!/bin/bash\n" + body, encoding="utf-8", newline="\n")
            path.chmod(0o755)
        env = bash_env(self.home, self.tools)
        env.update(env_overrides)
        return subprocess.run(
            [BASH, *args], env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )


class ReloadPlugins(ShellScriptCase):
    def setUp(self):
        super().setUp()
        commands = self.home / "claude-code-multimodel" / "plugins" / "multi-provider-cli-chat" / "commands"
        commands.mkdir(parents=True)
        for name in ("openai-cli.cjs", "gemini-cli.cjs"):
            (commands / name).write_text("", encoding="utf-8")
        self.registered = {
            "plugins": {
                "local": [
                    {
                        "path": posix(self.home) + "/claude-code-multimodel/plugins/multi-provider-cli-chat",
                        "enabled": True,
                    }
                ]
            }
        }

    def write_settings(self, settings) -> None:
        path = self.home / ".claude" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(settings) if isinstance(settings, dict) else settings
        path.write_text(text, encoding="utf-8")

    def reload(self, **options) -> subprocess.CompletedProcess:
        return self.bash(posix(helpers.REPO_ROOT / "reload-plugins.sh"), **options)

    def test_falls_back_to_second_python(self):
        self.write_settings(self.registered)
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Plugin-Setup ist vollständig", result.stdout)

    def test_reports_missing_python(self):
        self.write_settings(self.registered)
        result = self.reload(tools={**FAKE_TOOLS, "python3": BROKEN, "python": BROKEN})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Python nicht gefunden", result.stdout)

    def test_reports_invalid_settings(self):
        self.write_settings("{not json")
        result = self.reload()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("settings.json ist nicht valide", result.stdout)

    def test_reports_unregistered_plugin(self):
        self.write_settings({"plugins": {}})
        result = self.reload()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Plugin ist NICHT registriert", result.stdout)

    def test_failing_node_command_does_not_abort(self):
        self.write_settings(self.registered)
        result = self.reload()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("gibt Fehler zurück"), 2)
        result = self.reload(FAKE_NODE_EXIT="0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("ist ausführbar"), 2)


class ShellIntegration(ShellScriptCase):
    def setUp(self):
        super().setUp()
        plugin = self.home / "claude-code-multimodel" / "plugins" / "multi-provider-cli-chat"
        plugin.mkdir(parents=True)

    def setup(self) -> subprocess.CompletedProcess:
        return self.bash(posix(helpers.REPO_ROOT / "setup-shell-integration.sh"), tools={})

    def source_bashrc(self, **options) -> subprocess.CompletedProcess:
        result = self.bash("-c", 'source "$HOME/.bashrc"', **options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def test_bashrc_warns_about_missing_clis(self):
        result = self.setup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Integration hinzugefügt", result.stdout)
        result = self.source_bashrc(tools={})
        self.assertIn("codex CLI fehlt", result.stdout)
        self.assertIn("gemini CLI fehlt", result.stdout)

    def test_bashrc_reports_present_clis(self):
        self.setup()
        result = self.source_bashrc(tools={"codex": FAKE_TOOLS["codex"], "gemini": FAKE_TOOLS["gemini"]})
        self.assertIn("CLIs: codex ✓ | gemini ✓", result.stdout)
        self.assertNotIn("CLI fehlt", result.stdout)

    def test_setup_is_idempotent(self):
        self.setup()
        result = self.setup()
        self.assertIn("Integration bereits vorhanden", result.stdout)
        result = self.source_bashrc(tools={})
        self.assertEqual(result.stdout.count("codex CLI fehlt"), 1)


if __name__ == "__main__":
    unittest.main()
