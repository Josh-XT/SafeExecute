# AGENTS.md — SafeExecute

Guidance for coding agents working in `Josh-XT/SafeExecute`.

## Repository Overview

`SafeExecute` provides both:
1. A Python package (`safeexecute`, defined in `setup.py` / `pyproject.toml`, dependency `docker>=7.1.0`, Python `>=3.10`) for running untrusted Python code, shell commands, OpenAI Codex CLI, and GitHub Copilot CLI inside isolated Docker containers.
2. The `joshxt/safeexecute:latest` Docker image (`Dockerfile`, based on `python:3.11-bookworm`) preloaded with scientific Python packages, Chromium via Playwright + `cloakbrowser`, Rust (`stable` with `rustfmt` & `clippy`), Node 24 + TypeScript, coding agent CLIs, PowerShell + ExchangeOnlineManagement, and document/media/linting tools.

## Layout

- `safeexecute/__init__.py` — Complete Python library:
  - `ConversationContainerManager` / `get_container_manager()` — Persistent per-conversation containers (`safeexecute-<conversation_id[:12]>`) with a 60-minute inactivity TTL (`CONTAINER_TTL_SECONDS = 3600`) and background cleanup thread.
  - `execute_python_code(code, working_directory=None, github_token=None)` — Extracts fenced Python blocks and explicit `pip install` directives, translates host `/WORKSPACE` paths to `/workspace`, auto-installs missing imports (with `IMPORT_TO_PACKAGE` mapping), runs inside `joshxt/safeexecute:latest`, and appends diagnostic guidance on errors.
  - `execute_shell_command(command, working_directory=None, agent_id=None, conversation_id=None, github_token=None, timeout=3600)` — Runs arbitrary shell commands in a fresh container against `/workspace` and repairs bind-mount ownership on exit.
  - `execute_openai_codex(...)` — Executes OpenAI Codex CLI inside Docker with ChatGPT `auth.json` handling, session persistence under `/workspace/.codex_config/`, and optional streaming callbacks.
  - `execute_github_copilot(...)` — Executes GitHub Copilot CLI inside Docker (requires a fine-grained PAT `github_pat_...` for `COPILOT_GITHUB_TOKEN`, with optional separate `git_token` for `GITHUB_TOKEN`/`GH_TOKEN`) with optional persistent conversation containers and log streaming.
  - `repair_workspace_permissions(working_directory=None)` — Best-effort ownership repair for root-created files in bind-mounted workspaces using `SAFEEXECUTE_HOST_UID` / `SAFEEXECUTE_HOST_GID`.
- `Dockerfile` — Multi-layer image build ordered to keep expensive OS/Python/browser/Rust layers cached ahead of frequently refreshed coding CLIs and late workspace tool layers.
- `scripts/`:
  - `kiro-cli.py` — Installed as `/usr/local/bin/kiro-cli`; lazily installs optional Kiro CLI on first use into the caller's scoped `$HOME/.local/share/safeexecute/kiro` with `flock` serialization and a stripped installer environment (never runs at image build time).
  - `verify-coding-clis.py` — Credential-free build-time smoke test verifying `claude` (`>= 2.1.284`), `codex`, `copilot`, `grok`, `cursor-agent`, and that `/usr/local/bin/agent` still resolves to `/usr/local/bin/grok-build-cli`. Writes `/usr/local/share/safeexecute/coding-cli-versions.json`.
  - `install-mail-tools.sh` — Late layer installing `dnsutils`, PowerShell (`POWERSHELL_VERSION`, SHA-256 verified), and `ExchangeOnlineManagement` (`EXCHANGE_MODULE_VERSION`), verified as `safeexecute`.
  - `install-workspace-tools.sh` — Late layer installing `pandoc`, `lmodern`, `black`, `pylint`, `six`, global `eslint`, `prettier`, and `@typescript-eslint/parser`.
  - `eslint.config.cjs` — Fixed standalone JS/TS ESLint config installed at `/usr/local/share/safeexecute/eslint.config.cjs`.
  - `verify-workspace-tools.py` — Non-root, offline, allowlisted-env build-time probe exercising Pandoc PDF/DOCX, Black, Pylint, Prettier, ESLint, pandas/openpyxl, Pillow, PyMuPDF, and FFmpeg/FFprobe. Writes `/usr/local/share/safeexecute/workspace-tool-versions.json`.
- `tests/`:
  - `test_coding_cli_versions.py`, `test_kiro_launcher.py`, `test_workspace_tools.py` — Host-runnable `unittest` suites testing the image scripts without requiring Docker or external services.
  - `typescript-smoke.mjs` — Node test (`node --test`) run during `Dockerfile` build to verify global `tsc` compilation, type-error exit codes, and project-local precedence.
- `setup.py`, `pyproject.toml`, `MANIFEST.in` — Python packaging metadata.

## Security & Sandbox Model

