"""Install one verified official Ubuntu CPU release into an owner-mounted volume.

Only container-local opt-in calls this module. Dashboard operations cannot
request a download or change the executable path.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import tarfile
import tempfile
from urllib.parse import urlparse
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

RELEASES_URL = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=10"
MAX_METADATA = 8_000_000
MAX_ARCHIVE = 500_000_000
MAX_UNPACKED = 1_000_000_000
MAX_FILES = 256
ALLOWED_HOSTS = {"api.github.com", "github.com", "release-assets.githubusercontent.com"}
SHA256 = re.compile(r"sha256:([0-9a-f]{64})")
TAG = re.compile(r"b[0-9]{3,8}")
LIBRARY = re.compile(r"lib[A-Za-z0-9_.+-]+\.so(?:\.[0-9.]+)?")


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        parsed = urlparse(new_url)
        if (parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443)):
            raise ValueError("Unexpected llama.cpp release download redirect.")
        return super().redirect_request(request, fp, code, message, headers, new_url)


def release_opener():
    return build_opener(ProxyHandler({}), SafeRedirect())


def latest_ubuntu_asset(opener, machine=None):
    architecture = {"x86_64": "x64", "amd64": "x64",
                    "aarch64": "arm64"}.get((machine or platform.machine()).lower())
    if not architecture:
        raise ValueError("Official Ubuntu llama-server binary is unavailable for this CPU architecture.")
    request = Request(RELEASES_URL, headers={"Accept": "application/vnd.github+json",
                                            "User-Agent": "OpenCode-Stats-Agent"})
    with opener.open(request, timeout=20) as response:
        if urlparse(response.geturl()).hostname != "api.github.com":
            raise ValueError("Unexpected llama.cpp release metadata source.")
        data = response.read(MAX_METADATA + 1)
    if len(data) > MAX_METADATA:
        raise ValueError("llama.cpp release metadata exceeded the size limit.")
    releases = json.loads(data)
    if not isinstance(releases, list) or len(releases) > 10:
        raise ValueError("Unexpected llama.cpp release metadata.")
    for release in releases:
        if not isinstance(release, dict):
            continue
        tag = release.get("tag_name", "")
        if not isinstance(tag, str) or not TAG.fullmatch(tag):
            continue
        name = f"llama-{tag}-bin-ubuntu-{architecture}.tar.gz"
        assets = release.get("assets")
        if not isinstance(assets, list) or len(assets) > 512:
            continue
        for asset in assets:
            if not isinstance(asset, dict) or asset.get("name") != name:
                continue
            digest = asset.get("digest", "")
            size = asset.get("size")
            url = asset.get("browser_download_url")
            expected_url = f"https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{name}"
            if (not isinstance(digest, str) or not SHA256.fullmatch(digest)
                    or type(size) is not int or not 1 <= size <= MAX_ARCHIVE
                    or url != expected_url):
                raise ValueError("Official Ubuntu llama-server asset lacks trusted SHA-256 metadata.")
            return tag, name, url, size, digest[7:]
    raise ValueError("No official Ubuntu CPU archive with a SHA-256 digest is available in recent releases.")


def download_archive(opener, url, size, digest, destination):
    request = Request(url, headers={"User-Agent": "OpenCode-Stats-Agent"})
    sha = hashlib.sha256()
    total = 0
    with opener.open(request, timeout=90) as response, destination.open("xb") as output:
        if urlparse(response.geturl()).hostname not in ALLOWED_HOSTS:
            raise ValueError("Unexpected llama.cpp release asset host.")
        while chunk := response.read(1024 * 1024):
            total += len(chunk)
            if total > size or total > MAX_ARCHIVE:
                raise ValueError("llama.cpp release archive exceeded its declared size.")
            sha.update(chunk)
            output.write(chunk)
    if total != size or sha.hexdigest() != digest:
        raise ValueError("llama.cpp release archive SHA-256/size mismatch; nothing was installed.")


def unpack_archive(archive, destination, tag):
    total = 0
    count = 0
    entries = 0
    regular = set()
    aliases = {}
    with tarfile.open(archive, "r:gz") as source:
        for member in source:
            entries += 1
            if entries > MAX_FILES + 64:
                raise ValueError("llama.cpp archive contains too many entries.")
            raw = member.name
            parts = raw.split("/")
            if (raw.startswith("/") or "\\" in raw or ".." in parts or not parts
                    or parts[0] != f"llama-{tag}" or len(parts) > 5):
                raise ValueError("Unsafe llama.cpp archive path.")
            relative = PurePosixPath(*parts[1:])
            if str(relative) == ".":
                continue
            target = destination.joinpath(*relative.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if member.issym():
                if (not LIBRARY.fullmatch(relative.name)
                        or not LIBRARY.fullmatch(member.linkname)
                        or relative in aliases or relative in regular):
                    raise ValueError("llama.cpp archive contains an unsafe library link.")
                aliases[relative] = relative.parent / member.linkname
                if count + len(aliases) > MAX_FILES:
                    raise ValueError("llama.cpp archive exceeds extraction limits.")
                continue
            if not member.isfile() or member.size < 0:
                raise ValueError("llama.cpp archive contains an unsafe link or entry.")
            count += 1
            total += member.size
            if count + len(aliases) > MAX_FILES or total > MAX_UNPACKED:
                raise ValueError("llama.cpp archive exceeds extraction limits.")
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as input_file, target.open("xb") as output:
                shutil.copyfileobj(input_file, output, length=1024 * 1024)
            target.chmod(0o755 if member.mode & 0o111 else 0o644)
            regular.add(relative)
    # Materialize only sibling library aliases as ordinary files. No symlinks
    # remain in the installed volume, even if the upstream archive has them.
    for alias, target in aliases.items():
        seen = {alias}
        while target in aliases:
            if target in seen:
                raise ValueError("llama.cpp archive contains a cyclic library link.")
            seen.add(target)
            target = aliases[target]
        if target not in regular:
            raise ValueError("llama.cpp archive library link has no regular target.")
        source_file = destination.joinpath(*target.parts)
        alias_file = destination.joinpath(*alias.parts)
        total += source_file.stat().st_size
        if total > MAX_UNPACKED:
            raise ValueError("llama.cpp archive exceeds extraction limits.")
        alias_file.parent.mkdir(parents=True, exist_ok=True)
        with source_file.open("rb") as input_file, alias_file.open("xb") as output:
            shutil.copyfileobj(input_file, output, length=1024 * 1024)
        alias_file.chmod(0o644)
    executable = destination / "llama-server"
    if not executable.is_file() or executable.is_symlink():
        raise ValueError("The official archive did not include a regular llama-server binary.")
    executable.chmod(0o755)


def ensure_llama_server(folder):
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Mount a writable, existing llama-server directory first.")
    active = folder / "active"
    executable = active / "llama-server"
    if active.exists() or active.is_symlink():
        if active.is_symlink() or not active.is_dir() or not executable.is_file() or executable.is_symlink():
            raise ValueError("Existing llama-server installation is incomplete or unsafe; inspect it locally.")
        return executable
    staging = Path(tempfile.mkdtemp(prefix=".llama-install-", dir=folder))
    try:
        opener = release_opener()
        tag, name, url, size, digest = latest_ubuntu_asset(opener)
        archive = staging / name
        download_archive(opener, url, size, digest, archive)
        files = staging / "files"
        files.mkdir()
        unpack_archive(archive, files, tag)
        (files / ".release.json").write_text(json.dumps({"tag": tag, "sha256": digest}),
                                              encoding="utf-8")
        if active.exists() or active.is_symlink():
            raise ValueError("Another llama-server installation appeared; inspect the mounted folder.")
        os.rename(files, active)
        print(f"Installed verified llama.cpp {tag} Ubuntu CPU build in {active}", flush=True)
        return executable
    finally:
        shutil.rmtree(staging)
