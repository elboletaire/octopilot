"""Pick next leaves out what a tracked item or an open PR already covers: an issue
an open PR closes, and the sub-issues and own PRs of a tracked issue. What is left
out is listed in the scan's `folded`, hidden key -> the PR or item it went to."""
import copy
import json
import unittest
from unittest import mock

from tests import fake
import scan

ME = "octo-user"
REG = {"o/r": {"path": "/r", "base": "main"}}


def ref(key):
    """A closingIssuesReferences entry for an issue key like o/x!3."""
    slug, _, number = key.partition("!")
    owner, _, name = slug.partition("/")
    return {"number": int(number), "repository": {"name": name,
                                                  "owner": {"login": owner}}}


def closer(number, issue, author=ME, repo="o/r", state="OPEN", head=None,
           base="main"):
    """A sub_issues closer: the PR `number` of `repo`, closing the issue key `issue`."""
    return {"number": number, "repo": repo, "state": state,
            "head": head or f"feat/{number}", "base": base, "created": None,
            "author": author, "issue": issue}


def review_asked(*numbers):
    """A search_prs that finds PRs `numbers` of o/r, by someone, review-requested from me."""
    def search(me, *flags):
        if not any(f.startswith("--review-requested") for f in flags):
            return []
        return [pr(n, author="someone") for n in numbers]
    return search


def pr(number, closes=(), author=ME, closing=True):
    row = {"number": number, "repo": "o/r", "headRefName": f"feat/{number}",
           "headRefOid": "abc1234", "baseRefName": "main", "state": "OPEN",
           "isDraft": False, "author": {"login": author}, "assignees": [],
           "url": f"https://github.com/o/r/pull/{number}", "title": f"PR {number}",
           "mergedAt": None}
    if closing:
        row["closingIssuesReferences"] = [ref(key) for key in closes]
    return row


def issue(number, repo="o/r"):
    return {"number": number, "repo": repo, "title": f"Issue {number}",
            "url": f"https://github.com/{repo}/issues/{number}"}


def tracked(key, **extra):
    item = {"mode": "fix", "branch": "feat/x", "session": "w1", "review_rounds": 0}
    item.update(extra)
    return {key: item}


def pick(prs=(), issues=(), org=(), items=None, declined=(), **answers):
    """scan() over the given PR rows, issues and tracked items, HOME_REPOS = o/r.
    -> (the PROPOSE and other picks as {key: kind}, folded, the world)."""
    state = copy.deepcopy(scan.EMPTY)
    state["items"] = items or {}
    state["declined"] = list(declined)
    info = {}
    answers.setdefault("sub_issues", {})
    with mock.patch.object(scan, "HOME_REPOS", ["o/r"]), \
            fake.fake_world(build_registry=REG,
                            home_prs=lambda slug: [dict(p) for p in prs]
                            if slug == "o/r" else [],
                            home_issues=lambda slug, me: [dict(i) for i in issues]
                            if slug == "o/r" else [],
                            org_issues=lambda me, orgs: [dict(i) for i in org],
                            **answers) as world:
        found, _, _, _ = scan.scan(state, info=info)
    kinds = {k: kind for kind, k, _ in found}
    return kinds, info["folded"], world


class IssueWithClosingPrTest(unittest.TestCase):
    def test_an_issue_an_open_pr_closes_is_folded_into_the_pr(self):
        kinds, folded, _ = pick(prs=[pr(5, ["o/r!2"])], issues=[issue(2)])
        self.assertEqual(kinds, {"o/r#5": "PROPOSE"})
        self.assertEqual(folded, {"o/r!2": "o/r#5"})

    def test_two_issues_closed_by_one_pr_leave_only_the_pr(self):
        kinds, folded, _ = pick(prs=[pr(309, ["o/r!280", "o/r!281"])],
                                issues=[issue(280), issue(281)])
        self.assertEqual(kinds, {"o/r#309": "PROPOSE"})
        self.assertEqual(folded, {"o/r!280": "o/r#309", "o/r!281": "o/r#309"})

    def test_an_issue_whose_closing_pr_is_declined_is_folded_too(self):
        kinds, folded, _ = pick(prs=[pr(5, ["o/r!2"])], issues=[issue(2)],
                                declined=["o/r#5"])
        self.assertEqual(kinds, {})
        self.assertEqual(folded, {"o/r!2": "o/r#5"})

    def test_an_issue_without_a_closing_pr_is_proposed(self):
        kinds, folded, _ = pick(prs=[pr(5)], issues=[issue(2)])
        self.assertEqual(kinds, {"o/r#5": "PROPOSE", "o/r!2": "PROPOSE"})
        self.assertEqual(folded, {})

    def test_a_pr_row_without_the_closing_field_does_not_break_the_scan(self):
        kinds, folded, _ = pick(prs=[pr(5, closing=False)], issues=[issue(2)])
        self.assertEqual(kinds, {"o/r#5": "PROPOSE", "o/r!2": "PROPOSE"})
        self.assertEqual(folded, {})


