"""epic.py: the epic record's rules, the refusal texts and the news each transition gives."""
import unittest

from tests import fake  # noqa: F401  (imported first: sets the environment)
import engine
import epic

NOW = 1_700_000_000


def removed(rec, key, **item):
    """The user removes `key`, an item of the epic that holds `rec`."""
    state = {"items": {"o/r!9": {"epic": rec}}}
    epic.removed_by_user(state, key, dict(item, parent="o/r!9"))


def rec_with(*children):
    rec = epic.new_record("Memberbase 2.0")
    for cid, state, key in children:
        rec["children"].append({"id": cid, "repo": "o/r", "title": cid, "summary": "",
                                "state": state, "key": key,
                                "pr": None, "seen": None, "error": None, "at": NOW})
    return rec


def looked(**info):
    def lookup(key):
        return dict({"key": key, "pr": None, "status": "working", "at": 1, "line": ""}, **info) \
            if info.get("found", True) else None
    return lookup


class RecordTest(unittest.TestCase):
    def test_new_record_has_the_section_2_shape(self):
        self.assertEqual(epic.new_record("T"), {"title": "T", "rev": 0, "approved_at": None,
                                                "past_wind_down": None, "news": [],
                                                "children": []})

    def test_a_record_without_rev_reads_as_revision_zero(self):
        self.assertEqual(epic.rev_of({"children": []}), 0)
        self.assertEqual(epic.rev_of(epic.new_record("T")), 0)

    def test_is_epic_needs_a_record_dict(self):
        self.assertTrue(epic.is_epic({"epic": epic.new_record("T")}))
        self.assertFalse(epic.is_epic({"epic": None}))
        self.assertFalse(epic.is_epic({}))

    def test_parent_of_finds_a_tracked_epic_only(self):
        state = {"items": {"o/r!1": {"epic": epic.new_record("T")}, "o/r!2": {}}}
        self.assertEqual(epic.parent_of(state, {"parent": "o/r!1"})[0], "o/r!1")
        self.assertEqual(epic.parent_of(state, {"parent": "o/r!2"}), (None, None))
        self.assertEqual(epic.parent_of(state, {"parent": "o/r!9"}), (None, None))
        self.assertEqual(epic.parent_of(state, {}), (None, None))

    def test_child_for_matches_the_item_key(self):
        rec = rec_with(("a", "started", "o/r#5"), ("b", "queued", None))
        self.assertEqual(epic.child_for(rec, ["o/r#5"])["id"], "a")
        self.assertIsNone(epic.child_for(rec, ["o/r#9", None]))


class ProposeTest(unittest.TestCase):
    def test_a_proposal_is_registered_as_proposed(self):
        rec = epic.new_record("T")
        self.assertIsNone(epic.propose(rec, "labels-api", "o/r", "Labels", "does labels", NOW))
        c = rec["children"][0]
        self.assertEqual((c["id"], c["state"], c["repo"], c["key"]),
                         ("labels-api", "proposed", "o/r", None))

    def test_a_proposed_id_is_replaced_in_place(self):
        rec = epic.new_record("T")
        epic.propose(rec, "a", "o/r", "One", "first", NOW)
        epic.propose(rec, "b", "o/r", "Two", "second", NOW)
        self.assertIsNone(epic.propose(rec, "a", "o/x", "One again", "new", NOW))
        self.assertEqual([(c["id"], c["summary"]) for c in rec["children"]],
                         [("a", "new"), ("b", "second")])
        self.assertEqual(rec["children"][0]["repo"], "o/x")

    def test_a_bad_id_is_refused(self):
        for cid in ["Labels", "-x", "a" * 41, "a_b", ""]:
            with self.subTest(cid=cid):
                err = epic.propose(epic.new_record("T"), cid, "o/r", "", "", NOW)
                self.assertIn("is not a session name", err)

    def test_a_child_past_proposed_is_not_replaced(self):
        rec = rec_with(("a", "queued", "o/r!1"))
        self.assertEqual(epic.propose(rec, "a", "o/r", "", "", NOW),
                         "`a` is already `queued`")
        self.assertEqual(rec["children"][0]["state"], "queued")

    def test_every_proposal_raises_the_plan_rev_and_a_refused_one_does_not(self):
        rec = epic.new_record("T")
        epic.propose(rec, "a", "o/r", "One", "first", NOW)
        epic.propose(rec, "b", "o/r", "Two", "second", NOW)
        epic.propose(rec, "a", "o/r", "One", "again", NOW)
        self.assertEqual(epic.rev_of(rec), 3)
        self.assertIsNotNone(epic.propose(rec, "Bad", "o/r", "", "", NOW))
        self.assertEqual(epic.rev_of(rec), 3)

    def test_a_gone_session_is_proposed_again_and_its_removal_is_forgotten(self):
        rec = rec_with(("a", "gone", "o/r!1"))
        rec["children"][0]["removed"] = True
        self.assertIsNone(epic.propose(rec, "a", "o/r", "One", "again", NOW))
        c = rec["children"][0]
        self.assertEqual((c["state"], c["key"], c["removed"]), ("proposed", None, False))


