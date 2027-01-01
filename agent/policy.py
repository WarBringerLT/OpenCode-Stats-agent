"""Agent-local permissions. Remote requests cannot modify this policy."""
from __future__ import annotations

import ipaddress
import json
from pathlib import Path
import re

SAFE_ARGS = frozenset({
    "ctx-size", "port", "parallel", "temp", "top-k", "top-p", "min-p",
    "reasoning-effort", "reasoning-budget", "n-gpu-layers", "n-cpu-moe",
    "flash-attn", "cache-type-k", "cache-type-v", "metrics",
    "sleep-idle-seconds", "lazy-mode", "no-mmproj-offload",
    "image-max-tokens", "image-min-tokens", "mmap", "no-mmap", "mlock",
})


def local_path(value, *, file=False):
    if (not isinstance(value, str) or not value or len(value) > 2048
            or "\x00" in value or value.startswith(("\\\\", "//"))):
        raise ValueError("Choose an absolute local path, not a network share.")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("Choose an absolute local path.")
    path = path.resolve(strict=True)
    if not (path.is_file() if file else path.is_dir()):
        raise ValueError("The configured executable or directory does not exist.")
    return path


class LocalPolicy:
    def __init__(self, value):
        if not isinstance(value, dict) or value.get("schema") != 1:
            raise ValueError("Unsupported agent-local policy.")
        executables, roots = value.get("executables"), value.get("model_roots")
        if (not isinstance(executables, list) or not 1 <= len(executables) <= 8
                or not isinstance(roots, list) or not 1 <= len(roots) <= 8):
            raise ValueError("Configure 1–8 exact executables and 1–8 model roots locally.")
        self.executables = [local_path(item, file=True) for item in executables]
        if any(item.name.lower() not in ("llama-server", "llama-server.exe") for item in self.executables):
            raise ValueError("Approve a llama-server executable, not a shell or interpreter.")
        self.roots = [local_path(item) for item in roots]
        if any(executable.is_relative_to(root) for executable in self.executables for root in self.roots):
            raise ValueError("Executables must be outside the model-library roots.")
        downloads = value.get("download_roots", [])
        if (not isinstance(downloads, list) or len(downloads) > 8
                or any(not isinstance(item, str) for item in downloads)):
            raise ValueError("Choose at most eight download roots locally.")
        self.download_roots = [local_path(item) for item in downloads]
        if any(root not in self.roots for root in self.download_roots):
            raise ValueError("A download root must also be an approved model root.")
        binds = value.get("bind_hosts", ["127.0.0.1"])
        if (not isinstance(binds, list) or not 1 <= len(binds) <= 8
                or any(not isinstance(item, str) for item in binds)):
            raise ValueError("Choose permitted bind IPs locally.")
        self.binds = [str(ipaddress.ip_address(item)) for item in binds]
        self.max_servers = value.get("max_servers", 8)
        if type(self.max_servers) is not int or not 1 <= self.max_servers <= 32:
            raise ValueError("Local model limit must be 1–32.")

    @classmethod
    def load(cls, path):
        if path.is_symlink():
            raise ValueError("Agent policy must not be a symlink.")
        if path.stat().st_size > 16_384:
            raise ValueError("Agent policy is too large.")
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def executable(self, value):
        path = local_path(value, file=True)
        if path not in self.executables:
            raise ValueError("Executable is not approved in this agent's local policy.")
        return str(path)

    def model_path(self, value, *, file=False):
        path = local_path(value, file=file)
        if not any(path.is_relative_to(root) for root in self.roots):
            raise ValueError("Path is outside the agent's approved model-library roots.")
        return str(path)

    def describe(self):
        return {"executables": [str(item) for item in self.executables],
                "model_roots": [str(item) for item in self.roots],
                "bind_hosts": self.binds, "max_servers": self.max_servers,
                "downloads": bool(self.download_roots),
                "download_roots": [str(item) for item in self.download_roots]}

    def definition(self, value):
        if not isinstance(value, dict):
            raise ValueError("Model definition must be an object.")
        server_id = value.get("id")
        if not isinstance(server_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", server_id):
            raise ValueError("Invalid managed model identifier.")
        if value.get("execution_target", "local") != "local":
            raise ValueError("Agent-local definitions must target this agent's local supervisor.")
        if value.get("env"):
            raise ValueError("Remote environment overrides are not permitted.")
        source = value.get("model_source", "local")
        if source not in ("local", "huggingface") or type(value.get("download_model", False)) is not bool:
            raise ValueError("Choose a local GGUF or an explicitly permitted Hugging Face download.")
        downloading = source == "huggingface"
        if downloading != value.get("download_model", False):
            raise ValueError("Hugging Face models require explicit download permission.")
        args = value.get("args", {})
        if not isinstance(args, dict) or any(key not in SAFE_ARGS for key in args):
            raise ValueError("A requested llama-server option is not permitted by agent policy.")
        for key, item in args.items():
            if isinstance(item, (list, dict)) or item is None:
                raise ValueError("Remote llama-server options must be single values.")
            if isinstance(item, str) and not re.fullmatch(
                    r"(?:-?\d+(?:\.\d+)?|[A-Za-z][A-Za-z0-9_]{0,31})", item):
                raise ValueError("Remote option values cannot inject flags, paths or extra arguments.")
            if key in {"mmap", "no-mmap", "mlock"} and not isinstance(item, bool):
                raise ValueError("Memory mapping/locking options must be checkboxes.")
        host = value.get("host", "127.0.0.1")
        if host not in self.binds:
            raise ValueError("This model bind address is not approved locally.")
        if type(args.get("port", 8080)) is not int or not 1024 <= args.get("port", 8080) <= 65535:
            raise ValueError("Agent-managed inference ports must be 1024–65535.")
        executable = self.executable(value.get("executable"))
        if downloading:
            if not self.download_roots:
                raise ValueError("Remote downloads are disabled by this agent's local policy.")
            directory = self.model_path(value.get("model_directory"))
            if Path(directory) not in self.download_roots:
                raise ValueError("Download folder must be an exact approved agent-local cache root.")
            model = value.get("model_path")
        else:
            model = self.model_path(value.get("model_path"), file=True)
            if Path(model).suffix.lower() != ".gguf":
                raise ValueError("Agent-managed models must be local GGUF files.")
            directory = self.model_path(value.get("model_directory") or str(Path(model).parent))
        projector = value.get("mmproj_path", "")
        if projector:
            if downloading:
                raise ValueError("A downloaded model cannot use a separate projector path.")
            projector = self.model_path(projector, file=True)
            if Path(projector).suffix.lower() != ".gguf":
                raise ValueError("Projector must be an approved GGUF file.")
        # Shared controller validation runs on the AGENT's OS, not the master.
        from llama_server_controller import validate_server
        return validate_server({
            **value, "executable": executable, "model_path": model,
            "model_directory": directory, "mmproj_path": projector,
            "model_source": source, "download_model": downloading, "env": {},
        })