class SpunOffWorkTest(unittest.TestCase):
    def test_a_tracked_issue_hides_its_sub_issues_and_own_prs(self):
        sub = {"o/r!1": {"issues": ["o/r!2", "o/x!3"], "prs": ["o/r#4"]}}
        kinds, folded, world = pick(
            prs=[pr(4, ["o/r!2"])], org=[issue(3, "o/x")],
            issues=[issue(2)], items=tracked("o/r!1"), sub_issues=sub)
        self.assertNotIn("o/r#4", kinds)
        self.assertNotIn("o/r!2", kinds)
        self.assertNotIn("o/x!3", kinds)
        self.assertEqual(folded, {"o/r!2": "o/r!1", "o/x!3": "o/r!1",
                                  "o/r#4": "o/r!1"})
        self.assertEqual(world.named("sub_issues")[0][0], (["o/r!1"],))

    def test_a_re_keyed_owner_is_the_key_the_folds_point_at(self):
        sub = {"o/r!1": {"issues": ["o/r!2"], "prs": ["o/r#4"]}}
        items = {"o/r#9": {"mode": "fix", "pr": 9, "branch": "feat/x",
                           "session": "w1", "prev_keys": ["o/r!1"]}}
        kinds, folded, _ = pick(prs=[pr(4)], issues=[issue(2)], items=items,
                                sub_issues=sub)
        self.assertNotIn("o/r!2", kinds)
        self.assertNotIn("o/r#4", kinds)
        self.assertEqual(folded, {"o/r!2": "o/r#9", "o/r#4": "o/r#9"})

    def test_someone_elses_pr_on_a_sub_issue_is_still_proposed(self):
        sub = {"o/r!1": {"issues": ["o/r!2"], "prs": ["o/r#4"]}}
        kinds, folded, _ = pick(prs=[pr(4, ["o/r!2"], author="someone")],
                                issues=[issue(2)], items=tracked("o/r!1"),
                                sub_issues=sub, search_prs=review_asked(4))
        self.assertEqual(kinds["o/r#4"], "PROPOSE")
        self.assertEqual(folded, {"o/r!2": "o/r!1"})

    def test_a_failed_lookup_leaves_the_proposals_as_before(self):
        kinds, folded, _ = pick(issues=[issue(2), issue(5)],
                                items=tracked("o/r!1"), sub_issues={})
        self.assertEqual(kinds["o/r!2"], "PROPOSE")
        self.assertEqual(kinds["o/r!5"], "PROPOSE")
        self.assertEqual(folded, {})

    def test_an_issue_folds_into_a_closing_pr_that_is_not_declined(self):
        kinds, folded, _ = pick(prs=[pr(5, ["o/r!2"]), pr(6, ["o/r!2"])],
                                issues=[issue(2)], declined=["o/r#5"])
        self.assertEqual(kinds, {"o/r#6": "PROPOSE"})
        self.assertEqual(folded, {"o/r!2": "o/r#6"})

    def test_no_tracked_issue_means_no_sub_issue_lookup(self):
        _, _, world = pick(issues=[issue(2)])
        self.assertEqual(world.named("sub_issues"), [])


