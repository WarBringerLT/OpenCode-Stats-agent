"""Outbound-only enrollment/heartbeat client for Windows and Ubuntu.

Model operations require an explicitly configured agent-local policy.
"""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import os
from pathlib import Path
import platform
import socket
import ssl
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

if __package__:
    from .protocol import AGENT_VERSION, MAX_BODY, PROTOCOL_VERSION, encode, identity, message
else:
    from protocol import AGENT_VERSION, MAX_BODY, PROTOCOL_VERSION, encode, identity, message


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_server_url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 32 for c in value):
        raise ValueError("Agent server URL must be valid HTTPS text.")
    try:
        parts = urlsplit(value)
        port = parts.port
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.path not in ("", "/")
                or parts.query or parts.fragment or port is None or not 1024 <= port <= 65535):
            raise ValueError
        if parts.hostname != "localhost":
            address = ipaddress.ip_address(parts.hostname)
            if not (address.is_private or address.is_loopback) or address.is_multicast or address.is_unspecified:
                raise ValueError
    except ValueError as exc:
        raise ValueError("Use https://<private-IP>:<agent-port> (port 1024–65535), without a path or credentials.") from exc
    return value.rstrip("/")


def load_key(root):
    path = root / "identity.key"
    if path.is_symlink():
        raise ValueError("Agent identity must not be a symlink.")
    try:
        with path.open("xb") as file:
            os.chmod(path, 0o600)
            file.write(Ed25519PrivateKey.generate().private_bytes_raw())
    except FileExistsError:
        pass
    raw = path.read_bytes()
    if len(raw) != 32:
        raise ValueError("Invalid agent identity; restore its original identity.key.")
    return Ed25519PrivateKey.from_private_bytes(raw)


