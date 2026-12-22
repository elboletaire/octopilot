"""An issue item whose PR is on another branch is re-keyed to it when the PR is
mine and closes the item's issue or one of its sub-issues. A PR someone else
opened, a closed or declined one, one another item tracks or works, a sub-issue
another item owns, and an epic never count."""
import copy
import unittest
from unittest import mock

from tests import fake
import scan

ME = "octo-user"
REG = {"o/r": {"path": "/r", "base": "main"}}


ADDED = 1000  # when the items below were added (epoch)


def closer(number, issue, author=ME, state="OPEN", head=None, base="main",
           created=2000):
    """A sub_issues closer: PR `number` of o/r, closing the issue key `issue`,
    created at the epoch `created` (after ADDED unless said otherwise)."""
    return {"number": number, "repo": "o/r", "state": state,
            "head": head or f"feat/{number}", "base": base, "created": created,
            "author": author, "issue": issue}


def full_entry(entry):
    """A sub_issues entry with the keys the scan reads, from its closers."""
    closers = entry.get("closers", [])
    return {"issues": entry.get("issues", []),
            "prs": [f"o/r#{c['number']}" for c in closers], "closers": closers}


def item(branch="feat/x", **extra):
    it = {"mode": "fix", "branch": branch, "session": "w1", "review_rounds": 0,
          "added": ADDED}
    it.update(extra)
    return it


def scanned(items, sub, prs_on=None, home=(), declined=(), handled=()):
    """The items after one scan, with `sub` as the sub_issues answer. prs_on maps a
    branch to the PR number `gh pr list --head` finds on it."""
    prs_on = prs_on or {}
    sub = {root: full_entry(entry) for root, entry in sub.items()}

    def gh_json(args, cwd=None, default=None):
        if "--head" in args:
            head = args[args.index("--head") + 1]
            if head in prs_on:
                return [{"number": prs_on[head], "headRefName": head, "state": "OPEN",
                         "headRefOid": "abc1234", "baseRefName": "main", "repo": "o/r"}]
        return default
    state = copy.deepcopy(scan.EMPTY)
    state["items"] = items
    state["declined"] = list(declined)
    state["handled_merges"] = list(handled)
    with mock.patch.object(scan, "HOME_REPOS", ["o/r"]), \
            fake.fake_world(build_registry=REG, sub_issues=sub, gh_json=gh_json,
                            home_prs=lambda slug: [dict(p) for p in home]
                            if slug == "o/r" else []):
        scan.scan(state)
    return state["items"]


