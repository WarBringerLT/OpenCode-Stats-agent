"""Standalone policy checks; no dashboard dependency or real model data."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from agent.policy import LocalPolicy


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.models = self.root / "models"
        self.models.mkdir()
        binary = self.root / "bin"
        binary.mkdir()
        self.exe = binary / ("llama-server.exe" if os.name == "nt" else "llama-server")
        self.exe.write_bytes(b"synthetic executable; never executed")
        self.model = self.models / "test-model.gguf"
        self.model.write_bytes(b"synthetic fixture; not a real model")
        self.policy_value = {"schema": 1, "executables": [str(self.exe)],
                             "model_roots": [str(self.models)]}
        self.policy = LocalPolicy(self.policy_value)

    def definition(self, **changes):
        return {"id": "synthetic-model", "name": "Synthetic",
                "executable": str(self.exe), "model_path": str(self.model),
                "model_directory": str(self.models), "args": {"port": 8080},
                "enabled": False, "desired_running": False, **changes}

    def test_local_model_is_normalized_on_agent(self):
        result = self.policy.definition(self.definition())
        self.assertEqual(result["execution_target"], "local")
        self.assertEqual(result["model_path"], str(self.model))
        self.assertFalse(result["download_model"])

    def test_unapproved_paths_and_parent_traversal_are_rejected(self):
        outside = self.root / "outside.gguf"
        outside.write_bytes(b"synthetic")
        for value in (str(outside), str(self.models / ".." / "outside.gguf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.policy.definition(self.definition(model_path=value))
        with self.assertRaises(ValueError):
            self.policy.model_path(str(self.models.parent))
        with self.assertRaises(ValueError):
            self.policy.executable(str(outside))

    def test_options_cannot_inject_paths_flags_or_multiple_arguments(self):
        for args in ({"lora": "/outside"}, {"log-file": "/outside"},
                     {"cache-type-k": ["f16", "--lora", "/outside"]},
                     {"flash-attn": "--model"}, {"cache-type-k": "f16 --lora /outside"},
                     {"mmap": "on"}, {"port": 443}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.policy.definition(self.definition(args=args))

    def test_environment_downloads_and_network_binds_require_local_permission(self):
        for changes in ({"env": {"LD_PRELOAD": "/outside"}},
                        {"model_source": "huggingface", "model_path": "org/repo"},
                        {"download_model": True}, {"host": "0.0.0.0"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.policy.definition(self.definition(**changes))
        policy = LocalPolicy({**self.policy_value, "bind_hosts": ["0.0.0.0"]})
        self.assertEqual(policy.definition(self.definition(host="0.0.0.0"))["host"], "0.0.0.0")

    def test_executable_cannot_be_a_shell_or_inside_model_library(self):
        interpreter = self.exe.with_name("python.exe" if os.name == "nt" else "python")
        interpreter.write_bytes(b"synthetic")
        with self.assertRaises(ValueError):
            LocalPolicy({**self.policy_value, "executables": [str(interpreter)]})
        shared = self.models / self.exe.name
        shared.write_bytes(b"synthetic")
        with self.assertRaises(ValueError):
            LocalPolicy({**self.policy_value, "executables": [str(shared)]})

    def test_symlinks_cannot_escape_model_root(self):
        outside = self.root / "outside.gguf"
        outside.write_bytes(b"synthetic")
        link = self.models / "link.gguf"
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("Creating symlinks requires unavailable OS permission.")
        with self.assertRaises(ValueError):
            self.policy.model_path(str(link), file=True)

    def test_policy_is_explicit_and_bounded(self):
        for value in ({}, {"schema": 2}, {**self.policy_value, "model_roots": []},
                      {**self.policy_value, "max_servers": True},
                      {**self.policy_value, "max_servers": 33}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                LocalPolicy(value)
        path = self.root / "policy.json"
        path.write_text(json.dumps(self.policy_value))
        self.assertEqual(LocalPolicy.load(path).describe()["max_servers"], 8)


if __name__ == "__main__":
    unittest.main()
