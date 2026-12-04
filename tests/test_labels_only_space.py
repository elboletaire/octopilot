"""A windowless space: the live terminals labelled herdr.space and herdr.tab are its
tabs even when herdr-core's document lists nothing of them. Nothing reaches hc or
herdr-core: their calls are faked."""
import contextlib
import io
import json
import unittest
from unittest import mock

from tests import SCRATCH  # noqa: F401  (imports the scratch state before scan)
from tests import fake
from tests.test_rerequest import new_state
import scan


class LabelsOnlySpaceTest(unittest.TestCase):
    def setUp(self):
        self.doc = {"spaces": []}  # herdr-core's herdr-app document, value of doc.get
        self.terminals = []        # hc ls --json
        self.labels = {}           # hc get: terminal -> labels
        self.hc_calls = []
        # cli, not hc, is faked: the real hc() runs, and its cache rules with it.
        mock.patch.object(scan, "hc_rpc", side_effect=self.fake_rpc).start()
        mock.patch.object(scan, "cli", side_effect=self.fake_cli).start()
        self.addCleanup(mock.patch.stopall)

    def fake_rpc(self, method, params, timeout=10):
        if method == "doc.get" and params == {"name": "herdr-app"}:
            return {"value": self.doc}
        raise AssertionError(f"unexpected rpc {method} {params}")

    def fake_cli(self, args, timeout=60):
        if args[0] == "herdr-app":
            return 0, {}, ""
        if args[0] != "hc":
            raise AssertionError(f"unexpected call {args}")
        return self.fake_hc(args[1:], timeout)

    def fake_hc(self, args, timeout=60):
        self.hc_calls.append(args)
        if args[0] == "ls":
            # Labelled listings (own_labels, labelled_terminals) match nothing here.
            return 0, {"terminals": [] if "--label" in args else self.terminals}, ""
        if args[0] == "get":
            if args[1] not in self.labels:
                return 1, {"error": {"kind": "not_found"}}, "terminal not found"
            return 0, {"labels": self.labels[args[1]]}, ""
        if args[0] == "kill":
            return 0, {}, ""
        raise AssertionError(f"unexpected hc call {args}")

    def gets(self, address):
        """How many times hc get read the labels of address."""
        return self.hc_calls.count(["get", address, "--json"])

    def live(self, **labels):
        """Live terminals t1, t2... each with the labels given as {address: labels}."""
        self.terminals = [{"address": a, "agent": "claude-code"} for a in labels]
        self.labels = dict(labels)

    def ids(self, spaces):
        return [(s["id"], s.get("pending", False), [t["id"] for t in s["tabs"]])
                for s in spaces]

    def test_an_empty_document_with_no_terminal_has_no_space(self):
        self.assertEqual(scan.HC.spaces(), [])

    def test_a_null_document_with_no_terminal_has_no_space(self):
        self.doc = None
        self.assertEqual(scan.HC.spaces(), [])

    def test_no_result_from_the_core_is_none(self):
        with mock.patch.object(scan, "hc_rpc", return_value=None):
            self.assertIsNone(scan.HC.spaces())
            self.assertIsNone(scan.core_layout())

    def test_hc_not_answering_is_none_even_with_an_empty_document(self):
        with mock.patch.object(scan, "hc", return_value=(1, None, "hc down")):
            self.assertIsNone(scan.HC.spaces())

    def test_labelled_terminals_make_a_pending_space_with_pane_none(self):
        self.doc = None
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"},
                  t2={"herdr.space": "sp1", "herdr.tab": "tb2"})
        spaces = scan.HC.spaces()
        self.assertEqual(self.ids(spaces), [("sp1", True, ["tb1", "tb2"])])
        self.assertIsNone(spaces[0]["name"])
        self.assertIsNone(spaces[0]["folder"])
        self.assertEqual(spaces[0]["tabs"][0]["terminals"],
                         [{"terminal": "t1", "pane": None, "name": None}])

    def test_a_labels_only_space_beside_a_listed_one_is_open_too(self):
        self.doc = {"spaces": [{"id": "sp0", "name": "Octopilot", "folder": "/f",
                                "tabs": []}]}
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"})
        self.assertEqual(self.ids(scan.HC.spaces()), [("sp1", True, ["tb1"])])

    def test_a_labelled_tab_of_a_listed_space_joins_it_unpended(self):
        self.doc = {"spaces": [{"id": "sp1", "name": "Octopilot", "folder": "/f",
                                "tabs": [{"id": "tb1", "name": "OCTOPILOT", "root": {
                                    "type": "block", "id": "p1",
                                    "content": {"terminal": "t1"}}}]}]}
        self.live(t1={}, t2={"herdr.space": "sp1", "herdr.tab": "tb2"})
        spaces = scan.HC.spaces()
        self.assertEqual(self.ids(spaces), [("sp1", False, ["tb1", "tb2"])])
        self.assertEqual(spaces[0]["name"], "Octopilot")

    def test_a_labelled_terminal_of_a_listed_tab_is_not_added_twice(self):
        self.doc = {"spaces": [{"id": "sp1", "name": "O", "folder": "/f", "tabs": [{
            "id": "tb1", "name": "T", "root": {"type": "block", "id": "p1",
                                               "content": {"terminal": "t1"}}}]}]}
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"})
        spaces = scan.HC.spaces()
        self.assertEqual(len(spaces[0]["tabs"][0]["terminals"]), 1)

    def test_every_terminal_of_a_labelled_tab_is_kept(self):
        self.doc = None
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"},
                  t2={"herdr.space": "sp1", "herdr.tab": "tb1"})
        spaces = scan.HC.spaces()
        self.assertEqual(self.ids(spaces), [("sp1", True, ["tb1"])])
        self.assertEqual([t["terminal"] for t in spaces[0]["tabs"][0]["terminals"]],
                         ["t1", "t2"])

    def test_spaces_read_each_terminals_labels_once_within_a_scope(self):
        self.doc = None
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"})
        with scan.label_scope():
            for _ in range(3):
                scan.HC.spaces()
            self.assertEqual(self.gets("t1"), 1)
        self.assertIsNone(scan.LABEL_CACHE)

    def test_a_failed_label_read_is_read_again_within_a_scope(self):
        # A transient hc failure must not hide the tab for the rest of the tick.
        self.doc = None
        self.terminals = [{"address": "t1", "agent": "claude-code"}]
        with scan.label_scope():
            self.assertEqual(scan.HC.spaces(), [])
            self.labels = {"t1": {"herdr.space": "sp1", "herdr.tab": "tb1"}}
            self.assertEqual(self.ids(scan.HC.spaces()), [("sp1", True, ["tb1"])])
        self.assertEqual(self.gets("t1"), 2)

    def test_without_a_scope_every_call_reads_the_labels(self):
        self.doc = None
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"})
        scan.HC.spaces()
        scan.HC.spaces()
        self.assertEqual(self.gets("t1"), 2)

    def test_a_run_kill_or_herdr_app_call_drops_the_labels_read(self):
        self.doc = None
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"})
        with scan.label_scope():
            scan.HC.spaces()
            scan.hc(["kill", "t9"])
            scan.HC.spaces()
            scan.app_do("tab.new", [])
            scan.HC.spaces()
        self.assertEqual(self.gets("t1"), 3)

    def test_a_tick_reads_each_terminals_labels_once(self):
        self.doc = None
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"})

        def listing(*args, **kwargs):
            for _ in range(3):
                scan.HC.spaces()  # octopilot_closed and friends ask again
            return [], {"hc"}, set()
        with mock.patch.object(scan, "OCTOPILOT_BACKEND", "hc"), \
                fake.fake_world(all_sessions=listing):
            scan.save(new_state())
            with contextlib.redirect_stdout(io.StringIO()):
                scan.tick(["tick", "--quiet"])
        self.assertEqual(self.gets("t1"), 1)

    def test_parked_terminals_without_herdr_space_add_no_space(self):
        self.doc = None
        self.live(t1={"herdr.tab": "tb1", "octopilot.space": "sp1"})
        self.assertEqual(scan.HC.spaces(), [])

    def test_hidden_engine_terminals_add_no_space(self):
        self.doc = None
        self.live(t1={"octopilot.space": "sp1"}, t2={"octopilot.agent": "engine"})
        self.assertEqual(scan.HC.spaces(), [])

    def test_a_remote_terminal_is_ignored(self):
        self.doc = None
        self.live(**{"m1/t1": {"herdr.space": "sp1", "herdr.tab": "tb1"}})
        self.assertEqual(scan.HC.spaces(), [])

    def test_core_layout_pending_marks_only_the_labels_only_space(self):
        self.doc = {"spaces": [{"id": "sp0", "name": "O", "folder": "/f", "tabs": []}]}
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"})
        layout = scan.core_layout(pending=True)
        self.assertEqual([(s["id"], s.get("pending", False)) for s in layout],
                         [("sp0", False), ("sp1", True)])
        self.assertEqual(scan.core_layout(), self.doc["spaces"])

    def test_core_layout_pending_of_a_null_document_is_the_pending_spaces(self):
        self.doc = None
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"})
        self.assertEqual([s["id"] for s in scan.core_layout(pending=True)], ["sp1"])
        self.assertEqual(scan.core_layout(), [])

    def test_the_core_layout_command_adds_the_pending_spaces_with_the_flag_only(self):
        self.doc = None
        self.live(t1={"herdr.space": "sp1", "herdr.tab": "tb1"})
        for args, want in ((["core-layout"], []), (["core-layout", "--pending"], ["sp1"])):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                scan.dispatch("core-layout", args, {})
            self.assertEqual([s["id"] for s in json.loads(out.getvalue())], want)

    def test_a_dead_labelled_tab_is_not_open(self):
        self.doc = None
        self.terminals = []
        self.labels = {"t1": {"herdr.space": "sp1", "herdr.tab": "tb1"}}
        self.assertEqual(scan.HC.spaces(), [])


if __name__ == "__main__":
    unittest.main()
