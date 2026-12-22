"""Requests from an agent: queued with `request --from <key>` (or $OCTOPILOT_KEY),
checked at queue time and again by the drain, with every refusal kept on the
agent's card. /handoff starts a session for a task and then removes the agent's
own. GitHub, herdr and git are faked (tests/stand.py)."""
import contextlib
import io
import os
import time
import unittest
from unittest import mock

import engine
import scan
from engine import Request, parse_request
from tests.stand import HEAD, REPO, RequestCase

PR = f"{REPO}#31"
OTHER = f"{REPO}#40"
TASK = "do the thing"
NEW = f"{REPO}?do-the-thing"


class ParseHandoffTest(unittest.TestCase):
    def test_handoff_takes_a_repo_and_a_task_verbatim(self):
        self.assertEqual(parse_request("/handoff o/r do the thing"),
                         Request("handoff", ("o/r", "do the thing"), False, False))

    def test_handoff_keeps_a_multi_line_task(self):
        self.assertEqual(parse_request("/handoff o/r first\nsecond").args,
                         ("o/r", "first\nsecond"))

    def test_handoff_without_a_task_is_unknown(self):
        self.assertEqual(parse_request("/handoff o/r").verb, "unknown")

    def test_handoff_takes_name_and_title(self):
        self.assertEqual(parse_request('/handoff --name ci-e2e --title "CI e2e" o/r do it'),
                         Request("handoff", ("o/r", "do it"), False, False, None,
                                 {"name": "ci-e2e", "title": "CI e2e"}))

    def test_handoff_has_no_read_only(self):
        self.assertEqual(parse_request("/handoff --read-only o/r do it").verb, "unknown")


