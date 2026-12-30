"""The request handlers other than go: each request run against a scratch state,
with GitHub, herdr and git faked (tests/stand.py)."""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import naming
import scan
from engine import _handle, deliver_pending, parse_request, queue_send
from tests import SCRATCH
from tests.stand import HEAD, REPO, RequestCase

PR = f"{REPO}#31"
OLD = "old1234"


class NoDetachAckTest(RequestCase):
    def events(self):
        with open(scan.EVENTS_FILE) as fh:
            return fh.read()

    def test_no_declines_the_item_for_good(self):
        self.assertEqual(self.handle(f"no {PR}"), f"{PR}: declined")
        self.assertEqual(scan.load()["declined"], [PR])
        self.assertIn('"kind": "decline"', self.events())

    def test_detach_closes_the_session_and_untracks_the_item(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}})
        out = self.handle(f"detach {PR}")
        self.assertIn("workspace closed", out)
        self.assertNotIn(PR, scan.load()["items"])

    def test_undecline_puts_a_declined_item_back_into_the_proposals(self):
        self.save({}, declined=[PR])
        self.assertEqual(self.handle(f"undecline {PR}"), f"{PR}: undeclined")
        self.assertEqual(scan.load()["declined"], [])
        self.assertIn('"kind": "undecline"', self.events())

    def test_undecline_of_an_item_not_declined_is_refused(self):
        self.assertEqual(self.handle(f"undecline {PR}"),
                         f"undecline {PR} refused: not declined")
        self.assertEqual([k for k, _, _ in self.logs], ["request-refused"])

    def test_detach_of_an_untracked_key_is_refused(self):
        self.assertIn("unknown item", self.handle(f"detach {PR}"))
        self.assertEqual([k for k, _, _ in self.logs], ["request-refused"])

    def test_ack_records_the_pushed_head(self):
        self.save({PR: {"mode": "comment", "branch": "feat/b", "session": "w9",
                        "phase": "fixing", "pr": 31}})
        self.assertEqual(self.handle(f"ack {PR}"), f"{PR}: acked")
        self.assertEqual(scan.load()["items"][PR]["push_acked"], HEAD)

    def test_a_stack_layer_names_its_stack_item(self):
        self.save({f"{REPO}#30": {"mode": "fix", "branch": "feat/a", "session": "w9",
                                  "phase": "fixing", "pr": 30,
                                  "stack": [{"pr": 30, "branch": "feat/a"},
                                            {"pr": 31, "branch": "feat/b"}]}})
        self.prs[30] = {"headRefOid": HEAD}
        self.prs[31] = {"headRefOid": "3333333ccc"}
        self.assertEqual(self.handle(f"ack {PR}"), f"{REPO}#30: acked")
        self.assertEqual(scan.load()["items"][f"{REPO}#30"]["push_acked"],
                         f"{HEAD[:7]}+3333333")

    def test_no_on_a_layer_declines_the_stack_item(self):
        self.save({f"{REPO}#30": {"mode": "fix", "branch": "feat/a", "session": "w9",
                                  "phase": "fixing", "pr": 30,
                                  "stack": [{"pr": 30, "branch": "feat/a"},
                                            {"pr": 31, "branch": "feat/b"}]}})
        self.assertEqual(self.handle(f"no {PR}"), f"{REPO}#30: declined")
        self.assertEqual(scan.load()["declined"], [f"{REPO}#30"])

    def test_hold_keeps_its_multi_word_reason_and_holds_no_slot(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}})
        out = self.handle(f"hold {PR} waiting on the db")
        self.assertIn("gives its slot back once its agent stops", out)
        self.assertEqual(scan.hold_of(scan.load()["items"][PR])["reason"],
                         "waiting on the db")
        self.assertIn('"kind": "hold"', self.events())

    def test_park_and_unpark_run_as_hold_and_unhold(self):
        self.assertEqual(parse_request(f"park {PR}").verb, "hold")
        self.assertEqual(parse_request(f"park {PR}").args, (PR, ""))
        self.assertEqual(parse_request(f"unpark {PR}").verb, "unhold")
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}})
        self.handle(f"park {PR}")
        self.assertIsNotNone(scan.hold_of(scan.load()["items"][PR]))
        self.handle(f"unpark {PR}")
        self.assertIsNone(scan.hold_of(scan.load()["items"][PR]))

    def test_hold_works_for_an_item_without_a_pr(self):
        issue = f"{REPO}!12"
        self.save({issue: {"mode": "fix", "branch": "feat/i", "session": "w9",
                           "phase": "working"}})
        self.assertIn("gives its slot back once its agent stops", self.handle(f"hold {issue} later"))
        self.assertEqual(scan.hold_of(scan.load()["items"][issue])["reason"], "later")

    def test_unhold_of_an_item_not_on_hold_is_refused_and_logs_no_unhold(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}})
        out = self.handle(f"unhold {PR}")
        self.assertIn(f"refused: {PR} is not on hold", out)
        self.assertEqual([k for k, _, _ in self.logs], ["request-refused"])
        self.assertFalse(os.path.exists(scan.EVENTS_FILE))

    def test_unhold_lets_a_held_item_go(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}})
        self.handle(f"hold {PR}")
        self.assertIn("holds a slot again", self.handle(f"unhold {PR}"))
        self.assertIn('"kind": "unhold"', self.events())

    def test_hold_by_bare_number_names_the_tracked_row(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31}})
        self.snapshot(rows=[{"key": PR, "kind": "HOLD"}])
        self.assertIn("gives its slot back once its agent stops", self.handle("hold 31"))
        self.assertIsNotNone(scan.hold_of(scan.load()["items"][PR]))

    def test_ack_on_a_read_only_report_marks_it_read(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "working", "pr": 31, "read_only": True,
                        "last_report": {"state": "ready", "sha": HEAD,
                                        "msg": "done", "at": 1234}}})
        self.assertEqual(self.handle(f"ack {PR}"), f"{PR}: acked")
        self.assertEqual(scan.load()["items"][PR]["report_acked"], 1234)

    def test_bare_hold_and_unhold_are_unknown_requests(self):
        for text in ("hold", "park", "unhold a b", "unpark"):
            self.assertEqual(parse_request(text).verb, "unknown", text)

    def test_pause_and_resume_set_the_flag(self):
        self.assertEqual(self.handle("pause"), "paused")
        self.assertTrue(scan.load()["paused"])
        self.assertEqual(self.handle("resume"), "resumed")
        self.assertFalse(scan.load()["paused"])
        self.assertIn('"kind": "pause"', self.events())
        self.assertIn('"kind": "resume"', self.events())


