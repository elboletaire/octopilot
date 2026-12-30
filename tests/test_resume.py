"""The resume after a restart: the transcript of a session restore-sessions reopened
shows the work it lost (scan.cut_off), and the engine queues one `resume` prompt for
it (engine._resume_step), delivered as any queued prompt is. Transcripts are synthetic;
GitHub, herdr and git are faked (tests/stand.py)."""
import calendar
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

import engine
import epic
import scan
from engine import deliver_pending
from tests.stand import REPO, RequestCase

KEY = f"{REPO}#31"
EPIC = f"{REPO}!5"
SESSION = "c-resume"


def iso(at):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at))


def turn_end(at):
    return {"type": "system", "subtype": "turn_duration", "timestamp": iso(at)}


def tool_use(at):
    return {"type": "assistant", "timestamp": iso(at),
            "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash",
                                     "input": {}}]}}


def tool_result(at):
    return {"type": "user", "timestamp": iso(at),
            "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                     "content": "ok"}]}}


def lost_work(at):
    text = ("<task-notification>\n<task-id>b1</task-id>\n<status>stopped</status>\n"
            "<summary>Background shell command didn't finish before the previous "
            "session ended</summary>\n</task-notification>")
    return {"type": "user", "timestamp": iso(at), "message": {"content": text}}


def interrupt(at):
    return {"type": "user", "timestamp": iso(at),
            "message": {"content": [{"type": "text",
                                     "text": "[Request interrupted by user]"}]}}


def local_command(at):
    return {"type": "user", "timestamp": iso(at),
            "message": {"content": "<command-name>/model</command-name>"}}


SINCE = calendar.timegm((2026, 1, 1, 10, 5, 0))
BEFORE, AFTER = SINCE - 300, SINCE + 60


class CutOffTest(unittest.TestCase):
    """scan.cut_off on synthetic transcripts."""

    def setUp(self):
        self.projects = tempfile.mkdtemp(prefix="cut-off-")
        self.addCleanup(shutil.rmtree, self.projects, True)
        patch = mock.patch.object(scan, "PROJECTS_DIR", self.projects)
        patch.start()
        self.addCleanup(patch.stop)

    def transcript(self, entries, session=SESSION):
        folder = os.path.join(self.projects, "proj")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, f"{session}.jsonl"), "w") as fh:
            for e in entries:
                fh.write(json.dumps(e) + "\n")

    def cut_off(self):
        return scan.cut_off(SESSION, SINCE)

    def test_lost_work_after_the_resume_is_background(self):
        self.transcript([tool_use(BEFORE), turn_end(BEFORE), lost_work(AFTER)])
        self.assertEqual(self.cut_off(), "background")

    def test_an_assistant_entry_after_the_resume_does_not_hide_the_lost_work(self):
        self.transcript([turn_end(BEFORE), tool_use(AFTER), lost_work(AFTER + 1)])
        self.assertEqual(self.cut_off(), "background")

    def test_a_turn_left_open_before_the_resume_is_a_turn(self):
        self.transcript([turn_end(BEFORE), tool_use(BEFORE + 1)])
        self.assertEqual(self.cut_off(), "turn")
        self.transcript([turn_end(BEFORE), tool_use(BEFORE + 1), tool_result(BEFORE + 2)])
        self.assertEqual(self.cut_off(), "turn")

    def test_a_turn_that_ended_before_the_resume_is_not_cut_off(self):
        self.transcript([tool_use(BEFORE), turn_end(BEFORE + 1)])
        self.assertIsNone(self.cut_off())

    def test_lost_work_followed_by_a_turn_end_is_not_cut_off(self):
        self.transcript([lost_work(AFTER), turn_end(AFTER + 10)])
        self.assertIsNone(self.cut_off())

    def test_an_interrupted_turn_is_not_cut_off(self):
        self.transcript([tool_use(BEFORE), interrupt(BEFORE + 1)])
        self.assertIsNone(self.cut_off())

    def test_a_local_command_after_a_turn_end_does_not_reopen_it(self):
        self.transcript([turn_end(BEFORE), local_command(BEFORE + 1)])
        self.assertIsNone(self.cut_off())

    def test_lost_work_before_the_resume_with_nothing_after_is_a_turn(self):
        self.transcript([tool_use(BEFORE), lost_work(BEFORE + 1)])
        self.assertEqual(self.cut_off(), "turn")

    def test_a_sidechain_entry_does_not_reopen_a_finished_turn(self):
        side = dict(tool_use(AFTER), isSidechain=True)
        self.transcript([turn_end(BEFORE), side])
        self.assertIsNone(self.cut_off())

    def test_a_compaction_summary_does_not_reopen_a_finished_turn(self):
        summary = {"type": "user", "timestamp": iso(BEFORE + 10), "isCompactSummary": True,
                   "message": {"content": "This session is being continued"}}
        self.transcript([turn_end(BEFORE), summary])
        self.assertIsNone(self.cut_off())

    def test_no_transcript_is_not_cut_off(self):
        self.assertIsNone(scan.cut_off(None, SINCE))
        self.assertIsNone(scan.cut_off("c-missing", SINCE))


