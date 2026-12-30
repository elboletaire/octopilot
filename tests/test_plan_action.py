"""p on an epic card (dashboard.py, plan_request): it opens the epic's own chat, starting
it when missing, and never types into it. It is refused on any other card, and a drafted
review keeps its reader."""
import os
import unittest
from unittest import mock

from tests import test_epic_board as board

try:
    import dashboard
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

APP, SAAS, NOW = board.APP, board.SAAS, board.NOW
LABEL = "vocdoni-app!1861"
CHAT = "chat-vocdoni-app-1861"


def ensured(**fields):
    """A scan.epic_chat_ensure answer: running by default, under the hc backend."""
    reply = {"ok": True, "error": None, "target": "hc:chat-term", "started": False,
             "resumed": False, "backend": "hc"}
    reply.update(fields)
    return reply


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

    def running(self):
        """An epic whose orchestrator runs: no plan waits, but the card is an epic's."""
        rec = board.epic_record()
        ep = board.epic_item(rec)
        m, data = self.build([board.row("WORKING", f"{APP}!1861", title="Memberbase 2.0")],
                             {f"{APP}!1861": ep})
        return m, self.find(data, f"{APP}!1861")

    def test_an_epic_card_offers_p_epic_chat_whether_or_not_a_plan_waits(self):
        for m, e in (self.waiting(), self.running()):
            plan = next(a for a in dashboard.row_actions(m, e) if a["id"] == "plan")
            self.assertEqual(plan, {"id": "plan", "key": "p", "label": "epic chat",
                                    "confirm": None})

    def test_the_plan_is_refused_off_an_epic_card_only(self):
        m, e = self.running()
        self.assertIsNone(dashboard.row_refusal(m, "plan", e))
        m, e = self.waiting()
        e.pop("epic")
        self.assertEqual(dashboard.row_refusal(m, "plan", e), "not an epic card")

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

    def test_a_running_chat_is_shown_and_nothing_is_typed(self):
        m, e = self.waiting()
        with mock.patch.object(dashboard.scan, "epic_chat_ensure",
                               return_value=ensured()) as ensure, \
                mock.patch.object(dashboard, "peek_hc", return_value=True) as peek, \
                mock.patch.object(dashboard.scan.HC, "send") as send:
            res = dashboard.plan_request(e)
        ensure.assert_called_once_with(f"{APP}!1861")
        peek.assert_called_once_with("chat-term")
        send.assert_not_called()
        self.assertEqual(res, dashboard.Result(True, f"chat of {LABEL} opened"))

    def test_a_resumed_chat_says_opened_too(self):
        m, e = self.waiting()
        with mock.patch.object(dashboard.scan, "epic_chat_ensure",
                               return_value=ensured(resumed=True)), \
                mock.patch.object(dashboard, "peek_hc", return_value=True):
            res = dashboard.plan_request(e)
        self.assertEqual(res, dashboard.Result(True, f"chat of {LABEL} opened"))

    def test_a_fresh_start_says_it_shows_the_plan(self):
        m, e = self.waiting()
        with mock.patch.object(dashboard.scan, "epic_chat_ensure",
                               return_value=ensured(started=True)), \
                mock.patch.object(dashboard, "peek_hc", return_value=True):
            res = dashboard.plan_request(e)
        self.assertEqual(res, dashboard.Result(
            True, f"opening the chat of {LABEL}: it shows the plan in a moment"))

    def test_a_fresh_start_without_a_plan_says_where_it_stands(self):
        m, e = self.running()
        with mock.patch.object(dashboard.scan, "epic_chat_ensure",
                               return_value=ensured(started=True)), \
                mock.patch.object(dashboard, "peek_hc", return_value=True):
            res = dashboard.plan_request(e)
        self.assertEqual(res, dashboard.Result(
            True, f"opening the chat of {LABEL}: it shows where it stands in a moment"))

    def test_open_0_starts_without_a_peek_and_says_so(self):
        m, _ = self.waiting()
        for reply, text in ((ensured(started=True), f"chat of {LABEL} started"),
                            (ensured(), f"chat of {LABEL} is running")):
            with mock.patch.object(dashboard.scan, "epic_chat_ensure", return_value=reply), \
                    mock.patch.object(dashboard.scan, "herdr") as herdr, \
                    mock.patch.object(dashboard, "peek_hc") as peek, \
                    mock.patch.object(dashboard.scan.HC, "send") as send, \
                    mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
                res = dashboard.run_action(m, "plan", f"{APP}!1861", {"open": "0"})
            peek.assert_not_called()
            herdr.assert_not_called()
            send.assert_not_called()
            self.assertEqual(res, dashboard.Result(True, text))

    def test_a_failed_chat_is_reported(self):
        m, e = self.waiting()
        with mock.patch.object(dashboard.scan, "epic_chat_ensure",
                               return_value=ensured(ok=False, error="no space for this row",
                                                    target=None)), \
                mock.patch.object(dashboard, "peek_hc") as peek:
            res = dashboard.plan_request(e)
        peek.assert_not_called()
        self.assertEqual(res, dashboard.Result(
            False, f"could not open the chat of {LABEL}: no space for this row"))

    def test_a_chat_that_could_not_be_shown_is_not_called_opened(self):
        m, e = self.waiting()
        failed = dashboard.Result(
            False, f"chat of {LABEL} is running, but it could not be shown")
        with mock.patch.object(dashboard.scan, "epic_chat_ensure",
                               return_value=ensured(started=True)), \
                mock.patch.object(dashboard, "peek_hc", return_value=False):
            self.assertEqual(dashboard.plan_request(e), failed)
        with mock.patch.object(dashboard.scan, "epic_chat_ensure",
                               return_value=ensured(target=CHAT, backend="herdr")), \
                mock.patch.object(dashboard.scan, "herdr", return_value=(1, {}, "no")):
            self.assertEqual(dashboard.plan_request(e), failed)

    def test_herdr_focuses_the_chat_tab_and_types_nothing(self):
        m, e = self.waiting()
        with mock.patch.object(dashboard.scan, "OCTOPILOT_BACKEND", "herdr"), \
                mock.patch.object(dashboard.scan, "epic_chat_ensure",
                                  return_value=ensured(target=CHAT, backend="herdr")), \
                mock.patch.object(dashboard.scan, "herdr", return_value=(0, {}, "")) as herdr, \
                mock.patch.object(dashboard.scan.HC, "send") as send:
            res = dashboard.plan_request(e)
        send.assert_not_called()
        self.assertEqual([c.args[0] for c in herdr.call_args_list],
                         [["agent", "focus", CHAT]])
        self.assertEqual(res, dashboard.Result(True, f"chat of {LABEL} opened"))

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

    def test_p_on_a_running_epic_card_opens_its_chat_too(self):
        m, e = self.running()
        view = self.view(m, f"{APP}!1861")
        with mock.patch.object(view, "row_action") as row_action, \
                mock.patch.object(view, "open_reader") as reader, \
                mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}):
            view.handle("p", None, None)
        self.assertEqual(row_action.call_args.args[0], "plan")
        reader.assert_not_called()

    def view(self, m, sel_key):
        view = dashboard.Dashboard.__new__(dashboard.Dashboard)
        view.m = m
        view.flash = ("", 0)
        view.confirm = None
        view.reading = None
        view.alert = None
        view.sel_key = sel_key
        return view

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
