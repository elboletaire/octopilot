"""The CI wait job that the loop prompts tell a worker to run in the background.

The job is taken from the rendered prompt and run for real, under bash and zsh
(the user's shell is zsh with noclobber), against a stub gh, a stub scan.sh
that records heartbeats, and a no-op sleep. Also the heartbeat rule in scan.py
that keeps a CI wait's beat from turning a report into history."""
import copy
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from unittest import mock

from tests import fake
import scan

KEY = "octo/app#7"
LAST_SEEN = 1_000_000
LATER = LAST_SEEN + 50 * 60   # past AGENT_STALL_MIN with no sign of life

GH_STUB = """#!/usr/bin/env python3
import json, os, sys
path = os.environ["GH_QUEUE"]
with open(path) as fh:
    q = json.load(fh)
q["calls"] = q.get("calls", 0) + 1
sup = q.get("supersede")
if sup and q["calls"] == sup["after"]:
    with open(sup["tag"], "w") as fh:
        fh.write(sup["to"] + "\\n")
def pop(queues, pr):
    seq = queues[pr]
    return seq.pop(0) if len(seq) > 1 else seq[0]
args = sys.argv[1:]
code = 2
if args[:2] == ["pr", "view"]:
    print(pop(q["heads"], args[2]))
    code = 0
elif args[:2] == ["pr", "checks"]:
    item = pop(q["checks"], args[2])
    if isinstance(item, dict):
        print(item["err"], file=sys.stderr)
        code = 1
    else:
        print(json.dumps(item))
        code = 0
with open(path, "w") as fh:
    json.dump(q, fh)
sys.exit(code)
"""

SCAN_STUB = """#!/bin/sh
echo "$*" >> "$HB_LOG"
"""

SLEEP_STUB = "#!/bin/sh\nexit 0\n"

# The first call is the job's start; every later one is past the 90-minute cap.
DATE_STUB = """#!/bin/sh
n=$(cat "$DATE_COUNT" 2>/dev/null || echo 0)
printf '%s' $((n + 1)) >| "$DATE_COUNT"
if [ "$n" -eq 0 ]; then echo 1000; else echo 7000; fi
"""


def job_of(name, **subs):
    """The fenced CI wait job of a rendered loop prompt, dedented."""
    base = {"REPO": "octo/app", "PR": "7", "BRANCH": "feat/x", "BASE": "main",
            "ISSUE": "2", "KEY": KEY, "CONTEXT": "none", "STACK": "",
            "REVIEW_CMD": "/review"}
    prompt = scan.render_prompt(name, dict(base, **subs))
    (block,) = [b for b in prompt.split("```")[1::2] if "octopilot-ci-wait" in b]
    return textwrap.dedent(block)


def git(repo, *args):
    subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


def rev(repo, ref):
    return subprocess.run(["git", "-C", repo, "rev-parse", ref], check=True,
                          capture_output=True, text=True).stdout.strip()


@unittest.skipIf(shutil.which("jq") is None or not shutil.which("git"),
                 "the job needs jq and git")
class CiWaitJobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ciwait-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        self.bin = os.path.join(self.tmp, "bin")
        self.stub = os.path.join(self.tmp, "stub")
        self.queue = os.path.join(self.tmp, "gh.json")
        self.hb_log = os.path.join(self.tmp, "heartbeats.log")
        for d in (self.repo, self.bin, self.stub):
            os.makedirs(d)
        for path, body in ((os.path.join(self.bin, "gh"), GH_STUB),
                           (os.path.join(self.bin, "sleep"), SLEEP_STUB),
                           (os.path.join(self.stub, "scan.sh"), SCAN_STUB)):
            with open(path, "w") as fh:
                fh.write(body)
            os.chmod(path, 0o755)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "one")
        self.first = rev(self.repo, "HEAD")
        git(self.repo, "branch", "feat/a")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "two")
        self.second = rev(self.repo, "HEAD")
        git(self.repo, "branch", "feat/b")

    def write_queue(self, **state):
        state.setdefault("heads", {})
        state.setdefault("checks", {})
        with open(self.queue, "w") as fh:
            json.dump(state, fh)

    def run_job(self, shell, job, fake_date=False):
        count = os.path.join(self.tmp, "date.count")
        if os.path.exists(count):
            os.remove(count)
        if fake_date:
            path = os.path.join(self.bin, "date")
            with open(path, "w") as fh:
                fh.write(DATE_STUB)
            os.chmod(path, 0o755)
        env = dict(os.environ)
        env.update({"PATH": self.bin + os.pathsep + env["PATH"],
                    "GH_QUEUE": self.queue, "HB_LOG": self.hb_log,
                    "DATE_COUNT": count,
                    "OCTOPILOT_DIR": self.stub})
        prelude = "set -o noclobber\n" if shell == "bash" else "setopt noclobber\n"
        done = subprocess.run([shell, "-c", prelude + job], cwd=self.repo, env=env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = done.stdout.splitlines()
        if not os.path.exists(self.hb_log):
            return out, []
        with open(self.hb_log) as fh:
            return out, fh.read().splitlines()

    def shells(self):
        found = [s for s in ("bash", "zsh") if shutil.which(s)]
        self.assertTrue(found)
        return found

    def test_an_agent_job_gives_the_verdict_once_its_head_is_the_pushed_sha(self):
        job = job_of("review-fix").replace("PR=<number>", "PR=7")
        for shell in self.shells():
            with self.subTest(shell=shell):
                sha = self.first
                self.write_queue(heads={"7": ["old", sha]},
                                 checks={"7": [[{"name": "build", "bucket": "pending"}],
                                               [{"name": "build", "bucket": "pass"}]]})
                git(self.repo, "checkout", "-q", "--detach", sha)
                out, beats = self.run_job(shell, job)
                self.assertEqual(out, [f"CI {sha[:7]}", "build: pass"])
                self.assertIn("heartbeat --bg octo/app#7 waiting for CI", beats)

    def test_a_rewritten_tag_supersedes_the_wait_and_beats_no_more(self):
        job = job_of("review-fix").replace("PR=<number>", "PR=7")
        for shell in self.shells():
            with self.subTest(shell=shell):
                sha = self.first
                git(self.repo, "checkout", "-q", "--detach", sha)
                self.write_queue(heads={"7": ["old"]}, checks={"7": [[]]},
                                 supersede={"after": 1, "tag": os.path.join(
                                     self.repo, ".git", "octopilot-ci-wait"), "to": "newer"})
                out, beats = self.run_job(shell, job)
                self.assertEqual(out, [f"SUPERSEDED {sha[:7]}"])
                self.assertEqual(beats, [])

    def test_a_pr_with_no_checks_settles_after_the_grace_period(self):
        job = job_of("review-fix").replace("PR=<number>", "PR=7")
        for shell in self.shells():
            with self.subTest(shell=shell):
                sha = self.first
                git(self.repo, "checkout", "-q", "--detach", sha)
                self.write_queue(heads={"7": [sha]},
                                 checks={"7": [{"err": "no checks reported on the branch"}]})
                out, _ = self.run_job(shell, job)
                self.assertEqual(out, [f"CI {sha[:7]}: no checks"])

    def test_a_stack_waits_until_every_layer_is_at_its_pushed_sha(self):
        job = job_of("adopt-stack", STACK="1. #7 feat/a\n2. #8 feat/b").replace(
            "LAYERS=(<PR:branch, bottom to top>)", "LAYERS=(7:feat/a 8:feat/b)")
        for shell in self.shells():
            with self.subTest(shell=shell):
                git(self.repo, "checkout", "-q", "--detach", self.second)
                self.write_queue(heads={"7": [self.first], "8": [self.first, self.second]},
                                 checks={"7": [[{"name": "build", "bucket": "pass"}]],
                                         "8": [[{"name": "build", "bucket": "pass"}]]})
                out, beats = self.run_job(shell, job)
                self.assertEqual(out, [f"CI {self.second[:7]}", "#7 build: pass",
                                       "#8 build: pass"])
                self.assertIn("heartbeat --bg octo/app#7 waiting for CI on the stack", beats)

    def test_an_agent_wait_times_out_after_ninety_minutes(self):
        job = job_of("review-fix").replace("PR=<number>", "PR=7")
        for shell in self.shells():
            with self.subTest(shell=shell):
                sha = self.first
                git(self.repo, "checkout", "-q", "--detach", sha)
                self.write_queue(heads={"7": ["old"]}, checks={"7": [[]]})
                out, _ = self.run_job(shell, job, fake_date=True)
                self.assertEqual(out, [f"TIMEOUT {sha[:7]}"])

    def test_a_stack_wait_times_out_after_ninety_minutes(self):
        job = job_of("adopt-stack", STACK="1. #7 feat/a\n2. #8 feat/b").replace(
            "LAYERS=(<PR:branch, bottom to top>)", "LAYERS=(7:feat/a 8:feat/b)")
        for shell in self.shells():
            with self.subTest(shell=shell):
                git(self.repo, "checkout", "-q", "--detach", self.second)
                self.write_queue(heads={"7": ["old"]}, checks={"7": [[]]})
                out, _ = self.run_job(shell, job, fake_date=True)
                self.assertEqual(out, [f"TIMEOUT {self.second[:7]}"])

    def test_a_push_by_someone_else_before_the_verdict_gives_no_verdict(self):
        job = job_of("review-fix").replace("PR=<number>", "PR=7")
        for shell in self.shells():
            with self.subTest(shell=shell):
                sha = self.first
                git(self.repo, "checkout", "-q", "--detach", sha)
                self.write_queue(heads={"7": [sha, "other"]},
                                 checks={"7": [[{"name": "build", "bucket": "fail"}]]})
                out, _ = self.run_job(shell, job, fake_date=True)
                self.assertEqual(out, [f"TIMEOUT {sha[:7]}"])

    def test_a_push_on_a_layer_before_the_verdict_gives_no_verdict(self):
        job = job_of("adopt-stack", STACK="1. #7 feat/a\n2. #8 feat/b").replace(
            "LAYERS=(<PR:branch, bottom to top>)", "LAYERS=(7:feat/a 8:feat/b)")
        for shell in self.shells():
            with self.subTest(shell=shell):
                git(self.repo, "checkout", "-q", "--detach", self.second)
                self.write_queue(heads={"7": [self.first], "8": [self.second, "other"]},
                                 checks={"7": [[{"name": "build", "bucket": "pass"}]],
                                         "8": [[{"name": "build", "bucket": "fail"}]]})
                out, _ = self.run_job(shell, job, fake_date=True)
                self.assertEqual(out, [f"TIMEOUT {self.second[:7]}"])


    def test_a_rewritten_tag_supersedes_the_stack_wait_and_beats_no_more(self):
        job = job_of("adopt-stack", STACK="1. #7 feat/a\n2. #8 feat/b").replace(
            "LAYERS=(<PR:branch, bottom to top>)", "LAYERS=(7:feat/a 8:feat/b)")
        for shell in self.shells():
            with self.subTest(shell=shell):
                git(self.repo, "checkout", "-q", "--detach", self.second)
                self.write_queue(heads={"7": [self.first], "8": ["old"]},
                                 checks={"7": [[{"name": "build", "bucket": "pass"}]]},
                                 supersede={"after": 1, "tag": os.path.join(
                                     self.repo, ".git", "octopilot-ci-wait"), "to": "newer"})
                out, beats = self.run_job(shell, job)
                self.assertEqual(out, [f"SUPERSEDED {self.second[:7]}"])
                self.assertEqual(beats, [])

    def test_a_gh_failure_after_settling_is_not_read_as_no_checks(self):
        job = job_of("adopt-stack", STACK="1. #7 feat/a\n2. #8 feat/b").replace(
            "LAYERS=(<PR:branch, bottom to top>)", "LAYERS=(7:feat/a 8:feat/b)")
        for shell in self.shells():
            with self.subTest(shell=shell):
                git(self.repo, "checkout", "-q", "--detach", self.second)
                # Layer 7 passes once, then gh fails: the verdict must still be
                # the settled pass, never a `no checks` line.
                self.write_queue(heads={"7": [self.first], "8": [self.second]},
                                 checks={"7": [[{"name": "build", "bucket": "pass"}],
                                               {"err": "network"}],
                                         "8": [[{"name": "build", "bucket": "pass"}]]})
                out, _ = self.run_job(shell, job)
                self.assertEqual(out, [f"CI {self.second[:7]}", "#7 build: pass",
                                       "#8 build: pass"])

    def test_a_stack_layer_with_no_checks_is_settled_by_the_grace_period(self):
        job = job_of("adopt-stack", STACK="1. #7 feat/a\n2. #8 feat/b").replace(
            "LAYERS=(<PR:branch, bottom to top>)", "LAYERS=(7:feat/a 8:feat/b)")
        for shell in self.shells():
            with self.subTest(shell=shell):
                git(self.repo, "checkout", "-q", "--detach", self.second)
                self.write_queue(heads={"7": [self.first], "8": [self.second]},
                                 checks={"7": [[{"name": "build", "bucket": "pass"}]],
                                         "8": [{"err": "no checks reported on the branch"}]})
                out, _ = self.run_job(shell, job)
                self.assertEqual(out, [f"CI {self.second[:7]}", "#7 build: pass",
                                       "#8: no checks"])


class CiBeatTest(unittest.TestCase):
    """A CI wait's `heartbeat --bg` must not turn a current report into history."""

    def state_with(self, item):
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = "octo-user"
        state["items"] = {KEY: item}
        return state

    def beat(self, state, *args, now=LATER):
        with fake.fake_world(), mock.patch("scan.time.time", return_value=now), \
                contextlib.redirect_stdout(io.StringIO()):
            scan.dispatch("heartbeat", ["heartbeat", *args], state)
        return state["items"][KEY]

    def test_a_bg_beat_leaves_a_current_report_alone(self):
        item = {"mode": "fix", "session": "w1", "driver": "agent", "last_seen": LAST_SEEN,
                "last_report": {"state": "blocked", "sha": "2" * 40, "msg": "stuck",
                                "at": LAST_SEEN}}
        out = self.beat(self.state_with(item), "--bg", KEY, "waiting for CI")
        self.assertEqual(out["last_seen"], LAST_SEEN)

    def test_a_plain_beat_still_moves_last_seen(self):
        item = {"mode": "fix", "session": "w1", "driver": "agent", "last_seen": LAST_SEEN,
                "last_report": {"state": "blocked", "sha": "2" * 40, "msg": "stuck",
                                "at": LAST_SEEN}}
        out = self.beat(self.state_with(item), KEY, "still here")
        self.assertEqual(out["last_seen"], LATER)
        self.assertEqual(out["last_note"], "still here")

    def test_a_bg_beat_moves_last_seen_after_a_later_sign_of_life(self):
        item = {"mode": "fix", "session": "w1", "driver": "agent", "last_seen": LAST_SEEN,
                "last_report": {"state": "blocked", "sha": "2" * 40, "msg": "stuck",
                                "at": LAST_SEEN - 100}}
        out = self.beat(self.state_with(item), "--bg", KEY, "waiting for CI")
        self.assertEqual(out["last_seen"], LATER)

    def test_a_bg_beat_keeps_the_card_blocked(self):
        item = {"mode": "fix", "pr": 7, "branch": "feat/x", "session": "w1",
                "driver": "agent", "review_rounds": 1, "last_seen": LAST_SEEN,
                "last_report": {"state": "blocked", "sha": "2" * 40, "msg": "stuck",
                                "at": LAST_SEEN}}
        state = self.state_with(item)
        self.beat(state, "--bg", KEY, "waiting for CI")
        detail = {"url": "https://github.com/octo/app/pull/7", "title": "Fix it",
                  "state": "OPEN", "isDraft": False, "headRefOid": "2" * 40,
                  "headRefName": "feat/x", "statusCheckRollup": [], "reviews": [],
                  "comments": [], "reviewRequests": [], "reviewDecision": None}
        with fake.fake_world(pr_detail=lambda slug, number: detail), \
                mock.patch("scan.time.time", return_value=LATER):
            rows, _, _, _ = scan.scan(state)
        kinds = [k for k, key, _ in rows if key == KEY]
        self.assertEqual(kinds, ["BLOCKED"])


if __name__ == "__main__":
    unittest.main()
