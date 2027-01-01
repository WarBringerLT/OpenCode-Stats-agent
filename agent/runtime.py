"""Policy-restricted operations backed by the detached LLM process supervisor."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# Exported agents carry explicit copies of the shared supervisor/controller
# source next to this module; development uses the same modules in the checkout.
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

if __package__:
    from .policy import LocalPolicy
else:
    from policy import LocalPolicy

STATE_AAD = b"opencode-stats-agent-desired-v1"
READ_ONLY = frozenset({"describe", "list_folders", "list_models", "inspect_executable", "snapshot"})
ALLOWED = READ_ONLY | {"reconcile", "start", "stop", "restart", "disable", "remove"}


def write_private(path, data):
    """Atomically replace only known local state files; never model files."""
    if path.is_symlink():
        raise ValueError("Agent state must not be a symlink.")
    staged = path.with_name(path.name + ".new")
    if staged.is_symlink():
        raise ValueError("Agent state staging file must not be a symlink.")
    created = False
    try:
        with staged.open("xb") as out:
            created = True
            os.chmod(staged, 0o600)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(staged, path)
    finally:
        # A stale staging file is never overwritten on entry.
        if created and staged.exists() and not staged.is_symlink():
            staged.unlink()


def acquire_state_lock(root):
    path = root / "agent.lock"
    if path.is_symlink():
        raise ValueError("Agent lock must not be a symlink.")
    handle = path.open("a+b")
    try:
        os.chmod(path, 0o600)
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise ValueError("Another agent process is using this state directory.") from exc
    return handle


def manager_settings(value):
    if not isinstance(value, dict) or set(value) - {"max_active", "mode", "idle_seconds"}:
        raise ValueError("Invalid per-agent model-manager settings.")
    maximum, mode, idle = value.get("max_active", 1), value.get("mode", "native"), value.get("idle_seconds", 60)
    if (type(maximum) is not int or not 1 <= maximum <= 32 or mode not in ("native", "switch")
            or type(idle) is not int or not 5 <= idle <= 3600):
        raise ValueError("Invalid per-agent model-manager settings.")
    return {"max_active": maximum, "mode": mode, "idle_seconds": idle}


class OperationRunner:
    def __init__(self, root, *, supervisor=None):
        self.root = Path(root)
        self.policy = LocalPolicy.load(self.root / "policy.json")
        self.supervisor = supervisor
        self.results = {}
        self.journal_path = self.root / "operation-journal.json"
        if self.journal_path.is_symlink():
            raise ValueError("Agent journal must not be a symlink.")
        self.journal = json.loads(self.journal_path.read_text()) if self.journal_path.exists() else {}
        if not isinstance(self.journal, dict) or len(self.journal) > 256:
            raise ValueError("Invalid agent operation journal.")
        secret_path = self.root / "secret.key"
        if secret_path.is_symlink():
            raise ValueError("Agent supervisor secret must not be a symlink.")
        try:
            with secret_path.open("xb") as out:
                os.chmod(secret_path, 0o600)
                out.write(secrets.token_bytes(32))
        except FileExistsError:
            pass
        self.secret = secret_path.read_bytes()
        if len(self.secret) != 32:
            raise ValueError("Invalid agent-local supervisor secret.")
        self.servers, self.manager = [], manager_settings({})
        state_path = self.root / "desired.enc"
        if state_path.is_symlink():
            raise ValueError("Agent desired state must not be a symlink.")
        if state_path.exists():
            raw = state_path.read_bytes()
            try:
                value = json.loads(AESGCM(self.secret).decrypt(raw[:12], raw[12:], STATE_AAD))
            except Exception as exc:
                raise ValueError("Cannot decrypt agent desired state; restore its matching local secret.") from exc
            self.servers = self.definitions(value["servers"])
            self.manager = manager_settings(value["manager"])

    def controller(self):
        if self.supervisor is None:
            from llama_server_supervisor import SupervisorClient
            self.supervisor = SupervisorClient(self.root, self.secret)
        return self.supervisor

    def restore(self):
        if self.servers:
            self.controller().reconcile(self.servers, self.manager)

    def definitions(self, values):
        if not isinstance(values, list) or len(values) > self.policy.max_servers:
            raise ValueError("Too many models for the agent's local policy.")
        clean = [self.policy.definition(item) for item in values]
        if len({item["id"] for item in clean}) != len(clean):
            raise ValueError("Duplicate managed model identifiers.")
        ports = [item["args"]["port"] for item in clean if item["enabled"]]
        if len(set(ports)) != len(ports):
            raise ValueError("Each enabled model needs a distinct inference port.")
        return clean

    def save_desired(self, servers, manager):
        """Commit a prepared candidate before changing memory or process state."""
        iv = secrets.token_bytes(12)
        raw = json.dumps({"servers": servers, "manager": manager}).encode()
        write_private(self.root / "desired.enc", iv + AESGCM(self.secret).encrypt(iv, raw, STATE_AAD))
        self.servers, self.manager = servers, manager

    def execute(self, operation):
        operation_id = operation.get("id") if isinstance(operation, dict) else None
        if not isinstance(operation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", operation_id):
            raise ValueError("Invalid agent operation identifier.")
        result = {"id": operation_id, "status": "failed"}
        recorded = False
        try:
            if set(operation) != {"id", "name", "payload", "expires_at"}:
                raise ValueError("Unsupported agent operation fields.")
            deadline = operation["expires_at"]
            if (type(deadline) not in (int, float) or not math.isfinite(deadline)
                    or not time.time() < deadline <= time.time() + 120):
                raise ValueError("Expired or invalid agent operation deadline.")
            if not isinstance(operation["name"], str) or operation["name"] not in ALLOWED:
                raise ValueError("Unsupported agent operation.")
            if not isinstance(operation["payload"], dict):
                raise ValueError("Invalid agent operation payload.")
            raw = json.dumps(operation, sort_keys=True, allow_nan=False).encode()
            if len(raw) > 66_000:
                raise ValueError("Agent operation is too large.")
            digest = hashlib.sha256(raw).hexdigest()
            self.journal = {key: item for key, item in self.journal.items()
                            if item["expires_at"] > time.time()}
            self.results = {key: item for key, item in self.results.items() if key in self.journal}
            previous = self.journal.get(operation_id)
            if previous:
                if previous["digest"] != digest:
                    return {**result, "error": "Operation ID was reused with a different payload."}
                return self.results.get(operation_id, {
                    "id": operation_id, "status": "unknown",
                    "error": "Operation was recorded before a client restart; inspect model state instead of replaying it."})
            if len(self.journal) >= 256:
                raise ValueError("Agent operation journal is full.")
            self.journal[operation_id] = {"digest": digest, "expires_at": deadline, "status": "started"}
            write_private(self.journal_path, json.dumps(self.journal).encode())
            recorded = True
            output = self.dispatch(operation["name"], operation["payload"])
            if len(json.dumps(output, allow_nan=False).encode()) > 120_000:
                raise ValueError("Agent operation output is too large; use a narrower query.")
            result["result"] = output
            result["status"] = "succeeded"
        except (ValueError, KeyError, TypeError, OSError) as exc:
            result["error"] = str(exc)[:500]
        except RuntimeError:
            result.update(status="unknown", error="Supervisor outcome is uncertain. Inspect model state before issuing another action.")
        if recorded:
            self.journal[operation_id]["status"] = result["status"]
            write_private(self.journal_path, json.dumps(self.journal).encode())
            self.results[operation_id] = result
        return result

    def dispatch(self, name, payload):
        if name == "describe":
            return self.policy.describe()
        if name == "list_folders":
            from model_library import list_folders
            if not payload.get("path"):
                return {"path": "", "parent": "",
                        "folders": [{"name": str(root), "path": str(root)}
                                    for root in self.policy.roots], "truncated": False}
            path = self.policy.model_path(payload.get("path") or str(self.policy.roots[0]))
            result = list_folders(path)
            if not any(Path(result["parent"]).is_relative_to(root) for root in self.policy.roots):
                result["parent"] = ""
            result["folders"] = [item for item in result["folders"]
                                 if any(Path(item["path"]).resolve().is_relative_to(root) for root in self.policy.roots)]
            return result
        if name == "list_models":
            from model_library import list_models
            return list_models(self.policy.model_path(payload.get("directory") or str(self.policy.roots[0])))
        if name == "inspect_executable":
            from llama_server_controller import inspect_llama_executable
            result = inspect_llama_executable(self.policy.executable(payload.get("executable")))
            # Help output can be large; bound wire output independently.
            if len(json.dumps(result).encode()) > 120_000:
                raise ValueError("Executable option catalog is too large to return.")
            return result
        if name == "snapshot":
            snapshots = self.controller().snapshots(self.servers, log_limit=10)
            if len(json.dumps(snapshots).encode()) > 120_000:
                raise ValueError("Model snapshots are too large to return.")
            return {"servers": snapshots}
        if name == "reconcile":
            clean = self.definitions(payload.get("servers"))
            manager = manager_settings(payload.get("manager", {}))
            previous = {item["id"]: item for item in self.servers}
            self.save_desired(clean, manager)
            current = {item["id"]: item for item in clean}
            for server_id, old in previous.items():
                if current.get(server_id) != old:
                    self.controller().stop(old)
            self.controller().reconcile(clean, manager)
            return {"configured": len(clean)}
        server_id = payload.get("server_id")
        server = next((item for item in self.servers if item["id"] == server_id), None)
        if server is None:
            raise ValueError("Operation targets no model owned by this agent.")
        if name == "remove":
            candidate = [item for item in self.servers if item["id"] != server_id]
        else:
            server = {**server, "desired_running": name in ("start", "restart"),
                      "enabled": False if name == "disable" else True if name in ("start", "restart") else server["enabled"]}
            candidate = [server if item["id"] == server_id else item for item in self.servers]
        if name in ("start", "restart"):
            # Enabling a disabled definition may collide with another enabled
            # port; files/permissions can also change after initial reconcile.
            candidate = self.definitions(candidate)
            server = next(item for item in candidate if item["id"] == server_id)
        self.save_desired(candidate, self.manager)
        if name in ("stop", "restart", "disable", "remove"):
            self.controller().stop(server)
        self.controller().reconcile(self.servers, self.manager)
        if name == "remove":
            self.controller().forget(server_id)
        return {"server_id": server_id, "action": name}
