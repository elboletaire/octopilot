"""R on an epic card (dashboard.py, grant on an epic): offered when one of its sessions is
at the round limit, and it resets only those sessions, one failure not stopping the rest."""
import unittest
from unittest import mock

from tests import test_epic_board as board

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


if __name__ == "__main__":
    unittest.main()
