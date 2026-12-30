"""The batched PR read: its flattened details, the partial and whole failures, the
splits and pages, and the one call per batch of PR_BATCH PRs."""
import copy
import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor

from tests import fake
import scan

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "pr_batch_partial.json")
RESET = 1893456000
# fake_world replaces these with its own answers: the tests of the batch call the real ones.
real_pr_batches = scan.pr_batches
real_home_prs = scan.home_prs
real_stack_prs = scan.stack_prs
real_branch_pr = scan.branch_pr
real_gh_json = scan.gh_json


def pr_details(pairs, workers=4):
    """The detail of each pair, read by the real pr_batches."""
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = real_pr_batches(ex, pairs)
        return {pair: future.result() for pair, future in futures.items()}


def answer(body, remaining="4990"):
    """What `gh api -i graphql` prints: the status line, the headers, a blank line, the body."""
    return (f"HTTP/2.0 200 OK\nx-ratelimit-remaining: {remaining}\n"
            f"x-ratelimit-reset: {RESET}\n\n{json.dumps(body)}")


def empty_node(number):
    return {"number": number, "state": "OPEN", "headRefOid": "abc", "headRefName": "f",
            "baseRefName": "main", "isDraft": False, "url": "u", "title": "t",
            "reviewDecision": None, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
            "commits": {"nodes": []}, "reviews": {"totalCount": 0, "nodes": []},
            "comments": {"totalCount": 0, "nodes": []},
            "reviewRequests": {"totalCount": 0, "nodes": []}}


def pr_aliases(query):
    """(alias index, number) of each pullRequest in a batch query."""
    return [(int(i), int(number)) for i, number in
            re.findall(r"p(\d+): pullRequest\(number: (\d+)\)", query)]


def gh_answers_with(body_for):
    """A fake `sh` for the batch calls: body_for(query) answers each, and calls is the
    number of PRs each call asked for."""
    calls = []

    def gh_answer(args, cwd=None, timeout=None):
        query = args[-1].split("=", 1)[1]
        calls.append(len(pr_aliases(query)))
        return 0, answer(body_for(query)), ""
    return calls, gh_answer


def node_answer(query):
    """A response with one empty node per PR of the query, under the repo alias r0."""
    return {"data": {"r0": {f"p{i}": empty_node(number)
                            for i, number in pr_aliases(query)}}}


class FlattenTest(unittest.TestCase):
    def fixture(self):
        with open(FIXTURE) as fh:
            return json.load(fh)

    def test_a_batched_node_has_the_fields_gh_pr_view_gives(self):
        sample = self.fixture()["response"]["data"]["r0"]["p1"]
        d = scan.flatten_pr(sample)
        self.assertEqual({k: d[k] for k in ("number", "state", "headRefName", "baseRefName",
                                            "mergeable", "mergeStateStatus")},
                         {"number": 23, "state": "MERGED", "headRefName": "pr-create-improve",
                          "baseRefName": "prototype", "mergeable": "CONFLICTING",
                          "mergeStateStatus": "DIRTY"})
        self.assertEqual(d["reviews"], sample["reviews"]["nodes"])
        self.assertEqual(d["reviewRequests"],
                         [{"__typename": "User", "login": "probablycorey"}])
        self.assertEqual(d["statusCheckRollup"], [])
        self.assertEqual(scan.checks_of(d), "none")

    def test_the_decisions_read_the_flattened_node(self):
        d = scan.flatten_pr(self.fixture()["response"]["data"]["r0"]["p1"])
        self.assertFalse(scan.review_asked(d, "someone"))
        self.assertTrue(scan.review_asked(
            dict(d, isDraft=False, reviewRequests=[{"__typename": "Team", "name": "core",
                                                    "slug": "core"}]), "someone"))
        self.assertIsNone(scan.own_decision(d, "mislav"))

    def test_checks_flatten_to_the_fields_checks_of_reads(self):
        node = empty_node(9)
        node["commits"] = {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {
            "totalCount": 2, "nodes": [
                {"__typename": "CheckRun", "name": "ci", "status": "COMPLETED",
                 "conclusion": "FAILURE"},
                {"__typename": "StatusContext", "context": "lint", "state": "PENDING"}]}}}}]}
        d = scan.flatten_pr(node)
        self.assertEqual(d["statusCheckRollup"],
                         [{"conclusion": "FAILURE"}, {"state": "PENDING"}])
        self.assertEqual(scan.checks_of(d), "fail")

    def test_a_list_past_its_page_is_read_by_pr_detail(self):
        node = empty_node(9)
        node["reviews"]["totalCount"] = 101
        self.assertTrue(scan.cut_list(node))
        self.assertFalse(scan.cut_list(empty_node(9)))


