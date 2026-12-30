"""The slot accounting and the gate: which items hold a slot, what slots_in_use
counts, what waits for one at MAX_ACTIVE, and what the snapshot publishes.
"""
import contextlib
import io
import time
import unittest
from unittest import mock

from tests import fake
from tests.stand import HEAD, REPO, RequestCase
import scan
from engine import (BLOCKED, SENT_GRACE_SECS, Action, _handle, _record_waiting,
                    _reserved_slots, busy_items, deliver_pending, execute, parse_request,
                    run_rows, slots_in_use, work_queue)

NOW = int(time.time())
K = "o/r#1"
SILENT = NOW - scan.AGENT_STALL_MIN * 60 - 60


def item(**kw):
    it = {"mode": "fix", "session": "s1", "driver": "agent"}
    it.update(kw)
    return it


def busy(items, live=None, rows=(), now=NOW):
    return busy_items({"items": items}, list(rows), live or {}, now)


class BusyItemsTest(unittest.TestCase):
    def test_a_running_or_asking_agent_is_busy(self):
        items = {K: item(), "o/r#2": item(session="s2")}
        live = {"s1": {"state": "running"}, "s2": {"state": "waiting"}}
        self.assertEqual(busy(items, live), {K, "o/r#2"})

    def test_an_idle_item_with_no_prompt_is_not_busy(self):
        self.assertEqual(busy({K: item()}, {"s1": {"state": "idle"}}), set())

    def test_a_fresh_agent_prompt_holds_its_slot_until_a_report(self):
        it = item(sent_at=NOW, last_seen=NOW)
        self.assertEqual(busy({K: it}), {K})
        it["last_report"] = {"at": NOW, "state": "DONE"}
        self.assertEqual(busy({K: it}), {K})
        it["last_report"] = {"at": NOW + 1, "state": "DONE"}
        self.assertEqual(busy({K: it}), set())

    def test_a_stalled_row_frees_an_agent_prompt(self):
        stalled = [{"kind": "STALLED", "key": K}]
        self.assertEqual(busy({K: item(sent_at=NOW)}, rows=stalled), set())
        it = item(sent_at=NOW, prev_keys=["o/r#0"])
        stalled = [{"kind": "STALLED", "key": "o/r#0"}]
        self.assertEqual(busy({K: it}, rows=stalled), set())

    def test_a_silent_agent_frees_its_slot_past_the_stall_limit(self):
        self.assertEqual(busy({K: item(sent_at=SILENT, last_seen=SILENT)}), set())
        self.assertEqual(busy({K: item(sent_at=SILENT, last_seen=NOW)}), {K})

    def test_a_silent_agent_that_still_runs_stays_busy(self):
        it = item(sent_at=SILENT, last_seen=SILENT)
        self.assertEqual(busy({K: it}, {"s1": {"state": "running"}}), {K})

    def test_an_orchestrator_prompt_holds_its_slot_for_the_grace_only(self):
        it = item(driver="orchestrator", sent_at=NOW)
        self.assertEqual(busy({K: it}), {K})
        self.assertEqual(busy({K: it}, now=NOW + SENT_GRACE_SECS), set())

    def test_a_held_item_counts_by_live_state_only(self):
        it = item(sent_at=NOW, hold={"by": "me", "reason": "wait", "since": NOW})
        self.assertEqual(busy({K: it}, {"s1": {"state": "idle"}}), set())
        self.assertEqual(busy({K: it}, {"s1": {"state": "running"}}), {K})

    def test_added_stands_in_for_a_missing_sent_at(self):
        self.assertEqual(busy({K: item(added=NOW)}), {K})

    def test_an_errored_agent_holds_no_slot(self):
        it = item(sent_at=NOW)
        live = {"s1": {"state": "waiting", "status": "error"}}
        self.assertEqual(busy({K: it}, live), set())
        self.assertEqual(busy({K: item()}, live), set())

    def test_a_blocked_herdr_agent_is_busy(self):
        live = {"s1": {"state": "waiting", "status": "blocked"}}
        self.assertEqual(busy({K: item()}, live), {K})


