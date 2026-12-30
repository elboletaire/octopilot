"""An epic's own chat in scan.py: its name, its start on hc and herdr, finding it again, the
plan the user reads (epic-plan), epic-show, the close hooks, and a chat pane never being a
worker. Fakes only: every terminal and herdr call is patched, the state is a scratch file."""
import contextlib
import copy
import io
import json
import os
import unittest
from unittest import mock

from tests import fake
import epic
import scan

KEY = "octo/app!1861"
NAME = "chat-app-1861"
SESSION = "5b0e2b8e-7d3c-4a3b-9c55-2f1f0d7e8a11"
REKEYED = "octo/app#1861"


def child(cid, state, key=None, **extra):
    return dict({"id": cid, "repo": "octo/app", "title": cid.title(), "summary": f"does {cid}",
                 "state": state, "key": key, "pr": None, "seen": None, "error": None, "at": 1,
                 "removed": False}, **extra)


def epic_item(*children, **item):
    rec = epic.new_record("Memberbase 2.0")
    rec["rev"] = 2
    rec["children"] = list(children)
    return dict({"epic": rec}, **item)


class ChatTestCase(unittest.TestCase):
    """A fake world with the state saved in it, and the terminal and herdr calls patched."""

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.world = self.stack.enter_context(fake.fake_world())
        self.running = {}  # the hc terminals an agent name is found in: name -> "hc:<t>"
        self.herdr_calls = []
        self.state = copy.deepcopy(scan.EMPTY)
        self.state["items"] = {KEY: epic_item(child("auth", "proposed"),
                                              child("ui", "proposed"))}

    def patch(self, obj, name, *args, **kwargs):
        return self.stack.enter_context(mock.patch.object(obj, name, *args, **kwargs))

    def use_hc(self):
        self.patch(scan, "OCTOPILOT_BACKEND", "hc")
        self.patch(scan, "plugin_settings", return_value=None)
        self.patch(scan.HC, "find", side_effect=lambda name, any_group=False: self.running.get(name))
        self.patch(scan, "terminal_info", return_value=None)
        self.patch(scan, "session_live", return_value=False)
        self.patch(scan, "transcript_file", return_value=None)
        self.patch(scan, "terminal_state", return_value="busy")
        self.patch(scan, "end_terminal", return_value=(0, ""))
        self.patch(scan, "octopilot_space", return_value=None)
        self.hc_start = self.patch(scan, "hc_start", return_value="t9")

    def use_herdr(self, answers=None):
        self.patch(scan, "OCTOPILOT_BACKEND", "herdr")
        self.patch(scan, "octopilot_workspace", return_value="w1")
        answers = {("agent", "get"): (1, {}, "not found"), **(answers or {})}

        def fake_herdr(args, timeout=60):
            self.herdr_calls.append(list(args))
            answer = answers.get(tuple(args[:2]), (0, {}, ""))
            if isinstance(answer, list):  # one answer per call, the last one repeated
                return answer.pop(0) if len(answer) > 1 else answer[0]
            return answer
        self.patch(scan, "herdr", side_effect=fake_herdr)

    def save(self):
        scan.save(self.state)

    def chat(self):
        return scan.load()["items"][KEY]["epic"].get("chat") or {}


class NameTest(unittest.TestCase):
    def test_the_name_is_the_repo_and_the_number(self):
        self.assertEqual(scan.epic_chat_name("vocdoni/vocdoni-integrator-sdk!137"),
                         "chat-vocdoni-integrator-sdk-137")

    def test_a_long_repo_is_cut_to_herdr_s_limit_and_keeps_the_number(self):
        name = scan.epic_chat_name("vocdoni/" + "x" * 60 + "!137")
        self.assertEqual(len(name), scan.CHAT_NAME_MAX)
        self.assertTrue(name.startswith("chat-") and name.endswith("-137"))

    def test_it_never_starts_like_a_worker(self):
        self.assertFalse(scan.epic_chat_name(KEY).startswith("ap-"))