class ResumeStepTest(RequestCase):
    """engine._resume_step on the items the restore stamped."""

    def setUp(self):
        super().setUp()
        self.now = int(time.time())
        self.projects = tempfile.mkdtemp(prefix="resume-")
        self.addCleanup(shutil.rmtree, self.projects, True)
        patch = mock.patch.object(scan, "PROJECTS_DIR", self.projects)
        patch.start()
        self.addCleanup(patch.stop)

    def transcript(self, entries):
        folder = os.path.join(self.projects, "proj")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, f"{SESSION}.jsonl"), "w") as fh:
            for e in entries:
                fh.write(json.dumps(e) + "\n")

    def item(self, restored_for=120, **extra):
        it = {"mode": "fix", "branch": "feat/b", "session": "w9",
              "claude_session": SESSION, "phase": "working", "pr": 31,
              "added": self.now - 3600,
              "restored_at": self.now - restored_for}
        it.update(extra)
        return it

    def run_step(self, rows=None, live=None, dry_run=False):
        ctx = engine.Ctx(
            dry_run=dry_run, sent_keys=set(), log=self.log,
            rows=[{"kind": "WORKING", "key": KEY, "fields": {}}] if rows is None else rows,
            live={"w9": {"state": "idle", "claude_session": SESSION}}
            if live is None else live)
        engine._resume_step(ctx)

    def resumes(self):
        return [p for p in scan.load().get("pending_sends", []) if p["reason"] == "resume"]

    def stamp(self):
        return scan.load()["items"][KEY].get("restored_at")

    def cut_at_work(self):
        self.transcript([turn_end(self.now - 600), tool_use(self.now - 500),
                         lost_work(self.now - 60)])

    def test_a_cut_off_session_gets_one_resume_prompt(self):
        self.save({KEY: self.item()})
        self.cut_at_work()
        self.run_step()
        resume = self.resumes()
        self.assertEqual([(p["key"], p["template"], p["reason"]) for p in resume],
                         [(KEY, "resume", "resume")])
        self.assertIsNone(self.stamp())
        self.assertIn(("cut-off", KEY, {"why": "background"}), self.logs)

    def test_a_second_check_queues_nothing_more(self):
        self.save({KEY: self.item()})
        self.cut_at_work()
        self.run_step()
        self.run_step()
        self.assertEqual(len(self.resumes()), 1)

    def test_a_fresh_stamp_waits_for_the_settle_time(self):
        self.save({KEY: self.item(restored_for=10)})
        self.cut_at_work()
        self.run_step()
        self.assertEqual(self.stamp(), self.now - 10)
        self.assertEqual(self.resumes(), [])

    def test_a_running_or_absent_agent_keeps_the_stamp(self):
        self.save({KEY: self.item()})
        self.cut_at_work()
        self.run_step(live={"w9": {"state": "running"}})
        self.run_step(live={})
        self.assertEqual(self.stamp(), self.now - 120)
        self.assertEqual(self.resumes(), [])

    def test_no_row_keeps_the_stamp(self):
        self.save({KEY: self.item()})
        self.cut_at_work()
        self.run_step(rows=[])
        self.assertEqual(self.stamp(), self.now - 120)

    def test_a_held_item_keeps_the_stamp_until_the_hold_lifts(self):
        self.save({KEY: self.item(hold={"by": "you", "since": 1})})
        self.cut_at_work()
        self.run_step()
        self.assertEqual(self.stamp(), self.now - 120)
        self.assertEqual(self.resumes(), [])

    def test_a_ready_row_drops_the_stamp_without_a_prompt(self):
        self.save({KEY: self.item()})
        self.cut_at_work()
        self.run_step(rows=[{"kind": "READY", "key": KEY, "fields": {}}])
        self.assertIsNone(self.stamp())
        self.assertEqual(self.resumes(), [])

    def test_a_draft_or_a_question_drops_the_stamp_without_a_prompt(self):
        self.save({KEY: self.item(review_draft={"at": self.now - 900})})
        self.cut_at_work()
        self.run_step(rows=[{"kind": "PUBLISH", "key": KEY, "fields": {}}])
        self.assertIsNone(self.stamp())
        self.save({KEY: self.item()})
        self.run_step(rows=[{"kind": "STALLED", "key": KEY, "fields": {"asked": "1"}}])
        self.assertIsNone(self.stamp())
        self.assertEqual(self.resumes(), [])

    def test_a_session_that_ended_its_turn_drops_the_stamp_without_a_prompt(self):
        self.save({KEY: self.item()})
        self.transcript([tool_use(self.now - 500), turn_end(self.now - 400)])
        self.run_step()
        self.assertIsNone(self.stamp())
        self.assertEqual(self.resumes(), [])

    def test_an_old_stamp_is_dropped_without_a_prompt(self):
        self.save({KEY: self.item(restored_for=engine.QUEUE_MAX_AGE_SECS + 10)})
        self.cut_at_work()
        self.run_step()
        self.assertIsNone(self.stamp())
        self.assertEqual(self.resumes(), [])

    def test_a_queued_resume_is_not_doubled(self):
        self.save({KEY: self.item()})
        self.cut_at_work()
        state = scan.load()
        engine.queue_send(state, KEY, "resume", {"KEY": KEY}, "resume")
        scan.save(state)
        self.run_step()
        self.assertEqual(len(self.resumes()), 1)

    def test_an_epic_child_news_the_orchestrator(self):
        rec = epic.new_record("Add login")
        rec["children"] = [{"id": "labels-api", "key": KEY, "state": "started"}]
        self.save({EPIC: {"mode": "fix", "session": "w5", "phase": "working",
                          "epic": rec},
                   KEY: self.item(parent=EPIC)})
        self.cut_at_work()
        self.run_step()
        news = scan.load()["items"][EPIC]["epic"]["news"]
        self.assertTrue(any("was cut off by a restart" in line for line in news), news)

    def test_a_dry_run_changes_nothing(self):
        self.save({KEY: self.item()})
        self.cut_at_work()
        self.run_step(dry_run=True)
        self.assertEqual(self.stamp(), self.now - 120)
        self.assertEqual(self.resumes(), [])

    def test_an_unreadable_transcript_drops_the_stamp_and_is_logged(self):
        self.save({KEY: self.item()})
        with mock.patch.object(scan, "cut_off", side_effect=OSError("boom")):
            self.run_step()
        self.assertIsNone(self.stamp())
        self.assertEqual(self.resumes(), [])
        self.assertEqual([k for k, _, _ in self.logs if k == "cut-off-failed"],
                         ["cut-off-failed"])

    def test_a_re_keyed_epic_child_is_found_by_its_old_key(self):
        rec = epic.new_record("Add login")
        old = f"{REPO}!30"
        rec["children"] = [{"id": "labels-api", "key": old, "state": "started"}]
        self.save({EPIC: {"mode": "fix", "session": "w5", "phase": "working", "epic": rec},
                   KEY: self.item(parent=EPIC, prev_keys=[old])})
        self.cut_at_work()
        self.run_step()
        self.assertEqual(len(scan.load()["items"][EPIC]["epic"]["news"]), 1)

    def test_an_error_in_the_step_does_not_stop_the_rows(self):
        self.save({})
        with mock.patch.object(engine, "_resume_step", side_effect=KeyError("odd")), \
                mock.patch.object(engine, "_epic_step") as after, \
                mock.patch.object(scan, "log_event") as log:
            engine.run_rows([], "on", time.monotonic())
        self.assertTrue(after.called)
        self.assertIn("cut-off-failed", [c.args[0] for c in log.call_args_list])


