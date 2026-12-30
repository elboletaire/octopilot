"""The epic step: each epic's sessions' news, the one queued send that carries it to the
orchestrator, the release of queued sessions into the inbox within EPIC_MAX_CHILDREN,
and the holds (the user's hold, a pause, the wind-down). GitHub, herdr and git are
faked (tests/stand.py)."""
import copy
import time
import unittest
from unittest import mock

import engine
import epic
import scan
from engine import deliver_pending
from tests.stand import REPO, RequestCase

EPIC = f"{REPO}!5"
ISSUE = f"{REPO}!12"
NEXT = f"{REPO}!13"
PR = f"{REPO}#31"
CHILD = "labels-api"
NEXT_CHILD = "auth-api"


def record(children=(), approved=True, news=()):
    rec = epic.new_record("Add login")
    rec["children"] = [copy.deepcopy(c) for c in children]
    rec["approved_at"] = 1 if approved else None
    rec["news"] = list(news)
    return rec


def session(cid, state, key=None, repo=REPO):
    return {"id": cid, "repo": repo, "title": cid, "summary": "s", "state": state,
            "key": key, "pr": None, "seen": None, "error": None, "at": 1}


def orchestrator(rec, **extra):
    return {"mode": "fix", "session": "w5", "phase": "working", "epic": rec, **extra}


