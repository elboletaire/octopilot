import contextlib
import copy
import io
import unittest
from unittest import mock

from tests import fake
import scan

ME = "octo-user"
KEY = "octo/app#5"
REVIEWED = "1111111aaaa"
HEAD = "2222222bbbb"


class FakeBackend:
    name = "herdr"
    prefix = "herdr:"

    def target(self, it):
        return "w1"

    def wait_idle(self, target):
        return 0, ""


def pr_detail(slug, number, requested=True):
    """PR #5, which we reviewed at REVIEWED; its author re-requested a review."""
    return {"url": f"https://github.com/{slug}/pull/{number}", "title": "Fix it",
            "state": "OPEN", "isDraft": False, "headRefOid": HEAD,
            "headRefName": "feat/x",
            "reviews": [{"author": {"login": ME}, "state": "CHANGES_REQUESTED",
                         "submittedAt": "2026-11-10T10:00:00Z",
                         "commit": {"oid": REVIEWED}, "body": "nit"}],
            "reviewRequests": [{"login": ME}] if requested else []}


def approved_detail(slug, number, head=HEAD, requested=True):
    """PR #5, which we approved at REVIEWED; its head is `head`."""
    d = pr_detail(slug, number, requested=requested)
    d["headRefOid"] = head
    d["reviews"] = [{"author": {"login": ME}, "state": "APPROVED",
                     "submittedAt": "2026-11-10T10:00:00Z",
                     "commit": {"oid": REVIEWED}, "body": ""}]
    return d


def new_state():
    state = copy.deepcopy(scan.EMPTY)
    state["me"] = ME
    state["items"] = {KEY: {"mode": "comment", "pr": 5, "branch": "feat/x",
                            "session": "w1", "reviewed_sha": REVIEWED,
                            "review_rounds": 1}}
    return state


def rows(state):
    # Every read again: these tests change GitHub's answer between two scans.
    found, _, _, _ = scan.scan(state, read_all=True)
    return [(kind, k) for kind, k, _ in found]


class RerequestTest(unittest.TestCase):
    def test_a_scan_repeated_before_the_row_is_acted_on_still_returns_it(self):
        state = new_state()
        with fake.fake_world(pr_detail=pr_detail):
            self.assertEqual(rows(state), [("REVIEW", KEY)])
            self.assertEqual(rows(state), [("REVIEW", KEY)])

    def test_reboot_marks_the_head_done_and_mark_reviewed_settles_it(self):
        state = new_state()
        with fake.fake_world(pr_detail=pr_detail, backend_for=lambda s: FakeBackend()):
            self.assertEqual(rows(state), [("REVIEW", KEY)])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(scan.reboot(state, KEY), 0)
            self.assertEqual(state["items"][KEY]["rerequest_head"], HEAD)
            self.assertNotIn("pending_rerequest", state["items"][KEY])
            self.assertEqual(rows(state), [("BOOTING", KEY)])
            with contextlib.redirect_stdout(io.StringIO()):
                scan.dispatch("mark-reviewed", ["mark-reviewed", KEY, HEAD], state)
            self.assertEqual(rows(state), [("HOLD", KEY)])

    def test_a_request_withdrawn_before_reboot_drops_the_pending_head(self):
        state = new_state()
        asked = [True]
        with fake.fake_world(pr_detail=lambda slug, number:
                             pr_detail(slug, number, requested=asked[0])):
            self.assertEqual(rows(state), [("REVIEW", KEY)])
            self.assertEqual(state["items"][KEY]["pending_rerequest"], HEAD)
            asked[0] = False
            self.assertNotIn(("REVIEW", KEY), rows(state))
            self.assertNotIn("pending_rerequest", state["items"][KEY])
            self.assertNotIn("rerequest_head", state["items"][KEY])


