"""Read ages: what a scan reads again and what it keeps, the back-off while GitHub
refuses reads, and the kicks the dashboard turns into --fresh and --all."""
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from tests import fake
import dashboard
import scan

ME = "octo-user"
K = "octo/app#5"
K2 = "octo/app#6"
HEAD = "2222222bbbb"
NOW = 1_000_000
RESET = 1893456000
REFUSED = ("HTTP/2.0 403 Forbidden\nx-ratelimit-remaining: 0\n"
           f"x-ratelimit-reset: {RESET}\n\n{{}}")
ALLOWED = REFUSED.replace("remaining: 0", "remaining: 4999")


def detail(number):
    return {"url": f"https://github.com/octo/app/pull/{number}", "title": "Fix it",
            "state": "OPEN", "isDraft": False, "headRefOid": HEAD,
            "headRefName": f"feat/{number}", "statusCheckRollup": [], "reviews": [],
            "comments": [], "reviewRequests": [], "reviewDecision": None}


def state_with_two_prs():
    state = copy.deepcopy(scan.EMPTY)
    state["me"] = ME
    state["items"] = {
        K: {"mode": "fix", "pr": 5, "branch": "feat/5", "session": "w5",
            "review_rounds": 0, "reviewed_sha": HEAD},
        K2: {"mode": "fix", "pr": 6, "branch": "feat/6", "session": "w6",
             "review_rounds": 0, "reviewed_sha": HEAD}}
    return state


def at(when):
    return mock.patch.object(scan.time, "time", return_value=when)


class ReadAgeTest(unittest.TestCase):
    def test_a_scan_within_the_ages_reads_nothing_and_marks_nothing(self):
        state = state_with_two_prs()
        with fake.fake_world(pr_detail=lambda slug, number: detail(number)) as world:
            with at(NOW):
                scan.scan(state)
            details, lists = len(world.named("pr_detail")), len(world.named("org_issues"))
            with at(NOW + 50):
                rows, _, _, _ = scan.scan(state)
            self.assertEqual(len(world.named("pr_detail")), details)
            self.assertEqual(len(world.named("org_issues")), lists)
        self.assertEqual({(kind, k) for kind, k, _ in rows}, {("READY", K), ("READY", K2)})
        self.assertTrue(all("read_at" not in extra for _, _, extra in rows))
        self.assertNotIn("github", state)

    def test_each_read_is_read_again_once_its_own_age_is_past(self):
        state = state_with_two_prs()
        with fake.fake_world(pr_detail=lambda slug, number: detail(number)) as world:
            with at(NOW):
                scan.scan(state)
            with at(NOW + 150):
                scan.scan(state)
            self.assertEqual(len(world.named("pr_detail")), 4)
            self.assertEqual(len(world.named("org_issues")), 1)
            with at(NOW + 400):
                scan.scan(state)
            self.assertEqual(len(world.named("org_issues")), 2)

    def test_fresh_reads_only_the_item_it_names(self):
        state = state_with_two_prs()
        with fake.fake_world(pr_detail=lambda slug, number: detail(number)) as world:
            with at(NOW):
                scan.scan(state)
            with at(NOW + 50):
                scan.scan(state, fresh=[K])
            self.assertEqual([args for args, _ in world.named("pr_detail")[2:]],
                             [("octo/app", 5)])
            self.assertEqual(len(world.named("org_issues")), 1)

    def test_a_kick_searches_the_review_requests_again(self):
        state = state_with_two_prs()
        with fake.fake_world(pr_detail=lambda slug, number: detail(number)) as world:
            with at(NOW):
                scan.scan(state)
            with at(NOW + 50):
                scan.scan(state, fresh=[K])
            asked = [args for args, _ in world.named("search_prs")
                     if f"--review-requested={ME}" in args]
            self.assertEqual(len(asked), 2)

    def test_the_cache_drops_the_pr_reads_no_item_asks_for_any_more(self):
        state = state_with_two_prs()
        with fake.fake_world(pr_detail=lambda slug, number: detail(number)):
            with at(NOW):
                scan.scan(state)
            del state["items"][K2]
            with at(NOW + 1):
                scan.scan(state)
            names = set(scan.load_reads()["reads"])
        self.assertIn(scan.detail_name("octo/app", 5), names)
        self.assertNotIn(scan.detail_name("octo/app", 6), names)

    def test_read_all_reads_everything_whatever_its_age(self):
        state = state_with_two_prs()
        with fake.fake_world(pr_detail=lambda slug, number: detail(number)) as world:
            with at(NOW):
                scan.scan(state)
            with at(NOW + 50):
                scan.scan(state, read_all=True)
            self.assertEqual(len(world.named("pr_detail")), 4)
            self.assertEqual(len(world.named("org_issues")), 2)


