"""The drain: the inbox's requests handled in order, held ones kept, the queued
sends delivered once per item. GitHub, herdr and git are faked (tests/stand.py)."""
import contextlib
import fcntl
import io
import os
import time
import unittest
from unittest import mock

import engine
import scan
from tests.stand import HEAD, REPO, RequestCase

PR = f"{REPO}#31"
ISSUE = f"{REPO}!12"
OLD = "old1234"


def inbox(*texts):
    return [{"at": int(time.time()), "text": t} for t in texts]


class DrainTest(RequestCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(scan, "reboot", side_effect=self.reboot)
        self.reboot_calls = patch.start()
        self.addCleanup(patch.stop)

    def reboot(self, state, k):
        state["items"][k]["phase"] = "booting"
        scan.save(state)
        return 0

    def drain(self, mode="on"):
        return engine.drain(mode, time.monotonic())

    def inbox_texts(self):
        return [m["text"] for m in scan.load().get("inbox") or []]

    def events(self):
        with open(scan.EVENTS_FILE) as fh:
            return fh.read()

    def test_requests_run_in_order_and_are_consumed(self):
        self.save({}, inbox=inbox(f"REQUEST no {PR}",
                                  f"OCTOPILOT {PR} ready {HEAD} done",
                                  "REQUEST pause", "REQUEST resume",
                                  "REQUEST nonsense here"))
        lines = self.drain()
        self.assertEqual(lines, [f"{PR}: declined", "paused", "resumed",
                                 "unknown request: nonsense here"])
        self.assertEqual(scan.load()["declined"], [PR])
        self.assertEqual(self.inbox_texts(), [])
        self.assertFalse(scan.load()["paused"])
        self.assertLess(self.events().index('"kind": "decline"'),
                        self.events().index('"kind": "pause"'))

    def test_reports_are_dropped_requests_run_in_order(self):
        self.save({}, inbox=inbox(f"OCTOPILOT {PR} blocked {HEAD} waiting",
                                  f"REQUEST no {PR}",
                                  f"OCTOPILOT {ISSUE} failed {HEAD} boom"))
        self.assertEqual(self.drain(), [f"{PR}: declined"])
        self.assertEqual(self.inbox_texts(), [])

    def test_a_paused_drain_holds_go_and_investigate_but_runs_no(self):
        self.save({}, paused=True, inbox=inbox(
            f"REQUEST go {ISSUE}",
            f"REQUEST no {PR}",
            "REQUEST /investigate owner/repo How does the cache work"))
        lines = self.drain()
        self.assertEqual(lines, [f"{PR}: declined"])
        self.assertEqual(scan.load()["declined"], [PR])
        self.assertEqual(self.inbox_texts(), [
            f"REQUEST go {ISSUE}",
            "REQUEST /investigate owner/repo How does the cache work"])
        self.assertEqual(self.spawns(), [])

    def test_a_paused_drain_queues_a_tell_to_an_idle_agent_and_holds_the_go(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "fixing", "pr": 31}},
                  paused=True, inbox=inbox(f"REQUEST go {ISSUE}",
                                           f"REQUEST tell {PR} -- build the site"))
        self.assertEqual(self.drain()[0],
                         f"{PR}: message queued, waits for a slot (paused)")
        self.assertEqual(self.inbox_texts(), [f"REQUEST go {ISSUE}"])
        self.assertEqual(self.texts(), [])
        self.assertEqual(len(scan.load()["pending_sends"]), 1)

    def test_plan_says_a_tell_would_be_handled(self):
        self.save({}, inbox=inbox(f"REQUEST tell {PR} -- build the site"))
        self.assertEqual(self.drain("plan"), ["would handle: tell " + PR + " -- build the site"])
        self.assertEqual(self.texts(), [])

    def test_a_paused_drain_runs_remove_at_once(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}},
                  paused=True, inbox=inbox(f"REQUEST remove {PR}"))
        self.assertEqual(self.drain(), [f"{PR}: removed"])
        self.assertEqual(self.inbox_texts(), [])
        self.assertNotIn(PR, scan.load()["items"])

    def test_a_paused_drain_holds_a_re_review_in_the_inbox(self):
        self.save({PR: {"mode": "comment", "branch": "feat/b", "session": "w9",
                        "worktree": "/wt/feat-b", "phase": "fixing", "pr": 31,
                        "reviewed_sha": OLD, "review_rounds": 1}},
                  paused=True, inbox=inbox("REQUEST re-review " + PR))
        self.assertEqual(self.drain(), [])
        self.assertEqual(self.inbox_texts(), [f"REQUEST re-review {PR}"])
        self.assertEqual(self.addresses(), [])

    def test_a_held_re_review_runs_on_resume(self):
        self.save({PR: {"mode": "comment", "branch": "feat/b", "session": "w9",
                        "worktree": "/wt/feat-b", "phase": "fixing", "pr": 31,
                        "reviewed_sha": OLD, "review_rounds": 1}},
                  paused=True, inbox=inbox("REQUEST re-review " + PR, "REQUEST resume"))
        lines = self.drain()
        self.assertEqual(lines[0], "resumed")
        self.assertEqual(self.inbox_texts(), [])
        self.assertEqual(self.addresses(), ["herdr:w9"])

    def test_resume_in_the_same_drain_releases_the_held_go(self):
        self.save({}, paused=True, inbox=inbox(f"REQUEST go {ISSUE}",
                                               "REQUEST resume"))
        lines = self.drain()
        self.assertEqual(lines[0], "resumed")
        self.assertIn(f"{ISSUE}: sent work", lines[1])
        self.assertEqual(self.inbox_texts(), [])

    def test_a_wind_down_hold_is_consumed_and_the_confirmed_request_starts(self):
        self.snapshot(rows=[{"kind": "PROPOSE", "key": ISSUE, "title": "Add login"}])
        self.save({}, inbox=inbox(f"REQUEST go {ISSUE}"))
        with mock.patch.object(scan, "wind_down", return_value="yes"):
            lines = self.drain()
        self.assertEqual(lines, [f"{ISSUE} held (wind-down): Add login"])
        self.assertEqual((self.inbox_texts(), self.spawns()), ([], []))
        self.save({}, inbox=inbox(f"REQUEST go {ISSUE} (confirmed past wind-down)"))
        with mock.patch.object(scan, "wind_down", return_value="yes"):
            self.drain()
        self.assertEqual(len(self.spawns()), 1)

    def test_a_start_at_the_cap_waits_in_the_inbox_and_starts_when_a_slot_frees(self):
        self.snapshot(rows=[{"kind": "PROPOSE", "key": ISSUE, "title": "Add login"}])
        self.save(self.full_items(), inbox=inbox(f"REQUEST go {ISSUE}"))
        with mock.patch.object(scan, "wind_down", return_value=None):
            self.assertEqual(self.drain(), [])
            self.assertEqual(self.drain(), [])
            self.assertEqual(self.inbox_texts(), [f"REQUEST go {ISSUE}"])
            self.assertEqual(scan.load()["inbox"][0]["waiting"], "cap")
            self.assertEqual(self.events().count('"kind": "queued"'), 1)
            self.assertEqual(self.spawns(), [])
            self.free_a_slot()
            self.drain()
        self.assertEqual(self.inbox_texts(), [])
        self.assertEqual(len(self.spawns()), 1)

    def test_a_later_request_passes_a_go_that_waits_at_the_cap(self):
        self.save(self.full_items(), inbox=inbox(f"REQUEST go {ISSUE}",
                                                 f"REQUEST no {PR}"))
        self.assertEqual(self.drain(), [f"{PR}: declined"])
        self.assertEqual(self.inbox_texts(), [f"REQUEST go {ISSUE}"])
        self.assertEqual(self.spawns(), [])

    def test_a_confirmed_go_starts_over_the_cap(self):
        self.snapshot(rows=[{"kind": "PROPOSE", "key": ISSUE, "title": "Add login"}])
        self.save(self.full_items(), inbox=inbox(f"REQUEST go {ISSUE} (confirmed over cap)"))
        with mock.patch.object(scan, "wind_down", return_value=None):
            self.drain()
        self.assertEqual((self.inbox_texts(), len(self.spawns())), ([], 1))

    def test_a_re_review_of_an_item_at_work_passes_the_cap(self):
        at_work = {"mode": "comment", "branch": "feat/b", "session": "w9",
                   "worktree": "/wt/feat-b", "phase": "fixing", "pr": 31,
                   "reviewed_sha": OLD, "review_rounds": 1, "added": int(time.time())}
        self.save({**self.full_items(scan.MAX_ACTIVE - 1), PR: at_work},
                  inbox=inbox("REQUEST re-review " + PR))
        self.drain()
        self.assertEqual(self.inbox_texts(), [])
        self.assertEqual(self.addresses(), ["herdr:w9"])

    def test_a_go_for_a_tracked_item_is_refused_at_the_cap(self):
        idle = {"mode": "fix", "branch": "feat/b", "session": "w8", "phase": "fixing",
                "pr": 31, "added": 1}
        self.save({**self.full_items(), PR: idle}, inbox=inbox(f"REQUEST go {PR}"))
        self.assertEqual(self.drain(), [f"go {PR} refused: already tracked as {PR}"])
        self.assertEqual(self.inbox_texts(), [])
        self.assertEqual(self.spawns(), [])

    def test_an_unconfirmed_go_past_wind_down_at_the_cap_is_held_and_consumed(self):
        self.save(self.full_items(), inbox=inbox(f"REQUEST go {ISSUE}"))
        with mock.patch.object(scan, "wind_down", return_value="yes"):
            lines = self.drain()
        self.assertIn("held (wind-down)", lines[0])
        self.assertEqual((self.inbox_texts(), self.spawns()), ([], []))

    def test_the_reserve_counts_only_the_requests_that_would_start(self):
        now = int(time.time())
        comment_busy = {"mode": "comment", "session": "w5", "phase": "fixing",
                        "review_rounds": 1, "added": now}
        idle = {"mode": "comment", "branch": "feat/b", "session": "w9", "phase": "fixing",
                "pr": 31, "review_rounds": 1, "reviewed_sha": OLD, "added": 1}
        busy_key = f"{REPO}#50"
        self.save({PR: idle, busy_key: comment_busy}, inbox=inbox(
            f"REQUEST go {PR}", f"REQUEST go {ISSUE}", f"REQUEST re-review {PR}",
            f"REQUEST re-review {busy_key}"))
        ctx = engine.Ctx(dry_run=True, sent_keys=set(), log=lambda *a, **k: None,
                         rows=[], live={})
        self.assertEqual(engine._inbox_asks(scan.load(), ctx), 2)

    def test_a_re_review_at_the_cap_waits_in_the_inbox(self):
        idle = {"mode": "comment", "branch": "feat/b", "session": "w9",
                "worktree": "/wt/feat-b", "phase": "fixing", "pr": 31,
                "reviewed_sha": OLD, "review_rounds": 1, "added": 1}
        self.save({**self.full_items(), PR: idle}, inbox=inbox("REQUEST re-review " + PR))
        self.assertEqual(self.drain(), [])
        self.assertEqual(self.inbox_texts(), [f"REQUEST re-review {PR}"])
        self.assertEqual(self.addresses(), [])

    def test_a_request_that_raises_does_not_end_the_drain(self):
        self.save({}, inbox=inbox(f"REQUEST no {PR}", "REQUEST pause"))
        with mock.patch.dict(engine.HANDLERS, {"no": mock.Mock(
                side_effect=RuntimeError("boom"))}):
            lines = self.drain()
        self.assertEqual(lines, ["no failed: RuntimeError: boom", "paused"])
        self.assertIn('"kind": "request-failed"', self.events())
        self.assertTrue(scan.load()["paused"])

    def test_the_budget_stops_the_inbox_and_leaves_what_is_left(self):
        self.save({}, inbox=inbox(f"REQUEST no {PR}"))
        lines = engine.drain("on", 0, clock=lambda: engine.ACT_BUDGET_SECS)
        self.assertEqual(lines, ["budget spent: the inbox waits for the next drain"])
        self.assertEqual(self.inbox_texts(), [f"REQUEST no {PR}"])

    def test_plan_lists_what_it_would_do_and_changes_nothing(self):
        self.save({}, paused=False, inbox=inbox(
            f"REQUEST no {PR}", f"OCTOPILOT {PR} ready {HEAD} done"))
        before = scan.load()
        lines = self.drain(mode="plan")
        self.assertEqual(lines, [
            f"would handle: no {PR}",
            f"would drop (agent report, already on its item): OCTOPILOT {PR} ready {HEAD} done"])
        self.assertEqual(scan.load(), before)
        self.assertEqual(self.addresses(), [])

    def test_plan_says_whether_a_start_would_be_refused_or_would_wait(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}},
                  inbox=inbox(f"REQUEST go {PR}"))
        with mock.patch.object(scan, "wind_down", return_value=None):
            self.assertEqual(self.drain(mode="plan"),
                             [f"would refuse (already tracked as {PR}): go {PR}"])
        self.save(self.full_items(), inbox=inbox(f"REQUEST go {ISSUE}"))
        with mock.patch.object(scan, "wind_down", return_value=None):
            self.assertEqual(self.drain(mode="plan"),
                             [f"would wait for a slot: go {ISSUE}"])
        self.assertEqual(self.inbox_texts(), [f"REQUEST go {ISSUE}"])

    def test_plan_logs_hold_and_unhold_without_acting(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}},
                  inbox=inbox(f"REQUEST hold {PR} later", f"REQUEST park {PR}",
                              f"REQUEST unhold {PR}"))
        before = scan.load()
        self.assertEqual(self.drain(mode="plan"), [
            f"would handle: hold {PR} later",
            f"would handle: park {PR}",
            f"would handle: unhold {PR}"])
        self.assertEqual(scan.load(), before)
        self.assertFalse(os.path.exists(scan.EVENTS_FILE))

    def test_the_drain_runs_hold_then_unhold_in_order(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}},
                  inbox=inbox(f"REQUEST hold {PR} later", f"REQUEST unhold {PR}",
                              f"REQUEST unhold {PR}"))
        lines = self.drain()
        self.assertIn("gives its slot back once its agent stops", lines[0])
        self.assertIn("holds a slot again", lines[1])
        self.assertIn("refused:", lines[2])
        self.assertEqual(self.inbox_texts(), [])

    def test_plan_shows_a_paused_hold(self):
        self.save({}, paused=True, inbox=inbox(f"REQUEST go {ISSUE}"))
        self.assertEqual(self.drain(mode="plan"),
                         [f"held while paused: go {ISSUE}"])
        self.assertEqual(self.inbox_texts(), [f"REQUEST go {ISSUE}"])

    def test_plan_holds_a_paused_re_review(self):
        self.save({PR: {"mode": "comment", "branch": "feat/b", "session": "w9",
                        "phase": "fixing", "pr": 31}},
                  paused=True, inbox=inbox(f"REQUEST re-review {PR}"))
        self.assertEqual(self.drain(mode="plan"), [f"held while paused: re-review {PR}"])
        self.assertEqual(self.inbox_texts(), [f"REQUEST re-review {PR}"])

    def test_one_send_per_item_when_a_request_and_the_queue_touch_it(self):
        self.save({PR: {"mode": "comment", "branch": "feat/b", "session": "w9",
                        "worktree": "/wt/feat-b", "phase": "fixing", "pr": 31,
                        "reviewed_sha": OLD, "review_rounds": 1}},
                  inbox=inbox("REQUEST re-review " + PR),
                  pending_sends=[{"key": PR, "template": "address-feedback",
                                  "subs": {"REPO": REPO, "PR": 31,
                                           "BRANCH": "feat/b", "BASE": "main"},
                                  "at": int(time.time()), "tries": 0, "error": None,
                                  "reason": "feedback"}])
        self.drain()
        self.assertEqual(self.addresses(), ["herdr:w9"])
        self.assertEqual(len(scan.load()["pending_sends"]), 1)
        self.drain()
        self.assertEqual(self.addresses(), ["herdr:w9", "herdr:w9"])
        self.assertEqual(scan.load()["pending_sends"], [])

    def test_a_waiting_go_takes_the_slot_before_a_queued_send(self):
        # Not w9: the stand's spawn takes that session, and one identity holds one slot.
        idle = {"mode": "fix", "branch": "feat/b", "session": "w8", "phase": "fixing",
                "pr": 31, "added": 1}
        self.snapshot(rows=[{"kind": "PROPOSE", "key": ISSUE, "title": "Add login"}])
        self.save({**self.full_items(), PR: idle}, inbox=inbox(f"REQUEST go {ISSUE}"),
                  pending_sends=[{"key": PR, "template": "address-feedback",
                                  "subs": {"REPO": REPO, "PR": 31, "BRANCH": "feat/b",
                                           "BASE": "main"},
                                  "at": int(time.time()), "tries": 0, "error": None,
                                  "reason": "feedback"}])
        with mock.patch.object(scan, "wind_down", return_value=None):
            self.drain()
            self.assertEqual((self.addresses(), self.spawns()), ([], []))
            self.free_a_slot()
            self.drain()
        self.assertEqual(len(self.spawns()), 1)
        self.assertNotIn("herdr:w8", self.addresses())
        [entry] = scan.load()["pending_sends"]
        self.assertEqual(entry["tries"], 0)

    def test_drain_is_off_unless_the_engine_is_on(self):
        self.save({}, inbox=inbox(f"REQUEST no {PR}"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(scan.drain(["drain"]), 0)
        self.assertIn("engine off here", out.getvalue())
        self.assertEqual(self.inbox_texts(), [f"REQUEST no {PR}"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            scan.drain(["drain", "--quiet"])
        self.assertEqual(out.getvalue(), "")

    def test_drain_does_nothing_while_the_octopilot_space_is_closed(self):
        self.save({}, inbox=inbox(f"REQUEST go {ISSUE}"))
        out = io.StringIO()
        with mock.patch.object(scan, "octopilot_closed", return_value=True), \
                mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "on"}), \
                contextlib.redirect_stdout(out):
            self.assertEqual(scan.drain(["drain"]), 0)
        self.assertIn("octopilot closed: nothing drained", out.getvalue())
        self.assertEqual(self.inbox_texts(), [f"REQUEST go {ISSUE}"])
        self.assertEqual(self.spawns(), [])

    def test_drain_plan_mode_prints_and_changes_nothing(self):
        self.save({}, inbox=inbox(f"REQUEST no {PR}"))
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "on"}), \
                contextlib.redirect_stdout(out):
            scan.drain(["drain", "--plan"])
        self.assertEqual(out.getvalue().strip(), f"would handle: no {PR}")
        self.assertEqual(self.inbox_texts(), [f"REQUEST no {PR}"])
        self.assertEqual(scan.load()["declined"], [])

    def test_a_drain_that_finds_exec_lock_held_leaves_the_inbox_alone(self):
        self.save({}, inbox=inbox(f"REQUEST no {PR}"))
        out = io.StringIO()
        with open(scan.EXEC_LOCK, "w") as held, \
                mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "on"}), \
                contextlib.redirect_stdout(out):
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            self.assertEqual(scan.drain(["drain"]), 0)
        self.assertIn("engine busy", out.getvalue())
        self.assertEqual(self.inbox_texts(), [f"REQUEST no {PR}"])

    def test_drain_is_self_locking(self):
        self.assertIn("drain", scan.SELF_LOCKING)


if __name__ == "__main__":
    unittest.main()