class WaitingReviewTest(unittest.TestCase):
    """A follow-up review waits for a draft PR to turn ready, and past wind-down."""

    def scan(self, state, draft=False, wind_down=None, detail=pr_detail):
        with fake.fake_world(pr_detail=lambda slug, number:
                             dict(detail(slug, number), isDraft=draft)), \
                mock.patch.object(scan, "wind_down", return_value=wind_down):
            found, active, _, _ = scan.scan(state)
        return found[0][0], found[0][2], active

    def test_a_re_request_on_a_draft_waits_until_it_is_ready(self):
        state = new_state()
        kind, extra, active = self.scan(state, draft=True)
        self.assertEqual((kind, active), ("HOLD", 0))
        self.assertIn("hold=author -> draft: its review starts once it is ready", extra)
        self.assertNotIn("pending_rerequest", state["items"][KEY])
        self.assertEqual(self.scan(state)[0], "REVIEW")

    def test_a_draft_at_the_round_limit_does_not_need_the_user(self):
        state = new_state()
        state["items"][KEY]["review_rounds"] = 3
        self.assertEqual(self.scan(state, draft=True)[0], "HOLD")
        self.assertEqual(self.scan(state)[0], "CAPPED")

    def test_a_draft_re_requested_does_not_wake_a_card_held_by_the_user(self):
        state = new_state()
        state["items"][KEY]["hold"] = {"by": "you", "since": 1, "reason": "", "head": HEAD}
        self.scan(state, draft=True)
        self.assertIn("hold", state["items"][KEY])
        self.assertEqual(self.scan(state)[0], "REVIEW")

    def test_past_wind_down_the_review_starts_when_it_ends(self):
        for detail in (pr_detail, approved_detail):
            with self.subTest(detail=detail.__name__):
                state = new_state()
                kind, extra, active = self.scan(state, wind_down="yes", detail=detail)
                self.assertEqual((kind, active), ("HOLD", 0))
                self.assertIn("hold=wind-down -> review requested", extra)
                self.assertNotIn("pending_rerequest", state["items"][KEY])
                self.assertEqual(self.scan(state, wind_down="no", detail=detail)[0], "REVIEW")


def dismissed_detail(slug, number, head=HEAD, requested=True):
    """PR #5, whose approval by us at REVIEWED was dismissed."""
    d = approved_detail(slug, number, head=head, requested=requested)
    d["reviews"][0]["state"] = "DISMISSED"
    return d


class DismissedReviewTest(unittest.TestCase):
    def kinds(self, state, **kw):
        with fake.fake_world(pr_detail=lambda slug, number:
                             dismissed_detail(slug, number, **kw)):
            return [kind for kind, _ in rows(state)]

    def test_a_dismissed_approval_re_requested_wakes_a_review(self):
        self.assertEqual(self.kinds(new_state()), ["REVIEW"])
        self.assertEqual(self.kinds(new_state(), head=REVIEWED), ["REVIEW"])

    def test_a_dismissed_approval_is_not_done_and_waits_for_the_request(self):
        self.assertEqual(self.kinds(new_state(), requested=False), ["HOLD"])

    def test_an_older_approval_does_not_stand_in_for_the_dismissed_one(self):
        detail = dismissed_detail("octo/app", 5)
        detail["reviews"].insert(0, dict(detail["reviews"][0], state="APPROVED"))
        self.assertEqual(scan.own_decision(detail, ME), "DISMISSED")

    def test_the_new_round_starts_from_the_dismissed_review(self):
        self.assertEqual(scan.last_own_review(dismissed_detail("octo/app", 5), ME), REVIEWED)