class StartHcTest(ChatTestCase):
    def setUp(self):
        super().setUp()
        self.use_hc()
        self.save()

    def argv(self):
        return self.hc_start.call_args[0][0]

    def test_a_new_chat_gets_the_epic_and_the_opening_command_and_no_key(self):
        self.assertEqual(scan.epic_chat_ensure(KEY)["target"], "hc:t9")
        argv = self.argv()
        self.assertIn(f"OCTOPILOT_EPIC={KEY}", argv)
        self.assertEqual(argv[:3], ["env", "-u", "OCTOPILOT_KEY"])
        self.assertFalse([a for a in argv if a.startswith("OCTOPILOT_KEY=")])
        self.assertEqual(argv[-1], scan.EPIC_CHAT_COMMAND)
        self.assertIn("--session-id", argv)

    def test_the_labels_name_the_chat_and_its_epic_and_session(self):
        scan.epic_chat_ensure(KEY)
        labels = self.hc_start.call_args[0][2]
        self.assertEqual(set(labels), {"octopilot.agent", "octopilot.epic", "octopilot.dir",
                                       "octopilot.state", "octopilot.session"})
        self.assertEqual(labels["octopilot.agent"], NAME)
        self.assertEqual(labels["octopilot.epic"], KEY)
        self.assertEqual(labels["octopilot.dir"], scan.OCTOPILOT_DIR)
        self.assertEqual(labels["octopilot.session"], self.chat()["session"])
        self.assertEqual(self.chat()["agent"], NAME)

    def test_a_known_octopilot_space_is_labelled_on_the_chat(self):
        self.patch(scan, "octopilot_space", return_value="sp1")
        scan.epic_chat_ensure(KEY)
        self.assertEqual(self.hc_start.call_args[0][2]["octopilot.space"], "sp1")

    def test_a_resume_names_the_recorded_session_and_has_no_command(self):
        self.state["items"][KEY]["epic"]["chat"] = {"agent": NAME, "session": SESSION,
                                                    "tab": None, "noticed": [], "shown": None}
        self.save()
        self.patch(scan, "transcript_file", return_value="/t/" + SESSION + ".jsonl")
        scan.epic_chat_ensure(KEY)
        argv = self.argv()
        self.assertEqual(argv[argv.index("--resume") + 1], SESSION)
        self.assertNotIn("--session-id", argv)
        self.assertNotEqual(argv[-1], scan.EPIC_CHAT_COMMAND)
        self.assertEqual(self.chat()["session"], SESSION)

    def test_a_resumed_chat_is_resumed_and_not_started(self):
        self.state["items"][KEY]["epic"]["chat"] = {"agent": NAME, "session": SESSION}
        self.save()
        self.patch(scan, "transcript_file", return_value="/t/x.jsonl")
        r = scan.epic_chat_ensure(KEY)
        self.assertEqual((r["started"], r["resumed"]), (False, True))

    def test_a_session_another_claude_runs_is_not_resumed(self):
        self.state["items"][KEY]["epic"]["chat"] = {"agent": NAME, "session": SESSION}
        self.save()
        self.patch(scan, "transcript_file", return_value="/t/x.jsonl")
        self.patch(scan, "session_live", return_value=True)
        scan.epic_chat_ensure(KEY)
        self.assertNotIn("--resume", self.argv())
        self.assertIn("--session-id", self.argv())