class RemovedByUserTest(unittest.TestCase):
    def test_the_user_removal_of_a_session_needs_a_new_proposal_and_approval(self):
        rec = rec_with(("a", "gone", "o/r!1"), ("b", "approved", None))
        removed(rec, "o/r!1")
        self.assertEqual(epic.bind(rec, "a", "o/r!1", NOW),
                         "the user removed `a`: propose it again")
        self.assertIsNone(epic.propose(rec, "a", "o/r", "One", "again", NOW))
        self.assertEqual(epic.approve(rec, NOW), ["a"])
        self.assertIsNone(epic.bind(rec, "a", "o/r!1", NOW))

    def test_a_key_no_session_holds_marks_nothing(self):
        rec = rec_with(("a", "started", "o/r#5"))
        removed(rec, "o/r#9")
        self.assertNotIn("removed", rec["children"][0])


class ApproveTest(unittest.TestCase):
    def test_approve_moves_every_proposed_child_and_stamps_the_epic(self):
        rec = rec_with(("a", "proposed", None), ("b", "queued", "o/r!2"),
                       ("c", "proposed", None))
        self.assertEqual(epic.approve(rec, NOW), ["a", "c"])
        self.assertEqual([c["state"] for c in rec["children"]], ["approved", "queued", "approved"])
        self.assertEqual(rec["approved_at"], NOW)

    def test_approving_nothing_leaves_the_epic_unapproved(self):
        rec = epic.new_record("T")
        self.assertEqual(epic.approve(rec, NOW), [])
        self.assertIsNone(rec["approved_at"])


class BindTest(unittest.TestCase):
    def test_an_approved_session_is_bound_and_queued(self):
        rec = rec_with(("a", "approved", None))
        self.assertIsNone(epic.bind(rec, "a", "o/r!7", NOW))
        c = rec["children"][0]
        self.assertEqual((c["state"], c["key"], c["error"]), ("queued", "o/r!7", None))

    def test_a_failed_session_may_be_bound_again(self):
        rec = rec_with(("a", "failed", "o/r!7"))
        rec["children"][0]["error"] = "no clone"
        self.assertIsNone(epic.bind(rec, "a", "o/r!7", NOW))
        self.assertEqual((rec["children"][0]["state"], rec["children"][0]["error"]),
                         ("queued", None))

    def test_refusals(self):
        rec = rec_with(("p", "proposed", None), ("q", "queued", "o/r!1"),
                       ("a", "approved", None), ("b", "approved", None))
        self.assertEqual(epic.bind(rec, "nope", "o/r!9", NOW), "no session `nope` in this epic")
        self.assertEqual(epic.bind(rec, "p", "o/r!9", NOW),
                         "`p` is not approved yet: the user approves the plan")
        self.assertEqual(epic.bind(rec, "q", "o/r!9", NOW), "`q` is already `queued`")
        self.assertEqual(epic.bind(rec, "b", "o/r!1", NOW),
                         "`o/r!1` is already the session of `q`")


class ReleaseTest(unittest.TestCase):
    def test_releases_queued_children_in_order_up_to_the_room(self):
        rec = rec_with(("a", "queued", "o/r!1"), ("b", "approved", None),
                       ("c", "queued", "o/r!3"), ("d", "queued", "o/r!4"))
        self.assertEqual([c["id"] for c in epic.releasable(rec, 1, 3)], ["a", "c"])
        self.assertEqual([c["id"] for c in epic.releasable(rec, 3, 3)], [])
        self.assertEqual([c["id"] for c in epic.releasable(rec, 5, 3)], [])


class StatusTest(unittest.TestCase):
    def test_status_of(self):
        self.assertEqual(epic.status_of("CLOSED", "working"), "closed")
        self.assertEqual(epic.status_of("WORKING", "ready"), "ready")
        self.assertEqual(epic.status_of("WORKING", None), "working")


