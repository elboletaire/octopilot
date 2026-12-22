"""A stack grows by the open PRs chained on its top layer: a fix stack silently,
a review-only stack with one review round for the new layer, once its session
is idle. A fork, a PR of the other mode or a declined one does not join."""
import contextlib
import copy
import io
import json
import os
import time
import unittest
from unittest import mock

from tests import fake
from tests.test_hold import state_with
import scan

ME = "octo-user"
OTHER = "reviewer"
KEY = "octo/app#5"
H5, H6, H7 = "1111111aaa", "2222222bbb", "3333333ccc"
TOKEN3 = f"{H5[:7]}+{H6[:7]}+{H7[:7]}"
T0 = "2026-11-10T10:00:00Z"


def row(number, head, base, author=OTHER, assignees=()):
    """A PR row as gh pr list gives it, in octo/app."""
    return {"number": number, "headRefName": head, "baseRefName": base,
            "headRefOid": H7, "repo": "octo/app", "state": "OPEN",
            "author": {"login": author},
            "assignees": [{"login": a} for a in assignees]}


def open_layers(*rows):
    """The open PRs of a stack: its #5 and #6, then the rows given."""
    return [row(5, "feat/x", "main"), row(6, "feat/y", "feat/x"), *rows]


def detail(oid, reviews=()):
    """GitHub's view of one layer at head `oid`, with our reviews on it."""
    return {"url": "https://github.com/octo/app/pull/1", "title": "Layer",
            "state": "OPEN", "isDraft": False, "headRefOid": oid,
            "headRefName": "feat/x", "statusCheckRollup": [],
            "reviews": list(reviews), "comments": [], "reviewRequests": [],
            "reviewDecision": None}


def ours(state, oid):
    return {"author": {"login": ME}, "state": state, "submittedAt": T0,
            "commit": {"oid": oid}, "body": "nit"}


def comment_item(**extra):
    """A stack of two others' PRs, #5 and #6, reviewed at their heads."""
    item = {"mode": "comment", "pr": 5, "branch": "feat/x", "session": "w1",
            "reviewed_sha": H5, "review_rounds": 1,
            "stack": [{"pr": 5, "branch": "feat/x"}, {"pr": 6, "branch": "feat/y"}]}
    item.update(extra)
    return item


def layer_details(over=None):
    """The layers as GitHub sees them: #5 and #6 reviewed by us, #7 not yet."""
    details = {5: detail(H5, [ours("CHANGES_REQUESTED", H5)]),
               6: detail(H6, [ours("CHANGES_REQUESTED", H6)]),
               7: detail(H7)}
    details.update(over or {})
    return details


def scan_all(state, details, stack_prs, live=None, search=()):
    """(rows, info, world) of one scan: every row, with the info and the calls."""
    info = {}
    answers = {"build_registry": {"octo/app": {"path": "/nonexistent/app"}},
               "pr_detail": lambda slug, number: details.get(number),
               "stack_prs": lambda slug: stack_prs,
               "search_prs": lambda me, *flags: list(search)}
    if live is not None:
        answers["all_live"] = live
    with fake.fake_world(**answers) as world:
        rows, _, _, _ = scan.scan(state, info=info)
    return rows, info, world


def for_key(rows, key=KEY):
    return [(kind, text) for kind, k, text in rows if k == key]


