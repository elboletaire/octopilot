"""The engine's notices into an epic's own chat (engine._epic_chat_step). The chat is
faked (scan.epic_chat_ensure and scan.HC.send are patched); the state is a scratch file."""
import contextlib
import copy
import time
import types
from unittest import mock

import engine
import epic
import scan
from tests.stand import REPO, RequestCase

EPIC = f"{REPO}!5"
OTHER = f"{REPO}!6"
CHILD = "labels-api"
NOTICE = '[octopilot notice] Plan ready: 1 session (rev {rev}). Say "plan" to read it.'


def proposed_epic(title="Add login"):
    rec = epic.new_record(title)
    rec["children"] = [{"id": CHILD, "repo": REPO, "title": "Labels", "summary": "s",
                        "state": "proposed", "key": None, "pr": None, "seen": None,
                        "error": None, "at": 1}]
    rec["rev"] = 3
    return rec


def started(**reply):
    """What scan.epic_chat_ensure answers for a chat that is running in hc."""
    return dict({"ok": True, "error": None, "target": "hc:t9", "started": False,
                 "resumed": False, "backend": "hc"}, **reply)


class EpicChatStepTest(RequestCase):
    def setUp(self):
        super().setUp()
        self.now = int(time.time())
        self.ensure = self.patch(scan, "epic_chat_ensure", return_value=started())
        self.send = self.patch(scan.HC, "send", return_value=(True, ""))
        # An idle claude at its prompt: hc says idle, and the foreground is not a shell.
        self.status = self.patch(scan.HC, "status", return_value="idle")
        self.patch(scan, "terminal_state", return_value="busy")

    def patch(self, obj, name, **kwargs):
        patcher = mock.patch.object(obj, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def put(self, *epics, **extra):
        """Each (key, rec, item fields) as an epic item, the scratch state saved."""
        items = {}
        for key, rec, fields in epics:
            items[key] = dict({"mode": "fix", "session": "w5", "phase": "working",
                               "epic": rec}, **fields)
        self.save(items, **extra)

    def step(self, dry_run=False):
        ctx = self.ctx()
        ctx.dry_run = dry_run
        engine._epic_chat_step(ctx)
        return ctx

    def rec(self, key=EPIC):
        return scan.load()["items"][key]["epic"]

    def chat(self, key=EPIC):
        return self.rec(key)["chat"]

    def stage_rec(self):
        """A proposed epic with the stage the engine keeps for it (its _epic_step)."""
        rec = proposed_epic()
        rec["stage"] = epic.stage(rec, False, {})
        return rec

    def test_a_due_notice_starts_a_missing_chat_and_types_nothing(self):
        self.ensure.return_value = started(started=True, target="t9")
        self.put((EPIC, self.stage_rec(), {}))
        self.step()
        self.ensure.assert_called_once_with(EPIC)
        self.send.assert_not_called()
        self.assertEqual(self.chat()["noticed"], ["plan:3"])
        self.assertEqual(self.logs[-1][0], "epic-notice")

    def test_a_running_chat_gets_the_notice_once(self):
        self.put((EPIC, self.stage_rec(), {}))
        self.step()
        self.send.assert_called_once_with("t9", NOTICE.format(rev=3))
        self.status.assert_called_with("t9")
        self.assertEqual(self.chat()["noticed"], ["plan:3"])
        self.step()
        self.ensure.assert_called_once()
        self.send.assert_called_once()

    def test_a_send_that_raises_is_not_a_failed_start(self):
        self.send.side_effect = RuntimeError("hc is gone")
        self.put((EPIC, self.stage_rec(), {}))
        self.step()
        self.assertNotIn("failed", self.rec().get("chat") or {})
        self.assertEqual((self.rec().get("chat") or {}).get("noticed", []), [])
        self.assertEqual(self.logs[-1][0], "epic-notice-failed")

    def test_a_tick_runs_the_chat_step_once_after_the_rows(self):
        events = []
        real_step = engine._epic_step

        def epic_step(ctx):
            events.append("epic")
            real_step(ctx)

        def row(action, ctx):
            events.append("row")
            return "done"

        self.put((EPIC, self.stage_rec(), {}))
        plan = [types.SimpleNamespace(key=EPIC, kind="noop")]
        with mock.patch.object(engine, "_epic_step", side_effect=epic_step), \
                mock.patch.object(engine, "_epic_chat_step",
                                  side_effect=lambda ctx: events.append("chat")), \
                mock.patch.object(engine, "plan_rows", return_value=plan), \
                mock.patch.object(engine, "execute", side_effect=row):
            engine.run_rows([], "on", time.monotonic())
        self.assertEqual(events, ["epic", "row", "epic", "chat"])

    def test_a_resumed_chat_gets_the_notice_too(self):
        self.ensure.return_value = started(resumed=True)
        self.put((EPIC, self.stage_rec(), {}))
        self.step()
        self.send.assert_called_once_with("t9", NOTICE.format(rev=3))

    def test_a_sent_notice_clears_the_plan_shown(self):
        rec = self.stage_rec()
        rec["chat"] = {"agent": "chat-x", "session": None, "tab": None, "noticed": [],
                       "shown": {"rev": 3, "at": self.now - 700}}
        self.put((EPIC, rec, {}))
        self.step()
        self.assertIsNone(self.chat()["shown"])

    def test_a_failed_send_keeps_the_notice_and_the_plan_shown(self):
        self.send.return_value = (False, "agent_blocked")
        rec = self.stage_rec()
        shown = {"rev": 3, "at": self.now - 700}
        rec["chat"] = {"agent": "chat-x", "session": None, "tab": None, "noticed": [],
                       "shown": shown}
        self.put((EPIC, rec, {}))
        self.step()
        self.assertEqual(self.chat()["noticed"], [])
        self.assertEqual(self.chat()["shown"], shown)
        self.send.return_value = (True, "")
        self.step()
        self.assertEqual(self.chat()["noticed"], ["plan:3"])

    def test_a_failed_start_keeps_the_notice_and_raises_nothing(self):
        self.ensure.return_value = {"ok": False, "error": "no Octopilot workspace open",
                                    "target": None, "started": False, "resumed": False,
                                    "backend": "hc"}
        self.put((EPIC, self.stage_rec(), {}))
        self.step()
        self.send.assert_not_called()
        self.assertEqual((self.rec().get("chat") or {}).get("noticed", []), [])
        self.assertEqual(self.logs[-1][0], "epic-chat-failed")

    def test_a_failed_start_backs_off_five_minutes_and_logs_only_a_change(self):
        self.ensure.return_value = {"ok": False, "error": "boom", "target": None,
                                    "started": False, "resumed": False, "backend": "hc"}
        self.put((EPIC, self.stage_rec(), {}))
        self.step()
        self.step()
        self.ensure.assert_called_once()
        self.assertEqual(self.rec()["chat"]["failed"]["error"], "boom")
        state = scan.load()
        state["items"][EPIC]["epic"]["chat"]["failed"]["at"] = self.now - 301
        scan.save(state)
        self.step()
        self.assertEqual(self.ensure.call_count, 2)
        self.assertEqual(sum(1 for k, *_ in self.logs if k == "epic-chat-failed"), 1)
        self.ensure.return_value = started()
        state = scan.load()
        state["items"][EPIC]["epic"]["chat"]["failed"]["at"] = self.now - 301
        scan.save(state)
        self.step()
        self.assertEqual(self.chat()["noticed"], ["plan:3"])

    def test_a_chat_that_is_not_ready_gets_nothing_and_keeps_the_notice(self):
        cases = [("working", "busy"), ("blocked", "busy"), ("idle", "bare"),
                 (None, "young")]
        for status, term in cases:
            with self.subTest(status=status, terminal=term):
                self.status.return_value = status
                self.patch(scan, "terminal_state", return_value=term)
                self.send.reset_mock()
                rec = self.stage_rec()
                rec["chat"] = {"agent": "chat-x", "session": None, "tab": None,
                               "noticed": [], "shown": {"rev": 3, "at": self.now - 700}}
                self.put((EPIC, rec, {}))
                self.step()
                self.send.assert_not_called()
                self.assertEqual(self.chat()["noticed"], [])
                self.assertEqual(self.chat()["shown"]["rev"], 3)

    def test_an_idle_or_done_chat_gets_the_notice_once(self):
        for status in ("idle", "done"):
            with self.subTest(status=status):
                self.status.return_value = status
                self.send.reset_mock()
                self.put((EPIC, self.stage_rec(), {}))
                self.step()
                self.step()
                self.send.assert_called_once_with("t9", NOTICE.format(rev=3))

    def test_a_chat_started_now_keeps_the_plan_its_opening_turn_shows(self):
        def opening(key):
            state = scan.load()
            epic.chat_of(state["items"][key]["epic"])["shown"] = {"rev": 3,
                                                                 "at": self.now}
            scan.save(state)
            return started(started=True)
        self.ensure.side_effect = opening
        self.put((EPIC, self.stage_rec(), {}))
        self.step()
        self.assertEqual(self.chat()["shown"], {"rev": 3, "at": self.now})
        self.assertEqual(self.chat()["noticed"], ["plan:3"])

    def test_a_live_epic_with_an_old_report_starts_its_chat_once_over_two_ticks(self):
        rec = proposed_epic()
        rec["children"].append(dict(rec["children"][0], id="auth-api", title="Auth"))
        self.ensure.return_value = started(started=True)
        self.save({EPIC: {"mode": "fix", "session": "w5", "phase": "working", "epic": rec,
                          "last_report": {"state": "blocked", "msg": "plan ready: 2 sessions",
                                          "at": self.now}}})
        engine.drain("on", time.monotonic())
        engine.drain("on", time.monotonic())
        self.assertEqual(self.ensure.call_count, 1)
        self.assertEqual(self.chat()["noticed"], ["plan:3"])
        self.send.assert_not_called()

    def test_one_epics_error_does_not_stop_another(self):
        def ensure(key):
            if key == EPIC:
                raise RuntimeError("boom")
            return started()
        self.ensure.side_effect = ensure
        self.put((EPIC, self.stage_rec(), {}), (OTHER, self.stage_rec(), {}))
        self.step()
        self.assertEqual(self.ensure.call_count, 2)
        self.assertEqual(self.chat(OTHER)["noticed"], ["plan:3"])
        self.assertIn(("epic-chat-failed", EPIC), [(k, key) for k, key, _ in self.logs])

    def test_a_held_epic_gets_no_notice(self):
        self.put((EPIC, self.stage_rec(), {"hold": {"by": "user", "reason": "", "since": 1}}))
        self.step()
        self.ensure.assert_not_called()

    def test_a_plan_shown_recently_holds_its_notice(self):
        rec = self.stage_rec()
        rec["chat"] = {"agent": "chat-x", "session": None, "tab": None, "noticed": [],
                       "shown": {"rev": 3, "at": self.now - 300}}
        self.put((EPIC, rec, {}))
        self.step()
        self.ensure.assert_not_called()
        rec["chat"]["shown"] = {"rev": 3, "at": self.now - 660}
        self.put((EPIC, rec, {}))
        self.step()
        self.ensure.assert_called_once()

    def test_a_plan_shown_for_another_rev_does_not_hold_it(self):
        rec = self.stage_rec()
        rec["chat"] = {"agent": "chat-x", "session": None, "tab": None, "noticed": [],
                       "shown": {"rev": 2, "at": self.now - 60}}
        self.put((EPIC, rec, {}))
        self.step()
        self.ensure.assert_called_once()

    def test_a_herdr_chat_is_started_and_nothing_is_typed(self):
        self.ensure.return_value = started(backend="herdr", started=True, target="w1")
        self.put((EPIC, self.stage_rec(), {}))
        self.step()
        self.send.assert_not_called()
        self.assertEqual(self.chat()["noticed"], ["plan:3"])

    def test_a_dry_run_posts_nothing(self):
        self.put((EPIC, self.stage_rec(), {}))
        self.step(dry_run=True)
        self.ensure.assert_not_called()
        self.send.assert_not_called()

    def test_no_lock_is_held_while_a_chat_starts_or_a_notice_is_sent(self):
        real = scan.locked
        depth = [0]

        @contextlib.contextmanager
        def tracked():
            depth[0] += 1
            try:
                with real():
                    yield
            finally:
                depth[0] -= 1

        held = []

        def ensure(key):
            held.append(depth[0])
            return started()

        def send(target, text):
            held.append(depth[0])
            return True, ""

        self.ensure.side_effect = ensure
        self.send.side_effect = send
        self.put((EPIC, self.stage_rec(), {}))
        with mock.patch.object(scan, "locked", side_effect=tracked):
            self.step()
        self.assertEqual(held, [0, 0])
