"""layout-plan and layout-done: open-gui.sh's layout.json with the live facts, and the
removal of layout-pending. Reuses test_host_space's fake herdr-core and hc; nothing
reaches herdr, hc or herdr-app."""
import contextlib
import io
import json
import os
import unittest
from unittest import mock

from tests import test_host_space
import scan

HEADLESS, CODE, PROMPTER = scan.HEADLESS_AGENT, scan.CODE_AGENT, scan.PROMPTER_AGENT


def tab(tab_id, name, *terminals):
    """A herdr-app tab with one terminal pane per address."""
    return {"id": tab_id, "name": name, "root": {"type": "row", "children": [
        {"type": "block", "id": f"pane-{t}", "title": None,
         "content": {"terminal": t}} for t in terminals]}}


class LayoutPlanTest(test_host_space.HostSpaceTest):
    def setUp(self):
        super().setUp()
        self.layout_file = os.path.join(self.legacy, "layout.json")
        self.pending_file = os.path.join(self.legacy, "layout-pending")
        mock.patch.object(scan, "LAYOUT_FILE", self.layout_file).start()
        mock.patch.object(scan, "LAYOUT_PENDING_FILE", self.pending_file).start()
        mock.patch.object(scan, "SETTLE_WORKER_TABS", True).start()

    def write(self, path, value):
        with open(path, "w") as fh:
            json.dump(value, fh)

    def layout(self, **extra):
        self.write(self.layout_file, {"version": 1, "space": "sp1", "label": "vocdoni",
                                      "tabs": {"main": "OCTOPILOT", "engine": "engine",
                                               "code": None},
                                      "panes": {}, "mods": {}, "kitchen_px": 300,
                                      "hide_engine": True, "settle_worker_tabs": True,
                                      **extra})

    def run_plan(self, state=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = scan.dispatch("layout-plan", ["layout-plan"], state or {})
        return code, out.getvalue(), err.getvalue()

    def gui_space(self, *tabs):
        self.spaces.append({"id": "sp1", "name": "vocdoni", "folder": self.this,
                            "tabs": list(tabs)})

    def anchored_space(self, *tabs):
        """The space with a headless engine in tb1, which is how a space is found."""
        self.gui_space(tab("tb1", "OCTOPILOT", "t1"), *tabs)
        self.terminal("t1", HEADLESS, **{"herdr.space": "sp1", "herdr.tab": "tb1",
                                         "octopilot.agent": HEADLESS})

    def worker(self, address, agent, **labels):
        """A worker terminal: its labels carry no octopilot.dir (spawn_tab's do not)."""
        self.terms[address] = (agent, {"octopilot.agent": agent, **labels})


class LayoutPlanOutputTest(LayoutPlanTest):
    def test_a_missing_layout_is_an_error(self):
        code, out, err = self.run_plan()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("open-gui.sh", err)

    def test_an_unreadable_layout_is_an_error(self):
        with open(self.layout_file, "w") as fh:
            fh.write("{not json")
        code, out, _ = self.run_plan()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")

    def test_herdr_core_silent_is_an_error(self):
        self.layout()
        with mock.patch.object(scan.HC, "spaces", return_value=None):
            code, out, err = self.run_plan()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("herdr-core did not answer", err)

    def test_prints_the_layout_with_the_live_facts(self):
        self.layout()
        self.gui_space(tab("tb1", "OCTOPILOT", "t1", "t3"),
                       tab("tb2", "Octopilot (code changes)", "t2"),
                       tab("tb3", "ap-repo-7", "t4"))
        self.terminal("t1", HEADLESS, **{"herdr.space": "sp1", "herdr.tab": "tb1",
                                         "octopilot.agent": HEADLESS})
        self.terminal("t2", CODE, **{"herdr.space": "sp1", "herdr.tab": "tb2",
                                     "octopilot.agent": CODE})
        self.terminal("t3", PROMPTER, **{"herdr.space": "sp1", "herdr.tab": "tb1",
                                         "octopilot.agent": PROMPTER})
        self.worker("t4", "ap-repo-7", **{"herdr.space": "sp1", "herdr.tab": "tb3"})
        code, out, _ = self.run_plan()
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertEqual(plan["space"], "sp1")
        self.assertEqual(plan["label"], "vocdoni")
        self.assertEqual(plan["live_space"], "sp1")
        self.assertFalse(plan["pending"])
        self.assertEqual(plan["terminals"],
                         {"headless": "t1", "prompter": "t3", "code": "t2"})
        self.assertEqual(plan["code_tab"], "tb2")
        self.assertEqual(plan["engine_tab"], "tb1")
        self.assertEqual(plan["worker_tabs"], [
            {"tab": "tb3", "name": "ap-repo-7", "agent": "ap-repo-7", "label": "ap-repo-7"}])
        self.assertTrue(plan["settle_worker_tabs"])
        self.assertIsNone(plan["layout_pending"])

    def test_a_numbered_worker_tab_takes_its_items_title(self):
        self.layout()
        self.anchored_space(tab("tb3", "7", "t4"))
        self.worker("t4", "ap-repo-7", **{"herdr.space": "sp1", "herdr.tab": "tb3"})
        state = {"items": {"repo#7": {"session": "tb3", "agent": "ap-repo-7",
                                      "title": "Fix the thing"}}}
        _, out, _ = self.run_plan(state)
        [worker] = json.loads(out)["worker_tabs"]
        self.assertEqual(worker["name"], "7")
        self.assertEqual(worker["label"], "Fix the thing")

    def test_a_worker_tab_with_no_name_takes_its_items_title(self):
        self.layout()
        self.anchored_space(tab("tb3", None, "t4"))
        self.worker("t4", "ap-repo-7", **{"herdr.space": "sp1", "herdr.tab": "tb3"})
        state = {"items": {"repo#7": {"session": "tb3", "agent": "ap-repo-7",
                                      "title": "Fix the thing"}}}
        _, out, _ = self.run_plan(state)
        [worker] = json.loads(out)["worker_tabs"]
        self.assertIsNone(worker["name"])
        self.assertEqual(worker["label"], "Fix the thing")

    def test_a_pending_space_is_flagged(self):
        self.layout()
        self.terminal("t1", HEADLESS, **{"herdr.space": "sp1"})
        with mock.patch.object(scan.HC, "spaces", return_value=[
                {"id": "sp1", "name": None, "folder": None, "pending": True, "tabs": []}]):
            code, out, _ = self.run_plan()
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertTrue(plan["pending"])
        self.assertEqual(plan["live_space"], "sp1")

    def test_no_space_and_no_agents_is_still_a_plan(self):
        self.layout()
        code, out, _ = self.run_plan()
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertIsNone(plan["live_space"])
        self.assertFalse(plan["pending"])
        self.assertEqual(plan["terminals"],
                         {"headless": None, "prompter": None, "code": None})
        self.assertIsNone(plan["code_tab"])
        self.assertIsNone(plan["engine_tab"])
        self.assertEqual(plan["worker_tabs"], [])

    def test_a_parked_engine_or_code_tab_that_is_gone_is_not_planned(self):
        # terminal.park keeps the herdr.tab label of a parked terminal: its tab may be closed since.
        self.layout()
        self.gui_space(tab("tb3", "ap-repo-7", "t4"))
        self.terminal("t1", HEADLESS, **{"octopilot.space": "sp1", "herdr.tab": "tb1",
                                         "octopilot.agent": HEADLESS})
        self.terminal("t2", CODE, **{"octopilot.space": "sp1", "herdr.tab": "tb2",
                                     "octopilot.agent": CODE})
        _, out, _ = self.run_plan()
        plan = json.loads(out)
        self.assertEqual(plan["terminals"]["headless"], "t1")
        self.assertIsNone(plan["engine_tab"])
        self.assertIsNone(plan["code_tab"])

    def test_another_groups_code_agent_is_not_planned(self):
        self.layout()
        self.gui_space(tab("tb2", "Octopilot (code changes)", "t2"))
        self.terminal("t2", CODE, **{"herdr.space": "sp1", "herdr.tab": "tb2",
                                     "octopilot.state": os.path.join(self.legacy, "..", "other")})
        _, out, _ = self.run_plan()
        plan = json.loads(out)
        self.assertIsNone(plan["terminals"]["code"])
        self.assertIsNone(plan["code_tab"])

    def test_a_terminal_with_octopilot_dir_is_no_worker(self):
        self.layout()
        self.anchored_space(tab("tb3", "ap-repo-7", "t4"))
        self.terminal("t4", "ap-repo-7", **{"herdr.space": "sp1", "herdr.tab": "tb3"})
        _, out, _ = self.run_plan()
        self.assertEqual(json.loads(out)["worker_tabs"], [])

    def test_the_settle_setting_is_read_at_use(self):
        self.layout()
        with mock.patch.object(scan, "SETTLE_WORKER_TABS", False):
            _, out, _ = self.run_plan()
        self.assertFalse(json.loads(out)["settle_worker_tabs"])

    def test_the_layout_pending_file_is_included(self):
        self.layout()
        pending = {"space": "sp1", "steps": ["name_space", "main_tab"]}
        self.write(self.pending_file, pending)
        _, out, _ = self.run_plan()
        self.assertEqual(json.loads(out)["layout_pending"], pending)


class LayoutDoneTest(LayoutPlanTest):
    def test_removes_the_pending_file(self):
        self.write(self.pending_file, {"space": "sp1", "steps": []})
        self.assertEqual(scan.dispatch("layout-done", ["layout-done"], {}), 0)
        self.assertFalse(os.path.exists(self.pending_file))

    def test_no_error_when_the_file_is_absent(self):
        self.assertEqual(scan.dispatch("layout-done", ["layout-done"], {}), 0)
        self.assertFalse(os.path.exists(self.pending_file))

    def test_layout_done_and_layout_plan_are_read_only(self):
        self.assertIn("layout-plan", scan.READ_ONLY)
        self.assertIn("layout-done", scan.READ_ONLY)


if __name__ == "__main__":
    unittest.main()
