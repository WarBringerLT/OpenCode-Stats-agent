"""Build a source-only agent release without identity, policy or runtime state."""
import argparse
from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "README.md", "docs/protocol.md", "Dockerfile", ".dockerignore", "compose.yaml",
    "agent/__init__.py", "agent/protocol.py", "agent/client.py",
    "agent/policy.py", "agent/runtime.py", "agent/llama_install.py",
    "agent/requirements.txt", "agent/AGENT.md",
    "agent/llama_server_controller.py", "agent/llama_server_supervisor.py",
    "agent/model_library.py", "agent/scripts/llama_supervisor.py",
    "agent/scripts/container_start.py",
)


def build(version, root=ROOT):
    version = version.removeprefix("v")
    if not re.fullmatch(r"\d+\.[0-9]\.[0-9]", version):
        raise ValueError("Invalid agent release version.")
    selected = []
    for name in FILES:
        path = root / name
        if not path.is_file() or any(parent.is_symlink() for parent in (path, *path.parents)):
            raise ValueError(f"Missing or unsafe agent source: {name}")
        selected.append((name, path))
    destination = root / "dist" / f"OpenCode-Stats-Agent_{version}.zip"
    destination.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, path in selected:
            archive.writestr(name, path.read_bytes())
        archive.writestr("VERSION", version + "\n")
        archive.writestr("agent/VERSION", version + "\n")
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    args = parser.parse_args()
    print(build(args.version))
