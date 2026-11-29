"""HC.find picks a terminal of this checkout, or an unlabelled one, never another
checkout's (open-gui.sh labels each agent with its octopilot.dir)."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests import SCRATCH
import scan


class HcFindSetup:
    """The fake hc and this checkout, shared by the tests below."""
    def setUp(self):
        folder = tempfile.mkdtemp(prefix="find-", dir=SCRATCH)
        self.addCleanup(shutil.rmtree, folder, True)
        self.this = os.path.join(folder, "this")
        self.other = os.path.join(folder, "other")
        os.makedirs(self.this)
        os.makedirs(self.other)
        # A symlink to this checkout's dir is still this checkout.
        self.link = os.path.join(folder, "link")
        os.symlink(self.this, self.link)
        self.labels = {}
        self.foreground = {}   # terminal -> the program in its foreground (claude)
        self.listed = []
        # This process runs the legacy state dir, which a symlink also names.
        self.legacy = os.path.join(folder, "legacy")
        self.legacy_link = os.path.join(folder, "legacy-link")
        os.makedirs(self.legacy)
        os.symlink(self.legacy, self.legacy_link)
        self.group_a = os.path.join(folder, "groups", "a")
        self.group_b = os.path.join(folder, "groups", "b")
        mock.patch.object(scan, "OCTOPILOT_DIR", self.this).start()
        mock.patch.object(scan, "LEGACY_STATE_DIR", self.legacy).start()
        self.use_state(self.legacy)
        mock.patch.object(scan, "hc", side_effect=self.fake_hc).start()
        self.addCleanup(mock.patch.stopall)

    def use_state(self, state_dir):
        mock.patch.object(scan, "STATE_FILE", os.path.join(state_dir, "state.json")).start()

    def fake_hc(self, args, timeout=60):
        if args[:2] == ["ls", "--json"]:
            return 0, {"terminals": [{"address": a} for a in self.listed]}, ""
        if args[0] == "get":
            info = self.labels.get(args[1])
            if info is None:
                return 1, {"error": {"kind": "not_found"}}, "terminal not found"
            name = self.foreground.get(args[1], "claude")
            return 0, {"labels": info, "foreground": {"name": name}}, ""
        raise AssertionError(f"unexpected hc call {args}")


class HcFindTest(HcFindSetup, unittest.TestCase):
    def test_prefers_this_checkouts_terminal_over_an_unlabelled_one(self):
        self.listed = ["t3", "t2", "t1"]
        self.labels = {"t1": {"octopilot.dir": self.this},
                       "t2": {"octopilot.dir": self.other},
                       "t3": {}}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t1")

    def test_a_symlinked_dir_label_is_this_checkout(self):
        self.listed = ["t1"]
        self.labels = {"t1": {"octopilot.dir": self.link}}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t1")

    def test_takes_an_unlabelled_terminal_when_no_checkout_matches(self):
        self.listed = ["t2", "t3"]
        self.labels = {"t2": {"octopilot.dir": self.other},
                       "t3": {"octopilot.dir": ""}}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t3")

    def test_never_picks_another_checkouts_terminal(self):
        self.listed = ["t2"]
        self.labels = {"t2": {"octopilot.dir": self.other}}
        self.assertIsNone(scan.HC.find("octopilot"))

    def test_a_failed_get_is_skipped_not_taken_as_unlabelled(self):
        # t1's error reply has no labels: it must not pass for a worker's terminal.
        self.listed = ["t1", "t2"]
        self.labels = {"t2": {}}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t2")

    def test_none_when_every_get_fails(self):
        self.listed = ["t1"]
        self.assertIsNone(scan.HC.find("octopilot"))

    def test_an_agent_beats_a_bare_shell_with_the_same_label(self):
        # A shell left by a failed end keeps the label: the agent is the worker.
        self.listed = ["t1", "t2"]
        self.labels = {"t1": {"octopilot.dir": self.this},
                       "t2": {"octopilot.dir": self.this}}
        self.foreground = {"t1": "zsh"}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t2")

    def test_an_unlabelled_agent_beats_this_checkouts_bare_shell(self):
        self.listed = ["t1", "t2"]
        self.labels = {"t1": {"octopilot.dir": self.this}, "t2": {}}
        self.foreground = {"t1": "bash"}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t2")

    def test_a_bare_shell_is_found_when_nothing_else_is(self):
        self.listed = ["t1", "t2"]
        self.labels = {"t1": {"octopilot.dir": self.other},
                       "t2": {"octopilot.dir": self.this}}
        self.foreground = {"t1": "zsh", "t2": "zsh"}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t2")

    def test_none_when_nothing_is_listed(self):
        self.assertIsNone(scan.HC.find("octopilot"))


class GroupsTest(HcFindSetup, unittest.TestCase):
    """Two groups run from this checkout: each finds only its own launcher terminal."""

    def test_a_group_does_not_find_the_other_groups_terminal(self):
        self.use_state(self.group_a)
        self.listed = ["t1"]
        self.labels = {"t1": {"octopilot.dir": self.this,
                              "octopilot.state": self.group_b}}
        self.assertIsNone(scan.HC.find("octopilot"))

    def test_a_group_finds_its_own_terminal(self):
        self.use_state(self.group_a)
        self.listed = ["t1", "t2"]
        self.labels = {"t1": {"octopilot.dir": self.this,
                              "octopilot.state": self.group_b},
                       "t2": {"octopilot.dir": self.this,
                              "octopilot.state": self.group_a}}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t2")

    def test_the_state_label_is_compared_by_realpath(self):
        self.use_state(self.legacy)
        self.listed = ["t1"]
        self.labels = {"t1": {"octopilot.dir": self.this,
                              "octopilot.state": self.legacy_link}}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t1")

    def test_an_unlabelled_terminal_is_the_legacy_dirs(self):
        self.use_state(self.legacy)
        self.listed = ["t1"]
        self.labels = {"t1": {"octopilot.dir": self.this}}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t1")

    def test_an_unlabelled_terminal_is_found_through_a_symlinked_legacy_dir(self):
        self.use_state(self.legacy_link)
        self.listed = ["t1"]
        self.labels = {"t1": {"octopilot.dir": self.this}}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t1")

    def test_an_unlabelled_terminal_is_not_taken_by_a_group(self):
        self.use_state(self.group_a)
        self.listed = ["t1"]
        self.labels = {"t1": {"octopilot.dir": self.this}}
        self.assertIsNone(scan.HC.find("octopilot"))

    def test_an_unlabelled_terminal_is_not_the_legacy_dirs_when_a_group_runs(self):
        self.use_state(self.group_b)
        self.listed = ["t1", "t2"]
        self.labels = {"t1": {"octopilot.dir": self.this},
                       "t2": {"octopilot.dir": self.this, "octopilot.state": self.group_b}}
        self.assertEqual(scan.HC.find("octopilot"), "hc:t2")

    def test_any_group_finds_the_other_groups_terminal(self):
        self.use_state(self.group_a)
        self.listed = ["t1"]
        self.labels = {"t1": {"octopilot.dir": self.this,
                              "octopilot.state": self.group_b}}
        self.assertEqual(scan.HC.find("octopilot", any_group=True), "hc:t1")

    def test_any_group_still_never_picks_another_checkouts_terminal(self):
        self.use_state(self.group_a)
        self.listed = ["t1"]
        self.labels = {"t1": {"octopilot.dir": self.other,
                              "octopilot.state": self.group_a}}
        self.assertIsNone(scan.HC.find("octopilot", any_group=True))

    def test_any_group_prefers_this_groups_live_terminal_listed_last(self):
        self.use_state(self.group_a)
        self.listed = ["t1", "t2"]
        self.labels = {"t1": {"octopilot.dir": self.this,
                              "octopilot.state": self.group_b},
                       "t2": {"octopilot.dir": self.this,
                              "octopilot.state": self.group_a}}
        self.assertEqual(scan.HC.find("octopilot", any_group=True), "hc:t2")

    def test_any_group_takes_another_groups_live_terminal_over_an_unlabelled_one(self):
        self.use_state(self.group_a)
        self.listed = ["t1", "t2"]
        self.labels = {"t1": {"octopilot.dir": self.this,
                              "octopilot.state": self.group_b},
                       "t2": {}}
        self.assertEqual(scan.HC.find("octopilot", any_group=True), "hc:t1")

    def test_send_code_delivers_to_the_code_agent_of_another_group(self):
        self.use_state(self.group_a)
        self.listed = ["t1"]
        self.labels = {"t1": {"octopilot.agent": scan.CODE_AGENT,
                              "octopilot.dir": self.this,
                              "octopilot.state": self.group_b}}
        with mock.patch.object(scan, "OCTOPILOT_BACKEND", "hc"), \
                mock.patch.object(scan, "send_to", return_value=(True, "")) as send, \
                mock.patch.object(scan, "save"), mock.patch.object(scan, "log_event"):
            scan.send_code({}, "fix it")
        send.assert_called_once_with("hc:t1", "fix it")


if __name__ == "__main__":
    unittest.main()
