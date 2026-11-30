"""PR_OWNERS scopes the PR searches to owners; ISSUE_ORGS falls back to the same
derived owners. The fake gh answers `gh search prs --owner` like GitHub does."""
import copy
import unittest
from unittest import mock

from tests import fake
import scan

KINDS = ("rr", "as", "mine")  # review-requested, assignee, author searches


def pr(repo, number):
    return {"repo": repo, "number": number, "title": f"{repo}#{number}",
            "author": {"login": "someone"}, "url": f"https://x/{repo}/{number}",
            "headRefName": "feat/x", "assignees": []}


def github(prs):
    """A search_prs fake over the given PR rows, filtered by --owner."""
    def search(me, *flags):
        owner = flags[flags.index("--owner") + 1] if "--owner" in flags else None
        return [dict(p) for p in prs
                if owner is None or p["repo"].partition("/")[0] == owner]
    return search


def searches(world):
    """The flags of every search_prs call, without the viewer."""
    return [args[1:] for args, _ in world.named("search_prs")]


def owner_of(flags):
    return flags[flags.index("--owner") + 1] if "--owner" in flags else None


def scan_with(prs=(), registry=None, **answers):
    """scan() over an empty state, with the registry given as clones."""
    state = copy.deepcopy(scan.EMPTY)
    state["items"] = {}
    with fake.fake_world(search_prs=github(list(prs)),
                         build_registry=registry or {}, **answers) as world:
        found, _, _, _ = scan.scan(state)
    return found, world


class OwnersHelperTest(unittest.TestCase):
    def test_owners_are_the_registry_and_home_repos_owners(self):
        reg = {"alpha/app": {"path": "/a", "base": "main"},
               "alpha/lib": {"path": "/l", "base": "main"}}
        with mock.patch.object(scan, "HOME_REPOS", ["beta/site"]):
            self.assertEqual(scan.owners(reg), ["alpha", "beta"])

    def test_pr_scope_is_empty_when_nothing_derives(self):
        with mock.patch.object(scan, "PR_OWNERS", []), \
                mock.patch.object(scan, "HOME_REPOS", []):
            self.assertEqual(scan.pr_scope({}), [])

    def test_pr_scope_star_is_the_whole_account(self):
        with mock.patch.object(scan, "PR_OWNERS", ["alpha", "*"]):
            self.assertEqual(scan.pr_scope({"beta/x": {}}), ["*"])

    def test_merge_prs_keeps_one_row_per_repo_and_number(self):
        a = pr("alpha/app", 1)
        merged = scan.merge_prs([a, pr("alpha/app", 2)], [dict(a)])
        self.assertEqual(sorted(p["number"] for p in merged), [1, 2])


class PrScopeTest(unittest.TestCase):
    def test_star_searches_the_whole_account(self):
        with mock.patch.object(scan, "PR_OWNERS", ["*"]):
            _, world = scan_with()
        self.assertEqual(sorted(searches(world)), sorted([
            ("--review-requested=octo-user",),
            ("--assignee=octo-user",),
            ("--author=octo-user", "--no-assignee"),
        ]))

    def test_an_explicit_list_runs_each_search_once_per_owner(self):
        with mock.patch.object(scan, "PR_OWNERS", ["alpha", "beta"]):
            _, world = scan_with()
        flags = searches(world)
        self.assertEqual(len(flags), 6)
        for kind_flag in ("--review-requested=octo-user", "--assignee=octo-user",
                          "--author=octo-user"):
            owned = sorted(owner_of(f) for f in flags if kind_flag in f)
            self.assertEqual(owned, ["alpha", "beta"], kind_flag)
        self.assertTrue(all(owner_of(f) in ("alpha", "beta") for f in flags))

    def test_empty_derives_the_owners_from_the_clones_and_home_repos(self):
        registry = {"alpha/app": {"path": "/a", "base": "main"}}
        with mock.patch.object(scan, "PR_OWNERS", []), \
                mock.patch.object(scan, "HOME_REPOS", ["beta/site"]):
            _, world = scan_with(registry=registry)
        flags = searches(world)
        self.assertEqual(len(flags), 6)
        self.assertEqual({owner_of(f) for f in flags}, {"alpha", "beta"})

    def test_empty_with_nothing_to_derive_searches_no_prs(self):
        with mock.patch.object(scan, "PR_OWNERS", []), \
                mock.patch.object(scan, "HOME_REPOS", []):
            found, world = scan_with(prs=[pr("gamma/other", 2)])
        self.assertEqual(searches(world), [])
        self.assertEqual([k for kind, k, _ in found if kind == "UNCLONED"], [])

    def test_uncloned_rows_only_come_from_the_searched_owners(self):
        prs = [pr("alpha/app", 1), pr("gamma/other", 2)]
        with mock.patch.object(scan, "PR_OWNERS", ["alpha"]), \
                mock.patch.object(scan, "HOME_REPOS", []):
            found, _ = scan_with(prs=prs)
        uncloned = {k.split("#")[0] for kind, k, _ in found if kind == "UNCLONED"}
        self.assertEqual(uncloned, {"alpha/app"})

    def test_the_whole_account_still_reaches_other_owners(self):
        prs = [pr("alpha/app", 1), pr("gamma/other", 2)]
        with mock.patch.object(scan, "PR_OWNERS", ["*"]):
            found, _ = scan_with(prs=prs)
        uncloned = {k.split("#")[0] for kind, k, _ in found if kind == "UNCLONED"}
        self.assertEqual(uncloned, {"alpha/app", "gamma/other"})

    def test_a_duplicate_owner_searches_once_and_does_not_crash(self):
        with mock.patch.object(scan, "PR_OWNERS", ["alpha", "alpha"]):
            _, world = scan_with()
        flags = searches(world)
        self.assertEqual(len(flags), 3)
        self.assertEqual({owner_of(f) for f in flags}, {"alpha"})


class IssueOrgsTest(unittest.TestCase):
    def org_orgs(self, world):
        return [args[1] for args, _ in world.named("org_issues")]

    def test_issue_orgs_set_is_kept(self):
        with mock.patch.object(scan, "ISSUE_ORGS", ["vocdoni"]), \
                mock.patch.object(scan, "HOME_REPOS", ["beta/site"]):
            _, world = scan_with()
        self.assertEqual(self.org_orgs(world), [["vocdoni"]])

    def test_empty_issue_orgs_derives_the_same_owners(self):
        registry = {"alpha/app": {"path": "/a", "base": "main"}}
        with mock.patch.object(scan, "ISSUE_ORGS", []), \
                mock.patch.object(scan, "HOME_REPOS", ["beta/site"]):
            _, world = scan_with(registry=registry)
        self.assertEqual(self.org_orgs(world), [["alpha", "beta"]])


if __name__ == "__main__":
    unittest.main()
