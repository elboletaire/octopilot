"""Epic requests: the grammar of epic, approve, /child, /start and an orchestrator's
tell; the refusal table of an epic's orchestrator, at queue time and in the drain;
and a session's start through the inbox, as the engine queues it. GitHub, herdr and
git are faked (tests/stand.py)."""
import copy
import time
import unittest
from unittest import mock

import engine
import epic
import scan
from engine import Request, agent_refusal, parse_request
from tests.stand import REPO, RequestCase

PR = f"{REPO}#31"
EPIC = f"{REPO}!5"
REKEYED = f"{REPO}#7"
ISSUE = f"{REPO}!12"
OTHER_REPO = "other/repo"
OTHER_EPIC = f"{OTHER_REPO}!7"
CHILD = "labels-api"


def record(children=(), approved=False):
    rec = epic.new_record("Add login")
    rec["children"] = [copy.deepcopy(c) for c in children]
    if approved:
        rec["approved_at"] = 1
    return rec


def session(cid, state, key=None, repo=REPO):
    return {"id": cid, "repo": repo, "title": cid, "summary": "s", "state": state,
            "key": key, "pr": None, "seen": None, "error": None, "at": 1}


def queue(text, sender=None, epic_key=None, chat=None):
    """One inbox entry, as the queue writes it, into the scratch state."""
    state = scan.load()
    entry = {"at": int(time.time()), "text": f"REQUEST {text}"}
    if sender is not None:
        entry["from"] = sender
    if epic_key is not None:
        entry["epic"] = epic_key
    if chat is not None:
        entry["chat"] = chat
    state["inbox"] = [entry]
    scan.save(state)


class ParseEpicRequestsTest(unittest.TestCase):
    def test_epic_takes_a_target_and_optional_instructions(self):
        self.assertEqual(parse_request(f"epic {ISSUE}"),
                         Request("epic", (ISSUE,), False, False))
        self.assertEqual(parse_request(f"epic {ISSUE} -- split it"),
                         Request("epic", (ISSUE,), False, False, None,
                                 {"instructions": "split it"}))

    def test_go_with_still_parses_as_go(self):
        self.assertEqual(parse_request(f"go {ISSUE} -- do it").verb, "go")

    def test_grant_takes_a_target_and_an_orchestrator_s_reason(self):
        self.assertEqual(parse_request(f"grant {PR}"),
                         Request("grant", (PR,), False, False))
        self.assertEqual(parse_request(f"grant {PR} -- two commits nobody reviewed"),
                         Request("grant", (PR, "two commits nobody reviewed"), False, False))

    def test_approve_takes_one_target_the_plan_rev_and_the_marker(self):
        self.assertEqual(parse_request(f"approve {EPIC} rev=3"),
                         Request("approve", (EPIC,), False, False, None, {"rev": 3}))
        self.assertEqual(parse_request(f"approve {EPIC} rev=3 (confirmed past wind-down)"),
                         Request("approve", (EPIC,), True, False, None, {"rev": 3}))
        self.assertEqual(parse_request(f"approve {EPIC}"),
                         Request("approve", (EPIC,), False, False, None, {"rev": None}))
        self.assertEqual(parse_request(f"approve {EPIC} rev=x").verb, "unknown")
        self.assertEqual(parse_request(f"approve {EPIC} rev=3 extra").verb, "unknown")

    def test_child_takes_its_name_title_repo_and_summary(self):
        self.assertEqual(
            parse_request(f'/child --name labels-api --title "Labels API" {REPO} the api'),
            Request("child", (REPO, "the api"), False, False, None,
                    {"name": "labels-api", "title": "Labels API"}))

    def test_child_needs_both_name_and_title(self):
        self.assertEqual(parse_request(f"/child --name labels-api {REPO} the api").verb,
                         "unknown")
        self.assertEqual(parse_request(f'/child --title "T" {REPO} the api').verb,
                         "unknown")

    def test_child_has_no_read_only(self):
        self.assertEqual(
            parse_request(f'/child --read-only --name a --title "T" {REPO} x').verb,
            "unknown")

    def test_start_takes_an_id_and_a_key(self):
        self.assertEqual(parse_request(f"/start {CHILD} {ISSUE}"),
                         Request("start", (CHILD, ISSUE), False, False))
        self.assertEqual(parse_request(f"/start {CHILD}").verb, "unknown")