class SyncTest(unittest.TestCase):
    def sync(self, rec, info, handled=(), now=NOW + 60):
        return epic.sync(rec, looked(**info) if info is not None else (lambda k: None),
                         handled, now)

    def test_first_sight_says_started_and_the_pr_when_it_is_there(self):
        rec = rec_with(("a", "starting", "o/r!1"))
        lines = self.sync(rec, {"key": "o/r#5", "pr": 5, "status": "working", "at": 1})
        self.assertEqual(lines, ["`a` (`o/r#5`): started", "`a` (`o/r#5`) opened PR #5"])
        c = rec["children"][0]
        self.assertEqual((c["state"], c["key"], c["pr"]), ("started", "o/r#5", 5))
        self.assertEqual(rec["news"], lines)

    def test_a_started_child_with_no_watermark_still_gets_its_started_line(self):
        rec = rec_with(("a", "started", "o/r#5"))
        lines = self.sync(rec, {"key": "o/r#5", "pr": None, "status": "working", "at": 1})
        self.assertEqual(lines, ["`a` (`o/r#5`): started"])
        self.assertEqual(rec["children"][0]["at"], NOW + 60)

    def test_a_pr_already_known_is_now_on_a_new_one(self):
        rec = rec_with(("a", "started", "o/r#4"))
        rec["children"][0]["seen"] = "4|working|1"
        self.assertEqual(self.sync(rec, {"key": "o/r#5", "pr": 5, "status": "working", "at": 1}),
                         ["`a` (`o/r#5`) is now on PR #5"])

    def test_opened_and_merged_in_one_tick_reads_merged(self):
        rec = rec_with(("a", "starting", "o/r!1"))
        # The sync before the cleanup sees the re-keyed item, the one after sees none.
        self.sync(rec, {"key": "o/r#5", "pr": 5, "status": "working", "at": 1})
        self.assertEqual(self.sync(rec, None, handled={"o/r#5"}),
                         ["`a` (`o/r#5`): PR merged, session cleaned up"])
        self.assertEqual(rec["children"][0]["state"], "merged")

    def test_a_chain_whose_bottom_merged_is_still_running(self):
        rec = rec_with(("a", "started", "o/r#4"))
        rec["children"][0]["seen"] = "4|working|1"
        info = {"key": "o/r#5", "pr": 5, "status": "working", "at": 1, "line": ""}
        self.assertEqual(epic.sync(rec, lambda key: info, {"o/r#4"}, NOW),
                         ["`a` (`o/r#5`) is now on PR #5"])
        self.assertEqual(rec["children"][0]["state"], "started")

    def test_an_unchanged_sighting_says_nothing(self):
        rec = rec_with(("a", "started", "o/r#5"))
        rec["children"][0]["seen"] = "5|working|1"
        self.assertEqual(self.sync(rec, {"key": "o/r#5", "pr": 5, "status": "working", "at": 1}),
                         [])

    def test_a_new_report_says_what_it_reported(self):
        rec = rec_with(("a", "started", "o/r#5"))
        rec["children"][0]["seen"] = "5|working|1"
        lines = self.sync(rec, {"key": "o/r#5", "pr": 5, "status": "blocked", "at": 2,
                                "line": "needs a decision"})
        self.assertEqual(lines, ["`a` reported `blocked`: `needs a decision`"])

    def test_a_held_report_repeated_at_a_new_time_is_news_again(self):
        rec = rec_with(("a", "started", "o/r#5"))
        rec["children"][0]["seen"] = "5|held|1"
        lines = self.sync(rec, {"key": "o/r#5", "pr": 5, "status": "held", "at": 2,
                                "line": "wait for b"})
        self.assertEqual(lines, ["`a` reported `held`: `wait for b`"])

    def test_a_closed_pr_is_news_once(self):
        rec = rec_with(("a", "started", "o/r#5"))
        rec["children"][0]["seen"] = "5|working|1"
        self.assertEqual(self.sync(rec, {"key": "o/r#5", "pr": 5, "status": "closed", "at": 1}),
                         ["`a` (`o/r#5`): its PR was closed without merging"])
        self.assertEqual(self.sync(rec, {"key": "o/r#5", "pr": 5, "status": "closed", "at": 1}),
                         [])

    def test_a_merged_item_is_merged_and_a_vanished_one_is_gone(self):
        rec = rec_with(("a", "started", "o/r#5"), ("b", "started", "o/r#6"))
        lines = self.sync(rec, None, handled={"o/r#5"})
        self.assertEqual(lines, ["`a` (`o/r#5`): PR merged, session cleaned up",
                                 "`b` (`o/r#6`): its session is gone"])
        self.assertEqual([c["state"] for c in rec["children"]], ["merged", "gone"])

    def test_a_session_the_user_removed_is_gone_with_that_news(self):
        rec = rec_with(("a", "started", "o/r#5"))
        rec["children"][0]["removed"] = True
        self.assertEqual(self.sync(rec, None),
                         ["`a` (`o/r#5`): the user removed it"])
        self.assertEqual(rec["children"][0]["state"], "gone")

    def test_a_starting_child_not_found_is_left_for_the_engine(self):
        rec = rec_with(("a", "starting", "o/r!1"))
        self.assertEqual(self.sync(rec, None), [])
        self.assertEqual(rec["children"][0]["state"], "starting")

    def test_news_keeps_the_last_forty_lines(self):
        rec = rec_with(*[(f"c{i}", "started", f"o/r#{i}") for i in range(45)])
        self.sync(rec, {"key": "x", "pr": None, "status": "blocked", "at": 1, "line": "l"})
        self.assertEqual(len(rec["news"]), epic.NEWS_MAX)
        self.assertEqual(rec["news"][-1], "`c44` reported `blocked`: `l`")


