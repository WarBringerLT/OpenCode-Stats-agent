"""Client and distribution checks owned by the independent agent repository."""
from pathlib import Path
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import HTTPSHandler
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent.client import (AgentClient, NoRedirects, enrollment_parts, load_key,
                          main, trust_from_token, validate_server_url)
from agent.llama_server_supervisor import ensure_supervisor_certificate, _tls_private_key_file
from scripts.release import FILES, build

ROOT = Path(__file__).resolve().parents[2]


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self._supervisor_secret = secrets.token_bytes(32)
        self.ca = ensure_supervisor_certificate(self.root, self._supervisor_secret)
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

    def test_token_bootstrap_only_downloads_public_ca_and_rejects_mismatch(self):
        pem = self.ca.read_bytes()
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))).hexdigest()
        token = f"os1.{'a' * 43}.{digest}"
        self.assertEqual(enrollment_parts(token), ("a" * 43, digest))
        for bad in ("raw-code", token + "extra", token.replace(digest, "A" * 64)):
            with self.assertRaises(ValueError):
                enrollment_parts(bad)
        with patch("agent.client.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = pem
            self.assertEqual(trust_from_token(self.settings["server"], digest), pem.decode("ascii"))
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.full_url, self.settings["server"] + "/agent/v1/trust")
            with self.assertRaisesRegex(ValueError, "fingerprint mismatch"):
                trust_from_token(self.settings["server"], "0" * 64)
        client = AgentClient({"server": self.settings["server"], "ca_pem": pem.decode("ascii"),
                              "name": "Synthetic"}, Ed25519PrivateKey.generate())
        handler = next(item for item in client.opener.handlers if isinstance(item, HTTPSHandler))
        self.assertEqual(handler._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(handler._context.check_hostname)

    def test_real_tls_bootstrap_rejects_wrong_pin_before_sending_payload(self):
        pem = self.ca.read_bytes()
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))).hexdigest()
        received = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                received.append(("GET", self.path))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(pem)

            def do_POST(self):
                received.append(("POST", self.path))
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"protocol":1}')

        secret = self._supervisor_secret
        server = HTTPServer(("127.0.0.1", 0), Handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with _tls_private_key_file(self.root, secret) as key_file:
            tls.load_cert_chain(str(self.ca), str(key_file))
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"https://127.0.0.1:{server.server_port}"
        with self.assertRaisesRegex(ValueError, "fingerprint mismatch"):
            trust_from_token(url, "0" * 64)
        self.assertEqual(received, [("GET", "/agent/v1/trust")])
        pinned = trust_from_token(url, digest)
        client = AgentClient({"server": url, "ca_pem": pinned, "name": "Synthetic"},
                             Ed25519PrivateKey.generate())
        self.assertEqual(client.post("/agent/v1/ping", {"test": True}), {"protocol": 1})
        self.assertEqual(received[-1], ("POST", "/agent/v1/ping"))

    def test_noninteractive_setup_reuses_saved_trust_and_never_persists_token(self):
        state = self.root / "noninteractive"
        pem = self.ca.read_text(encoding="ascii")
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
        token = f"os1.{'a' * 43}.{digest}"
        with patch("agent.client.trust_from_token", return_value=pem) as trust, \
             patch("agent.client.getpass.getpass", side_effect=AssertionError("No prompt allowed")), \
             patch("agent.client.AgentClient.check_in", return_value={"status": "pending"}) as check, \
             patch("builtins.print"):
            with patch("agent.client.time.sleep", side_effect=KeyboardInterrupt):
                self.assertEqual(main(["--state-dir", str(state), "setup", "--host", "127.0.0.1",
                                       "--port", "48761", "--enrollment-token", token]), 0)
            check.assert_called_once_with("a" * 43)
            trust.assert_called_once_with(self.settings["server"], digest)
        settings = json.loads((state / "connection.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["ca_pem"], pem)
        self.assertNotIn("a" * 43, json.dumps(settings))
        original = (state / "identity.key").read_bytes()
        with patch("agent.client.getpass.getpass", side_effect=AssertionError("No prompt allowed")), \
             patch("agent.client.trust_from_token", side_effect=AssertionError("No new trust")), \
             patch("agent.client.AgentClient.check_in", return_value={"status": "approved"}) as check, \
             patch("builtins.print"):
            with patch("agent.client.time.sleep", side_effect=KeyboardInterrupt):
                self.assertEqual(main(["--state-dir", str(state), "setup", "--host", "127.0.0.1",
                                       "--port", "48761", "--enrollment-token", token]), 0)
            self.assertEqual(main(["--state-dir", str(state), "run", "--once"]), 0)
            self.assertEqual(check.call_count, 2)
            self.assertEqual([call.args for call in check.call_args_list], [("",), ("",)])
        self.assertEqual((state / "identity.key").read_bytes(), original)
        with patch("builtins.print"):
            self.assertEqual(main(["--state-dir", str(state), "setup", "--host", "127.0.0.1",
                                   "--port", "48761", "--enrollment-token",
                                   f"os1.{'a' * 43}.{'0' * 64}"]), 1)
            self.assertEqual(main(["--state-dir", str(state), "setup", "--host", "127.0.0.2",
                                   "--port", "48761", "--enrollment-token", token]), 1)
            self.assertEqual(main(["--state-dir", str(state), "run", "--enroll",
                                   "--enrollment-token", f"os1.{'a' * 43}.{'0' * 64}",
                                   "--once"]), 1)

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
