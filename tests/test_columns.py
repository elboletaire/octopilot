"""The board's placement (dashboard.column_of, herdr-app/CONTRACT.md's
Placement), the ⏭ engine badge table, and build()'s sections."""
import os
import threading
import unittest
from unittest import mock

from tests import fake  # noqa: F401  (sets the scratch environment)
import engine
import scan

try:
    import dashboard
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

NOW = 1732530000.0
IDLE = {"tb1": {"state": "idle"}}
RUNNING = {"tb1": {"state": "running"}}
WAITING = {"tb1": {"state": "waiting"}}


def item(**kw):
    base = {"session": "tb1", "mode": "fix", "branch": "feat/x",
            "added": NOW - 3600, "last_seen": NOW - 60}
    base.update(kw)
    return base


def place(kind, it, live=IDLE, sends=(), stalled=False):
    ctx = {"live": live, "sends": list(sends), "stalled": stalled}
    ag = live.get(it.get("session"), {})
    return dashboard.column_of({"kind": kind, "key": "o/r#1"}, it, ag, ctx)


def section_of(kind, it, **kw):
    return place(kind, it, **kw)[0]


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class PlacementTest(unittest.TestCase):
    def test_1_merged_and_restack_run_with_their_badge(self):
        self.assertEqual(place("MERGED", item()),
                         ("running", {"engine": {"action": "cleanup",
                                                 "label": "cleaning up"},
                                      "why": None, "cause": None,
                                      "report": None}))
        self.assertEqual(place("RESTACK", item())[1]["engine"]["action"],
                         "restack")

    def test_2_gone_is_done_and_closed_needs_you(self):
        self.assertEqual(section_of("GONE", item()), "done")
        self.assertEqual(section_of("CLOSED", item()), "needs")

    def test_3_engine_error_needs_you_with_a_cause(self):
        it = item(engine_error="cleanup failed: no worktree",
                  engine_error_at=NOW - 5)
        section, extras = place("WORKING", it)
        self.assertEqual(section, "needs")
        self.assertEqual(extras["cause"],
                         f"engine-error:cleanup failed: no worktree:{NOW - 5}")

    def test_3_engine_error_keeps_its_failed_action_as_the_badge(self):
        it = item(engine_error="restack failed: boom",
                  engine_error_action="restack")
        section, extras = place("WORKING", it)
        self.assertEqual((section, extras["engine"]["action"],
                          extras["engine"]["label"]),
                         ("needs", "restack", "restacking"))

    def test_3_failed_queued_send_needs_you_and_badges_the_send(self):
        send = {"key": "o/r#1", "reason": "rebase", "at": NOW - 5,
                "error": engine.FAILED}
        section, extras = place("READY", item(), sends=[send])
        self.assertEqual(section, "needs")
        self.assertEqual(extras["engine"], {"action": "send", "label": "rebase"})
        self.assertEqual(extras["cause"], f"send:rebase:{NOW - 5}")

    def test_3_blocked_send_is_not_failed(self):
        send = {"key": "o/r#1", "reason": "feedback", "at": NOW,
                "error": engine.BLOCKED}
        section, extras = place("WORKING", item(), sends=[send])
        self.assertEqual(section, "running")
        self.assertEqual(extras["engine"]["label"], "feedback")

    def test_4_agent_waiting_needs_you_whatever_the_kind(self):
        self.assertEqual(section_of("WORKING", item(), live=WAITING), "needs")
        self.assertEqual(section_of("DONE", item(), live=WAITING), "needs")

    def test_4_engine_kinds_waiting_need_you_and_keep_their_badge(self):
        section, extras = place("REVIEW", item(), live=WAITING)
        self.assertEqual(section, "needs")
        self.assertEqual(extras["engine"]["action"], "review")

    def test_5_engine_kinds_run_with_their_badge(self):
        for kind, action in (("REVIEW", "review"), ("BOOTING", "boot"),
                             ("FEEDBACK", "feedback")):
            section, extras = place(kind, item())
            self.assertEqual(section, "running", kind)
            self.assertEqual(extras["engine"]["action"], action, kind)

    def test_6_running_agent_runs_whatever_the_row_says(self):
        self.assertEqual(section_of("WORKING", item(), live=RUNNING), "running")
        self.assertEqual(section_of("CAPPED", item(), live=RUNNING), "running")
        self.assertIsNone(place("WORKING", item(), live=RUNNING)[1]["engine"])

    def test_7_held_by_you_is_on_hold(self):
        it = item(hold={"by": "you", "reason": "", "since": NOW - 300})
        self.assertEqual(section_of("DONE", it), "hold")

    def test_7_newer_needs_report_wakes_a_hold(self):
        it = item(hold={"by": "you", "reason": "", "since": NOW - 300},
                  last_report={"state": "blocked", "at": NOW - 30,
                               "msg": "stuck"})
        section, extras = place("WORKING", it)
        self.assertEqual(section, "needs")
        self.assertEqual(extras["report"], "blocked")

    def test_8_live_blocked_failed_stalled_report_needs_you(self):
        for state in ("blocked", "failed", "stalled"):
            it = item(last_report={"state": state, "at": NOW - 30})
            section, extras = place("WORKING", it)
            self.assertEqual(section, "needs", state)
            self.assertEqual(extras["report"], state)
            self.assertEqual(extras["cause"], f"report:{state}:{NOW - 30}")

    def test_8_live_capped_report_needs_you_with_no_report_state(self):
        it = item(last_report={"state": "capped", "at": NOW - 30})
        section, extras = place("WORKING", it)
        self.assertEqual((section, extras["report"]), ("needs", None))

    def test_8_live_held_report_is_on_hold(self):
        it = item(last_report={"state": "held", "at": NOW - 30, "msg": "wait"})
        section, extras = place("WORKING", it)
        self.assertEqual((section, extras["report"]), ("hold", "held"))

    def test_8_read_only_ready_needs_you_until_acked_then_done(self):
        rep = {"state": "ready", "at": NOW - 30}
        it = item(read_only=True, last_report=rep)
        self.assertEqual(section_of("READY", it), "needs")
        it = item(read_only=True, last_report=rep, report_acked=NOW - 30)
        self.assertEqual(section_of("DONE", it), "done")

    def test_8_a_report_the_agent_outlived_is_history(self):
        it = item(last_report={"state": "blocked", "at": NOW - 120})
        self.assertEqual(section_of("WORKING", it), "running")

    def test_9_needs_rows(self):
        for kind in ("CAPPED", "STALLED", "READY", "BLOCKED"):
            self.assertEqual(section_of(kind, item()), "needs", kind)

    def test_9_hold_and_done_rows(self):
        self.assertEqual(section_of("HOLD", item()), "hold")
        # A push after our review waits for the author's re-request.
        self.assertEqual(section_of("PUSHED", item()), "hold")
        self.assertEqual(section_of("DONE", item()), "done")

    def test_10_live_stalled_needs_you_otherwise_running(self):
        self.assertEqual(place("WORKING", item(), stalled=True)[0], "needs")
        self.assertEqual(section_of("WORKING", item()), "running")
        self.assertEqual(section_of("NEW", item()), "running")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class EngineBadgeTest(unittest.TestCase):
    def badge(self, kind, sends=(), failed=None):
        return dashboard.engine_badge(kind, list(sends), failed)

    def test_a_failed_action_is_the_badge_before_a_queued_send(self):
        self.assertEqual(self.badge("WORKING", failed="boot"),
                         {"action": "boot", "label": "sending review"})
        self.assertEqual(self.badge("WORKING", [{"reason": "rebase"}],
                                    failed="boot")["action"], "boot")
        self.assertEqual(self.badge("MERGED", failed="boot")["action"],
                         "cleanup")

    def test_a_failed_send_reason_is_a_send(self):
        self.assertEqual(self.badge("WORKING", failed="go"),
                         {"action": "send", "label": "go"})

    def test_the_table(self):
        for kind, action, label in (
                ("MERGED", "cleanup", "cleaning up"),
                ("RESTACK", "restack", "restacking"),
                ("REVIEW", "review", "starting review"),
                ("BOOTING", "boot", "sending review"),
                ("FEEDBACK", "feedback", "sending feedback")):
            self.assertEqual(self.badge(kind),
                             {"action": action, "label": label}, kind)

    def test_a_queued_send_is_labelled_by_its_reason(self):
        send = {"reason": "rebase", "error": None}
        self.assertEqual(self.badge("WORKING", [send]),
                         {"action": "send", "label": "rebase"})

    def test_the_row_action_wins_over_a_queued_send(self):
        self.assertEqual(self.badge("MERGED", [{"reason": "rebase"}])["action"],
                         "cleanup")

    def test_nothing_pending_is_none(self):
        self.assertIsNone(self.badge("WORKING"))
        self.assertIsNone(self.badge("DONE"))


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class BuildSectionsTest(unittest.TestCase):
    def model(self, rows, items, live=None, pending=()):
        m = dashboard.Model.__new__(dashboard.Model)
        m.lock = threading.Lock()
        m.snap = {"generated_at": NOW, "rows": rows, "active": 0,
                  "max_active": 6, "untracked": 0}
        m.state = {"items": items, "me": "me", "pending_sends": list(pending)}
        m.live = live or IDLE
        m.sessions = {}
        return m

    def test_a_row_waiting_for_a_slot_carries_its_place_and_the_header_counts_it(self):
        rows = [{"kind": "FEEDBACK", "key": "o/r#1", "title": "t"}]
        m = self.model(rows, {"o/r#1": {"mode": "fix", "phase": "fixing", "pr": 1,
                                        "driver": "agent", "added": 1,
                                        "session": "s1"}})
        m.state["waiting"] = {"o/r#1": {"kind": "feedback", "since": NOW}}
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "on"}):
            data, hdr = m.build()
        [e] = [e for rows in data.values() for e in rows if e["key"] == "o/r#1"]
        self.assertEqual(e["queue"], {"ahead": 0, "label": "waits for a slot, next"})
        self.assertEqual((hdr["slots"], hdr["queued"]), (0, 1))
        # Off (or plan) acts on no row, so a stale waiting entry shows no queue.
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            data, hdr = m.build()
        [e] = [e for rows in data.values() for e in rows if e["key"] == "o/r#1"]
        self.assertIsNone(e["queue"])
        self.assertEqual(hdr["queued"], 0)

    def test_a_capped_re_request_carries_its_limit_reason_and_grant(self):
        row = {"kind": "CAPPED", "key": "o/r#1", "title": "t", "head": "abc1234",
               "note": "round limit reached: the author re-requested a review",
               "fields": {"rounds": "3/3", "cap": "rerequest",
                          "asked": str(int(NOW) - 3600)}}
        m = self.model([row], {"o/r#1": item(session="tb1", review_rounds=3)})
        data, _ = m.build()
        e = data["needs"][0]
        self.assertEqual(e["cap"]["label"], "Round limit reached (3/3)")
        self.assertTrue(e["cap"]["reason"].startswith("re-requested "))
        self.assertEqual(e["note"], e["cap"]["reason"])
        self.assertEqual(dashboard.notify_text(e), "Round limit reached (3/3)")
        view = dashboard.entry_view(m, e, "needs")
        self.assertEqual(view["cap"]["action"], "grant")

    def test_a_closed_card_names_its_pr_or_the_closed_layer(self):
        row = {"kind": "CLOSED", "key": "o/r#1", "title": "t",
               "note": "not merged; session left alone"}
        m = self.model([row], {"o/r#1": item(session="tb1")})
        data, _ = m.build()
        view = dashboard.entry_view(m, data["needs"][0], "needs")
        self.assertEqual(view["closed"], {
            "pr": 1, "layer": False, "label": "closed",
            "reason": "closed without merging", "action": "remove"})

        layer = {"kind": "CLOSED", "key": "o/r#990", "title": "t",
                 "note": "not merged; session left alone",
                 "fields": {"layer": "#992"}}
        m = self.model([layer], {"o/r#990": item(session="tb1", stack=[
            {"pr": 990}, {"pr": 992}])})
        data, _ = m.build()
        view = dashboard.entry_view(m, data["needs"][0], "needs")
        self.assertEqual(view["closed"]["pr"], 992)
        self.assertTrue(view["closed"]["layer"])
        self.assertEqual(view["closed"]["label"], "#992 closed")

    def test_sections_and_the_fields_the_entries_carry(self):
        def row(kind, key, **kw):
            return dict({"kind": kind, "key": key, "title": key}, **kw)

        rows = [row("MERGED", "o/r#1"), row("DONE", "o/r#2"),
                row("HOLD", "o/r#3", hold={"by": "reviewer",
                                            "reason": "waiting on review"}),
                row("WORKING", "o/r#4"), row("READY", "o/r#5")]
        items = {"o/r#1": item(session="tb1"), "o/r#2": item(session="tb2"),
                 "o/r#3": item(session="tb3"),
                 "o/r#4": item(session="tb4",
                               hold={"by": "you", "reason": "schema",
                                     "since": NOW - 300}),
                 "o/r#5": item(session="tb5"),
                 "o/r#6": item(session="tb6")}
        pending = [{"key": "o/r#5", "reason": "rebase", "at": NOW,
                    "error": engine.FAILED}]
        data, hdr = self.model(rows, items, pending=pending).build()
        self.assertEqual(set(data) - {"notes", "pick"},
                         {"running", "needs", "hold", "done", "members"})
        placed = {sec: sorted(e["key"] for e in data[sec])
                  for sec in ("running", "needs", "hold", "done")}
        self.assertEqual(placed, {"running": ["o/r#1", "o/r#6"],
                                  "needs": ["o/r#5"],
                                  "hold": ["o/r#3", "o/r#4"],
                                  "done": ["o/r#2"]})
        by_key = {e["key"]: e for sec in data.values() for e in sec}
        self.assertEqual(by_key["o/r#1"]["engine"]["action"], "cleanup")
        self.assertEqual(by_key["o/r#3"]["hold"],
                         {"by": "reviewer", "reason": "waiting on review"})
        self.assertEqual(by_key["o/r#4"]["hold"],
                         {"by": "you", "reason": "schema"})
        self.assertEqual(by_key["o/r#5"]["engine"]["label"], "rebase")
        self.assertTrue(by_key["o/r#5"]["needs"])
        self.assertFalse(by_key["o/r#4"]["needs"])
        self.assertEqual(hdr["paused"], False)