class RestartTest(unittest.TestCase):
    def test_a_gone_session_is_bound_again_under_the_same_id_with_a_fresh_watermark(self):
        rec = rec_with(("a", "gone", "o/r#5"))
        rec["children"][0].update(pr=5, seen="5|ready|9", error="old")
        self.assertIsNone(epic.bind(rec, "a", "o/r!1", NOW))
        c = rec["children"][0]
        self.assertEqual((c["state"], c["key"], c["pr"], c["seen"], c["error"]),
                         ("queued", "o/r!1", None, None, None))
        c["state"] = "starting"  # the engine releases it into the inbox
        lines = epic.sync(rec, looked(key="o/r!1", pr=None, status="working", at=1), (), NOW)
        self.assertEqual(lines, ["`a` (`o/r!1`): started"])

    def test_a_gone_session_does_not_block_a_new_id_on_the_same_sub_issue(self):
        rec = rec_with(("a", "gone", "o/r!1"), ("b", "approved", None))
        self.assertIsNone(epic.bind(rec, "b", "o/r!1", NOW))
        b = epic.child(rec, "b")
        self.assertEqual((b["state"], b["key"]), ("queued", "o/r!1"))

    def test_a_live_child_still_blocks_the_sub_issue_for_another_id(self):
        rec = rec_with(("a", "started", "o/r!1"), ("b", "approved", None))
        self.assertEqual(epic.bind(rec, "b", "o/r!1", NOW),
                         "`o/r!1` is already the session of `a`")

    def test_child_for_prefers_the_live_child_over_a_gone_one(self):
        rec = rec_with(("a", "gone", "o/r!1"), ("b", "started", "o/r!1"))
        self.assertEqual(epic.child_for(rec, ["o/r!1"])["id"], "b")
        rec = rec_with(("a", "gone", "o/r!1"), ("b", "approved", None))
        self.assertEqual(epic.child_for(rec, ["o/r!1"])["id"], "a")
        self.assertIsNone(epic.child_for(rec, ["o/r!9"]))


class AddNewsTest(unittest.TestCase):
    def test_add_news_keeps_the_last_forty_lines(self):
        rec = epic.new_record("T")
        for i in range(41):
            epic.add_news(rec, f"line {i}")
        self.assertEqual(len(rec["news"]), epic.NEWS_MAX)
        self.assertEqual((rec["news"][0], rec["news"][-1]), ("line 1", "line 40"))


class RollupTest(unittest.TestCase):
    def test_the_most_urgent_column_wins(self):
        self.assertEqual(epic.rollup("hold", ["running", "done"]), "running")
        self.assertEqual(epic.rollup("done", ["needs", "running"]), "needs")
        self.assertEqual(epic.rollup(None, ["done"]), "done")
        self.assertEqual(epic.rollup("hold", ["hold"]), "hold")
        self.assertIsNone(epic.rollup(None, []))


class CountsTest(unittest.TestCase):
    def test_counts_by_state_and_column(self):
        rec = rec_with(("a", "queued", "o/r!1"), ("b", "started", "o/r#2"),
                       ("c", "started", "o/r#3"), ("d", "merged", "o/r#4"),
                       ("e", "proposed", None), ("f", "started", "o/r#6"))
        got = epic.counts(rec, {"b": "needs", "c": "running"})
        self.assertEqual(got, {"total": 6, "proposed": 1, "approved": 0, "queued": 1,
                               "starting": 0, "failed": 0, "running": 2, "needs": 1,
                               "hold": 0, "done": 0, "merged": 1, "gone": 0})


def with_status(rec, cid, status):
    """Records the status a started session reported, as sync writes it into `seen`."""
    epic.child(rec, cid)["seen"] = f"o/r#1|{status}|1"
    return rec


