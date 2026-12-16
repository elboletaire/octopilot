"""The merge state GitHub reports on a fix PR (rebase_need) and the REBASE row
the scan takes from it. The detail is faked, so nothing reaches GitHub."""
import copy
import unittest
from unittest import mock

from tests import fake
import scan

ME = "octo-user"
KEY = "octo/app#5"
HEAD = "2222222bbbb"


def detail(merge="CLEAN", mergeable="MERGEABLE", decision="APPROVED", checks=()):
    return {"url": "https://github.com/octo/app/pull/5", "title": "Fix it",
            "state": "OPEN", "isDraft": False, "headRefOid": HEAD,
            "headRefName": "feat/x", "statusCheckRollup": list(checks),
            "reviews": [], "comments": [], "reviewRequests": [],
            "reviewDecision": decision, "mergeable": mergeable,
            "mergeStateStatus": merge}


def fix_item(**extra):
    item = {"mode": "fix", "pr": 5, "branch": "feat/x", "session": "w1",
            "reviewed_sha": HEAD, "review_rounds": 1}
    item.update(extra)
    return item


def scan_active(details, item, live=None):
    """(rows, active) of one fix item: its (kind, extra) rows and the slots used."""
    state = copy.deepcopy(scan.EMPTY)
    state["me"] = ME
    state["items"] = {KEY: item}
    with fake.fake_world(pr_detail=lambda slug, number: details[number],
                         all_live=live or {}):
        found, active, _, _ = scan.scan(state)
    return [(kind, text) for kind, k, text in found if k == KEY], active


class RebaseNeedTest(unittest.TestCase):
    def test_conflicting_is_conflict(self):
        self.assertEqual(scan.rebase_need(detail("DIRTY", "CONFLICTING")), "conflict")

    def test_dirty_alone_is_conflict(self):
        self.assertEqual(scan.rebase_need(detail("DIRTY", "UNKNOWN")), "conflict")

    def test_behind_is_behind(self):
        self.assertEqual(scan.rebase_need(detail("BEHIND")), "behind")

    def test_blocked_hides_behind_and_needs_nothing(self):
        self.assertIsNone(scan.rebase_need(detail("BLOCKED")))

    def test_unknown_and_missing_detail_need_nothing(self):
        self.assertIsNone(scan.rebase_need(detail("UNKNOWN", "UNKNOWN")))
        self.assertIsNone(scan.rebase_need(None))

    def test_clean_needs_nothing(self):
        self.assertIsNone(scan.rebase_need(detail("CLEAN")))


class RebaseTriedTest(unittest.TestCase):
    def test_no_marker_is_not_tried(self):
        self.assertFalse(scan.rebase_tried(fix_item(), HEAD))

    def test_marker_on_this_head_is_tried(self):
        it = fix_item(rebase={"at": 1, "by": "engine", "head": HEAD[:7]})
        self.assertTrue(scan.rebase_tried(it, HEAD))

    def test_marker_on_an_older_head_is_not_tried(self):
        it = fix_item(rebase={"at": 1, "by": "engine", "head": "3333333"})
        self.assertFalse(scan.rebase_tried(it, HEAD))


class RebaseRowsTest(unittest.TestCase):
    def test_approved_conflicting_with_checks_passing_is_a_rebase_row(self):
        rows, active = scan_active({5: detail("DIRTY", "CONFLICTING", checks=[
            {"conclusion": "SUCCESS", "name": "test"}])}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["REBASE"])
        self.assertIn("rebase=conflict", rows[0][1])
        self.assertIn("-> conflicts with its base: octopilot rebases it", rows[0][1])
        self.assertEqual(active, 1)

    def test_rebase_auto_off_is_ready_with_a_note(self):
        with mock.patch.object(scan, "REBASE_AUTO", False):
            rows, _ = scan_active({5: detail("BEHIND")}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["READY"])
        self.assertIn("rebase=behind", rows[0][1])
        self.assertIn("-> needs a rebase: behind its base", rows[0][1])

    def test_a_rebase_already_sent_for_this_head_is_ready(self):
        item = fix_item(rebase={"at": 1, "by": "engine", "head": HEAD[:7]})
        rows, _ = scan_active({5: detail("BEHIND")}, item)
        self.assertEqual([kind for kind, _ in rows], ["READY"])
        self.assertIn("-> needs a rebase", rows[0][1])

    def test_a_running_agent_keeps_the_row_ready(self):
        # Its own loop may be rebasing past the same conflict: the engine waits.
        rows, active = scan_active({5: detail("DIRTY", "CONFLICTING", checks=[
            {"conclusion": "SUCCESS", "name": "test"}])}, fix_item(),
            live={"w1": {"state": "running"}})
        self.assertEqual([kind for kind, _ in rows], ["READY"])
        self.assertIn("-> needs a rebase: conflicts with its base", rows[0][1])

    def test_review_owed_is_held_with_the_field(self):
        rows, active = scan_active({5: detail("DIRTY", "CONFLICTING",
                                              decision="REVIEW_REQUIRED")},
                                   fix_item())
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("rebase=conflict", rows[0][1])
        self.assertEqual(active, 0)

    def test_failing_checks_are_ready_ci_red_with_the_field(self):
        d = detail("DIRTY", "CONFLICTING", checks=[{"conclusion": "FAILURE",
                                                    "name": "test"}])
        rows, _ = scan_active({5: d}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["READY"])
        self.assertIn("rebase=conflict", rows[0][1])
        self.assertIn("ci=red", rows[0][1])

    def test_comment_mode_gets_no_field(self):
        item = fix_item(mode="comment")
        rows, _ = scan_active({5: detail("DIRTY", "CONFLICTING")}, item)
        self.assertNotIn("rebase=", " ".join(text for _, text in rows))

    def test_a_stack_takes_the_need_from_its_bottom_layer(self):
        top_head = "4444444dddd"
        stacked = fix_item(reviewed_sha=top_head, stack=[
            {"pr": 5, "branch": "feat/x"}, {"pr": 6, "branch": "feat/top"}])
        top = detail("CLEAN")
        top["headRefOid"] = top_head
        details = {5: detail("DIRTY", "CONFLICTING"), 6: top}
        rows, _ = scan_active(details, stacked)
        self.assertEqual([kind for kind, _ in rows], ["REBASE"])
        self.assertIn("rebase=conflict", rows[0][1])
        self.assertIn(f"head={HEAD[:7]}", rows[0][1])


if __name__ == "__main__":
    unittest.main()