class ReReviewTest(RequestCase):
    def setUp(self):
        super().setUp()
        self.save({PR: {"mode": "comment", "branch": "feat/b", "session": "w9",
                        "worktree": "/wt/feat-b", "phase": "fixing", "pr": 31,
                        "reviewed_sha": OLD, "review_rounds": 1}})
        # The review posted at OLD is on GitHub: the follow-up's PREV comes from there.
        self.prs[31]["reviews"] = [{"author": {"login": "octo-user"},
                                    "state": "CHANGES_REQUESTED",
                                    "submittedAt": "2026-11-10T10:00:00Z",
                                    "commit": {"oid": OLD}, "body": "nit"}]
        # reboot waits for a real agent to go idle: a stand-in marks it booting.
        patch = mock.patch.object(scan, "reboot", side_effect=self.reboot)
        self.reboot_calls = patch.start()
        self.addCleanup(patch.stop)

    def reboot(self, state, k):
        state["items"][k]["phase"] = "booting"
        scan.save(state)
        return 0

    def test_re_review_reboots_then_sends_the_follow_up_from_the_last_review(self):
        out = self.handle(f"re-review {PR}")
        self.assertEqual(self.reboot_calls.call_count, 1)
        self.assertEqual(self.addresses(), ["herdr:w9"])
        self.assertIn(OLD, self.texts()[0])
        self.assertEqual(out, f"{PR}: sent re-review")
        it = scan.load()["items"][PR]
        self.assertEqual((it["reviewed_sha"], it["phase"], it["review_rounds"]),
                         (HEAD, "fixing", 2))

    def test_re_review_of_a_fix_item_is_refused(self):
        self.save({PR: {"mode": "fix", "branch": "feat/b", "session": "w9",
                        "phase": "fixing", "pr": 31}})
        self.assertIn("only a comment PR", self.handle(f"re-review {PR}"))
        self.assertEqual(self.reboot_calls.call_count, 0)

    def test_re_review_at_the_cap_is_refused(self):
        state = scan.load()
        state["items"][PR]["review_rounds"] = scan.MAX_REVIEW_ROUNDS
        scan.save(state)
        self.assertIn("review cap", self.handle(f"re-review {PR}"))
        self.assertEqual(self.reboot_calls.call_count, 0)

    def test_re_review_of_an_untracked_pr_is_refused(self):
        self.save({})
        self.assertIn("not tracked", self.handle(f"re-review {PR}"))


