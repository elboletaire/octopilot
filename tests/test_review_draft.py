"""A comment review is drafted, not posted: the agent registers its payloads, the
board shows PUBLISH until the user's review is on GitHub, and a requested review
is marked for the engine's auto-start."""
import contextlib
import copy
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from tests import SCRATCH, fake
import scan

ME = "octo-user"
OTHER = "reviewer"
KEY = "octo/app#5"
SHA4, SHA5, SHA6 = "4" * 40, "5" * 40, "6" * 40
MOVED = "d" * 40
SIG = f"This is Claude Opus 5 speaking on behalf of {ME}."


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


# Reviews submitted before and after any draft made by these tests.
EARLIER = iso(time.time() - 7200)
LATER = iso(time.time() + 3600)


class FakeBackend:
    name = "herdr"
    prefix = "herdr:"

    def target(self, it):
        return "w1"

    def wait_idle(self, target):
        return 0, ""

    def close(self, sess):
        return 0, ""


def review(state, oid, at=LATER, login=ME):
    return {"author": {"login": login}, "state": state, "submittedAt": at,
            "commit": {"oid": oid}, "body": "nit"}


def detail(oid, reviews=()):
    """GitHub's view of a plain PR at head `oid`, with `reviews` on it."""
    return {"url": "https://github.com/octo/app/pull/5", "title": "Fix it",
            "state": "OPEN", "isDraft": False, "headRefOid": oid,
            "headRefName": "feat/x", "statusCheckRollup": [], "comments": [],
            "reviews": list(reviews), "reviewRequests": [], "reviewDecision": None}


def payload(commit=SHA5, event="REQUEST_CHANGES", body=None, comments=None):
    """A create-review payload as the agent writes it."""
    if body is None:
        body = f"{SIG}\n\nNits."
    if comments is None:
        comments = [{"path": "a.py", "line": 3, "body": "Rename this."}]
    return {"commit_id": commit, "event": event, "body": body, "comments": comments}


def comment_item(**extra):
    """A plain comment review of #5, reviewed at SHA5 and started just now."""
    item = {"mode": "comment", "pr": 5, "branch": "feat/x", "session": "w1",
            "reviewed_sha": SHA5, "review_rounds": 1, "added": int(time.time())}
    item.update(extra)
    return item


def state_with(item):
    state = copy.deepcopy(scan.EMPTY)
    state["me"] = ME
    state["items"] = {KEY: item}
    return state


def pr_row(number, author=OTHER, assignees=()):
    return {"number": number, "headRefName": f"feat/{number}", "headRefOid": SHA6,
            "repo": "octo/app", "title": f"PR {number}", "url": "https://x",
            "author": {"login": author},
            "assignees": [{"login": a} for a in assignees]}