class ClosingPrTest(unittest.TestCase):
    def test_a_pr_on_another_branch_that_closes_the_issue_re_keys_the_item(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"issues": [], "prs": ["o/r#7"],
                                   "closers": [closer(7, "o/r!2")]}},
                        prs_on={"feat/7": 7})
        self.assertEqual(list(items), ["o/r#7"])
        self.assertEqual(items["o/r#7"]["branch"], "feat/7")
        self.assertEqual(items["o/r#7"]["prev_keys"], ["o/r!2"])

    def test_a_pr_closing_a_sub_issue_re_keys_the_item(self):
        items = scanned({"o/r!1": item()},
                        {"o/r!1": {"issues": ["o/r!2"], "prs": ["o/r#7"],
                                   "closers": [closer(7, "o/r!2")]}},
                        prs_on={"feat/7": 7})
        self.assertEqual(list(items), ["o/r#7"])

    def test_a_sub_issue_that_is_another_items_root_does_not_count(self):
        items = scanned({"o/r!1": item("feat/x"), "o/r!2": item("feat/y")},
                        {"o/r!1": {"issues": ["o/r!2"], "prs": ["o/r#7"],
                                   "closers": [closer(7, "o/r!2")]},
                         "o/r!2": {"issues": [], "prs": [], "closers": []}},
                        prs_on={"feat/7": 7})
        self.assertEqual(set(items), {"o/r!1", "o/r!2"})

    def test_someone_elses_pr_does_not_count(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"closers": [closer(7, "o/r!2", author="someone")]}},
                        prs_on={"feat/7": 7})
        self.assertEqual(list(items), ["o/r!2"])

    def test_a_closed_pr_does_not_count(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"closers": [closer(7, "o/r!2", state="CLOSED")]}},
                        prs_on={"feat/7": 7})
        self.assertEqual(list(items), ["o/r!2"])

    def test_a_declined_pr_does_not_count(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"closers": [closer(7, "o/r!2")]}},
                        prs_on={"feat/7": 7}, declined=["o/r#7"])
        self.assertEqual(list(items), ["o/r!2"])

    def test_a_pr_another_item_tracks_does_not_count(self):
        items = scanned({"o/r!2": item(), "o/r#7": item("feat/other", pr=7,
                                                        session="w2")},
                        {"o/r!2": {"closers": [closer(7, "o/r!2")]}},
                        prs_on={"feat/7": 7})
        self.assertEqual(set(items), {"o/r!2", "o/r#7"})

    def test_a_branch_another_item_works_does_not_count(self):
        found = scan.closing_pr(["o/r!2"], [closer(7, "o/r!2")], "o/r", ME,
                                set(), {"feat/7"}, set(), ADDED, set())
        self.assertIsNone(found)

    def test_of_a_chain_the_bottom_pr_is_taken(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"closers": [closer(7, "o/r!2", head="feat/7",
                                                     base="feat/8"),
                                               closer(8, "o/r!2", head="feat/8")]}},
                        prs_on={"feat/8": 8})
        self.assertEqual(list(items), ["o/r#8"])
        self.assertEqual(items["o/r#8"]["branch"], "feat/8")

    def test_a_merged_closer_from_before_the_item_is_not_taken(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"closers": [closer(7, "o/r!2", state="MERGED",
                                                     created=500)]}},
                        prs_on={"feat/7": 7})
        self.assertEqual(list(items), ["o/r!2"])

    def test_an_open_closer_from_before_the_item_is_not_taken(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"closers": [closer(7, "o/r!2", created=500)]}},
                        prs_on={"feat/7": 7})
        self.assertEqual(list(items), ["o/r!2"])

    def test_a_merged_closer_created_after_the_item_re_keys_it(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"closers": [closer(7, "o/r!2", state="MERGED")]}},
                        prs_on={"feat/7": 7})
        self.assertEqual(list(items), ["o/r#7"])

    def test_a_closer_whose_merge_was_handled_does_not_count(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"closers": [closer(7, "o/r!2", state="MERGED")]}},
                        prs_on={"feat/7": 7}, handled=["o/r#7"])
        self.assertEqual(list(items), ["o/r!2"])

    def test_a_closer_without_a_creation_time_does_not_count(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"closers": [closer(7, "o/r!2", created=None)]}},
                        prs_on={"feat/7": 7})
        self.assertEqual(list(items), ["o/r!2"])

    def test_a_reused_branch_answering_another_pr_does_not_re_key(self):
        items = scanned({"o/r!2": item()},
                        {"o/r!2": {"closers": [closer(7, "o/r!2")]}},
                        prs_on={"feat/7": 9})
        self.assertEqual(list(items), ["o/r!2"])

    def test_an_epic_is_never_re_keyed(self):
        items = scanned({"o/r!2": item(epic=True)},
                        {"o/r!2": {"closers": [closer(7, "o/r!2")]}},
                        prs_on={"feat/7": 7, "feat/x": 5},
                        home=[{"number": 5, "headRefName": "feat/x", "state": "OPEN",
                               "headRefOid": "abc1234", "baseRefName": "main",
                               "repo": "o/r"}])
        self.assertEqual(list(items), ["o/r!2"])

    def test_the_pr_pick_is_open_first_then_the_lowest_number(self):
        cands = [closer(9, "o/r!2", state="MERGED", head="feat/9"),
                 closer(12, "o/r!2", head="feat/12"),
                 closer(11, "o/r!2", head="feat/11")]
        found = scan.closing_pr(["o/r!2"], cands, "o/r", ME, set(), set(), set(),
                                ADDED, set())
        self.assertEqual(found["number"], 11)


if __name__ == "__main__":
    unittest.main()