class BackOffTest(unittest.TestCase):
    def refused_state(self, until):
        state = state_with_two_prs()
        state["github"] = {"why": "rate-limit", "since": NOW - 60, "until": until,
                           "cards": 2, "lists": True, "error": "rate limit"}
        return state

    def test_while_the_reset_is_ahead_no_read_is_made(self):
        state = self.refused_state(RESET)
        with fake.fake_world(pr_detail=lambda slug, number: detail(number),
                             sh=(0, REFUSED, "")) as world, at(NOW):
            rows, _, _, _ = scan.scan(state, read_all=True)
        self.assertEqual(world.named("pr_detail"), [])
        self.assertEqual(world.named("org_issues"), [])
        self.assertEqual({kind for kind, _, _ in rows}, {"WORKING"})
        self.assertEqual(state["github"]["why"], "rate-limit")
        self.assertEqual(state["github"]["until"], RESET)
        self.assertEqual(state["github"]["cards"], 2)

    def test_a_past_reset_is_tried_once_and_reads_normally(self):
        state = self.refused_state(NOW - 1)
        with fake.fake_world(pr_detail=lambda slug, number: detail(number),
                             sh=(0, REFUSED, "")) as world, at(NOW):
            scan.scan(state)
        self.assertEqual(len(world.named("pr_detail")), 2)
        self.assertNotIn("github", state)

    def test_a_reset_that_is_no_longer_refused_reads_normally(self):
        state = self.refused_state(RESET)
        with fake.fake_world(pr_detail=lambda slug, number: detail(number),
                             sh=(0, ALLOWED, "")) as world, at(NOW):
            scan.scan(state)
        self.assertEqual(len(world.named("pr_detail")), 2)


    def test_a_refusal_the_probe_does_not_confirm_holds_reads_for_five_minutes(self):
        def refused(slug, number):
            scan.GH_FAILS.append("API rate limit exceeded")
            return None
        state = state_with_two_prs()
        with fake.fake_world(pr_detail=refused, sh=(0, ALLOWED, "")), at(NOW):
            scan.scan(state, read_all=True)
        self.assertIsNone(state["github"]["until"])
        self.assertEqual(state["github"]["retry"], NOW + scan.RATE_RETRY_SECS)
        with fake.fake_world(pr_detail=lambda slug, number: detail(number),
                             sh=(0, ALLOWED, "")) as world, at(NOW + 100):
            scan.scan(state, read_all=True)
        self.assertEqual(world.named("pr_detail"), [])
        self.assertEqual(state["github"]["retry"], NOW + scan.RATE_RETRY_SECS)
        with fake.fake_world(pr_detail=lambda slug, number: detail(number),
                             sh=(0, ALLOWED, "")) as world, \
                at(NOW + scan.RATE_RETRY_SECS + 1):
            scan.scan(state)
        self.assertEqual(len(world.named("pr_detail")), 2)
        self.assertNotIn("github", state)