class StageTest(unittest.TestCase):
    def test_no_sessions_yet(self):
        rec = rec_with(("a", "proposed", None))
        self.assertEqual(epic.stage(rec, True, {})["text"], "Writing the plan · 1 proposed so far")
        got = epic.stage(rec_with(("a", "proposed", None), ("b", "proposed", None)), False, {})
        self.assertEqual(got["text"], "Plan ready · 2 sessions · you approve it")
        self.assertEqual(got["who"], "you")
        self.assertEqual(epic.stage(rec_with(("a", "proposed", None)), False, {})["text"],
                         "Plan ready · 1 session · you approve it")
        rec = epic.new_record("T")
        rec["approved_at"] = NOW
        self.assertEqual(epic.stage(rec, False, {})["text"],
                         "No sessions left · the orchestrator is next")
        self.assertEqual(epic.stage(epic.new_record("T"), False, {})["text"],
                         "Assessing the issue")

    def test_finished_when_the_orchestrator_reports_ready(self):
        rec = rec_with(("a", "merged", "o/r!1"), ("b", "started", "o/r!2"))
        got = epic.stage(rec, False, {"state": "ready"})
        self.assertEqual(got["text"], "Finished · 1/2 merged · you close the issue")
        self.assertEqual((got["id"], got["who"]), ("finished", "you"))

    def test_all_merged(self):
        rec = rec_with(("a", "merged", "o/r!1"), ("b", "merged", "o/r!2"))
        got = epic.stage(rec, False, {})
        self.assertEqual(got["text"], "All merged · 2/2 merged · the orchestrator wraps up")
        self.assertEqual(got["who"], "orchestrator")

    def test_stuck_sessions_need_you(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "started", "o/r!2"),
                                   ("c", "queued", None)), "a", "ready")
        with_status(rec, "b", "blocked")
        got = epic.stage(rec, False, {})
        self.assertEqual(got["text"], "Building · 1/3 ready · 1 session needs you")
        self.assertEqual(got["who"], "you")
        epic.child(rec, "c")["state"] = "started"
        with_status(rec, "c", "stalled")
        self.assertEqual(epic.stage(rec, False, {})["text"],
                         "Building · 1/3 ready · 2 sessions need you")

    def test_a_merged_session_makes_it_publishing(self):
        rec = with_status(rec_with(("a", "merged", "o/r!1"), ("b", "started", "o/r!2")),
                          "b", "blocked")
        self.assertEqual(epic.stage(rec, False, {})["text"],
                         "Publishing · 1/2 merged · 1 session needs you")

    def test_proposals_to_approve_while_the_orchestrator_is_silent(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "approved", None),
                                   ("c", "proposed", None), ("d", "proposed", None)), "a", "ready")
        got = epic.stage(rec, False, {})
        self.assertEqual(got["text"], "Building · 1/2 ready · you approve 2 more sessions")
        self.assertEqual(got["who"], "you")
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("c", "proposed", None)),
                          "a", "ready")
        self.assertEqual(epic.stage(rec, False, {})["text"],
                         "Building · 1/1 ready · you approve 1 more session")
        self.assertEqual(epic.stage(rec, True, {})["text"],
                         "Building · 1/1 ready · the orchestrator is next")

    def test_a_stale_ready_to_publish_gives_way_to_sessions_at_work(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "started", "o/r!2")),
                          "a", "ready")
        report = {"state": "blocked", "msg": "ready to publish\nmerge #1"}
        self.assertEqual(epic.stage(rec, False, report)["text"],
                         "Building · 1/2 ready · sessions at work")

    def test_ready_to_publish_with_every_session_ready(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "started", "o/r!2")),
                          "a", "ready")
        with_status(rec, "b", "ready")
        report = {"state": "blocked", "msg": "\n  Ready to publish\nmerge #1"}
        got = epic.stage(rec, False, report)
        self.assertEqual(got["text"], "Ready to publish · 2/2 ready · you merge and release")
        self.assertEqual((got["id"], got["who"]), ("publish", "you"))

    def test_a_held_session_waits_and_is_not_at_work(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "started", "o/r!2")),
                          "a", "ready")
        with_status(rec, "b", "held")
        got = epic.stage(rec, False, {"state": "blocked", "msg": "ready to publish"})
        self.assertEqual(got["text"], "Ready to publish · 2/2 ready · you merge and release")
        self.assertEqual(epic.stage(rec, False, {"state": "held"})["text"],
                         "Building · 1/2 ready · the orchestrator is next")

    def test_publishing_once_a_session_is_merged(self):
        rec = with_status(rec_with(("a", "merged", "o/r!1"), ("b", "started", "o/r!2")),
                          "b", "ready")
        got = epic.stage(rec, False, {"state": "blocked", "msg": "ready to publish"})
        self.assertEqual(got["text"], "Publishing · 1/2 merged · you do the steps left")

    def test_a_session_without_a_seen_counts_as_working(self):
        rec = rec_with(("a", "merged", "o/r!1"), ("b", "started", "o/r!2"))
        self.assertEqual(epic.stage(rec, False, {})["text"],
                         "Publishing · 1/2 merged · sessions at work")

    def test_queued_and_starting_sessions_are_at_work(self):
        rec = rec_with(("a", "queued", None), ("b", "starting", "o/r!2"))
        self.assertEqual(epic.stage(rec, False, {})["text"],
                         "Building · 0/2 ready · sessions at work")

    def test_a_failed_start_gives_the_orchestrator_next(self):
        rec = rec_with(("a", "failed", "o/r!1"))
        rec["approved_at"] = NOW
        got = epic.stage(rec, False, {})
        self.assertEqual(got["text"], "Building · 0/1 ready · the orchestrator is next")
        self.assertEqual(got["who"], "orchestrator")

    def test_gone_sessions_leave_the_total(self):
        rec = rec_with(("a", "merged", "o/r!1"), ("b", "gone", "o/r!2"))
        self.assertEqual(epic.stage(rec, False, {})["text"],
                         "All merged · 1/1 merged · the orchestrator wraps up")