class SlotsInUseTest(unittest.TestCase):
    def test_an_untracked_running_session_counts_and_an_idle_one_does_not(self):
        snap = {"rows": [], "untracked_sessions": ["u1", "u2"]}
        live = {"u1": {"state": "running"}, "u2": {"state": "idle"}}
        self.assertEqual(slots_in_use({"items": {}}, snap, live), 1)

    def test_items_and_untracked_sessions_add_up(self):
        state = {"items": {K: item()}}
        snap = {"rows": [], "untracked_sessions": ["u1"]}
        live = {"s1": {"state": "running"}, "u1": {"state": "running"}}
        self.assertEqual(slots_in_use(state, snap, live, NOW), 2)


class WorkQueueTest(unittest.TestCase):
    def test_the_queue_runs_starts_then_sends_then_waiting_rows(self):
        state = {"registry": {"o/r": {"path": "/x", "base": "main"}},
                 "items": {"o/r#1": item(session="s1", added=1),
                           "o/r#9": item(session="s9", added=NOW)},
                 "pending_sends": [
                     {"key": "o/r#1", "template": "t", "reason": "feedback", "at": 7},
                     {"key": "o/r#9", "template": "t", "reason": "feedback", "at": 8}],
                 "waiting": {"o/r#5": {"kind": "REVIEW", "since": 3}},
                 "inbox": [{"at": 5, "text": "REQUEST go o/r!12"},
                           {"at": 6, "text": "REQUEST /investigate o/r why"}]}
        self.assertEqual(work_queue(state, [], {}, "on"), [
            {"key": "o/r!12", "what": "go", "since": 5, "source": "inbox", "user": False},
            {"key": None, "what": "investigate", "since": 6, "source": "inbox",
             "user": False},
            {"key": "o/r#1", "what": "feedback", "since": 7, "source": "send",
             "user": False},
            {"key": "o/r#5", "what": "REVIEW", "since": 3, "source": "row", "user": False}])

    def test_plan_and_off_list_no_waiting_row(self):
        state = {"items": {}, "waiting": {"o/r#5": {"kind": "REVIEW", "since": 3}}}
        self.assertEqual(work_queue(state, [], {}, "plan"), [])
        self.assertEqual(work_queue(state, [], {}, "off"), [])

    def test_a_send_with_an_error_is_not_queued(self):
        state = {"registry": {"o/r": {"path": "/x", "base": "main"}},
                 "items": {"o/r#1": item(session="s1", added=1)},
                 "pending_sends": [{"key": "o/r#1", "template": "t", "reason": "feedback",
                                    "at": 7, "error": "send failed: boom"}]}
        self.assertEqual(work_queue(state, [], {}, "on"), [])

    def test_a_blocked_send_is_still_queued(self):
        state = {"registry": {"o/r": {"path": "/x", "base": "main"}},
                 "items": {"o/r#1": item(session="s1", added=1)},
                 "pending_sends": [{"key": "o/r#1", "template": "t", "reason": "feedback",
                                    "at": 7, "error": BLOCKED}]}
        self.assertEqual([q["source"] for q in work_queue(state, [], {}, "on")], ["send"])


