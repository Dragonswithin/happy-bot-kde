"""The acceptance runner freezes exactly one working source tree without host Git or user state."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_assistant import snapshot


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = self.base / "project"
        self.repo.mkdir()
        self.out = self.base / "private-run" / "source"
        self.git("init", "-q", "--template=")
        self.git("config", "user.email", "dev@example.invalid")
        self.git("config", "user.name", "Test")
        self.write("scripts/start.sh", "old\n")
        self.write("tests/removed.py", "old\n")
        self.write("docs/guide.md", "tracked manual")
        self.write(".gitignore", "*.log\n__pycache__/\n")
        self.git("add", ".")
        self.git("commit", "-qm", "initial")

    def git(self, *args, root=None, check=True):
        return subprocess.run(["git", "-C", root or self.repo, *args], capture_output=True, check=check).stdout

    def write(self, name, contents):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        return path

    def test_dirty_tree_files_modes_and_immutable_local_git_commit(self):
        self.write("scripts/start.sh", "actual working copy\n").chmod(0o755)
        self.write("tests/test_new.py", "new suite input")
        self.write("tests/fixtures/photo.png", "sample binary fixture")
        (self.repo / "tests/removed.py").unlink()
        (self.repo / "scripts/relative.sh").symlink_to("start.sh")
        expected = snapshot.source_stamp(self.repo)
        frozen = snapshot.make_snapshot(self.repo, self.out, expected)
        self.assertEqual(frozen, self.out)
        self.assertEqual(frozen.stat().st_mode & 0o777, 0o700)
        self.assertEqual(snapshot.source_stamp(frozen), expected)
        self.assertEqual(self.git("rev-parse", "HEAD", root=frozen), self.git("rev-parse", "HEAD"))
        self.assertIn(b"tests/test_new.py", self.git("ls-files", root=frozen))
        self.assertEqual((frozen / "scripts/start.sh").read_text(), "actual working copy\n")
        self.assertEqual((frozen / "scripts/start.sh").stat().st_mode & 0o777, 0o755)
        self.assertTrue((frozen / "scripts/relative.sh").is_symlink())
        self.assertFalse((frozen / "tests/removed.py").exists())
        self.write("scripts/start.sh", "later edit\n")
        self.assertEqual(snapshot.make_snapshot(self.repo, frozen, expected), frozen)
        self.assertEqual((frozen / "scripts/start.sh").read_text(), "actual working copy\n")
        (frozen / "tests/test_new.py").write_text("tampered")
        with self.assertRaisesRegex(ValueError, "does not match"):
            snapshot.make_snapshot(self.repo, frozen, expected)

    def test_excludes_private_ignored_host_and_source_git_state(self):
        self.git("remote", "add", "origin", "https://example.invalid/private-remote")
        self.write(".git/hooks/prepare-commit-msg", "private hook")
        for name in (".env", "mail.eml", "tests/.env", "tests/credentials.json", "src/secret.json",
                     "scripts/keys.pem", "tests/test.log", "tests/.private/test.py", "docs/personal.md"):
            self.write(name, "not an acceptance input")
        self.write("saved-before-snapshot", "private abandoned state")
        self.git("add", "saved-before-snapshot")
        self.git("stash", "push", "-qm", "private stash")
        stash = self.git("rev-parse", "stash").strip().decode()
        frozen = snapshot.make_snapshot(self.repo, self.out, snapshot.source_stamp(self.repo))
        for name in (".env", "mail.eml", "tests/.env", "tests/credentials.json", "src/secret.json",
                     "scripts/keys.pem", "tests/test.log", "tests/.private/test.py", "docs/personal.md",
                     "saved-before-snapshot", ".git/hooks/prepare-commit-msg", ".git/objects/info/alternates"):
            self.assertFalse((frozen / name).exists(), name)
        self.assertEqual(self.git("remote", root=frozen), b"")
        self.assertNotEqual(subprocess.run(["git", "-C", frozen, "cat-file", "-e", stash],
                                           capture_output=True).returncode, 0)

    def test_rejects_stale_expected_stamp_and_mode_only_changes(self):
        stamp = snapshot.source_stamp(self.repo)
        (self.repo / "scripts/start.sh").chmod(0o755)
        self.assertNotEqual(snapshot.source_stamp(self.repo), stamp)
        with self.assertRaisesRegex(ValueError, "changed"):
            snapshot.make_snapshot(self.repo, self.out, stamp)
        self.assertFalse(self.out.exists())

    def test_racing_source_is_never_published(self):
        expected = snapshot.source_stamp(self.repo)
        original = snapshot._collect
        def raced(source, output=None):
            if output is not None:
                self.write("scripts/start.sh", "changed inside the copy")
            return original(source, output)
        with patch.object(snapshot, "_collect", side_effect=raced), self.assertRaisesRegex(ValueError, "changed"):
            snapshot.make_snapshot(self.repo, self.out, expected)
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.out.parent.iterdir()), [])

    def test_refuses_symlink_traversal_to_private_host_files(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "start.sh").write_text("private file")
        (self.repo / "scripts/start.sh").unlink()
        (self.repo / "scripts").rmdir()
        (self.repo / "scripts").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "non-directory"):
            snapshot.source_stamp(self.repo)

    def test_destination_parent_cannot_be_redirected_into_source(self):
        redirect = self.base / "elsewhere"
        redirect.symlink_to(self.repo, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "outside the project"):
            snapshot.make_snapshot(self.repo, redirect / "frozen", snapshot.source_stamp(self.repo))
        self.assertFalse((self.repo / "frozen").exists())

    def test_refuses_external_symlink_targets_in_the_snapshot(self):
        (self.repo / "scripts/start.sh").unlink()
        (self.repo / "scripts/start.sh").symlink_to("../../outside")
        with self.assertRaisesRegex(ValueError, "symlink"):
            snapshot.source_stamp(self.repo)


if __name__ == "__main__":
    unittest.main()
