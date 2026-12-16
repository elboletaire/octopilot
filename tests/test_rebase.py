"""The engine's rebases: a REBASE row, the cap on running rebases, the queued
ones, a restack at the cap, and the rebase request. Each runs against the scratch
state of tests/stand.py, with GitHub, herdr and git faked."""
import time
import unittest
from unittest import mock

import scan
from engine import (Action, Ctx, deliver_pending, execute, parse_request,
                    rebases_running, revalidate_row)
from tests.stand import HEAD, REPO, RequestCase

A, B, C = f"{REPO}#31", f"{REPO}#32", f"{REPO}#33"
STACK = f"{REPO}#9"
NOW = int(time.time())


def fix_item(pr, session, **kw):
    it = {"mode": "fix", "branch": f"feat/{pr}", "session": session, "pr": pr,
          "worktree": f"/wt/{pr}", "phase": "working"}
    it.update(kw)
    return it


def running(at=NOW, **kw):
    """An item whose rebase went out at `at` and has not reported yet."""
    return dict(rebase={"at": at, "by": "engine", "head": None}, **kw)


class RebaseCase(RequestCase):
    def setUp(self):
        super().setUp()
        cap = mock.patch.object(scan, "REBASE_MAX_CONCURRENT", 2)
        cap.start()
        self.addCleanup(cap.stop)

    def run_engine(self, action, rows=()):
        ctx = Ctx(dry_run=False, sent_keys=set(), log=self.log, rows=list(rows))
        return execute(action, ctx)

    def drain_queue(self, rows=()):
        ctx = Ctx(dry_run=False, sent_keys=set(), log=self.log, rows=list(rows))
        return deliver_pending(ctx)

    def silent(self, **kw):
        """An item whose rebase went out on an unchanged head and never reported."""
        old = NOW - scan.AGENT_STALL_MIN * 60 - 60
        return fix_item(31, "w9", rebase={"at": old, "by": "engine", "head": HEAD[:7]},
                        last_seen=old, **kw)

    def report(self, key, at):
        state = scan.load()
        state["items"][key]["last_report"] = {"state": "DONE", "sha": HEAD, "msg": "",
                                              "at": at}
        scan.save(state)


class RebaseRowTest(RebaseCase):
    def test_rebase_row_sends_the_rebase_and_stamps_its_head(self):
        self.save({A: fix_item(31, "w9")})
        out = self.run_engine(Action("rebase", A, {"head": "new5678"}))
        self.assertEqual(out, f"{A}: sent rebase")
        self.assertEqual(self.addresses(), ["herdr:w9"])
        mark = scan.load()["items"][A]["rebase"]
        self.assertEqual((mark["by"], mark["head"]), ("engine", "new5678"))
        self.assertGreater(mark["at"], 0)

    def test_a_stack_gets_the_rebase_stack_prompt(self):
        self.save({STACK: fix_item(9, "w9", stack=[{"pr": 9, "branch": "feat/a"},
                                                   {"pr": 10, "branch": "feat/b"}])})
        out = self.run_engine(Action("rebase", STACK, {"head": "new5678"}))
        self.assertEqual(out, f"{STACK}: sent rebase-stack")

    def test_a_third_row_waits_at_the_cap_with_nothing_queued(self):
        self.save({A: fix_item(31, "w9", **running()),
                   B: fix_item(32, "w8", **running()),
                   C: fix_item(33, "w7")})
        out = self.run_engine(Action("rebase", C, {"head": "new5678"}))
        self.assertEqual(out, f"{C}: rebase waits for a slot (max 2)")
        self.assertEqual(self.addresses(), [])
        self.assertEqual(scan.load()["pending_sends"], [])
        self.assertNotIn("rebase", scan.load()["items"][C])

    def test_a_report_frees_a_slot(self):
        self.save({A: fix_item(31, "w9", **running()),
                   B: fix_item(32, "w8", **running(), last_report={"at": NOW + 5}),
                   C: fix_item(33, "w7")})
        self.assertEqual(rebases_running(scan.load(), [], {}), {A})
        self.assertEqual(self.run_engine(Action("rebase", C, {"head": "new5678"})),
                         f"{C}: sent rebase")

    def test_a_stalled_row_frees_its_slot(self):
        self.save({A: fix_item(31, "w9", **running()),
                   B: fix_item(32, "w8", **running())})
        stalled = [{"kind": "STALLED", "key": A, "fields": {}}]
        self.assertEqual(rebases_running(scan.load(), stalled, {}), {B})

    def test_a_silent_rebase_frees_its_slot_once_it_ages_out(self):
        # The head never moved, so no STALLED row ever comes: only the age frees it.
        self.save({A: self.silent(), B: fix_item(32, "w8", **running()),
                   C: fix_item(33, "w7")})
        self.assertEqual(rebases_running(scan.load(), [], {}), {B})
        self.assertEqual(self.run_engine(Action("rebase", C, {"head": "new5678"})),
                         f"{C}: sent rebase")

    def test_a_silent_rebase_whose_agent_runs_keeps_its_slot(self):
        self.save({A: self.silent()})
        live = {"w9": {"state": "running"}}
        self.assertEqual(rebases_running(scan.load(), [], live), {A})
        self.assertEqual(rebases_running(scan.load(), [], {}), set())

    def test_a_queued_rebase_reserves_a_slot_against_a_row(self):
        self.save({A: fix_item(31, "w9", **running()),
                   B: fix_item(32, "w8"),
                   C: fix_item(33, "w7")},
                  pending_sends=[{"key": B, "template": "rebase", "subs": {}, "at": NOW,
                                  "tries": 0, "error": None, "reason": "rebase"}])
        out = self.run_engine(Action("rebase", C, {"head": "new5678"}))
        self.assertEqual(out, f"{C}: rebase waits for a slot (max 2)")
        self.assertEqual(self.addresses(), [])


