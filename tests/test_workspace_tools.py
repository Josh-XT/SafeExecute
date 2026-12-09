import importlib.util
import os
from pathlib import Path
import re
import shlex
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "verify_workspace_tools", ROOT / "scripts/verify-workspace-tools.py"
)
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


_PYTHON_RE = re.compile(r"^(?:/usr/(?:local/)?bin/)?python(?:3(?:\.\d+)?)?$")
_PIP_RE = re.compile(r"^(?:/usr/(?:local/)?bin/)?pip(?:3(?:\.\d+)?)?$")
_PLAYWRIGHT_RE = re.compile(r"^(?:/usr/(?:local/)?bin/)?playwright$")
_ENV_RE = re.compile(r"^(?:/usr/bin/)?env$")


def _iter_shell_commands(source_text):
    """Strip comments, unfold backslash continuations, and yield shell segments."""
    uncommented = "\n".join(
        line
        for line in source_text.splitlines()
        if not line.lstrip().startswith("#")
    )
    unfolded = re.sub(r"\\\n[ \t]*", " ", uncommented)
    for line in unfolded.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        # Strip Dockerfile RUN prefix (including optional buildkit flags like --mount=...)
        if re.match(r"^RUN\s+", stripped):
            rest = re.sub(r"^RUN\s+", "", stripped)
            while rest.startswith("--"):
                rest = re.sub(r"^--\S+\s+", "", rest)
            stripped = rest
        elif re.match(r"^[A-Z]+\s+", stripped):
            # Other Dockerfile instructions (ENV, COPY, ARG, FROM, WORKDIR, ...)
            continue
        for segment in re.split(r"\s*(?:&&|\|\||;)\s*", stripped):
            segment = segment.strip()
            if segment:
                yield segment


def _check_isolated_python_tool_invocations(source_text):
    """Return (isolated_count, violations) for pip/playwright invocations."""
    isolated_count = 0
    violations = []
    for segment in _iter_shell_commands(source_text):
        try:
            tokens = shlex.split(segment, posix=True)
        except ValueError:
            tokens = segment.split()
        if not tokens:
            continue
        # Skip leading VAR=val assignments and optional `env [-u VAR ...] [VAR=val ...]`
        idx = 0
        while idx < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[idx]):
            idx += 1
        if idx < len(tokens) and _ENV_RE.match(tokens[idx]):
            idx += 1
            while idx < len(tokens):
                tok = tokens[idx]
                if tok == "-u" and idx + 1 < len(tokens):
                    idx += 2
                elif tok.startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
                    idx += 1
                else:
                    break
        if idx >= len(tokens):
            continue
        cmd = tokens[idx]
        rest = tokens[idx + 1 :]
        if _PIP_RE.match(cmd) or _PLAYWRIGHT_RE.match(cmd):
            violations.append(f"Direct unisolated invocation: {segment}")
            continue
        if _PYTHON_RE.match(cmd):
            isolated = False
            module = None
            j = 0
            while j < len(rest):
                tok = rest[j]
                if tok == "-m" and j + 1 < len(rest):
                    module = rest[j + 1]
                    break
                if tok in ("-c", "-W", "-X") and j + 1 < len(rest):
                    j += 2
                    continue
                if tok == "--":
                    break
                if tok.startswith("-") and not tok.startswith("--"):
                    if "I" in tok[1:]:
                        isolated = True
                    j += 1
                    continue
                break
            if module in ("pip", "playwright"):
                if isolated:
                    isolated_count += 1
                else:
                    violations.append(f"Unisolated python -m {module}: {segment}")
    return isolated_count, violations


class WorkspaceToolsTest(unittest.TestCase):
    @patch.object(verify.os, "geteuid", return_value=0)
    def test_root_probes_are_rejected(self, geteuid):
        with self.assertRaisesRegex(RuntimeError, "non-root"):
            verify.inventory()

    def test_environment_does_not_forward_credentials_or_runtime_hooks(self):
        with patch.dict(
            os.environ,
            {
                "EXAMPLE_API_KEY": "fixture",
                "NODE_OPTIONS": "fixture",
                "PYTHONPATH": "fixture",
            },
        ):
            env = verify.probe_environment(Path("/tmp/fixture"))
        for key in ("EXAMPLE_API_KEY", "NODE_OPTIONS", "PYTHONPATH"):
            self.assertNotIn(key, env)
        self.assertEqual(env["HOME"], "/tmp/fixture")
        self.assertEqual(env["npm_config_offline"], "true")
        self.assertEqual(env["npm_config_userconfig"], "/dev/null")

    @patch.object(verify.os, "geteuid", return_value=1000)
    @patch.object(verify.subprocess, "run", side_effect=FileNotFoundError("pandoc"))
    def test_missing_tools_fail_the_probe(self, run, geteuid):
        with self.assertRaises(FileNotFoundError):
            verify.inventory()
        self.assertEqual(run.call_args.args[0], ("pandoc", "--version"))
        self.assertEqual(run.call_args.kwargs["timeout"], 90)
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_dockerfile_and_scripts_run_pip_and_playwright_isolated(self):
        # Dockerfile sets PYTHONPATH=/usr/lib/python3/dist-packages for Debian
        # bindings (cairo/gi/wx). Every pip and playwright build invocation
        # across Dockerfile and scripts/*.sh must use `python* -I -m ...` so
        # apt packages like python3-pil cannot shadow /usr/local site-packages.
        targets = [ROOT / "Dockerfile", *sorted((ROOT / "scripts").glob("*.sh"))]
        total_isolated = 0
        all_violations = []
        for path in targets:
            count, violations = _check_isolated_python_tool_invocations(
                path.read_text(encoding="utf-8")
            )
            total_isolated += count
            all_violations.extend(f"{path.name}: {v}" for v in violations)
        self.assertEqual(all_violations, [])
        self.assertGreaterEqual(total_isolated, 6)

    def test_isolated_tool_checker_catches_bypasses_and_accepts_valid_variants(self):
        bad_cases = [
            "RUN python -m pip \\\n    install foo",
            "RUN pip \\\n    install foo",
            "RUN python -u -m pip install foo",
            "RUN python3 -B -m pip install foo",
            "RUN pip --no-cache-dir install foo",
            "RUN pip3.13 install foo",
            "RUN python3.13 -m pip install foo",
            "RUN python -m playwright install chromium",
            "playwright install chromium",
        ]
        for snippet in bad_cases:
            _, violations = _check_isolated_python_tool_invocations(snippet)
            self.assertTrue(violations, f"Expected violation for: {snippet!r}")

        good_cases = [
            "RUN python -I -m pip install foo",
            "RUN python3 -I -m pip install foo",
            "RUN env -u PYTHONPATH python3.13 -Iu -m pip --no-cache-dir install foo",
            "RUN python -I -m  playwright install chromium",
        ]
        for snippet in good_cases:
            count, violations = _check_isolated_python_tool_invocations(snippet)
            self.assertEqual(violations, [], f"Unexpected violation for: {snippet!r}")
            self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