class GrowStackTest(unittest.TestCase):
    def test_one_pr_on_the_top_branch_is_appended(self):
        it = comment_item()
        added = scan.grow_stack(it, open_layers(row(7, "feat/z", "feat/y")), ME, {5, 6}, set())
        self.assertEqual(added, [7])
        self.assertEqual(it["stack"][-1], {"pr": 7, "branch": "feat/z"})
        self.assertEqual(it["new_layers"], [7])

    def test_a_chain_on_top_is_appended_in_one_call_bottom_up(self):
        it = comment_item()
        open_prs = open_layers(row(8, "feat/w", "feat/z"), row(7, "feat/z", "feat/y"))
        self.assertEqual(scan.grow_stack(it, open_prs, ME, {5, 6}, set()), [7, 8])
        self.assertEqual([layer["pr"] for layer in it["stack"]], [5, 6, 7, 8])
        self.assertEqual(it["new_layers"], [7, 8])

    def test_a_pr_on_a_branch_an_item_works_does_not_join(self):
        it = comment_item()
        open_prs = open_layers(row(7, "feat/z", "feat/y"))
        self.assertEqual(scan.grow_stack(it, open_prs, ME, {5, 6}, {"feat/x", "feat/z"}),
                         [])
        self.assertEqual(len(it["stack"]), 2)

    def test_two_prs_on_the_top_branch_are_a_fork_and_grow_nothing(self):
        it = comment_item()
        open_prs = open_layers(row(7, "feat/z", "feat/y"), row(9, "feat/q", "feat/y"))
        self.assertEqual(scan.grow_stack(it, open_prs, ME, {5, 6}, set()), [])
        self.assertEqual(len(it["stack"]), 2)
        self.assertNotIn("new_layers", it)

    def test_a_pr_of_the_other_mode_does_not_join(self):
        fix = {"mode": "fix", "pr": 5, "branch": "feat/x", "stack": [
            {"pr": 5, "branch": "feat/x"}, {"pr": 6, "branch": "feat/y"}]}
        self.assertEqual(scan.grow_stack(fix, open_layers(row(7, "feat/z", "feat/y")),
                                         ME, {5, 6}, set()), [])
        mine = open_layers(row(7, "feat/z", "feat/y", author=ME))
        self.assertEqual(scan.grow_stack(comment_item(), mine, ME, {5, 6}, set()), [])

    def test_a_tracked_pr_is_not_appended(self):
        it = comment_item()
        self.assertEqual(scan.grow_stack(it, open_layers(row(7, "feat/z", "feat/y")),
                                         ME, {5, 6, 7}, set()), [])
        self.assertEqual(len(it["stack"]), 2)

    def test_no_list_or_a_missing_top_layer_grows_nothing(self):
        self.assertEqual(scan.grow_stack(comment_item(), None, ME, {5, 6}, set()), [])
        self.assertEqual(scan.grow_stack(comment_item(), [], ME, {5, 6}, set()), [])
        open_prs = [row(7, "feat/z", "feat/y")]  # without #6, the top layer
        self.assertEqual(scan.grow_stack(comment_item(), open_prs, ME, {5, 6}, set()), [])

    def test_a_fix_stack_grows_without_a_new_layers_mark(self):
        fix = {"mode": "fix", "pr": 5, "branch": "feat/x", "stack": [
            {"pr": 5, "branch": "feat/x"}, {"pr": 6, "branch": "feat/y"}]}
        scan.grow_stack(fix, open_layers(row(7, "feat/z", "feat/y", author=ME)),
                        ME, {5, 6}, set())
        self.assertEqual(fix["stack"][-1]["pr"], 7)
        self.assertNotIn("new_layers", fix)


class GrowScanTest(unittest.TestCase):
    def test_a_growing_stack_gets_the_layer_and_no_proposal_for_it(self):
        state = state_with(comment_item())
        search = [row(7, "feat/z", "feat/y")]
        rows, info, world = scan_all(state, layer_details(),
                                     open_layers(row(7, "feat/z", "feat/y")),
                                     search=search)
        self.assertEqual([layer["pr"] for layer in state["items"][KEY]["stack"]],
                         [5, 6, 7])
        self.assertIn(("octo/app", 7), [args for args, _ in world.named("pr_detail")])
        self.assertEqual(info["grown"], [(KEY, [7])])
        self.assertEqual([k for _, k, _ in rows if k == "octo/app#7"], [])

    def test_without_the_list_the_same_pr_is_proposed(self):
        state = state_with(comment_item())
        search = [row(7, "feat/z", "feat/y")]
        rows, _, _ = scan_all(state, layer_details(), None, search=search)
        self.assertEqual(len(state["items"][KEY]["stack"]), 2)
        self.assertEqual([kind for kind, k, _ in rows if k == "octo/app#7"],
                         ["PROPOSE"])

    def test_an_issue_worker_branch_does_not_join_the_stack(self):
        state = state_with(comment_item())
        state["items"]["octo/app!9"] = {"mode": "fix", "branch": "feat/z",
                                        "session": "w2", "driver": "agent"}
        _, info, _ = scan_all(state, layer_details(),
                              open_layers(row(7, "feat/z", "feat/y")))
        self.assertEqual(info["grown"], [])
        self.assertEqual(len(state["items"][KEY]["stack"]), 2)

    def test_a_declined_pr_is_not_added(self):
        state = state_with(comment_item())
        state["declined"] = ["octo/app#7"]
        _, info, world = scan_all(state, layer_details(),
                                  open_layers(row(7, "feat/z", "feat/y")))
        self.assertEqual(len(state["items"][KEY]["stack"]), 2)
        self.assertEqual(info["grown"], [])
        self.assertNotIn(("octo/app", 7), [a for a, _ in world.named("pr_detail")])