class EpicRefusalTest(RequestCase):
    """The table of an epic's orchestrator, as agent_refusal answers it at queue time."""

    def set_epic(self, children=(), approved=False, items=None):
        self.save({EPIC: {"mode": "fix", "session": "w5", "phase": "working",
                          "epic": record(children, approved)}, **(items or {})})

    def refusal(self, text, by=EPIC):
        return agent_refusal(parse_request(text), scan.load(), by)

    def test_the_orchestrator_may_propose_start_tell_and_remove_itself(self):
        self.set_epic()
        self.assertIsNone(self.refusal(f'/child --name {CHILD} --title "T" {REPO} x'))
        self.assertIsNone(self.refusal(f"remove {EPIC}"))

    def test_the_orchestrator_is_refused_everything_else(self):
        self.set_epic()
        for text in (f"/investigate {REPO} why", f"/handoff {REPO} do it",
                     f"go {ISSUE}", f"epic {ISSUE}", f"approve {EPIC}",
                     f"hold {EPIC}", f"detach {EPIC}", f"publish {EPIC}"):
            with self.subTest(text=text):
                self.assertIn("an epic's orchestrator may queue only",
                              self.refusal(text) or "")

    def capped(self, parent=EPIC, **kw):
        """A session of `parent` at its round limit, its cap recorded."""
        it = {"mode": "fix", "session": "w8", "phase": "fixing", "driver": "agent",
              "parent": parent, "review_rounds": 3, "capped_at": int(time.time())}
        it.update(kw)
        return it

    def test_the_orchestrator_may_grant_its_own_capped_session(self):
        self.set_epic(items={ISSUE: self.capped()})
        self.assertIsNone(self.refusal(f"grant {ISSUE} -- the blocking finding is fixed"))

    def test_a_grant_needs_a_reason(self):
        self.set_epic(items={ISSUE: self.capped()})
        self.assertEqual(self.refusal(f"grant {ISSUE}"),
                         "grant needs a reason: grant <key> -- <reason>")

    def test_a_grant_reaches_only_its_own_sessions(self):
        self.set_epic(items={ISSUE: self.capped(parent=OTHER_EPIC),
                             PR: self.capped(parent=None)})
        self.assertIn("not a session of this epic", self.refusal(f"grant {ISSUE} -- why"))
        self.assertIn("not a session of this epic", self.refusal(f"grant {PR} -- why"))
        self.assertIn("not a session of this epic", self.refusal(f"grant {EPIC} -- why"))

    def test_a_grant_names_a_stack_layer_by_its_stack(self):
        stack = f"{REPO}#30"
        self.set_epic(items={stack: self.capped(
            pr=30, branch="feat/a", stack=[{"pr": 30, "branch": "feat/a"},
                                           {"pr": 31, "branch": "feat/b"}])})
        self.assertIsNone(self.refusal(f"grant {PR} -- the finding is fixed"))

    def test_a_session_not_at_its_round_limit_is_not_granted(self):
        self.set_epic(items={ISSUE: self.capped(capped_at=None, review_rounds=1)})
        self.assertEqual(self.refusal(f"grant {ISSUE} -- why"),
                         f"{ISSUE} is not at its round limit")

    def test_a_remove_of_another_key_is_refused(self):
        self.set_epic()
        self.assertEqual(self.refusal(f"remove {ISSUE}"),
                         "remove takes only the orchestrator's own key")

    def test_a_start_before_the_approval_is_refused(self):
        self.set_epic(children=[session(CHILD, "proposed")])
        self.assertIn("not approved yet", self.refusal(f"/start {CHILD} {ISSUE}"))

    def test_a_start_of_an_approved_session_is_accepted(self):
        self.set_epic(children=[session(CHILD, "approved")], approved=True)
        self.assertIsNone(self.refusal(f"/start {CHILD} {ISSUE}"))

    def test_a_start_must_be_an_issue_of_the_sessions_repo(self):
        self.set_epic(children=[session(CHILD, "approved")], approved=True)
        self.assertIn("is not an issue", self.refusal(f"/start {CHILD} {PR}"))
        self.assertIn("is in", self.refusal(f"/start {CHILD} {OTHER_REPO}!3"))

    def test_a_start_outside_the_registry_is_refused(self):
        self.set_epic(children=[session(CHILD, "approved", repo="nowhere/else")],
                      approved=True)
        self.assertIn("no local clone", self.refusal(f"/start {CHILD} nowhere/else!3"))

    def test_a_start_of_a_tracked_item_is_refused(self):
        self.set_epic(children=[session(CHILD, "approved")], approved=True,
                      items={ISSUE: {"mode": "fix", "session": "w8", "phase": "working"}})
        self.assertIn("already tracked", self.refusal(f"/start {CHILD} {ISSUE}"))

    def test_a_tell_reaches_only_its_own_sessions(self):
        self.set_epic(items={ISSUE: {"mode": "fix", "session": "w8", "phase": "working",
                                     "parent": EPIC}})
        self.assertIsNone(self.refusal(f"tell {ISSUE} -- wait for the schema"))
        self.assertIn("not a session of this epic", self.refusal(f"tell {PR} -- hi"))

    def test_a_session_may_not_propose_start_or_tell(self):
        self.set_epic(items={ISSUE: {"mode": "fix", "session": "w8", "phase": "working",
                                     "parent": EPIC}})
        for text in (f'/child --name a --title "T" {REPO} x', f"/start a {ISSUE}",
                     f"tell {PR} -- hi"):
            with self.subTest(text=text):
                self.assertIn("an agent may queue only", self.refusal(text, by=ISSUE))

    def test_a_proposal_for_a_repo_outside_the_registry_is_refused(self):
        self.set_epic()
        self.assertIn("is not in the registry",
                      self.refusal(f'/child --name a --title "T" {OTHER_REPO} x'))

    def test_a_proposal_of_a_name_in_use_is_refused(self):
        self.set_epic(children=[session(CHILD, "approved")], approved=True)
        self.assertIn("already", self.refusal(f'/child --name {CHILD} --title "T" {REPO} x'))

    def test_a_start_key_with_a_leading_zero_is_checked_as_its_canonical_issue(self):
        self.set_epic(children=[session(CHILD, "approved")], approved=True,
                      items={ISSUE: {"mode": "fix", "session": "w8", "phase": "working"}})
        self.assertIn("already tracked", self.refusal(f"/start {CHILD} {REPO}!012"))


