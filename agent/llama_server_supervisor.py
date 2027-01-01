"""Independent local process owner for managed llama-server children.

The dashboard connects over authenticated loopback RPC. This process is
detached from the dashboard so a web/update restart does not close child
handles, console readers, or the metrics watchdog.
"""
from __future__ import annotations

from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import json
import logging
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import HTTPSHandler
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from llama_server_controller import LlamaServerController
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


RPC_MAX_BODY = 1_048_576
RPC_TIMEOUT = 3
SUPERVISOR_START_TIMEOUT = 8
SUPERVISOR_DOMAIN = b"opencode-stats-llama-supervisor-v1:"
TLS_DOMAIN = b"opencode-stats-llama-supervisor-tls-v1:"
P256_ORDER = int("FFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551", 16)


def supervisor_port(data_dir: str | Path) -> int:
    """Stable per-install loopback port; the secret key still authenticates it."""
    identity = os.path.normcase(str(Path(data_dir).resolve())).encode("utf-8")
    digest = hashlib.sha256(identity).digest()
    return 20_000 + int.from_bytes(digest[:4], "big") % 40_000


def supervisor_token(data_dir: str | Path, secret: bytes) -> str:
    identity = os.path.normcase(str(Path(data_dir).resolve())).encode("utf-8")
    return hmac.new(secret, SUPERVISOR_DOMAIN + identity, hashlib.sha256).hexdigest()


def _tls_private_key(data_dir: Path, secret: bytes):
    identity = os.path.normcase(str(data_dir.resolve())).encode("utf-8")
    material = hmac.new(secret, TLS_DOMAIN + identity, hashlib.sha256).digest()
    scalar = int.from_bytes(material, "big") % (P256_ORDER - 1) + 1
    return ec.derive_private_key(scalar, ec.SECP256R1())


def ensure_supervisor_certificate(data_dir: str | Path, secret: bytes) -> Path:
    """Create or validate the per-install self-signed identity certificate."""
    data_dir = Path(data_dir).resolve()
    cert_path = data_dir / "llama-supervisor.crt"
    key = _tls_private_key(data_dir, secret)
    if cert_path.exists():
        try:
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        except (OSError, ValueError) as exc:
            raise RuntimeError("The LLM supervisor certificate is malformed.") from exc
        if cert.public_key().public_numbers() != key.public_key().public_numbers():
            raise RuntimeError("The LLM supervisor certificate does not match this installation key.")
        return cert_path

    now = datetime.now(timezone.utc)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "OpenCode Stats LLM Supervisor"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "OpenCode Stats local installation"),
    ])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectAlternativeName([
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([
            ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH,
        ]), critical=False)
        .sign(key, hashes.SHA256())
    )
    encoded = certificate.public_bytes(serialization.Encoding.PEM)
    handle, temporary = tempfile.mkstemp(prefix=".llama-supervisor-cert-", dir=data_dir)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(encoded)
        os.chmod(temporary, 0o600)
        try:
            os.replace(temporary, cert_path)
        except OSError:
            if not cert_path.is_file():
                raise
    finally:
        Path(temporary).unlink(missing_ok=True)
    return cert_path


@contextmanager
def _tls_private_key_file(data_dir: Path, secret: bytes):
    """Materialize the derived key only long enough for OpenSSL to load it."""
    key = _tls_private_key(data_dir, secret)
    encoded = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    handle, temporary = tempfile.mkstemp(prefix=".llama-supervisor-key-", dir=data_dir)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(encoded)
        os.chmod(temporary, 0o600)
        yield temporary
    finally:
        Path(temporary).unlink(missing_ok=True)


def _client_tls_context(data_dir: Path, secret: bytes) -> ssl.SSLContext:
    cert_path = ensure_supervisor_certificate(data_dir, secret)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cafile=str(cert_path))
    with _tls_private_key_file(data_dir, secret) as key_path:
        context.load_cert_chain(certfile=str(cert_path), keyfile=key_path)
    return context