class ResumeDeliveryTest(RequestCase):
    """A queued resume goes out as any queued prompt: slots, pause, sent-since."""

    def queue(self, sent_at=None):
        items = {KEY: {"mode": "fix", "branch": "feat/b", "session": "w9",
                       "phase": "working", "pr": 31, "added": 1,
                       **({"sent_at": sent_at} if sent_at else {})}}
        self.save(items)
        state = scan.load()
        engine.queue_send(state, KEY, "resume", {"KEY": KEY}, "resume")
        scan.save(state)

    def test_at_the_cap_the_resume_waits_for_a_slot(self):
        self.queue()
        state = scan.load()
        state["items"].update(self.full_items())
        scan.save(state)
        out = deliver_pending(self.ctx())
        self.assertIn("waits for a slot", " ".join(out))
        self.assertEqual(self.texts(), [])

    def test_with_a_free_slot_the_resume_prompt_goes_out(self):
        self.queue()
        deliver_pending(self.ctx())
        self.assertEqual(self.texts()[-1], scan.render_prompt("resume", {}))

    def test_a_prompt_sent_after_the_queue_drops_the_resume(self):
        self.queue(sent_at=int(time.time()) + 5)
        out = deliver_pending(self.ctx())
        self.assertEqual(out, [f"{KEY}: dropped, the session got another prompt since"])
        self.assertEqual(self.texts(), [])

    def test_a_read_only_item_gets_the_resume_text(self):
        state = {"items": {KEY: {"read_only": True, "session": "w9", "mode": "fix"}},
                 "pending_sends": []}
        self.assertIn("Octopilot was restarted",
                      scan.render_for(state, "resume", {"KEY": KEY}))
