"""The repos whose open PRs a scan lists for the STALE note: only those with an old
worktree session that octopilot does not track."""
import time
import unittest

from tests import fake
import scan

REPO, QUIET = "o/r", "o/quiet"
REG = {REPO: {"path": "/src/r", "base": "main"}, QUIET: {"path": "/src/quiet", "base": "main"}}
SESSION = {"id": "s1", "path": "/src/r/.worktrees/x",
           "worktree": {"main_repo_path": "/src/r", "branch": "feat/x"}}


class StaleHeadsTest(unittest.TestCase):
    def scan(self, hours, heads=(), items=None):
        committed = int(time.time()) - hours * 3600
        with fake.fake_world(build_registry=REG, all_sessions=([SESSION], set(), set()),
                             open_heads=list(heads), sh=(0, str(committed), "")) as world:
            state = dict(scan.load(), registry=REG, items=items or {})
            rows = scan.scan(state)[0]
        return ([args for args, _ in world.named("open_heads")],
                [k for kind, k, _ in rows if kind == "STALE"])

    def test_a_recent_session_costs_no_call(self):
        self.assertEqual(self.scan(1), ([], []))

    def test_an_old_session_reads_only_its_own_repo(self):
        self.assertEqual(self.scan(scan.STALE_HOURS + 1), ([(REPO,)], [REPO]))

    def test_an_old_session_with_an_open_pr_is_not_stale(self):
        self.assertEqual(self.scan(scan.STALE_HOURS + 1, ["feat/x"]), ([(REPO,)], []))


if __name__ == "__main__":
    unittest.main()