class EpicStepTest(RequestCase):
    def setUp(self):
        super().setUp()
        self.now = int(time.time())

    def put(self, children=(), items=None, news=(), epic_extra=None, **state):
        """The epic (with `children`) and `items`, saved as the scratch state."""
        rec = record(children, news=news)
        self.save({EPIC: orchestrator(rec, **(epic_extra or {})), **(items or {})},
                  **state)

    def step(self):
        engine._epic_step(self.ctx())

    def rec(self):
        return scan.load()["items"][EPIC]["epic"]

    def child(self, cid=CHILD):
        return epic.child(self.rec(), cid)

    def inbox(self):
        return [(m["text"], m.get("epic")) for m in scan.load().get("inbox") or []]

    def epic_sends(self):
        return [p for p in scan.load().get("pending_sends", [])
                if p["reason"] == "epic-news"]

    def session_item(self, pr=None, report=None, added=1, key=ISSUE):
        it = {"mode": "fix", "session": "w9", "phase": "working", "branch": "feat/x",
              "added": added, "pr": pr, "parent": EPIC}
        if report:
            it["last_report"] = report
        return {key: it}

    def test_a_session_report_is_one_news_line_and_one_queued_send(self):
        items = self.session_item(report={"state": "ready", "msg": "done", "at": 100})
        self.put([session(CHILD, "started", key=ISSUE)], items=items)
        self.step()
        news = self.rec()["news"]
        self.assertIn("`labels-api` (`owner/repo!12`): started", news)
        self.assertIn("`labels-api` reported `ready`: `done`", news)
        self.assertEqual([p["key"] for p in self.epic_sends()], [EPIC])
        self.assertEqual(self.epic_sends()[0]["mark"], {"op": "epic-news"})
        # The same report next tick is not news again, and nothing is queued twice.
        self.step()
        self.assertEqual(len(self.rec()["news"]), len(news))
        self.assertEqual(len(self.epic_sends()), 1)

    def test_a_pr_opening_is_news(self):
        items = self.session_item(pr=31)
        self.put([session(CHILD, "started", key=ISSUE)], items=items)
        self.step()
        self.assertIn("`labels-api` (`owner/repo!12`) opened PR #31", self.rec()["news"])
        self.assertEqual(self.child()["pr"], 31)

    def test_a_session_re_keyed_and_merged_in_one_tick_is_merged(self):
        items = self.session_item(pr=31, key=PR)
        items[PR]["prev_keys"] = [ISSUE]
        self.put([session(CHILD, "started", key=ISSUE)], items=items)
        self.step()
        self.assertEqual(self.child()["key"], PR)
        # The cleanup of the merge runs between the two steps.
        state = scan.load()
        del state["items"][PR]
        state["handled_merges"] = [PR]
        scan.save(state)
        self.step()
        self.assertEqual(self.child()["state"], "merged")
        self.assertIn("`labels-api` (`owner/repo#31`): PR merged, session cleaned up",
                      self.rec()["news"])

    def test_a_vanished_session_is_gone_unless_its_key_was_handled(self):
        self.put([session(CHILD, "started", key=ISSUE)])
        self.step()
        self.assertEqual(self.child()["state"], "gone")
        self.assertIn("`labels-api` (`owner/repo!12`): its session is gone",
                      self.rec()["news"])

    def test_a_user_removal_is_news_and_a_removal_by_an_agent_is_not(self):
        items = self.session_item()
        self.put([session(CHILD, "started", key=ISSUE)], items=items)
        scan.cleanup_item(scan.load(), ISSUE, event="remove", by=f"{REPO}#31")
        self.assertFalse(self.child().get("removed"))
        self.put([session(CHILD, "started", key=ISSUE)], items=items)
        scan.cleanup_item(scan.load(), ISSUE, event="remove")
        self.assertTrue(self.child()["removed"])
        self.step()
        self.assertEqual(self.child()["state"], "gone")
        self.assertIn("`labels-api` (`owner/repo!12`): the user removed it", self.rec()["news"])

    def test_a_detach_is_the_users_removal_even_right_after_a_re_key(self):
        items = {PR: dict(self.session_item()[ISSUE], pr=31, prev_keys=[ISSUE], session=None)}
        self.put([session(CHILD, "started", key=ISSUE)], items=items)
        self.assertTrue(scan.detach_item(scan.load(), PR)["ok"])
        self.assertTrue(self.child()["removed"])

    def test_with_no_epic_the_step_takes_no_lock(self):
        self.save({ISSUE: {"mode": "fix", "session": "w8", "phase": "working"}})
        with mock.patch.object(scan, "locked", side_effect=AssertionError("locked")):
            self.step()

    def test_a_closed_pr_is_news_once(self):
        items = self.session_item(pr=31, report=None)
        self.put([session(CHILD, "started", key=ISSUE)], items=items)
        self.step()
        self.assertIsNotNone(self.child()["seen"])
        # A closed row is read from the rows the tick carries.
        ctx = self.ctx()
        ctx.rows = [{"kind": "CLOSED", "key": ISSUE, "fields": {}}]
        engine._epic_step(ctx)
        self.assertIn("`labels-api` (`owner/repo!12`): its PR was closed without merging",
                      self.rec()["news"])

    def test_a_start_still_in_the_inbox_is_not_lost(self):
        self.put([session(CHILD, "starting", key=ISSUE)],
                 inbox=[{"at": 1, "text": f"REQUEST go {ISSUE}", "epic": EPIC}])
        self.step()
        self.assertEqual(self.child()["state"], "starting")

    def test_a_start_the_inbox_lost_is_noticed_and_released_again(self):
        self.put([session(CHILD, "starting", key=ISSUE)])
        self.step()
        self.assertIn("was lost: queued again", self.rec()["news"][0])
        self.assertEqual(self.child()["state"], "starting")
        self.assertEqual(self.inbox(), [(f"REQUEST go {ISSUE}", EPIC)])

    def test_a_start_lost_twice_fails_and_says_so(self):
        self.put([session(CHILD, "starting", key=ISSUE)])
        self.step()
        self.assertEqual(self.child()["state"], "starting")
        state = scan.load()
        state["inbox"] = []
        scan.save(state)
        self.step()
        self.assertEqual(self.child()["state"], "failed")
        self.assertEqual(self.child()["error"], "start lost twice")
        self.assertIn("start of `labels-api` failed: `start lost twice`", self.rec()["news"])
        self.assertEqual(self.inbox(), [])

    def test_news_the_orchestrator_could_not_take_waits_for_a_new_line(self):
        self.put([], news=["one"])
        self.reply = (False, "dead")
        self.step()
        for _ in range(engine.MAX_TRIES):
            deliver_pending(self.ctx())
        self.assertEqual(self.epic_sends(), [])
        self.assertTrue(self.rec()["news_held"])
        self.step()
        self.assertEqual(self.epic_sends(), [])
        state = scan.load()
        epic.add_news(state["items"][EPIC]["epic"], "two")
        scan.save(state)
        self.step()
        self.assertEqual(len(self.epic_sends()), 1)

    def test_an_item_another_epic_parents_is_not_the_session(self):
        items = self.session_item(pr=31)
        items[ISSUE]["parent"] = f"{REPO}!6"
        self.put([session(CHILD, "started", key=ISSUE)], items=items)
        self.step()
        self.assertEqual(self.child()["state"], "gone")
        self.assertNotIn("`labels-api` (`owner/repo!12`) opened PR #31", self.rec()["news"])

    def test_queued_sessions_are_released_up_to_the_limit(self):
        queued = [session(CHILD, "queued", key=ISSUE),
                  session(NEXT_CHILD, "queued", key=NEXT),
                  session("third", "queued", key=f"{REPO}!14"),
                  session("fourth", "queued", key=f"{REPO}!15")]
        self.put(queued)
        with mock.patch.object(scan, "EPIC_MAX_CHILDREN", 3):
            self.step()
        self.assertEqual([m for m, _ in self.inbox()],
                         [f"REQUEST go {ISSUE}", f"REQUEST go {NEXT}",
                          f"REQUEST go {REPO}!14"])
        self.assertEqual({epic_key for _, epic_key in self.inbox()}, {EPIC})
        self.assertEqual(self.child("fourth")["state"], "queued")
        self.assertEqual(self.child()["state"], "starting")

    def test_a_started_session_that_holds_a_slot_counts_against_the_limit(self):
        items = self.session_item(added=int(time.time()))
        self.put([session(CHILD, "started", key=ISSUE),
                  session(NEXT_CHILD, "queued", key=NEXT)], items=items)
        with mock.patch.object(scan, "EPIC_MAX_CHILDREN", 1):
            self.step()
            self.assertEqual(self.inbox(), [])
            # The session's slot is free once its agent is no longer busy.
            state = scan.load()
            state["items"][ISSUE]["added"] = 1
            scan.save(state)
            self.step()
        self.assertEqual(self.inbox(), [(f"REQUEST go {NEXT}", EPIC)])

    def test_the_step_keeps_the_stage_on_the_record(self):
        self.put([session(CHILD, "started", key=ISSUE)], items=self.session_item())
        self.step()
        stage = self.rec()["stage"]
        self.assertEqual((stage["id"], stage["text"]),
                         ("building", "Building · 0/1 ready · sessions at work"))

    def test_a_second_step_with_nothing_new_does_not_save(self):
        self.put([session(CHILD, "started", key=ISSUE)], items=self.session_item())
        self.step()
        with mock.patch.object(scan, "save") as save:
            self.step()
        save.assert_not_called()

    def test_a_session_the_user_answered_is_at_work_on_the_record(self):
        child = session(CHILD, "started", key=ISSUE)
        report = {"state": "blocked", "at": self.now - 60, "msg": "a question"}
        answer = {"key": ISSUE, "template": "t", "subs": {}, "at": self.now, "tries": 0,
                  "error": None, "reason": "message", "user": True}
        self.put([child], items=self.session_item(pr=31, report=report), pending_sends=[answer])
        self.step()
        self.assertEqual(self.child()["seen"].split("|")[1], "blocked")
        self.assertEqual(self.rec()["stage"]["text"], "Building · 0/1 ready · sessions at work")
        self.put([child], items=self.session_item(pr=31, report=report))
        self.step()
        self.assertEqual(self.rec()["stage"]["text"], "Building · 0/1 ready · 1 session needs you")

    def test_the_stage_time_moves_only_when_its_id_changes(self):
        self.put([session(CHILD, "started", key=ISSUE)], items=self.session_item())
        self.set_stage({"id": "building", "text": "old", "at": 5})
        self.step()
        self.assertEqual(self.rec()["stage"]["at"], 5)
        self.assertNotEqual(self.rec()["stage"]["text"], "old")
        self.set_stage({"id": "plan", "text": "old", "at": 5})
        self.step()
        self.assertGreaterEqual(self.rec()["stage"]["at"], self.now)

    def set_stage(self, stage):
        state = scan.load()
        state["items"][EPIC]["epic"]["stage"] = stage
        scan.save(state)

    def test_a_dry_run_stores_no_stage(self):
        self.put([session(CHILD, "started", key=ISSUE)], items=self.session_item())
        ctx = self.ctx()
        ctx.dry_run = True
        engine._epic_step(ctx)
        self.assertNotIn("stage", self.rec())

    def test_the_user_hold_stops_the_release_and_the_news(self):
        self.put([session(CHILD, "queued", key=ISSUE)], news=["a line"],
                 epic_extra={"hold": {"by": "user", "reason": "", "since": 1}})
        self.step()
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.epic_sends(), [])
        self.assertEqual(self.child()["state"], "queued")

    def test_a_pause_holds_the_release_but_not_the_news(self):
        self.put([session(CHILD, "queued", key=ISSUE)], news=["a line"], paused=True)
        self.step()
        self.assertEqual(self.inbox(), [])
        self.assertEqual(len(self.epic_sends()), 1)

    def test_the_wind_down_holds_the_release_until_the_stamp(self):
        self.put([session(CHILD, "queued", key=ISSUE)])
        with mock.patch.object(scan, "wind_down", return_value="yes"):
            self.step()
        self.assertEqual(self.inbox(), [])
        state = scan.load()
        state["items"][EPIC]["epic"]["past_wind_down"] = time.strftime("%Y-%m-%d")
        scan.save(state)
        with mock.patch.object(scan, "wind_down", return_value="yes"):
            self.step()
        self.assertEqual(self.inbox(),
                         [(f"REQUEST go {ISSUE} (confirmed past wind-down)", EPIC)])

    def test_the_news_waits_while_the_epic_is_held_and_is_dropped_when_queued(self):
        self.put([], news=["a line"])
        self.step()
        self.assertEqual(len(self.epic_sends()), 1)
        state = scan.load()
        state["items"][EPIC]["hold"] = {"by": "user", "reason": "", "since": 1}
        scan.save(state)
        out = deliver_pending(self.ctx())
        self.assertEqual(out, [f"{EPIC}: dropped, the epic is held"])
        self.assertEqual(self.texts(), [])
        self.assertEqual(self.rec()["news"], ["a line"])

    def test_the_news_goes_out_once_and_clears_the_lines(self):
        self.put([], news=["one", "two"])
        self.step()
        self.assertEqual(deliver_pending(self.ctx()), [f"{EPIC}: sent"])
        self.assertIn("> one\n> two", self.texts()[-1])
        self.assertIn("comes from the engine", self.texts()[-1])
        self.assertEqual(self.rec()["news"], [])
        self.assertEqual(self.epic_sends(), [])

    def test_a_dry_run_changes_nothing(self):
        self.put([session(CHILD, "queued", key=ISSUE)], news=["a line"])
        engine._epic_step(engine.Ctx(dry_run=True, sent_keys=set(), log=self.log, rows=[]))
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.epic_sends(), [])

    def test_without_an_epic_the_step_changes_nothing(self):
        self.save({ISSUE: {"mode": "fix", "session": "w8", "phase": "working"}})
        self.step()
        self.assertEqual(scan.load().get("inbox") or [], [])
        self.assertEqual(scan.load().get("pending_sends") or [], [])


if __name__ == "__main__":
    unittest.main()