class OrchestratorDrainTest(RequestCase):
    """The orchestrator's requests as the drain takes them, and the user's approval."""

    def setUp(self):
        super().setUp()
        self.save({EPIC: {"mode": "fix", "session": "w5", "phase": "working",
                          "epic": record()}})

    def drain(self):
        return engine.drain("on", time.monotonic())

    def rec(self):
        return scan.load()["items"][EPIC]["epic"]

    def child(self, cid=CHILD):
        return epic.child(self.rec(), cid)

    def from_orchestrator(self, text):
        queue(text, sender=EPIC)
        return self.drain()

    def test_an_orchestrators_tell_queued_carries_no_users_flag(self):
        self.save({PR: {"mode": "fix", "session": "w9", "phase": "working", "pr": 31,
                        "parent": EPIC}, EPIC: scan.load()["items"][EPIC]}, paused=True)
        self.from_orchestrator(f"tell {PR} -- wait for the schema")
        [entry] = scan.load()["pending_sends"]
        self.assertEqual(entry["reason"], "message")
        self.assertNotIn("user", entry)

    def test_an_orchestrators_grant_resumes_its_session_with_who_and_why(self):
        self.save({EPIC: scan.load()["items"][EPIC],
                   ISSUE: {"mode": "fix", "session": "w8", "phase": "fixing",
                           "driver": "agent", "parent": EPIC, "review_rounds": 3,
                           "capped_at": int(time.time())}})
        self.from_orchestrator(f"grant {ISSUE} -- two commits nobody reviewed")
        it = scan.load()["items"][ISSUE]
        self.assertEqual((it["review_rounds"], "capped_at" in it), (0, False))
        [text] = self.texts()
        self.assertIn("Your epic's orchestrator granted you another "
                      f"{scan.MAX_REVIEW_ROUNDS} review rounds: two commits nobody reviewed. "
                      "Your count is back to 0/", " ".join(text.split()))

    def test_an_orchestrators_grant_waits_while_paused_like_any_send(self):
        self.save({EPIC: scan.load()["items"][EPIC],
                   ISSUE: {"mode": "fix", "session": "w8", "phase": "fixing",
                           "driver": "agent", "parent": EPIC, "review_rounds": 3,
                           "capped_at": int(time.time())}}, paused=True)
        self.from_orchestrator(f"grant {ISSUE} -- the finding is fixed")
        self.assertEqual(self.texts(), [])
        [entry] = scan.load()["pending_sends"]
        self.assertEqual((entry["template"], entry["reason"]), ("rounds-reset", "grant"))
        self.assertNotIn("user", entry)

    def propose(self):
        return self.from_orchestrator(f'/child --name {CHILD} --title "Labels API" '
                                      f"{REPO} labels")

    def approve(self, confirmed=False, rev=None):
        """The approval as the prompter queues it: the plan's rev it read, which is the
        current one unless the test says otherwise."""
        rev = self.rec()["rev"] if rev is None else rev
        self.show(rev)
        queue(f"approve {EPIC} rev={rev}" + (" (confirmed past wind-down)" if confirmed else ""),
              chat=EPIC)
        return self.drain()

    def show(self, rev):
        """The plan shown in the epic's chat, as `epic-plan` records it."""
        state = scan.load()
        epic.chat_of(state["items"][EPIC]["epic"])["shown"] = {"rev": rev, "at": int(time.time())}
        scan.save(state)

    def events(self):
        with open(scan.EVENTS_FILE) as fh:
            return fh.read()

    def test_a_child_is_proposed_and_waits_for_the_approval(self):
        self.assertEqual(self.propose(),
                         [f"{EPIC}: session `{CHILD}` proposed in {REPO}"])
        self.assertEqual(self.child()["state"], "proposed")
        self.assertIn('"kind": "child"', self.events())

    def test_a_start_before_the_approval_is_refused_on_the_card(self):
        self.propose()
        lines = self.from_orchestrator(f"/start {CHILD} {ISSUE}")
        self.assertIn("not approved yet", lines[0])
        self.assertIn("not approved yet", scan.load()["items"][EPIC]["engine_error"])
        self.assertEqual(self.child()["state"], "proposed")
        self.assertEqual(self.spawns(), [])

    def test_the_approval_lets_the_start_queue_and_the_engine_release_it(self):
        self.propose()
        self.approve()
        self.assertIsNotNone(self.rec()["approved_at"])
        self.assertEqual(self.child()["state"], "approved")
        self.assertIn("The user approved: `labels-api`", self.texts()[-1])
        self.assertEqual(self.from_orchestrator(f"/start {CHILD} {ISSUE}"),
                         [f"{CHILD}: start of {ISSUE} queued"])
        # The same drain's engine step releases the start into the inbox.
        self.assertEqual(self.child()["state"], "starting")
        self.assertEqual(self.inbox_entries(), [(f"REQUEST go {ISSUE}", EPIC)])
        self.assertEqual(self.spawns(), [])

    def inbox_entries(self):
        return [(m["text"], m.get("epic")) for m in scan.load().get("inbox") or []]

    def test_approve_refuses_an_epic_with_nothing_proposed(self):
        self.assertEqual(self.approve(),
                         [f"approve {EPIC} refused: no session is proposed"])

    def test_an_approval_of_a_plan_read_before_a_later_proposal_is_refused(self):
        self.propose()
        read = self.rec()["rev"]
        self.from_orchestrator(f'/child --name auth-api --title "Auth" {REPO} auth')
        self.assertEqual(self.approve(rev=read),
                         [f"approve {EPIC} refused: the plan changed since you read it: "
                          "read it again"])
        self.assertEqual(self.child()["state"], "proposed")
        self.assertEqual(self.approve()[0], f"{EPIC}: approved {CHILD} auth-api")

    def test_an_approval_of_a_plan_not_shown_in_the_chat_is_refused(self):
        self.propose()
        queue(f"approve {EPIC} rev={self.rec()['rev']}", chat=EPIC)
        self.assertEqual(self.drain(), [f"approve {EPIC} refused: the plan must be shown again "
                                        "before it is approved: in the epic's chat, p on its card"])
        self.assertIsNone(self.rec()["approved_at"])

    def test_an_approval_not_queued_from_the_epics_chat_is_refused_even_when_shown(self):
        self.propose()
        rev = self.rec()["rev"]
        self.show(rev)
        queue(f"approve {EPIC} rev={rev}")
        self.assertEqual(self.drain(), [f"approve {EPIC} refused: approve is given only in "
                                        "the epic's chat: p on its card"])
        self.assertIsNone(self.rec()["approved_at"])

    def test_an_approval_queued_from_another_epics_chat_is_refused(self):
        self.propose()
        rev = self.rec()["rev"]
        self.show(rev)
        queue(f"approve {EPIC} rev={rev}", chat=f"{REPO}!6")
        self.assertIn("refused: approve is given only in the epic's chat",
                      self.drain()[0])
        self.assertIsNone(self.rec()["approved_at"])

    def test_a_re_keyed_epics_chat_can_approve(self):
        self.propose()
        rev = self.rec()["rev"]
        self.show(rev)
        state = scan.load()
        state["items"][REKEYED] = state["items"].pop(EPIC)
        state["items"][REKEYED]["prev_keys"] = [EPIC]
        scan.save(state)
        queue(f"approve {REKEYED} rev={rev}", chat=EPIC)
        self.assertIn(f"{REKEYED}: approved {CHILD}", self.drain())

    def test_an_approval_clears_the_plan_shown(self):
        self.propose()
        self.approve()
        self.assertIsNone(self.rec()["chat"]["shown"])

    def test_an_approval_without_a_rev_is_refused(self):
        self.propose()
        queue(f"approve {EPIC}")
        self.assertEqual(self.drain(), [f"approve {EPIC} refused: approve needs the plan's rev"])
        self.assertIsNone(self.rec()["approved_at"])

    def test_a_repeated_start_is_answered_and_not_an_engine_error(self):
        self.propose()
        self.approve()
        self.from_orchestrator(f"/start {CHILD} {ISSUE}")
        lines = self.from_orchestrator(f"/start {CHILD} {ISSUE}")
        self.assertTrue(lines[0].startswith(f"{CHILD}: its start is already "), lines)
        self.assertNotIn("engine_error", scan.load()["items"][EPIC])

    def test_a_start_of_a_session_the_user_removed_waits_for_a_new_proposal(self):
        self.propose()
        self.approve()
        self.mark_removed()
        self.assertIn("the user removed `labels-api`: propose it again",
                      self.from_orchestrator(f"/start {CHILD} {ISSUE}")[0])
        self.from_orchestrator(f'/child --name {CHILD} --title "Labels API" {REPO} labels')
        self.assertEqual(self.child()["state"], "proposed")
        self.approve()
        self.assertEqual(self.from_orchestrator(f"/start {CHILD} {ISSUE}"),
                         [f"{CHILD}: start of {ISSUE} queued"])

    def mark_removed(self):
        """The user removed the session: its item went and the epic keeps it gone."""
        state = scan.load()
        c = epic.child(state["items"][EPIC]["epic"], CHILD)
        c.update(state="gone", removed=True)
        scan.save(state)

    def test_approve_of_a_plain_item_is_refused(self):
        self.save({ISSUE: {"mode": "fix", "session": "w8", "phase": "working"}})
        queue(f"approve {ISSUE}")
        self.assertEqual(self.drain(), [f"approve {ISSUE} refused: not an epic"])

    def test_a_confirmed_approval_stamps_the_day_past_the_wind_down(self):
        self.propose()
        self.approve(confirmed=True)
        self.assertEqual(self.rec()["past_wind_down"], time.strftime("%Y-%m-%d"))

    def test_an_orchestrator_may_not_approve(self):
        self.from_orchestrator(f"approve {EPIC}")
        self.assertIn("an epic's orchestrator may queue only",
                      scan.load()["items"][EPIC]["engine_error"])

    def test_a_start_key_with_a_leading_zero_is_bound_as_the_canonical_issue(self):
        self.propose()
        self.approve()
        self.from_orchestrator(f"/start {CHILD} {REPO}!012")
        self.assertEqual(self.child()["key"], ISSUE)

    def test_a_user_child_is_refused(self):
        queue(f'/child --name a --title "T" {REPO} x')
        self.assertEqual(self.drain(), ["child refused: only an epic's orchestrator "
                                        "proposes a session"])

    def test_a_tell_from_the_orchestrator_is_sent_as_message_epic(self):
        self.save({EPIC: scan.load()["items"][EPIC],
                   ISSUE: {"mode": "fix", "session": "w8", "phase": "working",
                           "parent": EPIC, "branch": "feat/x"}})
        self.from_orchestrator(f"tell {ISSUE} -- wait for the schema")
        self.assertIn("A message from the orchestrator session of epic", self.texts()[-1])
        self.assertIn("wait for the schema", self.texts()[-1])

    def test_an_epic_is_started_as_an_issue_with_its_title(self):
        queue(f"epic {ISSUE}")
        self.drain()
        self.assertEqual(self.spawn_item.call_args.kwargs["epic"], "Add login")

    def test_an_epic_on_a_pr_is_refused(self):
        queue(f"epic {PR}")
        self.assertEqual(self.drain(), [f"epic {PR} refused: an epic is an issue"])
        self.assertEqual(self.spawns(), [])

    def test_an_epic_waits_at_the_cap_and_is_held_past_wind_down(self):
        self.save({**self.full_items(), EPIC: scan.load()["items"][EPIC]})
        queue(f"epic {ISSUE}")
        self.drain()
        self.assertEqual(len(scan.load()["inbox"]), 1)
        self.assertEqual(self.spawns(), [])
        self.save({EPIC: scan.load()["items"][EPIC]})
        queue(f"epic {ISSUE}")
        with mock.patch.object(scan, "wind_down", return_value="yes"):
            lines = self.drain()
        self.assertIn("held (wind-down)", lines[0])
        self.assertEqual(self.spawns(), [])


