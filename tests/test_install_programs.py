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

    def add_group(self, name, folder_name=None):
        folder = os.path.join(self.state, "folders", folder_name or name)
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

    def write_programs(self, programs):
        with open(self.programs, "w") as fh:
            json.dump({"programs": programs}, fh)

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
        self.write_programs({"octopilot-foo": {"name": "Mine", "run": ["my-tool"]}})
        self.add_group("alpha")
        proc = self.install()
        entries = self.entries()
        self.assertEqual(entries["octopilot-foo"], {"name": "Mine", "run": ["my-tool"]})
        self.assertNotIn("left as it is", proc.stderr)
        self.assertIn("octopilot-alpha", entries)

    def test_user_entry_wanted_by_a_group_is_kept_with_a_message(self):
        self.write_programs({"octopilot-foo": {"name": "Mine", "run": ["my-tool"]}})
        self.add_group("foo")
        proc = self.install()
        self.assertEqual(self.entries()["octopilot-foo"], {"name": "Mine", "run": ["my-tool"]})
        self.assertIn("octopilot-foo entry; left as it is", proc.stderr)

    def test_flag_entry_under_a_group_key_survives(self):
        flag = {"name": "Engine", "run": ["bash", LAUNCHER, "--show-engine", "--close-launcher"]}
        other = {"name": "Other", "run": ["bash", LAUNCHER, "--other", "--close-launcher"]}
        self.write_programs({"octopilot-engine": flag, "octopilot-mine": other})
        self.install()
        self.assertEqual(self.entries()["octopilot-engine"], flag)
        self.assertEqual(self.entries()["octopilot-mine"], other)
        self.install("--uninstall")
        self.assertEqual(self.entries(), {"octopilot-engine": flag, "octopilot-mine": other})

    def test_picker_shape_under_a_group_key_survives(self):
        picker = {"name": "Mine", "run": ["bash", LAUNCHER, "--close-launcher"]}
        self.write_programs({"octopilot-x": picker})
        self.install()
        self.assertEqual(self.entries()["octopilot-x"], picker)
        self.install("--uninstall")
        self.assertEqual(self.entries(), {"octopilot-x": picker})

    def test_user_picker_entry_with_a_folder_is_left_alone(self):
        mine = {"name": "Mine", "run": ["bash", LAUNCHER, "/some/folder", "--close-launcher"]}
        self.write_programs({"octopilot": mine})
        proc = self.install()
        self.assertEqual(self.entries(), {"octopilot": mine})
        self.assertIn("programs.json has its own octopilot entry; left as it is", proc.stderr)
        self.install("--uninstall")
        self.assertEqual(self.entries(), {"octopilot": mine})

    def test_group_whose_folder_name_differs_has_no_entry(self):
        self.add_group("alpha", folder_name="vocdoni")
        proc = self.install()
        self.assertEqual(set(self.entries()), {"octopilot"})
        self.assertIn("group alpha is folder", proc.stderr)

    def name_folder(self, folder, name):
        with open(os.path.join(folder, ".octopilot.sh"), "w") as fh:
            fh.write(f"OCTOPILOT_NAME={name}\n")

    def test_octopilot_name_names_the_entry(self):
        folder = self.add_group("personal", folder_name="src")
        self.name_folder(folder, "personal")
        self.install()
        self.assertEqual(self.entries()["octopilot-personal"], {
            "name": "Octopilot personal",
            "run": ["bash", LAUNCHER, folder, "--close-launcher"],
        })
        self.assertNotIn("octopilot-src", self.entries())

    def test_group_whose_octopilot_name_differs_has_no_entry(self):
        folder = self.add_group("src")
        self.name_folder(folder, "personal")
        proc = self.install()
        self.assertEqual(set(self.entries()), {"octopilot"})
        self.assertIn("group src is folder", proc.stderr)

    def test_user_entry_named_by_the_folder_basename_is_kept(self):
        folder = os.path.join(self.state, "folders", "src")
        os.makedirs(folder)
        self.name_folder(folder, "personal")
        mine = {"name": "Mine", "run": ["bash", LAUNCHER, folder, "--close-launcher"]}
        self.write_programs({"octopilot-src": mine})
        self.install()
        self.assertEqual(self.entries()["octopilot-src"], mine)

    def test_removed_named_group_entry_is_dropped(self):
        folder = self.add_group("personal", folder_name="src")
        self.name_folder(folder, "personal")
        self.install()
        self.remove_group("personal")
        self.install()
        self.assertEqual(set(self.entries()), {"octopilot"})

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
