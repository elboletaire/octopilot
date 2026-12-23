"""A fix PR waiting on someone else's review: DONE `waiting on review` or
`waiting on re-review` (no slot), READY once the review is in, or READY
`re-review overdue` once the re-review has waited RE_REVIEW_QUIET_HOURS."""
import copy
import time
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


def review(login, state, at=T0):
    return {"author": {"login": login}, "state": state, "submittedAt": at,
            "commit": {"oid": HEAD}, "body": "nit"}


def detail(decision=None, requests=(), reviews=()):
    return {"url": "https://github.com/octo/app/pull/5", "title": "Fix it",
            "state": "OPEN", "isDraft": False, "headRefOid": HEAD,
            "headRefName": "feat/x", "statusCheckRollup": [],
            "reviews": list(reviews), "comments": [],
            "reviewRequests": [{"login": who} for who in requests],
            "reviewDecision": decision}


class ReviewWaitTest(unittest.TestCase):
    def test_review_required_and_asked_of_others_is_a_wait(self):
        self.assertEqual(scan.review_wait(detail("REVIEW_REQUIRED", [OTHER]), ME),
                         "waiting on review")

    def test_review_required_and_asked_of_me_alone_is_not_a_wait(self):
        self.assertIsNone(scan.review_wait(detail("REVIEW_REQUIRED", [ME]), ME))

    def test_approved_is_not_a_wait(self):
        self.assertIsNone(scan.review_wait(detail("APPROVED"), ME))

    def test_approved_but_still_asked_of_another_names_them(self):
        self.assertEqual(scan.review_wait(detail("APPROVED", [OTHER]), ME),
                         "waiting on review (reviewer)")

    def test_approved_and_asked_of_me_alone_is_not_a_wait(self):
        self.assertIsNone(scan.review_wait(detail("APPROVED", [ME]), ME))

    def test_approved_names_a_user_and_a_team_request(self):
        d = detail("APPROVED", [OTHER])
        d["reviewRequests"].append({"name": "backend"})
        self.assertEqual(scan.review_wait(d, ME),
                         "waiting on review (reviewer, backend)")

    def test_changes_requested_by_another_is_a_re_review_wait(self):
        d = detail("CHANGES_REQUESTED", reviews=[review(OTHER, "CHANGES_REQUESTED")])
        self.assertEqual(scan.review_wait(d, ME), "waiting on re-review")

    def test_changes_requested_by_me_alone_is_not_a_wait(self):
        d = detail("CHANGES_REQUESTED", reviews=[review(ME, "CHANGES_REQUESTED")])
        self.assertIsNone(scan.review_wait(d, ME))

    def test_without_a_decision_only_others_requests_wait(self):
        self.assertEqual(scan.review_wait(detail(None, [OTHER]), ME), "waiting on review")
        self.assertIsNone(scan.review_wait(detail(None, [ME]), ME))

    def test_each_author_latest_review_is_the_one_that_counts(self):
        d = detail("CHANGES_REQUESTED", reviews=[
            review(OTHER, "CHANGES_REQUESTED", T0), review(OTHER, "APPROVED", T1)])
        self.assertEqual(scan.review_blocks(d, ME), [])
        d = detail("CHANGES_REQUESTED", reviews=[
            review(OTHER, "CHANGES_REQUESTED", T0), review("third", "CHANGES_REQUESTED", T1)])
        self.assertEqual([r["author"]["login"] for r in scan.review_blocks(d, ME)],
                         [OTHER, "third"])

    def test_rereview_clock_starts_at_the_first_scan_that_sees_it(self):
        it = {}
        start = 1_000_000
        with mock.patch("scan.time.time", return_value=start):
            self.assertIsNone(scan.rereview_hours(it, HEAD, T0))
        with mock.patch("scan.time.time", return_value=start + 3 * 3600):
            self.assertIsNone(scan.rereview_hours(it, HEAD, T0))
        with mock.patch("scan.time.time", return_value=start + 5 * 3600):
            self.assertAlmostEqual(scan.rereview_hours(it, HEAD, T0), 5)

    def test_a_new_head_or_review_restarts_the_clock(self):
        it = {}
        with mock.patch("scan.time.time", return_value=1_000_000):
            scan.rereview_hours(it, HEAD, T0)
        with mock.patch("scan.time.time", return_value=1_000_000 + 9 * 3600):
            self.assertIsNone(scan.rereview_hours(it, "3333333ccc", T0))
            self.assertIsNone(scan.rereview_hours(it, "3333333ccc", T1))