class EnsureHcTest(ChatTestCase):
    def setUp(self):
        super().setUp()
        self.use_hc()
        self.save()

    def test_a_second_ensure_starts_nothing(self):
        first = scan.epic_chat_ensure(KEY)
        self.running[NAME] = first["target"]
        second = scan.epic_chat_ensure(KEY)
        self.assertTrue(first["started"])
        self.assertEqual((second["started"], second["target"]), (False, "hc:t9"))
        self.assertEqual(self.hc_start.call_count, 1)

    def test_a_chat_found_or_started_clears_a_failed_start(self):
        epic.chat_of(self.state["items"][KEY]["epic"])["failed"] = {"at": 1, "error": "boom"}
        self.save()
        self.running[NAME] = "hc:t8"
        scan.epic_chat_ensure(KEY)
        self.assertIsNone(self.chat()["failed"])

    def test_a_bare_shell_is_ended_and_replaced(self):
        self.running[NAME] = "hc:t8"
        self.patch(scan, "terminal_state", return_value="bare")
        r = scan.epic_chat_ensure(KEY)
        scan.end_terminal.assert_called_once_with("t8")
        self.assertEqual((r["started"], r["target"]), (True, "hc:t9"))

    def test_a_young_shell_is_returned_and_nothing_starts(self):
        self.running[NAME] = "hc:t8"
        self.patch(scan, "terminal_state", return_value="young")
        r = scan.epic_chat_ensure(KEY)
        self.assertEqual((r["started"], r["target"]), (False, "hc:t8"))
        self.hc_start.assert_not_called()

    def test_the_agent_and_session_are_recorded_on_the_epic(self):
        scan.epic_chat_ensure(KEY)
        self.assertEqual(self.chat()["agent"], NAME)
        argv = self.hc_start.call_args[0][0]
        self.assertEqual(self.chat()["session"], argv[argv.index("--session-id") + 1])

    def test_a_starter_reads_the_record_only_under_the_chat_lock(self):
        # Another starter writes its session after this one would have read the record.
        @contextlib.contextmanager
        def other_starter_first():
            state = scan.load()
            scan.epic_module.chat_of(state["items"][KEY]["epic"]).update(
                agent=NAME, session=SESSION)
            scan.save(state)
            self.running[NAME] = "hc:t8"
            yield
        self.patch(scan, "epic_chat_locked", other_starter_first)
        r = scan.epic_chat_ensure(KEY)
        self.assertEqual((r["started"], r["target"]), (False, "hc:t8"))
        self.assertEqual(self.chat()["session"], SESSION)

    def test_a_chat_started_for_an_epic_that_left_the_state_is_ended(self):
        def epic_removed_meanwhile(*args, **kwargs):
            state = scan.load()
            state["items"].pop(KEY)
            scan.save(state)
            self.running[NAME] = "hc:t9"  # the new terminal is labelled, so it is listed
            return "t9"
        self.hc_start.side_effect = epic_removed_meanwhile
        r = scan.epic_chat_ensure(KEY)
        self.assertEqual((r["ok"], r["error"]), (False, "not an epic"))
        scan.end_terminal.assert_called_once_with("t9")

    def test_an_item_that_is_no_epic_is_refused(self):
        self.state["items"][KEY] = {"title": "plain"}
        self.save()
        r = scan.epic_chat_ensure(KEY)
        self.assertEqual((r["ok"], r["error"]), (False, "not an epic"))
        self.hc_start.assert_not_called()


