import unittest

from engine import Action, plan_rows

K = "repo#7"


def row(kind, key=K, **fields):
    return {"kind": kind, "key": key, "fields": {k: str(v) for k, v in fields.items()}}


class PlanRowsTest(unittest.TestCase):
    def test_merged_is_cleanup(self):
        state = {"items": {K: {}}, "handled_merges": []}
        self.assertEqual(plan_rows([row("MERGED")], state),
                         [Action("cleanup", K, {})])

    def test_restack_is_restack(self):
        state = {"items": {K: {"stack": [{"pr": 7}]}}}
        self.assertEqual(plan_rows([row("RESTACK")], state),
                         [Action("restack", K, {})])

    def test_review_is_review(self):
        state = {"items": {K: {"phase": "idle"}}}
        self.assertEqual(plan_rows([row("REVIEW", head="abc1234")], state),
                         [Action("review", K, {})])

    def test_booting_carries_template_and_prev(self):
        state = {"items": {K: {"phase": "booting"}}}
        rows = [row("BOOTING", mode="comment", template="re-review", PREV="abc1234")]
        self.assertEqual(plan_rows(rows, state),
                         [Action("boot", K, {"template": "re-review", "prev": "abc1234"})])

    def test_booting_without_prev(self):
        state = {"items": {K: {"phase": "booting"}}}
        rows = [row("BOOTING", mode="fix", template="review-fix")]
        self.assertEqual(plan_rows(rows, state),
                         [Action("boot", K, {"template": "review-fix", "prev": None})])

    def test_feedback_carries_since_pr_and_branch(self):
        state = {"items": {K: {"feedback_seen": "2026-11-20T00:00:00Z",
                               "layer_seen": {"9": "2026-11-20T00:00:00Z"}}}}
        rows = [row("FEEDBACK", mode="fix", pr=9, branch="feat/x",
                    since="2026-11-26T00:00:00Z")]
        self.assertEqual(plan_rows(rows, state),
                         [Action("feedback", K, {"since": "2026-11-26T00:00:00Z",
                                                 "pr": "9", "branch": "feat/x"})])

    def test_feedback_without_layer_has_no_pr(self):
        state = {"items": {K: {"feedback_seen": "2026-11-20T00:00:00Z"}}}
        rows = [row("FEEDBACK", mode="fix", since="2026-11-26T00:00:00Z")]
        self.assertEqual(plan_rows(rows, state),
                         [Action("feedback", K, {"since": "2026-11-26T00:00:00Z",
                                                 "pr": None, "branch": None})])

    def test_comment_mode_feedback_is_skipped(self):
        state = {"items": {K: {"feedback_seen": "2026-11-20T00:00:00Z"}}}
        rows = [row("FEEDBACK", mode="comment", since="2026-11-26T00:00:00Z")]
        self.assertEqual(plan_rows(rows, state), [])

    def test_one_action_per_key(self):
        state = {"items": {K: {}}, "handled_merges": []}
        rows = [row("MERGED"), row("MERGED")]
        self.assertEqual(plan_rows(rows, state), [Action("cleanup", K, {})])

    def test_restacks_are_planned_before_merges(self):
        k2 = "o/r#10"
        state = {"items": {K: {}, k2: {"stack": [{"pr": 11}]}},
                 "handled_merges": []}
        rows = [row("MERGED"), {"kind": "RESTACK", "key": k2, "fields": {}}]
        self.assertEqual([a.kind for a in plan_rows(rows, state)],
                         ["restack", "cleanup"])

    def test_stale_row_does_not_shadow_a_valid_one_for_its_key(self):
        state = {"items": {K: {"phase": "idle"}}, "handled_merges": []}
        rows = [row("BOOTING", template="review-fix"), row("REVIEW", head="abc1234")]
        self.assertEqual(plan_rows(rows, state), [Action("review", K, {})])

    def test_other_kinds_are_not_planned(self):
        state = {"items": {K: {}}}
        for kind in ("CAPPED", "CLOSED", "DONE", "GONE", "PROPOSE", "PUSHED",
                     "READY", "STALLED", "UNKNOWN", "WORKING"):
            with self.subTest(kind=kind):
                self.assertEqual(plan_rows([row(kind)], state), [])

    def test_capped_stays_with_the_user(self):
        state = {"items": {K: {"review_rounds": 3}}}
        self.assertEqual(plan_rows([row("CAPPED", head="abc1234")], state), [])

    def test_paused_plans_the_same(self):
        state = {"paused": True, "items": {K: {"phase": "booting"}}}
        self.assertEqual(plan_rows([row("BOOTING", template="review-fix")], state),
                         [Action("boot", K, {"template": "review-fix", "prev": None})])

    def test_stale_rows_are_dropped(self):
        state = {"items": {K: {"phase": "idle"}}, "handled_merges": [K]}
        rows = [row("BOOTING", template="review-fix"), row("MERGED")]
        self.assertEqual(plan_rows(rows, state), [])

    def test_row_without_item_is_dropped(self):
        self.assertEqual(plan_rows([row("MERGED")], {"items": {}}), [])

    def test_keeps_row_order(self):
        state = {"items": {K: {}, "repo#8": {}}, "handled_merges": []}
        rows = [row("MERGED", key="repo#8"), row("MERGED")]
        self.assertEqual([a.key for a in plan_rows(rows, state)], ["repo#8", K])


class CarriedRowsTest(unittest.TestCase):
    """A row carried from an earlier scan (read_at) plans nothing: the card's data is old."""

    def test_carried_rows_plan_nothing_and_raise_nothing(self):
        state = {"items": {K: {"phase": "idle", "mode": "fix", "stack": [{"pr": 7}]}},
                 "handled_merges": []}
        rows = [row("REVIEW", head="abc1234", read_at=5),
                row("RESTACK", read_at=5),
                row("FEEDBACK", mode="fix", since="2026-12-01", pr=7, branch="b",
                    read_at=5),
                row("REBASE", mode="fix", head="abc1234", read_at=5)]
        for carried in rows:
            with self.subTest(kind=carried["kind"]):
                self.assertEqual(plan_rows([carried], state), [])

    def test_a_fresh_row_still_acts_beside_a_carried_one(self):
        state = {"items": {K: {"phase": "idle"}, "repo#8": {"phase": "idle"}}}
        rows = [row("REVIEW", head="abc1234", read_at=5),
                row("REVIEW", key="repo#8", head="abc1234")]
        self.assertEqual([a.key for a in plan_rows(rows, state)], ["repo#8"])


if __name__ == "__main__":
    unittest.main()