def _server_tls_context(data_dir: Path, secret: bytes) -> ssl.SSLContext:
    cert_path = ensure_supervisor_certificate(data_dir, secret)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cafile=str(cert_path))
    context.verify_mode = ssl.CERT_REQUIRED
    with _tls_private_key_file(data_dir, secret) as key_path:
        context.load_cert_chain(certfile=str(cert_path), keyfile=key_path)
    return context


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SupervisorClient:
    """Authenticated RPC facade with lazy, detached supervisor startup."""

    def __init__(self, data_dir: str | Path, secret: bytes, logger=None, *,
                 port: int | None = None, launch: bool = True):
        self.data_dir = Path(data_dir).resolve()
        self.secret = bytes(secret)
        self.logger = logger
        self.port = port if port is not None else supervisor_port(self.data_dir)
        self.launch = launch
        self.token = supervisor_token(self.data_dir, self.secret)
        self._start_lock = threading.Lock()
        self._snapshots_batch_supported: bool | None = None
        if len(self.secret) != 32:
            raise ValueError("Invalid supervisor authentication key.")
        ensure_supervisor_certificate(self.data_dir, self.secret)
        self._opener = build_opener(
            ProxyHandler({}), _NoRedirect(),
            HTTPSHandler(context=_client_tls_context(self.data_dir, self.secret)),
        )
        if self.launch:
            self._ensure_started()
        else:
            self._request_once({"op": "ping"})

    def _request_once(self, payload: dict) -> dict:
        data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        request = Request(
            f"https://127.0.0.1:{self.port}/rpc", data=data, method="POST",
            headers={"Authorization": f"Bearer {self.token}",
                     "Content-Type": "application/json", "Connection": "close"},
        )
        try:
            with self._opener.open(request, timeout=RPC_TIMEOUT) as response:
                result = json.loads(response.read(RPC_MAX_BODY + 1).decode("utf-8"))
        except HTTPError as exc:
            try:
                error = json.loads(exc.read(RPC_MAX_BODY + 1).decode("utf-8"))
            except (ValueError, UnicodeError, OSError):
                error = None
            finally:
                exc.close()
            if isinstance(error, dict) and isinstance(error.get("error"), str):
                raise RuntimeError(f"LLM process supervisor error: {error['error']}") from exc
            raise RuntimeError(f"LLM process supervisor is unavailable: {exc}") from exc
        except (URLError, OSError, ValueError, UnicodeError) as exc:
            raise RuntimeError(f"LLM process supervisor is unavailable: {exc}") from exc
        if not isinstance(result, dict) or result.get("ok") is not True:
            message = result.get("error", "invalid supervisor response") if isinstance(result, dict) else "invalid supervisor response"
            raise RuntimeError(f"LLM process supervisor error: {message}")
        return result

    def _ensure_started(self) -> None:
        try:
            self._request_once({"op": "ping"})
            return
        except RuntimeError:
            pass
        with self._start_lock:
            try:
                self._request_once({"op": "ping"})
                return
            except RuntimeError:
                pass
            if not self.launch:
                raise RuntimeError("LLM process supervisor is unavailable.")
            root = Path(__file__).resolve().parent
            script = root / "scripts" / "llama_supervisor.py"
            if not script.is_file():
                raise RuntimeError("LLM process supervisor launcher is missing.")
            log_path = self.data_dir / "llama-supervisor.log"
            flags = 0
            kwargs = {
                "cwd": str(root), "stdin": subprocess.DEVNULL,
                "stdout": log_path.open("ab"), "stderr": subprocess.STDOUT,
                "close_fds": True, "shell": False,
            }
            if os.name == "nt":
                flags = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                         | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                         | getattr(subprocess, "CREATE_NO_WINDOW", 0))
                kwargs["creationflags"] = flags
            else:
                kwargs["start_new_session"] = True
            try:
                # The child is intentionally detached and has no wait() owner
                # in the web process. Let subprocess retain it for opportunistic
                # reaping without emitting a false live-child ResourceWarning.
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", ResourceWarning)
                    process = subprocess.Popen(
                        [sys.executable, str(script), "--data-dir", str(self.data_dir)],
                        **kwargs,
                    )
                    del process
            finally:
                kwargs["stdout"].close()
            # A competing dashboard process may have won the bind race. In
            # either case, authenticate to the one supervisor that owns the port.
            deadline = time.monotonic() + 8
            last_error = None
            while time.monotonic() < deadline:
                try:
                    self._request_once({"op": "ping"})
                    return
                except RuntimeError as exc:
                    last_error = exc
                    time.sleep(0.1)
            raise RuntimeError(
                "Could not start or connect to the LLM process supervisor. "
                f"Check {log_path} for details."
            ) from last_error

    def _call(self, operation: str, **payload) -> dict:
        message = {"op": operation, **payload}
        try:
            return self._request_once(message)
        except RuntimeError as exc:
            if str(exc).startswith("LLM process supervisor error:"):
                raise
            if not self.launch:
                raise
            # The process owner can intentionally exit after a confirmed
            # kill-all. Lazily start a fresh supervisor on the next operation.
            self._ensure_started()
            return self._request_once(message)

    def snapshot(self, server: dict, log_limit: int = 200) -> dict:
        return self._call("snapshot", server=server, log_limit=log_limit)["server"]

    def snapshots(self, servers: list[dict], log_limit: int = 200) -> list[dict]:
        """Fetch a dashboard's snapshots in one RPC, with compatibility for older owners."""
        if self._snapshots_batch_supported is False:
            return [self.snapshot(server, log_limit) for server in servers]
        try:
            result = self._call("snapshots", servers=servers, log_limit=log_limit)
        except RuntimeError as exc:
            if "Unsupported supervisor operation" not in str(exc):
                raise
            self._snapshots_batch_supported = False
            return [self.snapshot(server, log_limit) for server in servers]
        snapshots = result.get("servers")
        if not isinstance(snapshots, list) or len(snapshots) != len(servers):
            raise RuntimeError("LLM process supervisor returned an invalid snapshot batch.")
        self._snapshots_batch_supported = True
        return snapshots

    def reconcile(self, servers: list[dict], manager: dict | None = None,
                  preferred_id: str | None = None) -> None:
        self._call("reconcile", servers=servers, manager=manager or {},
                   preferred_id=preferred_id)

    def request_start(self, server_id: str, servers: list[dict],
                      manager: dict | None = None) -> None:
        self._call("request_start", server_id=server_id, servers=servers,
                   manager=manager or {})

    def stop(self, server: dict) -> dict:
        return self._call("stop", server=server)["server"]

    def forget(self, server_id: str) -> None:
        self._call("forget", server_id=server_id)

    def poll_metrics(self, server: dict) -> None:
        self._call("poll_metrics", server=server)

    def shutdown(self) -> None:
        """Explicit local maintenance/test operation; never called by web shutdown."""
        self._call("shutdown")
        deadline = time.monotonic() + SUPERVISOR_START_TIMEOUT
        while time.monotonic() < deadline:
            try:
                self._request_once({"op": "ping"})
            except RuntimeError:
                return
            time.sleep(0.05)
        raise RuntimeError("LLM process supervisor did not stop after shutdown was requested.")


