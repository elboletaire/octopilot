"""A need the user has answered while its answer waits for a slot: the card runs
(herdr-app/CONTRACT.md, Placement), an engine's own send does not answer it, and
the header counts the slots the epics' sessions take (header.slots_epics)."""
import os
import threading
import time
import unittest
from unittest import mock

from tests import fake  # noqa: F401  (sets the scratch environment)
import engine
import epic
import scan
from tests.test_epic_board import APP, NOW, SAAS, EpicBoardTest, child_record, report

try:
    import dashboard
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

K = "o/r#1"
STALE = time.time() - 7200


def row(kind, key=K, **kw):
    return dict({"kind": kind, "key": key, "title": key, "checks": None,
                 "draft": False, "head": None, "url": None, "fields": {}}, **kw)


def item(**kw):
    it = {"mode": "fix", "driver": "agent", "branch": "feat/x", "session": "tb1",
          "added": STALE, "last_seen": STALE}
    it.update(kw)
    return it


def draft_item(**kw):
    it = item(mode="comment", pr=1, phase="idle", review_draft={
        "at": STALE, "note": "", "verdict": "approve", "comments": 0, "layers": []})
    it.update(kw)
    return it


def send(reason, user=False, error=None, key=K):
    p = {"key": key, "template": "t", "subs": {}, "at": int(STALE), "tries": 0,
         "error": error, "reason": reason}
    if user:
        p["user"] = True
    return p


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class AnsweredTest(unittest.TestCase):
    def build(self, rows, items, pending=(), inbox=(), live=None, paused=False):
        m = dashboard.Model.__new__(dashboard.Model)
        m.lock = threading.Lock()
        m.backend = None
        m.snap = {"generated_at": NOW, "rows": rows, "active": 0, "max_active": 6,
                  "untracked": 0}
        m.snap_running, m.snap_started, m.snap_err = False, 0, None
        m.state = {"items": items, "me": "me", "pending_sends": list(pending),
                   "inbox": list(inbox), "declined": [], "handled_merges": [],
                   "paused": paused}
        m.live = live or {}
        m.sessions = {}
        m.events, m.drain_running, m.drain_started, m.engine_last = [], False, None, None
        m.needs_before = set()
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "on"}):
            data, hdr = m.build()
        return data, hdr

    def card(self, data, key=K):
        return next(e for sec in data.values() for e in sec if e["key"] == key)

    def test_a_publish_queued_on_a_publish_card_runs_with_its_badge(self):
        rows, items = [row("PUBLISH", title="t")], {K: draft_item()}
        data, _ = self.build(rows, items)
        self.assertIn(K, [e["key"] for e in data["needs"]])
        data, _ = self.build(rows, items, pending=[send("publish", user=True)])
        e = self.card(data)
        self.assertEqual(e["section"], "running")
        self.assertFalse(e["needs"])
        self.assertEqual(e["queue"], {"ahead": 0, "label": "waits for a slot, next"})

    def test_a_tell_queued_on_a_blocked_card_runs(self):
        rows = [row("BLOCKED", fields={"report": "blocked"})]
        items = {K: item(last_report=report("blocked", at=NOW - 60))}
        data, _ = self.build(rows, items)
        self.assertEqual(self.card(data)["section"], "needs")
        data, _ = self.build(rows, items, pending=[send("message", user=True)])
        self.assertEqual(self.card(data)["section"], "running")

    def test_a_re_review_waiting_in_the_inbox_runs(self):
        rows, items = [row("READY")], {K: item(mode="comment", pr=1)}
        data, _ = self.build(rows, items)
        self.assertEqual(self.card(data)["section"], "needs")
        inbox = [{"at": int(NOW), "text": f"REQUEST re-review {K}"}]
        data, _ = self.build(rows, items, inbox=inbox)
        e = self.card(data)
        self.assertEqual(e["section"], "running")
        self.assertEqual(e["queue"]["label"], "waits for a slot, next")

    def test_a_re_review_that_would_be_refused_stays_in_needs_you(self):
        inbox = [{"at": int(NOW), "text": f"REQUEST re-review {K}"}]
        # A fix item is refused a re-review, and so is a comment one at the review cap.
        at_cap = item(mode="comment", pr=1, review_rounds=scan.MAX_REVIEW_ROUNDS)
        for it in (item(pr=1, branch="feat/x"), at_cap):
            data, _ = self.build([row("READY")], {K: it}, inbox=inbox)
            self.assertEqual(self.card(data)["section"], "needs")

    def test_a_paused_re_review_waits_and_a_refused_one_stays_in_needs_you(self):
        inbox = [{"at": int(NOW), "text": f"REQUEST re-review {K}"}]
        data, _ = self.build([row("READY")], {K: item(mode="comment", pr=1)},
                             inbox=inbox, paused=True)
        e = self.card(data)
        self.assertEqual((e["section"], e["queue"]["label"]), ("running", "queued (paused)"))
        data, _ = self.build([row("READY")], {K: item(pr=1, branch="feat/x")},
                             inbox=inbox, paused=True)
        self.assertEqual(self.card(data)["section"], "needs")

    def test_a_go_in_the_inbox_answers_no_card(self):
        inbox = [{"at": int(NOW), "text": f"REQUEST go {K}"}]
        data, _ = self.build([row("READY")], {K: item(pr=1, branch="feat/x")}, inbox=inbox)
        self.assertEqual(self.card(data)["section"], "needs")

    def test_an_engine_send_on_a_blocked_card_leaves_it_in_needs(self):
        rows = [row("BLOCKED", fields={"report": "blocked"})]
        items = {K: item(last_report=report("blocked", at=NOW - 60))}
        for reason in ("feedback", "rebase", "epic-news", "review"):
            data, _ = self.build(rows, items, pending=[send(reason)])
            e = self.card(data)
            self.assertEqual(e["section"], "needs", reason)
            self.assertEqual(e["queue"]["label"], "waits for a slot, next", reason)

    def test_a_failed_send_and_an_asking_agent_stay_in_needs(self):
        rows, items = [row("PUBLISH", title="t")], {K: draft_item()}
        failed = send("publish", user=True, error=engine.FAILED)
        data, _ = self.build(rows, items, pending=[failed])
        self.assertEqual(self.card(data)["section"], "needs")
        self.assertEqual(self.card(data)["why"], "send_failed")
        asking = item(session="tb1", last_seen=NOW - 60)
        live = {"tb1": {"state": "waiting"}}
        data, _ = self.build([row("WORKING")], {K: asking},
                             pending=[send("message", user=True)], live=live)
        self.assertEqual(self.card(data)["section"], "needs")
        self.assertEqual(self.card(data)["why"], "asking")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class EpicAnsweredTest(EpicBoardTest):
    def test_an_epic_whose_only_needy_session_has_its_answer_queued_is_not_in_needs(self):
        rows, items, _ = self.app_board(with_child_report=report("blocked", msg="a question"))
        m = self.model(rows, items)
        m.state["pending_sends"] = [send("message", user=True, key=f"{SAAS}#996")]
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "on"}):
            data, _ = m.build()
        self.assertNotIn(f"{APP}!1861", [e["key"] for e in data["needs"]])
        self.assertIn(f"{APP}!1861", [e["key"] for e in data["running"]])
        [member] = data["members"]
        self.assertEqual((member["section"], member["queue"]["label"]),
                         ("running", "waits for a slot, next"))

    def test_the_same_epic_is_in_needs_without_the_answer(self):
        rows, items, _ = self.app_board(with_child_report=report("blocked", msg="a question"))
        m = self.model(rows, items)
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "on"}):
            data, _ = m.build()
        self.assertIn(f"{APP}!1861", [e["key"] for e in data["needs"]])


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class EpicAnsweredStageTest(EpicBoardTest):
    """A stuck session the user answered is not stuck: the stage, the notice and the
    board's card say the same, and never that the orchestrator is next."""

    def two_stuck(self):
        rec = epic.new_record("E")
        rec["approved_at"] = NOW
        child_record(rec, "alpha", SAAS, "started", key=f"{SAAS}#1", pr=1)
        child_record(rec, "beta", SAAS, "started", key=f"{SAAS}#2", pr=2)
        for c in rec["children"]:
            c["seen"] = f"{c['pr']}|blocked|{NOW - 60}"
        return rec

    def test_stage_counts_only_the_stuck_sessions(self):
        rec = self.two_stuck()
        self.assertEqual(epic.stage(rec, False, {})["text"],
                         "Building · 0/2 ready · 2 sessions need you")
        one = epic.stage(rec, False, {}, {"alpha"})
        self.assertEqual((one["text"], one["who"]), ("Building · 0/2 ready · 1 session needs you", "you"))
        both = epic.stage(rec, False, {}, {"alpha", "beta"})
        self.assertEqual((both["text"], both["who"]), ("Building · 0/2 ready · sessions at work", "sessions"))

    def test_notice_names_only_the_session_still_stuck(self):
        rec = self.two_stuck()
        stage = epic.stage(rec, False, {}, {"alpha"})
        _, text = epic.notice(rec, stage, {}, {"alpha"})
        self.assertEqual(text, '1 session needs you: beta. Say "status" for what it asks.')
        stage = epic.stage(rec, False, {}, {"alpha", "beta"})
        self.assertIsNone(epic.notice(rec, stage, {}, {"alpha", "beta"}))

    def test_the_board_card_shows_the_answered_stage(self):
        blocked = report("blocked", at=NOW - 60, msg="a question")
        rows, items, rec = self.app_board(with_child_report=blocked)
        rec["children"][0]["seen"] = f"996|blocked|{NOW - 60}"
        m, data = self.build(rows, items)
        self.assertEqual(self.find(data, f"{APP}!1861")["epic"]["stage"]["text"],
                         "Publishing · 1/2 merged · 1 session needs you")
        m.state["pending_sends"] = [send("message", user=True, key=f"{SAAS}#996")]
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "on"}):
            data, _ = m.build()
        self.assertEqual(self.find(data, f"{APP}!1861")["epic"]["stage"]["text"],
                         "Publishing · 1/2 merged · sessions at work")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class SlotsEpicsTest(EpicBoardTest):
    def test_slots_epics_counts_the_busy_sessions_of_epics_and_not_the_orchestrator(self):
        rows, items, _ = self.app_board()
        live = {"tb-996": {"state": "running"}, "tb-ep": {"state": "running"}}
        m = self.model(rows, items, live)
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            _, hdr = m.build()
        self.assertEqual((hdr["slots"], hdr["slots_epics"]), (2, 1))

    def test_no_epic_means_no_epic_slots(self):
        rows = [row("WORKING")]
        items = {K: item(session="tb1")}
        m = self.model(rows, items, {"tb1": {"state": "running"}})
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            _, hdr = m.build()
        self.assertEqual((hdr["slots"], hdr["slots_epics"]), (1, 0))

    def test_slots_in_epics_is_the_epic_part_of_slots_in_use(self):
        rec = epic.new_record("E")
        rec["approved_at"] = NOW
        state = {"items": {
            "o/e!1": {"epic": rec, "session": "tb-ep", "mode": "fix", "added": NOW},
            "o/r#2": {"session": "tb-c", "parent": "o/e!1", "mode": "fix", "added": NOW},
            K: item(session="tb1", added=NOW)}}
        snap = {"rows": []}
        live = {"tb-ep": {"state": "running"}, "tb-c": {"state": "running"},
                "tb1": {"state": "running"}}
        self.assertEqual(engine.slots_in_use(state, snap, live, NOW), 3)
        self.assertEqual(engine.slots_in_epics(state, snap, live, NOW), 1)

    def test_view_json_header_carries_slots_epics(self):
        rows, items, _ = self.app_board()
        live = {"tb-996": {"state": "running"}, "tb-ep": {"state": "running"}}
        m = self.model(rows, items, live)
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            view = dashboard.view_for(m)
        self.assertEqual(view["header"]["slots_epics"], 1)