class QueuedRebaseTest(RebaseCase):
    def entry(self, key, reason, **kw):
        e = {"key": key, "template": "rebase", "subs": {"REPO": REPO, "PR": 32,
                                                         "BRANCH": "feat/32",
                                                         "BASE": "main"},
             "at": int(time.time()), "tries": 0, "error": None, "reason": reason}
        e.update(kw)
        return e

    def test_a_queued_manual_rebase_waits_then_goes_and_stamps_you(self):
        mark = {"op": "rebase", "by": "you", "head": "new5678"}
        self.save({A: fix_item(31, "w9", **running()),
                   B: fix_item(32, "w8", **running()),
                   C: fix_item(33, "w7")},
                  pending_sends=[self.entry(C, "rebase", mark=mark)])
        out = self.drain_queue()
        self.assertEqual(out, [f"{C}: rebase waits for a rebase slot"])
        self.assertEqual(self.addresses(), [])
        self.assertEqual(len(scan.load()["pending_sends"]), 1)
        self.report(A, NOW + 5)
        self.assertEqual(self.drain_queue(), [f"{C}: sent"])
        self.assertEqual(self.addresses(), ["herdr:w7"])
        self.assertEqual(scan.load()["items"][C]["rebase"]["by"], "you")
        self.assertEqual(scan.load()["pending_sends"], [])

    def test_a_queued_restack_is_sent_with_restack_from_when_a_slot_frees(self):
        self.prs = {9: {"state": "MERGED", "headRefOid": "top9sha"},
                    10: {"state": "OPEN", "headRefOid": "h10"},
                    11: {"state": "OPEN", "headRefOid": "h11"}}
        self.save({A: fix_item(31, "w9", **running()),
                   B: fix_item(32, "w8", **running()),
                   STACK: fix_item(9, "w3", stack=[{"pr": 9, "branch": "feat/a"},
                                                   {"pr": 10, "branch": "feat/b"},
                                                   {"pr": 11, "branch": "feat/c"}])})
        out = self.run_engine(Action("restack", STACK, {}))
        new_key = f"{REPO}#10"
        self.assertEqual(out, f"{new_key}: rebase-stack queued, waits for a rebase "
                              "slot (max 2)")
        self.assertEqual([p["reason"] for p in scan.load()["pending_sends"]],
                         ["restack"])
        self.report(B, NOW + 5)
        self.assertEqual(self.drain_queue(), [f"{new_key}: sent"])
        self.assertIn("top9sha", self.texts()[-1])
        self.assertEqual(scan.load()["pending_sends"], [])


class RebaseRequestTest(RebaseCase):
    def test_rebase_request_queues_now_and_stamps_you_with_the_row_head(self):
        self.save({A: fix_item(31, "w9")})
        self.snapshot(rows=[{"key": A, "kind": "READY", "fields": {"head": "new5678"}}])
        self.assertEqual(self.handle(f"rebase {A}"), f"{A}: sent rebase")
        self.assertEqual(self.addresses(), ["herdr:w9"])
        mark = scan.load()["items"][A]["rebase"]
        self.assertEqual((mark["by"], mark["head"]), ("you", "new5678"))

    def test_a_row_without_a_head_stamps_none(self):
        self.save({A: fix_item(31, "w9")})
        self.snapshot(rows=[{"key": A, "kind": "HOLD", "fields": {}}])
        self.handle(f"rebase {A}")
        self.assertIsNone(scan.load()["items"][A]["rebase"]["head"])

    def test_refusals(self):
        cases = [
            ("untracked", {}, "not tracked"),
            ("comment", {A: fix_item(31, "w9", mode="comment")},
             "only your own PRs are rebased"),
            ("held", {A: fix_item(31, "w9", hold={"by": "you", "reason": "",
                                                    "since": 1})},
             "on hold: resume it first"),
            ("no agent", {A: fix_item(31, "")},
             "no live agent: restore or focus it first"),
            ("running", {A: fix_item(31, "w9", **running())}, "already rebasing"),
        ]
        for name, items, reason in cases:
            with self.subTest(name):
                self.save(items)
                self.assertEqual(self.handle(f"rebase {A}"),
                                 f"rebase {A} refused: {reason}")
        self.assertEqual(self.addresses(), [])

    def test_a_merged_row_refuses(self):
        self.save({A: fix_item(31, "w9")})
        self.snapshot(rows=[{"key": A, "kind": "MERGED", "fields": {}}])
        self.assertEqual(self.handle(f"rebase {A}"),
                         f"rebase {A} refused: MERGED rows can't be rebased")