class StartHerdrTest(ChatTestCase):
    def setUp(self):
        super().setUp()
        self.save()

    def test_the_herdr_calls_run_in_order_with_the_epic_and_no_key(self):
        self.use_herdr({("agent", "get"): (1, {}, "not found"),
                        ("tab", "create"): (0, {"result": {"tab": {"tab_id": "w1:t4"},
                                                           "root_pane": {"pane_id": "w1:p9"}}}, "")})
        r = scan.epic_chat_ensure(KEY)
        self.assertEqual(r["target"], NAME)
        self.assertEqual([c[:2] for c in self.herdr_calls],
                         [["agent", "get"], ["tab", "create"], ["agent", "start"],
                          ["agent", "prompt"]])
        create = self.herdr_calls[1]
        self.assertIn(f"OCTOPILOT_EPIC={KEY}", create)
        self.assertEqual(self.herdr_calls[3], ["agent", "prompt", NAME, scan.EPIC_CHAT_COMMAND])
        self.assertIn("OCTOPILOT_KEY=", create)
        self.assertEqual(self.chat()["tab"], "w1:t4")

    def test_an_agent_start_is_retried_on_another_error_then_starts(self):
        self.use_herdr({("tab", "create"): (0, {"result": {"tab": {"tab_id": "w1:t4"},
                                                           "root_pane": {"pane_id": "w1:p9"}}}, ""),
                        ("agent", "start"): [(1, {"error": {"code": "timeout"}}, "slow"),
                                             (0, {}, "")]})
        self.patch(scan.time, "sleep")
        r = scan.epic_chat_ensure(KEY)
        self.assertTrue(r["ok"])
        self.assertEqual([c[:2] for c in self.herdr_calls].count(["agent", "start"]), 2)

    def test_a_pane_that_is_never_ready_closes_its_tab(self):
        self.use_herdr({("tab", "create"): (0, {"result": {"tab": {"tab_id": "w1:t4"},
                                                           "root_pane": {"pane_id": "w1:p9"}}}, ""),
                        ("agent", "start"): (1, {"error": {"code": "agent_not_ready"}}, "x")})
        self.patch(scan.time, "sleep")
        r = scan.epic_chat_ensure(KEY)
        self.assertFalse(r["ok"])
        self.assertEqual([c[:2] for c in self.herdr_calls].count(["agent", "start"]), 1)
        self.assertIn(["tab", "close", "w1:t4"], self.herdr_calls)

    def test_a_failed_prompt_closes_the_tab_it_opened(self):
        self.use_herdr({("tab", "create"): (0, {"result": {"tab": {"tab_id": "w1:t4"},
                                                           "root_pane": {"pane_id": "w1:p9"}}}, ""),
                        ("agent", "prompt"): (1, {}, "boom")})
        r = scan.epic_chat_ensure(KEY)
        self.assertEqual((r["ok"], r["error"]), (False, "herdr agent prompt failed: boom"))
        self.assertIn(["tab", "close", "w1:t4"], self.herdr_calls)
        self.assertEqual(self.chat().get("tab"), None)

    def test_no_octopilot_workspace_is_an_error(self):
        self.use_herdr()
        self.patch(scan, "octopilot_workspace", return_value=None)
        r = scan.epic_chat_ensure(KEY)
        self.assertEqual((r["ok"], r["error"]), (False, "no Octopilot workspace open"))


class CloseTest(ChatTestCase):
    def setUp(self):
        super().setUp()
        self.use_hc()
        self.state["items"][KEY]["epic"]["chat"] = {"agent": NAME, "session": SESSION,
                                                    "tab": None, "noticed": [], "shown": None}
        self.running[NAME] = "hc:t9"
        self.save()

    def test_cleanup_ends_the_chat_and_drops_the_item(self):
        r = scan.cleanup_item(self.state, KEY)
        scan.end_terminal.assert_called_once_with("t9")
        self.assertTrue(r["ok"])
        self.assertIn(f"chat {NAME} ended", r["msg"])
        self.assertNotIn(KEY, self.state["items"])

    def test_a_failed_close_still_removes_the_item(self):
        scan.end_terminal.return_value = (1, "boom")
        r = scan.cleanup_item(self.state, KEY)
        self.assertTrue(r["ok"])
        self.assertIn(f"chat {NAME} end failed: boom", r["msg"])
        self.assertNotIn(KEY, self.state["items"])

    def test_detach_ends_the_chat_and_drops_the_item(self):
        r = scan.detach_item(self.state, KEY)
        scan.end_terminal.assert_called_once_with("t9")
        self.assertTrue(r["ok"])
        self.assertIn(f"chat {NAME} ended", r["msg"])
        self.assertNotIn(KEY, self.state["items"])

    def test_acking_the_ready_report_ends_the_chat_and_keeps_the_item(self):
        self.state["items"][KEY]["last_report"] = {"state": "ready", "at": 5, "msg": "done"}
        r = scan.ack_item(self.state, KEY)
        scan.end_terminal.assert_called_once_with("t9")
        self.assertIn(f"chat {NAME} ended", r["msg"])
        self.assertIn(KEY, self.state["items"])

    def test_herdr_closes_the_chat_tab(self):
        self.use_herdr()
        self.state["items"][KEY]["epic"]["chat"]["tab"] = "w1:t4"
        scan.cleanup_item(self.state, KEY)
        self.assertIn(["tab", "close", "w1:t4"], self.herdr_calls)

    def test_herdr_without_a_tab_has_no_close_call(self):
        self.use_herdr()
        self.state["items"][KEY]["epic"]["chat"]["tab"] = None
        line = scan.epic_chat_close(self.state["items"][KEY])
        self.assertEqual(line, f"chat {NAME} was not running")
        self.assertEqual(self.herdr_calls, [])

    def test_an_epic_with_no_chat_has_no_close_line(self):
        del self.state["items"][KEY]["epic"]["chat"]
        r = scan.cleanup_item(self.state, KEY)
        self.assertNotIn("chat", r["msg"])
        scan.end_terminal.assert_not_called()