class InvestigateTest(RequestCase):
    QUESTION = "How does the cache work"

    def test_investigation_is_named_apart_from_existing_ones(self):
        self.save({f"{REPO}?how-does-the-cache-work": {
            "mode": "fix", "branch": "chore/how-does-the-cache-work",
            "session": "w1", "phase": "working", "pr": None}})
        self.handle(f"/investigate owner/repo {self.QUESTION}")
        [args] = self.spawns()
        self.assertEqual(args[1:4], (f"{REPO}?how-does-the-cache-work-2",
                                     "chore/how-does-the-cache-work-2",
                                     "How Does The Cache Work 2"))
        self.assertEqual(args[4], True)

    def test_investigation_branch_is_named_through_choose_names(self):
        with mock.patch.object(naming, "choose_names", wraps=naming.choose_names) as choose:
            self.handle(f"/investigate owner/repo {self.QUESTION}")
        self.assertEqual(choose.call_args.args[0], "investigation")

    def test_question_is_kept_verbatim_without_the_confirmation_suffix(self):
        self.handle(f"/investigate owner/repo {self.QUESTION} "
                    "(confirmed past wind-down)")
        item = scan.load()["items"][f"{REPO}?how-does-the-cache-work"]
        self.assertEqual(item["question"], self.QUESTION)
        self.assertIn(self.QUESTION, self.texts()[0])
        self.assertNotIn("confirmed", self.texts()[0])

    def test_read_only_uses_the_read_only_template_and_flags_the_item(self):
        out = self.handle("/investigate --read-only owner/repo Audit the auth code")
        self.assertEqual(self.spawns()[0][1], f"{REPO}?audit-the-auth-code")
        self.assertIs(self.spawn_item.call_args.kwargs["read_only"], True)
        self.assertTrue(scan.load()["items"][f"{REPO}?audit-the-auth-code"]["read_only"])
        self.assertIn("Audit the auth code", self.texts()[0])
        self.assertIn("audit-the-auth-code: sent", out)

    def test_repo_may_be_a_unique_suffix_of_a_registry_slug(self):
        self.handle(f"/investigate repo {self.QUESTION}")
        self.assertEqual(len(self.spawns()), 1)

    def test_name_and_title_pick_the_key_branch_and_title(self):
        self.handle('/investigate --name integrator-sdk-ci-e2e --title '
                    '"Fix CI e2e like vocdoni-app#2152" owner/repo '
                    f"{self.QUESTION} (confirmed past wind-down)")
        self.assertEqual(self.spawns()[0][1:4],
                         (f"{REPO}?integrator-sdk-ci-e2e", "chore/integrator-sdk-ci-e2e",
                          "Fix CI e2e like vocdoni-app#2152"))
        item = scan.load()["items"][f"{REPO}?integrator-sdk-ci-e2e"]
        self.assertEqual(item["question"], self.QUESTION)
        self.assertNotIn("--name ci-e2e", self.texts()[0])
        self.assertIn(self.QUESTION, self.texts()[0])

    def test_name_without_title_takes_its_title_from_the_name(self):
        self.handle(f"/investigate --name Ci-E2E owner/repo {self.QUESTION}")
        self.assertEqual(self.spawns()[0][1:4],
                         (f"{REPO}?ci-e2e", "chore/ci-e2e", "Ci E2e"))

    def test_name_collision_follows_the_de_duplication(self):
        self.save({f"{REPO}?ci-e2e": {"mode": "fix", "branch": "chore/ci-e2e",
                                      "session": "w1", "phase": "working", "pr": None}})
        self.handle(f"/investigate --name ci-e2e owner/repo {self.QUESTION}")
        self.assertEqual(self.spawns()[0][1:3], (f"{REPO}?ci-e2e-2", "chore/ci-e2e-2"))

    def test_unknown_repo_is_refused_with_the_clone_hint(self):
        out = self.handle(f"/investigate other/repo {self.QUESTION}")
        self.assertIn("clone it under CLONE_ROOTS first", out)
        self.assertEqual(self.spawns(), [])


