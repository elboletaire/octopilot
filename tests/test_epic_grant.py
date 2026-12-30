"""R on an epic card (dashboard.py, grant on an epic): offered when one of its sessions is
at the round limit, and it resets only those sessions, one failure not stopping the rest."""
import unittest
from unittest import mock

from tests import test_epic_board as board
from tests.test_epic_board import NOW
import epic

try:
    import dashboard
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

APP, SAAS = board.APP, board.SAAS
EPIC = f"{APP}!1861"
CAPPED_A, CAPPED_B, WORKING = f"{SAAS}#996", f"{SAAS}#997", f"{SAAS}#998"
NONE = "no session of this epic is at its round limit"


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class EpicGrantTest(unittest.TestCase):
    model = board.EpicBoardTest.model
    build = board.EpicBoardTest.build
    find = board.EpicBoardTest.find

    def epic(self, *kinds):
        """An epic with three started sessions; the kinds are those of the first ones."""
        rec = board.epic_record()
        keys = [CAPPED_A, CAPPED_B, WORKING]
        rows, items = [board.row("WORKING", EPIC, title="Memberbase 2.0")], {}
        items[EPIC] = board.epic_item(rec)
        for i, (key, kind) in enumerate(zip(keys, kinds + ("WORKING",) * 3)):
            cid = f"session-{i}"
            board.child_record(rec, cid, SAAS, "started", key=key, pr=900 + i)
            ck, child = board.session(key, EPIC, review_rounds=3)
            items[ck] = child
            rows.append(board.row(kind, key, title=cid))
        m, data = self.build(rows, items)
        return m, self.find(data, EPIC)

    def test_grant_is_offered_on_an_epic_card_with_a_capped_session(self):
        m, e = self.epic("CAPPED")
        grant = next(a for a in dashboard.row_actions(m, e) if a["id"] == "grant")
        self.assertEqual((grant["key"], grant["label"]), ("R", "reset rounds"))

    def test_the_confirm_names_the_capped_sessions_only(self):
        m, e = self.epic("CAPPED", "CAPPED")
        confirm = dashboard.row_confirm(m, "grant", e)
        self.assertIn("saas-backend#996, saas-backend#997", confirm)
        self.assertNotIn("saas-backend#998", confirm)
        self.assertEqual(confirm, "press R again to reset the rounds of saas-backend#996, "
                                  f"saas-backend#997 to 0/{dashboard.MAX_REVIEW_ROUNDS} "
                                  "(their agents carry on)")

    def test_the_confirm_says_what_a_session_that_is_not_agent_driven_gets(self):
        m, e = self.epic("CAPPED")
        m.state["items"][CAPPED_A]["driver"] = "orchestrator"
        self.assertTrue(dashboard.row_confirm(m, "grant", e).endswith(
            "(octopilot reviews it again)"))
        m.state["items"][CAPPED_A]["driver"] = "agent"
        self.assertTrue(dashboard.row_confirm(m, "grant", e).endswith(
            "(its agent carries on)"))

    def test_grant_is_refused_on_an_epic_with_no_capped_session(self):
        m, e = self.epic("WORKING")
        self.assertEqual(dashboard.row_refusal(m, "grant", e), NONE)
        self.assertNotIn("grant", [a["id"] for a in dashboard.row_actions(m, e)])

    def test_the_run_action_refuses_it_with_the_same_message(self):
        m, _ = self.epic("WORKING")
        with mock.patch.object(dashboard, "scan_run") as scan_run:
            res = dashboard.run_action(m, "grant", EPIC, {})
        scan_run.assert_not_called()
        self.assertEqual(res, dashboard.Result(False, NONE))

    def test_grant_resets_each_capped_session_and_no_other(self):
        m, e = self.epic("CAPPED", "CAPPED")
        ok = dashboard.Result(True, "reset")
        with mock.patch.object(dashboard, "scan_run", return_value=ok) as scan_run:
            res = dashboard.perform(m, "grant", e)
        self.assertEqual([c.args[0] for c in scan_run.call_args_list],
                         [["reset-rounds", CAPPED_A], ["reset-rounds", CAPPED_B]])
        self.assertEqual(res, dashboard.Result(
            True, "rounds reset: saas-backend#996, saas-backend#997"))

    def test_a_failed_session_does_not_stop_the_others(self):
        m, e = self.epic("CAPPED", "CAPPED")
        replies = [dashboard.Result(False, "saas-backend#996 is not tracked"),
                   dashboard.Result(True, "reset")]
        with mock.patch.object(dashboard, "scan_run", side_effect=replies) as scan_run:
            res = dashboard.perform(m, "grant", e)
        self.assertEqual(scan_run.call_count, 2)
        self.assertEqual(res, dashboard.Result(
            False, "rounds reset: saas-backend#997; not reset: saas-backend#996 "
                   "(saas-backend#996 is not tracked)"))

    def test_a_plain_capped_row_keeps_its_own_grant(self):
        rows = [board.row("CAPPED", f"{SAAS}#7", title="Labels API")]
        m, data = self.build(rows, {f"{SAAS}#7": board.session(f"{SAAS}#7", None)[1]})
        e = self.find(data, f"{SAAS}#7")
        self.assertIsNone(dashboard.row_refusal(m, "grant", e))
        self.assertEqual(dashboard.row_confirm(m, "grant", e),
                         f"press R again to reset {SAAS}#7's review rounds to 0/"
                         f"{dashboard.MAX_REVIEW_ROUNDS} (its agent carries on)")

    def test_a_working_row_is_still_refused_with_its_message(self):
        rows = [board.row("WORKING", f"{SAAS}#7", title="Labels API")]
        m, data = self.build(rows, {f"{SAAS}#7": board.session(f"{SAAS}#7", None)[1]})
        e = self.find(data, f"{SAAS}#7")
        self.assertEqual(dashboard.row_refusal(m, "grant", e), "R only applies to CAPPED rows")


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class OwnedCapCardTest(unittest.TestCase):
    """A capped session its orchestrator still decides on runs on the card, and is the
    user's once the grace is over or the orchestrator cannot act on it."""
    model = board.EpicBoardTest.model
    build = board.EpicBoardTest.build
    find = board.EpicBoardTest.find

    def card(self, cap_at, report=None, news_sent_at=None, held=False, news_held=False,
             session_id="tb-ep"):
        rec = board.epic_record()
        board.child_record(rec, "session-0", SAAS, "started", key=CAPPED_A, pr=900)
        rec["children"][0]["seen"] = f"900|capped|{cap_at}"
        if news_sent_at is not None:
            rec["news_sent_at"] = news_sent_at
        if news_held:
            rec["news_held"] = True
        _, child = board.session(CAPPED_A, EPIC, review_rounds=3, capped_at=cap_at)
        rows = [board.row("WORKING", EPIC, title="Memberbase 2.0"),
                board.row("CAPPED", CAPPED_A, title="session-0")]
        hold = {"by": "you", "reason": "", "since": int(NOW) - 5} if held else None
        epic_item = board.epic_item(rec, session_id=session_id, last_report=report or {},
                                    hold=hold)
        m, data = self.build(rows, {EPIC: epic_item, CAPPED_A: child})
        return m, data, self.find(data, EPIC), self.find(data, CAPPED_A)

    def test_the_orchestrators_cap_runs_and_the_epic_is_not_in_needs(self):
        _, data, e, member = self.card(int(NOW) - 60)
        self.assertEqual((member["section"], member["note"]),
                         ("running", dashboard.OWNED_CAP_NOTE))
        self.assertNotEqual(e["section"], "needs")
        self.assertIsNone(e["epic"]["headline"])
        self.assertNotIn(EPIC, [x["key"] for x in data["needs"]])

    def test_r_is_offered_on_the_card_while_the_orchestrator_decides(self):
        m, _, e, _ = self.card(int(NOW) - 60)
        self.assertIn("grant", [a["id"] for a in dashboard.row_actions(m, e)])

    def test_the_grace_over_turns_the_card_to_the_user(self):
        m, _, e, member = self.card(int(NOW) - epic.EPIC_CAP_GRACE_SECS - 5)
        self.assertEqual(member["section"], "needs")
        self.assertEqual(e["section"], "needs")
        self.assertIsNotNone(e["epic"]["headline"])
        self.assertIn("grant", [a["id"] for a in dashboard.row_actions(m, e)])

    def test_a_held_or_unable_orchestrator_turns_it_to_the_user_at_once(self):
        cases = {"held": {"held": True}, "news_held": {"news_held": True},
                 "no session": {"session_id": None}}
        for name, kw in cases.items():
            with self.subTest(name):
                _, _, _, member = self.card(int(NOW) - 60, **kw)
                self.assertEqual(member["section"], "needs")

    def test_a_report_after_the_news_turns_it_to_the_user(self):
        report = {"state": "held", "at": int(NOW) - 5}
        _, _, _, member = self.card(int(NOW) - 60, report=report, news_sent_at=int(NOW) - 10)
        self.assertEqual(member["section"], "needs")

    def test_a_report_before_the_news_does_not_hand_it_over(self):
        report = {"state": "held", "at": int(NOW) - 30}
        _, _, _, member = self.card(int(NOW) - 60, report=report, news_sent_at=int(NOW) - 10)
        self.assertEqual(member["section"], "running")


if __name__ == "__main__":
    unittest.main()
