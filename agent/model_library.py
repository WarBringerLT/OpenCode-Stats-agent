"""Bounded, read-only discovery of local GGUF models and server-side folders."""
from __future__ import annotations

import os
from pathlib import Path
import re

MAX_ENTRIES = 4000
MAX_MODELS = 256
MAX_DEPTH = 7
MAX_FOLDERS = 200
SPLIT = re.compile(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", re.I)


def default_model_directory() -> Path:
    """Prefer an existing nearby library; otherwise use this installation's AI_MODELS."""
    root = Path(__file__).resolve().parent
    for candidate in (root / "AI_MODELS", *(parent / "AI_MODELS" for parent in list(root.parents)[:3])):
        if candidate.is_dir():
            return candidate
    return root / "AI_MODELS"


def model_directory(value: object) -> Path:
    if value is None or value == "":
        return default_model_directory()
    if not isinstance(value, str) or len(value) > 2048 or "\x00" in value or not value.strip():
        raise ValueError("Enter an absolute local model folder path.")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute() or (os.name == "nt" and str(path).startswith("\\\\")):
        raise ValueError("Choose an absolute local model folder (not a network share).")
    return path


def list_folders(value: object) -> dict:
    path = model_directory(value)
    if value is None and not path.exists():
        path = path.parent
    if not path.is_dir():
        raise ValueError("Folder not found. Enter an existing folder to browse.")
    folders = []
    truncated = False
    try:
        with os.scandir(path) as entries:
            for item in entries:
                if item.name.lower() in {".locks", ".cache"}:
                    continue
                if item.is_dir(follow_symlinks=False):
                    if len(folders) >= MAX_FOLDERS:
                        truncated = True
                        break
                    folders.append({"name": item.name, "path": item.path})
    except OSError as exc:
        raise ValueError(f"Cannot browse that folder: {exc.strerror or exc}") from exc
    parent = path.parent
    return {"path": str(path), "parent": str(parent) if parent != path else "",
            "folders": sorted(folders, key=lambda entry: entry["name"].casefold()),
            "truncated": truncated}


def _projector(name: str) -> bool:
    lower = name.lower()
    return lower.startswith("mmproj") or ".mmproj-" in lower


def _model_label(root: Path, path: Path, part_count: int = 0) -> str:
    parts = path.relative_to(root).parts
    name = SPLIT.match(path.name).group(1) if part_count else path.name
    if parts and parts[0].startswith("models--"):
        repo = parts[0][len("models--"):].split("--", 1)
        label = "/".join(repo) if len(repo) == 2 else parts[0]
        if len(parts) >= 5 and parts[1] == "snapshots":
            label += f" · {parts[-2]}"
        return f"{label} · {name} ({part_count} parts)" if part_count else f"{label} · {name}"
    location = path.relative_to(root).parent
    return f"{root.name if location == Path('.') else location} · {name} ({part_count} parts)" if part_count else str(path.relative_to(root))


def list_models(value: object) -> dict:
    root = model_directory(value)
    if not root.exists():
        return {"directory": str(root), "models": [], "missing": True,
                "truncated": False, "incomplete": 0}
    if not root.is_dir():
        raise ValueError("Model folder is not a directory.")
    files: list[Path] = []
    seen = 0
    truncated = False
    stack = [(root, 0)]
    resolved_root = root.resolve()
    while stack and not truncated:
        folder, depth = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    seen += 1
                    if seen > MAX_ENTRIES:
                        truncated = True
                        break
                    if entry.is_dir(follow_symlinks=False):
                        if depth < MAX_DEPTH and entry.name.lower() not in {".locks", ".cache", "blobs", "refs"}:
                            stack.append((Path(entry.path), depth + 1))
                    elif entry.name.lower().endswith(".gguf") and entry.is_file():
                        path = Path(entry.path)
                        # Snapshot symlinks are fine only when their blob is inside this library.
                        if path.resolve().is_relative_to(resolved_root) and entry.stat().st_size > 0:
                            files.append(path)
                            if len(files) >= MAX_MODELS * 4:
                                truncated = True
                                break
        except OSError as exc:
            raise ValueError(f"Cannot scan that model folder: {exc.strerror or exc}") from exc
    siblings = {(path.parent, path.name.lower()) for path in files}
    projectors = [path for path in files if _projector(path.name)]
    models = []
    incomplete = 0
    for path in sorted(files, key=lambda item: str(item).casefold()):
        if _projector(path.name):
            continue
        split = SPLIT.match(path.name)
        if split:
            index, count = int(split.group(2)), int(split.group(3))
            if index != 1:
                continue
            if count < 2 or count > MAX_MODELS or any(
                (path.parent, f"{split.group(1)}-{part:05d}-of-{count:05d}.gguf".lower()) not in siblings
                for part in range(1, count + 1)
            ):
                incomplete += 1
                continue
        nearby = [item for item in projectors if item.parent in {path.parent, path.parent.parent}]
        models.append({
            "label": _model_label(root, path, count if split else 0),
            "path": str(path),
            "projectors": [{"label": item.name, "path": str(item)} for item in nearby],
        })
        if len(models) >= MAX_MODELS:
            truncated = True
            break
    return {"directory": str(root), "models": models, "missing": False,
            "truncated": truncated, "incomplete": incomplete}