class ChildStartTest(RequestCase):
    """A session's start the engine queued for its orchestrator: spawned, or failed."""

    def setUp(self):
        super().setUp()
        self.save({EPIC: {"mode": "fix", "session": "w5", "phase": "working",
                          "epic": record([session(CHILD, "starting", key=ISSUE)],
                                         approved=True)}})

    def queue_start(self, key=ISSUE):
        queue(f"go {key}", epic_key=EPIC)

    def child(self):
        return epic.child(scan.load()["items"][EPIC]["epic"], CHILD)

    def test_a_queued_start_spawns_the_session_under_its_epic(self):
        self.queue_start()
        engine.drain("on", time.monotonic())
        self.assertEqual(self.spawn_item.call_args.args[1], ISSUE)
        self.assertEqual(scan.load()["items"][ISSUE]["parent"], EPIC)
        self.assertEqual(self.child()["state"], "started")
        # The session's first prompt names its epic.
        self.assertTrue(any(f"epic `{EPIC}`" in text for text in self.texts()))

    def test_a_refused_start_fails_the_session_and_tells_the_orchestrator(self):
        self.save({EPIC: {"mode": "fix", "session": "w5", "phase": "working",
                          "epic": record([session(CHILD, "starting",
                                                  key=f"{OTHER_REPO}!3",
                                                  repo=OTHER_REPO)], approved=True)}})
        self.queue_start(f"{OTHER_REPO}!3")
        engine.drain("on", time.monotonic())
        child = self.child()
        self.assertEqual(child["state"], "failed")
        self.assertIn("not in the registry", child["error"])
        # The news went out to the orchestrator in the same drain.
        self.assertTrue(any("start of `labels-api` failed" in text
                            for text in self.texts()))
        self.assertEqual(self.spawns(), [])

    def test_a_start_refused_because_another_session_holds_the_issue_fails(self):
        self.save({EPIC: scan.load()["items"][EPIC],
                   ISSUE: {"mode": "fix", "session": "u1", "phase": "working", "pr": None}})
        self.queue_start()
        engine.drain("on", time.monotonic())
        self.assertEqual(self.child()["state"], "failed")
        self.assertIn("already tracked", self.child()["error"])
        self.assertIsNone(scan.load()["items"][ISSUE].get("parent"))
        self.assertEqual(self.spawns(), [])

    def test_a_start_in_the_inbox_waits_while_the_epic_is_held(self):
        self.save({EPIC: {**scan.load()["items"][EPIC],
                          "hold": {"by": "user", "reason": "", "since": 1}}})
        self.queue_start()
        lines = engine.drain("on", time.monotonic())
        self.assertIn("held (the epic is held)", lines[0])
        self.assertEqual(self.child()["state"], "queued")
        self.assertEqual(scan.load().get("inbox") or [], [])
        self.assertEqual(self.spawns(), [])

    def test_a_start_in_the_inbox_is_refused_once_its_epic_is_removed(self):
        self.save({})
        self.queue_start()
        lines = engine.drain("on", time.monotonic())
        self.assertEqual(lines, [f"go {ISSUE} refused: its epic is no longer tracked"])
        self.assertEqual(self.spawns(), [])

    def test_a_spawned_start_resets_the_lost_count(self):
        state = scan.load()
        state["items"][EPIC]["epic"]["children"][0]["lost"] = 1
        scan.save(state)
        self.queue_start()
        engine.drain("on", time.monotonic())
        self.assertEqual(self.child()["lost"], 0)

    def test_a_start_that_raises_is_failed_and_the_drain_goes_on(self):
        self.queue_start()
        with mock.patch.object(engine, "do_go", side_effect=RuntimeError("boom")):
            engine.drain("on", time.monotonic())
        self.assertEqual(self.child()["state"], "failed")
        self.assertIn("boom", self.child()["error"])


if __name__ == "__main__":
    unittest.main()
