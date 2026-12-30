"""Failed GitHub reads: a card keeps its last row, a failed list is None and keeps
its last good answer, and one good scan clears every mark."""
import contextlib
import copy
import io
import json
import unittest
from unittest import mock

from tests import fake
import scan

ME = "octo-user"
KEY = "octo/app#5"
ISSUE_KEY = "octo/app!7"
HEAD = "2222222bbbb"
T = 1_000_000
REFUSED = ("HTTP/2.0 403 Forbidden\nx-ratelimit-remaining: 0\n"
           "x-ratelimit-reset: 1893456000\n\n{}")


ISSUE = {"number": 7, "repo": "octo/app", "title": "Thing",
         "repository": {"nameWithOwner": "octo/app"},
         "url": "https://github.com/octo/app/issues/7"}


class FakeBackend:
    name = "herdr"
    prefix = "herdr:"


def detail(**extra):
    d = {"url": "https://github.com/octo/app/pull/5", "title": "Fix it",
         "state": "OPEN", "isDraft": False, "headRefOid": HEAD,
         "headRefName": "feat/x", "statusCheckRollup": [], "reviews": [],
         "comments": [], "reviewRequests": [], "reviewDecision": None}
    d.update(extra)
    return d


def fix_item(**extra):
    item = {"mode": "fix", "pr": 5, "branch": "feat/x", "session": "w1",
            "review_rounds": 0, "reviewed_sha": HEAD}
    item.update(extra)
    return item


def state_with(item, key=KEY):
    state = copy.deepcopy(scan.EMPTY)
    state["me"] = ME
    state["items"] = {key: item}
    return state


def scan_once(state, read_all=False, **answers):
    """(rows, the fake world) of one scan of state; read_all makes every read again."""
    with fake.fake_world(**answers) as world:
        rows, _, _, _ = scan.scan(state, read_all=read_all)
    return rows, world


def age_cache():
    """Make every stored GitHub answer old, so the next scan reads again."""
    with open(scan.GITHUB_CACHE) as fh:
        doc = json.load(fh)
    for got in doc["reads"].values():
        got["at"] = 0
    with open(scan.GITHUB_CACHE, "w") as fh:
        json.dump(doc, fh)


def row_of(rows, key=KEY):
    return next((kind, extra) for kind, k, extra in rows if k == key)


def snapshot_of(rows):
    """snapshot_doc of rows, with no details, meta or live agents."""
    state = copy.deepcopy(scan.EMPTY)
    info = {"details": {}, "meta": {}, "live": {}}
    return scan.snapshot_doc(state, state, rows, 0, 0, 0, info)


def issue_rows(rows):
    return [r for r in rows if r[1] == ISSUE_KEY]


