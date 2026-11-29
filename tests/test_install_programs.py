"""herdr-app/install.sh's programs.json entries: the picker (octopilot) and one entry per
known group. HERDR_APP_HOME and XDG_STATE_HOME are scratch dirs here, so nothing
reaches the live herdr-app home or ~/.local/state."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

from tests import SCRATCH

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL = os.path.join(REPO, "herdr-app", "install.sh")
LAUNCHER = os.path.join(REPO, "herdr", "open-gui.sh")


@unittest.skipUnless(shutil.which("jq"), "install.sh needs jq")
class InstallProgramsTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp(prefix="install-programs-", dir=SCRATCH)
        self.addCleanup(shutil.rmtree, root, True)
        self.app = os.path.join(root, "app")
        self.state = os.path.join(root, "state")
        self.groups = os.path.join(self.state, "octopilot-groups")
        self.programs = os.path.join(self.app, "programs.json")
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": root,
            "HERDR_APP_HOME": self.app,
            "XDG_STATE_HOME": self.state,
        }
        os.makedirs(self.app)

    def add_group(self, name):
        folder = os.path.join(self.state, "folders", name)
        os.makedirs(folder, exist_ok=True)
        group = os.path.join(self.groups, name)
        os.makedirs(group, exist_ok=True)
        with open(os.path.join(group, "group"), "w") as fh:
            fh.write(f"folder={os.path.realpath(folder)}\n")
        return os.path.realpath(folder)

    def remove_group(self, name):
        shutil.rmtree(os.path.join(self.groups, name))

    def install(self, *args):
        proc = subprocess.run(
            ["bash", INSTALL, *args], cwd=REPO, env=self.env,
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc

    def entries(self):
        with open(self.programs) as fh:
            return json.load(fh)["programs"]

    def test_no_groups_gives_only_the_picker(self):
        self.install()
        self.assertEqual(self.entries(), {
            "octopilot": {"name": "Octopilot", "run": ["bash", LAUNCHER, "--close-launcher"]},
        })

    def test_two_groups_give_two_entries(self):
        alpha = self.add_group("alpha")
        beta = self.add_group("beta")
        self.install()
        entries = self.entries()
        self.assertEqual(set(entries), {"octopilot", "octopilot-alpha", "octopilot-beta"})
        self.assertEqual(entries["octopilot-alpha"], {
            "name": "Octopilot alpha",
            "run": ["bash", LAUNCHER, alpha, "--close-launcher"],
        })
        self.assertEqual(entries["octopilot-beta"]["run"], ["bash", LAUNCHER, beta, "--close-launcher"])

    def test_removed_group_entry_is_dropped(self):
        self.add_group("alpha")
        self.add_group("beta")
        self.install()
        self.remove_group("beta")
        self.install()
        self.assertEqual(set(self.entries()), {"octopilot", "octopilot-alpha"})

    def test_user_owned_entry_is_kept(self):
        with open(self.programs, "w") as fh:
            json.dump({"programs": {
                "octopilot-foo": {"name": "Mine", "run": ["my-tool"]},
            }}, fh)
        self.add_group("alpha")
        proc = self.install()
        entries = self.entries()
        self.assertEqual(entries["octopilot-foo"], {"name": "Mine", "run": ["my-tool"]})
        self.assertIn("octopilot-foo entry; left as it is", proc.stderr)
        self.assertIn("octopilot-alpha", entries)

    def test_earlier_picker_entry_is_updated(self):
        with open(self.programs, "w") as fh:
            json.dump({"programs": {"octopilot": {
                "name": "Octopilot", "run": ["bash", "/old/herdr/open-gui.sh", "--close-launcher"],
            }}}, fh)
        proc = self.install()
        self.assertEqual(self.entries()["octopilot"]["run"], ["bash", LAUNCHER, "--close-launcher"])
        self.assertNotIn("left as it is", proc.stderr)

    def test_second_run_changes_nothing(self):
        self.add_group("alpha")
        self.install()
        with open(self.programs, "rb") as fh:
            first = fh.read()
        backups = sorted(f for f in os.listdir(self.app) if ".bak-octopilot." in f)
        self.install()
        with open(self.programs, "rb") as fh:
            self.assertEqual(fh.read(), first)
        self.assertEqual(sorted(f for f in os.listdir(self.app) if ".bak-octopilot." in f), backups)

    def test_dry_run_writes_nothing(self):
        self.add_group("alpha")
        proc = self.install("--dry-run")
        self.assertIn("would set the octopilot-alpha program", proc.stdout)
        self.assertFalse(os.path.exists(self.programs))

    def test_uninstall_removes_ours_and_keeps_the_user_entry(self):
        with open(self.programs, "w") as fh:
            json.dump({"programs": {"octopilot-foo": {"name": "Mine", "run": ["my-tool"]}}}, fh)
        self.add_group("alpha")
        self.install()
        self.install("--uninstall")
        self.assertEqual(set(self.entries()), {"octopilot-foo"})


if __name__ == "__main__":
    unittest.main()