class StageRulesTest(unittest.TestCase):
    """One case per rule of the amendment to decision 1's table, in its order."""

    def check(self, got, text, who, sid=None):
        self.assertEqual((got["text"], got["who"]), (text, who))
        if sid is not None:
            self.assertEqual(got["id"], sid)

    def test_1_a_stuck_session_needs_you(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "started", "o/r!2"),
                                   ("c", "queued", None)), "a", "ready")
        with_status(rec, "b", "blocked")
        self.check(epic.stage(rec, True, {}), "Building · 1/3 ready · 1 session needs you", "you")
        with_status(rec, "c", "stalled")
        epic.child(rec, "c")["state"] = "started"
        self.check(epic.stage(rec, True, {}), "Building · 1/3 ready · 2 sessions need you", "you")

    def test_2_proposals_to_approve_when_the_orchestrator_is_not_running(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("c", "proposed", None)), "a",
                          "ready")
        self.check(epic.stage(rec, False, {}), "Building · 1/1 ready · you approve 1 more session",
                   "you")
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "approved", None),
                                   ("c", "proposed", None), ("d", "proposed", None)), "a", "ready")
        self.check(epic.stage(rec, False, {}),
                   "Building · 1/2 ready · you approve 2 more sessions", "you")

    def test_2_all_merged_with_one_more_proposed(self):
        rec = rec_with(("a", "merged", "o/r!1"), ("b", "merged", "o/r!2"),
                       ("c", "merged", "o/r!3"), ("d", "proposed", None))
        self.check(epic.stage(rec, False, {}),
                   "All merged · 3/3 merged · you approve 1 more session", "you", "merged")

    def test_3_the_orchestrator_needs_you_only_while_it_is_not_running(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "approved", None)),
                          "a", "ready")
        for state in ("blocked", "stalled"):
            report = {"state": state, "msg": "need a decision on the schema"}
            self.check(epic.stage(rec, False, report),
                       "Building · 1/2 ready · the orchestrator needs you", "you")
            self.check(epic.stage(rec, True, report),
                       "Building · 1/2 ready · the orchestrator is next", "orchestrator")

    def test_4_finished_when_the_orchestrator_reports_ready(self):
        rec = rec_with(("a", "merged", "o/r!1"), ("b", "approved", None))
        self.check(epic.stage(rec, True, {"state": "ready", "msg": "done"}),
                   "Finished · 1/2 merged · you close the issue", "you", "finished")

    def test_5_a_session_at_work(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "started", "o/r!2")),
                          "a", "ready")
        self.check(epic.stage(rec, False, {}), "Building · 1/2 ready · sessions at work",
                   "sessions")

    def test_6_ready_to_publish_counts_held_as_ready(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "started", "o/r!2"),
                                   ("c", "started", "o/r!3")), "a", "ready")
        with_status(rec, "b", "ready")
        with_status(rec, "c", "held")
        self.check(epic.stage(rec, False, {"state": "blocked", "msg": "ready to publish"}),
                   "Ready to publish · 3/3 ready · you merge and release", "you", "publish")

    def test_7_ready_to_publish_with_a_merged_session(self):
        rec = rec_with(("a", "merged", "o/r!1"), ("b", "merged", "o/r!2"))
        self.check(epic.stage(rec, False, {"state": "blocked", "msg": "ready to publish"}),
                   "All merged · 2/2 merged · you do the steps left", "you", "merged")
        rec = with_status(rec_with(("a", "merged", "o/r!1"), ("b", "started", "o/r!2")),
                          "b", "ready")
        self.check(epic.stage(rec, False, {"state": "blocked", "msg": "ready to publish"}),
                   "Publishing · 1/2 merged · you do the steps left", "you", "publishing")

    def test_7_a_next_step_after_a_merge_is_read_as_publishing(self):
        rec = with_status(rec_with(("a", "merged", "o/r!1"), ("b", "started", "o/r!2"),
                                   ("c", "started", "o/r!3")), "b", "ready")
        with_status(rec, "c", "ready")
        self.check(epic.stage(rec, False, {"state": "blocked",
                                           "msg": "your next step: merge #217, now on main"}),
                   "Publishing · 1/3 merged · you do the steps left", "you", "publishing")

    def test_8_all_merged_waits_for_the_orchestrator(self):
        rec = rec_with(("a", "merged", "o/r!1"), ("b", "merged", "o/r!2"))
        self.check(epic.stage(rec, False, {}),
                   "All merged · 2/2 merged · the orchestrator wraps up", "orchestrator", "merged")

    def test_9_otherwise_the_orchestrator_is_next(self):
        rec = with_status(rec_with(("a", "started", "o/r!1"), ("b", "approved", None)),
                          "a", "ready")
        self.check(epic.stage(rec, False, {}), "Building · 1/2 ready · the orchestrator is next",
                   "orchestrator", "building")



