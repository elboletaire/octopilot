"""The board's epic cards (dashboard.py, plan section 4): the sessions folded into
their epic, the rollup, Entry.epic, the notices, the kitchen's balls and the TUI card.
The state comes from epic.py's records, through Model.build() and view_for()."""
import io
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from rich.cells import cell_len

from tests import fake  # noqa: F401  (sets the scratch environment)
import epic

try:
    import dashboard
    from rich.console import Console
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

# The board measures quiet time against the clock, so the fixtures are stamped from it.
NOW = time.time()
APP, SAAS = "vocdoni/vocdoni-app", "vocdoni/saas-backend"


def row(kind, key, **kw):
    return dict({"kind": kind, "key": key, "title": key, "checks": None,
                 "draft": False, "head": None, "url": None, "fields": {}}, **kw)


def session(key, parent, **kw):
    it = {"mode": "fix", "driver": "agent", "branch": "feat/x", "session": "tb-" + key[-4:],
          "parent": parent, "added": NOW - 7200, "last_seen": NOW - 300}
    it.update(kw)
    return key, it


def child_record(rec, cid, repo, state, key=None, pr=None, error=None):
    """A session of `rec` in `state`, as the engine leaves it (sync and bind)."""
    title = cid.replace("-", " ").capitalize()
    epic.propose(rec, cid, repo, title, f"{title} summary", NOW)
    if state == "proposed":
        return
    epic.child(rec, cid).update(state="approved", at=NOW)
    if state == "approved":
        return
    epic.bind(rec, cid, key, NOW)
    epic.child(rec, cid).update(state=state, pr=pr, error=error)


def epic_record(approved=True, **children):
    rec = epic.new_record("Memberbase 2.0")
    rec["approved_at"] = NOW - 3600 if approved else None
    return rec


def epic_item(rec, session_id="tb-ep", **kw):
    it = {"mode": "fix", "driver": "agent", "branch": "epic/x", "session": session_id,
          "added": NOW - 9000, "last_seen": NOW - 900, "epic": rec}
    it.update(kw)
    return it


