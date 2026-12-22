"""An agent gone quiet says what it last said (its transcript's last text), and a
trailing question from an idle agent goes to Needs you at once."""
import copy
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from tests import fake
import engine
import scan

try:
    import dashboard
except ImportError:  # the rich package is the dashboard's own dependency
    dashboard = None

ME = "octo-user"
KEY = "octo/app#5"
HEAD = "2222222bbbb"
SESSION = "c-said"
LAST_SEEN = 1_000_000
QUIET = LAST_SEEN + 400          # 6 minutes after the last heartbeat
LATER = LAST_SEEN + 50 * 60      # past AGENT_STALL_MIN


def stamp(at):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def said(at, body, **extra):
    """An assistant entry with one text block."""
    entry = {"type": "assistant", "timestamp": stamp(at),
             "message": {"content": [{"type": "text", "text": body}]}}
    entry.update(extra)
    return entry


def user(at, body="ok"):
    return {"type": "user", "timestamp": stamp(at),
            "message": {"content": body}}


def tool_use(at):
    return {"type": "assistant", "timestamp": stamp(at),
            "message": {"content": [{"type": "tool_use", "id": "t1",
                                     "name": "Bash", "input": {}}]}}


def tool_result(at):
    return {"type": "user", "timestamp": stamp(at),
            "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                     "content": "done"}]}}


def transcript(projects, entries, session=SESSION):
    folder = os.path.join(projects, "proj")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, f"{session}.jsonl"), "w") as fh:
        for entry in entries:
            fh.write(json.dumps(entry) + "\n")


def agent_item(**extra):
    item = {"mode": "fix", "pr": 5, "branch": "feat/x", "session": "w1",
            "driver": "agent", "review_rounds": 1, "last_seen": LAST_SEEN,
            "claude_session": SESSION}
    item.update(extra)
    return item


def no_pr_item(**extra):
    item = {"mode": "fix", "branch": "feat/x", "session": "w1",
            "driver": "agent", "last_seen": LAST_SEEN,
            "claude_session": SESSION}
    item.update(extra)
    return item


def detail():
    return {"url": "https://github.com/octo/app/pull/5", "title": "Fix it",
            "state": "OPEN", "isDraft": False, "headRefOid": HEAD,
            "headRefName": "feat/x", "statusCheckRollup": [],
            "reviews": [], "comments": [], "reviewRequests": [],
            "reviewDecision": None}


def scan_at(item, entries, when, state_of_agent="idle", projects=None):
    """(rows for KEY, the item after) of one item scanned at `when`, with its
    agent's herdr state and its transcript."""
    live = {"w1": {"state": state_of_agent, "age_secs": 5}} if state_of_agent \
        else {}
    state = copy.deepcopy(scan.EMPTY)
    state["me"] = ME
    state["items"] = {KEY: item}
    with tempfile.TemporaryDirectory() as tmp:
        projects = projects or tmp
        if entries is not None:
            transcript(projects, entries)
        with mock.patch.object(scan, "PROJECTS_DIR", projects), \
                fake.fake_world(pr_detail=lambda slug, number: detail(),
                                all_live=live), \
                mock.patch("scan.time.time", return_value=when):
            rows, _, _, _ = scan.scan(state)
    return ([(kind, text) for kind, k, text in rows if k == KEY],
            state["items"][KEY])


