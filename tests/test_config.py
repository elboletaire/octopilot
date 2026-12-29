"""config.sh precedence (defaults < group < .octopilot.sh < env) and scan.py's STATE_FILE.

Each case runs bash in a clean environment, so the test runner's own env (and the
variables tests/__init__.py exports) cannot leak into the values under test.
"""
import importlib.util
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "config.sh")
KEYS = ["HOME_REPOS", "ISSUE_ORGS", "CLONE_ROOTS", "CLONE_PREFER", "PR_OWNERS",
        "MAX_ACTIVE", "MODEL_WORK", "OCTOPILOT_ORCH_CWD", "OCTOPILOT_CODE_TAB",
        "GROUP_DIR", "GROUP_NAME", "STATE_FILE", "WIND_DOWN_AT", "WIND_DOWN_UNTIL",
        "MODEL_EPIC", "EPIC_MAX_CHILDREN"]


class Config(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="octopilot-config-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.state = os.path.join(self.tmp, "state")
        self.group = os.path.join(self.tmp, "projects")
        os.makedirs(self.home)
        os.makedirs(self.state)
        os.makedirs(self.group)

    def write_group(self, folder=None):
        with open(os.path.join(self.state, "group"), "w") as fh:
            fh.write(f"folder={folder or self.group}\n")

    def write_group_settings(self, text):
        with open(os.path.join(self.group, ".octopilot.sh"), "w") as fh:
            fh.write(text)

    def load(self, env=None):
        """Source config.sh with the given extra env and return the KEYS values."""
        base = {"PATH": os.environ["PATH"], "HOME": self.home,
                "OCTOPILOT_STATE_DIR": self.state}
        base.update(env or {})
        script = 'source "$1"; for k in "${@:2}"; do printf "%s=%s\\n" "$k" "${!k}"; done'
        out = subprocess.run(["bash", "-c", script, "bash", CONFIG, *KEYS],
                             env=base, capture_output=True, text=True, check=True).stdout
        return dict(line.split("=", 1) for line in out.splitlines())

    def test_no_group_record_keeps_the_defaults(self):
        v = self.load()
        self.assertEqual(v["HOME_REPOS"], "vocdoni/vocdoni-app vocdoni/vocdoni.io vocdoni/vocdoni-integrator-sdk")
        self.assertEqual(v["ISSUE_ORGS"], "vocdoni")
        self.assertEqual(v["CLONE_ROOTS"], f"{self.home}/src/vocdoni {self.home}/src/davinci")
        self.assertEqual(v["CLONE_PREFER"], f"{self.home}/src/vocdoni/ui-scaffold")
        self.assertEqual(v["OCTOPILOT_ORCH_CWD"], f"{self.home}/src")
        self.assertEqual(v["MAX_ACTIVE"], "6")
        self.assertEqual(v["MODEL_WORK"], "claude-opus-5-6[1m]")
        self.assertEqual(v["MODEL_EPIC"], "claude-opus-5-6[1m]")
        self.assertEqual(v["EPIC_MAX_CHILDREN"], "3")
        self.assertEqual(v["PR_OWNERS"], "")
        self.assertEqual(v["OCTOPILOT_CODE_TAB"], "0")
        self.assertEqual(v["GROUP_DIR"], "")
        self.assertEqual(v["GROUP_NAME"], "")
        self.assertEqual(v["STATE_FILE"], f"{self.state}/state.json")

    def test_legacy_state_dir_group_record_is_read(self):
        legacy = os.path.join(self.tmp, "xdg", "octopilot")
        os.makedirs(legacy)
        with open(os.path.join(legacy, "group"), "w") as fh:
            fh.write(f"folder={self.group}\n")
        v = self.load({"OCTOPILOT_STATE_DIR": "", "XDG_STATE_HOME": os.path.join(self.tmp, "xdg")})
        self.assertEqual(v["GROUP_NAME"], "projects")

    def test_group_record_derives_the_group_values(self):
        self.write_group()
        v = self.load()
        self.assertEqual(v["GROUP_DIR"], self.group)
        self.assertEqual(v["GROUP_NAME"], "projects")
        self.assertEqual(v["CLONE_ROOTS"], self.group)
        self.assertEqual(v["OCTOPILOT_ORCH_CWD"], self.group)
        # Without a .octopilot.sh, the checkout's vocdoni scope does not leak in.
        self.assertEqual(v["HOME_REPOS"], "")
        self.assertEqual(v["CLONE_PREFER"], "")
        self.assertEqual(v["ISSUE_ORGS"], "")
        # Other defaults still apply.
        self.assertEqual(v["MAX_ACTIVE"], "6")

    def test_group_settings_override_derived_and_default_values(self):
        self.write_group()
        self.write_group_settings(
            'MAX_ACTIVE=2\n'
            'CLONE_PREFER=/srv/prefer\n'
            'HOME_REPOS="acme/app"\n'
            'OCTOPILOT_ORCH_CWD=/srv/orch\n'
            f'CLONE_ROOTS+=" {self.home}/src/davinci"\n')
        v = self.load()
        self.assertEqual(v["MAX_ACTIVE"], "2")
        self.assertEqual(v["CLONE_PREFER"], "/srv/prefer")
        self.assertEqual(v["HOME_REPOS"], "acme/app")
        self.assertEqual(v["OCTOPILOT_ORCH_CWD"], "/srv/orch")
        self.assertEqual(v["CLONE_ROOTS"], f"{self.group} {self.home}/src/davinci")

    def test_octopilot_name_names_the_group(self):
        self.write_group()
        self.write_group_settings('OCTOPILOT_NAME=personal\nMAX_ACTIVE=2\n')
        v = self.load()
        self.assertEqual(v["GROUP_DIR"], self.group)
        self.assertEqual(v["GROUP_NAME"], "personal")
        self.assertEqual(v["MAX_ACTIVE"], "2")

    def test_invalid_octopilot_name_refuses_to_load(self):
        self.write_group()
        self.write_group_settings('OCTOPILOT_NAME=../escape\n')
        env = {"PATH": os.environ["PATH"], "HOME": self.home, "OCTOPILOT_STATE_DIR": self.state}
        proc = subprocess.run(["bash", "-c", 'source "$1" || echo refused', "bash", CONFIG],
                              env=env, capture_output=True, text=True)
        self.assertEqual(proc.stdout.strip(), "refused")
        self.assertIn("is not a name", proc.stderr)

    def test_octopilot_name_rules(self):
        self.write_group()
        env = {"PATH": os.environ["PATH"], "HOME": self.home, "OCTOPILOT_STATE_DIR": self.state}
        for name in ["/a", ".hidden", "..", ".", " lead", "trail ", "tab\tname", "new\nline"]:
            with self.subTest(name=name):
                self.write_group_settings(f"OCTOPILOT_NAME={shlex.quote(name)}\n")
                proc = subprocess.run(["bash", "-c", 'source "$1" || echo refused', "bash", CONFIG],
                                      env=env, capture_output=True, text=True)
                self.assertEqual(proc.stdout.strip(), "refused")
                self.assertIn("is not a name", proc.stderr)
        for name in ["inner space", "-dash"]:
            with self.subTest(name=name):
                self.write_group_settings(f"OCTOPILOT_NAME={shlex.quote(name)}\n")
                self.assertEqual(self.load()["GROUP_NAME"], name)

    def test_environment_does_not_name_the_group(self):
        self.write_group()
        v = self.load({"OCTOPILOT_NAME": "from-env"})
        self.assertEqual(v["GROUP_NAME"], "projects")

    def test_environment_beats_the_group(self):
        self.write_group()
        self.write_group_settings('MAX_ACTIVE=2\nOCTOPILOT_CODE_TAB=1\n')
        v = self.load({"MAX_ACTIVE": "9", "CLONE_ROOTS": "/env/roots",
                       "OCTOPILOT_ORCH_CWD": "/env/orch", "PR_OWNERS": "me",
                       "MODEL_WORK": "claude-env"})
        self.assertEqual(v["MAX_ACTIVE"], "9")
        self.assertEqual(v["CLONE_ROOTS"], "/env/roots")
        self.assertEqual(v["OCTOPILOT_ORCH_CWD"], "/env/orch")
        self.assertEqual(v["PR_OWNERS"], "me")
        self.assertEqual(v["MODEL_WORK"], "claude-env")
        self.assertEqual(v["OCTOPILOT_CODE_TAB"], "1")

    def test_environment_beats_the_defaults_without_a_group(self):
        v = self.load({"MAX_ACTIVE": "3", "ISSUE_ORGS": "other"})
        self.assertEqual(v["MAX_ACTIVE"], "3")
        self.assertEqual(v["ISSUE_ORGS"], "other")

    def test_epic_keys_are_read_and_the_environment_wins(self):
        self.write_group()
        self.write_group_settings('EPIC_MAX_CHILDREN=2\n')
        self.assertEqual(self.load()["EPIC_MAX_CHILDREN"], "2")
        v = self.load({"EPIC_MAX_CHILDREN": "5", "MODEL_EPIC": "claude-env-epic"})
        self.assertEqual(v["EPIC_MAX_CHILDREN"], "5")
        self.assertEqual(v["MODEL_EPIC"], "claude-env-epic")

    def test_empty_environment_value_is_kept(self):
        self.write_group()
        self.assertEqual(self.load({"WIND_DOWN_UNTIL": "07:30"})["WIND_DOWN_UNTIL"], "07:30")
        v = self.load({"WIND_DOWN_AT": ""})
        self.assertEqual(v["WIND_DOWN_AT"], "")
        self.assertEqual(v["GROUP_NAME"], "projects")


class ScanStateFile(unittest.TestCase):
    def run_scan(self, env, module="scan"):
        out = subprocess.run([sys.executable, "-c", f"import {module}; print({module}.STATE_FILE)"],
                             cwd=ROOT, env={"PATH": os.environ["PATH"], **env},
                             capture_output=True, text=True, check=True)
        return out.stdout.strip()

    def test_state_file_follows_the_state_dir(self):
        self.assertEqual(self.run_scan({"HOME": "/home/nobody",
                                        "OCTOPILOT_STATE_DIR": "/tmp/octo-scratch"}),
                         "/tmp/octo-scratch/state.json")

    def test_state_file_defaults_to_the_xdg_state_dir(self):
        self.assertEqual(self.run_scan({"HOME": "/home/nobody"}),
                         "/home/nobody/.local/state/octopilot/state.json")

    def test_state_file_honours_xdg_state_home(self):
        self.assertEqual(self.run_scan({"HOME": "/home/nobody", "XDG_STATE_HOME": "/xdg/state"}),
                         "/xdg/state/octopilot/state.json")

    def test_empty_xdg_state_home_counts_as_unset(self):
        self.assertEqual(self.run_scan({"HOME": "/home/nobody", "XDG_STATE_HOME": ""}),
                         "/home/nobody/.local/state/octopilot/state.json")

    @unittest.skipIf(importlib.util.find_spec("rich") is None, "the dashboard needs rich")
    def test_dashboard_state_file_follows_the_same_defaults(self):
        self.assertEqual(self.run_scan({"HOME": "/home/nobody"}, "dashboard"),
                         "/home/nobody/.local/state/octopilot/state.json")
        self.assertEqual(self.run_scan({"HOME": "/home/nobody", "XDG_STATE_HOME": "/xdg/state"},
                                       "dashboard"),
                         "/xdg/state/octopilot/state.json")
        self.assertEqual(self.run_scan({"HOME": "/home/nobody", "XDG_STATE_HOME": "",
                                        "OCTOPILOT_STATE_DIR": "/tmp/octo-scratch"}, "dashboard"),
                         "/tmp/octo-scratch/state.json")


if __name__ == "__main__":
    unittest.main()