class RebaseCollisionTest(RebaseCase):
    def queued_restack(self, key):
        return {"key": key, "template": "rebase-stack", "subs": {}, "at": NOW,
                "tries": 0, "error": None, "reason": "restack"}

    def test_a_rebase_row_waits_behind_a_queued_restack(self):
        self.save({A: fix_item(31, "w9")}, pending_sends=[self.queued_restack(A)])
        out = self.run_engine(Action("rebase", A, {"head": "new5678"}))
        self.assertEqual(out, f"{A}: rebase deferred, a rebase is already running or "
                              "queued")
        self.assertEqual(self.addresses(), [])
        self.assertNotIn("rebase", scan.load()["items"][A])
        self.assertEqual([p["reason"] for p in scan.load()["pending_sends"]],
                         ["restack"])

    def test_a_rebase_row_waits_behind_a_running_manual_rebase(self):
        self.save({A: fix_item(31, "w9", rebase={"at": NOW, "by": "you", "head": None})})
        out = self.run_engine(Action("rebase", A, {"head": "new5678"}))
        self.assertIn("deferred", out)
        self.assertEqual(self.addresses(), [])
        self.assertIsNone(scan.load()["items"][A]["rebase"]["head"])

    def test_b_refuses_beside_a_queued_restack(self):
        self.save({A: fix_item(31, "w9")}, pending_sends=[self.queued_restack(A)])
        self.assertEqual(self.handle(f"rebase {A}"), f"rebase {A} refused: already queued")
        self.assertEqual([p["reason"] for p in scan.load()["pending_sends"]],
                         ["restack"])


class RebaseFailedSendTest(RebaseCase):
    def check_queued_not_stamped(self, out):
        self.assertIn("queued", out)
        self.assertNotIn("rebase", scan.load()["items"][A])
        pending = scan.load()["pending_sends"]
        self.assertEqual([p["reason"] for p in pending], ["rebase"])
        self.assertEqual(pending[0]["mark"]["op"], "rebase")

    def test_a_raising_send_stamps_nothing_and_queues_one_rebase(self):
        self.save({A: fix_item(31, "w9")})
        with mock.patch.object(scan, "send_item", side_effect=RuntimeError("boom")):
            out = self.run_engine(Action("rebase", A, {"head": "new5678"}))
        self.check_queued_not_stamped(out)

    def test_a_non_zero_send_stamps_nothing_and_queues_one_rebase(self):
        self.save({A: fix_item(31, "w9")})
        with mock.patch.object(scan, "send_item", return_value=1):
            out = self.run_engine(Action("rebase", A, {"head": "new5678"}))
        self.check_queued_not_stamped(out)


class RebaseHeadFallbackTest(RebaseCase):
    def test_a_ready_row_gives_its_head_to_a_manual_rebase(self):
        self.save({A: fix_item(31, "w9")})
        self.snapshot(rows=[{"key": A, "kind": "READY", "head": "new5678", "fields": {}}])
        self.handle(f"rebase {A}")
        self.assertEqual(scan.load()["items"][A]["rebase"]["head"], "new5678")


class RebaseParseAndRevalidateTest(unittest.TestCase):
    def test_rebase_takes_one_target(self):
        self.assertEqual(parse_request(f"rebase {A}").verb, "rebase")
        self.assertEqual(parse_request(f"rebase {A}").args, (A,))

    def row(self, head="new5678", key=A):
        return {"kind": "REBASE", "key": key, "fields": {"head": head}}

    def test_a_held_item_drops_its_rebase_row(self):
        state = {"items": {A: fix_item(31, "w9", hold={"by": "you"})}}
        self.assertFalse(revalidate_row(self.row(), state))

    def test_a_row_for_a_head_already_covered_is_dropped(self):
        state = {"items": {A: fix_item(31, "w9", rebase={"at": NOW, "by": "engine",
                                                         "head": "new5678"})}}
        self.assertFalse(revalidate_row(self.row(), state))
        self.assertTrue(revalidate_row(self.row(head="abc1234"), state))

    def test_an_untracked_or_comment_row_is_dropped(self):
        self.assertFalse(revalidate_row(self.row(), {"items": {}}))
        state = {"items": {A: fix_item(31, "w9", mode="comment")}}
        self.assertFalse(revalidate_row(self.row(), state))


if __name__ == "__main__":
    unittest.main()
