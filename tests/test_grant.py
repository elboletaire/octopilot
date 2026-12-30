"""grant, and the dashboard's R (reset-rounds): reset the review rounds of a capped
item. An agent-driven item is resumed through the queue, never typed into directly."""
import contextlib
import copy
import io
import json
import time
import types
import unittest
from unittest import mock

from tests import fake
import engine
import scan
from tests.stand import HEAD, REPO, RequestCase

try:
    import dashboard
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

PR = f"{REPO}#31"
STACK = f"{REPO}#30"
CAP = scan.MAX_REVIEW_ROUNDS


def capped(**kw):
    """A fix item that stopped at the cap, its agent's `capped` report not yet history."""
    item = {"mode": "fix", "branch": "feat/b", "session": "w9", "phase": "fixing",
            "pr": 31, "driver": "agent", "review_rounds": CAP,
            "capped_at": int(time.time()) - 60, "last_seen": int(time.time()) - 120,
            "last_report": {"state": "capped", "at": int(time.time()) - 60,
                            "msg": "out of rounds"}}
    item.update(kw)
    return item


class GrantTest(RequestCase):
    def events(self):
        with open(scan.EVENTS_FILE) as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def test_grant_resets_the_rounds_and_lifts_the_cap(self):
        self.save({PR: capped()})
        self.assertEqual(self.handle(f"grant {PR}"),
                         f"{PR} rounds=0/{CAP}, the agent is resumed")
        it = scan.load()["items"][PR]
        self.assertEqual(it["review_rounds"], 0)
        self.assertNotIn("capped_at", it)
        self.assertIn("reset-rounds", [e["kind"] for e in self.events()])

    def test_grant_on_a_working_agent_resets_rounds_and_queues_nothing(self):
        self.save({PR: capped(review_rounds=2, capped_at=None, last_report={})})
        self.assertEqual(self.handle(f"grant {PR}"), f"{PR} rounds=0/{CAP}")
        self.assertEqual(scan.load()["items"][PR]["review_rounds"], 0)
        self.assertEqual(scan.load()["pending_sends"], [])

    def test_grant_drops_a_capped_rerequest(self):
        self.save({PR: capped(capped_rerequest={"head": "abc1234",
                                                "at": int(time.time()) - 60})})
        self.handle(f"grant {PR}")
        self.assertNotIn("capped_rerequest", scan.load()["items"][PR])

    def test_grant_makes_the_capped_report_history(self):
        self.save({PR: capped()})
        self.assertNotEqual(scan.live_report(scan.load()["items"][PR], {}), {})
        self.handle(f"grant {PR}")
        self.assertEqual(scan.live_report(scan.load()["items"][PR], {}), {})

    def test_grant_queues_the_resume_for_an_agent_item(self):
        self.save({PR: capped()})
        self.handle(f"grant {PR}")
        [entry] = scan.load()["pending_sends"]
        self.assertEqual((entry["key"], entry["template"], entry["reason"]),
                         (PR, "rounds-reset", "grant"))
        self.assertIs(entry.get("user"), True)
        self.assertEqual(entry["subs"], {"KEY": PR, "MAX": CAP, "WHO": "The user", "WHY": ""})
        self.assertEqual(self.texts(), [])

    def test_the_users_resume_says_the_user_granted_it(self):
        self.save({PR: capped()})
        self.handle(f"grant {PR}")
        [entry] = scan.load()["pending_sends"]
        text = " ".join(scan.render_for(scan.load(), "rounds-reset", entry["subs"]).split())
        self.assertTrue(text.startswith(f"The user granted you another {CAP} review rounds. "
                                        f"Your count is back to 0/{CAP}, and the cap no longer "
                                        "stops you."))

    def test_an_orchestrators_grant_is_logged_with_its_reason_and_says_who_granted_it(self):
        self.save({PR: capped()})
        with contextlib.redirect_stdout(io.StringIO()):
            scan.grant_rounds(scan.load(), PR, by=f"{REPO}!5", reason="the finding is fixed")
        [event] = [e for e in self.events() if e["kind"] == "reset-rounds"]
        self.assertEqual((event["by"], event["reason"]), (f"{REPO}!5", "the finding is fixed"))
        [entry] = scan.load()["pending_sends"]
        self.assertNotIn("user", entry)
        text = " ".join(scan.render_for(scan.load(), "rounds-reset", entry["subs"]).split())
        self.assertTrue(text.startswith(f"Your epic's orchestrator granted you another {CAP} "
                                        "review rounds: the finding is fixed. Your count is back"))

    def test_a_users_grant_logs_no_reason(self):
        self.save({PR: capped()})
        self.handle(f"grant {PR}")
        [event] = [e for e in self.events() if e["kind"] == "reset-rounds"]
        self.assertNotIn("by", event)
        self.assertNotIn("reason", event)

    def test_a_users_grant_with_a_reason_is_refused(self):
        self.save({PR: capped()})
        self.assertEqual(self.handle(f"grant {PR} -- why"),
                         f"grant {PR} refused: only an epic's orchestrator gives a reason")
        self.assertEqual(scan.load()["items"][PR]["review_rounds"], CAP)

    def test_the_resume_is_sent_by_the_drain_with_the_loop_step(self):
        self.save({PR: capped()})
        self.handle(f"grant {PR}")
        self.assertEqual(engine.deliver_pending(self.ctx()), [f"{PR}: sent"])
        [text] = self.texts()
        self.assertIn(f'$A claim-round "{PR}"', text)
        self.assertNotIn("{{", text)
        self.assertEqual(scan.load()["pending_sends"], [])

    def test_a_blocked_resume_waits_in_the_queue(self):
        self.save({PR: capped()})
        self.handle(f"grant {PR}")
        self.reply = (False, "agent_blocked")
        self.assertEqual(engine.deliver_pending(self.ctx()),
                         [f"{PR}: blocked, kept for retry"])
        [entry] = scan.load()["pending_sends"]
        self.assertEqual(entry["error"], engine.BLOCKED)

    def test_a_second_grant_replaces_the_queued_resume(self):
        self.save({PR: capped()})
        self.handle(f"grant {PR}")
        self.handle(f"grant {PR}")
        self.assertEqual(len(scan.load()["pending_sends"]), 1)

    def test_an_orchestrator_item_is_not_resumed(self):
        self.save({PR: capped(driver="orchestrator", mode="comment")})
        self.assertEqual(self.handle(f"grant {PR}"), f"{PR} rounds=0/{CAP}")
        self.assertEqual(scan.load()["pending_sends"], [])

    def test_a_stack_layer_grants_its_stack_item(self):
        self.save({STACK: capped(pr=30, branch="feat/a",
                                 stack=[{"pr": 30, "branch": "feat/a"},
                                        {"pr": 31, "branch": "feat/b"}])})
        self.assertEqual(self.handle(f"grant {PR}"),
                         f"{STACK} rounds=0/{CAP}, the agent is resumed")
        self.assertEqual(scan.load()["items"][STACK]["review_rounds"], 0)

    def test_an_untracked_key_is_refused(self):
        self.assertEqual(self.handle(f"grant {PR}"),
                         f"grant {PR} refused: {PR} is not tracked")
        self.assertEqual([k for k, _, _ in self.logs], ["request-refused"])

    def test_grant_runs_while_paused(self):
        self.save({PR: capped(driver="orchestrator", mode="comment")}, paused=True)
        self.assertEqual(self.handle(f"grant {PR}"), f"{PR} rounds=0/{CAP}")

    def test_a_granted_comment_item_may_be_re_reviewed(self):
        self.save({PR: capped(driver="orchestrator", mode="comment")})
        self.assertIn(f"at the review cap ({CAP}/{CAP})", self.handle(f"re-review {PR}"))
        self.handle(f"grant {PR}")
        with mock.patch.object(scan, "reboot", return_value=3):
            self.assertNotIn("review cap", self.handle(f"re-review {PR}"))

    def test_the_dashboard_r_key_runs_the_same_grant(self):
        self.save({PR: capped()})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scan.dispatch("reset-rounds", ["reset-rounds", PR], scan.load())
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), f"{PR} rounds=0/{CAP}, the agent is resumed")
        self.assertEqual([e["template"] for e in scan.load()["pending_sends"]],
                         ["rounds-reset"])

    def test_reset_rounds_of_an_untracked_key_fails(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = scan.dispatch("reset-rounds", ["reset-rounds", PR], scan.load())
        self.assertEqual(code, 1)
        self.assertIn("is not tracked", err.getvalue())


PR_DETAIL = {"url": f"https://github.com/{REPO}/pull/31", "title": "Second layer",
             "state": "OPEN", "isDraft": False, "headRefOid": HEAD,
             "headRefName": "feat/b", "statusCheckRollup": [], "reviews": [],
             "comments": [], "reviewRequests": [], "reviewDecision": None}


class GrantedCardTest(unittest.TestCase):
    """What the scan shows for a card after a grant, from the scan's own rows."""

    def state(self, item):
        state = copy.deepcopy(scan.EMPTY)
        state["items"] = {PR: item}
        return state

    def rows(self, state):
        with fake.fake_world(pr_detail=lambda slug, number: PR_DETAIL):
            found, _, _, _ = scan.scan(state)
        return {key: (kind, text) for kind, key, text in found}

    def grant(self, state):
        with fake.fake_world(pr_detail=lambda slug, number: PR_DETAIL), \
                contextlib.redirect_stdout(io.StringIO()):
            scan.grant_rounds(state, PR)

    def test_an_agent_card_stamped_this_second_leaves_capped_after_a_grant(self):
        now = int(time.time())
        state = self.state(capped(capped_at=None, last_seen=now - 120,
                                  last_report={"state": "capped", "at": now,
                                               "msg": "out of rounds"}))
        self.assertEqual(self.rows(state)[PR][0], "CAPPED")
        self.grant(state)
        self.assertNotEqual(self.rows(state)[PR][0], "CAPPED")

    def test_a_push_mode_capped_card_is_reviewed_again_after_a_grant(self):
        state = self.state({"mode": "fix", "branch": "feat/b", "session": "w9",
                            "phase": "fixing", "pr": 31, "review_rounds": CAP,
                            "reviewed_sha": "0ld1234aaa"})
        kind, text = self.rows(state)[PR]
        self.assertEqual(kind, "CAPPED")
        self.assertIn("cap=push", text)
        self.grant(state)
        self.assertEqual(self.rows(state)[PR][0], "REVIEW")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class GrantConfirmTest(unittest.TestCase):
    def confirm(self, driver):
        model = types.SimpleNamespace(state={})
        return dashboard.row_confirm(model, "grant", {"key": PR, "driver": driver})

    def test_the_confirm_says_who_reviews_next_by_driver(self):
        self.assertEqual(self.confirm("agent"),
                         f"press R again to reset {PR}'s review rounds to 0/{CAP} "
                         "(its agent carries on)")
        self.assertEqual(self.confirm("orchestrator"),
                         f"press R again to reset {PR}'s review rounds to 0/{CAP} "
                         "(octopilot reviews again)")


if __name__ == "__main__":
    unittest.main()
