# Roadmap

## Current Scope

- Multi-provider CLI plugin setup and command wrappers extending Claude Code with additional model CLIs
- Shell management scripts (`install-commands.sh`, `reload-plugins.sh`, `verify-commands.sh`, `setup-shell-integration.sh`, `upgrade-to-circuit-breaker.sh`)
- Bundled plugin examples, devcontainer configuration, and troubleshooting guides

## Near-Term Priorities

- Keep all shell scripts and docs path-portable (`$HOME` / `~`) without machine-specific paths
- Maintain compatibility with current OpenAI Codex CLI and Google Gemini CLI flags and model names
- Keep circuit-breaker and verification scripts reliable across shells

## Maintenance & Quality

- Automated zero-leak repository hygiene checks in CI
- Clear separation between repository-maintained plugins/scripts and upstream Claude Code

## Non-Goals

- Re-implementing the upstream Claude Code core runtime