class ScheduleTest(unittest.TestCase):
    def test_a_kicked_pass_leaves_the_scheduled_deadline(self):
        self.assertEqual(dashboard.next_deadline(1000, 1010, kicked=True), 1000)

    def test_a_full_pass_restarts_the_schedule(self):
        self.assertEqual(dashboard.next_deadline(1000, 1010, kicked=True, full=True),
                         1010 + dashboard.REFRESH_SECS)

    def test_a_scheduled_pass_moves_the_deadline_on_by_the_refresh(self):
        self.assertEqual(dashboard.next_deadline(1000, 1002),
                         1000 + dashboard.REFRESH_SECS)

    def test_a_late_scheduled_pass_does_not_leave_a_deadline_in_the_past(self):
        self.assertEqual(dashboard.next_deadline(1000, 1300), 1300)


class TickFlagsTest(unittest.TestCase):
    def scan(self, state, info=None, **reads):
        info.update(revived=[], capped=[], published=[], rehomed=[], grown=[],
                    details={}, meta={})
        return [], 0, 0, 0

    def tick_reads(self, args):
        """The keywords tick passes scan for these arguments, with the engine off."""
        with fake.fake_world(), \
                mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "off"}), \
                mock.patch.object(scan, "scan", side_effect=self.scan) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            scan.tick(list(args))
        return run.call_args.kwargs

    def test_fresh_names_its_keys(self):
        self.assertEqual(self.tick_reads(["tick", "--fresh", K])["fresh"], [K])

    def test_all_names_every_read(self):
        reads = self.tick_reads(["tick", "--all"])
        self.assertTrue(reads["read_all"])
        self.assertNotIn("fresh", reads)

    def test_a_plain_tick_names_no_read(self):
        reads = self.tick_reads(["tick", "--quiet"])
        self.assertNotIn("fresh", reads)
        self.assertNotIn("read_all", reads)


class KickTest(unittest.TestCase):
    def test_the_debounce_is_back_at_fifteen_seconds(self):
        self.assertEqual(dashboard.KICK_DEBOUNCE, 15)

    def model_over(self, d):
        events = os.path.join(d, "events.jsonl")
        with open(events, "w") as fh:
            fh.write(json.dumps({"kind": "tick"}) + "\n")
        paths = {"EVENTS_FILE": events,
                 "SNAPSHOT_FILE": os.path.join(d, "snapshot.json"),
                 "STATE_FILE": os.path.join(d, "state.json")}
        for name, value in paths.items():
            patch = mock.patch.object(dashboard, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        model = dashboard.Model(None)
        model.poll_files()
        return model, events

    def append(self, events, *events_):
        with open(events, "a") as fh:
            for ev in events_:
                fh.write(json.dumps(ev) + "\n")

    def test_a_card_event_names_its_item_and_a_tick_asked_names_all(self):
        with tempfile.TemporaryDirectory() as d:
            model, events = self.model_over(d)
            self.append(events, {"kind": "report", "key": K},
                        {"kind": "sent", "key": K2})
            model.poll_files()
            self.assertEqual(model.take_kicks(), ({K}, False))
            self.append(events, {"kind": "tick-asked"})
            model.poll_files()
            self.assertEqual(model.take_kicks(), (set(), True))
            self.assertEqual(model.take_kicks(), (set(), False))

    def test_a_tick_names_its_flags_and_the_scheduled_pass_none(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(dashboard, "STATE_DIR", d), \
                mock.patch.object(dashboard, "SNAPSHOT_LOCK", os.path.join(d, "lock")), \
                mock.patch.object(dashboard, "scan_sh", return_value=(0, "", "")) as run:
            model = dashboard.Model(None)
            model.refresh_snapshot(True, "tick", {K2, K}, False)
            model.refresh_snapshot(True, "tick")
            model.refresh_snapshot(True, "tick", (), True)
        self.assertEqual([c.args for c in run.call_args_list],
                         [("tick", "--quiet", "--fresh", K, "--fresh", K2),
                          ("tick", "--quiet"),
                          ("tick", "--quiet", "--all")])


if __name__ == "__main__":
    unittest.main()
