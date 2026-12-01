"""Agent reports keep their full text on the item (up to REPORT_MSG_MAX, then
cut with a marker); the event log keeps REPORT_EVENT_MSG_MAX characters and the
full length in msg_chars. An orphan report (its item detached) logs the same."""
import contextlib
import copy
import io
import json
import threading
import unittest
from unittest import mock

from tests import fake
import scan

try:
    import dashboard
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

KEY = "octo/app#5"
HEAD = "2222222bbbb"
LAST_SEEN = 1_000_000
LATER = LAST_SEEN + 50 * 60   # past AGENT_STALL_MIN with no heartbeat


def state_with(item, key=KEY):
    state = copy.deepcopy(scan.EMPTY)
    state["items"] = {key: item} if item is not None else {}
    return state


def long_msg(chars):
    """A multi-line hand-off brief of exactly `chars` characters."""
    line = "the db migration must run before the tests, see notes\n"
    return (line * (chars // len(line) + 1))[:chars]


def report(state, msg, key=KEY):
    with contextlib.redirect_stdout(io.StringIO()):
        return scan.report(state, ["report", key, "ready", HEAD, msg])


class ReportTextTest(unittest.TestCase):
    def events(self):
        with open(scan.EVENTS_FILE) as fh:
            return [json.loads(line) for line in fh]

    def test_a_long_multi_line_report_is_kept_whole(self):
        msg = long_msg(1000)
        with fake.fake_world():
            state = state_with({"mode": "fix", "session": "w1"})
            self.assertEqual(report(state, msg), 0)
            kept = scan.load()["items"][KEY]["last_report"]["msg"]
        self.assertEqual(kept, msg)
        self.assertIn("\n", kept)

    def test_a_report_past_the_cap_ends_with_the_cut_marker(self):
        msg = long_msg(20000)
        with fake.fake_world():
            state = state_with({"mode": "fix", "session": "w1"})
            report(state, msg)
            kept = scan.load()["items"][KEY]["last_report"]["msg"]
        self.assertEqual(kept, msg[:scan.REPORT_MSG_MAX] + "[… 4000 chars cut]")

    def test_the_report_event_keeps_a_part_and_the_full_length(self):
        msg = long_msg(20000)
        with fake.fake_world():
            report(state_with({"mode": "fix", "session": "w1"}), msg)
            (ev,) = [e for e in self.events() if e["kind"] == "report"]
        self.assertLessEqual(len(ev["msg"]), 2000)
        self.assertEqual(ev["msg"], msg[:2000])
        self.assertEqual(ev["msg_chars"], 20000)

    def test_a_short_report_event_still_carries_its_length(self):
        with fake.fake_world():
            report(state_with({"mode": "fix", "session": "w1"}), "ready, tests pass")
            (ev,) = [e for e in self.events() if e["kind"] == "report"]
        self.assertEqual(ev["msg"], "ready, tests pass")
        self.assertEqual(ev["msg_chars"], len("ready, tests pass"))

    def test_an_orphan_report_logs_the_part_and_the_full_length(self):
        msg = long_msg(5000)
        with fake.fake_world():
            state = state_with(None)
            self.assertEqual(report(state, msg, key="octo/app#9"), 0)
            (ev,) = [e for e in self.events() if e["kind"] == "orphan-report"]
        self.assertLessEqual(len(ev["msg"]), 2000)
        self.assertEqual(ev["msg"], msg[:2000])
        self.assertEqual(ev["msg_chars"], 5000)


NOW = 1732530000.0


def two_line_report(msg="first\nsecond"):
    return {"state": "ready", "sha": HEAD, "msg": msg, "at": NOW - 30}


class ReportLineTest(unittest.TestCase):
    def test_the_first_non_empty_line_is_the_note(self):
        self.assertEqual(scan.report_line("first\nsecond"), "first")
        self.assertEqual(scan.report_line("\n  \nfirst real\nsecond"), "first real")
        self.assertEqual(scan.report_line("a \"quoted\"  line"), "a quoted line")
        self.assertEqual(scan.report_line(None), "")
        self.assertEqual(scan.report_line("\n\n"), "")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class ReportLineViewTest(unittest.TestCase):
    def model(self):
        m = dashboard.Model.__new__(dashboard.Model)
        m.lock = threading.Lock()
        m.state = {"items": {}}
        m.live = {}
        return m

    def test_the_card_note_is_the_first_line_of_the_report(self):
        it = {"session": "tb1", "mode": "fix", "branch": "feat/x",
              "added": NOW - 3600, "last_seen": NOW - 60,
              "last_report": two_line_report()}
        e = dashboard.Model.entry(self.model(), {"kind": "WORKING", "key": "o/r#1"},
                                  "o/r#1", it, {}, {}, NOW, None)
        self.assertEqual(e["note"], "ready: first")

    def test_the_kitchen_line_is_the_first_line_of_the_report(self):
        r = dashboard.kitchen_reaction({"kind": "report", "key": "o/r#1",
                                        "state": "blocked", "msg": "a\nb"})
        self.assertTrue(r["text"].endswith(": a"), r["text"])

    def test_the_activity_detail_has_no_newline(self):
        detail = dashboard.event_detail({"kind": "report", "state": "ready",
                                         "msg": "\n\nfirst real\nsecond\nthird"})
        self.assertNotIn("\n", detail)
        self.assertEqual(detail, "ready first real")


class ReportRowNoteTest(unittest.TestCase):
    """The scan rows (BLOCKED, HOLD) carry the report's first line only."""

    def row_of(self, kind, rep):
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = "octo-user"
        state["items"] = {KEY: {"mode": "fix", "pr": 5, "branch": "feat/x",
                                "session": "w1", "driver": "agent",
                                "review_rounds": 1, "last_seen": LAST_SEEN,
                                "last_report": rep}}
        detail = {"url": "https://github.com/octo/app/pull/5", "title": "Fix it",
                  "state": "OPEN", "isDraft": False, "headRefOid": HEAD,
                  "headRefName": "feat/x", "statusCheckRollup": [],
                  "reviews": [], "comments": [], "reviewRequests": [],
                  "reviewDecision": None}
        with fake.fake_world(pr_detail=lambda slug, number: detail), \
                mock.patch("scan.time.time", return_value=LATER):
            rows, _, _, _ = scan.scan(state)
        (text,) = [t for k, key, t in rows if key == KEY and k == kind]
        return text

    def test_a_blocked_row_shows_only_the_first_line(self):
        text = self.row_of("BLOCKED", {"state": "failed", "sha": HEAD,
                                       "msg": "first\nsecond", "at": LAST_SEEN + 100})
        self.assertIn("-> first", text)
        self.assertNotIn("second", text)

    def test_a_hold_row_skips_a_blank_first_line(self):
        text = self.row_of("HOLD", {"state": "held", "sha": HEAD,
                                    "msg": "\n  waiting on infra\nmore",
                                    "at": LAST_SEEN + 100})
        self.assertIn("-> waiting on infra", text)
        self.assertNotIn("more", text)


if __name__ == "__main__":
    unittest.main()