class LastSaidTest(unittest.TestCase):
    def read(self, entries, session=SESSION):
        with tempfile.TemporaryDirectory() as projects, \
                mock.patch.object(scan, "PROJECTS_DIR", projects):
            transcript(projects, entries, session=SESSION)
            return scan.last_said(session)

    def test_a_final_text_ending_in_a_question_asks(self):
        got = self.read([user(QUIET - 600), said(QUIET - 300, "Done.\nWhich way?")])
        self.assertEqual(got, {"text": "Which way?", "at": QUIET - 300,
                               "asks": True})

    def test_a_bold_question_asks(self):
        got = self.read([said(QUIET - 300, "**Which way?**")])
        self.assertTrue(got["asks"])
        self.assertEqual(got["text"], "**Which way?**")

    def test_a_text_before_a_tool_call_says_but_does_not_ask(self):
        got = self.read([said(QUIET - 300, "Which way?"),
                         tool_use(QUIET - 200), tool_result(QUIET - 100)])
        self.assertEqual((got["text"], got["asks"]), ("Which way?", False))

    def test_a_typed_message_after_the_text_is_not_a_question(self):
        got = self.read([said(QUIET - 300, "Which way?"), user(QUIET - 100, "B")])
        self.assertEqual((got["text"], got["asks"]), ("Which way?", False))

    def test_sidechain_entries_are_ignored(self):
        got = self.read([said(QUIET - 300, "Plan?"),
                         said(QUIET - 100, "Sub-agent text", isSidechain=True)])
        self.assertEqual((got["text"], got["asks"]), ("Plan?", True))

    def test_a_thinking_only_entry_is_skipped(self):
        thinking = {"type": "assistant", "timestamp": stamp(QUIET - 100),
                    "message": {"content": [{"type": "thinking",
                                             "thinking": "hm"}]}}
        got = self.read([said(QUIET - 300, "Shall I?"), thinking])
        self.assertEqual((got["text"], got["asks"]), ("Shall I?", True))

    def test_no_text_gives_none(self):
        self.assertIsNone(self.read([user(QUIET - 300), tool_use(QUIET - 100)]))

    def test_a_missing_file_or_no_session_gives_none(self):
        self.assertIsNone(self.read([said(QUIET, "Hi?")], session="other"))
        self.assertIsNone(scan.last_said(None))

    def test_a_text_before_the_read_window_gives_none(self):
        filler = [user(QUIET, "x" * 1000) for _ in range(300)]
        self.assertIsNone(self.read([said(QUIET - 300, "Old?")] + filler))

    def test_the_pr_footer_is_not_its_last_words(self):
        for footer in ("PR: 2293", "`PR: #2293`", "**PR:** 2293"):
            with self.subTest(footer=footer):
                got = self.read([said(QUIET, f"Shall I merge it now?\n\n{footer}")])
                self.assertEqual((got["text"], got["asks"]), ("Shall I merge it now?", True))
        self.assertEqual(self.read([said(QUIET, "PR: 2293")])["text"], "PR: 2293")

    def test_a_long_question_keeps_its_end(self):
        got = self.read([said(QUIET, "word " * 60 + "so which one do you want?")])
        self.assertTrue(got["text"].startswith("…"))
        self.assertTrue(got["text"].endswith("so which one do you want?"))
        self.assertEqual(len(got["text"]), scan.SAID_MAX)

    def test_a_long_text_is_cut_to_the_row_limit(self):
        got = self.read([said(QUIET - 300, "word " * 100)])
        self.assertLessEqual(len(got["text"]), scan.SAID_MAX)
        self.assertTrue(got["text"].startswith("word word"))


class QuietNoteTest(unittest.TestCase):
    def test_the_quiet_note_says_the_last_words(self):
        it = {"said": {"text": "Going on.", "at": 1, "asks": False}}
        self.assertEqual(scan.quiet_note(it), "last said: Going on.")

    def test_a_question_note_says_it_asked(self):
        it = {"said": {"text": "Which?", "at": 1, "asks": True}}
        self.assertEqual(scan.quiet_note(it), "asked you: Which?")

    def test_no_words_says_not_reporting(self):
        self.assertEqual(scan.quiet_note({}), "agent not reporting")
        self.assertEqual(scan.quiet_note(None), "agent not reporting")


class NoteSaidTest(unittest.TestCase):
    def note(self, item, state, entries):
        with tempfile.TemporaryDirectory() as projects, \
                mock.patch.object(scan, "PROJECTS_DIR", projects):
            transcript(projects, entries)
            live = {"w1": {"state": state}} if state else {}
            return scan.note_said(item, live)

    def test_an_epic_is_never_asked(self):
        item = no_pr_item(epic={"children": []})
        self.assertFalse(self.note(item, "idle", [said(QUIET, "Which?")]))
        self.assertFalse(item["said"]["asks"])

    def test_a_question_older_than_the_last_prompt_does_not_ask(self):
        item = no_pr_item(sent_at=LAST_SEEN)
        self.assertFalse(self.note(item, "idle", [said(LAST_SEEN - 100, "Which?")]))

    def test_a_running_agent_keeps_no_words(self):
        item = no_pr_item(said={"text": "old", "at": 1, "asks": False})
        self.assertFalse(self.note(item, "running", [said(QUIET, "Which?")]))
        self.assertNotIn("said", item)


