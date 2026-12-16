"""The card's browser link: browse_url's order, the epic and stack lookup
(item_links), when a stored lookup is stale, and scan's storing of it."""
import copy
import json
import unittest
from unittest import mock

from tests import fake
import scan

KEY = "o/r#737"
ISSUE = "https://github.com/o/r/issues/714"
EPIC = "https://github.com/o/r/issues/700"
OTHER = "https://github.com/o/r/issues/900"


def answers(graphql=None, stacks=None, code=0):
    """The fakes for the lookup: graphql is the GraphQL call's stdout (a dict is
    dumped as JSON), code its exit status, stacks the REST answer of the stacks
    call. Other shell calls succeed with no output."""
    def sh(args, cwd=None, timeout=60):
        if args[:3] != ["gh", "api", "graphql"]:
            return (0, "", "")
        out = graphql if isinstance(graphql, str) else \
            json.dumps(graphql) if graphql is not None else ""
        return (code, out, "")

    def gh_json(args, cwd=None, default=None):
        return default if stacks is None else stacks
    return {"sh": sh, "gh_json": gh_json}


def closing(url, parent=None, total=0):
    """A GraphQL issue node, as closingIssuesReferences and issue() return it."""
    return {"url": url, "parent": {"url": parent} if parent else None,
            "subIssuesSummary": {"total": total}}


class BrowseUrlTest(unittest.TestCase):
    def test_the_stack_page_comes_first(self):
        it = {"pr": 737, "web": {"epic": EPIC, "stack": "S"}}
        self.assertEqual(scan.browse_url(KEY, it, "own"), "S")

    def test_a_single_pr_opens_itself_not_its_epic(self):
        it = {"pr": 737, "web": {"epic": EPIC, "stack": ""}}
        self.assertEqual(scan.browse_url(KEY, it, "own"), "own")
        self.assertEqual(scan.browse_url(KEY, it),
                         "https://github.com/o/r/pull/737")
        self.assertEqual(scan.browse_url("o/r!5", {"web": {"epic": EPIC}}),
                         "https://github.com/o/r/issues/5")

    def test_an_investigation_opens_its_pr_on_its_repo(self):
        it = {"pr": 7, "web": {"epic": EPIC}}
        self.assertEqual(scan.browse_url("o/r?look", it),
                         "https://github.com/o/r/pull/7")

    def test_an_investigation_with_no_pr_opens_its_epic(self):
        it = {"handed_from": "o/r!9", "web": {"epic": EPIC}}
        self.assertEqual(scan.browse_url("o/r?look", it), EPIC)

    def test_then_the_issue_it_was_handed_from(self):
        it = {"handed_from": "o/r!9"}
        self.assertEqual(scan.browse_url("o/r?look", it),
                         "https://github.com/o/r/issues/9")

    def test_then_the_last_pr_or_issue_it_was_known_by(self):
        it = {"prev_keys": ["o/r!3", "o/r#4"]}
        self.assertEqual(scan.browse_url("o/r?look", it),
                         "https://github.com/o/r/pull/4")

    def test_then_a_github_reference_in_the_question_or_instructions(self):
        it = {"question": "see https://github.com/a/b/pull/12 first"}
        self.assertEqual(scan.browse_url("o/r?look", it),
                         "https://github.com/a/b/issues/12")
        it = {"instructions": "compare with c/d#3"}
        self.assertEqual(scan.browse_url("o/r?look", it),
                         "https://github.com/c/d/issues/3")

    def test_a_reference_must_be_a_github_issue_or_pr_or_a_bare_ref(self):
        for text in ("see https://example.com/x/y/pull/3",
                     "the path a/b/c#12 is not a repo"):
            self.assertIsNone(scan.browse_url("o/r?look", {"question": text}),
                              text)

    def test_none_when_there_is_nothing(self):
        self.assertIsNone(scan.browse_url("o/r?look", None))
        self.assertIsNone(scan.browse_url("o/r?look", {"question": "no link"}))