class AgentClient:
    def __init__(self, settings, key):
        if (not isinstance(settings, dict) or not isinstance(settings.get("ca"), str)
                or not settings["ca"] or "\x00" in settings["ca"]):
            raise ValueError("Invalid local agent connection settings.")
        self.server = validate_server_url(settings["server"])
        self.name = settings["name"]
        if (not isinstance(self.name, str) or not 1 <= len(self.name.strip()) <= 64
                or any(ord(c) < 32 or ord(c) == 127 for c in self.name)):
            raise ValueError("Choose an agent name of 1–64 characters.")
        self.key = key
        self.runner = None
        self.pending_results = []
        self.public_key = encode(key.public_key().public_bytes_raw())
        self.platform = {"Windows": "windows", "Linux": "linux"}.get(platform.system())
        if self.platform is None:
            raise ValueError("This agent supports Windows and Linux only.")
        # Explicit CA, hostname validation, no proxy credentials, no redirects.
        context = ssl.create_default_context(cafile=settings["ca"])
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context), NoRedirects())

    def post(self, path, payload):
        request = Request(self.server + path, data=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json"}, method="POST")
        try:
            with self.opener.open(request, timeout=10) as response:
                raw = response.read(MAX_BODY + 1)
        except HTTPError as exc:
            # Never print returned bodies, invitation codes or request payloads.
            code = exc.code
            exc.close()
            if code in (429, 500, 502, 503, 504):
                raise URLError(f"Agent listener temporarily unavailable (HTTP {code}).") from None
            raise RuntimeError(f"Agent listener rejected the request (HTTP {code}).") from None
        if len(raw) > MAX_BODY:
            raise ValueError("Agent listener response is too large.")
        body = json.loads(raw)
        if (not isinstance(body, dict) or type(body.get("protocol")) is not int
                or body["protocol"] != PROTOCOL_VERSION):
            raise ValueError("Incompatible agent listener.")
        return body

    def check_in(self, invitation=""):
        challenge = self.post("/agent/v1/challenge", {"public_key": self.public_key})
        body = {
            "protocol": PROTOCOL_VERSION, "public_key": self.public_key, "nonce": challenge["nonce"],
            "name": self.name, "platform": self.platform, "version": AGENT_VERSION,
        }
        if invitation:
            body["invitation"] = invitation
        if self.runner is not None:
            body.update(capabilities=["operations_v1"], results=self.pending_results)
        body["signature"] = encode(self.key.sign(message(body)))
        result = self.post("/agent/v1/check-in", body)
        if result.get("id") != identity(self.public_key) or result.get("status") not in ("pending", "approved"):
            raise ValueError("Unexpected agent check-in response.")
        if self.runner is not None and result["status"] == "approved":
            commands = result.get("operations", [])
            acknowledged = result.get("acknowledged", [])
            if not isinstance(commands, list) or len(commands) > 1 or not isinstance(acknowledged, list):
                raise ValueError("Invalid agent operation response.")
            self.pending_results = [item for item in self.pending_results if item["id"] not in acknowledged]
            if commands:
                if self.pending_results:
                    raise ValueError("Agent listener sent work before acknowledging the prior result.")
                self.pending_results = [self.runner.execute(commands[0])]
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path(__file__).resolve().parent / "data")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup", help="Save connection settings and request approval.")
    setup.add_argument("--server", required=True, help="HTTPS URL including the dedicated agent port.")
    setup.add_argument("--ca", required=True, type=Path, help="Trusted server CA, copied through a trusted channel.")
    setup.add_argument("--name", default=socket.gethostname())
    run = commands.add_parser("run", help="Reconnect using the saved agent identity.")
    run.add_argument("--enroll", action="store_true", help="Prompt for a fresh enrollment invitation.")
    run.add_argument("--once", action="store_true", help="Perform one check-in, then exit.")
    configure = commands.add_parser("configure", help="Approve executable/model paths LOCALLY.")
    configure.add_argument("--executable", action="append", required=True)
    configure.add_argument("--model-root", action="append", required=True)
    configure.add_argument("--bind-host", action="append")
    configure.add_argument("--max-models", type=int, default=8)
    args = parser.parse_args(argv)
    root = args.state_dir.expanduser().absolute()
    state_lock = None
    try:
        if root.is_symlink():
            raise ValueError("State directory must not be a symlink.")
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if __package__:
            from .runtime import OperationRunner, acquire_state_lock, write_private
            from .policy import LocalPolicy
        else:
            from runtime import OperationRunner, acquire_state_lock, write_private
            from policy import LocalPolicy
        state_lock = acquire_state_lock(root)
        if args.command == "configure":
            policy_path = root / "policy.json"
            if policy_path.exists() or policy_path.is_symlink():
                raise ValueError("Policy already exists. Review changes locally with the agent stopped.")
            policy = LocalPolicy({
                "schema": 1, "executables": args.executable, "model_roots": args.model_root,
                "bind_hosts": args.bind_host or ["127.0.0.1"], "max_servers": args.max_models})
            description = policy.describe()
            write_private(policy_path, json.dumps({
                "schema": 1, "executables": description["executables"],
                "model_roots": description["model_roots"], "bind_hosts": description["bind_hosts"],
                "max_servers": description["max_servers"]}).encode())
            print("Agent-local policy saved. No remote permission can expand these paths or bind addresses.")
            return 0
        settings_path = root / "connection.json"
        if settings_path.is_symlink():
            raise ValueError("Agent connection settings must not be a symlink.")
        if args.command == "setup":
            if settings_path.exists():
                raise ValueError("Agent is already configured. Use run or run --enroll; edit connection.json locally to change its server.")
            settings = {"server": validate_server_url(args.server),
                        "ca": str(args.ca.expanduser().resolve(strict=True)), "name": args.name}
        else:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
        client = AgentClient(settings, load_key(root))
        if (root / "policy.json").exists():
            client.runner = OperationRunner(root)
            client.runner.restore()
        print(f"Agent fingerprint: {identity(client.public_key)}", flush=True)
        print("Compare this full fingerprint with the pending request in the Agents dashboard.", flush=True)
        invitation = getpass.getpass("One-use enrollment code: ").strip() if (
            args.command == "setup" or args.enroll) else ""
        if args.command == "setup":
            with settings_path.open("x", encoding="utf-8") as file:
                os.chmod(settings_path, 0o600)
                json.dump(settings, file)
        previous = None
        delay = 5
        while True:
            try:
                result = client.check_in(invitation)
                invitation = ""  # Never persist the invitation.
                delay = 5
                status = result["status"]
                if status != previous:
                    print(f"Agent {status}. {'Policy-restricted operations enabled.' if client.runner else 'Enrollment only; configure a local policy to enable operations.'}", flush=True)
                    previous = status
                if getattr(args, "once", False):
                    return 0
                time.sleep(5 if status == "approved" else 15)
            except (URLError, TimeoutError, OSError) as exc:
                if getattr(args, "once", False):
                    raise ValueError("Cannot reach the agent listener with verified TLS.") from exc
                print(f"Connection unavailable; retrying in {delay}s. Check address, firewall and CA trust.", flush=True)
                time.sleep(delay)
                delay = min(delay * 2, 60)
    except KeyboardInterrupt:
        return 0
    except (ValueError, KeyError, RuntimeError, OSError) as exc:
        print(f"Agent stopped: {exc}", file=sys.stderr)
        return 1
    finally:
        if state_lock is not None:
            state_lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
