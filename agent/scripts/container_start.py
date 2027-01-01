"""Non-interactive container bootstrap; never changes an existing local policy."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from agent.client import main as client_main, validate_server_url
from agent.policy import LocalPolicy, local_path


def start():
    root = Path(os.environ.get("AGENT_STATE_DIR", "/var/lib/opencode-stats-agent"))
    server = validate_server_url(os.environ.get("AGENT_SERVER", ""))
    executable = os.environ.get("AGENT_EXECUTABLE", "/opt/llama/llama-server")
    model_root = os.environ.get("AGENT_MODEL_ROOT", "/AI_Models")
    cache_root = os.environ.get("AGENT_CACHE_ROOT", "")
    bind_host = os.environ.get("AGENT_BIND_HOST", "127.0.0.1")
    install_llama = os.environ.get("AGENT_INSTALL_LLAMA", "0")
    policy_file = root / "policy.json"
    connection_file = root / "connection.json"
    if root.is_symlink():
        raise ValueError("State directory must not be a symlink.")
    token = os.environ.get("AGENT_ENROLLMENT_TOKEN", "")
    if not connection_file.exists() and not token:
        raise ValueError("First container launch requires AGENT_ENROLLMENT_TOKEN from the dashboard.")
    if install_llama not in ("0", "1"):
        raise ValueError("AGENT_INSTALL_LLAMA must be 0 or 1.")
    if install_llama == "1":
        from agent.llama_install import ensure_llama_server
        local_path(model_root)
        if cache_root:
            local_path(cache_root)
        folder = Path(os.environ.get("AGENT_LLAMA_DIR", "/opt/llama"))
        if Path(executable) != folder / "active" / "llama-server":
            raise ValueError("Automatic installation requires AGENT_EXECUTABLE inside the mounted llama-server folder.")
        ensure_llama_server(folder)

    if policy_file.exists() or policy_file.is_symlink():
        policy = LocalPolicy.load(policy_file)
        roots = [model_root, *([cache_root] if cache_root else [])]
        # Fail closed if the stack changes approved paths or drops the model mount.
        if ([local_path(executable, file=True)] != policy.executables
                or [local_path(path) for path in roots] != policy.roots):
            raise ValueError("Existing policy does not match the container mounts. Stop the agent and review its local policy.")
        if ([local_path(cache_root)] if cache_root else []) != policy.download_roots:
            raise ValueError("Download permission changed. Stop the agent and review its local policy.")
        if policy.binds != [bind_host]:
            raise ValueError("Bind permission changed. Stop the agent and review its local policy.")
    else:
        configure = ["--state-dir", str(root), "configure",
                     "--executable", executable, "--model-root", model_root,
                     "--bind-host", bind_host]
        if cache_root:
            configure += ["--model-root", cache_root, "--download-root", cache_root]
        if client_main(configure) != 0:
            return 1

    if connection_file.exists() or connection_file.is_symlink():
        if connection_file.is_symlink():
            raise ValueError("Agent connection settings must not be a symlink.")
        settings = json.loads(connection_file.read_text(encoding="utf-8"))
        if settings.get("server") != server:
            raise ValueError("Saved connection belongs to a different server; identity was not changed.")
        return client_main(["--state-dir", str(root), "run"])

    return client_main(["--state-dir", str(root), "setup", "--server", server,
                        "--enrollment-token", token,
                        "--name", os.environ.get("AGENT_NAME", "Ubuntu Agent")])


if __name__ == "__main__":
    try:
        raise SystemExit(start())
    except (ValueError, OSError, KeyError) as exc:
        print(f"Agent container stopped: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
