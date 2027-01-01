"""Client and distribution checks owned by the independent agent repository."""
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import HTTPSHandler
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent.client import AgentClient, NoRedirects, load_key, main, validate_server_url
from agent.llama_server_supervisor import ensure_supervisor_certificate
from scripts.release import FILES, build

ROOT = Path(__file__).resolve().parents[2]


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ca = ensure_supervisor_certificate(self.root, secrets.token_bytes(32))
        self.settings = {"server": "https://127.0.0.1:48761", "ca": str(self.ca), "name": "Synthetic"}

    def test_url_restrictions(self):
        for value in ("http://192.168.1.2:48761", "https://example.com:48761",
                      "https://8.8.8.8:48761", "https://user:pass@192.168.1.2:48761",
                      "https://127.0.0.1:48761/path", "https://127.0.0.1:48761?x=1",
                      "https://0.0.0.0:48761", "https://127.0.0.1:443", None, []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_server_url(value)
        self.assertEqual(validate_server_url("https://192.168.1.2:48761/"),
                         "https://192.168.1.2:48761")

    def test_identity_is_persistent_and_corruption_is_not_replaced(self):
        key = load_key(self.root).private_bytes_raw()
        self.assertEqual(load_key(self.root).private_bytes_raw(), key)
        (self.root / "identity.key").write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            load_key(self.root)
        self.assertEqual((self.root / "identity.key").read_bytes(), b"invalid")

    def test_verified_tls_without_ambient_proxies_or_redirects(self):
        with patch.dict("os.environ", {"HTTPS_PROXY": "http://127.0.0.1:1"}):
            client = AgentClient(self.settings, Ed25519PrivateKey.generate())
        handler = next(item for item in client.opener.handlers if isinstance(item, HTTPSHandler))
        self.assertTrue(handler._context.check_hostname)
        self.assertEqual(handler._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertFalse(any(getattr(item, "proxies", {}) for item in client.opener.handlers))
        self.assertIsNone(NoRedirects().redirect_request(None, None, 302, "", {}, "https://example.com"))

    def test_missing_trust_certificate_fails_closed(self):
        with self.assertRaises(OSError):
            AgentClient({**self.settings, "ca": str(self.root / "missing.crt")}, Ed25519PrivateKey.generate())

    def test_cli_does_not_persist_invitation_and_reuses_identity(self):
        state = self.root / "state"
        with patch("agent.client.getpass.getpass", return_value="synthetic-one-use-code"), \
             patch("agent.client.AgentClient.check_in", return_value={"status": "pending"}) as check, \
             patch("agent.client.time.sleep", side_effect=KeyboardInterrupt), \
             patch("builtins.print"):
            self.assertEqual(main([
                "--state-dir", str(state), "setup", "--server", self.settings["server"],
                "--ca", str(self.ca), "--name", "Synthetic"]), 0)
            check.assert_called_once_with("synthetic-one-use-code")
        original = (state / "identity.key").read_bytes()
        self.assertNotIn("synthetic-one-use-code", (state / "connection.json").read_text())
        with patch("agent.client.AgentClient.check_in", return_value={"status": "approved"}), \
             patch("builtins.print"):
            self.assertEqual(main(["--state-dir", str(state), "run", "--once"]), 0)
        self.assertEqual((state / "identity.key").read_bytes(), original)

    def package(self):
        source = self.root / "source"
        for name in FILES:
            target = source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        private = source / "agent" / "data"
        private.mkdir()
        (private / "identity.key").write_bytes(b"synthetic secret")
        (private / "policy.json").write_text('{"synthetic":true}')
        return build("0.1.2", source)

    def test_release_excludes_runtime_state(self):
        with zipfile.ZipFile(self.package()) as archive:
            self.assertEqual(set(archive.namelist()), set(FILES) | {"VERSION", "agent/VERSION"})
            self.assertFalse(any("/data/" in name or name.endswith(".key") for name in archive.namelist()))

    def test_extracted_client_runs_without_dashboard_source(self):
        destination = self.root / "extracted"
        with zipfile.ZipFile(self.package()) as archive:
            archive.extractall(destination)
        result = subprocess.run([sys.executable, str(destination / "agent" / "client.py"), "--help"],
                                cwd=destination, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("setup", result.stdout)


if __name__ == "__main__":
    unittest.main()