class AgentRequestTest(RequestCase):
    """The queue (scan.dispatch 'request') and the drain (engine.drain)."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("OCTOPILOT_KEY", None)
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31},
                    OTHER: {"mode": "fix", "branch": "feat/c", "session": "w8",
                            "phase": "working", "pr": 40}})

    def request(self, *args):
        """`scan.py request <args>` -> (exit code, stderr)."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = scan.dispatch("request", ["request", *args], scan.load())
        return code, err.getvalue()

    def drain(self):
        return engine.drain("on", time.monotonic())

    def events(self):
        with open(scan.EVENTS_FILE) as fh:
            return fh.read()

    def inbox_from(self, sender, text):
        """Queue a message as the queue would, bypassing its checks (a forged inbox)."""
        state = scan.load()
        state["inbox"] = [{"at": int(time.time()), "text": f"REQUEST {text}",
                           "from": sender}]
        scan.save(state)

    def unsaved(self, dirty=(), unpushed=0, error=""):
        return mock.patch.object(scan, "worktree_unsaved",
                                 return_value=(list(dirty), unpushed, error))

    def inbox(self):
        return scan.load().get("inbox") or []

    def engine_error(self, key=PR):
        return scan.load()["items"][key].get("engine_error")

    # ---- the queue

    def test_an_agent_may_queue_its_own_remove(self):
        self.assertEqual(self.request("--from", PR, "remove", PR), (0, ""))
        [entry] = self.inbox()
        self.assertEqual((entry["text"], entry["from"]),
                         (f"REQUEST remove {PR}", PR))
        self.assertIn('"kind": "request"', self.events())
        self.assertIn(f'"key": "{PR}"', self.events())

    def test_an_untracked_from_key_exits_1(self):
        code, err = self.request("--from", f"{REPO}#99", "remove", f"{REPO}#99")
        self.assertEqual(code, 1)
        self.assertIn("is not a tracked item", err)
        self.assertEqual(self.inbox(), [])

    def test_remove_of_another_key_is_refused_at_queue_time(self):
        code, err = self.request("--from", PR, "remove", OTHER)
        self.assertEqual(code, 1)
        self.assertIn("remove takes only the agent's own key", err)
        self.assertEqual(self.inbox(), [])

    def test_an_agent_may_not_use_other_verbs(self):
        for text in ("go 3", "pause", "no " + OTHER, "/octopilot-code hello",
                     "OCTOPILOT " + PR + " ready abc done", "go 3 -- do it",
                     "tell " + OTHER + " -- build it", "grant " + PR,
                     "undecline " + OTHER):
            code, err = self.request("--from", PR, text)
            self.assertEqual(code, 1, text)
            self.assertIn("an agent may queue only", err)
        self.assertEqual(self.inbox(), [])

    def test_from_defaults_to_the_octopilot_key_of_the_spawn(self):
        with mock.patch.dict(os.environ, {"OCTOPILOT_KEY": PR}):
            self.assertEqual(self.request("remove", PR), (0, ""))
            code, _ = self.request("go", OTHER)
        self.assertEqual(code, 1)
        self.assertEqual(self.inbox()[0]["from"], PR)

    def test_a_user_request_has_no_from_and_is_not_checked_as_an_agent(self):
        self.assertEqual(self.request("pause"), (0, ""))
        self.assertNotIn("from", self.inbox()[0])

    def test_queueing_a_request_is_a_sign_of_life(self):
        before = int(time.time())
        self.assertEqual(self.request("--from", PR, "remove", PR), (0, ""))
        self.assertGreaterEqual(scan.load()["items"][PR]["last_seen"], before)

    def test_a_refused_queue_does_not_move_last_seen(self):
        self.request("--from", PR, "go", OTHER)
        self.assertNotIn("last_seen", scan.load()["items"][PR])

    def test_from_without_a_key_is_a_usage_error(self):
        code, err = self.request("--from")
        self.assertEqual(code, 1)
        self.assertIn("usage", err)

    # ---- the drain

    def test_a_forged_remove_of_another_key_is_refused_on_the_requesters_card(self):
        self.inbox_from(PR, f"remove {OTHER}")
        self.assertEqual(self.drain(), ["remove refused: remove takes only the "
                                        "agent's own key"])
        self.assertIn(OTHER, scan.load()["items"])
        self.assertEqual(self.engine_error(),
                         "remove refused: remove takes only the agent's own key")
        self.assertIn('"kind": "engine-error"', self.events())

    def test_a_forged_go_is_refused_on_the_requesters_card(self):
        self.inbox_from(PR, f"go {OTHER}")
        self.drain()
        self.assertIn("an agent may queue only", self.engine_error())
        self.assertEqual(self.spawns(), [])

    def test_an_agent_request_never_carries_the_users_confirmations(self):
        self.inbox_from(PR, f"/investigate {REPO} {TASK} (confirmed over cap)")
        with mock.patch.object(scan, "MAX_ACTIVE", 0):
            self.drain()
        self.assertEqual(self.spawns(), [])
        self.assertEqual(len(scan.load()["inbox"]), 1)  # it waits for a slot

    def test_an_agents_investigation_passes_the_wind_down(self):
        for flags in ("", "--read-only "):
            with self.subTest(flags=flags):
                self.inbox_from(PR, f"/investigate {flags}{REPO} {TASK}")
                before = len(self.spawns())
                with mock.patch.object(scan, "wind_down", return_value="yes"):
                    self.drain()
                self.assertEqual(len(self.spawns()), before + 1)

    def test_the_users_investigation_is_still_held_past_wind_down(self):
        self.inbox_from(None, f"/investigate {REPO} {TASK}")
        with mock.patch.object(scan, "wind_down", return_value="yes"):
            self.drain()
        self.assertEqual(self.spawns(), [])
        self.assertIn('"kind": "held"', self.events())

    def test_an_agent_read_only_investigation_spawns(self):
        self.inbox_from(PR, f"/investigate --read-only {REPO} Audit the auth")
        self.drain()
        self.assertIs(self.spawn_item.call_args.kwargs["read_only"], True)
        self.assertIsNone(self.engine_error())

    def test_an_agent_investigation_at_the_cap_waits_in_the_inbox(self):
        self.save({**self.full_items(), PR: scan.load()["items"][PR]})
        self.inbox_from(PR, f"/investigate {REPO} {TASK}")
        self.drain()
        self.assertEqual(self.spawns(), [])
        self.assertEqual(len(scan.load()["inbox"]), 1)
        self.assertIsNone(self.engine_error())

    def test_an_inbox_entry_without_from_behaves_as_before(self):
        self.save({PR: scan.load()["items"][PR]},
                  inbox=[{"at": 1, "text": f"REQUEST remove {PR}"}])
        self.snapshot()
        with self.unsaved():
            self.assertEqual(self.drain(), [f"{PR}: removed"])
        self.assertNotIn(PR, scan.load()["items"])

    def test_an_inbox_with_an_agent_entry_lists_its_sender(self):
        state = {"inbox": [{"at": 0, "text": f"REQUEST remove {PR}", "from": PR}]}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            scan.inbox(state)
        self.assertIn(f"[from {PR}] REQUEST remove {PR}", out.getvalue())

    # ---- /handoff

    def handoff_to(self, text=TASK, sender=PR):
        self.inbox_from(sender, f"/handoff {REPO} {text}")

    def test_a_handoff_spawns_the_new_session_then_removes_the_requester(self):
        self.handoff_to()
        with self.unsaved():
            self.assertEqual(self.drain(), [f"{PR}: handed off to {NEW}, removed"])
        self.assertEqual(self.spawns()[0][1], NEW)
        self.assertIn(NEW, scan.load()["items"])
        self.assertNotIn(PR, scan.load()["items"])
        self.assertIn('"kind": "remove"', self.events())
        self.assertIn('"kind": "handoff"', self.events())

    def test_the_new_session_is_not_read_only_and_its_prompt_has_the_origin(self):
        self.handoff_to()
        with self.unsaved():
            self.drain()
        new = scan.load()["items"][NEW]
        self.assertEqual(new["handed_from"], PR)
        self.assertNotIn("read_only", new)
        self.assertIs(self.spawn_item.call_args.kwargs["read_only"], False)
        self.assertIn(f"Handed off by session {PR} on the user's word.", self.texts()[0])
        self.assertIn(TASK, self.texts()[0])

    def test_a_handoff_with_name_and_title_names_the_new_session(self):
        self.inbox_from(PR, f'/handoff --name ci-e2e --title "Fix CI e2e" {REPO} {TASK}')
        with self.unsaved():
            self.assertEqual(self.drain(), [f"{PR}: handed off to {REPO}?ci-e2e, removed"])
        self.assertEqual(self.spawns()[0][1:4], (f"{REPO}?ci-e2e", "chore/ci-e2e", "Fix CI e2e"))
        self.assertIn(TASK, self.texts()[0])
        self.assertNotIn("--name ci-e2e", self.texts()[0])

    def test_an_agent_queues_investigate_and_handoff_with_flags(self):
        forms = [f'/investigate --name ci-e2e --title "Fix CI" {REPO} {TASK}',
                 f'/investigate --read-only --name audit {REPO} audit it',
                 f'/handoff --title "Do it" --name do-it {REPO} {TASK}']
        for form in forms:
            self.assertEqual(self.request("--from", PR, form), (0, ""), form)
        self.assertEqual(len(self.inbox()), len(forms))

    def test_an_agent_flag_only_form_is_refused_at_the_queue(self):
        code, err = self.request("--from", PR, f"/handoff --read-only {REPO} {TASK}")
        self.assertEqual(code, 1)
        self.assertIn("an agent may queue only", err)
        self.assertEqual(self.inbox(), [])

    def test_a_handoff_from_a_worktree_with_unsaved_work_spawns_nothing(self):
        self.handoff_to()
        with self.unsaved(dirty=["?? notes.txt"]):
            self.drain()
        self.assertEqual(self.spawns(), [])
        self.assertIn(PR, scan.load()["items"])
        self.assertEqual(self.engine_error(),
                         f"handoff {PR} refused: 1 uncommitted file in its worktree: "
                         "nothing started")

    def test_a_failed_spawn_removes_nothing(self):
        self.spawn_item.side_effect = SystemExit("no host")
        self.handoff_to()
        with self.unsaved():
            lines = self.drain()
        self.assertEqual(lines, [f"handoff {NEW} refused: spawn failed: no host"])
        self.assertIn(PR, scan.load()["items"])
        self.assertNotIn('"kind": "remove"', self.events())
        self.assertIn("spawn failed", self.engine_error())

    def test_a_handoff_waits_while_paused(self):
        self.handoff_to()
        state = scan.load()
        state["paused"] = True
        scan.save(state)
        self.assertEqual(self.drain(), [])
        self.assertEqual(len(self.inbox()), 1)
        self.assertEqual(self.spawns(), [])
        state = scan.load()
        state["paused"] = False
        scan.save(state)
        with self.unsaved():
            self.assertEqual(self.drain(), [f"{PR}: handed off to {NEW}, removed"])

    def test_a_handoff_passes_the_wind_down_and_the_cap(self):
        self.save({**self.full_items(), PR: scan.load()["items"][PR]})
        self.snapshot()
        self.handoff_to()
        with mock.patch.object(scan, "wind_down", return_value="yes"), self.unsaved():
            self.assertEqual(self.drain(), [f"{PR}: handed off to {NEW}, removed"])
        self.assertEqual(len(self.spawns()), 1)

    def test_a_handoff_that_cannot_remove_keeps_both_and_says_so(self):
        self.handoff_to()
        with self.unsaved() as check:
            check.side_effect = [([], 0, ""), (["?? late.txt"], 0, "")]
            lines = self.drain()
        self.assertEqual(lines, [f"{PR}: handed off to {NEW}; not removed: remove "
                                 f"{PR} refused: 1 uncommitted file in its worktree"])
        self.assertIn(PR, scan.load()["items"])
        self.assertIn(NEW, scan.load()["items"])
        self.assertIn(f"handed off to {NEW}; not removed", self.engine_error())

    def test_an_error_after_a_handoff_spawn_is_kept_on_the_card(self):
        self.handoff_to()
        with self.unsaved(), \
                mock.patch.object(scan, "cleanup_item", side_effect=RuntimeError("boom")):
            self.assertEqual(self.drain(), ["handoff failed: RuntimeError: boom"])
        self.assertIn(NEW, scan.load()["items"])
        self.assertIn(PR, scan.load()["items"])
        self.assertIn("RuntimeError: boom", self.engine_error())

    def test_del_removes_it_as_a_remove_not_a_cleanup(self):
        self.assertEqual(scan.dispatch("force-remove", ["force-remove", PR],
                                       scan.load()), 0)
        state = scan.load()
        self.assertNotIn(PR, state["items"])
        self.assertNotIn(PR, state.get("handled_merges") or [])
        self.assertIn('"kind": "remove"', self.events())
        self.assertIn('"forced": true', self.events())
        self.assertNotIn('"kind": "cleanup"', self.events())

    def test_an_agents_own_remove_says_who_asked(self):
        self.inbox_from(PR, f"remove {PR}")
        with self.unsaved():
            self.assertEqual(self.drain(), [f"{PR}: removed"])
        self.assertIn(f'"by": "{PR}"', self.events())

    def test_a_user_handoff_is_refused(self):
        state = scan.load()
        state["inbox"] = [{"at": 1, "text": f"REQUEST /handoff {REPO} {TASK}"}]
        scan.save(state)
        self.assertEqual(self.drain(), ["handoff refused: only an agent hands its "
                                        "session off"])
        self.assertEqual(self.spawns(), [])

    def test_an_untracked_requester_cannot_hand_off(self):
        self.inbox_from(f"{REPO}#99", f"/handoff {REPO} {TASK}")
        self.assertIn("is not a tracked item", self.drain()[0])
        self.assertEqual(self.spawns(), [])

    def test_the_engine_waits_longer_for_git_than_the_dashboard(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}})
        with self.unsaved() as check:
            self.assertEqual(self.handle(f"remove {PR}"), f"{PR}: removed")
        self.assertEqual(check.call_args.kwargs["timeout"], engine.GIT_TIMEOUT)


class HcSpawnEnvTest(unittest.TestCase):
    def test_a_worker_terminal_carries_its_key(self):
        argv = scan.HC.spawn_command(None, key_="owner/repo#31")
        self.assertIn("OCTOPILOT_KEY=owner/repo#31", argv)

    def test_no_key_means_no_variable(self):
        self.assertFalse(any(a.startswith("OCTOPILOT_KEY=")
                             for a in scan.HC.spawn_command(None)))


if __name__ == "__main__":
    unittest.main()
