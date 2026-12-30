"""The board's TUI and kitchen: the ⏭ badge on a card, the On hold count in
the header, the kitchen's pan, shelf and On hold lists by the board's
sections, and the kitchen's lines for hold, unhold and a wake."""
import threading
import unittest
from unittest import mock

from tests import fake  # noqa: F401  (sets the scratch environment)

try:
    import dashboard
    from rich.console import Console
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

NOW = 1732530000.0


def entry(key, engine=None):
    return {"key": key, "kind": "WORKING", "title": "t", "draft": False,
            "agent": None, "checks": None, "rounds": 0, "driver": "agent",
            "quiet": 60, "stalled": False, "note": "a note",
            "engine": engine, "why": None}


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class KitchenReactionTest(unittest.TestCase):
    def test_a_hold_is_a_zzz_line_with_its_reason(self):
        r = dashboard.kitchen_reaction({"kind": "hold", "key": "o/r#1",
                                        "reason": "waiting on the schema"})
        self.assertEqual((r["mood"], r["burst"], r["key"], r["text"]),
                         ("flip", "zzz", "o/r#1",
                          "on hold r#1: waiting on the schema"))

    def test_a_capped_re_request_and_a_reset_are_kitchen_lines(self):
        r = dashboard.kitchen_reaction({"kind": "capped", "key": "o/r#1",
                                        "why": "rerequest", "round": 3})
        self.assertEqual((r["mood"], r["tone"], r["text"]),
                         ("worried", "bad", "round limit r#1: re-review requested"))
        r = dashboard.kitchen_reaction({"kind": "capped", "key": "o/r#1", "round": 3})
        self.assertEqual(r["text"], "round limit r#1")
        r = dashboard.kitchen_reaction({"kind": "capped", "key": "o/r#1",
                                        "why": "grew", "round": 3})
        self.assertEqual(r["text"], "round limit r#1")
        r = dashboard.kitchen_reaction({"kind": "reset-rounds", "key": "o/r#1"})
        self.assertEqual((r["mood"], r["tone"], r["text"]),
                         ("flip", "good", "rounds reset r#1"))

    def test_a_wake_with_a_reason_is_back_from_hold(self):
        r = dashboard.kitchen_reaction({"kind": "unhold", "key": "o/r#1",
                                        "reason": "approved"})
        self.assertEqual((r["mood"], r["burst"], r["tone"], r["text"]),
                         ("surprised", "bang", "good",
                          "back from hold r#1: approved"))

    def test_an_unhold_without_a_reason_is_a_plain_line(self):
        r = dashboard.kitchen_reaction({"kind": "unhold", "key": "o/r#1"})
        self.assertEqual((r["mood"], r["burst"], r["text"]),
                         ("flip", None, "unhold r#1"))

    def test_park_and_unpark_keep_their_lines(self):
        self.assertEqual(dashboard.kitchen_reaction(
            {"kind": "park", "key": "o/r#1"})["text"], "on hold r#1")
        self.assertEqual(dashboard.kitchen_reaction(
            {"kind": "unpark", "key": "o/r#1"})["text"], "unhold r#1")

    def test_a_handoff_says_where_the_session_went(self):
        r = dashboard.kitchen_reaction({"kind": "handoff", "key": "o/r#1",
                                        "to": "o/r?do-the-thing"})
        self.assertEqual((r["mood"], r["key"], r["text"]),
                         ("flip", "o/r#1", "handed off r#1 → r?do-the-thing"))
        self.assertEqual(dashboard.kitchen_reaction(
            {"kind": "handoff", "key": "o/r#1"})["text"], "handed off r#1")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class EventDetailTest(unittest.TestCase):
    def test_a_handoff_names_its_session_and_its_agent(self):
        self.assertEqual(dashboard.event_detail(
            {"kind": "handoff", "key": "o/r#1", "to": "o/r?do-the-thing",
             "by": "o/r#1"}), "to r?do-the-thing by r#1")

    def test_a_remove_names_the_agent_that_asked(self):
        self.assertEqual(dashboard.event_detail(
            {"kind": "remove", "key": "o/r#1", "by": "o/r#1"}), "by r#1")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class KitchenPanTest(unittest.TestCase):
    def test_the_pan_and_the_lists_follow_the_board(self):
        items = {"o/r#1": {"added": 100}, "o/r#2": {"added": 200},
                 "o/r#3": {"added": 300}, "o/r#4": {"added": 400},
                 "o/r#5": {"added": 500}}
        m = dashboard.Model.__new__(dashboard.Model)
        m.state = {"items": items}
        m.snap = None
        data = {"running": [entry("o/r#1")], "needs": [entry("o/r#2")],
                "hold": [entry("o/r#3"), entry("o/r#5")],
                "done": [entry("o/r#4")], "pick": []}
        pan = dashboard.kitchen_pan(m, {"max_active": 6}, [], NOW, False, data)
        self.assertEqual([b["key"] for b in pan["balls"]],
                         ["o/r#1", "o/r#2"])
        self.assertEqual([b["key"] for b in pan["hold"]], ["o/r#3", "o/r#5"])
        self.assertEqual(pan["hold_total"], 2)
        self.assertEqual([b["key"] for b in pan["shelf"]], ["o/r#4"])
        self.assertEqual(pan["shelf_total"], 1)

    def pan(self, items, holes=6, **columns):
        m = dashboard.Model.__new__(dashboard.Model)
        m.state = {"items": items}
        m.snap = None
        data = {s: [entry(k) for k in columns.get(s, [])]
                for s in ("running", "needs", "hold", "done", "pick")}
        balls = dashboard.kitchen_pan(m, {"max_active": holes}, [], NOW, False, data)["balls"]
        return [(b["key"], b["state"]) for b in balls]

    def test_only_what_needs_you_burns_whatever_was_reported_last(self):
        items = {"o/r#1": {"added": 1, "session": "s", "last_report": {"state": "blocked"}},
                 "o/r#2": {"added": 2, "session": "s", "last_report": {"state": "ready"}}}
        self.assertEqual(self.pan(items, running=["o/r#1"], needs=["o/r#2"]),
                         [("o/r#1", "cooking"), ("o/r#2", "burnt")])

    def test_what_needs_you_gets_a_hole_before_what_runs(self):
        items = {f"o/r#{i}": {"added": i, "session": "s"} for i in range(1, 5)}
        self.assertEqual(self.pan(items, holes=2, running=["o/r#1", "o/r#2", "o/r#3"],
                                  needs=["o/r#4"]),
                         [("o/r#1", "cooking"), ("o/r#4", "burnt")])

    def test_the_lists_are_the_oldest_eight(self):
        items = {f"o/r#{i}": {"added": i} for i in range(1, 11)}
        m = dashboard.Model.__new__(dashboard.Model)
        m.state = {"items": items}
        m.snap = None
        data = {"running": [], "needs": [], "pick": [],
                "hold": [entry(f"o/r#{i}") for i in range(1, 11)],
                "done": []}
        pan = dashboard.kitchen_pan(m, {"max_active": 6}, [], NOW, False, data)
        self.assertEqual(len(pan["hold"]), 8)
        self.assertEqual(pan["hold"][0]["key"], "o/r#1")
        self.assertEqual(pan["hold_total"], 10)


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class CardBadgeTest(unittest.TestCase):
    def body(self, e):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.console = Console(width=80)
        return "\n".join(t.plain for t in view.card_body(e, 30))

    def test_a_pending_action_shows_its_badge(self):
        e = entry("o/r#1", {"action": "cleanup", "label": "cleaning up"})
        self.assertIn("⏭ cleaning up", self.body(e))

    def test_an_empty_note_under_a_badge_is_no_blank_line(self):
        e = entry("o/r#1", {"action": "cleanup", "label": "cleaning up"})
        e["note"] = ""
        self.assertTrue(self.body(e).endswith("⏭ cleaning up"))

    def test_a_done_row_on_a_live_agent_is_not_a_done_ball(self):
        self.assertEqual(dashboard.ball_state({"session": "w1"}, None), "cooking")
        self.assertEqual(dashboard.ball_state({}, None), "raw")

    def test_no_badge_when_nothing_is_pending(self):
        self.assertNotIn("⏭", self.body(entry("o/r#1")))

    def test_a_queued_card_shows_its_place_in_place_of_the_engine_badge(self):
        e = entry("o/r#1", {"action": "cleanup", "label": "cleaning up"})
        e["queue"] = {"ahead": 2, "label": "waits for a slot, 2 ahead"}
        self.assertIn("⏳ waits for a slot, 2 ahead", self.body(e))
        self.assertNotIn("⏭", self.body(e))

    def test_the_next_tick_note_is_gone(self):
        m = dashboard.Model.__new__(dashboard.Model)
        m.state = {"items": {"o/r#1": {"added": 1, "last_seen": 1}}}
        e = dashboard.Model.entry(m, {"kind": "MERGED", "key": "o/r#1"},
                                  "o/r#1", m.state["items"]["o/r#1"], {}, {},
                                  NOW, None)
        self.assertNotIn("next tick", e["note"])


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class HeaderHoldTest(unittest.TestCase):
    def test_the_header_counts_the_on_hold_column(self):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.console = Console(width=120)
        view.m = mock.Mock(snap_running=False, snap_err=None)
        view.m.engine_status.return_value = {"state": "idle", "mode": "on",
                                             "since_s": None, "last": None}
        hdr = {"active": None, "untracked": 0, "generated_at": None,
               "last_tick": None}
        data = {"needs": [], "running": [], "hold": [entry("o/r#1"),
                                                    entry("o/r#2")],
                "done": [], "pick": []}
        self.assertIn("💤 2 on hold", view.header(data, hdr, NOW).plain)

    def test_the_header_counts_the_slots_in_use_and_the_queue(self):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.console = Console(width=120)
        view.m = mock.Mock(snap_running=False, snap_err=None)
        view.m.engine_status.return_value = {"state": "idle", "mode": "on",
                                             "since_s": None, "last": None}
        hdr = {"active": 5, "max_active": 6, "slots": 4, "queued": 2, "untracked": 0,
               "generated_at": None, "last_tick": None}
        data = {"needs": [], "running": [], "hold": [], "done": [], "pick": []}
        self.assertIn("4/6 active · 2 queued", view.header(data, hdr, NOW).plain)
        hdr["queued"] = 0
        self.assertNotIn("queued", view.header(data, hdr, NOW).plain)

    def test_the_header_names_the_slots_the_epics_take(self):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.console = Console(width=120)
        view.m = mock.Mock(snap_running=False, snap_err=None)
        view.m.engine_status.return_value = {"state": "idle", "mode": "on",
                                             "since_s": None, "last": None}
        hdr = {"active": 6, "max_active": 6, "slots": 6, "slots_epics": 4, "queued": 0,
               "untracked": 0, "generated_at": None, "last_tick": None}
        data = {"needs": [], "running": [], "hold": [], "done": [], "pick": []}
        self.assertIn("6/6 active (4 in epics)", view.header(data, hdr, NOW).plain)
        hdr["slots_epics"] = 0
        self.assertNotIn("in epics", view.header(data, hdr, NOW).plain)

    def test_the_header_puts_untracked_before_the_queue(self):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.console = Console(width=120)
        view.m = mock.Mock(snap_running=False, snap_err=None)
        view.m.engine_status.return_value = {"state": "idle", "mode": "on",
                                             "since_s": None, "last": None}
        hdr = {"active": 3, "max_active": 6, "slots": 3, "queued": 2, "untracked": 1,
               "generated_at": None, "last_tick": None}
        data = {"needs": [], "running": [], "hold": [], "done": [], "pick": []}
        self.assertIn("3/6 active (+1 untracked) · 2 queued",
                      view.header(data, hdr, NOW).plain)


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class CardNoteTest(unittest.TestCase):
    """The note of a card whose agent reported before: the report, unless an
    engine refusal is newer than it, or a request was queued since (that is a
    sign of life, which makes the report history)."""

    def note(self, it, live=None):
        model = dashboard.Model.__new__(dashboard.Model)
        row = {"kind": "BLOCKED", "title": "t"}
        return model.entry(row, "o/r#31", it, live or {}, {}, NOW, None)["note"]

    def item(self, **fields):
        it = {"mode": "fix", "driver": "agent", "session": "w9", "branch": "feat/b",
              "added": NOW - 900, "last_seen": NOW - 300,
              "last_report": {"state": "blocked", "msg": "need access",
                              "at": NOW - 120}}
        it.update(fields)
        return it

    def test_a_live_report_is_the_note_while_no_refusal_is_newer(self):
        it = self.item(engine_error="old refusal", engine_error_at=NOW - 400)
        self.assertEqual(self.note(it), "blocked: need access")

    def test_a_refusal_newer_than_the_live_report_is_the_note(self):
        it = self.item(engine_error="handoff o/r#31 refused: 2 commits on no "
                                    "remote (push them): nothing started",
                       engine_error_at=NOW - 30)
        self.assertEqual(self.note(it), "handoff o/r#31 refused: 2 commits on no "
                                        "remote (push them): nothing started")

    def test_a_queued_request_makes_the_report_history_and_shows_the_refusal(self):
        it = self.item(last_seen=NOW - 5, engine_error="handoff o/r#31 refused: "
                                                       "1 uncommitted file in its "
                                                       "worktree: nothing started",
                       engine_error_at=NOW - 2)
        self.assertEqual(self.note(it), "handoff o/r#31 refused: 1 uncommitted file "
                                        "in its worktree: nothing started")

    def test_a_report_newer_than_an_old_refusal_stays_the_note(self):
        it = self.item(engine_error="old refusal", engine_error_at=NOW - 400,
                       last_report={"state": "ready", "msg": "done", "at": NOW - 10},
                       last_seen=NOW - 10)
        self.assertEqual(self.note(it), "ready: done")

    def test_a_handed_off_item_without_a_report_says_where_it_came_from(self):
        it = self.item(handed_from="o/r#31", last_seen=NOW - 5)
        del it["last_report"]
        self.assertEqual(self.note(it), "handed off from r#31")


    def test_a_card_cut_off_by_a_restart_says_it_waits_to_continue(self):
        model = dashboard.Model.__new__(dashboard.Model)
        row = {"kind": "WORKING", "title": "t"}
        it = self.item()
        plain = model.entry(row, "o/r#31", it, {}, {}, NOW, None)["note"]
        cut = model.entry(row, "o/r#31", it, {}, {}, NOW, None,
                          sends=[{"reason": "resume"}])["note"]
        self.assertNotEqual(plain, cut)
        self.assertEqual(cut, "cut off by the restart: waits to continue")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class CappedCardTest(unittest.TestCase):
    def body(self, e):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.console = Console(width=80)
        return "\n".join(t.plain for t in view.card_body(e, 30))

    def test_each_cap_says_why_it_stopped(self):
        row = {"kind": "CAPPED", "head": "abc1234", "fields": {"rounds": "3/3"}}
        it = {"review_rounds": 3}
        row["fields"]["cap"] = "push"
        self.assertEqual(dashboard.cap_view(row, it)["reason"],
                         "new commits (abc1234) after the last round")
        row["fields"]["cap"] = "agent"
        self.assertEqual(dashboard.cap_view(row, it)["reason"],
                         "the agent used its 3 rounds and stopped")
        del row["fields"]["cap"]
        self.assertEqual(dashboard.cap_view(row, it)["reason"],
                         "review rounds used up")

    def test_a_stack_that_grew_says_so(self):
        row = {"kind": "CAPPED", "fields": {"rounds": "3/3", "cap": "grew"}}
        self.assertEqual(dashboard.cap_view(row, {"review_rounds": 3})["reason"],
                         "the stack grew after the last round")

    def test_a_capped_card_shows_its_limit_reason_and_the_key_to_reset(self):
        e = entry("o/r#1")
        e.update(kind="CAPPED", rounds=3, note="re-requested at 14:00",
                 cap={"label": "Round limit reached (3/3)",
                      "reason": "re-requested at 14:00"})
        body = self.body(e)
        self.assertIn("⛔ Round limit reached (3/3)", body)
        self.assertIn("R reset rounds", body)
        self.assertEqual(body.count("re-requested at 14:00"), 1)

    def footer(self, kind):
        e = entry("o/r#1")
        e.update(kind=kind, rounds=3, session=None, path=None, space=None,
                 pr=1, hold=None, pick_kind="your PR", pane=None, url=None,
                 branch="b", stack=0, open=False, parked=False, engine=None,
                 cap={"label": "Round limit reached (3/3)",
                      "reason": "review rounds used up"})
        m = dashboard.Model.__new__(dashboard.Model)
        m.state = {"items": {}}
        m.live = {}
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.m = m
        view.sel_key = "o/r#1"
        view.flash = ("", 0)
        view.confirm = None
        view.show_done = False
        view.hidden_done = 0
        view.expanded = set()
        view.repo_of = {}
        view.repos = []
        return view.footer({"needs": [e]}, 0).plain

    def test_a_selected_capped_card_names_the_reset_key(self):
        self.assertIn(" R reset rounds ", self.footer("CAPPED"))
        self.assertNotIn("reset rounds", self.footer("WORKING"))


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class RebaseLineTest(unittest.TestCase):
    def body(self, e):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.console = Console(width=80)
        return "\n".join(t.plain for t in view.card_body(e, 30))

    def test_a_card_that_needs_a_rebase_says_so(self):
        e = entry("o/r#1")
        e["rebase"] = {"state": "needed", "why": "conflict",
                       "label": "needs rebase"}
        self.assertIn("↻ needs rebase", self.body(e))

    def test_a_card_being_rebased_says_rebasing(self):
        e = entry("o/r#1", {"action": "rebase", "label": "rebasing"})
        e["rebase"] = {"state": "running", "why": None, "label": "rebasing"}
        body = self.body(e)
        self.assertIn("⏭ rebasing", body)
        self.assertNotIn("↻", body)

    def test_no_rebase_line_without_a_rebase(self):
        self.assertNotIn("↻", self.body(entry("o/r#1")))


if __name__ == "__main__":
    unittest.main()
