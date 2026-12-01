"""Agent reports keep their full text on the item (up to REPORT_MSG_MAX, then
cut with a marker); the event log keeps REPORT_EVENT_MSG_MAX characters and the
full length in msg_chars. An orphan report (its item detached) logs the same."""
import contextlib
import copy
import io
import json
import unittest

from tests import fake
import scan

KEY = "octo/app#5"
HEAD = "2222222bbbb"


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


if __name__ == "__main__":
    unittest.main()
