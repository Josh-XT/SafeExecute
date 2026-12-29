"""Credential-free image smoke checks and installed coding CLI inventory."""

import json
import os
from pathlib import Path
import subprocess
import tempfile


TOOLS = ("codex", "copilot", "grok", "cursor-agent")


def validate_version(tool, output):
    output = output.strip()
    if not output:
        raise ValueError(f"{tool} returned no version")
    return output


def inventory():
    if Path("/usr/local/bin/agent").resolve() != Path("/usr/local/bin/grok-build-cli"):
        raise ValueError("The global agent alias must still belong to Grok Build")
    versions = {}
    with tempfile.TemporaryDirectory(prefix="coding-cli-smoke-") as home:
        # Isolated HOME prevents smoke tests from relying on a signed-in account.
        env = dict(os.environ, HOME=home, CI="1", NO_COLOR="1")
        for tool in TOOLS:
            result = subprocess.run(
                [tool, "--version"],
                env=env,
                cwd=home,
                capture_output=True,
                text=True,
                timeout=45,
                check=True,
            )
            versions[tool] = validate_version(tool, result.stdout or result.stderr)
    return versions


if __name__ == "__main__":
    print(json.dumps(inventory(), indent=2, sort_keys=True))
