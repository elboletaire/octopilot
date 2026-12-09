"""chat-clear: /clear, then /octopilot:prompter only once the new session is there.
Nothing reaches hc: the backend and the session reads are faked."""
import contextlib
import io
import unittest
from unittest import mock

from tests import SCRATCH  # noqa: F401  (imports the scratch state before scan)
import scan


class ChatClearTest(unittest.TestCase):
    def run_clear(self, sessions):
        calls = []
        sids = iter(sessions)
        with mock.patch.object(scan, "agent_address", return_value="t1"), \
                mock.patch.object(scan, "terminal_info", return_value={}), \
                mock.patch.object(scan, "live_session_id", side_effect=lambda _i: next(sids)), \
                mock.patch.object(scan.HC, "send",
                                  side_effect=lambda a, t: calls.append(("send", t)) or (True, "")), \
                mock.patch.object(scan.HC, "wait_idle",
                                  side_effect=lambda a: calls.append(("idle",)) or (0, "")), \
                mock.patch.object(scan.time, "sleep",
                                  side_effect=lambda s: calls.append(("sleep", s))), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(scan.chat_clear(["chat-clear"]), 0)
        return calls

    def test_the_skill_waits_for_the_new_session(self):
        calls = self.run_clear(["old", "old", "old", "new"])
        self.assertEqual(calls[0], ("send", "/clear"))
        self.assertEqual(calls[-1], ("send", "/octopilot:prompter"))
        # Polled until the session changed, then settled and waited for idle.
        self.assertEqual([c for c in calls if c[0] == "sleep"],
                         [("sleep", 0.5), ("sleep", 0.5), ("sleep", 1)])
        self.assertLess(calls.index(("idle",)), calls.index(("send", "/octopilot:prompter")))

    def test_an_unknown_session_does_not_hold_the_skill_back(self):
        calls = self.run_clear([None, None])
        self.assertEqual(calls[-1], ("send", "/octopilot:prompter"))
        self.assertEqual([c for c in calls if c[0] == "sleep"], [("sleep", 1)])


    def test_a_typed_clear_runs_the_same_sequence(self):
        with mock.patch.object(scan, "chat_clear", return_value=0) as clear, \
                mock.patch.object(scan.HC, "send") as send:
            self.assertEqual(scan.chat_send(["chat-send", "/clear"]), 0)
        clear.assert_called_once()
        send.assert_not_called()

if __name__ == "__main__":
    unittest.main()
