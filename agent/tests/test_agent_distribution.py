"""Standalone release tools and least-privilege workflow contract tests."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import shutil
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "agent" / "repository"
TOOLS = TEMPLATE / "scripts" if TEMPLATE.is_dir() else ROOT / "scripts"


def load(name):
    spec = spec_from_file_location("agent_distribution_" + name, TOOLS / (name + ".py"))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DistributionTests(unittest.TestCase):
    def test_agent_odometer_is_independent_and_rolls_over(self):
        next_version = load("next_version").next_version
        for before, after in (("0.1.0", "0.1.1"), ("0.1.9", "0.2.0"),
                              ("0.9.9", "1.0.0"), ("9.9.9", "10.0.0"),
                              ("10.0.0", "10.0.1")):
            self.assertEqual(next_version(before), after)
        with self.assertRaises(ValueError):
            next_version("arbitrary")

    def test_release_allowlist_excludes_runtime_state_and_embeds_version(self):
        release = load("release")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in release.FILES:
                source = ROOT / name
                if not source.is_file() and name.startswith("agent/"):
                    source = ROOT / name[len("agent/"):]
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            private = root / "agent" / "data"
            private.mkdir()
            (private / "identity.key").write_bytes(b"synthetic secret")
            archive_path = release.build("1.2.3", root)
            with zipfile.ZipFile(archive_path) as archive:
                self.assertEqual(archive.read("agent/VERSION"), b"1.2.3\n")
                self.assertEqual(archive.read("VERSION"), b"1.2.3\n")
                self.assertFalse(any("/data/" in name or name.endswith(".key") for name in archive.namelist()))

    def test_workflow_requires_both_platforms_and_matching_owner_head(self):
        path = (TEMPLATE if TEMPLATE.is_dir() else ROOT) / ".github" / "workflows" / "ci-release.yml"
        workflow = path.read_text()
        for text in ("ubuntu-latest", "windows-latest", "needs: test",
                     "--match-head-commit", "head.repo.full_name == github.repository",
                     "user.login == github.repository_owner", "--ref master",
                     "ref: ${{ github.sha }}", "agent-master-release"):
            self.assertIn(text, workflow)
        self.assertNotIn("pull_request_target", workflow)


if __name__ == "__main__":
    unittest.main()