class SendItemTest(unittest.TestCase):
    def setUp(self):
        world = fake.fake_world()
        world.__enter__()
        self.addCleanup(world.__exit__, None, None, None)
        for name, value in (("address_of", "hc:1"), ("send_to", (True, None))):
            patch = mock.patch.object(scan, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_send_item_stamps_sent_at(self):
        state = {"items": {K: item(session="s1")}}
        scan.save(state)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(scan.send_item(state, K, "go on"), 0)
        self.assertTrue(NOW <= state["items"][K]["sent_at"] <= int(time.time()))
        self.assertEqual(state["items"][K]["sent_at"], state["items"][K]["last_seen"])


class RebootStampTest(unittest.TestCase):
    def test_reboot_stamps_sent_at(self):
        backend = mock.Mock(prefix="herdr:")
        backend.target.return_value = "w9"
        backend.wait_idle.return_value = (0, "")
        with fake.fake_world(backend_for=lambda session: backend,
                             send_to=(True, None)):
            state = {"items": {K: item(session="s1", phase="idle")}}
            scan.save(state)
            before = int(time.time())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(scan.reboot(state, K), 0)
        self.assertTrue(before <= state["items"][K]["sent_at"] <= int(time.time()))


class GateTest(RequestCase):
    """The cap at MAX_ACTIVE = 2, with two running agents (w1, w2) unless a test
    says otherwise. The sends go to herdr:<session>."""

    def setUp(self):
        super().setUp()
        cap = mock.patch.object(scan, "MAX_ACTIVE", 2)
        cap.start()
        self.addCleanup(cap.stop)
        self.live = {"w1": {"state": "running"}, "w2": {"state": "running"}}
        live = mock.patch.object(scan, "all_live", side_effect=lambda: self.live)
        live.start()
        self.addCleanup(live.stop)

    def gate_item(self, pr, session, **kw):
        it = {"mode": "fix", "branch": f"feat/{pr}", "session": session, "pr": pr,
              "worktree": f"/wt/{pr}", "phase": "fixing", "reviewed_sha": "old1234",
              "review_rounds": 0, "feedback_seen": "2026-11-20T00:00:00Z"}
        it.update(kw)
        return it

    def items(self):
        """Two busy items (w1, w2) and idle ones on w3, w4 and w5."""
        return {f"{REPO}#41": self.gate_item(41, "w1"),
                f"{REPO}#42": self.gate_item(42, "w2"),
                f"{REPO}#43": self.gate_item(43, "w3", phase="booting"),
                f"{REPO}#44": self.gate_item(44, "w4"),
                f"{REPO}#45": self.gate_item(45, "w5")}

    def run_tick(self, rows):
        with contextlib.redirect_stdout(io.StringIO()):
            return run_rows(rows, "on", 0, clock=lambda: 0)

    def send(self, number, reason, template):
        key = f"{REPO}#{number}"
        return {"key": key, "template": template, "subs": {"KEY": key, "MESSAGE": "hi"},
                "at": int(time.time()), "tries": 0, "error": None, "reason": reason}

    def tell(self, text):
        return _handle(parse_request(text), self.ctx_live())

    def ctx_live(self):
        ctx = self.ctx()
        ctx.live = self.live
        return ctx

    def test_a_full_cap_holds_boot_feedback_and_review_and_keeps_their_place(self):
        a, b, c = f"{REPO}#43", f"{REPO}#44", f"{REPO}#45"
        self.save(self.items())
        rows = [("BOOTING", a, "mode=fix"),
                ("FEEDBACK", b, "mode=fix since=2026-11-26T00:00:00Z"),
                ("REVIEW", c, f"mode=fix head={HEAD[:7]} reviewed=old1234")]
        lines = self.run_tick(rows)
        self.assertEqual(self.addresses(), [])
        self.assertEqual(self.spawns(), [])
        self.assertIn(f"{a}: boot waits for a slot (max 2)", lines)
        self.assertIn(f"{b}: feedback waits for a slot (max 2)", lines)
        self.assertIn(f"{c}: review waits for a slot (max 2)", lines)
        waiting = scan.load()["waiting"]
        self.assertEqual({k: v["kind"] for k, v in waiting.items()},
                         {a: "boot", b: "feedback", c: "review"})

    def test_a_feedback_to_a_busy_item_is_sent_at_the_cap(self):
        a = f"{REPO}#41"
        self.save(self.items())
        lines = self.run_tick([("FEEDBACK", a, "mode=fix since=2026-11-26T00:00:00Z")])
        self.assertIn(f"{a}: sent address-feedback", lines)
        self.assertEqual(self.addresses(), ["herdr:w1"])

    def test_the_oldest_waiter_takes_the_slot_that_frees(self):
        items = {k: v for k, v in self.items().items() if k != f"{REPO}#42"}
        a, b = f"{REPO}#44", f"{REPO}#45"
        self.live["w2"] = {"state": "idle"}
        self.save(items, waiting={a: {"kind": "feedback", "since": 2000},
                                  b: {"kind": "feedback", "since": 1000}})
        rows = [("FEEDBACK", a, "mode=fix since=2026-11-26T00:00:00Z"),
                ("FEEDBACK", b, "mode=fix since=2026-11-26T00:00:00Z")]
        self.run_tick(rows)
        self.assertEqual(self.addresses(), ["herdr:w5"])
        self.assertEqual(list(scan.load()["waiting"]), [a])

    def test_a_second_send_to_an_idle_item_waits_for_the_last_slot(self):
        items = {k: v for k, v in self.items().items() if k != f"{REPO}#42"}
        self.live["w2"] = {"state": "idle"}
        self.save(items)
        rows = [("FEEDBACK", f"{REPO}#44", "mode=fix since=2026-11-26T00:00:00Z"),
                ("FEEDBACK", f"{REPO}#45", "mode=fix since=2026-11-26T00:00:00Z")]
        lines = self.run_tick(rows)
        self.assertEqual(len(self.addresses()), 1)
        self.assertEqual(sum("waits for a slot" in line for line in lines), 1)

    def test_a_queued_send_reserves_a_slot_against_a_row(self):
        items = {k: v for k, v in self.items().items() if k != f"{REPO}#42"}
        a, c = f"{REPO}#44", f"{REPO}#45"
        self.live["w2"] = {"state": "idle"}
        queued = {"key": a, "template": "message", "subs": {"KEY": a, "MESSAGE": "hi"},
                  "at": int(time.time()), "tries": 0, "error": None, "reason": "message"}
        self.save(items, pending_sends=[queued])
        lines = self.run_tick([("REVIEW", c, f"mode=fix head={HEAD[:7]} reviewed=old1234")])
        self.assertIn(f"{c}: review waits for a slot (max 2)", lines)
        self.assertEqual(self.addresses(), ["herdr:w4"])

    def test_a_queued_send_waits_without_losing_a_try(self):
        a = f"{REPO}#43"
        queued = {"key": a, "template": "message", "subs": {"KEY": a, "MESSAGE": "hi"},
                  "at": int(time.time()), "tries": 0, "error": None, "reason": "message"}
        self.save(self.items(), pending_sends=[queued])
        ctx = self.ctx_live()
        self.assertEqual(deliver_pending(ctx), [f"{a}: message waits for a slot (max 2)"])
        self.assertEqual(scan.load()["pending_sends"][0]["tries"], 0)
        self.live["w2"] = {"state": "idle"}
        self.assertEqual(deliver_pending(self.ctx_live()), [f"{a}: sent"])
        self.assertEqual(scan.load()["pending_sends"], [])

    def test_a_queued_send_that_waits_leaves_no_place_in_state_waiting(self):
        a = f"{REPO}#43"
        queued = {"key": a, "template": "message", "subs": {"KEY": a, "MESSAGE": "hi"},
                  "at": int(time.time()), "tries": 0, "error": None, "reason": "message"}
        self.save(self.items(), pending_sends=[queued])
        self.assertEqual(self.run_tick([]), [f"{a}: message waits for a slot (max 2)"])
        self.assertEqual(scan.load().get("waiting") or {}, {})

    def test_a_queued_send_leaves_the_slot_reserved_for_an_inbox_go(self):
        items = {k: v for k, v in self.items().items() if k != f"{REPO}#42"}
        a = f"{REPO}#43"
        self.live["w2"] = {"state": "idle"}
        queued = {"key": a, "template": "message", "subs": {"KEY": a, "MESSAGE": "hi"},
                  "at": int(time.time()), "tries": 0, "error": None, "reason": "message"}
        self.save(items, pending_sends=[queued],
                  inbox=[{"text": f"REQUEST go {REPO}#99"}])
        self.assertEqual(self.run_tick([]), [f"{a}: message waits for a slot (max 2)"])
        self.assertEqual(self.addresses(), [])

    def test_a_restack_row_leaves_the_slots_reserved_for_the_inbox(self):
        a = f"{REPO}#43"
        items = {k: v for k, v in self.items().items()
                 if k in (f"{REPO}#41", f"{REPO}#43")}
        items[a]["stack"] = [{"pr": 43, "branch": "feat/43"}]
        self.live["w2"] = {"state": "idle"}
        restack = {"ok": True, "error": None, "new_key": a, "template": "rebase-stack",
                   "subs": {"REPO": REPO, "BASE": "main", "KEY": a}}
        self.save(items)
        with mock.patch.object(scan, "restack_item", return_value=restack):
            held = self.ctx_live()
            held.reserve = 1
            self.assertEqual(execute(Action("restack", a, {}), held),
                             f"{a}: rebase-stack queued, waits for a slot (max 2)")
            self.assertEqual(self.addresses(), [])
            self.assertEqual([p["reason"] for p in scan.load()["pending_sends"]],
                             ["restack"])
            free = self.ctx_live()
            self.assertEqual(execute(Action("restack", a, {}), free),
                             f"{a}: sent rebase-stack")
        self.assertEqual(self.addresses(), ["herdr:w3"])

    def test_a_rebase_row_needs_the_global_slot_too(self):
        a = f"{REPO}#43"
        self.save(self.items())
        ctx = self.ctx_live()
        self.assertEqual(execute(Action("rebase", a, {"head": "new5678"}), ctx),
                         f"{a}: rebase waits for a slot (max 2)")
        self.assertEqual(self.addresses(), [])

    def test_a_tell_to_an_idle_agent_queues_at_the_cap_and_a_busy_one_runs(self):
        a, b = f"{REPO}#43", f"{REPO}#41"
        self.save(self.items())
        self.assertEqual(self.tell(f"tell {a} -- build it"),
                         f"{a}: message queued, waits for a slot (max 2)")
        self.assertEqual(self.tell(f"tell {b} -- build it"), f"{b}: sent message")
        self.assertEqual(self.addresses(), ["herdr:w1"])

    def test_an_untracked_running_session_takes_a_slot(self):
        a = f"{REPO}#44"
        items = {k: v for k, v in self.items().items() if k != f"{REPO}#42"}
        self.live["u1"] = {"state": "running"}
        queued = {"key": a, "template": "message", "subs": {"KEY": a, "MESSAGE": "hi"},
                  "at": int(time.time()), "tries": 0, "error": None, "reason": "message"}
        self.save(items, pending_sends=[queued])
        ctx = self.ctx_live()
        ctx.untracked = ["u1"]
        self.assertEqual(deliver_pending(ctx), [f"{a}: message waits for a slot (max 2)"])

    def test_queued_rebase_sends_reserve_no_more_than_the_free_rebase_slots(self):
        items = {f"{REPO}#{n}": self.gate_item(n, f"i{n}") for n in (43, 44, 45, 46, 47)}
        queued = [self.send(n, "restack", "rebase-stack") for n in (43, 44, 45, 46)]
        self.save(items, pending_sends=[*queued, self.send(47, "message", "message")])
        self.assertEqual(_reserved_slots(scan.load(), self.ctx_live()),
                         scan.REBASE_MAX_CONCURRENT + 1)

    def test_a_budget_cut_cleanup_or_restack_is_not_recorded_as_waiting(self):
        self.save(self.items())
        _record_waiting(self.ctx_live(), [Action("cleanup", f"{REPO}#90", {}),
                                          Action("restack", f"{REPO}#91", {}),
                                          Action("review", f"{REPO}#92", {})])
        self.assertEqual(set(scan.load()["waiting"]), {f"{REPO}#92"})

    def test_a_request_that_would_be_refused_is_answered_at_the_cap(self):
        """A go for an item in a repo with no clone, a go on an investigation key, and
        an investigation in an unknown repo: all three are refused now, not left
        waiting for a slot."""
        self.save(self.items(), inbox=[
            {"at": 1, "text": "REQUEST go other/repo#9"},
            {"at": 2, "text": "REQUEST /investigate nope/repo why"},
            {"at": 3, "text": f"REQUEST go {REPO}?investigate-x"}])
        self.snapshot(rows=[{"kind": "PROPOSE", "key": "other/repo#9", "title": "x"},
                            {"kind": "PROPOSE", "key": f"{REPO}?investigate-x",
                             "title": "y"}])
        lines = self.run_drain()
        self.assertEqual(scan.load()["inbox"], [])
        self.assertEqual(self.spawns(), [])
        self.assertTrue(lines[0].startswith("go other/repo#9 refused"), lines)
        self.assertTrue(lines[1].startswith("investigate refused"), lines)
        self.assertIn("an investigation starts with /investigate", lines[2])


class SnapshotDocSlotsTest(unittest.TestCase):
    def test_snapshot_doc_carries_slots_and_untracked_sessions(self):
        state = {"items": {K: item(sent_at=NOW, last_seen=NOW)}}
        rows = [("REVIEW", K, "")]
        info = {"details": {}, "meta": {},
                "untracked_sessions": ["u1"],
                "live": {"s1": {"state": "running"}, "u1": {"state": "running"}}}
        with fake.fake_world():
            doc = scan.snapshot_doc(state, state, rows, 1, 1, 1, info)
        self.assertEqual(doc["untracked_sessions"], ["u1"])
        self.assertEqual(doc["slots"], 2)
        self.assertEqual(doc["active"], 1)


if __name__ == "__main__":
    unittest.main()