class DraftTest(unittest.TestCase):
    def setUp(self):
        self.inputs = tempfile.mkdtemp(prefix="drafts-in-", dir=SCRATCH)
        self.addCleanup(shutil.rmtree, self.inputs, True)
        # One fake world per test: GitHub's PR details and the live agents are
        # mutable, so a test sets them before it scans.
        self.details, self.live = {5: detail(SHA5)}, {}
        world = fake.fake_world(
            build_registry={"octo/app": {"path": "/nonexistent/app"}},
            pr_detail=lambda slug, number: self.details.get(number),
            all_live=self.live)
        world.__enter__()
        self.addCleanup(world.__exit__, None, None, None)

    def file(self, name, doc):
        """A payload file the agent would write, outside the state dir."""
        path = os.path.join(self.inputs, name)
        with open(path, "w") as fh:
            json.dump(doc, fh)
        return path

    def register(self, state, *args):
        """review-draft through dispatch: (exit code, stderr text)."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = scan.dispatch("review-draft", ["review-draft", KEY, *args], state)
        return code, err.getvalue()

    def drafted(self, state):
        """Registers one payload for #5 with a note, and checks it was accepted."""
        code, err = self.register(state, f"5={self.file('p.json', payload())}",
                                  "--note", "Looks fine but a rename.")
        self.assertEqual((code, err), (0, ""))
        return state

    def run_scan(self, state):
        """(rows, info) of one scan of the state."""
        info = {}
        rows, _, _, _ = scan.scan(state, info=info)
        return rows, info

    def test_a_registered_draft_is_stored_and_nothing_is_posted(self):
        state = self.drafted(state_with(comment_item()))
        draft = state["items"][KEY]["review_draft"]
        self.assertEqual(draft["verdict"], "changes")
        self.assertEqual(draft["comments"], 1)
        self.assertEqual(draft["note"], "Looks fine but a rename.")
        self.assertEqual([(lay["pr"], lay["head"]) for lay in draft["layers"]],
                         [(5, SHA5)])
        path = draft["layers"][0]["file"]
        self.assertEqual(path, os.path.join(scan.DRAFTS_DIR, "octo__app__5.json"))
        with open(path) as fh:
            self.assertEqual(json.load(fh), payload())

    def test_a_refused_payload_stores_nothing(self):
        bad = {
            "foreign signature": payload(body="This is X speaking on behalf of someone."),
            "no signature": payload(body="Nits, no intro."),
            "unknown event": payload(event="COMMENT"),
            "extra key": {**payload(), "side": "RIGHT"},
            "short commit": payload(commit="abc1234"),
            "line zero": payload(comments=[{"path": "a.py", "line": 0, "body": "x"}]),
            "bad side": payload(comments=[{"path": "a.py", "line": 2, "body": "x",
                                           "side": "MIDDLE"}]),
        }
        for why, doc in bad.items():
            with self.subTest(why):
                state = state_with(comment_item())
                code, err = self.register(state, f"5={self.file('p.json', doc)}")
                self.assertEqual(code, 1)
                self.assertTrue(err.startswith("#5: "), err)
                self.assertNotIn("review_draft", state["items"][KEY])

    def test_a_pr_that_is_not_the_items_layer_is_refused(self):
        state = state_with(comment_item())
        code, err = self.register(state, f"9={self.file('p.json', payload())}")
        self.assertEqual(code, 1)
        self.assertIn("#9 is not a layer", err)
        self.assertNotIn("review_draft", state["items"][KEY])

    def test_a_fix_item_has_no_review_draft(self):
        state = state_with(comment_item(mode="fix"))
        code, _ = self.register(state, f"5={self.file('p.json', payload())}")
        self.assertEqual(code, 1)

    def test_none_drops_the_draft_and_its_file(self):
        state = self.drafted(state_with(comment_item()))
        path = state["items"][KEY]["review_draft"]["layers"][0]["file"]
        code, _ = self.register(state, "--none", "already approved at head")
        self.assertEqual(code, 0)
        self.assertNotIn("review_draft", state["items"][KEY])
        self.assertFalse(os.path.exists(path))

    def test_a_stack_drafts_its_layers_bottom_up_with_a_mixed_verdict(self):
        state = state_with(comment_item(stack=[{"pr": 5, "branch": "feat/x"},
                                               {"pr": 6, "branch": "feat/y"}]))
        approve = payload(commit=SHA6, event="APPROVE", comments=[])
        code, err = self.register(state, f"6={self.file('six.json', approve)}",
                                  f"5={self.file('five.json', payload())}")
        self.assertEqual((code, err), (0, ""))
        draft = state["items"][KEY]["review_draft"]
        self.assertEqual(draft["verdict"], "mixed")
        self.assertEqual([lay["pr"] for lay in draft["layers"]], [5, 6])

    def test_the_draft_reads_as_markdown_with_the_stale_mark(self):
        self.details[5] = detail(MOVED)
        state = self.drafted(state_with(comment_item()))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(scan.dispatch("draft", ["draft", KEY], state), 0)
        self.assertEqual(out.getvalue(), "\n".join([
            "## #5 · Request changes · 5555555 · 1 comment · moved since the draft",
            "",
            f"{SIG}\n\nNits.",
            "",
            "### `a.py:3`",
            "",
            "Rename this.",
            "",
        ]).rstrip() + "\n")

    def test_the_draft_json_marks_a_layer_that_moved(self):
        self.details[5] = detail(MOVED)
        state = self.drafted(state_with(comment_item()))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            scan.dispatch("draft", ["draft", KEY, "--json"], state)
        doc = json.loads(out.getvalue())
        self.assertTrue(doc["layers"][0]["stale"])
        self.assertEqual(doc["layers"][0]["payload"]["event"], "REQUEST_CHANGES")

    def test_a_draft_not_posted_is_a_publish_row(self):
        rows, info = self.run_scan(self.drafted(state_with(comment_item())))
        publish = [extra for kind, _, extra in rows if kind == "PUBLISH"]
        self.assertEqual(len(publish), 1)
        self.assertIn("verdict=changes comments=1", publish[0])
        self.assertIn("-> review ready: Request changes, 1 comment", publish[0])
        self.assertNotIn("stale=", publish[0])
        self.assertEqual(info["published"], [])

    def test_a_running_agent_with_a_draft_is_working(self):
        self.live["w1"] = {"state": "running"}
        rows, _ = self.run_scan(self.drafted(state_with(comment_item())))
        self.assertEqual(rows[0][0], "WORKING")
        self.assertIn("reviewing, not posted yet", rows[0][2])

    def test_a_publish_sent_moments_ago_reads_as_publishing(self):
        state = self.drafted(state_with(comment_item()))
        state["items"][KEY]["review_draft"]["publishing"] = int(time.time())
        rows, _ = self.run_scan(state)
        self.assertEqual(rows[0][0], "WORKING")
        self.assertIn("publishing your review", rows[0][2])

    def test_a_publish_older_than_the_timeout_with_an_idle_agent_is_publish_again(self):
        state = self.drafted(state_with(comment_item()))
        state["items"][KEY]["review_draft"]["publishing"] = (
            int(time.time()) - scan.PUBLISH_TIMEOUT_SECS - 60)
        rows, _ = self.run_scan(state)
        self.assertEqual([kind for kind, _, _ in rows], ["PUBLISH"])

    def test_a_moved_pr_is_a_stale_publish_row(self):
        self.details[5] = detail(MOVED)
        rows, _ = self.run_scan(self.drafted(state_with(comment_item())))
        self.assertEqual([kind for kind, _, _ in rows], ["PUBLISH"])
        self.assertIn("stale=#5", rows[0][2])
        self.assertIn("the PR moved since the draft", rows[0][2])

    def test_a_moved_pr_with_a_running_agent_says_it_reviews_the_new_commits(self):
        self.details[5] = detail(MOVED)
        self.live["w1"] = {"state": "running"}
        rows, _ = self.run_scan(self.drafted(state_with(comment_item())))
        self.assertEqual(rows[0][0], "WORKING")
        self.assertIn("stale=#5", rows[0][2])
        self.assertIn("the PR moved: reviewing the new commits, nothing posted",
                      rows[0][2])

    def test_a_posted_review_clears_the_draft_and_is_reported_published(self):
        state = self.drafted(state_with(comment_item()))
        path = state["items"][KEY]["review_draft"]["layers"][0]["file"]
        self.details[5] = detail(SHA5, [review("CHANGES_REQUESTED", SHA5)])
        rows, info = self.run_scan(state)
        self.assertEqual(info["published"], [(KEY, "changes", [path])])
        self.assertNotIn("review_draft", state["items"][KEY])
        self.assertEqual([kind for kind, _, _ in rows], ["HOLD"])

    def test_a_review_posted_before_the_draft_does_not_publish_it(self):
        state = self.drafted(state_with(comment_item()))
        self.details[5] = detail(SHA5, [review("CHANGES_REQUESTED", SHA5, EARLIER)])
        rows, info = self.run_scan(state)
        self.assertEqual(info["published"], [])
        self.assertEqual([kind for kind, _, _ in rows], ["PUBLISH"])

    def test_an_approved_pr_with_a_pending_draft_is_publish_not_done(self):
        state = self.drafted(state_with(comment_item()))
        self.details[5] = detail(SHA5, [review("APPROVED", SHA4, EARLIER)])
        rows, _ = self.run_scan(state)
        self.assertEqual([kind for kind, _, _ in rows], ["PUBLISH"])

    def test_a_held_draft_stays_a_publish_row_on_the_same_card(self):
        held = {"by": "you", "reason": "", "since": int(time.time())}
        rows, _ = self.run_scan(self.drafted(state_with(comment_item(hold=held))))
        self.assertEqual([kind for kind, _, _ in rows], ["PUBLISH"])
        self.assertIn("verdict=changes comments=1", rows[0][2])

    def test_a_held_draft_posted_is_published_and_stays_held(self):
        held = {"by": "you", "reason": "", "since": int(time.time())}
        state = self.drafted(state_with(comment_item(hold=held)))
        self.details[5] = detail(SHA5, [review("CHANGES_REQUESTED", SHA5)])
        rows, info = self.run_scan(state)
        self.assertEqual(len(info["published"]), 1)
        self.assertNotIn("review_draft", state["items"][KEY])
        self.assertEqual([kind for kind, _, _ in rows], ["HOLD"])
        self.assertIn("hold=you", rows[0][2])

    def test_a_draft_clears_the_auto_mark(self):
        state = self.drafted(state_with(comment_item(auto=True)))
        self.assertNotIn("auto", state["items"][KEY])

    def test_a_none_clears_the_auto_mark(self):
        state = state_with(comment_item(auto=True))
        code, _ = self.register(state, "--none", "already approved at head")
        self.assertEqual(code, 0)
        self.assertNotIn("auto", state["items"][KEY])

    def test_a_silent_agent_without_a_draft_is_stalled_not_held(self):
        state = state_with(comment_item(added=int(time.time()) - 3600))
        rows, _ = self.run_scan(state)
        self.assertEqual(rows[0][0], "STALLED")
        self.assertIn("review ended without a draft", rows[0][2])

    def test_a_recent_silent_agent_without_a_draft_is_still_held(self):
        rows, _ = self.run_scan(state_with(comment_item()))
        self.assertEqual(rows[0][0], "HOLD")

    def test_reboot_drops_the_draft_and_its_file(self):
        state = self.drafted(state_with(comment_item()))
        path = state["items"][KEY]["review_draft"]["layers"][0]["file"]
        with mock.patch.object(scan, "backend_for", lambda sess: FakeBackend()), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(scan.reboot(state, KEY), 0)
        self.assertNotIn("review_draft", state["items"][KEY])
        self.assertFalse(os.path.exists(path))

    def test_detach_drops_the_draft_file(self):
        state = self.drafted(state_with(comment_item()))
        path = state["items"][KEY]["review_draft"]["layers"][0]["file"]
        with mock.patch.object(scan, "backend_for", lambda sess: FakeBackend()):
            self.assertTrue(scan.detach_item(state, KEY)["ok"])
        self.assertFalse(os.path.exists(path))

    def test_a_discard_after_the_agent_started_is_held_not_stalled(self):
        state = self.drafted(state_with(comment_item(added=int(time.time()) - 3600,
                                                     sent_at=int(time.time()) - 3600)))
        code, _ = self.register(state, "--none", "the user discarded it")
        self.assertEqual(code, 0)
        rows, _ = self.run_scan(state)
        self.assertEqual(rows[0][0], "HOLD")
        self.assertIn("no review: the user discarded it", rows[0][2])

    def test_none_on_a_fresh_item_is_held_not_stalled(self):
        state = state_with(comment_item(added=int(time.time()) - 3600))
        code, _ = self.register(state, "--none", "duplicate of #4, nothing to review")
        self.assertEqual(code, 0)
        rows, _ = self.run_scan(state)
        self.assertEqual(rows[0][0], "HOLD")
        self.assertIn("no review: duplicate of #4", rows[0][2])

    def test_an_old_none_does_not_hide_a_silent_agent(self):
        state = state_with(comment_item(added=int(time.time()) - 3600,
                                        draft_none={"at": int(time.time()) - 7200,
                                                    "reason": "earlier"}))
        rows, _ = self.run_scan(state)
        self.assertEqual(rows[0][0], "STALLED")

    def test_a_stack_whose_upper_layer_was_published_is_not_stalled(self):
        self.details[6] = detail(SHA6)
        state = state_with(comment_item(added=int(time.time()) - 3600,
                                        stack=[{"pr": 5, "branch": "feat/x"},
                                               {"pr": 6, "branch": "feat/y"}]))
        code, _ = self.register(state, f"6={self.file('p6.json', payload(commit=SHA6))}")
        self.assertEqual(code, 0)
        self.details[6]["reviews"] = [review("CHANGES_REQUESTED", SHA6)]
        rows, info = self.run_scan(state)
        self.assertEqual(len(info["published"]), 1)
        self.assertEqual([kind for kind, _, _ in rows], ["HOLD"])

    def test_detach_without_a_backend_says_so(self):
        state = state_with(comment_item())
        result = scan.detach_item(state, KEY)
        self.assertTrue(result["ok"])
        self.assertIn("no session to close", result["msg"])

    def test_a_re_review_after_an_unposted_draft_starts_from_github(self):
        it = comment_item(review_draft={"at": 1, "verdict": "changes", "comments": 0,
                                        "layers": []})
        self.assertEqual(scan.boot_template(it, detail(SHA5), ME),
                         ("review-comment", None))
        posted = detail(SHA5, [review("CHANGES_REQUESTED", SHA4)])
        self.assertEqual(scan.boot_template(it, posted, ME), ("re-review", SHA4))