- **Network restriction**: Containers join the `safeexecute-restricted` bridge network (`internal=False` for public internet access) and run `_IPTABLES_BLOCK_PRIVATE` at startup (`cap_add=["NET_ADMIN"]`) to `ACCEPT` the Docker gateway IP (for reaching host services such as AGiXT) while `DROP`ping RFC 1918 and link-local ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`).
- **Workspace isolation & bind mounts**: Host working directory is mounted at `/workspace` (`_resolve_docker_volume_path` handles Docker-in-Docker translation when `/.dockerenv` and `WORKING_DIRECTORY` are present). Root-created files are chowned back to `SAFEEXECUTE_HOST_UID:SAFEEXECUTE_HOST_GID`.
- **Unprivileged image user**: The image creates `safeexecute` (`uid=1000`, `gid=1000`). Image build probes (`verify-coding-clis.py`, `verify-workspace-tools.py`, `install-mail-tools.sh` checks) run via `sudo -H -u safeexecute` with isolated temporary `HOME` directories and no provider credentials.
- **No baked credentials**: Coding CLIs (`claude`, `codex`, `copilot`, `grok`, `cursor-agent`, optional `kiro-cli`) are installed without logging in. Runtime auth is injected per execution or supplied via scoped `HOME` by the caller (e.g. AGiXT / WorkConductor).
- **Alias invariant**: `/usr/local/bin/agent` MUST remain symlinked to `/usr/local/bin/grok-build-cli`. Cursor CLI is exposed only as `/usr/local/bin/cursor-agent` (from `/opt/cursor-cli/.local/bin/agent`).
- **Git auth**: `_GIT_AUTH_SETUP` disables interactive prompts (`GIT_TERMINAL_PROMPT=0`, `GH_PROMPT_DISABLED=1`, `GIT_ASKPASS=/bin/false`) and uses `git config --global url.<token>.insteadOf` plus `~/.git-credentials` and `~/.netrc` when `GITHUB_TOKEN` is present.

## Docker Image Conventions

- Preserve layer caching boundaries in `Dockerfile`:
  1. OS packages, Rust toolchain, `safeexecute` user, Python scientific stack, Playwright Chromium, `copilot-sdk`, and pinned `typescript` (`TYPESCRIPT_VERSION`) come **before** `ARG CODING_CLI_REFRESH`.
  2. `ARG CODING_CLI_REFRESH` invalidates only the coding CLI install layers (`@github/copilot@latest`, `@openai/codex@latest`, `@anthropic-ai/claude-code@latest`, Grok Build, Cursor) and `verify-coding-clis.py`.
  3. Mail/Exchange tools (`install-mail-tools.sh`) and workspace document/lint tools (`install-workspace-tools.sh`) sit at the end so tool version bumps (`BLACK_VERSION`, `PYLINT_VERSION`, `ESLINT_VERSION`, `PRETTIER_VERSION`, `TYPESCRIPT_ESLINT_PARSER_VERSION`, `POWERSHELL_VERSION`, `EXCHANGE_MODULE_VERSION`) do not rebuild earlier layers.
- Do **not** install Kiro during `Dockerfile` build; keep `scripts/kiro-cli.py` as an on-demand launcher (enforced by `tests/test_kiro_launcher.py`).
- Local cache-friendly rebuild command:
  ```bash
  docker build --pull --build-arg CODING_CLI_REFRESH="$(date -u +%Y%m%d%H%M%S)" -t joshxt/safeexecute:latest .
  ```

## Workflows & Publishing

- `.github/workflows/publish-docker.yml`:
  - Triggers: push to `main`, PR to `main`, published GitHub release, `workflow_dispatch`, and daily schedule (`23 6 * * *` UTC).
  - Job `test-cli-checks` runs `python3 -m unittest discover -s tests -p 'test_*.py'`.
  - Job `build-safeexecute` delegates to reusable workflow `josh-xt/AGiXT/.github/workflows/docker.yml@main` building multi-arch (`linux/amd64,linux/arm64/v8`), passing `CODING_CLI_REFRESH=${{ github.run_id }}-${{ github.run_attempt }}`, and pushing to GHCR + Docker Hub on non-PR events.
  - Concurrency group `safeexecute-publish-${{ github.ref }}` (`cancel-in-progress: false`) prevents older runs from overwriting `latest`.
- `.github/workflows/publish-python.yml`:
  - Triggers on `release: [published]`.
  - Builds sdist/wheel with `python -m build` and publishes to PyPI via `pypa/gh-action-pypi-publish@v1.13.0` using `PYPI_API_TOKEN`.
  - Bump `version` in `setup.py` before cutting a new PyPI release.

## Testing & Verification

Run the host unit tests (fast, no Docker or network required):
```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

Syntax-check Python modules:
```bash
python3 -m py_compile safeexecute/__init__.py scripts/kiro-cli.py scripts/verify-coding-clis.py scripts/verify-workspace-tools.py
```

When verifying a built image locally:
```bash
docker run --rm --user safeexecute --entrypoint python3 joshxt/safeexecute:latest /usr/local/bin/verify-coding-clis.py
docker run --rm --network none --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp:rw,nosuid,nodev,size=256m --pids-limit 128 --memory 1g --cpus 2 --entrypoint python3 joshxt/safeexecute:latest -I /usr/local/bin/verify-workspace-tools.py
```
