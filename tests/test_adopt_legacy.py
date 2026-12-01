"""adopt-legacy-state: the legacy state dir becomes a group's state in place. The
legacy dir is a scratch dir here; nothing reaches the live ~/.local/state/octopilot."""
import contextlib
import fcntl
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests import SCRATCH
import scan

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scan.py")


class AdoptLegacyTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp(prefix="adopt-", dir=SCRATCH)
        self.addCleanup(shutil.rmtree, root, True)
        self.xdg = os.path.join(root, "state")
        self.legacy = os.path.join(self.xdg, "octopilot")
        self.groups = os.path.join(self.xdg, "octopilot-groups")
        self.record = os.path.join(self.legacy, "group")
        self.folder = os.path.join(root, "vocdoni")
        self.real = os.path.realpath(self.folder)
        os.makedirs(self.legacy)
        os.makedirs(self.folder)
        with open(os.path.join(self.folder, ".octopilot.sh"), "w") as fh:
            fh.write('HOME_REPOS="vocdoni/vocdoni-app"\n')
        mock.patch.object(scan, "LEGACY_STATE_DIR", self.legacy).start()
        self.addCleanup(mock.patch.stopall)

    def adopt(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = scan.adopt_legacy_state(["adopt-legacy-state", *args])
        return rc, out.getvalue(), err.getvalue()

    def test_adopts_in_place(self):
        rc, out, _ = self.adopt(self.folder)
        self.assertEqual(rc, 0)
        with open(self.record) as fh:
            self.assertEqual(fh.read(), f"folder={self.real}\n")
        link = os.path.join(self.groups, "vocdoni")
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.path.realpath(link), os.path.realpath(self.legacy))
        self.assertIn("herdr/open-gui.sh " + self.real, out)
        self.assertIn("keeps its old scope", out)
        self.assertFalse([f for f in os.listdir(self.legacy) if f.startswith("group.tmp")])

    def test_octopilot_name_names_the_link(self):
        with open(os.path.join(self.folder, ".octopilot.sh"), "w") as fh:
            fh.write('OCTOPILOT_NAME=personal\nHOME_REPOS="vocdoni/vocdoni-app"\n')
        rc, out, _ = self.adopt(self.folder)
        self.assertEqual(rc, 0)
        with open(self.record) as fh:
            self.assertEqual(fh.read(), f"folder={self.real}\n")
        link = os.path.join(self.groups, "personal")
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.path.realpath(link), os.path.realpath(self.legacy))
        self.assertFalse(os.path.lexists(os.path.join(self.groups, "vocdoni")))
        self.assertIn("herdr/open-gui.sh " + self.real, out)

    def test_folder_already_a_group_under_another_name_refuses(self):
        old = os.path.join(self.groups, "old")
        os.makedirs(old)
        with open(os.path.join(old, "group"), "w") as fh:
            fh.write(f"folder={self.real}\n")
        with open(os.path.join(self.folder, ".octopilot.sh"), "w") as fh:
            fh.write('OCTOPILOT_NAME=personal\n')
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("is the group old (octopilot-groups/old)", err)
        self.assertIn("move octopilot-groups/old to octopilot-groups/personal", err)
        self.assertIn("remove the octopilot-old entry from programs.json", err)
        self.assertFalse(os.path.exists(self.record))
        self.assertFalse(os.path.lexists(os.path.join(self.groups, "personal")))

    def test_invalid_octopilot_name_refuses(self):
        with open(os.path.join(self.folder, ".octopilot.sh"), "w") as fh:
            fh.write("OCTOPILOT_NAME=a/b\n")
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("is not a name", err)
        self.assertFalse(os.path.exists(self.record))
        self.assertFalse(os.path.lexists(self.groups))

    def test_second_run_refuses(self):
        self.assertEqual(self.adopt(self.folder)[0], 0)
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("already a group: folder=" + self.real, err)

    def test_missing_legacy_dir(self):
        shutil.rmtree(self.legacy)
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("no legacy state dir", err)

    def test_legacy_is_a_symlink(self):
        shutil.rmtree(self.legacy)
        other = os.path.join(self.xdg, "elsewhere")
        os.makedirs(other)
        os.symlink(other, self.legacy)
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("is a symlink", err)
        self.assertFalse(os.path.exists(os.path.join(other, "group")))

    def test_legacy_already_has_a_group_record(self):
        with open(self.record, "w") as fh:
            fh.write("folder=/somewhere/else\n")
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("/somewhere/else", err)
        self.assertFalse(os.path.lexists(os.path.join(self.groups, "vocdoni")))

    def test_target_is_a_directory(self):
        os.makedirs(os.path.join(self.groups, "vocdoni"))
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("already exists", err)
        self.assertFalse(os.path.exists(self.record))

    def test_target_is_a_symlink_elsewhere(self):
        os.makedirs(self.groups)
        other = os.path.join(self.xdg, "other")
        os.makedirs(other)
        os.symlink(other, os.path.join(self.groups, "vocdoni"))
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("already exists", err)
        self.assertFalse(os.path.exists(self.record))

    def test_target_already_links_to_legacy(self):
        os.makedirs(self.groups)
        os.symlink(self.legacy, os.path.join(self.groups, "vocdoni"))
        rc, _, _ = self.adopt(self.folder)
        self.assertEqual(rc, 0)
        with open(self.record) as fh:
            self.assertEqual(fh.read(), f"folder={self.real}\n")

    def test_folder_must_be_a_directory(self):
        not_dir = os.path.join(self.folder, "file")
        open(not_dir, "w").close()
        rc, _, err = self.adopt(os.path.join(self.folder, "missing"))
        self.assertEqual(rc, 1)
        self.assertIn("not a folder", err)
        rc, _, _ = self.adopt(not_dir)
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(self.record))

    def test_folder_without_config_refuses(self):
        os.remove(os.path.join(self.folder, ".octopilot.sh"))
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("is missing", err)
        self.assertFalse(os.path.lexists(self.record))
        self.assertFalse(os.path.lexists(os.path.join(self.groups, "vocdoni")))

    def test_config_that_does_not_parse_refuses(self):
        with open(os.path.join(self.folder, ".octopilot.sh"), "w") as fh:
            fh.write("if then\n")
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("does not parse", err)
        self.assertFalse(os.path.lexists(self.record))

    def test_dangling_record_refuses(self):
        os.symlink(os.path.join(self.xdg, "gone"), self.record)
        rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("already a group", err)

    def test_failed_link_is_repaired_by_a_rerun(self):
        with mock.patch.object(scan.os, "symlink", side_effect=OSError("boom")):
            rc, _, err = self.adopt(self.folder)
        self.assertEqual(rc, 1)
        self.assertIn("cannot link", err)
        self.assertFalse(os.path.lexists(self.record))
        self.assertEqual(self.adopt(self.folder)[0], 0)
        with open(self.record) as fh:
            self.assertEqual(fh.read(), f"folder={self.real}\n")

    def test_usage(self):
        rc, _, err = self.adopt()
        self.assertEqual(rc, 1)
        self.assertIn("usage: scan.sh adopt-legacy-state", err)

    def test_held_lock_refuses(self):
        # Another process holding either lock (flock on the same file) blocks the adoption.
        for name in ("tick.lock", "exec.lock"):
            with self.subTest(lock=name), open(os.path.join(self.legacy, name), "w") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                rc, _, err = self.adopt(self.folder)
                fcntl.flock(held.fileno(), fcntl.LOCK_UN)
                self.assertEqual(rc, 1)
                self.assertIn(name + " is held", err)
                self.assertFalse(os.path.exists(self.record))
                self.assertFalse(os.path.lexists(os.path.join(self.groups, "vocdoni")))

    def test_command_line_adopts_and_refuses_again(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("OCTOPILOT_STATE_DIR", "STATE_FILE")}
        env["XDG_STATE_HOME"] = self.xdg
        env["HOME"] = self.xdg
        run = [sys.executable, SCRIPT, "adopt-legacy-state", self.folder]
        first = subprocess.run(run, env=env, capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        second = subprocess.run(run, env=env, capture_output=True, text=True)
        self.assertEqual(second.returncode, 1)
        self.assertIn("already a group", second.stderr)


if __name__ == "__main__":
    unittest.main()