class ChatTextTest(unittest.TestCase):
    """The plan an epic's chat shows, and the notices the engine types into it."""

    def rec(self, *children, rev=2):
        rec = rec_with(*children)
        rec["rev"] = rev
        return rec

    def test_no_plan_when_nothing_is_proposed(self):
        self.assertIsNone(epic.plan_text(self.rec(("a", "approved", None)), "o/r!1", {}))

    def test_the_plan_lists_the_proposed_sessions_and_the_orchestrator_s_end_lines(self):
        rec = self.rec(("a", "proposed", None), ("b", "proposed", None), ("c", "approved", None))
        text = epic.plan_text(rec, "o/r!1", {"state": "blocked", "msg":
                              "plan ready: 2 sessions\nOrder: a, then b\nAt the end you: merge"})
        self.assertEqual(text.split("\n"), [
            'Plan of o/r!1 "Memberbase 2.0", rev 2',
            "1. **a** (o/r, a): ",
            "2. **b** (o/r, b): ",
            "",
            "Order: a, then b",
            "At the end you: merge",
            "Already approved: c"])

    def test_without_the_end_lines_the_plan_says_the_orchestrator_did_not_say(self):
        rec = self.rec(("a", "proposed", None))
        text = epic.plan_text(rec, "o/r!1", {"state": "ready", "msg": "Order: a"})
        self.assertIn("(the orchestrator did not say what you will have to do at the end)", text)
        self.assertNotIn("Already approved", text)

    def check(self, got, key, text):
        self.assertEqual(got, (key, text))

    def test_a_plan_waiting_posts_its_plan_once_per_rev(self):
        rec = self.rec(("a", "proposed", None), ("b", "proposed", None))
        self.check(epic.notice(rec, {"id": "plan", "next": "you approve it"}, {}), "plan:2",
                   'Plan ready: 2 sessions (rev 2). Say "plan" to read it.')

    def test_more_proposals_after_an_approval_post_one_line(self):
        rec = self.rec(("a", "proposed", None), ("b", "started", "o/r#1"), rev=3)
        self.check(epic.notice(rec, {"id": "building", "next": "you approve 1 more session"}, {}),
                   "plan:3", '1 more session proposed (rev 3). Say "plan" to read them.')

    def test_one_session_needing_you_names_it(self):
        rec = with_status(self.rec(("a", "started", "o/r#1")), "a", "blocked")
        self.check(epic.notice(rec, {"id": "building", "next": "1 session needs you"}, {}),
                   "stuck:a:1", '1 session needs you: a. Say "status" for what it asks.')

    def test_several_sessions_needing_you_name_them_all(self):
        rec = with_status(self.rec(("a", "started", "o/r#1"), ("b", "started", "o/r#2")),
                          "b", "failed")
        rec = with_status(rec, "a", "blocked")
        self.check(epic.notice(rec, {"id": "building", "next": "2 sessions need you"}, {}),
                   "stuck:b:1", '2 sessions need you: a, b. Say "status" for what each one asks.')

    def test_a_session_stuck_again_later_posts_a_new_notice(self):
        rec = with_status(self.rec(("a", "started", "o/r#1")), "a", "blocked")
        self.assertEqual(epic.notice(rec, {"id": "building", "next": "1 session needs you"}, {})[0],
                         "stuck:a:1")
        rec["children"][0]["seen"] = "o/r#1|blocked|9"
        self.assertEqual(epic.notice(rec, {"id": "building", "next": "1 session needs you"}, {})[0],
                         "stuck:a:9")

    def test_answering_the_older_of_two_does_not_tell_the_other_again(self):
        rec = self.rec(("a", "started", "o/r#1"), ("b", "started", "o/r#2"))
        rec["children"][0]["seen"] = "o/r#1|blocked|100"
        rec["children"][1]["seen"] = "o/r#2|blocked|200"
        both = epic.notice(rec, {"id": "building", "next": "2 sessions need you"}, {})
        one = epic.notice(rec, {"id": "building", "next": "1 session needs you"}, {}, {"a"})
        self.assertEqual((both[0], one[0]), ("stuck:b:200", "stuck:b:200"))

    def test_the_same_stuck_episode_keeps_its_key(self):
        rec = with_status(self.rec(("a", "started", "o/r#1")), "a", "blocked")
        first = epic.notice(rec, {"id": "building", "next": "1 session needs you"}, {})
        self.assertEqual(epic.notice(rec, {"id": "building", "next": "1 session needs you"}, {}),
                         first)

    def test_the_orchestrator_needing_you_is_not_a_stuck_session(self):
        rec = self.rec(("a", "started", "o/r#1"))
        self.assertIsNone(epic.notice(rec, {"id": "building", "next": "the orchestrator needs you"},
                                      {"state": "working"}))

    def test_ready_to_publish_posts_once(self):
        rec = self.rec(("a", "merged", "o/r!1"))
        self.check(epic.notice(rec, {"id": "publish", "next": "you merge and release"}, {}),
                   "publish:2", "Ready to publish: everything works together on this machine. "
                                'Say "status" for your steps.')

    def test_a_finished_epic_posts_its_count_keyed_by_the_report(self):
        rec = self.rec(("a", "merged", "o/r!1"), ("b", "merged", "o/r!2"))
        self.check(epic.notice(rec, {"id": "finished", "progress": "2/2 merged"},
                               {"state": "ready", "at": 9}),
                   "finished:9", "Epic finished: 2/2 merged. Closing the issue is yours.")

    def test_a_next_step_line_is_posted_as_it_is(self):
        rec = self.rec(("a", "started", "o/r#1"))
        self.check(epic.notice(rec, {"id": "building", "next": "the orchestrator is next"},
                               {"state": "blocked", "at": 7,
                                "msg": "your next step: merge #217\nmore"}),
                   "step:7", "your next step: merge #217")

    def test_another_stop_is_posted_with_its_first_line(self):
        rec = self.rec(("a", "started", "o/r#1"))
        self.check(epic.notice(rec, {"id": "building", "next": "the orchestrator needs you"},
                               {"state": "stalled", "at": 8, "msg": "stuck on CI\nmore"}),
                   "step:8", 'The orchestrator needs you: stuck on CI. Say "status" for the rest.')

    def test_a_working_orchestrator_posts_nothing(self):
        rec = self.rec(("a", "started", "o/r#1"))
        self.assertIsNone(epic.notice(rec, {"id": "building", "next": "sessions at work"},
                                      {"state": "working"}))

    def test_your_next_step_wins_over_publish_before_anything_is_merged(self):
        rec = self.rec(("a", "started", "o/r#1"))
        self.check(epic.notice(rec, {"id": "publish", "next": "you merge and release"},
                               {"state": "blocked", "at": 4,
                                "msg": "your next step: merge #217"}),
                   "step:4", "your next step: merge #217")

    def test_a_plan_with_only_its_order_line_still_says_the_end_is_unknown(self):
        rec = self.rec(("a", "proposed", None))
        text = epic.plan_text(rec, "o/r!1", {"state": "blocked", "msg":
                              "plan ready: 1 session\nOrder: a"})
        self.assertIn("Order: a", text)
        self.assertIn("(the orchestrator did not say what you will have to do at the end)", text)

    def test_a_plan_report_with_neither_line_says_the_end_is_unknown(self):
        rec = self.rec(("a", "proposed", None))
        text = epic.plan_text(rec, "o/r!1", {"state": "blocked", "msg": "plan ready: 1 session"})
        self.assertTrue(text.endswith(
            "(the orchestrator did not say what you will have to do at the end)"))

    def test_a_ready_to_publish_report_is_not_a_next_step(self):
        rec = self.rec(("a", "merged", "o/r!1"), ("b", "started", "o/r#2"))
        self.assertIsNone(epic.notice(rec, {"id": "publishing", "next": "you do the steps left"},
                                      {"state": "blocked", "at": 3,
                                       "msg": "ready to publish: x"}))