class LookupHelpersTest(unittest.TestCase):
    def test_closed_issue_keys_read_the_closing_references(self):
        row = pr(5, ["o/r!2", "o/x!3"])
        self.assertEqual(scan.closed_issue_keys(row), ["o/r!2", "o/x!3"])
        self.assertEqual(scan.closed_issue_keys(pr(6, closing=False)), [])

    def test_issue_roots_are_the_key_and_the_re_keyed_issues(self):
        it = {"prev_keys": ["o/r!1", "o/r#3", "o/r!1"]}
        self.assertEqual(scan.issue_roots("o/r#9", it), ["o/r!1"])
        self.assertEqual(scan.issue_roots("o/r!2", {}), ["o/r!2"])
        self.assertEqual(scan.issue_roots("o/r#9", {}), [])

    def test_sub_issues_reads_one_graphql_call_for_all_roots(self):
        data = {"data": {"r0": {"issue": {
            "closedByPullRequestsReferences": {"nodes": []},
            "subIssues": {"nodes": [{
                "number": 2, "repository": {"nameWithOwner": "o/r"},
                "closedByPullRequestsReferences": {"nodes": [
                    {"number": 4, "repository": {"nameWithOwner": "o/r"},
                     "state": "OPEN", "headRefName": "feat/4",
                     "baseRefName": "main", "author": {"login": ME}}]}}]}}}}}
        calls = []

        def sh(args, cwd=None, timeout=60):
            calls.append(args)
            return (1, json.dumps(data), "one alias failed")
        with mock.patch.object(scan, "sh", sh):
            found = scan.sub_issues(["o/r!1"])
        self.assertEqual(found, {"o/r!1": {"issues": ["o/r!2"], "prs": ["o/r#4"],
                                           "closers": [closer(4, "o/r!2")]}})
        self.assertEqual(len(calls), 1)
        self.assertIn('repository(owner:"o",name:"r")', calls[0][-1])

    def test_a_failed_sub_issues_call_is_empty(self):
        with mock.patch.object(scan, "sh", lambda *a, **k: (1, "", "boom")):
            self.assertEqual(scan.sub_issues(["o/r!1"]), {})

    def test_null_nodes_are_skipped(self):
        data = {"data": {"r0": {"issue": {
            "closedByPullRequestsReferences": {"nodes": [None]},
            "subIssues": {"nodes": [None, {
                "number": 2, "repository": {"nameWithOwner": "o/r"},
                "closedByPullRequestsReferences": {"nodes": [
                    None, {"number": 4, "repository": {"nameWithOwner": "o/r"},
                           "state": "OPEN", "headRefName": "feat/4",
                           "baseRefName": "main", "author": None}]}}]}}}}}
        with mock.patch.object(scan, "sh", lambda *a, **k: (1, json.dumps(data), "")):
            found = scan.sub_issues(["o/r!1"])
        self.assertEqual(found, {"o/r!1": {"issues": ["o/r!2"], "prs": ["o/r#4"],
                                           "closers": [closer(4, "o/r!2", author=None)]}})

    def test_a_closers_creation_time_is_its_epoch(self):
        self.assertEqual(scan.iso_epoch("1970-01-01T00:00:10Z"), 10)
        self.assertIsNone(scan.iso_epoch(None))
        self.assertIsNone(scan.iso_epoch("yesterday"))

    def test_a_raising_lookup_is_empty_for_the_tick(self):
        def boom(*args, **kwargs):
            raise RuntimeError("gh broke")
        with mock.patch.object(scan, "sh", boom):
            self.assertEqual(scan.safe_sub_issues(["o/r!1"]), {})


class WhosePickTest(unittest.TestCase):
    """A home repo's open PR is proposed only when it is the user's to handle."""

    def kind(self, author, assignees=(), **answers):
        row = dict(pr(4, author=author), assignees=[{"login": a} for a in assignees])
        kinds, _, _ = pick(prs=[row], **answers)
        return kinds.get("o/r#4")

    def test_someone_elses_pr_is_left_out(self):
        self.assertIsNone(self.kind("someone"))
        self.assertIsNone(self.kind("someone", ["someone"]))

    def test_a_pr_assigned_to_me_is_proposed(self):
        self.assertEqual(self.kind("someone", [ME]), "PROPOSE")
        self.assertEqual(self.kind("someone", ["someone", ME]), "PROPOSE")

    def test_a_pr_whose_review_is_asked_is_proposed(self):
        self.assertEqual(self.kind("someone", search_prs=review_asked(4)), "PROPOSE")

    def test_my_pr_is_proposed_until_it_is_assigned_to_someone_else(self):
        self.assertEqual(self.kind(ME), "PROPOSE")
        self.assertIsNone(self.kind(ME, ["someone"]))


if __name__ == "__main__":
    unittest.main()