class SupervisorService:
    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir).resolve()
        secret = (self.data_dir / "secret.key").read_bytes()
        if len(secret) != 32:
            raise RuntimeError("Invalid app encryption secret for LLM supervisor.")
        self.token = supervisor_token(self.data_dir, secret)
        self.secret = secret
        ensure_supervisor_certificate(self.data_dir, secret)
        self.controller = LlamaServerController(logging.getLogger("llama-supervisor"))
        self._desired_lock = threading.RLock()
        self._servers: list[dict] = []
        self._manager: dict = {}
        self._shutdown = threading.Event()
        self._watchdog_thread = threading.Thread(
            target=self._watchdog, daemon=True, name="llama-supervisor-watchdog")
        self._watchdog_thread.start()

    def _watchdog(self) -> None:
        while not self._shutdown.wait(1):
            try:
                # Keep desired-state snapshots and their reconciliation atomic
                # with explicit dashboard commands such as kill-all.
                with self._desired_lock:
                    servers, manager = list(self._servers), dict(self._manager)
                    self.controller.reconcile(servers, manager)
                poll_targets = [
                    (server, self.controller.should_poll_slots(server, servers, manager))
                    for server in servers
                ]
                if poll_targets:
                    with ThreadPoolExecutor(
                            max_workers=min(16, len(poll_targets)),
                            thread_name_prefix="llama-metrics") as pool:
                        list(pool.map(
                            lambda target: self.controller.poll_metrics(
                                target[0], poll_slots=target[1]),
                            poll_targets))
            except Exception:
                logging.getLogger("llama-supervisor").exception(
                    "Independent llama supervision cycle failed")

    def dispatch(self, message: dict) -> dict:
        if not isinstance(message, dict):
            raise ValueError("RPC payload must be an object.")
        operation = message.get("op")
        if operation == "ping":
            return {"ok": True, "pid": os.getpid()}
        if operation == "shutdown":
            if self.http_server is not None:
                threading.Thread(target=self.http_server.shutdown, daemon=True).start()
            return {"ok": True}
        if operation == "snapshot":
            return {"ok": True, "server": self.controller.snapshot(
                message["server"], message.get("log_limit", 200))}
        if operation == "snapshots":
            servers = message.get("servers")
            if (not isinstance(servers, list) or len(servers) > 32
                    or any(not isinstance(server, dict) for server in servers)):
                raise ValueError("Snapshot batch must contain at most 32 servers.")
            log_limit = message.get("log_limit", 200)
            return {"ok": True, "servers": [
                self.controller.snapshot(server, log_limit) for server in servers
            ]}
        if operation == "reconcile":
            with self._desired_lock:
                self._servers = list(message["servers"])
                self._manager = dict(message.get("manager") or {})
                servers, manager = list(self._servers), dict(self._manager)
                self.controller.reconcile(servers, manager,
                                           message.get("preferred_id"))
        elif operation == "request_start":
            with self._desired_lock:
                self._servers = list(message["servers"])
                self._manager = dict(message.get("manager") or {})
                servers, manager = list(self._servers), dict(self._manager)
                self.controller.request_start(message["server_id"], servers, manager)
        elif operation == "stop":
            target = message["server"]
            with self._desired_lock:
                self._servers = [
                    {**item, "desired_running": False} if item.get("id") == target.get("id")
                    else item for item in self._servers
                ]
            return {"ok": True, "server": self.controller.stop(target)}
        elif operation == "forget":
            with self._desired_lock:
                self._servers = [
                    item for item in self._servers if item.get("id") != message["server_id"]
                ]
            self.controller.forget(message["server_id"])
        elif operation == "poll_metrics":
            self.controller.poll_metrics(message["server"])
        else:
            raise ValueError("Unsupported supervisor operation.")
        return {"ok": True}

    def serve(self, port: int) -> None:
        service = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                logging.getLogger("llama-supervisor").debug(fmt, *args)

            def do_POST(self):
                if self.path != "/rpc" or self.client_address[0] not in {"127.0.0.1", "::1"}:
                    self.send_error(404)
                    return
                authorization = self.headers.get("Authorization", "")
                supplied = authorization[7:] if authorization.startswith("Bearer ") else ""
                if not hmac.compare_digest(supplied.encode("utf-8"),
                                           service.token.encode("ascii")):
                    self.send_error(401)
                    return
                raw_length = self.headers.get("Content-Length", "")
                try:
                    length = int(raw_length)
                except ValueError:
                    self.send_error(400)
                    return
                if not 0 <= length <= RPC_MAX_BODY:
                    self.send_error(413)
                    return
                try:
                    message = json.loads(self.rfile.read(length).decode("utf-8"))
                    result = service.dispatch(message)
                    status = 200
                except (KeyError, TypeError, ValueError, UnicodeError) as exc:
                    result, status = {"ok": False, "error": str(exc)[:500]}, 400
                except Exception:
                    logging.getLogger("llama-supervisor").exception("Supervisor RPC failed")
                    result, status = {"ok": False, "error": "Supervisor operation failed."}, 500
                encoded = json.dumps(result, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(encoded)
                self.close_connection = True

        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        server.socket = _server_tls_context(self.data_dir, self.secret).wrap_socket(
            server.socket, server_side=True)
        server.daemon_threads = True
        self.http_server = server
        server.serve_forever(poll_interval=0.5)