class ApprovedRerequestTest(unittest.TestCase):
    def test_an_approval_then_new_commits_and_a_re_request_wakes_a_review(self):
        state = new_state()
        with fake.fake_world(pr_detail=lambda slug, number: approved_detail(slug, number),
                             backend_for=lambda s: FakeBackend()):
            found, active, _, _ = scan.scan(state)
            self.assertEqual([(kind, k) for kind, k, _ in found], [("REVIEW", KEY)])
            self.assertIn("re-requested", found[0][2])
            self.assertEqual(active, 1)
            self.assertEqual(state["items"][KEY]["pending_rerequest"], HEAD)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(scan.reboot(state, KEY), 0)
            self.assertEqual(rows(state), [("BOOTING", KEY)])
            with contextlib.redirect_stdout(io.StringIO()):
                scan.dispatch("mark-reviewed", ["mark-reviewed", KEY, HEAD], state)
            self.assertEqual(rows(state), [("DONE", KEY)])

    def test_new_commits_after_an_approval_without_a_re_request_are_done(self):
        state = new_state()
        with fake.fake_world(pr_detail=lambda slug, number:
                             approved_detail(slug, number, requested=False)):
            self.assertEqual(rows(state), [("DONE", KEY)])
            self.assertNotIn("pending_rerequest", state["items"][KEY])

    def test_a_re_request_on_the_approved_head_is_done(self):
        state = new_state()
        with fake.fake_world(pr_detail=lambda slug, number:
                             approved_detail(slug, number, head=REVIEWED)):
            self.assertEqual(rows(state), [("DONE", KEY)])

    def test_an_approval_re_requested_at_the_round_limit_is_capped(self):
        state = new_state()
        state["items"][KEY]["review_rounds"] = 3
        info = {}
        with fake.fake_world(pr_detail=lambda slug, number: approved_detail(slug, number)):
            found, _, _, _ = scan.scan(state, info=info)
        self.assertEqual(info["capped"], [(KEY, 3, "rerequest")])
        self.assertEqual(found[0][:2], ("CAPPED", KEY))
        self.assertIn("cap=rerequest", found[0][2])

    def test_a_re_request_withdrawn_after_the_row_is_done_again(self):
        state = new_state()
        asked = [True]
        with fake.fake_world(pr_detail=lambda slug, number:
                             approved_detail(slug, number, requested=asked[0])):
            self.assertEqual(rows(state), [("REVIEW", KEY)])
            asked[0] = False
            self.assertEqual(rows(state), [("DONE", KEY)])
            self.assertNotIn("pending_rerequest", state["items"][KEY])

    def test_an_approved_item_whose_review_is_running_is_working(self):
        state = new_state()
        live = {"w1": {"state": "running"}}
        with fake.fake_world(pr_detail=lambda slug, number: approved_detail(slug, number),
                             all_live=live):
            found, _, _, _ = scan.scan(state)
        self.assertEqual([(kind, k) for kind, k, _ in found], [("WORKING", KEY)])
        self.assertIn("reviewing (approved before)", found[0][2])


class CappedRerequestTest(unittest.TestCase):
    def capped_state(self):
        state = new_state()
        state["items"][KEY]["review_rounds"] = 3
        return state

    def test_a_capped_re_request_says_why_and_keeps_its_time_per_head(self):
        state = self.capped_state()
        info = {}
        with fake.fake_world(pr_detail=pr_detail):
            found, _, _, _ = scan.scan(state, info=info)
            self.assertEqual(info["capped"], [(KEY, 3, "rerequest")])
            asked = state["items"][KEY]["capped_rerequest"]
            self.assertEqual(asked["head"], HEAD)
            self.assertEqual(found[0][:2], ("CAPPED", KEY))
            self.assertIn(f"cap=rerequest asked={asked['at']}", found[0][2])
            self.assertIn("-> round limit reached: the author re-requested a review",
                          found[0][2])
            again = {}
            scan.scan(state, info=again)
            self.assertEqual(again["capped"], [])
            self.assertEqual(state["items"][KEY]["capped_rerequest"], asked)

    def test_reset_rounds_clears_the_capped_request_so_the_review_runs(self):
        state = self.capped_state()
        with fake.fake_world(pr_detail=pr_detail):
            self.assertEqual(rows(state), [("CAPPED", KEY)])
            self.assertIn("capped_rerequest", state["items"][KEY])
            with contextlib.redirect_stdout(io.StringIO()):
                scan.dispatch("reset-rounds", ["reset-rounds", KEY], state)
            self.assertNotIn("capped_rerequest", state["items"][KEY])
            self.assertEqual(rows(state), [("REVIEW", KEY)])

    def test_a_capped_fix_says_which_head_it_did_not_review(self):
        state = self.capped_state()
        state["items"][KEY]["mode"] = "fix"
        with fake.fake_world(pr_detail=pr_detail):
            found, _, _, _ = scan.scan(state)
        self.assertEqual(found[0][:2], ("CAPPED", KEY))
        self.assertIn(f"head={HEAD[:7]} rounds=3/3 cap=push", found[0][2])
        self.assertIn(f"-> round limit reached: head {HEAD[:7]} not reviewed",
                      found[0][2])

    def test_a_capped_agent_says_it_stopped_after_its_last_round(self):
        state = self.capped_state()
        state["items"][KEY].update(mode="fix", driver="agent", capped_at=1)
        with fake.fake_world(pr_detail=pr_detail):
            found, _, _, _ = scan.scan(state)
        self.assertEqual(found[0][:2], ("CAPPED", KEY))
        self.assertIn("rounds=3/3 cap=agent", found[0][2])
        self.assertIn("-> round limit reached: the agent stopped after its last round",
                      found[0][2])
