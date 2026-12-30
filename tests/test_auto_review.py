"""The requested reviews that start by themselves: which rows qualify, the limits on
starting one, the once-guard, and the go the engine queues for it (auto)."""
import contextlib
import io
import json
import time
import unittest
from unittest import mock

import scan
from engine import AUTO_GUARD_SECS, AUTO_VERSION, _handle, _request_of, _run_inbox, run_rows
from tests.stand import HEAD, REPO, RequestCase

K = f"{REPO}#5"
K2 = f"{REPO}#6"
REQUESTED = 'mode=comment requested=1 someone "Fix it"'
PLAIN = 'mode=comment someone "Fix it"'
NOW = int(time.time())


def busy_item(n, **kw):
    """A review or fix a session started just now: it holds a slot for the grace."""
    it = {"mode": "fix", "branch": f"feat/x{n}", "session": f"b{n}", "pr": 100 + n,
          "phase": "working", "added": NOW}
    it.update(kw)
    return it


class AutoReviewTest(RequestCase):
    def setUp(self):
        super().setUp()
        self.set(scan, "MAX_ACTIVE", 5)
        self.set(scan, "wind_down", lambda: None)
        self.prs[5] = {"headRefName": "feat/x", "headRefOid": HEAD, "state": "OPEN",
                       "title": "Fix it", "reviewRequests": [{"login": "octo-user"}]}
        self.open_prs.append({"number": 5, "headRefName": "feat/x", "baseRefName": "main"})
        self.mode, self.template = "comment", "review-comment"
        # The clock of the engine: the tests move it with self.when.
        self.when = NOW
        clock = mock.patch("time.time", side_effect=lambda: self.when)
        clock.start()
        self.addCleanup(clock.stop)

    def set(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def save(self, items, **extra):
        # A state written by this change is at AUTO_VERSION; a test that needs an older
        # one passes auto_version=None.
        super().save(items, **dict({"auto_version": AUTO_VERSION}, **extra))

    def fork(self):
        """Two open PRs on #5's branch: the stack of #5 forks."""
        self.open_prs += [{"number": 7, "headRefName": "feat/y", "baseRefName": "feat/x"},
                          {"number": 8, "headRefName": "feat/z", "baseRefName": "feat/x"}]

    def go_refused(self):
        return [entry for entry in self.logs if entry[0] == "go-refused"]

    def tick(self, rows, mode="on"):
        with contextlib.redirect_stdout(io.StringIO()):
            return run_rows(rows, mode, 0, clock=lambda: 0)

    def auto_texts(self):
        return [m["text"] for m in scan.load().get("inbox", []) if m.get("auto")]

    def snapshot_with(self, github=None):
        """The snapshot tick writes: with the GitHub record of a refused scan, or not."""
        doc = {"rows": [], "untracked_sessions": []}
        if github is not None:
            doc["github"] = github
        with open(scan.SNAPSHOT_FILE, "w") as fh:
            json.dump(doc, fh)

    def refused(self, why="rate-limit"):
        self.snapshot_with({"why": why, "since": NOW, "until": None, "cards": 1,
                            "lists": False, "error": "boom"})

    def test_a_requested_review_is_queued_as_an_auto_go(self):
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        self.assertEqual(self.auto_texts(), [f"REQUEST go {K}"])
        self.assertNotIn(K, scan.load().get("auto_reviews") or {})

    def test_an_auto_start_waits_while_github_refuses_the_reads(self):
        self.refused()
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.assertEqual(self.auto_texts(), [])
        self.assertNotIn(K, scan.load().get("auto_reviews") or {})

    def test_a_repo_that_always_fails_holds_no_auto_start(self):
        self.refused(why="error")
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])

    def test_a_queued_auto_go_waits_then_starts_once_after_a_good_read(self):
        self.snapshot_with()
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        self.refused()
        refused = self.ctx()
        refused.github = {"why": "rate-limit"}
        _run_inbox(refused)
        self.assertEqual(self.spawns(), [])
        self.assertEqual(self.auto_texts(), [f"REQUEST go {K}"])
        self.snapshot_with()
        _run_inbox(self.ctx())
        _run_inbox(self.ctx())
        self.assertEqual([a[1] for a in self.spawns()], [K])
        self.assertEqual(self.auto_texts(), [])

    def test_a_users_go_starts_while_github_refuses_the_reads(self):
        self.save({}, inbox=[{"text": f"REQUEST go {K}", "at": NOW}])
        self.refused()
        ctx = self.ctx()
        ctx.github = {"why": "rate-limit"}
        _run_inbox(ctx)
        self.assertEqual([a[1] for a in self.spawns()], [K])

    def test_a_carried_row_does_nothing_and_records_no_error(self):
        self.save({K: {"mode": "fix", "branch": "feat/x", "session": "w1", "pr": 5,
                       "phase": "idle", "reviewed_sha": None}})
        lines = self.tick([("REVIEW", K, "mode=fix session=w1 head=abc1234 "
                                         "reviewed=none round=1/3 read_at=5")])
        self.assertEqual(lines, [])
        self.assertNotIn("engine_error", scan.load()["items"][K])

    def test_an_auto_go_refused_for_an_unread_pr_spends_no_guard(self):
        self.prs.pop(5)
        self.save({}, inbox=[{"text": f"REQUEST go {K}", "at": NOW, "auto": True}])
        self.assertEqual(_run_inbox(self.ctx()), [f"go {K} refused: could not read the PR"])
        self.assertEqual(self.spawns(), [])
        st = scan.load()
        self.assertNotIn(K, st.get("auto_reviews") or {})
        self.assertEqual(st["auto_retry"][K]["why"], "could not read the PR")

    def test_a_boot_whose_read_fails_waits_with_no_error(self):
        from engine import _boot
        self.prs.pop(5)
        self.save({K: {"mode": "fix", "branch": "feat/x", "session": "w1", "pr": 5,
                       "phase": "booting"}})
        line = _boot(self.ctx(), K)
        it = scan.load()["items"][K]
        self.assertIn("waiting: boot, GitHub did not answer", line)
        self.assertIn("engine_wait", it)
        self.assertNotIn("engine_error", it)

    def test_a_plain_or_fix_proposal_is_not_auto_started(self):
        rows = [("PROPOSE", K, PLAIN), ("PROPOSE", K2, 'mode=fix requested=1 x "y"')]
        self.assertEqual(self.tick(rows), [])
        self.assertEqual(scan.load().get("inbox", []), [])

    def test_one_start_a_tick_and_none_while_one_is_queued(self):
        rows = [("PROPOSE", K, REQUESTED), ("PROPOSE", K2, REQUESTED)]
        self.assertEqual(self.tick(rows), [f"{K}: auto-review queued"])
        self.assertEqual(self.tick(rows), [])
        self.assertEqual(self.auto_texts(), [f"REQUEST go {K}"])

    def test_nothing_starts_paused_past_wind_down_or_with_the_switch_off(self):
        rows = [("PROPOSE", K, REQUESTED)]
        for label, setup in (
                ("paused", lambda: self.save({}, paused=True)),
                ("past wind-down", lambda: self.set(scan, "wind_down", lambda: "yes")),
                ("off", lambda: self.set(scan, "AUTO_REVIEW", False))):
            with self.subTest(label):
                self.save({})
                setup()
                self.assertEqual(self.tick(rows), [])
                self.assertEqual(self.auto_texts(), [])

    def test_nothing_starts_at_the_cap(self):
        self.set(scan, "MAX_ACTIVE", 2)
        self.save({f"{REPO}#41": busy_item(1), f"{REPO}#42": busy_item(2)})
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])

    def test_a_user_go_in_the_inbox_keeps_its_slot_from_an_auto_start(self):
        self.set(scan, "MAX_ACTIVE", 3)
        self.save({f"{REPO}#41": busy_item(1), f"{REPO}#42": busy_item(2)},
                  inbox=[{"at": NOW, "text": f"REQUEST go {REPO}#7"}])
        self.assertNotIn(f"{K}: auto-review queued", self.tick([("PROPOSE", K, REQUESTED)]))
        self.assertEqual(self.auto_texts(), [])

    def test_a_stuck_auto_go_reserves_no_slot_ahead_of_a_queued_send(self):
        self.set(scan, "MAX_ACTIVE", 3)
        idle = {"mode": "fix", "branch": "feat/idle", "session": "w3", "pr": 103,
                "phase": "idle"}
        queued = {"key": f"{REPO}#43", "template": "message", "subs": {},
                  "at": NOW, "tries": 0, "error": None, "reason": "message"}
        self.save({f"{REPO}#41": busy_item(1), f"{REPO}#42": busy_item(2),
                   f"{REPO}#43": idle}, pending_sends=[queued],
                  inbox=[{"at": NOW, "text": f"REQUEST go {K}", "auto": True}])
        self.assertIn(f"{REPO}#43: sent", self.tick([]))

    def test_an_auto_go_at_the_cap_is_dropped_and_a_user_go_takes_the_slot(self):
        self.set(scan, "MAX_ACTIVE", 3)
        self.prs[6] = dict(self.prs[5])
        self.open_prs.append({"number": 6, "headRefName": "feat/y", "baseRefName": "main"})
        self.save({f"{REPO}#41": busy_item(1), f"{REPO}#42": busy_item(2)},
                  inbox=[{"text": f"REQUEST go {K}", "at": NOW, "auto": True},
                         {"text": f"REQUEST go {K2}", "at": NOW + 1}])
        _run_inbox(self.ctx())
        self.assertEqual([a[1] for a in self.spawns()], [K2])
        st = scan.load()
        self.assertEqual(self.auto_texts(), [])
        self.assertNotIn(K, st.get("auto_reviews") or {})

    def test_an_auto_go_does_not_take_the_slot_of_a_queued_send(self):
        self.set(scan, "MAX_ACTIVE", 3)
        idle = {"mode": "fix", "branch": "feat/idle", "session": "w3", "pr": 103,
                "phase": "idle"}
        queued = {"key": f"{REPO}#43", "template": "message", "subs": {},
                  "at": NOW, "tries": 0, "error": None, "reason": "message"}
        self.save({f"{REPO}#41": busy_item(1), f"{REPO}#42": busy_item(2),
                   f"{REPO}#43": idle}, pending_sends=[queued],
                  inbox=[{"text": f"REQUEST go {K}", "at": NOW, "auto": True}],
                  auto_reviews={K: NOW})
        _run_inbox(self.ctx())
        self.assertEqual(self.spawns(), [])
        self.assertEqual(self.auto_texts(), [])

    def test_a_guard_is_restamped_only_when_an_hour_old(self):
        self.save({}, auto_reviews={K: NOW - 60})
        self.tick([("PROPOSE", K, REQUESTED)])
        self.assertEqual(scan.load()["auto_reviews"][K], NOW - 60)
        self.save({}, auto_reviews={K: NOW - 7200})
        self.tick([("PROPOSE", K, REQUESTED)])
        self.assertGreater(scan.load()["auto_reviews"][K], NOW - 100)

    def test_an_empty_scan_does_not_prune_a_guard_and_a_later_scan_does_not_restart(self):
        self.save({}, auto_reviews={K: NOW})
        self.tick([])
        self.assertEqual(set(scan.load()["auto_reviews"]), {K})
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.assertEqual(self.auto_texts(), [])

    def test_a_guard_unseen_for_a_day_is_pruned(self):
        self.save({}, auto_reviews={K2: NOW - AUTO_GUARD_SECS - 60})
        self.tick([])
        self.assertEqual(scan.load()["auto_reviews"], {})

    def test_a_declined_review_is_not_auto_started(self):
        self.save({}, declined=[K])
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.assertEqual(self.auto_texts(), [])

    def test_a_removed_auto_started_review_is_not_restarted(self):
        self.save({})
        self.tick([("PROPOSE", K, REQUESTED)])
        _handle(_request_of(scan.load()["inbox"][0]), self.ctx())
        self.assertIn(K, scan.load()["items"])
        state = scan.load()
        del state["items"][K]
        scan.save(state)
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.assertEqual(set(scan.load()["auto_reviews"]), {K})

    def test_a_rebase_waiting_for_a_rebase_slot_stops_an_auto_start(self):
        self.set(scan, "MAX_ACTIVE", 5)
        self.set(scan, "REBASE_MAX_CONCURRENT", 1)
        running = busy_item(1, rebase={"at": NOW, "by": "me", "head": "aaa"})
        waiting = busy_item(2, session="w2", phase="idle")
        waiting.pop("added")
        self.save({f"{REPO}#41": running, f"{REPO}#42": waiting})
        lines = self.tick([("REBASE", f"{REPO}#42", "head=bbb"),
                           ("PROPOSE", K, REQUESTED)])
        self.assertIn(f"{REPO}#42: rebase waits for a slot (max 1)", lines)
        self.assertNotIn(f"{K}: auto-review queued", lines)

    def test_the_drafting_limit_holds_a_third_auto_start(self):
        drafting = {f"{REPO}#{100 + n}": busy_item(n, mode="comment", auto=True)
                    for n in range(2)}
        self.save(drafting)
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])

    def test_a_draft_frees_the_drafting_limit(self):
        drafted = {f"{REPO}#{100 + n}": busy_item(n, mode="comment", auto=True,
                                                  review_draft={"at": NOW})
                   for n in range(2)}
        self.save(drafted)
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])

    def test_a_guarded_key_is_not_started_again(self):
        self.save({}, auto_reviews={K: NOW})
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.assertEqual(set(scan.load()["auto_reviews"]), {K})

    def test_a_guard_of_a_no_longer_requested_key_is_pruned_after_a_day(self):
        self.save({}, auto_reviews={K2: NOW - AUTO_GUARD_SECS - 60})
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        self.assertEqual(scan.load().get("auto_reviews"), {})

    def test_a_guard_of_a_tracked_item_is_kept(self):
        self.save({K: busy_item(5, mode="comment")}, auto_reviews={K: NOW})
        self.tick([])
        self.assertEqual(set(scan.load()["auto_reviews"]), {K})

    def test_plan_mode_names_the_auto_review_and_changes_no_inbox(self):
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)], mode="plan"),
                         [f"{K}: would auto-review"])
        self.assertEqual(scan.load().get("inbox", []), [])
        self.assertNotIn("auto_reviews", scan.load())

    def test_an_auto_go_spawns_the_review_and_marks_the_item_auto(self):
        self.save({})
        _handle(_request_of({"text": f"REQUEST go {K}", "at": 1, "auto": True}),
                self.ctx())
        [args] = self.spawns()
        self.assertEqual(args[1], K)
        self.assertTrue(scan.load()["items"][K]["auto"])
        self.assertIn(("go", K, {"title": "Fix it", "template": "review-comment",
                                 "auto": True}), self.logs)

    def test_an_auto_go_held_at_wind_down_spends_nothing(self):
        self.set(scan, "wind_down", lambda: "yes")
        self.save({})
        _handle(_request_of({"text": f"REQUEST go {K}", "at": 1, "auto": True}),
                self.ctx())
        self.assertEqual(self.spawns(), [])
        st = scan.load()
        self.assertNotIn("auto_reviews", st)
        self.assertNotIn("auto_retry", st)

    def test_an_auto_go_for_a_declined_key_is_dropped_quietly(self):
        self.save({}, declined=[K], auto_reviews={K: NOW})
        line = _handle(_request_of({"text": f"REQUEST go {K}", "at": 1, "auto": True}),
                       self.ctx())
        self.assertIsNone(line)
        self.assertEqual(self.spawns(), [])
        self.assertEqual(self.logs, [])

    def test_a_request_the_review_no_longer_asks_starts_nothing(self):
        # Reviewed, then removed, while the list still shows the request: the auto go
        # is dropped quietly and spends nothing, so a real request later starts.
        self.prs[5]["reviewRequests"] = []
        self.snapshot_with()
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        _run_inbox(self.ctx())
        self.assertEqual(self.spawns(), [])
        self.assertEqual(self.logs, [])
        self.assertNotIn(K, scan.load().get("auto_reviews") or {})
        self.prs[5]["reviewRequests"] = [{"login": "octo-user"}]
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        _run_inbox(self.ctx())
        self.assertEqual([a[1] for a in self.spawns()], [K])

    def test_a_team_request_still_starts(self):
        self.prs[5]["reviewRequests"] = [{"name": "reviewers"}]
        self.save({}, inbox=[{"text": f"REQUEST go {K}", "at": NOW, "auto": True}])
        _run_inbox(self.ctx())
        self.assertEqual([a[1] for a in self.spawns()], [K])

    def test_a_team_request_does_not_repeat_a_review_given_at_this_head(self):
        me = scan.whoami(scan.load())
        given = {"author": {"login": me}, "state": "APPROVED", "submittedAt": "2026-01-01T00:00:00Z",
                 "commit": {"oid": self.prs[5]["headRefOid"]}}
        for asked, started in (([{"name": "reviewers"}], []),
                               ([{"name": "reviewers"}, {"login": me}], [K])):
            self.prs[5].update(reviewRequests=asked, reviews=[given])
            self.save({}, inbox=[{"text": f"REQUEST go {K}", "at": NOW, "auto": True}],
                      auto_reviews={K: NOW})
            _run_inbox(self.ctx())
            self.assertEqual([a[1] for a in self.spawns()], started)
            self.assertIn(K, scan.load()["auto_reviews"])

    def test_a_closed_pr_is_refused_once_and_its_guard_spent(self):
        self.prs[5]["state"] = "CLOSED"
        self.save({})
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        self.assertEqual(_run_inbox(self.ctx()), [f"go {K} refused: PR is closed"])
        self.assertIn(K, scan.load()["auto_reviews"])
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.assertEqual(self.auto_texts(), [])

    def test_a_repo_without_a_clone_is_retried_not_queued_every_tick(self):
        self.save({})
        self.set(scan, "wind_down", lambda: None)
        st = scan.load()
        st["registry"] = {}
        scan.save(st)
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        _run_inbox(self.ctx())
        self.assertNotIn(K, scan.load().get("auto_reviews") or {})
        self.assertIn(K, scan.load()["auto_retry"])
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])

    def test_a_refused_fork_is_tried_again_after_its_wait_and_starts_once_the_fork_is_gone(self):
        self.fork()
        self.save({})
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        _run_inbox(self.ctx())
        self.assertEqual(self.spawns(), [])
        self.when = NOW + 599
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.when = NOW + 600
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        _run_inbox(self.ctx())
        self.assertEqual(self.spawns(), [])
        self.open_prs[:] = [pr for pr in self.open_prs if pr["number"] not in (7, 8)]
        self.when = NOW + 600 + 1199
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.when = NOW + 600 + 1200
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        _run_inbox(self.ctx())
        self.assertEqual([a[1] for a in self.spawns()], [K])
        self.assertNotIn(K, scan.load().get("auto_retry") or {})

    def test_the_waits_grow_to_thirty_minutes_and_stay_there(self):
        self.fork()
        self.save({})
        for wait in (600, 1200, 1800, 1800):
            with self.subTest(wait=wait):
                self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                                 [f"{K}: auto-review queued"])
                _run_inbox(self.ctx())
                rec = scan.load()["auto_retry"][K]
                self.assertEqual(rec["next"] - self.when, wait)
                self.when = rec["next"]

    def test_a_failed_spawn_spends_no_guard_and_is_tried_again(self):
        self.spawn_item.side_effect = RuntimeError("#5 is not an open PR")
        self.save({}, inbox=[{"text": f"REQUEST go {K}", "at": NOW, "auto": True}])
        self.assertEqual(_run_inbox(self.ctx()),
                         [f"go {K} refused: spawn failed: #5 is not an open PR"])
        st = scan.load()
        self.assertNotIn(K, st.get("auto_reviews") or {})
        self.assertEqual(st["auto_retry"][K]["tries"], 1)
        self.spawn_item.side_effect = self.spawn
        self.when = NOW + 600
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        _run_inbox(self.ctx())
        self.assertEqual([a[1] for a in self.spawns()][-1:], [K])
        self.assertEqual(scan.load()["auto_reviews"], {K: NOW + 600})

    def test_a_retry_record_goes_once_the_pr_is_no_longer_requested(self):
        self.fork()
        self.save({})
        self.tick([("PROPOSE", K, REQUESTED)])
        _run_inbox(self.ctx())
        self.assertIn(K, scan.load()["auto_retry"])
        self.assertEqual(self.tick([]), [])
        self.assertNotIn(K, scan.load().get("auto_retry") or {})

    def test_the_same_reason_twice_logs_once_and_a_new_one_logs_again(self):
        self.fork()
        self.save({})
        for when in (NOW, NOW + 600):
            self.when = when
            self.tick([("PROPOSE", K, REQUESTED)])
            _run_inbox(self.ctx())
        self.assertEqual(scan.load()["auto_retry"][K]["why"], "stack forks at #5")
        self.open_prs = None
        self.when = NOW + 600 + 1200
        self.tick([("PROPOSE", K, REQUESTED)])
        _run_inbox(self.ctx())
        self.assertEqual(scan.load()["auto_retry"][K]["why"],
                         "could not list the open PRs of owner/repo")
        self.assertEqual([entry[2]["reason"] for entry in self.go_refused()],
                         ["stack forks at #5", "could not list the open PRs of owner/repo"])

    def test_a_users_go_starts_at_once_during_the_wait_and_clears_the_record(self):
        self.save({}, inbox=[{"text": f"REQUEST go {K}", "at": NOW}],
                  auto_retry={K: {"at": NOW, "why": "stack forks at #5", "tries": 1,
                                  "next": NOW + 600}})
        _run_inbox(self.ctx())
        self.assertEqual([a[1] for a in self.spawns()], [K])
        self.assertNotIn(K, scan.load().get("auto_retry") or {})

    def test_a_users_refused_go_is_refused_as_before_and_no_retry_waits(self):
        self.prs.pop(5)
        self.save({}, inbox=[{"text": f"REQUEST go {K}", "at": NOW}])
        self.assertEqual(_run_inbox(self.ctx()), [f"go {K} refused: could not read the PR"])
        self.assertEqual(self.go_refused()[0][2]["reason"], "could not read the PR")
        self.assertNotIn("auto_retry", scan.load())

    def test_a_stack_started_by_one_layer_spends_the_guard_of_each_layer(self):
        self.prs[6] = {"headRefName": "feat/y", "headRefOid": HEAD, "state": "OPEN",
                       "title": "Layer", "reviewRequests": [{"login": "octo-user"}]}
        self.open_prs.append({"number": 6, "headRefName": "feat/y", "baseRefName": "feat/x"})
        self.save({}, auto_retry={K2: {"at": NOW, "why": "stack forks at #5", "tries": 1,
                                       "next": NOW}})
        self.assertEqual(self.tick([("PROPOSE", K2, REQUESTED)]),
                         [f"{K2}: auto-review queued"])
        _run_inbox(self.ctx())
        self.assertEqual([a[1] for a in self.spawns()], [K])
        st = scan.load()
        self.assertEqual(set(st["auto_reviews"]), {K, K2})
        self.assertNotIn(K2, st.get("auto_retry") or {})
        self.assertEqual(self.tick([("PROPOSE", K2, REQUESTED)]), [])

    def test_a_guard_refused_for_a_pass_before_this_change_heals(self):
        scan.log_event("go-refused", K, verb="go", reason="could not read the PR")
        self.save({}, auto_version=None, auto_reviews={K: NOW - 600})
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        self.assertEqual(scan.load()["auto_version"], AUTO_VERSION)

    def test_a_guard_without_evidence_before_this_change_is_kept(self):
        self.save({}, auto_version=None, auto_reviews={K: NOW - 600})
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.assertEqual(scan.load()["auto_reviews"], {K: NOW - 600})
        self.assertEqual(scan.load()["auto_version"], AUTO_VERSION)

    def test_a_guard_whose_refusal_is_final_or_followed_by_a_go_is_kept(self):
        scan.log_event("go-refused", K, verb="go", reason="already tracked as x#1")
        scan.log_event("go-refused", K2, verb="go", reason="could not read the PR")
        scan.log_event("go", K2, title="Fix it", template="review-comment")
        self.save({}, auto_version=None, auto_reviews={K: NOW - 600, K2: NOW - 600})
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED), ("PROPOSE", K2, REQUESTED)]),
                         [])
        self.assertEqual(set(scan.load()["auto_reviews"]), {K, K2})

    def test_the_heal_waits_for_a_rate_limit_only(self):
        scan.log_event("go-refused", K, verb="go", reason="could not read the PR")
        self.save({}, auto_version=None, auto_reviews={K: NOW - 600})
        self.refused()
        self.tick([("PROPOSE", K, REQUESTED)])
        self.assertNotEqual(scan.load().get("auto_version"), AUTO_VERSION)
        self.refused(why="error")
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]),
                         [f"{K}: auto-review queued"])
        self.assertEqual(scan.load()["auto_version"], AUTO_VERSION)

    def test_a_guard_of_a_review_that_did_start_before_this_change_does_not_heal(self):
        scan.log_event("go", K, title="Fix it", template="review-comment", auto=True)
        self.save({}, auto_version=None, auto_reviews={K: NOW - 600})
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.assertEqual(scan.load()["auto_reviews"], {K: NOW - 600})

    def test_a_removed_review_does_not_come_back_after_this_change(self):
        self.save({})
        self.tick([("PROPOSE", K, REQUESTED)])
        _run_inbox(self.ctx())
        state = scan.load()
        del state["items"][K]
        scan.save(state)
        self.assertEqual(self.tick([("PROPOSE", K, REQUESTED)]), [])
        self.assertEqual(set(scan.load()["auto_reviews"]), {K})


if __name__ == "__main__":
    unittest.main()
