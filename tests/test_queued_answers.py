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
from tests.test_epic_board import APP, NOW, SAAS, EpicBoardTest, report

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
    def build(self, rows, items, pending=(), inbox=(), live=None):
        m = dashboard.Model.__new__(dashboard.Model)
        m.lock = threading.Lock()
        m.backend = None
        m.snap = {"generated_at": NOW, "rows": rows, "active": 0, "max_active": 6,
                  "untracked": 0}
        m.snap_running, m.snap_started, m.snap_err = False, 0, None
        m.state = {"items": items, "me": "me", "pending_sends": list(pending),
                   "inbox": list(inbox), "declined": [], "handled_merges": []}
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
        rows, items = [row("READY")], {K: item(pr=1, branch="feat/x")}
        data, _ = self.build(rows, items)
        self.assertEqual(self.card(data)["section"], "needs")
        inbox = [{"at": int(NOW), "text": f"REQUEST re-review {K}"}]
        data, _ = self.build(rows, items, inbox=inbox)
        e = self.card(data)
        self.assertEqual(e["section"], "running")
        self.assertEqual(e["queue"]["label"], "waits for a slot, next")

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