class ItemLinksTest(unittest.TestCase):
    def test_the_parent_of_the_closed_issue_is_the_epic(self):
        data = {"data": {"r0": {"p0": {"closingIssuesReferences": {"nodes": [
            closing(ISSUE, EPIC)]}}}}}
        with fake.fake_world(**answers(data, stacks=[])):
            found = scan.item_links(KEY, {"pr": 737})
        self.assertEqual(found, {"epic": EPIC, "stack": ""})

    def test_an_issue_with_sub_issues_is_its_own_epic(self):
        data = {"data": {"r0": {"i0": closing(ISSUE, total=3)}}}
        with fake.fake_world(**answers(data, stacks=[])):
            found = scan.item_links("o/r!714", {})
        self.assertEqual(found, {"epic": ISSUE, "stack": ""})

    def test_a_null_alias_does_not_hide_a_later_candidates_epic(self):
        # gh exits 1 when an alias does not resolve, but prints the rest.
        data = {"data": {"r0": {"i0": None, "i1": closing(EPIC, OTHER),
                                "i2": closing(OTHER, EPIC)}}}
        it = {"prev_keys": ["o/r!600"], "handed_from": "o/r!800"}
        with fake.fake_world(**answers(data, stacks=[], code=1)):
            found = scan.item_links("o/r!714", it)
        self.assertEqual(found["epic"], OTHER)

    def test_previous_keys_are_asked_before_the_one_handed_from(self):
        data = {"data": {"r0": {"i0": None, "i1": closing(ISSUE, EPIC),
                                "i2": closing(OTHER, ISSUE)}}}
        it = {"prev_keys": ["o/r!600"], "handed_from": "o/r!800"}
        with fake.fake_world(**answers(data, stacks=[])):
            found = scan.item_links("o/r!714", it)
        self.assertEqual(found["epic"], EPIC)

    def test_the_stack_page_is_the_open_stack_by_its_number(self):
        stacks = [{"number": 5, "open": False}, {"number": 9, "open": True}]
        with fake.fake_world(**answers({"data": {}}, stacks=stacks)):
            found = scan.item_links(KEY, {"pr": 737})
        self.assertEqual(found["stack"], "https://github.com/o/r/stack/9")

    def test_a_stack_without_a_number_is_a_failed_lookup(self):
        with fake.fake_world(**answers({"data": {}}, stacks=[{"open": True}])):
            found = scan.item_links(KEY, {"pr": 737})
        self.assertIsNone(found["stack"])

    def test_no_stack_gives_an_empty_stack(self):
        with fake.fake_world(**answers({"data": {}}, stacks=[])):
            found = scan.item_links(KEY, {"pr": 737})
        self.assertEqual(found, {"epic": "", "stack": ""})

    def test_a_failed_lookup_is_none(self):
        with fake.fake_world(**answers(code=1)):
            found = scan.item_links(KEY, {"pr": 737})
        self.assertEqual(found, {"epic": None, "stack": None})

    def test_a_raising_lookup_is_a_failed_lookup(self):
        def boom(args, cwd=None, timeout=60):
            raise RuntimeError("gh went away")
        with fake.fake_world(sh=boom):
            found = scan.safe_links(KEY, {"pr": 737})
        self.assertEqual(found, {"epic": None, "stack": None})


class LinksStaleTest(unittest.TestCase):
    NOW = 1732530000

    def item(self, at=NOW, sig=None):
        it = {"pr": 737}
        it["web"] = {"sig": sig or scan.links_sig(KEY, it), "at": at}
        return it

    def test_no_stored_links_is_stale(self):
        self.assertTrue(scan.links_stale(KEY, {"pr": 737}, self.NOW))

    def test_fresh_links_for_the_same_pr_are_kept(self):
        self.assertFalse(scan.links_stale(KEY, self.item(), self.NOW))

    def test_a_changed_pr_or_stack_is_stale(self):
        self.assertTrue(scan.links_stale(KEY, self.item(sig="old"), self.NOW))

    def test_links_older_than_the_ttl_are_stale(self):
        at = self.NOW - scan.LINKS_TTL - 1
        self.assertTrue(scan.links_stale(KEY, self.item(at=at), self.NOW))


class ScanLinksTest(unittest.TestCase):
    def state(self, *keys):
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = "octo-user"
        state["items"] = {}
        for k in keys or [KEY]:
            pr = int(k.split("#")[1])
            state["items"][k] = {"mode": "fix", "branch": "feat/x", "pr": pr,
                                 "session": "w1", "added": 1, "last_seen": 1}
        return state

    def graphql_calls(self, world):
        return [args[0] for args, _ in world.named("sh")
                if args[0][:3] == ["gh", "api", "graphql"]]

    def test_links_are_stored_on_the_item(self):
        state = self.state()
        data = {"data": {"r0": {"p0": {"closingIssuesReferences": {"nodes": [
            closing(ISSUE, EPIC)]}}}}}
        with fake.fake_world(**answers(data, stacks=[])), \
                mock.patch("scan.time.time", return_value=1732530000.0):
            scan.scan(state, links=True)
        web = state["items"][KEY]["web"]
        self.assertEqual((web["epic"], web["stack"]), (EPIC, ""))
        self.assertEqual(web["at"], 1732530000 - scan.link_offset(KEY))

    def test_a_raising_lookup_does_not_fail_the_scan(self):
        state = self.state()

        def boom(args, cwd=None, timeout=60):
            if args[:3] == ["gh", "api", "graphql"]:
                raise RuntimeError("gh went away")
            return (0, "", "")
        with fake.fake_world(sh=boom):
            rows, _, _, _ = scan.scan(state, links=True)
        self.assertIsNotNone(rows)
        self.assertIsNone(state["items"][KEY]["web"]["epic"])

    def test_a_tick_looks_up_at_most_a_few_items(self):
        keys = [f"o/r#{n}" for n in range(1, scan.LINKS_PER_TICK + 4)]
        state = self.state(*keys)
        with fake.fake_world(**answers({"data": {}}, stacks=[])) as world:
            scan.scan(state, links=True)
        self.assertEqual(len(self.graphql_calls(world)), scan.LINKS_PER_TICK)

    def test_a_plain_scan_makes_no_graphql_call(self):
        with fake.fake_world(**answers({"data": {}}, stacks=[])) as world:
            scan.scan(self.state())
        self.assertEqual(self.graphql_calls(world), [])


class LinkOffsetTest(unittest.TestCase):
    def test_the_offset_is_stable_and_within_half_the_ttl(self):
        for k in ("o/r#1", "o/r#2", "o/r!3"):
            offset = scan.link_offset(k)
            self.assertEqual(offset, scan.link_offset(k))
            self.assertTrue(0 <= offset < scan.LINKS_TTL // 2)


if __name__ == "__main__":
    unittest.main()
