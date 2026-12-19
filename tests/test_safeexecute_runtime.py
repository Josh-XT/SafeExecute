import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]


def _load_safeexecute():
    """Import safeexecute with a stub docker module when docker is not installed."""
    inserted = False
    if "docker" not in sys.modules:
        fake_docker = types.ModuleType("docker")
        fake_docker.errors = types.SimpleNamespace(NotFound=type("NotFound", (Exception,), {}))
        fake_docker.from_env = MagicMock()
        sys.modules["docker"] = fake_docker
        inserted = True
    try:
        sys.path.insert(0, str(ROOT))
        import safeexecute

        return safeexecute
    finally:
        if str(ROOT) in sys.path:
            sys.path.remove(str(ROOT))
        if inserted and "safeexecute" not in sys.modules:
            sys.modules.pop("docker", None)


safeexecute = _load_safeexecute()


class SafeExecuteRuntimeTest(unittest.TestCase):
    def test_strip_ansi_and_control_chars(self):
        raw = "\x1b[31mHello\x1b[0m\x07\x00\x08\tWorld\r\n\x1b]0;title\x07\x7fOK"
        self.assertEqual(safeexecute._strip_ansi(raw), "Hello\tWorld\nOK")
        self.assertEqual(safeexecute._strip_ansi(""), "")
        self.assertEqual(safeexecute._strip_ansi("plain text\nline 2"), "plain text\nline 2")

    def test_drain_stream_lines_handles_lf_cr_and_partial(self):
        lines, rem = safeexecute._drain_stream_lines("", "hello")
        self.assertEqual(lines, [])
        self.assertEqual(rem, "hello")

        lines, rem = safeexecute._drain_stream_lines(rem, " world\nline2\rline3\ntail")
        self.assertEqual(lines, ["hello world", "line2", "line3"])
        self.assertEqual(rem, "tail")

    def test_build_import_install_command_single_probe_and_dedup(self):
        self.assertEqual(safeexecute._build_import_install_command(set()), "")
        cmd = safeexecute._build_import_install_command({"os", "json", "PIL", "cv2", "cv"})
        self.assertEqual(cmd.count("python -c "), 1)
        self.assertIn("importlib.util.find_spec", cmd)
        self.assertIn("pillow", cmd)
        self.assertIn("opencv-python", cmd)

    def test_import_probe_skips_stdlib_and_existing_without_executing_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Module that would fail if executed, proving find_spec is used instead of import
            sentinel = Path(tmp) / "boom_mod.py"
            sentinel.write_text("raise RuntimeError('must not execute on probe')\n", encoding="utf-8")
            cmd = safeexecute._build_import_install_command({"os", "json", "boom_mod"})
            # Replace `python ` with current interpreter path for host verification
            host_cmd = cmd.replace("python -c ", f"{sys.executable} -c ", 1)
            env = dict(os.environ, PYTHONPATH=tmp)
            result = subprocess.run(
                ["bash", "-c", host_cmd],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(result.returncode, 0)

    def test_permission_repair_script_fixes_restricted_entries(self):
        self.assertEqual(safeexecute._workspace_permission_repair_script(0, 0), "")
        uid, gid = os.getuid(), os.getgid()
        if uid == 0:
            self.skipTest("Non-root user required to exercise host uid repair script")
        script = safeexecute._workspace_permission_repair_script(uid, gid)
        self.assertIn("! -perm -u=rwx", script)
        self.assertIn("! -perm -u=rw", script)
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "sub"
            sub.mkdir()
            ro_file = sub / "readonly.txt"
            ro_file.write_text("data", encoding="utf-8")
            os.chmod(ro_file, 0o444)
            os.chmod(sub, 0o555)
            try:
                local_script = script.replace("/workspace", tmp)
                subprocess.run(["bash", "-c", local_script], check=True)
                self.assertEqual(os.stat(sub).st_mode & 0o700, 0o700)
                self.assertEqual(os.stat(ro_file).st_mode & 0o600, 0o600)
            finally:
                os.chmod(sub, 0o755)
                os.chmod(ro_file, 0o644)

    def test_docker_client_reused_across_install_calls(self):
        fake_client = MagicMock()
        with patch.object(safeexecute, "_docker_client", None):
            with patch.object(safeexecute.docker, "from_env", return_value=fake_client) as from_env:
                c1 = safeexecute.install_docker_image()
                c2 = safeexecute.install_docker_image()
                self.assertIs(c1, fake_client)
                self.assertIs(c2, fake_client)
                self.assertEqual(from_env.call_count, 1)

    def test_container_manager_shutdown_wakes_immediately(self):
        with patch.object(safeexecute.ConversationContainerManager, "_instance", None):
            mgr = safeexecute.ConversationContainerManager()
            t0 = time.monotonic()
            mgr.shutdown()
            mgr._cleanup_thread.join(timeout=1.0)
            elapsed = time.monotonic() - t0
            self.assertFalse(mgr._cleanup_thread.is_alive())
            self.assertLess(elapsed, 0.5)


if __name__ == "__main__":
    unittest.main()