class CarriedRowTest(unittest.TestCase):
    def test_a_card_keeps_its_last_row_while_its_detail_is_unread(self):
        state = state_with(fix_item())
        rows, _ = scan_once(state, pr_detail=lambda slug, number: detail())
        kind, extra = row_of(rows)
        self.assertEqual(kind, "READY")
        self.assertNotIn("read_at=", extra)

        rows, _ = scan_once(state, read_all=True,
                            pr_detail=lambda slug, number: None)
        carried_kind, carried_extra = row_of(rows)
        self.assertEqual(carried_kind, "READY")
        self.assertTrue(carried_extra.startswith("read_at="))
        self.assertIn(extra, carried_extra)
        self.assertIn(KEY, state["items"])
        self.assertEqual(state["github"]["cards"], 1)
        self.assertFalse(state["github"]["lists"])

    def test_one_good_scan_clears_every_mark(self):
        state = state_with(fix_item())
        scan_once(state, pr_detail=lambda slug, number: detail())
        scan_once(state, read_all=True, pr_detail=lambda slug, number: None)
        rows, _ = scan_once(state, read_all=True,
                            pr_detail=lambda slug, number: detail())
        self.assertNotIn("read_at=", row_of(rows)[1])
        self.assertNotIn("github", state)

    def test_the_snapshot_carries_the_stale_mark_and_the_card_title(self):
        state = state_with(fix_item())
        scan_once(state, pr_detail=lambda slug, number: detail())
        with fake.fake_world(pr_detail=lambda slug, number: None) as world:
            snap = scan.snapshot(state)
        row = next(r for r in snap["rows"] if r["key"] == KEY)
        self.assertEqual(row["kind"], "READY")
        self.assertGreater(row["stale"], 0)
        self.assertEqual(row["title"], "Fix it")
        self.assertEqual(row["head"], HEAD[:7])
        self.assertEqual(snap["github"]["cards"], 1)
        self.assertTrue(world.named("pr_detail"))

    def test_an_item_never_read_is_working_not_read_from_github(self):
        rows, _ = scan_once(state_with(fix_item()),
                            pr_detail=lambda slug, number: None)
        kind, extra = row_of(rows)
        self.assertEqual(kind, "WORKING")
        self.assertIn("read_at=0", extra)
        self.assertIn("not read from GitHub yet", extra)

    def test_an_unread_item_is_not_untracked_when_its_session_is_gone(self):
        state = state_with(fix_item(pr=5))
        answers = {"pr_detail": lambda slug, number: None,
                   "all_sessions": ([], {"herdr"}, set()),
                   "backend_for": lambda session: FakeBackend()}
        rows, _ = scan_once(state, **answers)
        self.assertIn(KEY, state["items"])
        self.assertNotIn("GONE", [kind for kind, _, _ in rows])

    def test_a_comment_stack_held_by_you_keeps_its_hold_with_a_layer_unread(self):
        hold = {"by": "you", "reason": "waiting", "since": T, "head": "x",
                "requested": False, "approved": False, "draft": False}
        item = {"mode": "comment", "pr": 5, "branch": "feat/x", "session": "w1",
                "stack": [{"pr": 4, "branch": "feat/w"},
                          {"pr": 5, "branch": "feat/x"}],
                "hold": hold}
        state = state_with(item)
        rows, _ = scan_once(state, pr_detail=lambda slug, number:
                            detail() if number == 5 else None)
        kind, extra = row_of(rows)
        self.assertEqual(kind, "HOLD")
        self.assertIn("hold=you", extra)
        self.assertEqual(state["items"][KEY]["hold"], hold)

    def test_a_carried_row_of_a_woken_card_says_back_from_hold_once(self):
        state = state_with(fix_item(hold={"by": "you", "reason": "waiting",
                                          "since": T, "head": HEAD,
                                          "requested": False, "approved": False,
                                          "draft": False}))
        approved = detail(reviewDecision="APPROVED")
        rows, _ = scan_once(state, pr_detail=lambda slug, number: approved)
        self.assertIn("back from hold", row_of(rows)[1])
        rows, _ = scan_once(state, pr_detail=lambda slug, number: None)
        self.assertEqual(row_of(rows)[1].count("back from hold"), 1)


class CarriedMarkTest(unittest.TestCase):
    def test_a_moved_draft_keeps_its_own_stale_field_apart_from_the_read_mark(self):
        draft = ("mode=comment session=w1 head=2222222 drafted=1 verdict=x "
                 "comments=1 stale=#5 -> review ready")
        snap = snapshot_of([("PUBLISH", KEY, draft)])
        row = snap["rows"][0]
        self.assertEqual(row["fields"]["stale"], "#5")
        self.assertNotIn("stale", row)

    def test_a_carried_moved_draft_keeps_both_meanings(self):
        draft = ("mode=comment session=w1 head=2222222 drafted=1 verdict=x "
                 "comments=1 stale=#5 -> review ready")
        item = {"mode": "comment", "session": "w1",
                "last_row": {"kind": "PUBLISH", "extra": draft, "at": T, "show": {}}}
        kind, extra = scan.carried_row(item, "session=w1")
        self.assertEqual(kind, "PUBLISH")
        snap = snapshot_of([(kind, KEY, extra)])
        row = snap["rows"][0]
        self.assertEqual(row["stale"], T)
        self.assertEqual(row["fields"]["stale"], "#5")
        self.assertEqual(row["fields"]["read_at"], str(T))


class HeldRowTest(unittest.TestCase):
    def test_a_last_hold_the_user_has_lifted_is_not_carried_as_a_hold(self):
        item = {"mode": "fix", "session": "w1",
                "last_row": {"kind": "HOLD", "extra": "mode=fix hold=you",
                             "at": T, "show": {}}}
        kind, extra = scan.carried_row(item, "session=w1")
        self.assertEqual(kind, "WORKING")
        self.assertIn("read_at=0", extra)