class SaidRowsTest(unittest.TestCase):
    def test_a_quiet_agent_with_a_transcript_says_its_last_words(self):
        rows, _ = scan_at(agent_item(), [said(QUIET - 300, "Still on CI.")],
                          LATER, state_of_agent="waiting")
        self.assertEqual([kind for kind, _ in rows], ["STALLED"])
        self.assertTrue(rows[0][1].endswith("-> last said: Still on CI."),
                        rows[0][1])

    def test_a_quiet_agent_without_a_transcript_is_not_reporting(self):
        rows, _ = scan_at(agent_item(), None, LATER, state_of_agent="waiting")
        self.assertTrue(rows[0][1].endswith("-> agent not reporting"), rows[0][1])

    def test_an_idle_question_shows_at_once_as_asked(self):
        rows, item = scan_at(agent_item(), [said(QUIET - 100, "Which way?")], QUIET)
        self.assertEqual([kind for kind, _ in rows], ["STALLED"])
        self.assertIn("asked=1", rows[0][1])
        self.assertTrue(rows[0][1].endswith("-> asked you: Which way?"), rows[0][1])
        self.assertTrue(item["said"]["asks"])

    def test_a_heartbeat_after_the_question_keeps_it_asked(self):
        item = agent_item(last_seen=QUIET - 30, sent_at=LAST_SEEN)
        rows, _ = scan_at(item, [said(QUIET - 100, "Which way?")], QUIET)
        self.assertIn("asked=1", rows[0][1])

    def test_a_prompt_sent_after_the_question_clears_it(self):
        item = agent_item(sent_at=QUIET - 50)
        rows, _ = scan_at(item, [said(QUIET - 100, "Which way?")], QUIET)
        self.assertEqual([kind for kind, _ in rows], ["WORKING"])

    def test_a_running_agent_with_a_question_stays_working(self):
        rows, item = scan_at(agent_item(), [said(QUIET - 100, "Which way?")], QUIET,
                             state_of_agent="running")
        self.assertEqual([kind for kind, _ in rows], ["WORKING"])
        self.assertNotIn("said", item)

    def test_a_question_older_than_the_last_prompt_stays_working(self):
        rows, _ = scan_at(agent_item(sent_at=LAST_SEEN),
                          [said(LAST_SEEN - 100, "Which way?")], QUIET)
        self.assertEqual([kind for kind, _ in rows], ["WORKING"])

    def test_an_agent_with_no_live_entry_stays_working(self):
        rows, _ = scan_at(agent_item(), [said(QUIET - 100, "Which way?")], QUIET,
                          state_of_agent=None)
        self.assertEqual([kind for kind, _ in rows], ["WORKING"])

    def test_a_no_pr_question_is_stalled_and_asked(self):
        rows, _ = scan_at(no_pr_item(), [said(QUIET - 100, "Which way?")], QUIET)
        self.assertEqual([kind for kind, _ in rows], ["STALLED"])
        self.assertIn("asked=1", rows[0][1])
        self.assertTrue(rows[0][1].endswith("-> asked you: Which way?"), rows[0][1])

    def test_a_note_with_arrows_and_quotes_parses_back(self):
        text = 'Use "a -> b" = c?'
        rows, _ = scan_at(no_pr_item(), [said(QUIET - 100, text)], QUIET)
        parsed = scan.parse_extra(rows[0][1])
        self.assertEqual(parsed["note"], "asked you: Use a -> b = c?")
        self.assertEqual(parsed["fields"]["asked"], "1")


class SaidSlotsTest(unittest.TestCase):
    def test_an_asked_item_frees_its_slot_unless_its_agent_runs(self):
        now = QUIET
        state = {"items": {KEY: agent_item(added=now - 3600, last_seen=now - 60)}}
        rows = [{"kind": "STALLED", "key": KEY}]
        idle = {"w1": {"state": "idle"}}
        running = {"w1": {"state": "running"}}
        self.assertNotIn(KEY, engine.busy_items(state, rows, idle, now=now))
        self.assertIn(KEY, engine.busy_items(state, rows, running, now=now))


@unittest.skipIf(dashboard is None, "dashboard needs rich")
class SaidBoardTest(unittest.TestCase):
    def view(self):
        return dashboard.Model.__new__(dashboard.Model)

    def test_an_asked_card_sits_in_needs_you_with_its_own_cause(self):
        it = {"session": "w1", "mode": "fix", "last_seen": LAST_SEEN,
              "said": {"text": "Which way?", "at": QUIET - 100, "asks": True}}
        ctx = {"live": {"w1": {"state": "idle"}}, "sends": [], "stalled": False}
        row = {"kind": "STALLED", "key": KEY, "fields": {"asked": "1"}}
        section, extras = dashboard.column_of(row, it, {"state": "idle"}, ctx)
        self.assertEqual(section, "needs")
        self.assertEqual(extras["why"], "asked")
        self.assertEqual(extras["cause"], f"asked:{QUIET - 100}")

    def test_an_asked_card_notifies_with_its_headline(self):
        card = {"why": "asked", "note": "asked you: Which?", "engine": None,
                "agent": "idle"}
        self.assertEqual(dashboard.notify_text(card), "agent asked you something")

    def test_a_running_row_past_the_stall_time_says_its_last_words(self):
        it = agent_item(said={"text": "Still on CI.", "at": 1, "asks": False})
        row = {"kind": "WORKING", "key": KEY, "note": "waiting for CI"}
        live = {"w1": {"state": "idle"}}
        e = self.view().entry(row, KEY, it, live, {}, LATER, ME)
        self.assertEqual(e["note"], "last said: Still on CI.")