def fix_item(**extra):
    item = {"mode": "fix", "pr": 5, "branch": "feat/x", "session": "w1",
            "reviewed_sha": HEAD, "review_rounds": 1}
    item.update(extra)
    return item


def scan_rows(details, item):
    """The (kind, detail) rows of one fix item, with PR `number` at details[number]."""
    return scan_active(details, item)[0]


def scan_active(details, item):
    """(rows, active) of one fix item: its (kind, detail) rows and the slots used."""
    state = copy.deepcopy(scan.EMPTY)
    state["me"] = ME
    state["items"] = {KEY: item}
    with fake.fake_world(pr_detail=lambda slug, number: details[number]):
        found, active, _, _ = scan.scan(state)
    return [(kind, text) for kind, k, text in found if k == KEY], active


def failing_ci(d):
    d["statusCheckRollup"] = [{"conclusion": "FAILURE", "name": "test"}]
    return d


class ReviewWaitRowsTest(unittest.TestCase):
    def test_review_owed_by_someone_else_is_held_for_the_reviewer(self):
        rows, active = scan_active({5: detail("REVIEW_REQUIRED", [OTHER])}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("hold=reviewer -> waiting on review", rows[0][1])
        self.assertEqual(active, 0)

    def test_approved_is_ready_to_merge(self):
        rows = scan_rows({5: detail("APPROVED")}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["READY"])
        self.assertIn("-> you merge", rows[0][1])

    def test_approved_with_a_reviewer_still_asked_is_held_for_them(self):
        rows, active = scan_active({5: detail("APPROVED", [OTHER])}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("hold=reviewer -> waiting on review (reviewer)", rows[0][1])
        self.assertEqual(active, 0)

    def test_approved_behind_with_a_reviewer_asked_is_not_rebased(self):
        d = detail("APPROVED", [OTHER])
        d["mergeStateStatus"] = "BEHIND"
        d["mergeable"] = "MERGEABLE"
        rows, active = scan_active({5: d}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("waiting on review (reviewer)", rows[0][1])
        self.assertEqual(active, 0)

    def test_a_draft_or_red_ci_still_wins_over_an_asked_reviewer(self):
        d = detail("APPROVED", [OTHER])
        d["isDraft"] = True
        rows = scan_rows({5: d}, fix_item())
        self.assertIn("hold=author -> draft", rows[0][1])
        rows = scan_rows({5: failing_ci(detail("APPROVED", [OTHER]))}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["READY"])
        self.assertIn("ci=red", rows[0][1])

    def test_review_asked_of_me_alone_is_ready(self):
        rows = scan_rows({5: detail("REVIEW_REQUIRED", [ME])}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["READY"])

    def test_changes_requested_and_addressed_is_held_for_the_re_review(self):
        d = detail("CHANGES_REQUESTED", reviews=[review(OTHER, "CHANGES_REQUESTED")])
        rows, active = scan_active({5: d}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("hold=reviewer -> waiting on re-review", rows[0][1])
        self.assertEqual(active, 0)

    def test_a_re_review_waiting_past_the_quiet_hours_is_overdue(self):
        d = detail("CHANGES_REQUESTED", reviews=[review(OTHER, "CHANGES_REQUESTED")])
        item = fix_item(rereview_wait={"head": HEAD, "review": T0,
                                       "at": int(time.time()) - 5 * 3600})
        rows = scan_rows({5: d}, item)
        self.assertEqual([kind for kind, _ in rows], ["READY"])
        self.assertIn("wait=overdue -> re-review overdue (5h)", rows[0][1])

    def test_a_fresh_re_review_wait_is_still_held_for_the_reviewer(self):
        d = detail("CHANGES_REQUESTED", reviews=[review(OTHER, "CHANGES_REQUESTED")])
        item = fix_item(rereview_wait={"head": HEAD, "review": T0,
                                       "at": int(time.time()) - 60})
        rows = scan_rows({5: d}, item)
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])

    def test_on_a_stack_the_bottom_layer_decides(self):
        stacked = fix_item(pr=6, stack=[{"pr": 5, "branch": "feat/x"},
                                        {"pr": 6, "branch": "feat/top"}])
        waiting = {5: detail("REVIEW_REQUIRED", [OTHER]),
                   6: detail("APPROVED")}
        rows = scan_rows(waiting, stacked)
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        approved_bottom = {5: detail("APPROVED"),
                           6: detail("REVIEW_REQUIRED", [OTHER])}
        rows = scan_rows(approved_bottom, stacked)
        self.assertEqual([kind for kind, _ in rows], ["READY"])


class ReviewedHeadOrderTest(unittest.TestCase):
    """The reviewed fix PR's rows, first match wins: draft, CI red, overdue
    re-review, review still owed, then yours to merge."""

    def test_a_draft_is_held_for_its_author_whatever_the_ci(self):
        d = failing_ci(detail("REVIEW_REQUIRED", [OTHER]))
        d["isDraft"] = True
        rows, active = scan_active({5: d}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("hold=author -> draft", rows[0][1])
        self.assertEqual(active, 0)

    def test_failing_ci_is_ready_as_ci_red_and_keeps_its_slot(self):
        rows, active = scan_active({5: failing_ci(detail("APPROVED"))}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["READY"])
        self.assertIn("ci=red", rows[0][1])
        self.assertEqual(active, 1)

    def test_failing_ci_beats_an_overdue_re_review(self):
        d = failing_ci(detail("CHANGES_REQUESTED",
                              reviews=[review(OTHER, "CHANGES_REQUESTED")]))
        item = fix_item(rereview_wait={"head": HEAD, "review": T0,
                                       "at": int(time.time()) - 5 * 3600})
        rows = scan_rows({5: d}, item)
        self.assertEqual([kind for kind, _ in rows], ["READY"])
        self.assertIn("ci=red", rows[0][1])

    def test_an_overdue_re_review_is_still_ready(self):
        d = detail("CHANGES_REQUESTED", reviews=[review(OTHER, "CHANGES_REQUESTED")])
        item = fix_item(rereview_wait={"head": HEAD, "review": T0,
                                       "at": int(time.time()) - 5 * 3600})
        rows = scan_rows({5: d}, item)
        self.assertIn("re-review overdue", rows[0][1])

    def test_a_draft_clock_still_runs_for_the_overdue_re_review(self):
        d = detail("CHANGES_REQUESTED", reviews=[review(OTHER, "CHANGES_REQUESTED")])
        d["isDraft"] = True
        item = fix_item()
        with mock.patch("scan.time.time", return_value=1_000_000):
            scan_rows({5: d}, item)
        self.assertEqual(item["rereview_wait"]["at"], 1_000_000)

    def test_approved_and_green_is_yours_to_merge_and_keeps_its_slot(self):
        rows, active = scan_active({5: detail("APPROVED")}, fix_item())
        self.assertEqual([kind for kind, _ in rows], ["READY"])
        self.assertIn("-> you merge", rows[0][1])
        self.assertEqual(active, 1)


REVIEWED = "1111111aaaa"


def comment_item(**extra):
    item = {"mode": "comment", "pr": 5, "branch": "feat/x", "session": "w1",
            "reviewed_sha": HEAD, "review_rounds": 1}
    item.update(extra)
    return item


class CommentRowsTest(unittest.TestCase):
    """A PR of someone else's: what waits on the author is HOLD, what is
    finished is DONE."""

    def test_a_posted_review_is_held_for_the_author(self):
        rows, active = scan_active({5: detail()}, comment_item())
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("hold=author -> waiting on author", rows[0][1])
        self.assertEqual(active, 0)

    def test_an_acknowledged_push_is_held_for_the_re_request(self):
        rows, active = scan_active({5: detail()},
                                   comment_item(reviewed_sha=REVIEWED,
                                                push_acked=HEAD))
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("hold=author -> new commits acknowledged -> "
                      "waiting on re-request", rows[0][1])
        self.assertEqual(active, 0)

    def test_a_review_you_approved_is_finished(self):
        mine = {"author": {"login": ME}, "state": "APPROVED",
                "submittedAt": T0, "commit": {"oid": HEAD}, "body": ""}
        rows, active = scan_active({5: detail(reviews=[mine])}, comment_item())
        self.assertEqual([kind for kind, _ in rows], ["DONE"])
        self.assertIn("approved by you", rows[0][1])
        self.assertEqual(active, 0)


TOP = "3333333ccc"
TOP_PUSHED = "5555555eee"
STACK = [{"pr": 5, "branch": "feat/x"}, {"pr": 6, "branch": "feat/y"}]
STACK_TOKEN = HEAD[:7] + "+" + TOP[:7]


def own(state, sha, at=T0):
    return {"author": {"login": ME}, "state": state, "submittedAt": at,
            "commit": {"oid": sha}, "body": "nit"}


def layer(head, reviews=(), requests=()):
    d = detail(reviews=reviews, requests=requests)
    d["headRefOid"] = head
    return d


def stack_scan(details, item):
    """(rows for KEY, active, the item after the scan) with per-PR `details`."""
    state = copy.deepcopy(scan.EMPTY)
    state["me"] = ME
    state["items"] = {KEY: item}
    with fake.fake_world(pr_detail=lambda slug, number: details[number]):
        found, active, _, _ = scan.scan(state)
    rows = [(kind, text) for kind, k, text in found if k == KEY]
    return rows, active, state["items"][KEY]


class CommentStackRowsTest(unittest.TestCase):
    """A review-only stack: a request, a push or an approval on any layer counts."""

    def stack_item(self, **extra):
        return comment_item(pr=5, stack=STACK, **extra)

    def test_a_re_request_on_the_top_layer_wakes_the_review(self):
        details = {5: layer(HEAD, reviews=[own("CHANGES_REQUESTED", HEAD)]),
                   6: layer(TOP, reviews=[own("CHANGES_REQUESTED", TOP)],
                            requests=[ME])}
        rows, active, item = stack_scan(details, self.stack_item())
        self.assertEqual([kind for kind, _ in rows], ["REVIEW"])
        self.assertIn("re-requested on #6", rows[0][1])
        self.assertIn(f"head={STACK_TOKEN}", rows[0][1])
        self.assertEqual(item["pending_rerequest"], STACK_TOKEN)
        self.assertEqual(active, 1)

    def test_a_re_request_already_handled_at_this_token_holds(self):
        details = {5: layer(HEAD, reviews=[own("CHANGES_REQUESTED", HEAD)]),
                   6: layer(TOP, reviews=[own("CHANGES_REQUESTED", TOP)],
                            requests=[ME])}
        item = self.stack_item(rerequest_head=STACK_TOKEN)
        rows, active, _ = stack_scan(details, item)
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertEqual(active, 0)

    def test_a_draft_layer_gets_its_round_when_it_turns_ready(self):
        details = {5: layer(HEAD, reviews=[own("CHANGES_REQUESTED", HEAD)], requests=[ME]),
                   6: dict(layer(TOP, requests=[ME]), isDraft=True)}
        item = self.stack_item(new_layers=[6])
        rows, _, item = stack_scan(details, item)
        self.assertEqual([kind for kind, _ in rows], ["REVIEW"])
        self.assertNotIn("#6", rows[0][1])
        # The round has run on the bottom; the draft is still owed its own.
        item["rerequest_head"] = item.pop("pending_rerequest")
        rows, _, item = stack_scan(details, item)
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("draft: its review starts once it is ready", rows[0][1])
        details[6]["isDraft"] = False
        rows, _, item = stack_scan(details, item)
        self.assertEqual([kind for kind, _ in rows], ["REVIEW"])
        self.assertIn("new layer #6", rows[0][1])

    def test_a_top_push_past_our_review_is_pushed_once_quiet(self):
        details = {5: layer(HEAD, reviews=[own("CHANGES_REQUESTED", HEAD)]),
                   6: layer(TOP_PUSHED, reviews=[own("CHANGES_REQUESTED", TOP)])}
        item = self.stack_item(head_seen=f"{HEAD[:7]}+{TOP_PUSHED[:7]}",
                               head_seen_at=1_000_000)
        rows, _, _ = stack_scan(details, item)
        self.assertEqual([kind for kind, _ in rows], ["PUSHED"])
        self.assertIn(f"head={HEAD[:7]}+{TOP_PUSHED[:7]}", rows[0][1])
        self.assertIn("hold=author -> waiting on re-request: pushed since our review", rows[0][1])

    def test_an_approved_upper_layer_that_moved_is_not_pushed(self):
        details = {5: layer(HEAD, reviews=[own("CHANGES_REQUESTED", HEAD)]),
                   6: layer(TOP_PUSHED, reviews=[own("APPROVED", TOP)])}
        item = self.stack_item(head_seen=f"{HEAD[:7]}+{TOP_PUSHED[:7]}",
                               head_seen_at=1_000_000)
        rows, _, _ = stack_scan(details, item)
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("waiting on author (not yours to merge)", rows[0][1])

    def test_an_approved_bottom_layer_that_moved_is_not_pushed(self):
        moved = "7777777fff"
        details = {5: layer(moved, reviews=[own("APPROVED", HEAD)]),
                   6: layer(TOP, reviews=[own("CHANGES_REQUESTED", TOP)])}
        item = self.stack_item(head_seen=f"{moved[:7]}+{TOP[:7]}",
                               head_seen_at=1_000_000)
        rows, _, _ = stack_scan(details, item)
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("waiting on author (not yours to merge)", rows[0][1])

    def test_a_fresh_top_push_is_held_for_the_author(self):
        details = {5: layer(HEAD, reviews=[own("CHANGES_REQUESTED", HEAD)]),
                   6: layer(TOP_PUSHED, reviews=[own("CHANGES_REQUESTED", TOP)])}
        item = self.stack_item(head_seen=f"{HEAD[:7]}+{TOP_PUSHED[:7]}",
                               head_seen_at=int(time.time()))
        rows, _, _ = stack_scan(details, item)
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("waiting on author (new commits", rows[0][1])

    def test_an_acknowledged_top_push_is_held_for_the_re_request(self):
        details = {5: layer(HEAD, reviews=[own("CHANGES_REQUESTED", HEAD)]),
                   6: layer(TOP_PUSHED, reviews=[own("CHANGES_REQUESTED", TOP)])}
        item = self.stack_item(push_acked=f"{HEAD[:7]}+{TOP_PUSHED[:7]}")
        rows, _, _ = stack_scan(details, item)
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("new commits acknowledged -> waiting on re-request", rows[0][1])

    def test_a_re_request_after_new_commits_on_an_approved_top_wakes_a_review(self):
        details = {5: layer(HEAD, reviews=[own("APPROVED", HEAD)]),
                   6: layer(TOP_PUSHED, reviews=[own("APPROVED", TOP)], requests=[ME])}
        rows, active, item = stack_scan(details, self.stack_item())
        self.assertEqual([kind for kind, _ in rows], ["REVIEW"])
        self.assertIn("re-requested on #6", rows[0][1])
        self.assertIn(f"head={HEAD[:7]}+{TOP_PUSHED[:7]}", rows[0][1])
        self.assertEqual(item["pending_rerequest"], f"{HEAD[:7]}+{TOP_PUSHED[:7]}")
        self.assertEqual(active, 1)

    def test_a_re_request_without_new_commits_on_an_approved_stack_is_done(self):
        details = {5: layer(HEAD, reviews=[own("APPROVED", HEAD)]),
                   6: layer(TOP, reviews=[own("APPROVED", TOP)], requests=[ME])}
        rows, active, _ = stack_scan(details, self.stack_item())
        self.assertEqual([kind for kind, _ in rows], ["DONE"])
        self.assertEqual(active, 0)

    def test_an_approved_bottom_re_requested_without_moving_waits_on_the_top(self):
        details = {5: layer(HEAD, reviews=[own("APPROVED", HEAD)], requests=[ME]),
                   6: layer(TOP, reviews=[own("CHANGES_REQUESTED", TOP)])}
        rows, _, _ = stack_scan(details, self.stack_item())
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("waiting on author (not yours to merge)", rows[0][1])

    def test_a_stack_with_an_unapproved_top_is_not_done(self):
        details = {5: layer(HEAD, reviews=[own("APPROVED", HEAD)]),
                   6: layer(TOP, reviews=[own("CHANGES_REQUESTED", TOP)])}
        rows, _, _ = stack_scan(details, self.stack_item())
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertIn("waiting on author", rows[0][1])

    def test_a_stack_approved_on_every_layer_is_done(self):
        details = {5: layer(HEAD, reviews=[own("APPROVED", HEAD)]),
                   6: layer(TOP, reviews=[own("APPROVED", TOP)])}
        rows, active, _ = stack_scan(details, self.stack_item())
        self.assertEqual([kind for kind, _ in rows], ["DONE"])
        self.assertEqual(active, 0)

    def test_ack_push_stores_the_token_of_the_stack(self):
        details = {5: layer(HEAD), 6: layer(TOP)}
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = ME
        state["items"] = {KEY: self.stack_item()}
        with fake.fake_world(pr_detail=lambda slug, number: details[number]):
            r = scan.ack_push(state, KEY)
        self.assertTrue(r["ok"])
        self.assertEqual(state["items"][KEY]["push_acked"], STACK_TOKEN)

    def test_ack_names_the_whole_token_of_a_stack(self):
        details = {5: layer(HEAD), 6: layer(TOP)}
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = ME
        state["items"] = {KEY: self.stack_item()}
        with fake.fake_world(pr_detail=lambda slug, number: details[number]):
            r = scan.ack_item(state, KEY)
        self.assertEqual(r["msg"], f"{KEY} push_acked={STACK_TOKEN}")


if __name__ == "__main__":
    unittest.main()