class StackTest(unittest.TestCase):
    def test_a_fix_stack_with_one_unread_layer_is_carried(self):
        item = fix_item(pr=5, stack=[{"pr": 4, "branch": "feat/w"},
                                     {"pr": 5, "branch": "feat/x"}])
        def pr_detail(slug, number):
            return detail() if number == 5 else None
        rows, _ = scan_once(state_with(item), pr_detail=pr_detail)
        kind, extra = row_of(rows)
        self.assertEqual(kind, "WORKING")
        self.assertIn("read_at=0", extra)
        self.assertNotIn("detail unavailable", extra)

    def test_a_stack_list_that_failed_is_not_the_pick_list(self):
        item = fix_item(stack=[{"pr": 5, "branch": "feat/x"}])
        state = state_with(item)
        scan_once(state, pr_detail=lambda slug, number: detail(), stack_prs=None)
        self.assertFalse(state["github"]["lists"])
        self.assertEqual(state["github"]["cards"], 0)
        self.assertEqual(state["github"]["why"], "error")


class RestackTest(unittest.TestCase):
    def test_a_merged_next_layer_is_refused_for_the_next_tick(self):
        state = state_with(fix_item(pr=1, branch="feat/a", stack=[
            {"pr": 1, "branch": "feat/a"}, {"pr": 2, "branch": "feat/b"},
            {"pr": 3, "branch": "feat/c"}]), key="octo/app#1")
        state["registry"] = {"octo/app": {"path": "/p", "base": "main"}}
        state["handled_merges"] = []
        reads = {"pr2": 0}
        def pr_detail(slug, number):
            if number == 2:   # OPEN when the stack is read, merged when its next is
                reads["pr2"] += 1
                return {"state": "OPEN" if reads["pr2"] == 1 else "MERGED"}
            return {"state": "MERGED" if number == 1 else "OPEN",
                    "headRefOid": f"sha{number}"}
        with fake.fake_world(pr_detail=pr_detail):
            r = scan.restack_item(state, "octo/app#1")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "octo/app#1: #2 is merged too; the next tick "
                                     "restacks past it")

    def test_a_restacked_item_drops_the_row_kept_under_its_old_key(self):
        state = state_with(fix_item(pr=1, branch="feat/a", last_row={
            "kind": "READY", "extra": "x", "at": T, "show": {}}, stack=[
                {"pr": 1, "branch": "feat/a"}, {"pr": 2, "branch": "feat/b"},
                {"pr": 3, "branch": "feat/c"}],
            layer_seen={"1": "2026-11-02T00:00:00Z"}), key="octo/app#1")
        state["registry"] = {"octo/app": {"path": "/p", "base": "main"}}
        state["handled_merges"] = []
        def pr_detail(slug, number):
            return {"state": "MERGED" if number == 1 else "OPEN",
                    "headRefOid": f"sha{number}"}
        with fake.fake_world(pr_detail=pr_detail):
            r = scan.restack_item(state, "octo/app#1")
        self.assertTrue(r["ok"])
        self.assertNotIn("last_row", state["items"]["octo/app#2"])


class SnapshotCacheTest(unittest.TestCase):
    def test_a_snapshot_reads_the_cache_and_never_writes_it(self):
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = ME
        answer = {"orgs": [ISSUE]}
        with fake.fake_world(org_issues=lambda me, orgs: answer["orgs"]):
            scan.scan(state)
            age_cache()
            answer["orgs"] = None
            from_cache = scan.snapshot(state)
            answer["orgs"] = []
            fresh = scan.snapshot(state)
            with open(scan.GITHUB_CACHE) as fh:
                cached = json.load(fh)["reads"]["org-issues"]["value"]
        self.assertEqual([r["key"] for r in from_cache["rows"]], [ISSUE_KEY])
        self.assertEqual(fresh["rows"], [])
        self.assertEqual(cached, [ISSUE])


