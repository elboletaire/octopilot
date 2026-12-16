"""Which posts count as feedback: the agent's own posts, signed with the
contributing skill's lines or as thread replies from the user's account, do
not; anyone else's, or an unsigned hand-written comment, does."""
import copy
import unittest
from unittest import mock

from tests import fake
import scan

ME = "octo-user"
OTHER = "reviewer"
KEY = "octo/app#5"
HEAD = "2222222bbbb"
T0 = "2026-11-10T10:00:00Z"
T1 = "2026-11-11T10:00:00Z"
SIGNED_ME = "This is Claude Opus, working from octo-user's account. Fixed it."
SIGNED_ME_CURLY = "This is Claude Opus, working from octo-user’s account. Fixed it."
SPEAKING_ME = "This is Claude speaking on behalf of octo-user. Done."


def review(login, body, state="COMMENTED", at=T1):
    return {"author": {"login": login}, "state": state, "submittedAt": at,
            "commit": {"oid": HEAD}, "body": body}


def comment(login, body, at=T1):
    return {"author": {"login": login}, "createdAt": at, "body": body}


def detail(reviews=(), comments=()):
    return {"url": "https://github.com/octo/app/pull/5", "title": "Fix it",
            "state": "OPEN", "isDraft": False, "headRefOid": HEAD,
            "headRefName": "feat/x", "statusCheckRollup": [],
            "reviews": list(reviews), "comments": list(comments),
            "reviewRequests": [], "reviewDecision": None}


def fix_item(**extra):
    item = {"mode": "fix", "pr": 5, "branch": "feat/x", "session": "w1",
            "reviewed_sha": HEAD, "review_rounds": 1, "feedback_seen": T0}
    item.update(extra)
    return item


def feedback_rows(d, item):
    """The FEEDBACK row texts of one fix item whose PR is `d`."""
    state = copy.deepcopy(scan.EMPTY)
    state["me"] = ME
    state["items"] = {KEY: item}
    with fake.fake_world(pr_detail=lambda slug, number: d):
        found, _, _, _ = scan.scan(state)
    return [text for kind, k, text in found if k == KEY and kind == "FEEDBACK"]


class NewFeedbackTest(unittest.TestCase):
    def feedback(self, d):
        return scan.new_feedback(d, T0, ME)

    def test_signed_working_from_me_is_not_feedback(self):
        self.assertEqual(self.feedback(detail(reviews=[review(ME, SIGNED_ME)])), [])

    def test_curly_apostrophe_signature_is_not_feedback(self):
        self.assertEqual(
            self.feedback(detail(comments=[comment(ME, SIGNED_ME_CURLY)])), [])

    def test_signed_speaking_on_behalf_of_me_is_not_feedback(self):
        self.assertEqual(
            self.feedback(detail(comments=[comment(ME, SPEAKING_ME)])), [])

    def test_unsigned_comment_by_me_counts(self):
        out = self.feedback(detail(comments=[comment(ME, "Also check the docs")]))
        self.assertEqual([who for who, *_ in out], [ME])

    def test_agent_signed_review_by_a_reviewer_counts(self):
        out = self.feedback(detail(reviews=[review(
            OTHER, "This is Claude speaking on behalf of reviewer.", "APPROVED")]))
        self.assertEqual([who for who, *_ in out], [OTHER])

    def test_comment_by_reviewer_signed_for_me_counts(self):
        out = self.feedback(detail(comments=[
            comment(OTHER, "This is Claude, working from octo-user's account.")]))
        self.assertEqual([who for who, *_ in out], [OTHER])

    def test_legacy_marker_is_still_ignored(self):
        self.assertEqual(self.feedback(detail(comments=[
            comment(OTHER, "a note, controlled by elboletaire")])), [])

    def test_github_actions_is_ignored(self):
        self.assertEqual(
            self.feedback(detail(reviews=[review("github-actions", "lint")])), [])

    def test_at_or_before_since_is_ignored(self):
        self.assertEqual(
            self.feedback(detail(comments=[comment(OTHER, "fix", at=T0)])), [])


class ThreadReplyTest(unittest.TestCase):
    """An empty-body COMMENTED review whose inline comments are the replies."""

    def feedback(self, replies):
        d = detail(reviews=[review(ME, "", at=T1)])
        with mock.patch("scan.pr_review_comments", return_value=replies):
            return scan.new_feedback(d, T0, ME)

    def reply(self, login, body, in_reply_to=12):
        return {"user": {"login": login}, "body": body, "created_at": T1,
                "in_reply_to_id": in_reply_to}

    def test_my_unsigned_thread_reply_is_not_feedback(self):
        self.assertEqual(self.feedback([self.reply(ME, "Done.")]), [])

    def test_my_unsigned_fresh_comment_counts(self):
        out = self.feedback([self.reply(ME, "Please also rename it.", None)])
        self.assertEqual([who for who, *_ in out], [ME])

    def test_a_reviewers_thread_reply_counts(self):
        out = self.feedback([self.reply(OTHER, "Not yet.")])
        self.assertEqual([who for who, *_ in out], [ME])


class ScanFeedbackTest(unittest.TestCase):
    def test_signed_comment_of_mine_is_not_a_feedback_row(self):
        d = detail(comments=[comment(ME, SIGNED_ME)])
        self.assertEqual(feedback_rows(d, fix_item()), [])

    def test_unsigned_reviewer_comment_is_a_feedback_row_since_it(self):
        d = detail(comments=[comment(OTHER, "Please rename it.")])
        rows = feedback_rows(d, fix_item())
        self.assertEqual(len(rows), 1)
        self.assertIn(f"since={T1} {OTHER} comment", rows[0])


if __name__ == "__main__":
    unittest.main()
