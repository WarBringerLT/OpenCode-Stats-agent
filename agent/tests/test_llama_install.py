"""Offline fixtures for official-release selection, digest and archive safety."""
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request

from agent.llama_install import ensure_llama_server, latest_ubuntu_asset, SafeRedirect

TAG = "b12345"
NAME = f"llama-{TAG}-bin-ubuntu-x64.tar.gz"
URL = f"https://github.com/ggml-org/llama.cpp/releases/download/{TAG}/{NAME}"


def archive_with(name=f"llama-{TAG}/llama-server", *, link=False):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        item = tarfile.TarInfo(name)
        if link:
            item.type = tarfile.SYMTYPE
            item.linkname = "/etc/passwd"
            archive.addfile(item)
        else:
            content = b"synthetic binary; never executed"
            item.size = len(content)
            item.mode = 0o755
            archive.addfile(item, io.BytesIO(content))
    return buffer.getvalue()

def archive_with_libraries():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in (("llama-server", b"synthetic executable"),
                           ("libggml.so.1.4.0", b"synthetic library")):
            member = tarfile.TarInfo(f"llama-{TAG}/{name}")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        for name, target in (("libggml.so.1", "libggml.so.1.4.0"),
                             ("libggml.so", "libggml.so.1")):
            member = tarfile.TarInfo(f"llama-{TAG}/{name}")
            member.type = tarfile.SYMTYPE
            member.linkname = target
            archive.addfile(member)
    return buffer.getvalue()


class Response(io.BytesIO):
    def __init__(self, content, url):
        super().__init__(content)
        self.url = url

    def geturl(self):
        return self.url


class Opener:
    def __init__(self, content, *, bad_digest=False, missing_digest=False):
        sha = hashlib.sha256(content).hexdigest()
        asset = {"name": NAME, "browser_download_url": URL,
                 "size": len(content), "digest": None if missing_digest else
                 f"sha256:{'0' * 64 if bad_digest else sha}"}
        self.metadata = json.dumps([{"tag_name": "v1.3.0", "assets": []},
                                    {"tag_name": TAG, "assets": [asset]}]).encode()
        self.content = content
        self.calls = []

    def open(self, request, timeout):
        url = request.full_url if isinstance(request, Request) else request
        self.calls.append(url)
        if url.startswith("https://api.github.com/"):
            return Response(self.metadata, url)
        if url == URL:
            return Response(self.content, url)
        raise AssertionError(f"Unapproved network URL: {url}")


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "llama-server"
        self.folder.mkdir()

    def install(self, opener):
        with patch("agent.llama_install.release_opener", return_value=opener), \
                patch("agent.llama_install.platform.machine", return_value="x86_64"):
            return ensure_llama_server(self.folder)

    def test_latest_matching_asset_is_verified_installed_and_reused_offline(self):
        opener = Opener(archive_with())
        executable = self.install(opener)
        self.assertEqual(executable.read_bytes(), b"synthetic binary; never executed")
        self.assertEqual(len(opener.calls), 2)
        receipt = json.loads((executable.parent / ".release.json").read_text())
        self.assertEqual(receipt["tag"], TAG)
        with patch("agent.llama_install.release_opener", side_effect=AssertionError("no update")):
            self.assertEqual(ensure_llama_server(self.folder), executable)

    def test_official_style_library_aliases_are_materialized_without_symlinks(self):
        executable = self.install(Opener(archive_with_libraries()))
        self.assertTrue(executable.is_file())
        for name in ("libggml.so", "libggml.so.1", "libggml.so.1.4.0"):
            path = executable.parent / name
            self.assertEqual(path.read_bytes(), b"synthetic library")
            self.assertFalse(path.is_symlink())

    def test_mismatched_or_missing_digest_never_installs(self):
        for changes in ({"bad_digest": True}, {"missing_digest": True}):
            with self.subTest(changes=changes):
                opener = Opener(archive_with(), **changes)
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    self.install(opener)
                self.assertFalse((self.folder / "active").exists())

    def test_rejects_links_and_traversal_without_partial_active_install(self):
        for data in (archive_with(link=True),
                     archive_with(f"llama-{TAG}/../../outside/llama-server")):
            with self.subTest(data=data[:10]):
                with self.assertRaisesRegex(ValueError, "unsafe|Unsafe"):
                    self.install(Opener(data))
                self.assertFalse((self.folder / "active").exists())

    def test_rejects_untrusted_release_url_and_redirect(self):
        opener = Opener(archive_with())
        releases = json.loads(opener.metadata)
        releases[1]["assets"][0]["browser_download_url"] = "https://evil.invalid/binary.tar.gz"
        opener.metadata = json.dumps(releases).encode()
        with self.assertRaisesRegex(ValueError, "SHA-256 metadata"):
            latest_ubuntu_asset(opener, machine="x86_64")
        with self.assertRaisesRegex(ValueError, "redirect"):
            SafeRedirect().redirect_request(None, None, 302, "redirect", {},
                                            "http://release-assets.githubusercontent.com/file")


if __name__ == "__main__":
    unittest.main()
