"""Lifecycle management for locally configured llama-server processes."""
from __future__ import annotations

from collections import deque
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import zlib
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from model_library import default_model_directory, model_directory


DEFAULT_ARGS = {
    "ctx-size": 65536,
    "port": 8080,
    "parallel": 1,
    "temp": 0.8,
    "top-k": 40,
    "top-p": 0.95,
    "reasoning-effort": "low",
    "reasoning-budget": 16384,
}
SHORT_OPTIONS = {"n-gpu-layers": "-ngl", "ctx-size": "-c", "parallel": "-np",
                 "flash-attn": "-fa", "cache-type-k": "-ctk", "cache-type-v": "-ctv",
                 "override-tensor": "-ot"}
ARG_NAME = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
MAX_LOG_LINES = 1000
DEFAULT_LOG_VIEW_LINES = 200
RESTART_BACKOFF = 30
METRICS_TIMEOUT = 0.5
NATIVE_STANDBY_SLEEP_SECONDS = 5
NATIVE_STANDBY_RESTART_COOLDOWN = 90
ERROR_HINTS = (
    "failed to load model", "not enough memory", "out of memory",
    "failed to allocate", "error loading model", "error: ",
)
READY_HINTS = ("listening on", "server is listening", "main: server is listening")
HF_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*(?::[A-Za-z0-9._-]+)?$")
HELP_OPTION = re.compile(r"(?<![\w-])--[A-Za-z0-9][A-Za-z0-9-]*|(?<![\w-])-[A-Za-z][A-Za-z0-9-]*")
_OPTION_CACHE_LOCK = threading.Lock()
_OPTION_CACHE: dict[tuple[str, int, int], dict] = {}