class MiscTest(RequestCase):
    def test_unknown_request_is_logged_and_refused(self):
        self.assertEqual(self.handle("hello there"), "unknown request: hello there")
        self.assertEqual(self.logs, [("request-unknown", None,
                                      {"text": "hello there"})])

    def test_a_report_is_dropped_without_a_trace(self):
        before = scan.load()
        self.assertIsNone(self.handle(f"OCTOPILOT {PR} ready {HEAD} all done"))
        self.assertEqual(scan.load(), before)
        self.assertEqual(self.logs, [])

    def test_code_is_delivered_verbatim_to_the_code_agent(self):
        out = self.handle("/octopilot-code fix the kitchen (confirmed over cap)")
        self.assertEqual(self.addresses(), [scan.CODE_AGENT])
        self.assertEqual(self.texts(), ["fix the kitchen (confirmed over cap)"])
        self.assertIn("1 request(s) delivered", out)

    def test_code_the_agent_cannot_take_is_kept_pending(self):
        self.reply = (False, "tab closed")
        out = self.handle("/octopilot-code fix the kitchen")
        self.assertIn("kept, still pending", out)
        self.assertEqual(len(scan.load()["code_pending"]), 1)

    def test_tick_is_logged_as_asked_and_answered_even_when_quiet(self):
        ctx = self.ctx()
        self.assertEqual(_handle(parse_request("tick"), ctx),
                         "tick: the next tick acts, asked soon")
        self.assertEqual([k for k, _, _ in self.logs], ["tick-asked"])


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "commit.gpgsign=false", *args],
                   cwd=cwd, check=True, capture_output=True)