class PlanTest(ChatTestCase):
    def setUp(self):
        super().setUp()
        self.patch(scan, "OCTOPILOT_BACKEND", "hc")
        self.save()

    def plan(self, *args, chat=KEY):
        """epic-plan run from the environment of the epic's chat (OCTOPILOT_EPIC = chat)."""
        out = io.StringIO()
        with mock.patch.dict(os.environ), contextlib.redirect_stdout(out):
            os.environ.pop("OCTOPILOT_EPIC", None)
            if chat:
                os.environ["OCTOPILOT_EPIC"] = chat
            code = scan.epic_plan(scan.load(), ["epic-plan", *args])
        return code, out.getvalue()

    def test_outside_the_chat_it_is_refused_and_records_nothing(self):
        self.assertEqual(self.plan(KEY, chat=None), (1, ""))
        self.assertIsNone(self.chat().get("shown"))

    def test_another_epics_chat_is_refused(self):
        self.assertEqual(self.plan(KEY, chat="other/repo!9"), (1, ""))
        self.assertIsNone(self.chat().get("shown"))

    def test_a_re_keyed_epic_shows_its_plan_from_its_old_key(self):
        state = scan.load()
        state["items"][REKEYED] = state["items"].pop(KEY)
        state["items"][REKEYED]["prev_keys"] = [KEY]
        scan.save(state)
        code, out = self.plan(KEY)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith(f'Plan of {REKEYED} "Memberbase 2.0", rev 2'))
        self.assertEqual(scan.load()["items"][REKEYED]["epic"]["chat"]["shown"]["rev"], 2)

    def test_a_request_from_the_chat_carries_its_epic(self):
        with mock.patch.dict(os.environ, {"OCTOPILOT_EPIC": KEY}):
            scan.dispatch("request", ["request", f"approve {KEY} rev=2"], scan.load())
        self.assertEqual(scan.load()["inbox"][-1]["chat"], KEY)

    def test_a_request_from_the_prompter_carries_no_chat(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("OCTOPILOT_EPIC", None)
            scan.dispatch("request", ["request", f"approve {KEY} rev=2"], scan.load())
        self.assertNotIn("chat", scan.load()["inbox"][-1])

    def test_prints_the_plan_and_records_its_rev_as_shown(self):
        code, out = self.plan(KEY)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith(f'Plan of {KEY} "Memberbase 2.0", rev 2'))
        self.assertEqual(self.chat()["shown"]["rev"], 2)
        self.assertIsInstance(self.chat()["shown"]["at"], int)

    def test_an_agent_is_refused(self):
        with mock.patch.dict(os.environ, {"OCTOPILOT_KEY": "octo/app#5"}):
            code, out = self.plan(KEY)
        self.assertEqual((code, out), (1, ""))

    def test_not_an_epic_is_refused(self):
        self.state["items"][KEY] = {"title": "plain"}
        self.save()
        self.assertEqual(self.plan(KEY), (1, ""))

    def test_no_session_proposed_is_refused(self):
        self.state["items"][KEY] = epic_item(child("auth", "approved"))
        self.save()
        self.assertEqual(self.plan(KEY), (1, ""))


