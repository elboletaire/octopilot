"""The header says when GitHub refuses reads, and until when; a card whose
read failed is marked old. Built from hand-made snapshots, as scan.py writes
them."""
import threading
import time
import unittest
from unittest import mock

from tests import fake  # noqa: F401  (sets the scratch environment)

try:
    import dashboard
    from rich.console import Console
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

NOW = 1732530000.0


def entry(key, **extra):
    return dict({"key": key, "kind": "WORKING", "title": "t", "draft": False,
                 "agent": None, "checks": None, "rounds": 0, "driver": "agent",
                 "quiet": 60, "stalled": False, "note": "a note",
                 "engine": None, "why": None}, **extra)


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class RefusalLabelTest(unittest.TestCase):
    def test_no_record_means_no_refusal(self):
        self.assertIsNone(dashboard.github_refusal(None, NOW))
        self.assertIsNone(dashboard.github_refusal({}, NOW))

    def test_a_rate_limit_says_until_when_and_what_shows_its_last_state(self):
        until = NOW + 1800
        g = {"why": "rate-limit", "since": NOW - 60, "until": until,
             "cards": 2, "lists": True}
        r = dashboard.github_refusal(g, NOW)
        clock = time.strftime("%H:%M", time.localtime(until))
        self.assertEqual(r["label"],
                         f"GitHub refuses reads (rate limit) until {clock} · "
                         "2 cards and the pick list show their last state")
        self.assertEqual((r["why"], r["since"], r["until"], r["cards"], r["lists"]),
                         ("rate-limit", NOW - 60, until, 2, True))

    def test_a_past_or_unknown_reset_leaves_the_time_out(self):
        g = {"why": "rate-limit", "since": NOW, "until": NOW - 5, "cards": 1,
             "lists": False}
        self.assertEqual(dashboard.github_refusal(g, NOW)["label"],
                         "GitHub refuses reads (rate limit) · "
                         "1 card shows its last state")
        g["until"] = None
        self.assertEqual(dashboard.github_refusal(g, NOW)["label"],
                         "GitHub refuses reads (rate limit) · "
                         "1 card shows its last state")

    def test_an_error_is_not_called_a_rate_limit(self):
        g = {"why": "error", "since": NOW, "until": None, "cards": 0, "lists": True}
        self.assertEqual(dashboard.github_refusal(g, NOW)["label"],
                         "GitHub reads fail · the pick list shows its last state")
        g["lists"] = False
        self.assertEqual(dashboard.github_refusal(g, NOW)["label"], "GitHub reads fail")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class HeaderTest(unittest.TestCase):
    def header(self, github):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.console = Console(width=160)
        view.m = mock.Mock(snap_running=False, snap_err=None)
        view.m.engine_status.return_value = {"state": "idle", "mode": "on",
                                             "since_s": None, "last": None}
        hdr = {"active": None, "untracked": 0, "generated_at": NOW - 30,
               "last_tick": None, "github": github}
        data = {"needs": [], "running": [], "hold": [], "done": [], "pick": []}
        return view.header(data, hdr, NOW).plain

    def test_a_refused_header_says_so_in_place_of_the_age(self):
        text = self.header({"why": "error", "since": NOW, "until": None,
                            "cards": 1, "lists": False})
        self.assertIn("GitHub reads fail · 1 card shows its last state", text)
        self.assertNotIn("ago", text.split("last tick")[0])

    def test_a_healthy_header_keeps_the_age(self):
        self.assertIn("GitHub 30s ago", self.header(None))


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class StaleCardTest(unittest.TestCase):
    def card(self, **extra):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.console = Console(width=80)
        view.m = mock.Mock(snap_running=False, snap_err=None)
        return "\n".join(t.plain for t in view.card_body(entry("o/r#1", **extra), 60))

    def test_a_card_read_before_says_how_old_it_is(self):
        self.assertIn("◌ 12m old", self.card(stale=True, stale_age=720))

    def test_a_card_never_read_says_so(self):
        self.assertIn("◌ not read yet", self.card(stale=True, stale_age=None))

    def test_a_fresh_card_has_no_mark(self):
        self.assertNotIn("◌", self.card(stale=False, stale_age=None))


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class BuildStaleTest(unittest.TestCase):
    def model(self, row, github=None):
        m = dashboard.Model.__new__(dashboard.Model)
        m.lock = threading.Lock()
        m.snap = {"generated_at": NOW, "rows": [row], "active": 0,
                  "max_active": 6, "untracked": 0}
        if github:
            m.snap["github"] = github
        m.state = {"items": {"o/r#1": {"mode": "fix", "phase": "fixing", "pr": 1,
                                       "driver": "agent", "added": NOW - 3600,
                                       "session": "s1"}},
                   "me": "me"}
        m.live = {"s1": {"state": "running"}}
        m.sessions = {}
        return m

    def test_a_carried_row_is_marked_with_its_read_age_and_stays_in_its_column(self):
        row = {"kind": "WORKING", "key": "o/r#1", "title": "t",
               "note": "not read", "stale": int(time.time()) - 720}
        data, hdr = self.model(row).build()
        [e] = data["running"]
        self.assertTrue(e["stale"])
        self.assertEqual(int(e["stale_age"]), 720)
        self.assertEqual(e["kind"], "WORKING")

    def test_the_view_carries_the_mark_and_the_refusal(self):
        row = {"kind": "WORKING", "key": "o/r#1", "title": "t",
               "stale": int(time.time()) - 720}
        m = self.model(row, github={"why": "error", "since": NOW, "until": None,
                                    "cards": 1, "lists": False})
        data, _ = m.build()
        v = dashboard.entry_view(m, data["running"][0], "running")
        self.assertEqual((v["stale"], v["stale_s"]), (True, 720))
        with mock.patch.object(dashboard.Model, "engine_status",
                               return_value={"state": "idle", "mode": "on",
                                             "since_s": None, "last": None}):
            m.snap_running = False
            m.snap_err = None
            m.events = []
            github = dashboard.view_for(m)["header"]["github"]
        self.assertEqual(github["refused"]["label"],
                         "GitHub reads fail · 1 card shows its last state")

    def test_a_row_never_read_is_marked_not_read(self):
        row = {"kind": "WORKING", "key": "o/r#1", "title": "t", "stale": 0}
        [e] = self.model(row).build()[0]["running"]
        self.assertTrue(e["stale"])
        self.assertIsNone(e["stale_age"])

    def test_a_quiet_card_never_read_is_not_called_stalled(self):
        quiet = {"kind": "WORKING", "key": "o/r#1", "title": "t"}
        for stale, column in ((0, "running"), (None, "needs")):
            row = dict(quiet) if stale is None else dict(quiet, stale=stale)
            m = self.model(row)
            m.live = {"s1": {"state": "idle"}}
            data, _ = m.build()
            self.assertEqual([e["key"] for e in data[column]], ["o/r#1"], stale)

    def test_a_carried_row_promises_no_engine_action(self):
        row = {"kind": "FEEDBACK", "key": "o/r#1", "title": "t"}
        [e] = self.model(row).build()[0]["running"]
        self.assertIsNotNone(e["engine"])
        [e] = self.model(dict(row, stale=int(time.time()) - 60)).build()[0]["running"]
        self.assertIsNone(e["engine"])

    def test_a_fresh_row_is_not_marked(self):
        row = {"kind": "WORKING", "key": "o/r#1", "title": "t"}
        [e] = self.model(row).build()[0]["running"]
        self.assertFalse(e["stale"])
        self.assertIsNone(e["stale_age"])

    def test_the_header_carries_the_scans_github_record(self):
        record = {"why": "error", "since": NOW - 60, "until": None,
                  "cards": 1, "lists": True, "error": "HTTP 502"}
        row = {"kind": "WORKING", "key": "o/r#1", "title": "t"}
        _, hdr = self.model(row, github=record).build()
        self.assertEqual(hdr["github"], record)
        _, hdr = self.model(row).build()
        self.assertIsNone(hdr["github"])


if __name__ == "__main__":
    unittest.main()
