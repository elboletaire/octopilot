"""Epic items in scan.py: spawn_item(epic=...), the prompts an epic and its children
render, the ready report of an epic, and to_inbox's epic key."""
import copy
import unittest
from unittest import mock

from tests import fake
import epic
import scan

ME = "octo-user"
EPIC_KEY = "octo/app!1861"
CHILD_KEY = "octo/app!2209"
LAST_SEEN = 1_000_000


def registry_state():
    state = copy.deepcopy(scan.EMPTY)
    state["me"] = ME
    state["registry"] = {"octo/app": {"path": "/repo/app", "base": "main"}}
    state["items"] = {}
    return state


def host(key, path, base, branch, title, new_branch, model):
    return {"backend": "herdr", "session": "w7", "agent": "ap-app-1",
            "worktree": "/repo/app/.worktrees/feat-x"}


class SpawnEpicTest(unittest.TestCase):
    def spawn(self, state, key_, **kw):
        with fake.fake_world(), \
                mock.patch.object(scan, "find_session", return_value=None), \
                mock.patch.object(scan, "spawn_host", side_effect=host):
            return scan.spawn_item(state, key_, "feat/epic", "Memberbase", True, **kw)

    def test_an_epic_is_spawned_on_the_epic_template_with_its_record(self):
        state = registry_state()
        r = self.spawn(state, EPIC_KEY, epic="Memberbase 2.0")
        self.assertEqual(r["template"], "epic")
        item = state["items"][EPIC_KEY]
        self.assertEqual(item["model"], scan.MODEL_FOR["epic"])
        self.assertEqual(item["epic"], epic.new_record("Memberbase 2.0"))
        self.assertEqual((item["mode"], item["driver"]), ("fix", "agent"))

    def test_an_epic_model_comes_from_model_epic(self):
        with mock.patch.dict(scan.MODEL_FOR, {"epic": "claude-test-epic"}):
            state = registry_state()
            self.spawn(state, EPIC_KEY, epic="Memberbase 2.0")
        self.assertEqual(state["items"][EPIC_KEY]["model"], "claude-test-epic")

    def test_an_epic_must_be_an_issue(self):
        state = registry_state()
        with self.assertRaises(SystemExit) as cm:
            self.spawn(state, "octo/app#1861", epic="Memberbase 2.0")
        self.assertIn("an epic is an issue", str(cm.exception))
        self.assertEqual(state["items"], {})

    def test_an_ordinary_issue_has_no_epic_record(self):
        state = registry_state()
        r = self.spawn(state, CHILD_KEY)
        self.assertEqual(r["template"], "work")
        self.assertNotIn("epic", state["items"][CHILD_KEY])

    def test_to_inbox_keeps_the_epic_key_on_the_entry(self):
        state = {}
        with fake.fake_world():
            scan.to_inbox(state, "REQUEST go " + CHILD_KEY, epic=EPIC_KEY)
            scan.to_inbox(state, "REQUEST go o/r!3")
        self.assertEqual(state["inbox"][0]["epic"], EPIC_KEY)
        self.assertNotIn("epic", state["inbox"][1])


def epic_state(**child_item):
    state = registry_state()
    rec = epic.new_record("Memberbase 2.0")
    state["items"] = {EPIC_KEY: {"mode": "fix", "branch": "feat/epic", "session": "w1",
                                 "driver": "agent", "last_seen": LAST_SEEN,
                                 "template": "epic", "epic": rec,
                                 "instructions": "split it"}}
    state["items"][CHILD_KEY] = {"mode": "fix", "branch": "feat/x", "session": "w2",
                                 "driver": "agent", "parent": EPIC_KEY,
                                 "last_seen": LAST_SEEN}
    return state


