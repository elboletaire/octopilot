"""The engine a running dashboard starts reads config.sh as it is then."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import fake  # noqa: F401  (sets the scratch environment)

try:
    import dashboard
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRINT_CONFIG = """import os
print(os.environ["MODEL_WORK"], os.environ["MAX_ACTIVE"], os.environ["STATE_FILE"])
"""


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class LiveConfigTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="live-config-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        for name in ("config.sh", "group-name.sh", "scan.sh"):
            shutil.copy(os.path.join(ROOT, name), self.dir)
        with open(os.path.join(self.dir, "scan.py"), "w") as fh:
            fh.write(PRINT_CONFIG)
        self.state = os.path.join(self.dir, "state")

    def started_env(self, **extra):
        """The environment dashboard.sh hands to dashboard.py."""
        env = {"PATH": os.environ["PATH"], "HOME": self.dir,
               "OCTOPILOT_STATE_DIR": self.state, **extra}
        script = ('set -a; source "$1/config.sh"; set +a; '
                  'python3 -c "import json, os; print(json.dumps(dict(os.environ)))"')
        out = subprocess.run(["bash", "-c", script, "_", self.dir], env=env,
                             capture_output=True, text=True, check=True).stdout
        return json.loads(out)

    def edit_model(self):
        path = os.path.join(self.dir, "config.sh")
        with open(path) as fh:
            lines = ["MODEL_WORK=claude-next\n" if line.startswith("MODEL_WORK=") else line
                     for line in fh]
        with open(path, "w") as fh:
            fh.writelines(lines)

    def scan(self, env):
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(dashboard, "DIR", self.dir):
            code, out, err = dashboard.scan_sh("tick")
        self.assertEqual(code, 0, err)
        return out.split()

    def test_an_edited_config_reaches_the_next_scan(self):
        env = self.started_env()
        self.edit_model()
        model, _, state_file = self.scan(env)
        self.assertEqual(model, "claude-next")
        self.assertEqual(state_file, os.path.join(self.state, "state.json"))

    def test_a_value_given_in_the_environment_still_wins(self):
        env = self.started_env(MODEL_WORK="claude-mine", MAX_ACTIVE="2")
        self.edit_model()
        self.assertEqual(self.scan(env)[:2], ["claude-mine", "2"])


if __name__ == "__main__":
    unittest.main()
