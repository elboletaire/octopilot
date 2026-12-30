"""The drafted review on the board: the PUBLISH card, its verdict and states, the
reader's keys and its publish request, the requested Pick row's auto mark, and the
notification, kitchen and sidebar lines that name them."""
import io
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


def draft(verdict="changes", comments=2, **kw):
    layer = {"pr": 2032, "head": "9893d13aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
             "event": "REQUEST_CHANGES", "comments": comments, "file": "/x.json"}
    base = {"at": NOW, "note": "one paragraph", "verdict": verdict,
            "comments": comments, "layers": [layer]}
    base.update(kw)
    return base


def work_row():
    return {"kind": "WORKING", "key": "o/r#2032", "fields": {}, "extra": ""}


def row(kind="PUBLISH", **fields):
    return {"kind": kind, "key": "o/r#2032", "fields": fields,
            "extra": "", "note": "review ready"}


def item(**kw):
    base = {"session": "tb1", "mode": "comment", "branch": "b",
            "added": NOW - 3600, "last_seen": NOW - 60}
    base.update(kw)
    return base


def model(items=None, state=None):
    m = dashboard.Model.__new__(dashboard.Model)
    m.lock = threading.Lock()
    m.state = state or {"items": items or {}}
    m.live = {}
    return m


def review(row_, it, sends=(), agent=None):
    return dashboard.review_view(row_, it, list(sends), agent)


