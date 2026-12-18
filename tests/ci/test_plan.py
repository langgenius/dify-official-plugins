import os
import tempfile
import unittest
from pathlib import Path

from plan import git, groups, notes, plan, suites


class Planning(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(sandbox.name)
        git("init", "-q")
        for name in ["alpha", "beta"]:
            p = Path("tools") / name
            (p / "_assets").mkdir(parents=True)
            (p / "_assets/icon.svg").write_text("<svg/>")
            (p / "pyproject.toml").write_text('[project]\ndependencies=["dify_plugin"]')
            (p / "uv.lock").write_text(
                '[[package]]\nname="dify-plugin"\nversion="0.10.2"'
            )
            (p / "manifest.yaml").write_text(
                f"name: {name}\nauthor: langgenius\nicon: icon.svg\nversion: 0.0.1\n"
            )
            (p / "main.py").write_text("pass")
        self.plugin = Path("tools/alpha")
        self.commit()

    def commit(self):
        git("add", ".")
        git(
            "-c",
            "user.name=ci",
            "-c",
            "user.email=ci@example.org",
            "commit",
            "-qm",
            "snapshot",
        )

    def bump(self, path):
        file = path / "manifest.yaml"
        file.write_text(file.read_text().replace("0.0.1", "0.0.2"))

    def test_readme_deferred_or_released(self):
        (self.plugin / "README.md").write_text("docs")
        self.assertEqual(plan("HEAD")["release"], [])
        self.bump(self.plugin)
        with self.assertRaisesRegex(ValueError, "Add a new"):
            plan("HEAD")
        plan("HEAD", scaffold=True)
        with self.assertRaisesRegex(ValueError, "English"):
            plan("HEAD")
        file = notes(self.plugin, "0.0.2")
        file.write_text("Clarify setup")
        self.assertEqual(plan("HEAD")["release"], ["tools/alpha"])
        self.commit()
        file.write_text("Edited")
        with self.assertRaises(ValueError):
            plan("HEAD")

    def test_observation_uses_legacy_release_notes(self):
        self.bump(self.plugin)
        self.assertEqual(plan("HEAD", legacy=True)["check"], ["tools/alpha"])
        plan("HEAD", scaffold=True)
        with self.assertRaisesRegex(ValueError, "PR body"):
            plan("HEAD", legacy=True)

    def test_file_moves_touch_both_plugins(self):
        other = Path("tools/beta")
        (self.plugin / "main.py").rename(other / "helper.py")
        with self.assertRaisesRegex(ValueError, "bump top-level"):
            plan("HEAD")
        for target in [self.plugin, other]:
            self.bump(target)
        self.assertEqual(
            plan("HEAD", scaffold=True)["release"], ["tools/alpha", "tools/beta"]
        )

    def test_sdk_change_needs_evidence(self):
        self.bump(self.plugin)
        plan("HEAD", scaffold=True)
        notes(self.plugin, "0.0.2").write_text("Update SDK")
        (self.plugin / "uv.lock").write_text(
            '[[package]]\nname="dify-plugin"\nversion="0.11.1"'
        )
        with self.assertRaisesRegex(ValueError, "0.11.1"):
            plan("HEAD")

    def test_root_test_and_multiple_suites(self):
        (self.plugin / ".difyignore").write_text("tests/")
        self.commit()
        for parent in [
            self.plugin,
            self.plugin / "tests",
            self.plugin / "models/tests",
            Path("tests") / self.plugin,
        ]:
            parent.mkdir(exist_ok=True, parents=True)
            (parent / "test_example.py").touch()
        result = plan("HEAD")
        self.assertEqual(result["check"], ["tools/alpha"])
        self.assertEqual(result["release"], [])
        self.assertEqual([len(files) for _, files in suites(self.plugin)], [3, 1])

    def test_last_test_cannot_disappear_but_can_move(self):
        source = self.plugin / "test_example.py"
        source.touch()
        self.commit()
        source.unlink()
        with self.assertRaisesRegex(ValueError, "all plugin tests"):
            plan("HEAD")
        replacement = Path("tests") / self.plugin / source.name
        replacement.parent.mkdir(parents=True)
        replacement.touch()
        self.assertEqual(plan("HEAD")["check"], ["tools/alpha"])

    def test_shared_vs_repository_docs(self):
        Path("README.md").touch()
        self.assertEqual(plan("HEAD")["check"], [])
        Path(".difyignore").touch()
        self.assertEqual(plan("HEAD")["check"], ["tools/alpha", "tools/beta"])

    def test_ci_lock_change_checks_every_plugin_without_release(self):
        lock = Path(".github/workflows/scripts/run.py.lock")
        lock.parent.mkdir(parents=True)
        lock.touch()
        result = plan("HEAD")
        self.assertEqual(result["check"], ["tools/alpha", "tools/beta"])
        self.assertEqual(result["release"], [])

    def test_removal_needs_review(self):
        (self.plugin / "manifest.yaml").unlink()
        with self.assertRaisesRegex(ValueError, "deleted"):
            plan("HEAD")

    def test_all_plugins_covered_once(self):
        paths = list(range(272))
        shards = groups(paths)
        self.assertEqual(len(shards), 8)
        self.assertCountEqual([item for shard in shards for item in shard], paths)
