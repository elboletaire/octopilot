"""p on an epic card whose plan waits (dashboard.py, plan_request): the request for the
plan is typed into the prompter under hc and only focused under the herdr backend. It
never approves, and it is refused on any other card."""
import os
import unittest
from unittest import mock

from tests import test_epic_board as board

try:
    import dashboard
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

APP, SAAS, NOW = board.APP, board.SAAS, board.NOW
ASK = "Show me the plan of epic vocdoni/vocdoni-app!1861 that waits for my approval."
ADDRESS = "hc-prompter-term"


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class PlanActionTest(unittest.TestCase):
    # The board fixtures of test_epic_board.py, built the same way.
    model = board.EpicBoardTest.model
    build = board.EpicBoardTest.build
    find = board.EpicBoardTest.find

    def waiting(self, approved=False):
        """An epic whose plan waits: two sessions proposed, the orchestrator idle."""
        rec = board.epic_record(approved=approved)
        for i in range(2):
            board.child_record(rec, f"session-{i}", SAAS, "proposed")
        ep = board.epic_item(rec, last_report=board.report("blocked", msg="plan ready"))
        rows = [board.row("BLOCKED", f"{APP}!1861", title="Memberbase 2.0")]
        m, data = self.build(rows, {f"{APP}!1861": ep})
        return m, self.find(data, f"{APP}!1861")

    def test_a_waiting_plan_offers_p_read_the_plan(self):
        m, e = self.waiting()
        plan = next(a for a in dashboard.row_actions(m, e) if a["id"] == "plan")
        self.assertEqual(plan, {"id": "plan", "key": "p", "label": "read the plan",
                                "confirm": None})

    def test_the_plan_is_refused_without_a_waiting_plan(self):
        m, e = self.waiting()
        e["agent"] = "running"
        self.assertEqual(dashboard.row_refusal(m, "plan", e),
                         "no plan waits for your approval on this card")
        m, e = self.waiting()
        e["epic"]["counts"]["proposed"] = 0
        self.assertEqual(dashboard.row_refusal(m, "plan", e),
                         "no plan waits for your approval on this card")
        m, e = self.waiting()
        e.pop("epic")
        self.assertEqual(dashboard.row_refusal(m, "plan", e),
                         "no plan waits for your approval on this card")

    def test_the_orchestrator_is_labelled_on_an_epic_card_only(self):
        m, e = self.waiting()
        # A peek needs a live agent, which this card has not: only its label is checked.
        def only_peek(model, aid, row):
            return None if aid == "peek" else "refused"

        with mock.patch.object(dashboard, "row_refusal", side_effect=only_peek):
            on_epic = dashboard.row_actions(m, e)
            e.pop("epic")
            on_session = dashboard.row_actions(m, e)
        self.assertEqual([a["label"] for a in on_epic], ["orchestrator"])
        self.assertEqual([a["label"] for a in on_session], ["agent"])

    def test_hc_types_the_request_after_a_peek_and_says_so(self):
        m, e = self.waiting()
        with mock.patch.object(dashboard.scan, "OCTOPILOT_BACKEND", "hc"), \
                mock.patch.object(dashboard.scan, "agent_address", return_value=ADDRESS) as addr, \
                mock.patch.object(dashboard, "peek_hc", return_value=True) as peek, \
                mock.patch.object(dashboard.scan.HC, "send", return_value=(True, "")) as send:
            res = dashboard.plan_request(e)
        addr.assert_called_once_with(dashboard.scan.PROMPTER_AGENT)
        peek.assert_called_once_with(ADDRESS)
        send.assert_called_once_with(ADDRESS, ASK)
        self.assertEqual(res, dashboard.Result(
            True, "asked the prompter for the plan of vocdoni-app!1861: "
                  "read it and answer there"))

    def test_run_action_plan_with_open_0_types_without_a_peek(self):
        m, _ = self.waiting()
        with mock.patch.object(dashboard.scan, "OCTOPILOT_BACKEND", "hc"), \
                mock.patch.object(dashboard.scan, "agent_address", return_value=ADDRESS), \
                mock.patch.object(dashboard, "peek_hc") as peek, \
                mock.patch.object(dashboard.scan.HC, "send", return_value=(True, "")) as send, \
                mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            res = dashboard.run_action(m, "plan", f"{APP}!1861", {"open": "0"})
        peek.assert_not_called()
        send.assert_called_once_with(ADDRESS, ASK)
        self.assertTrue(res.ok)

    def test_a_blocked_prompter_is_left_alone_and_says_so(self):
        m, e = self.waiting()
        with mock.patch.object(dashboard.scan, "OCTOPILOT_BACKEND", "hc"), \
                mock.patch.object(dashboard.scan, "agent_address", return_value=ADDRESS), \
                mock.patch.object(dashboard, "peek_hc", return_value=True), \
                mock.patch.object(dashboard.scan.HC, "send",
                                  return_value=(False, "agent_blocked")):
            res = dashboard.plan_request(e)
        self.assertEqual(res, dashboard.Result(
            False, "the prompter is waiting on a question of its own: "
                   "answer it, then press p again"))

    def test_no_prompter_running_sends_nothing(self):
        m, e = self.waiting()
        with mock.patch.object(dashboard.scan, "OCTOPILOT_BACKEND", "hc"), \
                mock.patch.object(dashboard.scan, "agent_address", return_value=None), \
                mock.patch.object(dashboard.scan.HC, "send") as send:
            res = dashboard.plan_request(e)
        send.assert_not_called()
        self.assertEqual(res, dashboard.Result(False, "no prompter running"))

    def test_other_send_errors_are_reported(self):
        m, e = self.waiting()
        with mock.patch.object(dashboard.scan, "OCTOPILOT_BACKEND", "hc"), \
                mock.patch.object(dashboard.scan, "agent_address", return_value=ADDRESS), \
                mock.patch.object(dashboard, "peek_hc", return_value=True), \
                mock.patch.object(dashboard.scan.HC, "send",
                                  return_value=(False, "gone")):
            res = dashboard.plan_request(e)
        self.assertEqual(res, dashboard.Result(False, "could not ask the prompter: gone"))

    def test_herdr_focuses_the_prompter_and_types_nothing(self):
        m, e = self.waiting()
        with mock.patch.object(dashboard.scan, "OCTOPILOT_BACKEND", "herdr"), \
                mock.patch.object(dashboard.scan, "herdr", return_value=(0, "", "")) as herdr, \
                mock.patch.object(dashboard.scan.HC, "send") as send:
            res = dashboard.plan_request(e)
        send.assert_not_called()
        for call in herdr.call_args_list:
            self.assertNotIn("prompt", call.args[0])
        self.assertEqual(res, dashboard.Result(
            True, "prompter focused: say `plan 1861` there"))


    def test_herdr_with_open_0_neither_focuses_nor_sends(self):
        m, _ = self.waiting()
        with mock.patch.object(dashboard.scan, "OCTOPILOT_BACKEND", "herdr"), \
                mock.patch.object(dashboard.scan, "herdr", return_value=(0, "", "")) as herdr, \
                mock.patch.object(dashboard.scan.HC, "send") as send, \
                mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            res = dashboard.run_action(m, "plan", f"{APP}!1861", {"open": "0"})
        herdr.assert_not_called()
        send.assert_not_called()
        self.assertEqual(res, dashboard.Result(
            False, "nothing is typed under the herdr backend: say `plan 1861` in the prompter"))

    def view(self, m, sel_key):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.m = m
        view.flash = ("", 0)
        view.confirm = None
        view.reading = None
        view.alert = None
        view.sel_key = sel_key
        return view

    def test_p_on_a_waiting_plan_runs_the_plan_row_action(self):
        m, e = self.waiting()
        view = self.view(m, f"{APP}!1861")
        with mock.patch.object(view, "row_action") as row_action, \
                mock.patch.object(view, "open_reader") as reader, \
                mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            view.handle("p", None, None)
        row_action.assert_called_once()
        self.assertEqual(row_action.call_args.args[0], "plan")
        self.assertEqual(row_action.call_args.args[1]["key"], f"{APP}!1861")
        reader.assert_not_called()

    def test_p_on_a_drafted_review_still_opens_the_reader(self):
        key = f"{SAAS}#7"
        rows = [board.row("PUBLISH", key, title="Labels API")]
        items = {key: {"mode": "fix", "branch": "feat/x", "session": "tb-7",
                       "review_draft": {"verdict": "approve", "layers": [],
                                        "comments": 0, "at": NOW}}}
        m, _ = self.build(rows, items)
        view = self.view(m, key)
        with mock.patch.object(view, "row_action") as row_action, \
                mock.patch.object(view, "open_reader") as reader, \
                mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            view.handle("p", None, None)
        reader.assert_called_once()
        row_action.assert_not_called()


if __name__ == "__main__":
    unittest.main()