class RequestedRowsTest(unittest.TestCase):
    def proposed(self, rr, assigned=()):
        """The PROPOSE rows of a scan whose review-requested search returns `rr`."""
        def search(me, *flags):
            if any(flag.startswith("--review-requested") for flag in flags):
                return [dict(r) for r in rr]
            if any(flag.startswith("--assignee") for flag in flags):
                return [dict(r) for r in assigned]
            return []
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = ME
        with fake.fake_world(search_prs=search, build_registry={
                "octo/app": {"path": "/nonexistent/app"}}):
            rows, _, _, _ = scan.scan(state)
        return {k: extra for kind, k, extra in rows if kind == "PROPOSE"}

    def test_only_a_requested_review_is_marked_requested(self):
        rows = self.proposed(rr=[pr_row(9)], assigned=[pr_row(10)])
        self.assertIn("mode=comment requested=1", rows["octo/app#9"])
        self.assertNotIn("requested", rows["octo/app#10"])

    def test_someone_elses_draft_pr_is_not_listed_until_it_is_ready(self):
        self.assertEqual(self.proposed(rr=[dict(pr_row(9), isDraft=True)]), {})
        self.assertIn("octo/app#9", self.proposed(rr=[pr_row(9)]))

    def test_a_draft_of_mine_or_assigned_to_me_is_still_listed(self):
        rows = self.proposed(rr=[], assigned=[
            dict(pr_row(9, author=ME), isDraft=True),
            dict(pr_row(10, assignees=[ME]), isDraft=True)])
        self.assertEqual(sorted(rows), ["octo/app#10", "octo/app#9"])

    def test_a_requested_pr_of_ours_is_a_fix_and_not_marked(self):
        rows = self.proposed(rr=[pr_row(9, author=ME)])
        self.assertIn("mode=fix", rows["octo/app#9"])
        self.assertNotIn("requested", rows["octo/app#9"])


if __name__ == "__main__":
    unittest.main()