class OwnedCapsTest(unittest.TestCase):
    """A capped session is the orchestrator's to decide on while it can act on the news, has
    not answered it, and the grace from the cap runs."""
    NOW = 10000

    def item(self, seen="o/r#1|capped|9900", **rec):
        rec_ = rec_with(("a", "started", "o/r#1"))
        epic.child(rec_, "a")["seen"] = seen
        rec_.update(rec)
        return {"session": "w5", "epic": rec_}

    def owned(self, item, report=None, held=False, now=None):
        return epic.owned_caps(item, report or {}, self.NOW if now is None else now, held)

    def test_within_the_grace_with_no_report_it_is_the_orchestrator_s(self):
        self.assertEqual(self.owned(self.item()), {"a"})

    def test_the_grace_runs_out_from_the_cap(self):
        item = self.item()
        self.assertEqual(self.owned(item, now=9900 + epic.EPIC_CAP_GRACE_SECS - 1), {"a"})
        self.assertEqual(self.owned(item, now=9900 + epic.EPIC_CAP_GRACE_SECS), set())
        stage = epic.stage(item["epic"], False, {}, set())
        self.assertEqual((stage["who"], stage["next"]), ("you", "1 session needs you"))
        self.assertEqual(epic.notice(item["epic"], stage, {})[0], "stuck:a:9900")

    def test_a_report_before_the_news_does_not_hand_it_over(self):
        item = self.item(news_sent_at=9950)
        self.assertEqual(self.owned(item, {"at": 9920}), {"a"})

    def test_a_report_after_the_cap_with_its_news_still_to_come_is_no_answer(self):
        item = self.item(news_sent_at=9500)
        self.assertEqual(self.owned(item, {"at": 9960}), {"a"})
        self.assertEqual(self.owned(item, {"at": 9960}, now=9900 + epic.EPIC_CAP_GRACE_SECS),
                         set())

    def test_a_report_after_the_news_hands_it_over(self):
        item = self.item(news_sent_at=9950)
        self.assertEqual(self.owned(item, {"at": 9960}), set())

    def test_a_report_from_before_the_cap_is_no_answer(self):
        self.assertEqual(self.owned(self.item(), {"at": 9000}), {"a"})

    def test_held_news_dropped_or_no_session_of_its_own_is_the_users_at_once(self):
        self.assertEqual(self.owned(self.item(), held=True), set())
        self.assertEqual(self.owned(self.item(news_held=True)), set())
        item = self.item()
        item["session"] = None
        self.assertEqual(self.owned(item), set())

    def test_a_session_no_longer_capped_is_nobody_s_to_grant(self):
        self.assertEqual(self.owned(self.item(seen="o/r#1|working|9900")), set())

    def test_a_second_cap_starts_a_new_grace(self):
        item = self.item(seen="o/r#1|capped|9900", news_sent_at=9920)
        self.assertEqual(self.owned(item, {"at": 9950}, now=9950), set())
        epic.child(item["epic"], "a")["seen"] = "o/r#1|capped|20000"
        self.assertEqual(self.owned(item, {"at": 9950}, now=20000 + 60), {"a"})

    def test_a_delivered_news_is_stamped_for_the_orchestrator_s_answer(self):
        item = self.item(news=["`a` reported `capped`"])
        state = {"items": {"E": item}}
        engine._apply_mark(state, "E", {"op": "epic-news"})
        self.assertEqual(item["epic"]["news"], [])
        self.assertGreater(item["epic"]["news_sent_at"], 0)

    def test_an_owned_cap_counts_as_answered_for_the_stage_and_the_notice(self):
        item = self.item()
        owned = self.owned(item)
        stage = epic.stage(item["epic"], False, {}, owned)
        self.assertEqual((stage["who"], stage["next"]), ("sessions", "sessions at work"))
        self.assertIsNone(epic.notice(item["epic"], stage, {}, owned))
        stage = epic.stage(item["epic"], False, {"state": "held", "at": 9960})
        self.assertEqual(stage["who"], "you")
        self.assertEqual(epic.notice(item["epic"], stage, {"state": "held", "at": 9960})[1],
                         '1 session needs you: a. Say "status" for what it asks.')


if __name__ == "__main__":
    unittest.main()