def card(**kw):
    e = {"kind": "PUBLISH", "key": "o/r#2032", "title": "t", "session": None,
         "pane": None, "path": None, "space": None, "pr": 2032, "stack": 1,
         "url": None, "draft": False, "checks": None, "agent": None, "rounds": 1,
         "driver": "agent", "quiet": 60, "stalled": False, "needs": True,
         "why": "PUBLISH", "note": "", "pick_kind": "review only",
         "branch": "b", "open": False, "engine": None, "cause": None,
         "report": None, "hold": None, "cap": None, "closed": None, "rebase": None,
         "queue": None, "actions": [], "review": None, "auto": None}
    e.update(kw)
    return e


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class ReviewViewTest(unittest.TestCase):
    def test_a_publish_row_is_ready_until_a_drafted_pr_moves(self):
        rv = review(row(), item(review_draft=draft()), [])
        self.assertEqual((rv["state"], rv["label"]), ("ready", "review ready"))
        self.assertEqual(rv["verdict"], "changes")
        self.assertEqual(rv["layers"][0]["head"], "9893d13")
        self.assertFalse(rv["layers"][0]["stale"])
        moved = review(row(stale="#2032"), item(review_draft=draft()), [])
        self.assertEqual((moved["state"], moved["label"]),
                         ("stale", "PR moved since the draft"))
        self.assertTrue(moved["layers"][0]["stale"])

    def test_a_queued_publish_is_publishing(self):
        sends = [{"reason": "publish"}]
        rv = review(row(), item(review_draft=draft()), sends)
        self.assertEqual((rv["state"], rv["label"]), ("publishing", "publishing"))

    def test_a_working_card_shows_publishing_or_updating_only(self):
        work = {"kind": "WORKING", "key": "o/r#2032", "fields": {}, "extra": ""}
        it = item(review_draft=draft(publishing=int(time.time())))
        self.assertEqual(review(work, it, agent="running")["label"], "publishing")
        moved = dict(work, fields={"stale": "#2032"})
        self.assertEqual(review(moved, it, agent="running")["label"],
                         "updating the draft")
        self.assertTrue(review(moved, it, agent="running")["layers"][0]["stale"])
        self.assertIsNone(review(work, item(review_draft=draft()), []))

    def test_a_publish_stamped_and_idle_is_posted_waiting_for_github(self):
        it = item(review_draft=draft(publishing=int(time.time())))
        rv = review(work_row(), it, agent="idle")
        self.assertEqual((rv["state"], rv["label"]),
                         ("publishing", "posted, waiting for GitHub"))
        old = item(review_draft=draft(publishing=int(time.time()) - 3600))
        self.assertEqual(review(row(), old, agent="idle")["label"], "review ready")

    def test_no_draft_is_no_review(self):
        self.assertIsNone(review(row(), item(), []))

    def test_request_changes_reads_as_its_words(self):
        view = object.__new__(dashboard.Dashboard)
        rv = review(row(), item(review_draft=draft()), [])
        self.assertEqual(view.review_lines(rv)[0].plain, "± changes · 2 comments")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class AutoViewTest(unittest.TestCase):
    def auto(self, state=None, requested=True, mode="on", paused=False, past=False):
        state = dict({"paused": paused}, **(state or {}))
        with mock.patch.object(dashboard.scan, "engine_mode", return_value=mode), \
                mock.patch.object(dashboard.scan, "wind_down",
                                  return_value="yes" if past else "no"), \
                mock.patch.object(dashboard.scan, "AUTO_REVIEW", True), \
                mock.patch.object(dashboard.scan, "WIND_DOWN_AT", "21:00"):
            return dashboard.auto_view("o/r#1", None, requested, state)

    def test_a_requested_row_starts_by_itself(self):
        self.assertEqual(self.auto(), {"state": "on", "label": "auto"})

    def test_paused_or_past_wind_down_holds_it(self):
        self.assertEqual(self.auto(paused=True),
                         {"state": "held", "label": "auto: paused"})
        self.assertEqual(self.auto(past=True),
                         {"state": "held", "label": "auto: past 21:00"})

    def test_a_rate_limit_holds_it_and_another_error_does_not(self):
        self.assertEqual(self.auto(state={"github": {"why": "rate-limit"}}),
                         {"state": "held", "label": "auto: GitHub refuses"})
        self.assertEqual(self.auto(state={"github": {"why": "error"}}),
                         {"state": "on", "label": "auto"})

    def test_no_auto_mark_when_off_or_already_started(self):
        self.assertIsNone(self.auto(requested=False))
        self.assertIsNone(self.auto(mode="plan"))
        self.assertIsNone(self.auto(state={"auto_reviews": {"o/r#1": NOW}}))

    def test_a_started_item_is_marked(self):
        self.assertEqual(dashboard.auto_view("o/r#1", item(auto=True), False, None),
                         {"state": "started", "label": "auto"})

    def test_a_refused_start_says_why_it_waits_for_its_next_try(self):
        rec = {"at": NOW, "why": "stack forks at #272", "tries": 1, "next": NOW + 600}
        with mock.patch("time.time", return_value=NOW):
            self.assertEqual(self.auto(state={"auto_retry": {"o/r#1": rec}}),
                             {"state": "held", "label": "auto: stack forks at #272"})

    def test_a_refused_start_is_on_again_once_its_wait_is_up(self):
        rec = {"at": NOW - 900, "why": "stack forks at #272", "tries": 1, "next": NOW - 300}
        with mock.patch("time.time", return_value=NOW):
            self.assertEqual(self.auto(state={"auto_retry": {"o/r#1": rec}}),
                             {"state": "on", "label": "auto"})

    def test_a_long_reason_is_cut_on_the_row(self):
        why = "could not list the open PRs of owner/repo, and more words"
        rec = {"at": NOW, "why": why, "tries": 1, "next": NOW + 600}
        with mock.patch("time.time", return_value=NOW):
            self.assertEqual(self.auto(state={"auto_retry": {"o/r#1": rec}})["label"],
                             "auto: " + why[:39] + "…")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class ColumnTest(unittest.TestCase):
    def place(self, it, live=None):
        ctx = {"live": live or {}, "sends": [], "stalled": False}
        return dashboard.column_of(row(drafted="123"), it, {}, ctx)

    def test_a_publish_card_needs_you_with_the_draft_as_its_cause(self):
        section, extras = self.place(item(review_draft=draft()))
        self.assertEqual((section, extras["why"]), ("needs", "PUBLISH"))
        self.assertEqual(extras["cause"], "PUBLISH:123")

    def test_a_publish_card_held_by_you_stays_on_hold(self):
        it = item(review_draft=draft(), hold={"by": "you", "reason": "", "since": NOW})
        self.assertEqual(self.place(it)[0], "hold")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class RefusalAndTextTest(unittest.TestCase):
    def test_p_is_refused_without_a_draft(self):
        m = model({"o/r#2032": item()})
        self.assertEqual(dashboard.row_refusal(m, "draft", card()),
                         "p only applies to cards with a review draft")
        m = model({"o/r#2032": item(review_draft=draft())})
        self.assertIsNone(dashboard.row_refusal(m, "draft", card()))

    def test_remove_says_the_draft_is_discarded(self):
        m = model({"o/r#2032": item(review_draft=draft())})
        with mock.patch.object(dashboard, "unsaved_work", return_value=([], 0, "")):
            text = dashboard.row_confirm(m, "remove", card(), unsaved=False)
        self.assertIn("untracked; its review draft is discarded)", text)

    def test_notify_names_the_verdict_and_comments(self):
        rv = review(row(), item(review_draft=draft()), [])
        self.assertEqual(dashboard.notify_text(card(why="PUBLISH", review=rv)),
                         "review ready: request changes, 2 comments")
        rv = review(row(), item(review_draft=draft("approve", 0)), [])
        self.assertEqual(dashboard.notify_text(card(why="PUBLISH", review=rv)),
                         "review ready: approve")

    def test_the_sidebar_says_review_ready(self):
        tokens = dashboard.sidebar_tokens(card(rounds=2), "needs")
        self.assertEqual(tokens["ap_kind"], "🔴 review ready")
        self.assertEqual(tokens["ap_rounds"], "")

    def test_the_kitchen_lines(self):
        def line(ev):
            return dashboard.kitchen_reaction(ev)["text"]
        self.assertEqual(line({"kind": "request", "auto": True,
                               "text": "go o/r#2032"}), "auto-review: go r#2032")
        self.assertEqual(line({"kind": "go", "auto": True, "key": "o/r#2032",
                               "title": "t"}), "auto-started r#2032 t")
        self.assertEqual(line({"kind": "draft", "key": "o/r#2032",
                               "verdict": "changes", "comments": 3}),
                         "review ready r#2032: request changes, 3 comments")
        self.assertEqual(line({"kind": "published", "key": "o/r#2032",
                               "verdict": "approve"}), "review posted r#2032 (approve)")
        self.assertEqual(line({"kind": "published", "key": "o/r#2032",
                               "verdict": "changes"}),
                         "review posted r#2032 (request changes)")
        self.assertEqual(line({"kind": "draft-none", "key": "o/r#2032",
                               "reason": "already approved"}),
                         "nothing to post r#2032: already approved")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class PublishRequestTest(unittest.TestCase):
    def publish(self, e):
        with mock.patch.object(dashboard, "find_row", return_value=e), \
                mock.patch.object(dashboard, "queue_request",
                                  side_effect=lambda t: dashboard.Result(True, f"queued '{t}'")) as q:
            res = dashboard.publish_request(model(), "o/r#2032")
        return res, q

    def test_a_ready_card_queues_publish(self):
        rv = review(row(), item(review_draft=draft()), [])
        res, q = self.publish(card(review=rv))
        self.assertEqual(res.message, "queued 'publish o/r#2032'")
        q.assert_called_once_with("publish o/r#2032")

    def test_a_stale_card_says_the_agent_updates_first(self):
        rv = review(row(stale="#2032"), item(review_draft=draft()), [])
        res, _ = self.publish(card(review=rv))
        self.assertIn("the agent updates the draft first", res.message)

    def test_refusals(self):
        self.assertEqual(self.publish(card())[0].message, "no review draft to publish")
        rv = review(row(), item(review_draft=draft()), [{"reason": "publish"}])
        self.assertEqual(self.publish(card(review=rv))[0].message, "already publishing")

    def test_the_reader_text_and_stale_banner(self):
        lines = dashboard.reader_lines("## #2032 · Request changes\n\n### `a.ts:4`\n",
                                       60)
        self.assertEqual(lines[0], ("#2032 · Request changes", "bold"))
        self.assertEqual(lines[2], ("a.ts:4", "cyan"))
        banner = dashboard.stale_banner(draft(
            layers=[{"pr": 2032, "stale": True}, {"pr": 2033, "stale": True}]))
        self.assertEqual(banner[0][0], "↻ #2032 and #2033 have new commits since this draft.")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class CardRenderTest(unittest.TestCase):
    def view(self, items):
        view = object.__new__(dashboard.Dashboard)
        view.m = model(items)
        view.sel_key = None
        view.console = Console(file=io.StringIO(), width=60, height=20)
        return view

    def test_a_review_card_shows_its_verdict_and_next_key(self):
        rv = review(row(), item(review_draft=draft()), [])
        view = self.view({"o/r#2032": item(review_draft=draft())})
        text = "\n".join(line.plain for line in
                          view.card_body(card(review=rv, note="Approve the retry."), 50))
        self.assertIn("review ready", text)
        self.assertIn("± changes · 2 comments", text)
        self.assertIn("p read & publish", text)
        self.assertNotIn("0/", text)

    def test_a_requested_pick_row_marks_its_auto_state(self):
        view = self.view({})
        e = card(kind="PROPOSE", pick_kind="review requested", title="t",
                 auto={"state": "on", "label": "auto"})
        self.assertIn("⏭ auto", view.pick_line(1, e, True, 1, 10, 16, 80).plain)
        e["queue"] = {"ahead": 0, "label": "waits for a slot, next"}
        self.assertEqual(dashboard.pick_mark(e).plain, "⏳ waits for a slot, next")

    def test_the_reader_scrolls_and_goes_back_on_q(self):
        view = self.view({"o/r#2032": item(review_draft=draft())})
        rv = review(row(), item(review_draft=draft()), [])
        e = card(review=rv)
        view.reading = {"e": e, "lines": [("line", "")] * 40, "top": 0, "opened": 0}
        view.console.print(view.reader())
        self.assertIn("publish as your review", view.console.file.getvalue())
        view.read_key("j")
        self.assertEqual(view.reading["top"], 1)
        view.read_key("q")
        self.assertIsNone(view.reading)


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class UntrackedPickAutoTest(unittest.TestCase):
    def test_a_requested_pick_row_carries_its_auto_mark_through_the_view(self):
        m = model(state={"items": {}, "paused": True})
        m.snap = {"rows": []}
        pick = {"kind": "PROPOSE", "key": "o/r#2032", "title": "t",
                "fields": {"requested": "1", "mode": "comment"}}
        with mock.patch.object(dashboard.scan, "engine_mode", return_value="on"), \
                mock.patch.object(dashboard.scan, "AUTO_REVIEW", True):
            e = m.entry(pick, "o/r#2032", None, {}, {}, NOW, None)
            view = dashboard.entry_view(m, e, "pick", 1)
        self.assertEqual(view["auto"], {"state": "held", "label": "auto: paused"})
        self.assertTrue(view["requested"])
        self.assertEqual(view["pick_kind"], "review requested")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class ReaderKeysTest(unittest.TestCase):
    def reader(self, opened, state="ready"):
        view = object.__new__(dashboard.Dashboard)
        view.m = model({"o/r#2032": item(review_draft=draft())})
        view.console = Console(file=io.StringIO(), width=120, height=20)
        e = card(review=review(row(), item(review_draft=draft()), [], None))
        e["review"]["state"] = state
        view.reading = {"e": e, "lines": [("line", "")] * 40, "top": 0,
                        "opened": opened}
        return view

    def test_a_y_in_the_grace_and_its_held_repeats_do_not_publish(self):
        view = self.reader(opened=1000.0)
        with mock.patch.object(dashboard, "publish_request") as pub:
            for t in (1000.2, 1000.7, 1000.73, 1000.76, 1001.3):
                with mock.patch.object(dashboard.time, "time", return_value=t):
                    view.read_key("y")
        pub.assert_not_called()
        self.assertIsNotNone(view.reading)

    def test_a_fresh_y_after_the_grace_publishes(self):
        view = self.reader(opened=1000.0)
        with mock.patch.object(dashboard.time, "time", return_value=1000.2):
            view.read_key("y")
        with mock.patch.object(dashboard, "publish_request",
                               return_value=dashboard.Result(True, "queued")) as pub, \
                mock.patch.object(dashboard.time, "time", return_value=1002.0):
            view.read_key("y")
        pub.assert_called_once_with(view.m, "o/r#2032")
        self.assertIsNone(view.reading)

    def test_a_publishing_draft_is_not_published_again(self):
        view = self.reader(opened=1000.0, state="publishing")
        with mock.patch.object(dashboard, "publish_request") as pub, \
                mock.patch.object(dashboard.time, "time", return_value=1002.0):
            view.read_key("y")
        pub.assert_not_called()

    def test_the_title_names_the_verdict_comments_and_age(self):
        view = self.reader(opened=1000.0)
        view.reading["e"]["review"].update(verdict="changes", comments=2,
                                           at=int(time.time()) - 720)
        out = io.StringIO()
        view.console = Console(file=out, width=120, height=20)
        view.console.print(view.reader())
        self.assertIn("± changes · 2 comments · drafted 12m ago", out.getvalue())

    def test_a_publishing_draft_opens_with_its_status_line(self):
        view = self.reader(opened=1000.0, state="publishing")
        e = view.reading["e"]
        with mock.patch.object(dashboard, "row_refusal", return_value=None), \
                mock.patch.object(dashboard, "perform",
                                  return_value=dashboard.Result(True, "## #2032\n")):
            view.reading = None
            view.open_reader(e)
        self.assertEqual(view.reading["lines"][0], ("publishing…", "bold cyan"))


if __name__ == "__main__":
    unittest.main()