def report(state, at=NOW - 60, msg=""):
    return {"state": state, "at": at, "msg": msg}


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class EpicBoardTest(unittest.TestCase):
    def model(self, rows, items, live=None):
        m = dashboard.Model.__new__(dashboard.Model)
        m.lock = threading.Lock()
        m.backend = None
        m.snap = {"generated_at": NOW, "rows": rows, "active": 0, "max_active": 6,
                  "untracked": 0}
        m.snap_running, m.snap_started, m.snap_err = False, 0, None
        m.state = {"items": items, "me": "me", "pending_sends": [], "declined": [],
                   "handled_merges": []}
        m.live = live or {}
        m.sessions = {}
        m.events, m.drain_running, m.drain_started, m.engine_last = [], False, None, None
        m.needs_before = set()
        return m

    def build(self, rows, items, live=None):
        m = self.model(rows, items, live)
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            data, _ = m.build()
        return m, data

    def find(self, data, key):
        return next(e for sec in data.values() for e in sec if e["key"] == key)

    def app_board(self, with_child_report=None, child_kind="WORKING", epic_kind="WORKING",
                  epic_report=None, epic_hold=None):
        """An epic !1861 with one tracked session (saas-backend#996) and a merged one."""
        rec = epic_record()
        child_record(rec, "labels-api", SAAS, "started", key=f"{SAAS}#996", pr=996)
        child_record(rec, "csv-import", APP, "merged", key=f"{APP}#2217", pr=2217)
        ck, child_it = session(f"{SAAS}#996", f"{APP}!1861", pr=996)
        if with_child_report:
            child_it["last_report"] = with_child_report
        ep = epic_item(rec, last_report=epic_report) if epic_report else epic_item(rec)
        if epic_hold:
            ep["hold"] = epic_hold
        rows = [row(epic_kind, f"{APP}!1861", title="Memberbase 2.0"),
                row(child_kind, f"{SAAS}#996", title="Labels API")]
        items = {f"{APP}!1861": ep, ck: child_it}
        return rows, items, rec


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class FoldTest(EpicBoardTest):
    def test_a_session_is_folded_into_its_epic_and_leaves_its_column(self):
        rows, items, _ = self.app_board()
        m, data = self.build(rows, items)
        columns = {e["key"] for sec in ("running", "needs", "hold", "done")
                   for e in data[sec]}
        self.assertEqual(columns, {f"{APP}!1861"})
        [member] = data["members"]
        self.assertEqual((member["key"], member["section"], member["parent"]),
                         (f"{SAAS}#996", "running", f"{APP}!1861"))
        self.assertEqual(self.find(data, f"{SAAS}#996"), member)

    def test_a_session_that_needs_you_rolls_its_epic_into_needs_you(self):
        rows, items, _ = self.app_board(
            with_child_report=report("blocked", msg="needs a decision"),
            child_kind="BLOCKED")
        m, data = self.build(rows, items)
        epic_entry = self.find(data, f"{APP}!1861")
        self.assertEqual((epic_entry["section"], epic_entry["needs"]), ("needs", True))
        self.assertTrue(epic_entry["rolled"])
        self.assertIsNone(epic_entry["why"])
        self.assertIsNone(epic_entry["cause"])
        self.assertEqual(data["members"][0]["section"], "needs")

    def test_a_hold_with_a_running_session_is_running(self):
        rows, items, _ = self.app_board(epic_hold={"by": "you", "reason": "later",
                                                   "since": NOW - 60})
        m, data = self.build(rows, items)
        self.assertEqual(self.find(data, f"{APP}!1861")["section"], "running")
        self.assertFalse(self.find(data, f"{APP}!1861")["rolled"])

    def test_an_epic_whose_sessions_are_done_is_done(self):
        rec = epic_record()
        child_record(rec, "csv-import", APP, "merged", key=f"{APP}#2217", pr=2217)
        ep = epic_item(rec, last_report=report("ready"), report_acked=NOW - 60)
        rows = [row("DONE", f"{APP}!1861", title="Memberbase 2.0")]
        m, data = self.build(rows, {f"{APP}!1861": ep})
        self.assertEqual(self.find(data, f"{APP}!1861")["section"], "done")

    def test_a_session_whose_epic_is_not_tracked_keeps_its_own_card(self):
        child_key, child_it = session(f"{SAAS}#996", f"{APP}!1861")
        rows = [row("WORKING", child_key, title="Labels API")]
        m, data = self.build(rows, {child_key: child_it})
        self.assertEqual(data["members"], [])
        self.assertEqual([e["key"] for e in data["running"]], [child_key])
        self.assertIsNone(self.find(data, child_key).get("epic"))

    def test_find_row_finds_a_folded_session(self):
        rows, items, _ = self.app_board()
        m, _ = self.build(rows, items)
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            found = dashboard.find_row(m, f"{SAAS}#996")
        self.assertEqual(found["key"], f"{SAAS}#996")

    def test_the_sessions_keep_their_column_and_the_epic_its_counts(self):
        rows, items, _ = self.app_board()
        m, data = self.build(rows, items)
        counts = self.find(data, f"{APP}!1861")["epic"]["counts"]
        self.assertEqual({k: counts[k] for k in ("total", "running", "merged", "gone")},
                         {"total": 2, "running": 1, "merged": 1, "gone": 0})


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class EpicEntryTest(EpicBoardTest):
    def test_entry_epic_carries_the_record_and_its_sessions(self):
        rows, items, _ = self.app_board()
        m, _ = self.build(rows, items)
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            view = dashboard.view_for(m)
        [card] = [e for c in view["columns"] for e in c["entries"]
                  if e["key"] == f"{APP}!1861"]
        ep = card["epic"]
        self.assertEqual(set(ep), {"approved", "limit", "counts", "headline", "stage", "chat",
                                   "children"})
        self.assertTrue(ep["approved"])
        self.assertEqual(ep["limit"], dashboard.scan.EPIC_MAX_CHILDREN)
        self.assertEqual([c["id"] for c in ep["children"]], ["labels-api", "csv-import"])
        labels = ep["children"][0]
        self.assertEqual((labels["state"], labels["tracked"], labels["key"],
                          labels["label"], labels["repo"], labels["pr"]),
                         ("running", True, f"{SAAS}#996", "saas-backend#996", SAAS, 996))
        self.assertEqual(labels["title"], "Labels api")
        self.assertEqual(ep["children"][1]["state"], "merged")
        self.assertIsNone(ep["headline"])
        others = [e for c in view["columns"] for e in c["entries"]
                  if e["key"] != f"{APP}!1861"]
        self.assertTrue(all(e["epic"] is None for e in others))

    def test_counts_and_headline_of_a_blocked_session(self):
        rows, items, _ = self.app_board(
            with_child_report=report("blocked", msg="needs a decision"),
            child_kind="BLOCKED")
        m, _ = self.build(rows, items)
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            view = dashboard.view_for(m)
        [card] = [e for c in view["columns"] for e in c["entries"]
                  if e["key"] == f"{APP}!1861"]
        self.assertEqual(card["epic"]["counts"]["needs"], 1)
        self.assertEqual(card["epic"]["headline"],
                         "saas-backend#996 blocked: needs a decision")

    def test_an_epic_waiting_for_approval_counts_its_proposals(self):
        rec = epic_record(approved=False)
        child_record(rec, "labels-api", SAAS, "proposed")
        child_record(rec, "csv-import", APP, "proposed")
        ep = epic_item(rec, last_report=report("blocked", msg="plan ready: 2 sessions"))
        rows = [row("BLOCKED", f"{APP}!1861", title="Memberbase 2.0")]
        m, data = self.build(rows, {f"{APP}!1861": ep})
        entry = self.find(data, f"{APP}!1861")
        self.assertEqual(entry["section"], "needs")
        self.assertFalse(entry["epic"]["approved"])
        self.assertEqual(entry["epic"]["counts"]["proposed"], 2)
        self.assertEqual([c["state"] for c in entry["epic"]["children"]],
                         ["proposed", "proposed"])

    def test_the_stage_and_chat_of_an_epic_are_in_its_entry(self):
        rows, items, _ = self.app_board()
        m, data = self.build(rows, items)
        ep = self.find(data, f"{APP}!1861")["epic"]
        self.assertEqual(ep["stage"]["text"], "Publishing · 1/2 merged · sessions at work")
        self.assertEqual(ep["stage"]["who"], "sessions")
        self.assertEqual(ep["chat"], {"agent": "chat-vocdoni-app-1861"})

    def test_the_title_of_an_epic_is_the_issue_title(self):
        rows, items, _ = self.app_board()
        m, data = self.build(rows, items)
        self.assertEqual(self.find(data, f"{APP}!1861")["title"], "Memberbase 2.0")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class NoticeTest(EpicBoardTest):
    def notify(self, data):
        with tempfile.TemporaryDirectory() as d:
            sent = os.path.join(d, "notified.json")
            with open(sent, "w") as fh:
                json.dump({"v": dashboard.NOTIFIED_VERSION, "needs": [], "seen": {}}, fh)
            with mock.patch.object(dashboard, "NOTIFIED_FILE", sent), \
                    mock.patch.object(dashboard, "NOTIFIED_LOCK", sent + ".lock"), \
                    mock.patch.object(dashboard, "notifier", return_value="notify-send"), \
                    mock.patch.object(dashboard, "desktop") as desktop:
                m = dashboard.Model.__new__(dashboard.Model)
                m.lock = threading.Lock()
                m.snap = {"rows": []}
                m.state = data["_state"]
                m.needs_before = set()
                m.notify(data)
                m.notify(data)
            return [c.args[0] for c in desktop.call_args_list]

    def test_a_blocked_session_notifies_once_under_its_epic_name(self):
        rows, items, _ = self.app_board(
            with_child_report=report("blocked", msg="needs a decision"),
            child_kind="BLOCKED")
        m, data = self.build(rows, items)
        data["_state"] = m.state
        self.assertEqual(self.notify(data),
                         ["🔴 vocdoni-app!1861 > saas-backend#996: agent is blocked"])

    def test_a_plan_waiting_for_approval_says_so(self):
        rec = epic_record(approved=False)
        child_record(rec, "labels-api", SAAS, "proposed")
        child_record(rec, "csv-import", APP, "proposed")
        ep = epic_item(rec, last_report=report("blocked", msg="plan ready: 2 sessions"))
        rows = [row("BLOCKED", f"{APP}!1861", title="Memberbase 2.0")]
        m, data = self.build(rows, {f"{APP}!1861": ep})
        data["_state"] = m.state
        self.assertEqual(self.notify(data), [
            "🔴 vocdoni-app!1861: plan ready: 2 sessions, p opens its chat"])

    def test_later_proposals_after_an_approval_notify_so(self):
        rec = epic_record(approved=True)
        child_record(rec, "labels-api", SAAS, "approved")
        child_record(rec, "csv-import", APP, "proposed")
        child_record(rec, "billing", APP, "proposed")
        ep = epic_item(rec, last_report=report("blocked", msg="plan ready: 2 sessions"))
        rows = [row("BLOCKED", f"{APP}!1861", title="Memberbase 2.0")]
        m, data = self.build(rows, {f"{APP}!1861": ep})
        data["_state"] = m.state
        self.assertEqual(self.notify(data), [
            "🔴 vocdoni-app!1861: 2 sessions proposed, p opens its chat"])

    def test_ready_to_publish_notifies_once_per_plan_revision(self):
        rec = epic_record()
        child_record(rec, "labels-api", SAAS, "started", key=f"{SAAS}#996", pr=996)

        def board_with(at):
            rep = report("blocked", at=at, msg="ready to publish: everything works together")
            ep = epic_item(rec, last_report=rep)
            m, data = self.build([row("BLOCKED", f"{APP}!1861", title="Memberbase 2.0")],
                                 {f"{APP}!1861": ep})
            data["_state"] = m.state
            return data

        first, again = board_with(NOW - 60), board_with(NOW - 10)
        self.assertEqual(self.find(first, f"{APP}!1861")["cause"],
                         f"publish:{epic.rev_of(rec)}")
        self.assertEqual(self.find(again, f"{APP}!1861")["cause"],
                         self.find(first, f"{APP}!1861")["cause"])
        self.assertEqual(self.notify(first), [
            "🔴 vocdoni-app!1861: ready to publish: everything works together"])

    def test_a_next_step_is_keyed_by_its_text(self):
        rec = epic_record()
        child_record(rec, "labels-api", SAAS, "started", key=f"{SAAS}#996", pr=996)

        def cause_of(line):
            ep = epic_item(rec, last_report=report("blocked", msg=line))
            m, data = self.build([row("BLOCKED", f"{APP}!1861", title="Memberbase 2.0")],
                                 {f"{APP}!1861": ep})
            return self.find(data, f"{APP}!1861")["cause"]

        step = cause_of("your next step: merge #217, now on main")
        self.assertEqual(step, cause_of("your next step: merge #217, now on main"))
        self.assertNotEqual(step, cause_of("your next step: release 1.2.0"))

    def test_an_epic_that_is_finished_says_so(self):
        rec = epic_record()
        child_record(rec, "csv-import", APP, "merged", key=f"{APP}#2217", pr=2217)
        ep = epic_item(rec, last_report=report("ready", msg="both merged"))
        m, data = self.build([row("READY", f"{APP}!1861", title="Memberbase 2.0")],
                             {f"{APP}!1861": ep})
        data["_state"] = m.state
        self.assertEqual(self.notify(data), ["🔴 vocdoni-app!1861: epic finished"])

    def test_a_session_that_is_ready_to_merge_does_not_notify(self):
        rows, items, _ = self.app_board(child_kind="READY")
        m, data = self.build(rows, items)
        data["_state"] = m.state
        self.assertFalse(any("ready to merge" in t for t in self.notify(data)))

    def test_the_epic_does_not_notify_for_its_sessions_need(self):
        rows, items, _ = self.app_board(
            with_child_report=report("blocked", msg="needs a decision"),
            child_kind="BLOCKED")
        m, data = self.build(rows, items)
        data["_state"] = m.state
        self.assertFalse(any("vocdoni-app!1861:" in t for t in self.notify(data)))


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class ReadyEpicTest(EpicBoardTest):
    def test_a_ready_report_is_needs_you_until_it_is_acked_then_done(self):
        rec = epic_record()
        child_record(rec, "csv-import", APP, "merged", key=f"{APP}#2217", pr=2217)
        ep = epic_item(rec, last_report=report("ready", msg="both merged"))
        rows = [row("READY", f"{APP}!1861", title="Memberbase 2.0")]
        m, data = self.build(rows, {f"{APP}!1861": ep})
        entry = self.find(data, f"{APP}!1861")
        self.assertEqual((entry["section"], entry["why"]), ("needs", "ready"))
        self.assertIn("ack", [a["id"] for a in self.actions(m, entry)])
        ep["report_acked"] = NOW - 60
        rows = [row("DONE", f"{APP}!1861", title="Memberbase 2.0")]
        m, data = self.build(rows, {f"{APP}!1861": ep})
        self.assertEqual(self.find(data, f"{APP}!1861")["section"], "done")

    def actions(self, m, entry):
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            return dashboard.row_actions(m, entry)


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class KitchenEpicTest(EpicBoardTest):
    def test_only_the_session_that_needs_you_burns_not_its_rolled_epic(self):
        rows, items, _ = self.app_board(
            with_child_report=report("blocked", msg="needs a decision"),
            child_kind="BLOCKED")
        m, data = self.build(rows, items)
        pan = dashboard.kitchen_pan(m, {"max_active": 6}, [], NOW, False, data)
        balls = {b["key"]: b["state"] for b in pan["balls"]}
        self.assertEqual(balls, {f"{APP}!1861": "cooking", f"{SAAS}#996": "burnt"})

    def test_an_epic_that_needs_you_itself_burns(self):
        rec = epic_record(approved=False)
        epic.propose(rec, "labels-api", SAAS, "Labels", "summary", NOW)
        ep = epic_item(rec, last_report=report("blocked", msg="plan ready: 1 session"))
        m, data = self.build([row("BLOCKED", f"{APP}!1861", title="Memberbase")],
                             {f"{APP}!1861": ep})
        pan = dashboard.kitchen_pan(m, {"max_active": 6}, [], NOW, False, data)
        self.assertEqual({b["key"]: b["state"] for b in pan["balls"]},
                         {f"{APP}!1861": "burnt"})

    def test_a_held_epic_rests_while_its_running_session_cooks(self):
        rows, items, _ = self.app_board(epic_hold={"by": "you", "reason": "later",
                                                   "since": NOW - 60})
        m, data = self.build(rows, items)
        pan = dashboard.kitchen_pan(m, {"max_active": 6}, [], NOW, False, data)
        self.assertEqual({b["key"]: b["state"] for b in pan["balls"]},
                         {f"{SAAS}#996": "cooking"})
        self.assertEqual([b["key"] for b in pan["hold"]], [f"{APP}!1861"])


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class TuiEpicCardTest(EpicBoardTest):
    def card(self, m, data, key, width=38):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.m = m
        view.console = Console(width=width + 4, file=io.StringIO())
        entry = self.find(data, key)
        return "\n".join(line.plain for line in view.card_body(entry, width))

    def plan(self, approved=False, n=2):
        rec = epic_record(approved=approved)
        for i in range(n):
            child_record(rec, f"session-{i}", SAAS, "proposed")
        ep = epic_item(rec, last_report=report("blocked", msg="plan ready"))
        rows = [row("BLOCKED", f"{APP}!1861", title="Memberbase 2.0")]
        return self.build(rows, {f"{APP}!1861": ep})

    def test_a_plan_waiting_reads_its_approval(self):
        m, data = self.plan()
        text = self.card(m, data, f"{APP}!1861")
        self.assertIn("[epic] Memberbase 2.0", text)
        self.assertIn("plan ready: 2 sessions", text)
        self.assertIn("p read & approve in its chat", text)
        self.assertIn("nothing starts until you approve", text)
        self.assertNotIn("done", text)

    def test_the_stage_line_shows_the_state_and_who_is_next(self):
        rows, items, _ = self.app_board()
        m, data = self.build(rows, items)
        self.assertIn("Publishing · 1/2 merged · sessions at work",
                      self.card(m, data, f"{APP}!1861"))

    def test_a_narrow_stage_line_drops_the_progress_before_the_users_step(self):
        rows, items, _ = self.app_board()
        m, data = self.build(rows, items)
        ep = self.find(data, f"{APP}!1861")["epic"]
        self.assertIn("Publishing · 1/2 merged", self.card(m, data, f"{APP}!1861", 26))
        ep["stage"] = dashboard.epic._stage("publishing", "Publishing", "1/2 merged",
                                            "1 session needs you", "you")
        self.assertIn("Publishing · 1/2 merged · 1 session needs you",
                      self.card(m, data, f"{APP}!1861", 60))
        self.assertIn("Publishing · 1 session needs you",
                      self.card(m, data, f"{APP}!1861", 38))

    def test_the_stage_line_is_left_out_while_the_plan_waits_or_is_assessed(self):
        m, data = self.plan()
        self.assertNotIn("you approve it", self.card(m, data, f"{APP}!1861"))
        ep = epic_item(epic_record(approved=False))
        m, data = self.build([row("WORKING", f"{APP}!1861", title="Memberbase 2.0")],
                             {f"{APP}!1861": ep})
        self.assertNotIn("Assessing the issue", self.card(m, data, f"{APP}!1861"))

    def test_later_proposals_after_an_approval_say_so(self):
        m, data = self.plan(approved=True, n=1)
        text = self.card(m, data, f"{APP}!1861")
        self.assertIn("1 more session proposed", text)
        self.assertIn("they start only once you approve", text)

    def test_a_card_with_no_sessions_says_so(self):
        ep = epic_item(epic_record())
        m, data = self.build([row("WORKING", f"{APP}!1861", title="Assess")],
                             {f"{APP}!1861": ep})
        self.assertIn("no sessions proposed yet", self.card(m, data, f"{APP}!1861"))

    def test_more_than_six_sessions_list_six_and_count_the_rest(self):
        rec = epic_record()
        states = ["started"] * 3 + ["failed"] + ["proposed"] + ["queued"] + \
            ["approved", "merged", "merged", "gone"]
        rows, items = [], {}
        for i, state in enumerate(states):
            key = f"{APP}#{2300 + i}"
            if state == "started":
                child_key, it = session(key, f"{APP}!1861", pr=2300 + i)
                items[child_key] = it
                rows.append(row("WORKING", child_key, title=key))
                child_record(rec, f"s{i}", APP, "started", key=key, pr=2300 + i)
            elif state == "failed":
                child_record(rec, f"s{i}", APP, "failed", key=key, error="start refused")
            elif state == "queued":
                child_record(rec, f"s{i}", APP, "queued", key=key)
            elif state == "approved":
                child_record(rec, f"s{i}", APP, "approved")
            elif state == "proposed":
                child_record(rec, f"s{i}", APP, "proposed")
            else:
                child_record(rec, f"s{i}", APP, state, key=key)
        ep = epic_item(rec, last_report=report("held"))
        items[f"{APP}!1861"] = ep
        rows.append(row("WORKING", f"{APP}!1861", title="Big"))
        m, data = self.build(rows, items)
        text = self.card(m, data, f"{APP}!1861", width=50)
        self.assertIn("+4 more: 1 approved, 2 merged, 1 gone", text)

    def test_a_done_epic_lists_no_sessions_but_counts_them(self):
        rec = epic_record()
        child_record(rec, "csv-import", APP, "merged", key=f"{APP}#2217", pr=2217)
        ep = epic_item(rec, last_report=report("ready"), report_acked=NOW - 60)
        rows = [row("DONE", f"{APP}!1861", title="Memberbase 2.0")]
        m, data = self.build(rows, {f"{APP}!1861": ep})
        text = self.card(m, data, f"{APP}!1861")
        self.assertIn("1/1 done", text)
        self.assertIn("1 session: 1 merged", text)
        self.assertNotIn("x ack", text)

    def test_a_failed_start_shows_its_error_under_it(self):
        rec = epic_record()
        child_record(rec, "labels-api", SAAS, "failed", error="start refused: no clone")
        ep = epic_item(rec, last_report=report("held"))
        rows = [row("WORKING", f"{APP}!1861", title="Memberbase 2.0")]
        m, data = self.build(rows, {f"{APP}!1861": ep})
        text = self.card(m, data, f"{APP}!1861")
        self.assertIn("start failed", text)
        self.assertIn("start refused: no clone", text)

    def test_a_finished_epic_offers_its_ack(self):
        rec = epic_record()
        child_record(rec, "csv-import", APP, "merged", key=f"{APP}#2217", pr=2217)
        ep = epic_item(rec, last_report=report("ready"))
        rows = [row("READY", f"{APP}!1861", title="Memberbase 2.0")]
        m, data = self.build(rows, {f"{APP}!1861": ep})
        text = self.card(m, data, f"{APP}!1861")
        self.assertIn("epic finished", text)
        self.assertIn("x ack · closing the issue is yours", text)


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class FoldMatchTest(EpicBoardTest):
    def placed(self, data):
        keys = {e["key"] for entries in data.values() for e in entries}
        for entries in data.values():
            for e in entries:
                for c in (e.get("epic") or {}).get("children", []):
                    if c["key"]:
                        keys.add(c["key"])
        return keys

    def test_a_session_re_keyed_before_the_sync_is_still_folded(self):
        rec = epic_record()
        child_record(rec, "csv-import", APP, "started", key=f"{APP}#2217", pr=2217)
        key, it = session(f"{APP}#2218", f"{APP}!1861", prev_keys=[f"{APP}#2217"],
                          pr=2218)
        rows = [row("WORKING", f"{APP}!1861", title="Memberbase 2.0"),
                row("WORKING", key, title="CSV import")]
        m, data = self.build(rows, {f"{APP}!1861": epic_item(rec), key: it})
        self.assertEqual([e["key"] for e in data["members"]], [key])
        [kid] = self.find(data, f"{APP}!1861")["epic"]["children"]
        self.assertEqual((kid["tracked"], kid["key"]), (True, key))

    def test_a_session_with_no_record_in_its_epic_keeps_its_own_card(self):
        rec = epic_record()
        key, it = session(f"{APP}#2300", f"{APP}!1861")
        rows = [row("WORKING", f"{APP}!1861", title="Memberbase 2.0"),
                row("WORKING", key, title="Stray")]
        m, data = self.build(rows, {f"{APP}!1861": epic_item(rec), key: it})
        self.assertEqual(data["members"], [])
        self.assertIn(key, [e["key"] for e in data["running"]])

    def test_two_sessions_on_one_record_are_both_on_the_board(self):
        rec = epic_record()
        child_record(rec, "csv-import", APP, "started", key=f"{APP}#2217", pr=2217)
        ka, ia = session(f"{APP}#2217", f"{APP}!1861")
        kb, ib = session(f"{APP}#2218", f"{APP}!1861", prev_keys=[f"{APP}#2217"])
        m, data = self.build([row("WORKING", f"{APP}!1861"), row("WORKING", ka),
                              row("WORKING", kb)],
                             {f"{APP}!1861": epic_item(rec), ka: ia, kb: ib})
        self.assertLessEqual({ka, kb}, self.placed(data))

    def test_an_epic_is_never_folded_even_into_itself(self):
        rec = epic_record()
        child_record(rec, "loop", APP, "started", key=f"{APP}!1861")
        it = dict(epic_item(rec), parent=f"{APP}!1861")
        m, data = self.build([row("WORKING", f"{APP}!1861")], {f"{APP}!1861": it})
        self.assertEqual([e["key"] for e in data["running"]], [f"{APP}!1861"])

    def test_every_tracked_item_is_in_a_column_or_an_epic(self):
        rec = epic_record()
        child_record(rec, "labels-api", SAAS, "started", key=f"{SAAS}#996", pr=996)
        child_record(rec, "csv-import", APP, "started", key=f"{APP}#2217", pr=2217)
        child_record(rec, "errors", APP, "failed", error="start refused")
        ka, ia = session(f"{SAAS}#996", f"{APP}!1861")
        kb, ib = session(f"{APP}#2218", f"{APP}!1861", prev_keys=[f"{APP}#2217"])
        kc, ic = session(f"{APP}#2300", f"{APP}!1861")
        kd, idd = session(f"{APP}#50", None)
        other = epic_record()
        rows = [row("WORKING", f"{APP}!1861", title="Memberbase 2.0"),
                row("BLOCKED", f"{APP}!1900", title="Other"),
                row("WORKING", ka), row("WORKING", kb), row("WORKING", kc),
                row("WORKING", kd)]
        items = {f"{APP}!1861": epic_item(rec), ka: ia, kb: ib, kc: ic, kd: idd,
                 f"{APP}!1900": epic_item(other, last_report=report("blocked"))}
        m, data = self.build(rows, items)
        self.assertTrue(set(items) <= self.placed(data), set(items) - self.placed(data))

    def test_a_started_session_with_no_item_is_gone_and_renders(self):
        rec = epic_record()
        child_record(rec, "labels-api", SAAS, "started", key=f"{SAAS}#996", pr=996)
        m, data = self.build([row("WORKING", f"{APP}!1861", title="Memberbase 2.0")],
                             {f"{APP}!1861": epic_item(rec)})
        ep = self.find(data, f"{APP}!1861")["epic"]
        [kid] = ep["children"]
        self.assertEqual((kid["state"], kid["tracked"]), ("gone", False))
        self.assertEqual(ep["counts"]["gone"], 1)
        self.assertEqual(ep["counts"]["running"], 0)
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            view = dashboard.view_for(m)
        self.assertIn("gone", [c["state"] for c in
                              next(e for col in view["columns"] for e in col["entries"]
                                   if e["key"] == f"{APP}!1861")["epic"]["children"]])


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class NarrowLineTest(EpicBoardTest):
    def line(self, width):
        rec = epic_record()
        child_record(rec, "labels-api", SAAS, "started", key=f"{SAAS}#996", pr=996)
        ck, it = session(f"{SAAS}#996", f"{APP}!1861", pr=996,
                         last_report=report("blocked", msg="needs a decision"))
        rows = [row("WORKING", f"{APP}!1861", title="Memberbase 2.0"),
                row("BLOCKED", ck, title="Labels API", checks="pending")]
        m, data = self.build(rows, {f"{APP}!1861": epic_item(rec), ck: it})
        [kid] = self.find(data, f"{APP}!1861")["epic"]["children"]
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.console = Console(width=width + 4, file=io.StringIO())
        return view.epic_line(kid, APP, width).plain

    def test_a_wide_card_keeps_the_title_and_the_repo(self):
        line = self.line(38)
        self.assertTrue(line.startswith("●  saas-backend#996 Labe"), line)
        self.assertTrue(line.endswith("needs you ⏳"), line)
        self.assertEqual(cell_len(line), 38)

    def test_a_26_cell_card_shortens_the_repo_and_keeps_the_ref_and_word(self):
        line = self.line(26)
        self.assertTrue(line.startswith("●  saas-…#996 "), line)
        self.assertTrue(line.endswith("needs you ⏳"), line)
        self.assertEqual(cell_len(line), 26)

    def test_an_18_cell_card_drops_the_repo_then_the_ci_glyph(self):
        self.assertEqual(self.line(18), "●  #996 needs you")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class EpicStatusBadgeTest(EpicBoardTest):
    def test_the_status_row_carries_the_engine_badge(self):
        rec = epic_record()
        rows, items = [row("WORKING", f"{APP}!1861", title="Memberbase 2.0")], \
            {f"{APP}!1861": epic_item(rec)}
        m = self.model(rows, items)
        m.state["pending_sends"] = [{"key": f"{APP}!1861", "reason": "epic-news",
                                     "at": NOW, "error": None}]
        with mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            data, _ = m.build()
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.m = m
        view.console = Console(width=42, file=io.StringIO())
        text = "\n".join(x.plain for x in view.card_body(self.find(data, f"{APP}!1861"), 38))
        self.assertIn("⏭ epic-news", text)


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class EpicKitchenLineTest(unittest.TestCase):
    def test_the_epic_events_give_kitchen_lines(self):
        self.assertEqual(dashboard.kitchen_reaction(
            {"kind": "approve", "key": f"{APP}!1861"})["text"], "plan approved vocdoni-app!1861")
        self.assertEqual(dashboard.kitchen_reaction(
            {"kind": "child", "key": f"{APP}!1861", "id": "labels-api"})["text"],
            "session proposed vocdoni-app!1861: labels-api")
        self.assertEqual(dashboard.kitchen_reaction(
            {"kind": "start-queued", "key": f"{SAAS}#996"})["text"],
            "start queued saas-backend#996")
        self.assertEqual(dashboard.kitchen_reaction(
            {"kind": "start-failed", "key": f"{SAAS}#996", "reason": "x"})["text"],
            "start failed saas-backend#996")

    def test_a_proposal_with_no_session_name_has_no_trailing_colon(self):
        self.assertEqual(dashboard.kitchen_reaction(
            {"kind": "child", "key": f"{APP}!1861"})["text"], "session proposed vocdoni-app!1861")


if __name__ == "__main__":
    unittest.main()
