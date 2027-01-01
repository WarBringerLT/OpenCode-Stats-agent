"""Container bootstrap and policy persistence, without Docker or network access."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent.client import main as agent_main
from agent.scripts.container_start import start
from agent.policy import LocalPolicy


class ContainerStartTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "agent state"
        self.model_mount = self.root / "HomeVault AI" / "AI_Models"
        self.model_mount.mkdir(parents=True)
        self.binary = self.root / ("llama-server.exe" if os.name == "nt" else "llama-server")
        self.binary.write_bytes(b"synthetic executable; never run")
        self.env = {
            "AGENT_STATE_DIR": str(self.state),
            "AGENT_SERVER": "https://127.0.0.1:48761",
            "AGENT_MODEL_ROOT": str(self.model_mount),
            "AGENT_EXECUTABLE": str(self.binary),
            "AGENT_ENROLLMENT_TOKEN": "synthetic-one-use-token",
        }
        self.calls = []

    def fake_main(self, argv):
        self.calls.append(argv)
        if "configure" in argv:
            return agent_main(argv)
        if "setup" in argv:
            (self.state / "connection.json").write_text(
                json.dumps({"server": self.env["AGENT_SERVER"]}), encoding="utf-8")
        return 0

    def test_first_start_configures_mounted_root_and_restart_does_not_resend_token(self):
        with patch.dict(os.environ, self.env, clear=True), \
                patch("agent.scripts.container_start.client_main", side_effect=self.fake_main):
            self.assertEqual(start(), 0)
            policy = LocalPolicy.load(self.state / "policy.json")
            self.assertEqual(policy.roots, [self.model_mount.resolve()])
            self.assertFalse(policy.download_roots)
            self.assertEqual(self.calls[-1][-4:-2], ["--enrollment-token", "synthetic-one-use-token"])
            self.calls.clear()
            del os.environ["AGENT_ENROLLMENT_TOKEN"]
            self.assertEqual(start(), 0)
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(self.calls[0][-1], "run")

    def test_explicit_cache_is_opted_in_and_changed_mounts_fail_closed(self):
        cache = self.root / "local cache"
        cache.mkdir()
        with patch.dict(os.environ, {**self.env, "AGENT_CACHE_ROOT": str(cache)}, clear=True), \
                patch("agent.scripts.container_start.client_main", side_effect=self.fake_main):
            self.assertEqual(start(), 0)
            self.assertEqual(LocalPolicy.load(self.state / "policy.json").download_roots,
                             [cache.resolve()])
            del os.environ["AGENT_CACHE_ROOT"]
            with self.assertRaisesRegex(ValueError, "policy"):
                start()

    def test_opt_in_installs_into_exact_mounted_executable_path_before_policy(self):
        llama = self.root / "llama-install"
        active = llama / "active"
        active.mkdir(parents=True)
        executable = active / "llama-server"
        executable.write_bytes(b"synthetic binary")
        env = {**self.env, "AGENT_INSTALL_LLAMA": "1",
               "AGENT_LLAMA_DIR": str(llama),
               "AGENT_EXECUTABLE": str(executable)}
        with patch.dict(os.environ, env, clear=True), \
                patch("agent.scripts.container_start.client_main", side_effect=self.fake_main), \
                patch("agent.llama_install.ensure_llama_server", return_value=executable) as install:
            self.assertEqual(start(), 0)
            install.assert_called_once_with(llama)
            self.assertEqual(LocalPolicy.load(self.state / "policy.json").executables,
                             [executable.resolve()])
            os.environ["AGENT_EXECUTABLE"] = str(self.binary)
            with self.assertRaisesRegex(ValueError, "inside the mounted"):
                start()

    def test_no_token_no_mount_and_changed_server_never_create_policy(self):
        with patch.dict(os.environ, {**self.env, "AGENT_ENROLLMENT_TOKEN": ""}, clear=True):
            with self.assertRaisesRegex(ValueError, "requires AGENT_ENROLLMENT_TOKEN"):
                start()
            self.assertFalse((self.state / "policy.json").exists())
        self.model_mount.rmdir()
        with patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(start(), 1)
            self.assertFalse((self.state / "policy.json").exists())


if __name__ == "__main__":
    unittest.main()