class PrDetailsTest(unittest.TestCase):
    def setUp(self):
        del scan.GH_FAILS[:], scan.GH_RESETS[:]

    def test_a_partial_null_fails_only_its_own_prs(self):
        with open(FIXTURE) as fh:
            fixture = json.load(fh)
        pairs = [tuple(p) for p in fixture["pairs"]]
        with fake.fake_world(sh=(0, answer(fixture["response"]), "")):
            got = pr_details(pairs)
        self.assertIsNone(got[("cli/cli", 2)])
        self.assertIsNone(got[("cli/cli", 4)])
        self.assertEqual(got[("cli/cli", 23)]["state"], "MERGED")
        self.assertEqual(len(scan.GH_FAILS), 2)
        self.assertIn("cli/cli#2", scan.GH_FAILS[0])

    def test_a_rate_limit_body_fails_every_pr_and_keeps_the_reset(self):
        body = {"data": None, "errors": [{"type": "RATE_LIMITED",
                                          "message": "API rate limit exceeded"}]}
        pairs = [("octo/app", 1), ("octo/app", 2)]
        with fake.fake_world(sh=(0, answer(body, remaining="0"), "")):
            got = pr_details(pairs)
        self.assertEqual(got, {pair: None for pair in pairs})
        self.assertEqual(scan.GH_RESETS, [RESET])
        self.assertTrue(any(scan.RATE_LIMIT.search(line) for line in scan.GH_FAILS))

    def test_a_refused_batch_is_the_header_reset_of_the_record(self):
        def refused(ex, pairs):
            scan.GH_FAILS.append("GraphQL: API rate limit already exceeded")
            scan.GH_RESETS.append(RESET)
            return {pair: fake._Ready(None) for pair in pairs}
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = "octo-user"
        state["items"] = {"octo/app#5": {"mode": "fix", "pr": 5, "branch": "feat/5",
                                         "session": "w5", "review_rounds": 0,
                                         "reviewed_sha": "abc"}}
        with fake.fake_world(pr_batches=refused, sh=(0, "", "")) as world:
            scan.scan(state)
        self.assertEqual(state["github"]["why"], "rate-limit")
        self.assertEqual(state["github"]["until"], RESET)
        self.assertEqual(world.named("pr_batches")[0][0][1], [("octo/app", 5)])

    def test_a_batch_GitHub_calls_too_large_is_split(self):
        def body_for(query):
            if len(pr_aliases(query)) > 2:
                return {"data": None, "errors": [{"message":
                        "This query exceeds the maximum node limit."}]}
            return node_answer(query)
        calls, gh_answer = gh_answers_with(body_for)
        pairs = [("octo/app", n) for n in range(1, 5)]
        with fake.fake_world(sh=gh_answer):
            got = pr_details(pairs)
        self.assertEqual(calls, [4, 2, 2])
        self.assertEqual(sorted(got), sorted(pairs))
        self.assertTrue(all(got[p]["number"] == p[1] for p in pairs))

    def test_a_cut_list_is_read_by_pr_detail(self):
        def body_for(query):
            body = node_answer(query)
            body["data"]["r0"]["p0"]["reviews"]["totalCount"] = 101
            return body
        _, gh_answer = gh_answers_with(body_for)
        with fake.fake_world(sh=gh_answer, pr_detail=lambda slug, number: {"number": number,
                                                                          "paged": False}) \
                as world:
            got = pr_details([("octo/app", 7)])
        self.assertEqual(got, {("octo/app", 7): {"number": 7, "paged": False}})
        self.assertEqual(len(world.named("pr_detail")), 1)

    def test_forty_five_prs_make_three_calls(self):
        calls, gh_answer = gh_answers_with(node_answer)
        pairs = [("octo/app", n) for n in range(1, 46)]
        with fake.fake_world(sh=gh_answer):
            got = pr_details(pairs)
        self.assertEqual(sorted(calls), [5, 20, 20])
        self.assertEqual(len(got), 45)

    def test_a_result_with_remaining_zero_keeps_its_data(self):
        node = empty_node(5)
        out = answer({"data": {"r0": {"p0": node}}}, remaining="0")
        with fake.fake_world(sh=(0, out, "")):
            got = pr_details([("octo/app", 5)])
        self.assertEqual(got[("octo/app", 5)]["number"], 5)
        self.assertEqual(scan.GH_RESETS, [RESET])
        self.assertEqual(scan.GH_FAILS, [])

    def test_a_refusal_leaves_the_batches_not_yet_started_unread(self):
        calls = []

        def gh_answer(args, cwd=None, timeout=None):
            calls.append(len(pr_aliases(args[-1])))
            return 0, answer({"data": None, "errors": [{"type": "RATE_LIMITED",
                                                        "message": "limit"}]}, "0"), ""
        pairs = [("octo/app", n) for n in range(1, 46)]
        with fake.fake_world(sh=gh_answer):
            got = pr_details(pairs, workers=1)
        self.assertEqual(calls, [20])
        self.assertEqual(got, {pair: None for pair in pairs})

    def test_home_prs_stack_prs_and_branch_pr_ask_gh_for_their_own_json_fields(self):
        asked = []

        def gh_answer(args, cwd=None, timeout=None):
            asked.append(args)
            return 0, "[]", ""
        with fake.fake_world(sh=gh_answer, gh_json=real_gh_json):
            real_home_prs("octo/app")
            real_stack_prs("octo/app")
            real_branch_pr("octo/app", "feat/x")
        fields = [args[args.index("--json") + 1] for args in asked]
        self.assertEqual(len(fields), 3)
        for value in fields:
            self.assertNotIn("pullRequest", value)
            self.assertTrue(value.startswith("number,headRefName,"), value)

    def test_an_answer_of_an_unexpected_shape_leaves_its_prs_unread(self):
        for body in ({"data": {"r0": {"p0": None}}, "errors": ["boom"]},
                     {"data": {"r0": []}}, {"data": {"r0": {"p0": "x"}}}):
            del scan.GH_FAILS[:]
            with self.subTest(body=body), fake.fake_world(sh=(0, answer(body), "")):
                self.assertEqual(pr_details([("octo/app", 5)]), {("octo/app", 5): None})
                self.assertEqual(len(scan.GH_FAILS), 1)

    def test_a_scan_reads_its_rows_from_the_real_batches(self):
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = "octo-user"
        state["items"] = {f"octo/app#{n}": {"mode": "fix", "pr": n, "branch": f"feat/{n}",
                                            "session": f"s{n}", "review_rounds": 0,
                                            "reviewed_sha": "abc"} for n in (5, 6)}
        refusal = {"data": None, "errors": [{"type": "RATE_LIMITED", "message": "limit"}]}
        calls, good = gh_answers_with(node_answer)
        with fake.fake_world(sh=good, pr_batches=real_pr_batches) as world:
            read, _, _, _ = scan.scan(state, read_all=True)
            self.assertEqual(world.named("pr_detail"), [])
        with fake.fake_world(sh=(0, answer(refusal, "0"), ""), pr_batches=real_pr_batches):
            carried, _, _, _ = scan.scan(state, read_all=True)
        self.assertEqual(calls, [2])
        for rows, old in ((read, False), (carried, True)):
            marks = {key: "read_at=" in extra for _, key, extra in rows
                     if key in state["items"]}
            self.assertEqual(marks, {"octo/app#5": old, "octo/app#6": old})

    def test_one_scan_reads_its_details_in_one_batch(self):
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = "octo-user"
        state["items"] = {f"octo/app#{n}": {"mode": "fix", "pr": n, "branch": f"feat/{n}",
                                            "session": f"s{n}", "review_rounds": 0,
                                            "reviewed_sha": "abc"}
                          for n in (5, 6, 7)}
        with fake.fake_world(pr_detail=lambda slug, number: None) as world:
            scan.scan(state)
        batches = world.named("pr_batches")
        self.assertEqual(len(batches), 1)
        self.assertEqual(sorted(batches[0][0][1]),
                         [("octo/app", 5), ("octo/app", 6), ("octo/app", 7)])
        self.assertEqual(world.named("pr_detail"), [(("octo/app", n), {}) for n in (5, 6, 7)])


if __name__ == "__main__":
    unittest.main()