class RenderEpicTest(unittest.TestCase):
    def test_the_epic_prompt_gets_the_epic_frame_and_the_user_words(self):
        state = epic_state()
        subs = {"KEY": EPIC_KEY, "REPO": "octo/app", "ISSUE": "1861", "CONTEXT": "none"}
        out = scan.render_for(state, "epic", subs)
        self.assertIn("The user started this epic", out)
        self.assertIn("> split it", out)
        self.assertNotIn("{{", out)

    def test_a_child_work_prompt_carries_the_fragment_with_its_epic_key(self):
        state = epic_state()
        subs = {"KEY": CHILD_KEY, "REPO": "octo/app", "ISSUE": "2209", "BRANCH": "feat/x",
                "BASE": "main", "CONTEXT": "none"}
        out = scan.render_for(state, "work", subs)
        self.assertIn(f"one session of the epic `{EPIC_KEY}`", out)
        self.assertIn("Open the PR with `Closes #<this issue's number>`", out)
        self.assertNotIn("{{", out)

    def test_a_child_prompt_is_the_same_wherever_the_fragment_sits_in_subs(self):
        state = epic_state()
        base = {"KEY": CHILD_KEY, "REPO": "octo/app", "ISSUE": "2209", "BRANCH": "feat/x",
                "BASE": "main", "CONTEXT": "none"}
        first = scan.render_prompt("work", {"EPIC_KEY": EPIC_KEY, **base})
        last = scan.render_prompt("work", {**base, "EPIC_KEY": EPIC_KEY})
        self.assertEqual(first, last)
        self.assertIn(f"epic `{EPIC_KEY}`", first)

    def test_a_work_prompt_without_a_parent_has_no_epic_text(self):
        state = epic_state()
        state["items"][CHILD_KEY].pop("parent")
        subs = {"KEY": CHILD_KEY, "REPO": "octo/app", "ISSUE": "2209", "BRANCH": "feat/x",
                "BASE": "main", "CONTEXT": "none"}
        out = scan.render_for(state, "work", subs)
        self.assertNotIn("orchestrator session", out)
        self.assertNotIn("{{", out)

    def test_render_for_hands_a_child_its_epic_key_and_the_news(self):
        state = epic_state()
        state["items"][EPIC_KEY]["epic"]["news"] = ["`a` (`o/r!1`): started"]
        with mock.patch.object(scan, "render_prompt", return_value="x") as render:
            scan.render_for(state, "message-epic", {"KEY": CHILD_KEY, "MESSAGE": "wait"})
            self.assertEqual(render.call_args.args[1]["EPIC_KEY"], EPIC_KEY)
            scan.render_for(state, "epic-news", {"KEY": EPIC_KEY})
            self.assertEqual(render.call_args.args[1]["NEWS"], "`a` (`o/r!1`): started")

    def test_the_news_prompt_quotes_the_lines(self):
        state = epic_state()
        state["items"][EPIC_KEY]["epic"]["news"] = ["`a` (`o/r!1`): started"]
        out = scan.render_for(state, "epic-news", {"KEY": EPIC_KEY})
        self.assertIn("> `a` (`o/r!1`): started", out)
        self.assertNotIn("{{", out)


class EpicReportTest(unittest.TestCase):
    def rows(self, state):
        with fake.fake_world():
            rows, _, _, _ = scan.scan(state)
        return [kind for kind, k, _ in rows if k == EPIC_KEY]

    def test_an_epic_ready_report_is_to_read_then_done_after_ack(self):
        state = epic_state()
        state["items"][EPIC_KEY]["last_report"] = {"state": "ready", "sha": "", "msg": "done",
                                                   "at": LAST_SEEN + 100}
        self.assertEqual(self.rows(state), ["READY"])
        with fake.fake_world():
            self.assertTrue(scan.ack_item(state, EPIC_KEY)["ok"])
        self.assertEqual(self.rows(state), ["DONE"])


class EpicCappedPromptTest(unittest.TestCase):
    def test_the_orchestrator_is_told_how_a_capped_session_is_granted(self):
        out = scan.render_prompt("epic", {"REPO": "octo/app", "ISSUE": "1861", "KEY": EPIC_KEY,
                                          "BRANCH": "epic/x", "BASE": "main",
                                          "INSTRUCTIONS": "", "CONTEXT": "none"})
        flat = " ".join(out.split())
        self.assertIn("`grant <session key> -- <reason>` resets the review rounds", flat)
        self.assertIn("you cannot grant a session that is not `capped`", flat)
        self.assertIn("`R` on this epic's card, or `reset rounds` in its chat", flat)
        self.assertNotIn("You cannot reset it yourself", flat)

    def test_the_news_prompt_says_how_a_capped_session_is_granted(self):
        state = epic_state()
        state["items"][EPIC_KEY]["epic"]["news"] = ["`a` reported `capped`"]
        out = scan.render_for(state, "epic-news", {"KEY": EPIC_KEY})
        flat = " ".join(out.split())
        self.assertIn("grant it with `grant <key> -- <reason>`", flat)
        self.assertIn("The user is asked about", flat)
        self.assertIn("20 minutes after the cap.", flat)
        self.assertNotIn("You cannot reset it yourself", flat)


if __name__ == "__main__":
    unittest.main()