class GrownRowsTest(unittest.TestCase):
    def grown(self, item=None, details=None, live=None):
        """(rows for KEY, state) of a stack that grows by #7 in this scan."""
        state = state_with(item or comment_item())
        rows, _, _ = scan_all(state, details or layer_details(),
                              open_layers(row(7, "feat/z", "feat/y")), live=live)
        return for_key(rows), state

    def test_a_new_layer_without_our_review_is_one_review_round(self):
        rows, state = self.grown()
        (kind, text), = rows
        self.assertEqual(kind, "REVIEW")
        self.assertIn("new layer #7", text)
        self.assertIn(f"head={TOKEN3} ", text)
        self.assertEqual(state["items"][KEY]["pending_rerequest"], TOKEN3)

    def test_a_reboot_that_marked_the_token_does_not_loop(self):
        item = comment_item(rerequest_head=TOKEN3, new_layers=[7])
        state = state_with(item)
        rows, _, _ = scan_all(state, layer_details(),
                              open_layers(row(7, "feat/z", "feat/y")))
        (kind, text), = for_key(rows)
        self.assertEqual(kind, "HOLD")
        self.assertIn("hold=author", text)
        self.assertNotIn("new_layers", state["items"][KEY])

    def test_our_review_on_the_new_layer_settles_it(self):
        details = layer_details({7: detail(H7, [ours("CHANGES_REQUESTED", H7)])})
        rows, state = self.grown(details=details)
        self.assertEqual([kind for kind, _ in rows], ["HOLD"])
        self.assertNotIn("new_layers", state["items"][KEY])

    def test_a_running_session_gets_no_review_yet(self):
        rows, state = self.grown(live={"w1": {"state": "running"}})
        self.assertEqual([kind for kind, _ in rows], ["WORKING"])
        self.assertEqual(state["items"][KEY]["new_layers"], [7])

    def test_at_the_round_limit_the_growth_is_capped(self):
        state = state_with(comment_item(review_rounds=3))
        rows, info, _ = scan_all(state, layer_details(),
                                 open_layers(row(7, "feat/z", "feat/y")))
        (kind, text), = for_key(rows)
        self.assertEqual(kind, "CAPPED")
        self.assertIn("cap=grew", text)
        self.assertIn("-> round limit reached: the stack grew (new layer #7)", text)
        self.assertEqual(info["capped"], [(KEY, 3, "grew")])

    def test_an_approved_stack_that_grows_is_not_done(self):
        details = layer_details({5: detail(H5, [ours("APPROVED", H5)]),
                                 6: detail(H6, [ours("APPROVED", H6)])})
        rows, _ = self.grown(details=details)
        self.assertEqual([kind for kind, _ in rows], ["REVIEW"])