class EngineErrorActionTest(unittest.TestCase):
    class Ctx:
        def log(self, kind, key, **fields):
            pass

    def test_the_failing_action_is_kept_until_the_send_goes_out(self):
        state = {"items": {"o/r#1": {"session": "tb1"}}}
        engine._note(state, self.Ctx(), "o/r#1", "engine_error",
                     "engine-error", "cleanup failed: boom", action="cleanup")
        it = state["items"]["o/r#1"]
        self.assertEqual(it["engine_error_action"], "cleanup")
        engine._clear_notes(it)
        self.assertNotIn("engine_error_action", it)
        self.assertNotIn("engine_error", it)

    def test_the_error_is_stamped_when_it_is_set(self):
        state = {"items": {"o/r#1": {"session": "tb1"}}}
        with mock.patch.object(engine.time, "time", return_value=NOW):
            engine._note(state, self.Ctx(), "o/r#1", "engine_error",
                         "engine-error", "boom", action="boot")
        self.assertEqual(state["items"]["o/r#1"]["engine_error_at"], int(NOW))


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class RebaseRowTest(unittest.TestCase):
    def ready(self, fields, it=None):
        row = {"kind": "READY", "key": "o/r#1", "head": "abc1234",
               "fields": fields}
        ctx = {"live": IDLE, "sends": [], "stalled": False}
        return dashboard.column_of(row, it or item(), {}, ctx)

    def test_a_rebase_row_runs_with_its_badge(self):
        section, extras = place("REBASE", item())
        self.assertEqual(section, "running")
        self.assertEqual(extras["engine"], {"action": "rebase",
                                            "label": "rebasing"})

    def test_a_failed_rebase_is_the_badge_and_needs_you(self):
        it = item(engine_error="rebase failed: boom", engine_error_action="rebase")
        section, extras = place("WORKING", it)
        self.assertEqual(section, "needs")
        self.assertEqual(extras["engine"], {"action": "rebase",
                                            "label": "rebasing"})

    def test_a_ready_pr_that_needs_a_rebase_is_asked_for_one(self):
        section, extras = self.ready({"checks": "pass", "rebase": "conflict"})
        self.assertEqual((section, extras["why"], extras["cause"]),
                         ("needs", "rebase", "rebase:abc1234"))

    def test_a_ready_pr_with_red_ci_keeps_its_ci_reason(self):
        section, extras = self.ready({"checks": "fail", "ci": "red",
                                      "rebase": "conflict"})
        self.assertEqual((section, extras["why"]), ("needs", "READY"))

    def test_a_ready_pr_without_a_rebase_field_is_ready(self):
        section, extras = self.ready({"checks": "pass"})
        self.assertEqual((section, extras["why"]), ("needs", "READY"))

    def test_a_rebase_row_is_running_before_its_marker(self):
        row = {"kind": "REBASE", "key": "o/r#1", "fields": {"rebase": "behind"}}
        self.assertEqual(dashboard.rebase_view(row, item(), None, NOW)["label"],
                         "rebasing")

    def test_a_stalled_row_is_not_rebasing_but_still_needs_one(self):
        it = item(rebase={"at": NOW - 60, "by": "engine", "head": "abc1234"})
        stalled = {"kind": "STALLED", "key": "o/r#1", "fields": {"rebase": "conflict"}}
        self.assertEqual(dashboard.rebase_view(stalled, it, None, NOW),
                         {"state": "needed", "why": "conflict",
                          "label": "needs rebase"})
        self.assertIsNone(dashboard.rebase_view(
            {"kind": "STALLED", "key": "o/r#1", "fields": {}}, it, None, NOW))

    def test_rebase_view_is_running_until_a_report_follows_the_marker(self):
        row = {"kind": "WORKING", "key": "o/r#1", "fields": {"rebase": "behind"}}
        it = item(rebase={"at": NOW - 60, "by": "engine", "head": "abc1234"})
        self.assertEqual(dashboard.rebase_view(row, it, None, NOW),
                         {"state": "running", "why": None, "label": "rebasing"})
        it["last_report"] = {"state": "ready", "at": NOW - 10}
        self.assertEqual(dashboard.rebase_view(row, it, None, NOW),
                         {"state": "needed", "why": "behind",
                          "label": "needs rebase"})

    def test_a_silent_rebase_ages_out_unless_its_agent_runs(self):
        row = {"kind": "READY", "key": "o/r#1",
               "fields": {"checks": "pass", "rebase": "conflict"}}
        old = NOW - scan.AGENT_STALL_MIN * 60 - 60
        it = item(rebase={"at": old, "by": "engine", "head": "abc1234"},
                  last_seen=old)
        self.assertEqual(dashboard.rebase_view(row, it, None, NOW),
                         {"state": "needed", "why": "conflict",
                          "label": "needs rebase"})
        self.assertEqual(dashboard.rebase_view(row, it, "running", NOW)["label"],
                         "rebasing")

    def test_a_queued_rebase_or_restack_send_is_rebase_queued(self):
        row = {"kind": "READY", "key": "o/r#1", "fields": {"rebase": "behind"}}
        for reason in ("rebase", "restack"):
            with self.subTest(reason):
                send = {"key": "o/r#1", "reason": reason, "template": "rebase"}
                self.assertEqual(dashboard.rebase_view(row, item(), None, NOW, [send]),
                                 {"state": "running", "why": None,
                                  "label": "rebase queued"})

    def test_rebase_view_is_none_without_a_need_or_a_marker(self):
        self.assertIsNone(dashboard.rebase_view({"kind": "READY", "fields": {}},
                                                item(), None, NOW))


if __name__ == "__main__":
    unittest.main()