class CompressedLogBuffer:
    """Bounded chronological log history with repeated text compressed in chunks."""

    def __init__(self, max_lines: int = MAX_LOG_LINES, chunk_lines: int = 64):
        self.max_lines = max(1, int(max_lines))
        self.chunk_lines = max(1, int(chunk_lines))
        self._blocks: deque[tuple[int, bytes]] = deque()
        self._tail: list[str] = []
        self._size = 0
        self._lock = threading.RLock()

    def append(self, line: str) -> None:
        with self._lock:
            self._tail.append(str(line))
            self._size += 1
            if len(self._tail) >= self.chunk_lines:
                self._seal()
            self._trim()

    def _encode(self, lines: list[str]) -> bytes:
        payload = json.dumps(lines, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return zlib.compress(payload, level=6)

    def _decode(self, block: tuple[int, bytes]) -> list[str]:
        return json.loads(zlib.decompress(block[1]).decode("utf-8"))

    def _seal(self) -> None:
        if self._tail:
            lines = self._tail
            self._blocks.append((len(lines), self._encode(lines)))
            self._tail = []

    def _trim(self) -> None:
        overflow = self._size - self.max_lines
        while overflow > 0 and self._blocks:
            count, data = self._blocks[0]
            remove = min(overflow, count)
            if remove == count:
                self._blocks.popleft()
            else:
                lines = self._decode((count, data))[remove:]
                self._blocks[0] = (len(lines), self._encode(lines))
            self._size -= remove
            overflow -= remove
        if overflow > 0:
            del self._tail[:overflow]
            self._size -= overflow

    def tail(self, limit: int = DEFAULT_LOG_VIEW_LINES) -> list[str]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = DEFAULT_LOG_VIEW_LINES
        limit = max(0, min(limit, self.max_lines))
        if limit == 0:
            return []
        with self._lock:
            lines = self._tail[-limit:]
            remaining = limit - len(lines)
            for block in reversed(self._blocks):
                if remaining <= 0:
                    break
                decoded = self._decode(block)
                selected = decoded[-remaining:]
                lines = selected + lines
                remaining -= len(selected)
            return lines

    @property
    def compressed_bytes(self) -> int:
        with self._lock:
            return sum(len(data) for _, data in self._blocks)


def parse_llama_help(output: str) -> list[dict]:
    """Parse llama.cpp's aligned --help text without assuming a fixed option set."""
    options = []
    category = "General"
    current = None

    def finish():
        if current is None:
            return
        description = " ".join(current.pop("_description", [])).strip()
        primary = next((name for name in current["aliases"]
                        if name.startswith("--") and not name.startswith("--no-")),
                       current["aliases"][0])
        syntax = current["syntax"]
        choices_match = re.search(r"[\[{]([^}\]]+)[}\]]", syntax)
        choices = []
        if choices_match:
            choices = [value.strip() for value in re.split(r"[|,]", choices_match.group(1))
                       if value.strip()]
        name = primary.lstrip("-")
        dangerous = any(part in name for part in (
            "tools", "agent", "mcp", "connect", "service-sock", "private-urls",
            "media-path", "models-dir", "models-preset",
        ))
        sensitive = any(part in name for part in (
            "api-key", "hf-token", "connect-code",
        ))
        one_shot = name in {
            "help", "usage", "version", "list-devices", "cache-list", "completion-bash",
            "completion-fish", "completion-powershell",
        }
        options.append({
            "name": name,
            "aliases": current["aliases"],
            "syntax": syntax,
            "takes_value": bool(syntax),
            "choices": choices,
            "category": current["category"],
            "description": description[:3000],
            "risk": "high" if dangerous else "sensitive" if sensitive
            else "oneshot" if one_shot else "normal",
        })

    for line in output.splitlines():
        if line.startswith("-----") and line.endswith("-----"):
            finish()
            current = None
            category = line.strip("- ").strip() or "General"
            continue
        if line.startswith("-") and not line.startswith("---"):
            finish()
            declaration = line[:40]
            matches = list(HELP_OPTION.finditer(declaration))
            if not matches:
                current = None
                continue
            tail = declaration[matches[-1].end():]
            syntax_parts = re.split(r"\s{2,}", tail, maxsplit=1)
            syntax = syntax_parts[0].strip(" ,\t")
            first_description = syntax_parts[1].strip() if len(syntax_parts) > 1 else ""
            description = " ".join(part for part in (
                first_description, line[40:].strip() if len(line) > 40 else ""
            ) if part)
            current = {
                "aliases": list(dict.fromkeys(match.group(0) for match in matches)),
                "syntax": syntax,
                "category": category,
                "_description": [description] if description else [],
            }
            continue
        if current is not None and line.strip():
            current["_description"].append(line.strip())
    finish()
    unique = {}
    for option in options:
        unique[option["name"]] = option
    return list(unique.values())


def inspect_llama_executable(executable: str) -> dict:
    """Read --version/--help from the explicitly selected local binary."""
    if not isinstance(executable, str) or not executable.strip() or len(executable) > 1024:
        raise ValueError("Choose a llama-server executable first.")
    path = Path(executable).expanduser()
    try:
        path = path.resolve(strict=True)
        stat = path.stat()
    except OSError as exc:
        raise ValueError(f"Could not inspect the selected executable: {exc}") from exc
    if not path.is_file():
        raise ValueError("The selected llama-server executable is not a file.")
    cache_key = (str(path), stat.st_size, stat.st_mtime_ns)
    with _OPTION_CACHE_LOCK:
        cached = _OPTION_CACHE.get(cache_key)
        if cached is not None:
            return cached
    kwargs = {"capture_output": True, "text": True, "encoding": "utf-8",
              "errors": "replace", "timeout": 15, "shell": False}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        version = subprocess.run([str(path), "--version"], **kwargs)
        help_result = subprocess.run([str(path), "--help"], **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("llama-server did not finish its version/help check within 15 seconds.") from exc
    except OSError as exc:
        raise ValueError(f"Could not run the selected llama-server executable: {exc}") from exc
    help_text = (help_result.stdout or "") + "\n" + (help_result.stderr or "")
    options = parse_llama_help(help_text)
    if not options:
        raise ValueError("This executable returned no parseable command-line options from --help.")
    result = {
        "executable": str(path),
        "version": ((version.stdout or "") + (version.stderr or "")).strip()[:1000],
        "options": options,
        "count": len(options),
    }
    with _OPTION_CACHE_LOCK:
        _OPTION_CACHE.clear()
        _OPTION_CACHE[cache_key] = result
    return result


def is_hf_repo(value: str) -> bool:
    return bool(HF_REPO.fullmatch(value))


def validate_server(value: object) -> dict:
    """Validate and normalize the persisted, user-editable server definition."""
    if not isinstance(value, dict):
        raise ValueError("Server settings must be an object.")
    if value.get("execution_target", "local") != "local":
        raise ValueError("Remote agent execution is not enabled yet. Choose This Machine.")
    name = value.get("name")
    executable = value.get("executable")
    model_path = value.get("model_path")
    host = value.get("host", "127.0.0.1")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64 or any(ord(c) < 32 for c in name):
        raise ValueError("Enter a server name (1–64 characters).")
    if not isinstance(executable, str) or not executable.strip() or len(executable) > 1024:
        raise ValueError("Choose a llama-server executable.")
    if not isinstance(model_path, str) or not model_path.strip() or len(model_path) > 2048:
        raise ValueError("Enter a model file path or Hugging Face model identifier.")
    if any("\x00" in item for item in (executable, model_path)):
        raise ValueError("Executable and model paths cannot contain null bytes.")
    if not isinstance(host, str) or not host.strip() or len(host) > 253 or any(ord(c) < 32 for c in host):
        raise ValueError("Enter a valid host.")
    for key in ("enabled", "desired_running"):
        if key in value and not isinstance(value[key], bool):
            raise ValueError(f"{key.replace('_', ' ').capitalize()} must be true or false.")
    args = value.get("args", {})
    if not isinstance(args, dict) or len(args) > 100:
        raise ValueError("Advanced arguments must be an object with at most 100 options.")
    clean_args = {}
    for key, item in args.items():
        if not isinstance(key, str) or not ARG_NAME.fullmatch(key):
            raise ValueError(f"Invalid argument name: {key!s}")
        if key in {"host", "model", "hf", "hf-repo"}:
            raise ValueError(f"Use the dedicated field instead of --{key}.")
        if key in {"port", "ctx-size", "parallel", "reasoning-budget", "top-k", "n-gpu-layers", "n-cpu-moe", "sleep-idle-seconds", "image-max-tokens", "image-min-tokens"} and isinstance(item, str) and re.fullmatch(r"-?\d+", item):
            item = int(item)
        if key in {"temp", "top-p", "min-p"} and isinstance(item, str):
            try:
                item = float(item)
            except ValueError:
                pass
        if item is None or isinstance(item, dict):
            raise ValueError(f"Argument --{key} must have a simple value.")
        if key == "metrics" and not isinstance(item, bool):
            raise ValueError("metrics must be a checkbox value.")
        if isinstance(item, list):
            if not item or len(item) > 64:
                raise ValueError(f"Argument --{key} needs 1–64 values.")
            nested = isinstance(item[0], list)
            if nested and (len(item) > 32 or any(not isinstance(group, list)
                                                  or not 1 <= len(group) <= 16
                                                  for group in item)):
                raise ValueError(f"Repeated argument --{key} has an invalid value group.")
            groups = item if nested else [item]
            for group in groups:
                if any(isinstance(value, (list, dict, bool)) or value is None
                       or not isinstance(value, (str, int, float)) for value in group):
                    raise ValueError(f"Argument --{key} values must be text or numbers.")
                if any(isinstance(value, str) and (len(value) > 2048 or "\x00" in value)
                       for value in group):
                    raise ValueError(f"Argument --{key} contains an oversized or invalid value.")
                if any(isinstance(value, float) and not math.isfinite(value) for value in group):
                    raise ValueError(f"Argument --{key} values must be finite.")
            clean_args[key] = item
            continue
        if isinstance(item, str) and (len(item) > 2048 or "\x00" in item):
            raise ValueError(f"Argument --{key} is too long or contains a null byte.")
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            if not math.isfinite(item):
                raise ValueError(f"Argument --{key} must be finite.")
            clean_args[key] = item
        elif isinstance(item, (str, bool)):
            clean_args[key] = item
        else:
            raise ValueError(f"Argument --{key} has an unsupported value.")
    clean_args = {**DEFAULT_ARGS, **clean_args}
    env = value.get("env", {})
    if not isinstance(env, dict) or len(env) > 64:
        raise ValueError("Environment settings must be an object with at most 64 variables.")
    clean_env = {}
    for key, item in env.items():
        if not isinstance(key, str) or not ENV_NAME.fullmatch(key):
            raise ValueError(f"Invalid environment variable name: {key!s}")
        if not isinstance(item, str) or len(item) > 4096 or "\x00" in item:
            raise ValueError(f"Environment variable {key} must be text of at most 4096 characters.")
        clean_env[key] = item
    source = value.get("model_source")
    if source is None:
        source = "huggingface" if is_hf_repo(model_path.strip()) else "local"
    if source not in {"local", "huggingface"}:
        raise ValueError("Choose a local GGUF or a Hugging Face repository.")
    if source == "huggingface" and not is_hf_repo(model_path.strip()):
        raise ValueError("Hugging Face models use org/repo or org/repo:quant.")
    download = value.get("download_model", False)
    if not isinstance(download, bool):
        raise ValueError("Download permission must be a checkbox value.")
    directory = model_directory(value.get("model_directory") or clean_env.get("LLAMA_CACHE"))
    mmproj = value.get("mmproj_path", "")
    if not isinstance(mmproj, str) or len(mmproj) > 2048 or "\x00" in mmproj:
        raise ValueError("Projector path must be local text.")
    if mmproj and (source != "local" or "mmproj" in clean_args):
        raise ValueError("Choose a local model and only one projector option.")
    if "port" not in clean_args or isinstance(clean_args["port"], bool) or not isinstance(clean_args["port"], int) or not 1 <= clean_args["port"] <= 65535:
        raise ValueError("Port must be an integer from 1 to 65535.")
    if (isinstance(clean_args["ctx-size"], bool) or not isinstance(clean_args["ctx-size"], int)
            or not 0 <= clean_args["ctx-size"] <= 2_147_483_647):
        raise ValueError("Context size must be an integer from 0 to 2147483647.")
    if isinstance(clean_args["parallel"], bool) or not isinstance(clean_args["parallel"], int) or not 1 <= clean_args["parallel"] <= 1024:
        raise ValueError("Parallel must be an integer from 1 to 1024.")
    if isinstance(clean_args["reasoning-budget"], bool) or not isinstance(clean_args["reasoning-budget"], int) or clean_args["reasoning-budget"] < -1:
        raise ValueError("Reasoning budget must be -1 (unlimited) or a non-negative integer.")
    if isinstance(clean_args.get("temp", DEFAULT_ARGS["temp"]), bool) or not isinstance(clean_args.get("temp", DEFAULT_ARGS["temp"]), (int, float)) or not 0 <= clean_args.get("temp", DEFAULT_ARGS["temp"]) <= 2:
        raise ValueError("Temperature must be a number between 0 and 2.")
    if isinstance(clean_args.get("top-k", DEFAULT_ARGS["top-k"]), bool) or not isinstance(clean_args.get("top-k", DEFAULT_ARGS["top-k"]), int) or clean_args.get("top-k", DEFAULT_ARGS["top-k"]) < 0:
        raise ValueError("Top-k must be a non-negative integer.")
    if isinstance(clean_args.get("top-p", DEFAULT_ARGS["top-p"]), bool) or not isinstance(clean_args.get("top-p", DEFAULT_ARGS["top-p"]), (int, float)) or not 0 <= clean_args.get("top-p", DEFAULT_ARGS["top-p"]) <= 1:
        raise ValueError("Top-p must be a number between 0 and 1.")
    effort = clean_args["reasoning-effort"]
    if not isinstance(effort, str) or effort.lower() not in {
            "default", "auto", "minimal", "low", "medium", "high", "xhigh", "max"}:
        raise ValueError("Reasoning effort must be a supported llama-server effort level.")
    clean_args["reasoning-effort"] = effort.lower()
    gpu_layers = clean_args.get("n-gpu-layers")
    if gpu_layers is not None and (
            isinstance(gpu_layers, bool)
            or not isinstance(gpu_layers, (str, int))
            or (isinstance(gpu_layers, int) and gpu_layers < 0)
            or (isinstance(gpu_layers, str) and gpu_layers.lower() not in {"auto", "all"}
                and not re.fullmatch(r"\d+", gpu_layers))):
        raise ValueError("GPU layers must be a non-negative integer, auto, or all.")
    for key, minimum in (("n-cpu-moe", 0), ("sleep-idle-seconds", -1)):
        if key in clean_args and (isinstance(clean_args[key], bool) or not isinstance(clean_args[key], int) or clean_args[key] < minimum):
            raise ValueError(f"{key} must be an integer of at least {minimum}.")
    if "min-p" in clean_args and (isinstance(clean_args["min-p"], bool) or not isinstance(clean_args["min-p"], (int, float)) or not 0 <= clean_args["min-p"] <= 1):
        raise ValueError("Min-p must be a number between 0 and 1.")
    for key in ("cors-origins", "override-tensor"):
        if key in clean_args and not isinstance(clean_args[key], str):
            raise ValueError(f"{key} must be text.")
    if "no-mmproj-offload" in clean_args and not isinstance(clean_args["no-mmproj-offload"], bool):
        raise ValueError("no-mmproj-offload must be a checkbox value.")
    return {
        "id": value.get("id"),
        "execution_target": "local",
        "name": name.strip(),
        "executable": executable.strip(),
        "model_path": model_path.strip(),
        "model_source": source,
        "model_directory": str(directory),
        "download_model": download if source == "huggingface" else False,
        "mmproj_path": mmproj.strip(),
        "host": host.strip(),
        "args": clean_args,
        "env": clean_env,
        "enabled": value.get("enabled", True) is True,
        "desired_running": value.get("desired_running", True) is True,
    }


def build_command(server: dict) -> list[str]:
    """Build argv without a shell; model identifiers use llama.cpp's -hf option."""
    if server.get("execution_target", "local") != "local":
        raise ValueError("Refusing to execute a non-local target on this machine.")
    executable = str(Path(server["executable"]).expanduser())
    raw_model = str(server["model_path"]).strip()
    model = str(Path(raw_model).expanduser())
    args = server["args"]
    command = [executable]
    source = server["model_source"]
    if source == "local" and Path(model).is_file():
        command.extend(["--model", model])
        if server.get("mmproj_path"):
            projector = Path(server["mmproj_path"]).expanduser()
            if not projector.is_file():
                raise ValueError(f"Projector file was not found: {projector}")
            command.extend(["--mmproj", str(projector)])
    elif source == "huggingface":
        if not server["download_model"]:
            raise ValueError("Hugging Face downloads are off. Edit this server to choose a model folder and allow downloading, or select a local GGUF.")
        command.extend(["-hf", raw_model])
    else:
        raise ValueError(f"Model file was not found: {model}")
    command.extend(["--host", server["host"]])
    for key, value in args.items():
        option = SHORT_OPTIONS.get(key, f"--{key}")
        if isinstance(value, bool):
            if value:
                command.append(option)
        elif isinstance(value, list):
            if value and isinstance(value[0], list):
                for group in value:
                    command.extend([option, *(str(item) for item in group)])
            else:
                command.extend([option, *(str(item) for item in value)])
        elif value != "":
            command.extend([option, str(value)])
    return command


def effective_launch_args(server: dict, manager: dict | None = None) -> dict:
    """Resolve native idle defaults without overwriting an explicit server value."""
    launch_args = dict(server.get("args", {}))
    manager = manager or {}
    if manager.get("mode", "native") == "native":
        idle = manager.get("idle_seconds", 60)
        if isinstance(idle, int) and not isinstance(idle, bool) and idle >= 5:
            if manager.get("_force_idle_seconds") is True:
                launch_args["sleep-idle-seconds"] = idle
            else:
                launch_args.setdefault("sleep-idle-seconds", idle)
    return launch_args


def parse_metrics(text: str) -> dict:
    """Read only llama.cpp's documented request-activity gauges."""
    names = {
        "llamacpp:requests_processing": "requests_processing",
        "llamacpp:requests_deferred": "requests_deferred",
    }
    result = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name, separator, raw = line.partition(" ")
        key = names.get(name.split("{", 1)[0])
        if not key or not separator:
            continue
        try:
            value = float(raw.strip())
        except ValueError:
            continue
        if math.isfinite(value) and value >= 0:
            if key in {"requests_processing", "requests_deferred"} and key in result:
                result[key] += value
            else:
                result[key] = value
    return result


def parse_llama_activity_log(line: str) -> tuple[str, int] | None:
    """Read slot start/release events without polling an endpoint that may reset idle."""
    value = str(line)
    started = re.search(
        r"\blaunch_slot_:\s*id\s+\d+\s*\|\s*task\s+(\d+)\s*\|\s*processing task\b",
        value, re.I)
    if started:
        return "start", int(started.group(1))
    released = re.search(
        r"\brelease:\s*id\s+\d+\s*\|\s*task\s+(\d+)\s*\|\s*stop processing\b",
        value, re.I)
    if released:
        return "release", int(released.group(1))
    return None


def parse_active_slots(text: str) -> int | None:
    """Return the number of processing slots, or None when /slots is unsupported."""
    try:
        slots = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(slots, list) or any(
            not isinstance(slot, dict) or not isinstance(slot.get("is_processing"), bool)
            for slot in slots):
        return None
    return sum(slot["is_processing"] for slot in slots)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def find_llama_server_executable(servers: list[dict] | None = None) -> str:
    """Check saved definitions, PATH and a small fixed set of local folders; never scan recursively."""
    for server in servers or []:
        candidate = server.get("executable", "")
        if isinstance(candidate, str) and Path(candidate).expanduser().is_file():
            return candidate
    installed = shutil.which("llama-server.exe" if os.name == "nt" else "llama-server")
    if installed:
        return installed
    filename = "llama-server.exe" if os.name == "nt" else "llama-server"
    home = Path.home()
    for root in (Path.cwd(), Path.cwd().parent, home / "llama.cpp", home / "llama-laptop",
                 home / "Downloads" / "llama.cpp", home / "Documents" / "llama.cpp"):
        for folder in (root, root / "bin", root / "build" / "bin", root / "build" / "bin" / "Release"):
            candidate = folder / filename
            if candidate.is_file():
                return str(candidate)
    return ""


class LlamaServerController:
    """Own process handles and bounded console output for configured servers."""

    def __init__(self, logger=None):
        self.logger = logger
        self._lock = threading.RLock()
        self._reconcile_lock = threading.Lock()
        self._runtime: dict[str, dict] = {}

    def _entry(self, server: dict) -> dict:
        with self._lock:
            return self._runtime.setdefault(server["id"], {
                "status": "stopped", "process": None, "logs": CompressedLogBuffer(),
                "error": "", "retry_at": 0.0, "launched_at": 0.0,
                "last_requested": 0.0, "active_since": 0.0,
                "standby_restart_pending": False, "standby_restart_until": 0.0,
                "standby_restart_failed": False, "standby_error": "",
                "active_tasks": set(), "log_activity_seen": False,
                "metrics": {"enabled": False, "available": False,
                                                     "values": {}, "sampled_at": None,
                                                     "sleeping": None, "slots_available": False,
                                                     "active_requests": None,
                                                     "activity_source": None,
                                                     "activity_confirmed": False},
            })

    def _log(self, runtime: dict, line: str) -> None:
        line = line.rstrip()
        if not line:
            return
        runtime["logs"].append(line[:2000])
        activity = parse_llama_activity_log(line)
        if activity:
            event, task_id = activity
            runtime["log_activity_seen"] = True
            if event == "start":
                runtime["active_tasks"].add(task_id)
                if runtime.get("standby_restart_pending"):
                    runtime["standby_restart_until"] = 0.0
            else:
                runtime["active_tasks"].discard(task_id)
            active = len(runtime["active_tasks"])
            if active == 0 and runtime.get("standby_restart_pending"):
                runtime["standby_restart_until"] = (
                    time.monotonic() + NATIVE_STANDBY_RESTART_COOLDOWN)
            metrics = runtime["metrics"]
            metrics.update(active_requests=active, activity_source="logs",
                           activity_confirmed=True,
                           sampled_at=int(time.time() * 1000))
            runtime["active_since"] = time.monotonic() if active else 0.0
        if any(hint in line.lower() for hint in ERROR_HINTS):
            runtime["error"] = line[:2000]
            if runtime["process"] and runtime["process"].poll() is None:
                runtime["status"] = "failed"
                try:
                    runtime["process"].terminate()
                except OSError:
                    pass
            if self.logger:
                self.logger.warning("llama-server reported an error: %s", line[:1000])
        elif any(hint in line.lower() for hint in READY_HINTS) and runtime["status"] == "starting":
            runtime["status"] = "running"

    def _read_output(self, server_id: str, process: subprocess.Popen) -> None:
        try:
            for line in iter(process.stdout.readline, ""):
                with self._lock:
                    runtime = self._runtime.get(server_id)
                    if runtime is None or runtime["process"] is not process:
                        continue
                    self._log(runtime, line)
        except (OSError, ValueError):
            pass

    def _watch_exit(self, server_id: str, process: subprocess.Popen) -> None:
        code = process.wait()
        with self._lock:
            runtime = self._runtime.get(server_id)
            if runtime is None or runtime["process"] is not process:
                return
            if runtime["status"] != "stopping":
                if code:
                    runtime["error"] = runtime["error"] or f"llama-server exited with code {code}."
                    runtime["status"] = "failed"
                    if self.logger:
                        self.logger.warning("llama-server %s exited with code %s", server_id, code)
                else:
                    runtime["status"] = "stopped"
            runtime["active_tasks"].clear()
            runtime["active_since"] = 0.0
            runtime["retry_at"] = time.monotonic() + RESTART_BACKOFF
            runtime["process"] = None

    def start(self, server: dict, manager: dict | None = None) -> dict:
        server = validate_server(server)
        manager = manager or {}
        server_id = server.get("id")
        if not isinstance(server_id, str) or not server_id:
            raise ValueError("Server id is required.")
        runtime = self._entry(server)
        launch_args = effective_launch_args(server, manager)
        launch_server = {**server, "args": launch_args}
        with self._lock:
            process = runtime["process"]
            if process is not None and process.poll() is None:
                return self.snapshot(server)
            runtime["error"] = ""
            runtime["status"] = "starting"
            runtime["active_since"] = 0.0
            runtime["active_tasks"].clear()
            runtime["log_activity_seen"] = False
            runtime["standby_restart_pending"] = manager.get("_force_idle_seconds") is True
            runtime["standby_restart_failed"] = False
            runtime["standby_error"] = ""
            runtime["standby_restart_until"] = (
                time.monotonic() + NATIVE_STANDBY_RESTART_COOLDOWN
                if runtime["standby_restart_pending"] else 0.0
            )
            runtime["metrics"] = {"enabled": server["args"].get("metrics") is True,
                                  "available": False, "values": {},
                                  "sampled_at": None, "sleeping": None,
                                  "slots_available": False, "active_requests": None,
                                  "activity_source": None, "activity_confirmed": False}
        try:
            command = build_command(launch_server)
            env = {**os.environ, **server.get("env", {})}
            if server["model_source"] == "huggingface":
                destination = model_directory(server["model_directory"])
                destination.mkdir(parents=True, exist_ok=True)
                if not destination.is_dir():
                    raise ValueError(f"Model download folder is not a directory: {destination}")
                env["LLAMA_CACHE"] = str(destination)
            kwargs = {
                "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT, "text": True, "encoding": "utf-8",
                "errors": "replace", "bufsize": 1, "close_fds": True,
                "env": env,
            }
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            process = subprocess.Popen(command, **kwargs)
            with self._lock:
                runtime["process"] = process
                runtime["launched_at"] = time.monotonic()
                runtime["status"] = "starting"
                runtime["error"] = ""
            threading.Thread(target=self._read_output, args=(server_id, process),
                             daemon=True, name=f"llama-output-{server_id[:8]}").start()
            threading.Thread(target=self._watch_exit, args=(server_id, process),
                             daemon=True, name=f"llama-watch-{server_id[:8]}").start()
        except (OSError, ValueError) as exc:
            with self._lock:
                runtime["status"] = "failed"
                runtime["error"] = str(exc)[:2000]
                runtime["logs"].append(f"Launch failed: {runtime['error']}")
                runtime["retry_at"] = time.monotonic() + RESTART_BACKOFF
            if self.logger:
                self.logger.exception("Could not start llama-server %s", server_id)
        return self.snapshot(server)

    def stop(self, server: dict) -> dict:
        runtime = self._entry(server)
        with self._lock:
            process = runtime["process"]
            if process is None or process.poll() is not None:
                runtime["status"] = "stopped"
                runtime["process"] = None
                return self.snapshot(server)
            runtime["status"] = "stopping"
        try:
            process.terminate()
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
        except OSError as exc:
            with self._lock:
                runtime["error"] = str(exc)[:2000]
                runtime["status"] = "failed"
        if process.poll() is not None:
            with self._lock:
                if runtime["process"] is process:
                    runtime["process"] = None
                    runtime["status"] = "stopped"
        return self.snapshot(server)

    def restart(self, server: dict, manager: dict | None = None) -> dict:
        self.stop(server)
        return self.start(server, manager)

    def request_start(self, server_id: str, servers: list[dict],
                      manager: dict | None = None) -> None:
        """Prioritize a dashboard request and reconcile it against the ready-model limit."""
        server = next((item for item in servers if item.get("id") == server_id), None)
        if server is not None:
            runtime = self._entry(server)
            with self._lock:
                runtime["last_requested"] = time.monotonic()
        self.reconcile(servers, manager, preferred_id=server_id)

    def reconcile(self, servers: list[dict], manager: dict | None = None,
                  preferred_id: str | None = None) -> None:
        """Serialize capacity decisions so concurrent API/watchdog calls cannot oversubscribe."""
        with self._reconcile_lock:
            self._reconcile(servers, manager, preferred_id)

    def _reconcile(self, servers: list[dict], manager: dict | None = None,
                   preferred_id: str | None = None) -> None:
        manager = manager or {}
        maximum = manager.get("max_active", 1)
        if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 32:
            maximum = 1
        active, eligible = set(), []
        for server in servers:
            server_id = server.get("id")
            if not isinstance(server_id, str):
                continue
            active.add(server_id)
            runtime = self._entry(server)
            if server.get("enabled") and server.get("desired_running"):
                eligible.append(server)
            else:
                with self._lock:
                    process = runtime["process"]
                if process is not None and process.poll() is None:
                    self.stop(server)
                with self._lock:
                    if not server.get("enabled"):
                        runtime["status"] = "disabled"
                    elif runtime["status"] == "running":
                        runtime["status"] = "stopped"

        def is_running(server):
            with self._lock:
                process = self._runtime[server["id"]]["process"]
                return process is not None and process.poll() is None

        order = {server["id"]: index for index, server in enumerate(eligible)}

        # Keep every desired process available, but if more than the target are
        # awake, restart the lowest-priority one with a short native sleep
        # timeout. Never restart a model with an observed in-flight request;
        # if no excess model is confirmed idle, defer until a later poll.
        # Direct endpoints mean observation is reactive and requests may
        # overlap before this reconciliation runs.
        if manager.get("mode", "native") == "native":
            now = time.monotonic()
            for server in eligible:
                if is_running(server):
                    with self._lock:
                        runtime = self._runtime[server["id"]]
                        if runtime["status"] in {"suspended", "stopped"}:
                            runtime["status"] = "running"
                            runtime["error"] = ""
                    continue
                with self._lock:
                    retry_at = self._runtime[server["id"]]["retry_at"]
                if now >= retry_at:
                    self.start(server, manager)
            awake = [
                server for server in eligible
                if is_running(server) and not self._is_sleeping(server["id"])
            ]

            def activity(server):
                with self._lock:
                    runtime = self._runtime[server["id"]]
                    metrics = runtime["metrics"]
                    requests = metrics.get("active_requests")
                    confirmed = (metrics.get("activity_confirmed") is True
                                 or metrics.get("slots_available") is True)
                    if requests is None:
                        values = metrics.get("values", {})
                        if "requests_processing" in values:
                            requests = values["requests_processing"]
                            confirmed = True
                    return requests, confirmed, runtime.get("active_since", 0.0), \
                        runtime["last_requested"], runtime.get("standby_restart_pending", False), \
                        runtime.get("standby_restart_until", 0.0), \
                        runtime.get("standby_restart_failed", False)

            def native_priority(server):
                requests, confirmed, active_since, requested, _, _, _ = activity(server)
                return (
                    confirmed and isinstance(requests, (int, float)) and requests > 0,
                    active_since if active_since else requested,
                    requested,
                    -order[server["id"]],
                )

            awake.sort(key=native_priority, reverse=True)
            excess = max(0, len(awake) - maximum)
            victims = []
            for server in reversed(awake[maximum:]):
                if len(victims) >= excess:
                    break
                requests, confirmed, _, _, pending, restart_until, restart_failed = activity(server)
                if pending or restart_failed or now < restart_until:
                    continue
                if not confirmed or not isinstance(requests, (int, float)):
                    continue
                if requests == 0:
                    victims.append(server)
            for server in victims:
                self.stop(server)
                standby_manager = {
                    **manager,
                    "idle_seconds": NATIVE_STANDBY_SLEEP_SECONDS,
                    "_force_idle_seconds": True,
                }
                self.start(server, standby_manager)
            with self._lock:
                stale = [sid for sid in self._runtime if sid not in active]
            for server_id in stale:
                self.forget(server_id)
            return

        def is_awake(server):
            with self._lock:
                sleeping = self._runtime[server["id"]]["metrics"].get("sleeping") is True
            return is_running(server) and not sleeping

        # A sleeping native-mode process is still available to wake on demand,
        # but it has released model memory and does not consume a ready slot.
        running = [server for server in eligible if is_awake(server)]
        with self._lock:
            pending_requests = [
                server for server in eligible
                if not is_running(server) and self._runtime[server["id"]]["last_requested"] > 0
            ]
            if preferred_id is None and pending_requests:
                preferred_id = max(
                    pending_requests,
                    key=lambda item: self._runtime[item["id"]]["last_requested"],
                )["id"]

        def priority(server):
            with self._lock:
                requested = self._runtime[server["id"]]["last_requested"]
            return (server["id"] == preferred_id, requested, -order[server["id"]])

        running.sort(key=priority, reverse=True)
        safe_slots = True
        needs_requested_slot = (preferred_id is not None
                                and not any(item["id"] == preferred_id for item in running)
                                and len(running) >= maximum)
        excess = max(0, len(running) - maximum) + int(needs_requested_slot)
        if excess:
            victims = [item for item in reversed(running) if item["id"] != preferred_id][:excess]
            for server in victims:
                with self._lock:
                    runtime = self._runtime[server["id"]]
                    metrics = runtime["metrics"]
                    if metrics.get("sleeping") is True:
                        idle = True
                    elif metrics.get("activity_confirmed"):
                        idle = metrics.get("active_requests") == 0
                    elif metrics.get("slots_available"):
                        idle = metrics.get("active_requests") == 0
                    else:
                        idle = metrics.get("values", {}).get("requests_processing") == 0
                if not idle:
                    safe_slots = False
                    break
                self.stop(server)
                with self._lock:
                    runtime["status"] = "suspended"
                    runtime["error"] = "Paused to keep the configured ready-model limit."
            running = [server for server in running if is_running(server)]
            if len(running) >= maximum and needs_requested_slot:
                safe_slots = False
        if len(running) > maximum:
            safe_slots = False
        candidates = sorted(eligible, key=priority, reverse=True)
        for server in candidates:
            if is_running(server):
                continue
            with self._lock:
                runtime = self._runtime[server["id"]]
                retry_at = runtime["retry_at"]
            if len(running) >= maximum or not safe_slots:
                with self._lock:
                    runtime["status"] = "suspended"
                    runtime["error"] = (
                        "Waiting for a model slot. The supervisor could not verify that another "
                        "server is idle; enable speed stats, use a build with /slots support, or "
                        "stop it manually."
                    )
                continue
            if time.monotonic() < retry_at:
                continue
            self.start(server, manager)
            if is_running(server):
                running.append(server)
            else:
                with self._lock:
                    self._runtime[server["id"]]["status"] = "failed"
        with self._lock:
            stale = [sid for sid in self._runtime if sid not in active]
        for server_id in stale:
            self.forget(server_id)

    def snapshot(self, server: dict, log_limit: int = DEFAULT_LOG_VIEW_LINES) -> dict:
        if isinstance(log_limit, bool) or not isinstance(log_limit, int):
            log_limit = DEFAULT_LOG_VIEW_LINES
        log_limit = max(0, min(log_limit, MAX_LOG_LINES))
        with self._lock:
            runtime = self._runtime.get(server["id"])
            if runtime is None:
                status = "disabled" if not server.get("enabled") else "stopped"
                pid, logs, error = None, [], ""
                standby_pending = False
                standby_error = ""
                metrics = {"enabled": server.get("args", {}).get("metrics") is True,
                           "available": False, "values": {}, "sampled_at": None,
                           "sleeping": None, "slots_available": False,
                           "active_requests": None, "activity_source": None,
                           "activity_confirmed": False}
            else:
                process = runtime["process"]
                alive = process is not None and process.poll() is None
                status = runtime["status"]
                if not server.get("enabled"):
                    status = "disabled"
                elif alive and status in {"stopped", "failed"} and not runtime["error"]:
                    status = "running"
                pid = process.pid if alive else None
                buffer = runtime["logs"]
                logs = (buffer.tail(log_limit) if isinstance(buffer, CompressedLogBuffer)
                        else list(buffer)[-max(0, min(log_limit, MAX_LOG_LINES)):])
                error = runtime["error"]
                metrics = dict(runtime.get("metrics", {}))
                standby_pending = runtime.get("standby_restart_pending", False)
                standby_error = runtime.get("standby_error", "")
                if not alive:
                    metrics.update(available=False, values={}, sampled_at=None, sleeping=None,
                                   slots_available=False, active_requests=None,
                                   activity_source=None, activity_confirmed=False)
                    standby_pending = False
                    standby_error = ""
            result = {**server, "status": status, "pid": pid, "logs": logs, "error": error,
                      "standby_pending": standby_pending, "standby_error": standby_error,
                      "metrics": metrics, "health_verified": False}
        # A start/reconcile acknowledgement is not readiness. Probe only the
        # locally approved listener, without ambient proxies or redirects.
        if pid is not None and status in {"starting", "running"}:
            args = server.get("args", {})
            port = args.get("port", 8080)
            host = server.get("host", "127.0.0.1")
            if type(port) is int and 1 <= port <= 65535:
                if host in ("0.0.0.0", "::"):
                    host = "127.0.0.1" if host == "0.0.0.0" else "::1"
                address = f"[{host}]" if ":" in host else host
                try:
                    opener = build_opener(ProxyHandler({}), _NoRedirect())
                    with opener.open(f"http://{address}:{port}/health", timeout=METRICS_TIMEOUT) as response:
                        result["health_verified"] = response.status == 200
                except (OSError, URLError, HTTPError, ValueError, TypeError):
                    pass
            if result["health_verified"]:
                result["status"] = "running"
        return result

    def _is_sleeping(self, server_id: str) -> bool:
        with self._lock:
            runtime = self._runtime.get(server_id)
            return bool(runtime and runtime["metrics"].get("sleeping") is True)

    def should_poll_slots(self, server: dict, servers: list[dict],
                          manager: dict | None = None) -> bool:
        """Poll /slots only when needed; llama.cpp treats it as model activity."""
        manager = manager or {}
        if manager.get("mode", "native") != "native":
            return True
        maximum = manager.get("max_active", 1)
        if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 32:
            maximum = 1
        with self._lock:
            runtime = self._runtime.get(server.get("id"))
            if runtime is None or runtime.get("standby_restart_pending"):
                return False
            awake = 0
            for item in servers:
                if not item.get("enabled") or not item.get("desired_running"):
                    continue
                state = self._runtime.get(item.get("id"))
                process = state.get("process") if state else None
                if (process is not None and process.poll() is None
                        and state["metrics"].get("sleeping") is not True):
                    awake += 1
            return awake > maximum

    def poll_metrics(self, server: dict, *, poll_slots: bool = True) -> None:
        """Poll local sleep/slot state and optional metrics; never follow redirects or proxies."""
        server_id = server.get("id")
        if not isinstance(server_id, str):
            return
        runtime = self._entry(server)
        args = server.get("args") if isinstance(server.get("args"), dict) else {}
        enabled = args.get("metrics") is True
        with self._lock:
            process = runtime["process"]
            if process is None or process.poll() is not None:
                runtime["metrics"] = {"enabled": enabled, "available": False,
                                      "values": {}, "sampled_at": None, "sleeping": None,
                                      "slots_available": False, "active_requests": None,
                                      "activity_source": None, "activity_confirmed": False}
                return
            port = args.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            return
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        sleeping, values, available = None, {}, False
        slots_available, active_requests = False, None
        try:
            with opener.open(f"http://127.0.0.1:{port}/props", timeout=METRICS_TIMEOUT) as response:
                import json
                props = json.loads(response.read(64_000).decode("utf-8"))
                if isinstance(props, dict) and isinstance(props.get("is_sleeping"), bool):
                    sleeping = props["is_sleeping"]
        except (OSError, URLError, HTTPError, ValueError, TypeError):
            pass
        if sleeping is True:
            # /props is sleep-safe; /slots could wake a sleeping model.
            slots_available, active_requests = True, 0
        elif sleeping is False and poll_slots:
            try:
                with opener.open(f"http://127.0.0.1:{port}/slots", timeout=METRICS_TIMEOUT) as response:
                    active_requests = parse_active_slots(
                        response.read(256_000).decode("utf-8", "replace"))
                slots_available = active_requests is not None
            except (OSError, URLError, HTTPError, ValueError, TypeError):
                pass
        if enabled:
            try:
                with opener.open(f"http://127.0.0.1:{port}/metrics", timeout=METRICS_TIMEOUT) as response:
                    values = parse_metrics(response.read(256_000).decode("utf-8", "replace"))
                available = bool(values)
            except (OSError, URLError, HTTPError, ValueError, TypeError):
                pass
        with self._lock:
            if runtime["process"] is process:
                log_activity_seen = runtime.get("log_activity_seen", False)
                log_active_requests = len(runtime.get("active_tasks", ()))
                if slots_available:
                    activity_source = "slots"
                elif log_activity_seen:
                    active_requests = log_active_requests
                    activity_source = "logs"
                elif "requests_processing" in values:
                    active_requests = values["requests_processing"]
                    activity_source = "metrics"
                else:
                    activity_source = None
                available = available or bool(values)
                runtime["metrics"] = {"enabled": enabled, "available": available,
                                      "values": values, "sampled_at": int(time.time() * 1000),
                                      "sleeping": sleeping, "slots_available": slots_available,
                                      "active_requests": active_requests,
                                      "activity_source": activity_source,
                                      "activity_confirmed": activity_source is not None}
                if active_requests is not None:
                    if active_requests > 0:
                        if runtime.get("active_since", 0.0) <= 0:
                            runtime["active_since"] = time.monotonic()
                    else:
                        runtime["active_since"] = 0.0
                if sleeping is True:
                    runtime["standby_restart_pending"] = False
                    runtime["standby_restart_until"] = 0.0
                    runtime["standby_restart_failed"] = False
                    runtime["standby_error"] = ""
                elif active_requests is not None and active_requests > 0:
                    runtime["standby_restart_until"] = 0.0
                elif (runtime.get("standby_restart_pending")
                      and runtime.get("standby_restart_until", 0.0) > 0
                      and time.monotonic() >= runtime["standby_restart_until"]):
                    runtime["standby_restart_pending"] = False
                    runtime["standby_restart_until"] = 0.0
                    runtime["standby_restart_failed"] = True
                    runtime["standby_error"] = (
                        "Sleep was not confirmed by llama-server /props after the idle transition. "
                        "The process remains available; check this build's sleep support.")

    def forget(self, server_id: str) -> None:
        with self._lock:
            runtime = self._runtime.pop(server_id, None)
        if runtime and runtime["process"] is not None and runtime["process"].poll() is None:
            try:
                runtime["process"].terminate()
            except OSError:
                pass