class GrowLogTest(unittest.TestCase):
    def logged(self, kind):
        """The events of one kind written so far, in the scratch event log."""
        if not os.path.exists(scan.EVENTS_FILE):
            return []
        with open(scan.EVENTS_FILE) as fh:
            events = [json.loads(line) for line in fh]
        return [e for e in events if e["kind"] == kind]

    def test_a_capped_growth_is_logged_as_grew_not_a_request(self):
        state = state_with(comment_item(review_rounds=3))
        with fake.fake_world(pr_detail=lambda slug, number: layer_details().get(number),
                             stack_prs=lambda slug: open_layers(row(7, "feat/z", "feat/y"))):
            scan.save(state)
            with contextlib.redirect_stdout(io.StringIO()):
                scan.tick(["tick", "--quiet", "--plan"])
            capped = self.logged("capped")
        self.assertEqual([e["why"] for e in capped], ["grew"])

    def test_the_tick_logs_a_growth_once(self):
        state = state_with(comment_item())
        with fake.fake_world(pr_detail=lambda slug, number: layer_details().get(number),
                             stack_prs=lambda slug: open_layers(row(7, "feat/z", "feat/y"))):
            scan.save(state)
            with contextlib.redirect_stdout(io.StringIO()):
                scan.tick(["tick", "--quiet", "--plan"])
                scan.tick(["tick", "--quiet", "--plan"])
            grew = self.logged("stack-grew")
        self.assertEqual(grew, [{"at": mock.ANY, "kind": "stack-grew", "key": KEY,
                                 "added": "#7"}])

    def test_a_snapshot_logs_nothing_and_keeps_the_state(self):
        state = state_with(comment_item())
        before = copy.deepcopy(state)
        with fake.fake_world(pr_detail=lambda slug, number: layer_details().get(number),
                             stack_prs=lambda slug: open_layers(row(7, "feat/z", "feat/y"))):
            scan.snapshot(state)
            grew = self.logged("stack-grew")
        self.assertEqual(state, before)
        self.assertEqual(grew, [])


class SeededFixStackTest(unittest.TestCase):
    """An epic's child fix PR is a one-layer stack, so a PR of mine chained on it
    joins; with nothing chained it keeps no stack. An ordinary item is left alone."""

    def fix_item(self, **extra):
        item = {"mode": "fix", "pr": 5, "branch": "feat/x", "session": "w1",
                "driver": "agent", "review_rounds": 0, "parent": "octo/app!1"}
        item.update(extra)
        return item

    def test_a_pr_of_mine_chained_on_it_makes_a_two_layer_stack(self):
        state = state_with(self.fix_item())
        rows, info, _ = scan_all(
            state, {5: detail(H5), 6: detail(H6)},
            [row(5, "feat/x", "main", author=ME), row(6, "feat/y", "feat/x", author=ME)])
        self.assertEqual(state["items"][KEY]["stack"],
                         [{"pr": 5, "branch": "feat/x"}, {"pr": 6, "branch": "feat/y"}])
        self.assertEqual(info["grown"], [(KEY, [6])])

    def test_with_nothing_chained_the_seed_layer_is_dropped(self):
        state = state_with(self.fix_item())
        rows, info, _ = scan_all(state, {5: detail(H5)},
                                 [row(5, "feat/x", "main", author=ME)])
        self.assertNotIn("stack", state["items"][KEY])
        self.assertEqual(info["grown"], [])

    def test_an_ordinary_fix_item_with_a_chained_pr_is_left_as_it_was(self):
        now = int(time.time())
        item = {"mode": "fix", "pr": 5, "branch": "feat/x", "session": "w1",
                "driver": "agent", "review_rounds": 1, "last_seen": now - 60,
                "last_report": {"state": "ready", "sha": H5[:7], "at": now}}
        results = {}
        for chained in (False, True):
            prs = [row(5, "feat/x", "main", author=ME)]
            if chained:
                prs.append(row(6, "feat/y", "feat/x", author=ME))
            state = state_with(copy.deepcopy(item))
            rows, info, _ = scan_all(state, {5: detail(H5), 6: detail(H6)}, prs,
                                     live={})
            self.assertNotIn("stack", state["items"][KEY])
            self.assertEqual(info["grown"], [])
            results[chained] = for_key(rows)
        self.assertEqual(results[True], results[False])
        self.assertEqual([kind for kind, _ in results[False]], ["READY"])

    def test_a_comment_mode_single_pr_never_seeds(self):
        state = state_with({"mode": "comment", "pr": 5, "branch": "feat/x",
                            "session": "w1", "reviewed_sha": H5, "review_rounds": 1})
        scan_all(state, layer_details(),
                 [row(5, "feat/x", "main"), row(6, "feat/y", "feat/x")])
        self.assertNotIn("stack", state["items"][KEY])


if __name__ == "__main__":
    unittest.main()