class EpicShowTest(ChatTestCase):
    def test_without_a_stored_stage_it_is_computed(self):
        self.state["items"][KEY] = epic_item(child("auth", "proposed"))
        self.save()
        doc = self.show()
        self.assertEqual(doc["stage"]["id"], "plan")

    def test_a_stored_stage_is_printed_as_it_is(self):
        self.state["items"][KEY] = epic_item(child("auth", "proposed"))
        self.state["items"][KEY]["epic"]["stage"] = {"id": "publish"}
        self.save()
        self.assertEqual(self.show()["stage"], {"id": "publish"})

    def show(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(scan.epic_show(scan.load(), ["epic-show", KEY]), 0)
        return json.loads(out.getvalue())

    def test_the_state_is_printed_as_json_with_its_sessions(self):
        self.state["items"][KEY] = epic_item(
            child("auth", "started", key="octo/app#7", pr=7, seen="7|blocked|3"),
            child("ui", "proposed"))
        self.state["items"]["octo/app#7"] = {"last_report": {"state": "blocked", "at": 3,
                                                            "msg": "waiting on you\nmore"}}
        self.save()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(scan.epic_show(scan.load(), ["epic-show", KEY]), 0)
        doc = json.loads(out.getvalue())
        self.assertEqual(set(doc), {"key", "title", "rev", "stage", "report", "sessions"})
        self.assertEqual(doc["rev"], 2)
        auth = doc["sessions"][0]
        self.assertEqual(auth["status"], "blocked")
        self.assertEqual(auth["report"], {"state": "blocked", "at": 3, "line": "waiting on you"})
        self.assertEqual(set(auth), {"id", "key", "repo", "title", "state", "status",
                                     "deciding", "pr", "report"})


class LayoutTest(ChatTestCase):
    """A chat terminal in a tab of the Octopilot space is no worker tab."""

    def plan_for(self, agent_name):
        path = os.path.join(self.world_dir(), "layout.json")
        with open(path, "w") as fh:
            json.dump({"version": 1}, fh)
        self.patch(scan, "LAYOUT_FILE", path)
        self.patch(scan, "LAYOUT_PENDING_FILE", path + ".pending")
        self.patch(scan, "octopilot_space", return_value="sp1")
        self.patch(scan.HC, "spaces", return_value=[
            {"id": "sp1", "tabs": [{"id": "tb1", "name": "x",
                                    "terminals": [{"terminal": "t1"}]}]}])
        self.patch(scan.HC, "find", return_value=None)
        self.patch(scan, "terminal_info", return_value={"labels": {"octopilot.agent": agent_name}})
        plan, error = scan.layout_plan(self.state)
        self.assertIsNone(error)
        return plan["worker_tabs"]

    def world_dir(self):
        return os.path.dirname(scan.STATE_FILE)

    def test_a_chat_terminal_is_no_worker_tab(self):
        self.assertEqual(self.plan_for(NAME), [])

    def test_a_worker_terminal_is_a_worker_tab(self):
        self.assertEqual([t["agent"] for t in self.plan_for("ap-app-1861")], ["ap-app-1861"])


class ListingTest(ChatTestCase):
    """A chat pane in a linked worktree is one of the launchers, never a worker session."""

    def listing(self, agent_name):
        panes = [{"tab_id": "w1:t2", "cwd": "/repo/.worktrees/feat", "workspace_id": "w1",
                  "pane_id": "w1:p5"}]
        self.patch(scan, "worktree_of", return_value=("/repo/.worktrees/feat", "/repo", "feat"))
        self.patch(scan, "herdr", return_value=(1, None, ""))
        self.patch(scan.HERDR, "workspaces", return_value=[])
        self.patch(scan.HERDR, "tabs", return_value=[{"tab_id": "w1:t2", "label": "x"}])
        self.patch(scan.HERDR, "panes", return_value=panes)
        self.patch(scan.HERDR, "agents", return_value=[
            {"session": "w1", "agent": agent_name, "pane": "w1:p5", "status": "idle",
             "ids": ["w1", "w1:t2"]}])
        rows, answered, _ = scan.HERDR.listing()
        return rows, answered

    def test_a_chat_pane_in_a_worktree_is_no_session(self):
        rows, answered = self.listing(NAME)
        self.assertEqual((rows, answered), ([], True))

    def test_a_worker_pane_in_a_worktree_is_a_session(self):
        rows, _ = self.listing("ap-app-1861")
        self.assertEqual([r["id"] for r in rows], ["w1:t2"])


if __name__ == "__main__":
    unittest.main()