class FailedListTest(unittest.TestCase):
    def test_a_failed_list_keeps_its_last_good_answer(self):
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = ME
        answer = {"orgs": [ISSUE]}
        with fake.fake_world(org_issues=lambda me, orgs: answer["orgs"]):
            first, _, _, _ = scan.scan(state)
            answer["orgs"] = None
            second, _, _, _ = scan.scan(state, read_all=True)
        self.assertEqual(len(issue_rows(first)), 1)
        self.assertEqual(issue_rows(second), issue_rows(first))
        self.assertTrue(state["github"]["lists"])

    def test_an_empty_answer_is_an_answer(self):
        state = copy.deepcopy(scan.EMPTY)
        state["me"] = ME
        answer = {"orgs": [ISSUE]}
        with fake.fake_world(org_issues=lambda me, orgs: answer["orgs"]):
            scan.scan(state)
            answer["orgs"] = []
            rows, _, _, _ = scan.scan(state, read_all=True)
        self.assertEqual(issue_rows(rows), [])
        self.assertNotIn("github", state)

    def test_the_readers_answer_none_when_gh_fails(self):
        with mock.patch.object(scan, "gh_json", return_value=None):
            self.assertIsNone(scan.home_prs("octo/app"))
            self.assertIsNone(scan.home_issues("octo/app", ME))
            self.assertIsNone(scan.search_prs(ME, f"--assignee={ME}"))
            self.assertIsNone(scan.org_issues(ME, ["octo"]))
            self.assertIsNone(scan.open_heads("octo/app"))

    def test_the_readers_answer_empty_when_gh_answers_empty(self):
        with mock.patch.object(scan, "gh_json", return_value=[]):
            self.assertEqual(scan.home_prs("octo/app"), [])
            self.assertEqual(scan.open_heads("octo/app"), [])
            self.assertEqual(scan.merge_prs(None, [{"repo": "o/r", "number": 1}]),
                             [{"repo": "o/r", "number": 1}])

    def test_a_failed_sub_issues_call_says_why(self):
        errors = []
        with mock.patch.object(scan, "sh", lambda *a, **k: (1, "", "boom")):
            self.assertEqual(scan.sub_issues(["o/r!1"], errors=errors), {})
        self.assertEqual(errors, ["boom"])


class CacheTest(unittest.TestCase):
    def test_keep_read_stores_good_answers_and_returns_the_last_one_on_failure(self):
        cache = {"v": 1, "reads": {}}
        failed = set()
        self.assertEqual(scan.keep_read(cache, "prs o/r", [{"n": 1}], T, failed),
                         [{"n": 1}])
        self.assertEqual(scan.keep_read(cache, "prs o/r", None, T + 5, failed),
                         [{"n": 1}])
        self.assertEqual(failed, {"prs o/r"})
        self.assertIsNone(scan.keep_read(cache, "other", None, T, failed))

    def test_keep_read_keeps_an_empty_answer(self):
        cache = {"v": 1, "reads": {}}
        failed = set()
        self.assertEqual(scan.keep_read(cache, "prs o/r", [], T, failed), [])
        self.assertEqual(scan.keep_read(cache, "prs o/r", None, T, failed), [])
        self.assertEqual(failed, {"prs o/r"})


class RateLimitTest(unittest.TestCase):
    def test_a_refused_scan_records_the_rate_limit_and_its_reset(self):
        def refused_detail(slug, number):
            scan.GH_FAILS.append("GraphQL: API rate limit already exceeded")
            return None
        state = state_with(fix_item())
        rows = []
        with fake.fake_world(pr_detail=refused_detail, sh=(0, REFUSED, "")):
            rows, _, _, _ = scan.scan(state)
        self.assertEqual(state["github"]["why"], "rate-limit")
        self.assertEqual(state["github"]["until"], 1893456000)
        self.assertEqual(state["github"]["cards"], 1)
        self.assertEqual(row_of(rows)[0], "WORKING")

    def test_rate_reset_reads_the_reset_only_when_the_limit_is_spent(self):
        with mock.patch.object(scan, "sh", lambda *a, **k: (0, REFUSED, "")):
            self.assertEqual(scan.rate_reset(), 1893456000)
        spare = REFUSED.replace("remaining: 0", "remaining: 4999")
        with mock.patch.object(scan, "sh", lambda *a, **k: (0, spare, "")):
            self.assertIsNone(scan.rate_reset())


class DetailTrimTest(unittest.TestCase):
    def test_pr_detail_keeps_the_check_fields_the_checks_read(self):
        roll = [{"name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS",
                 "detailsUrl": "https://example.test/run/1", "workflowName": "CI"},
                {"context": "lint", "state": "PENDING", "targetUrl": "https://t"}]
        with mock.patch.object(scan, "gh_json", return_value={"statusCheckRollup": roll}):
            d = scan.pr_detail("octo/app", 5)
        self.assertEqual(d["statusCheckRollup"],
                         [{"conclusion": "SUCCESS"}, {"state": "PENDING"}])
        self.assertEqual(scan.checks_of(d), "pending")


if __name__ == "__main__":
    unittest.main()