class WorktreeUnsavedTest(unittest.TestCase):
    """scan.worktree_unsaved against real git: a clone of a bare remote."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="unsaved-", dir=SCRATCH)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.remote = os.path.join(self.root, "remote.git")
        self.wt = os.path.join(self.root, "wt")
        git(self.root, "init", "-q", "--bare", self.remote)
        git(self.root, "clone", "-q", self.remote, self.wt)
        self.write("a.txt", "a")
        git(self.wt, "add", "a.txt")
        git(self.wt, "commit", "-qm", "init")
        git(self.wt, "push", "-q", "origin", "HEAD:main")

    def write(self, name, text, root=None):
        path = os.path.join(root or self.wt, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def head(self, root):
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True,
                             capture_output=True, text=True)
        return out.stdout.strip()

    def test_a_pushed_clean_worktree_holds_nothing(self):
        self.assertEqual(scan.worktree_unsaved(self.wt), ([], 0, ""))

    def test_untracked_and_modified_files_are_unsaved(self):
        self.write("new.txt", "n")
        self.write("a.txt", "changed")
        dirty, unpushed, err = scan.worktree_unsaved(self.wt)
        self.assertEqual((len(dirty), unpushed, err), (2, 0, ""))

    def test_ignored_files_are_not_work(self):
        with open(os.path.join(self.wt, ".git", "info", "exclude"), "a") as fh:
            fh.write("*.log\n")
        self.write("build.log", "x")
        self.assertEqual(scan.worktree_unsaved(self.wt), ([], 0, ""))

    def test_tmp_files_are_unsaved_work(self):
        self.write(".tmp/topic/draft.md", "x")
        dirty, _, _ = scan.worktree_unsaved(self.wt)
        self.assertEqual(len(dirty), 1)

    def test_commits_on_no_remote_are_unsaved(self):
        self.write("b.txt", "b")
        git(self.wt, "add", "b.txt")
        git(self.wt, "commit", "-qm", "second")
        self.assertEqual(scan.worktree_unsaved(self.wt), ([], 1, ""))

    def test_a_missing_worktree_holds_nothing(self):
        gone = os.path.join(self.root, "gone")
        self.assertEqual(scan.worktree_unsaved(gone), ([], 0, ""))
        self.assertEqual(scan.worktree_unsaved(None), ([], 0, ""))

    def test_a_fork_pr_branch_counts_its_head_as_pushed(self):
        # The PR head lives on the remote under pull/7/head, and the branch is
        # fetched from it as add_worktree does: no remote-tracking ref has it.
        self.write("pr.txt", "pr")
        git(self.wt, "add", "pr.txt")
        git(self.wt, "commit", "-qm", "pr head")
        pr_head = self.head(self.wt)
        git(self.wt, "push", "-q", "origin", "HEAD:refs/pull/7/head")
        git(self.wt, "fetch", "-q", "origin", "pull/7/head:feat/fork")
        fork = os.path.join(self.root, "fork")
        git(self.wt, "worktree", "add", "-q", fork, "feat/fork")
        self.assertEqual(scan.worktree_unsaved(fork), ([], 1, ""))
        self.assertEqual(scan.worktree_unsaved(fork, pr_head), ([], 0, ""))
        self.write("local.txt", "x", root=fork)
        git(fork, "add", "local.txt")
        git(fork, "commit", "-qm", "local")
        self.assertEqual(scan.worktree_unsaved(fork, pr_head), ([], 1, ""))

    def test_a_pr_head_not_held_here_is_ignored(self):
        self.write("pr.txt", "pr")
        git(self.wt, "add", "pr.txt")
        git(self.wt, "commit", "-qm", "pr head")
        self.assertEqual(scan.worktree_unsaved(self.wt, "0" * 40), ([], 1, ""))

    def test_a_git_error_is_returned_not_counted_as_files(self):
        not_a_repo = os.path.join(self.root, "plain")
        os.mkdir(not_a_repo)
        dirty, unpushed, err = scan.worktree_unsaved(not_a_repo)
        self.assertEqual((dirty, unpushed), ([], 0))
        self.assertTrue(err)


class ItemWorktreeTest(unittest.TestCase):
    def test_the_recorded_worktree_wins(self):
        self.assertEqual(scan.item_worktree({"worktree": "/wt/a", "session": "w1"},
                                            [{"id": "w1", "path": "/elsewhere"}]),
                         "/wt/a")

    def test_a_tracked_item_without_one_uses_its_session_folder(self):
        it = {"session": "w1"}
        self.assertEqual(scan.item_worktree(it, [{"id": "w1", "path": "/s/w1"}]),
                         "/s/w1")
        self.assertIsNone(scan.item_worktree(it, [{"id": "w2", "path": "/s/w2"}]))

    def test_an_item_without_a_session_has_no_worktree(self):
        self.assertIsNone(scan.item_worktree({}))


class RemoveTest(RequestCase):
    """remove <key>: the guarded removal, which never forces a loss."""

    def setUp(self):
        super().setUp()
        self.item = {"mode": "fix", "branch": "feat/b", "session": "w9",
                     "phase": "working", "pr": 31}

    def events(self):
        with open(scan.EVENTS_FILE) as fh:
            return fh.read()

    def unsaved(self, dirty=(), unpushed=0, error=""):
        return mock.patch.object(scan, "worktree_unsaved",
                                 return_value=(list(dirty), unpushed, error))

    def test_a_clean_worktree_is_removed_as_a_remove_event(self):
        self.save({PR: dict(self.item)})
        with self.unsaved():
            self.assertEqual(self.handle(f"remove {PR}"), f"{PR}: removed")
        self.assertNotIn(PR, scan.load()["items"])
        self.assertIn('"kind": "remove"', self.events())
        self.assertNotIn('"kind": "cleanup"', self.events())

    def test_a_removal_adds_no_handled_merge_and_sends_nothing(self):
        self.save({PR: dict(self.item)})
        with self.unsaved():
            self.handle(f"remove {PR}")
        self.assertEqual(scan.load()["handled_merges"], [])
        self.assertEqual(self.addresses(), [])

    def test_a_dirty_worktree_is_refused_and_stays_tracked(self):
        self.save({PR: dict(self.item)})
        with self.unsaved(dirty=["?? notes.txt", " M a.txt"]):
            out = self.handle(f"remove {PR}")
        self.assertEqual(out, f"remove {PR} refused: 2 uncommitted files in its "
                              "worktree (Del forces it)")
        self.assertIn(PR, scan.load()["items"])
        self.assertEqual([k for k, _, _ in self.logs], ["request-refused"])

    def test_one_uncommitted_file_is_singular(self):
        self.save({PR: dict(self.item)})
        with self.unsaved(dirty=["?? notes.txt"]):
            self.assertIn("1 uncommitted file in its worktree",
                          self.handle(f"remove {PR}"))

    def test_unpushed_commits_are_refused_and_stay_tracked(self):
        self.save({PR: dict(self.item)})
        with self.unsaved(unpushed=2):
            out = self.handle(f"remove {PR}")
        self.assertEqual(out, f"remove {PR} refused: 2 commits on no remote "
                              "(push them, or Del forces it)")
        self.assertIn(PR, scan.load()["items"])

    def test_one_unpushed_commit_is_singular(self):
        self.save({PR: dict(self.item)})
        with self.unsaved(unpushed=1):
            self.assertIn("1 commit on no remote", self.handle(f"remove {PR}"))

    def test_an_unreadable_worktree_is_refused(self):
        self.save({PR: dict(self.item)})
        with self.unsaved(error="timed out"):
            out = self.handle(f"remove {PR}")
        self.assertEqual(out, f"remove {PR} refused: could not read its worktree: "
                              "timed out")
        self.assertIn(PR, scan.load()["items"])

    def test_the_snapshot_head_is_passed_as_the_pr_head(self):
        self.save({PR: dict(self.item)})
        self.snapshot(rows=[{"key": PR, "kind": "HOLD", "head": "abc1234"}])
        with self.unsaved() as check:
            self.handle(f"remove {PR}")
        self.assertEqual(check.call_args.args[1], "abc1234")

    def test_merged_and_restack_rows_are_refused(self):
        self.save({PR: dict(self.item)})
        for kind in ("MERGED", "RESTACK"):
            self.snapshot(rows=[{"key": PR, "kind": kind}])
            with self.unsaved():
                out = self.handle(f"remove {PR}")
            self.assertEqual(out, f"remove {PR} refused: {kind} rows are handled "
                                  "by the engine itself")
        self.assertIn(PR, scan.load()["items"])

    def test_an_untracked_key_is_refused(self):
        self.assertEqual(self.handle(f"remove {PR}"),
                         f"remove {PR} refused: not tracked")
        self.assertEqual([k for k, _, _ in self.logs], ["request-refused"])

    def test_a_bare_number_names_the_tracked_row(self):
        self.save({PR: dict(self.item)})
        self.snapshot(rows=[{"key": PR, "kind": "HOLD"}])
        with self.unsaved():
            self.assertEqual(self.handle("remove 31"), f"{PR}: removed")


class TellTest(RequestCase):
    """tell <target> -- <text>: the user's words to a live agent, at once."""

    def save_item(self, **kw):
        item = {"mode": "fix", "branch": "feat/b", "session": "w9",
                "phase": "fixing", "pr": 31}
        item.update(kw)
        self.save({PR: item})

    def messages(self):
        return [p for p in scan.load()["pending_sends"] if p["reason"] == "message"]

    def test_tell_sends_the_words_at_once(self):
        self.save_item()
        self.assertEqual(self.handle(f"tell {PR} -- build the site"),
                         f"{PR}: sent message")
        self.assertEqual(self.addresses(), ["herdr:w9"])
        self.assertIn("> build the site", self.texts()[0])
        self.assertEqual(scan.load()["pending_sends"], [])
        self.assertEqual([k for k, _, _ in self.logs], ["tell"])

    def test_tell_keeps_the_words_verbatim_and_their_markers(self):
        self.save_item()
        self.handle(f"tell {PR} -- stop " + "{{KEY}} (confirmed over cap)")
        self.assertIn("> stop {{KEY}} (confirmed over cap)", self.texts()[0])

    def test_an_untracked_item_is_refused_with_how_to_start_it(self):
        self.assertEqual(self.handle(f"tell {PR} -- build it"),
                         f"tell {PR} refused: not tracked: start it with "
                         f"`go {PR} -- …`")
        self.assertEqual(self.addresses(), [])

    def test_no_live_agent_is_refused(self):
        self.save_item(session=None)
        self.assertEqual(self.handle(f"tell {PR} -- build it"),
                         f"tell {PR} refused: no live agent: restore or focus it first")
        self.assertEqual(self.addresses(), [])

    def test_a_read_only_investigation_gets_the_message(self):
        key = f"{REPO}?audit"
        self.save({key: {"mode": "fix", "branch": "audit", "session": "w9",
                         "phase": "working", "read_only": True, "question": "why?"}})
        self.assertEqual(self.handle(f"tell {key} -- and the cache too"),
                         f"{key}: sent message")
        self.assertIn("A message from the user, through the Octopilot prompter",
                      self.texts()[0])
        self.assertIn("> and the cache too", self.texts()[0])

    def test_a_blocked_agent_keeps_the_message_queued(self):
        self.save_item()
        self.reply = (False, "agent_blocked")
        self.assertEqual(self.handle(f"tell {PR} -- build it"),
                         f"{PR}: queued message, kept for retry")
        [entry] = self.messages()
        self.assertEqual((entry["key"], entry["subs"]["MESSAGE"]), (PR, "build it"))

    def test_messages_queue_in_order_behind_one_another(self):
        self.save_item()
        self.reply = (False, "agent_blocked")
        self.handle(f"tell {PR} -- one")
        self.reply = (True, None)
        self.assertEqual(self.handle(f"tell {PR} -- two"),
                         f"{PR}: message queued behind an earlier message")
        self.assertEqual([m["subs"]["MESSAGE"] for m in self.messages()], ["one", "two"])
        self.assertEqual(self.addresses(), ["herdr:w9"])

    def test_a_tell_before_the_queued_first_prompt_keeps_the_instructions(self):
        self.save_item(instructions="check the login redirect first")
        self.handle(f"tell {PR} -- hello")
        self.assertNotIn("instructions_sent", scan.load()["items"][PR])

    def test_a_tell_waits_behind_the_first_prompt_when_one_is_queued(self):
        self.save_item()
        state = scan.load()
        queue_send(state, PR, "address-feedback",
                   {"KEY": PR, "REPO": REPO, "PR": "31", "BRANCH": "feat/b",
                    "BASE": "main"}, "feedback")
        scan.save(state)
        self.assertEqual(self.handle(f"tell {PR} -- build it"),
                         f"{PR}: message queued behind the queued address-feedback prompt")
        self.assertEqual(self.addresses(), [])
        self.assertEqual(deliver_pending(self.ctx()), [f"{PR}: sent"])
        self.assertNotIn("A message from the user", self.texts()[-1])
        self.assertEqual(deliver_pending(self.ctx()), [f"{PR}: sent"])
        self.assertIn("> build it", self.texts()[-1])

    def test_tell_to_an_idle_agent_waits_while_paused(self):
        self.save_item()
        self.save({PR: scan.load()["items"][PR]}, paused=True)
        self.assertEqual(self.handle(f"tell {PR} -- build it"),
                         f"{PR}: message queued, waits for a slot (paused)")
        self.assertEqual(self.addresses(), [])
        self.assertEqual(len(self.messages()), 1)

    def test_a_user_tell_queued_carries_the_users_flag(self):
        self.save_item()
        self.save({PR: scan.load()["items"][PR]}, paused=True)
        self.handle(f"tell {PR} -- build it")
        self.assertIs(self.messages()[0].get("user"), True)

    def test_tell_to_a_running_agent_runs_while_paused(self):
        self.save_item()
        self.save({PR: scan.load()["items"][PR]}, paused=True)
        ctx = self.ctx()
        ctx.live = {"w9": {"state": "running"}}
        self.assertEqual(_handle(parse_request(f"tell {PR} -- build it"), ctx),
                         f"{PR}: sent message")


if __name__ == "__main__":
    unittest.main()
