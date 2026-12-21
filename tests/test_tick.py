import contextlib
import fcntl
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests import fake
import scan
from tests.test_rerequest import FakeBackend, HEAD, KEY, new_state, pr_detail


def events():
    """The event log written so far, as dicts."""
    with open(scan.EVENTS_FILE) as fh:
        return [json.loads(line) for line in fh]


def run_tick(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = scan.tick(["tick", *args])
    return code, out.getvalue()


TAB = "tb1"  # the worker's tab, its agent ap-app-5


def agent_in(sess, name="ap-app-5"):
    return {"session": sess, "agent": name, "pane": "t1", "backend": "hc",
            "state": "idle"}


def tab_item(**extra):
    state = new_state()
    state["items"][KEY].update(session=TAB, agent="ap-app-5", **extra)
    return state


def claude_session_of(live_entry, transcripts=("c-new",)):
    """scan() with the tab's live entry as given and the transcripts written for
    the given session ids: the item after."""
    state = tab_item(claude_session="c-old")
    with tempfile.TemporaryDirectory() as projects:
        for sid in transcripts:
            os.makedirs(os.path.join(projects, "proj"), exist_ok=True)
            open(os.path.join(projects, "proj", f"{sid}.jsonl"), "w").close()
        with mock.patch.object(scan, "PROJECTS_DIR", projects), \
                fake.fake_world(all_sessions=([], {"hc"}, {TAB}),
                                all_live={TAB: live_entry},
                                pr_detail=pr_detail, backend_for=scan.HC):
            scan.scan(state)
    return state["items"][KEY]


class ClaudeSessionTest(unittest.TestCase):
    def test_a_live_new_claude_session_updates_the_item(self):
        live = dict(agent_in(TAB), claude_session="c-new")
        self.assertEqual(claude_session_of(live)["claude_session"], "c-new")

    def test_an_item_tracked_before_the_field_gets_it(self):
        state = tab_item()
        live = dict(agent_in(TAB), claude_session="c-new")
        with tempfile.TemporaryDirectory() as projects, \
                mock.patch.object(scan, "PROJECTS_DIR", projects):
            os.makedirs(os.path.join(projects, "proj"))
            open(os.path.join(projects, "proj", "c-new.jsonl"), "w").close()
            with fake.fake_world(all_sessions=([], {"hc"}, {TAB}),
                                 all_live={TAB: live}, pr_detail=pr_detail,
                                 backend_for=scan.HC):
                scan.scan(state)
        self.assertEqual(state["items"][KEY]["claude_session"], "c-new")

    def test_a_new_session_with_no_transcript_keeps_the_stored_one(self):
        # A /clear with nothing typed: claude has a new id, but no transcript yet.
        live = dict(agent_in(TAB), claude_session="c-new")
        self.assertEqual(claude_session_of(live, transcripts=())["claude_session"],
                         "c-old")

    def test_another_agent_in_the_tab_does_not_change_it(self):
        live = dict(agent_in(TAB, name="ap-other-9"), claude_session="c-new")
        self.assertEqual(claude_session_of(live)["claude_session"], "c-old")

    def test_no_live_claude_session_keeps_the_stored_one(self):
        live = dict(agent_in(TAB), claude_session=None)
        self.assertEqual(claude_session_of(live)["claude_session"], "c-old")


class TickTest(unittest.TestCase):
    def test_tick_saves_the_transitions_and_writes_the_snapshot(self):
        state = new_state()
        with fake.fake_world(pr_detail=pr_detail):
            scan.save(state)
            code, out = run_tick("--quiet")
            self.assertEqual(code, 0)
            self.assertEqual(out, "")
            with open(scan.STATE_FILE) as fh:
                saved = json.load(fh)
            with open(scan.SNAPSHOT_FILE) as fh:
                snap = json.load(fh)
            self.assertEqual(saved["items"][KEY]["pending_rerequest"], HEAD)
            self.assertEqual(saved["tick_counts"], {"REVIEW": 1})
            self.assertIsInstance(saved["last_tick"], int)
            self.assertNotIn("last_scan", saved)
            self.assertIsInstance(snap["last_tick"], int)
            self.assertNotIn("orch", saved)
            self.assertEqual([(r["kind"], r["key"]) for r in snap["rows"]],
                             [("REVIEW", KEY)])

    def test_tick_prints_the_table_unless_quiet(self):
        with fake.fake_world(pr_detail=pr_detail):
            scan.save(new_state())
            code, out = run_tick()
        self.assertEqual(code, 0)
        self.assertIn(KEY, out)

    def test_tick_logs_only_a_change_of_table(self):
        with fake.fake_world(pr_detail=pr_detail):
            scan.save(new_state())
            run_tick("--quiet")
            run_tick("--quiet")
            self.assertEqual([e["kind"] for e in events()], ["tick"])

    def test_tick_logs_a_gone_row_once_it_untracks_the_item(self):
        gone = {"items": {KEY: {"mode": "fix", "pr": 5, "session": "w1"}}}
        with fake.fake_world(all_sessions=([], {"herdr"}, set()),
                             backend_for=lambda s: FakeBackend(),
                             pr_detail=pr_detail):
            scan.save(dict(scan.EMPTY, **gone))
            run_tick("--quiet")
            with open(scan.STATE_FILE) as fh:
                self.assertEqual(json.load(fh)["items"], {})
            self.assertIn({"at": mock.ANY, "kind": "gone", "key": KEY}, events())

    def test_tick_logs_a_re_request_that_caps_once(self):
        state = new_state()
        state["items"][KEY]["review_rounds"] = 3
        with fake.fake_world(pr_detail=pr_detail):
            scan.save(state)
            run_tick("--quiet")
            run_tick("--quiet")
            self.assertEqual([e for e in events() if e["kind"] == "capped"],
                             [{"at": mock.ANY, "kind": "capped", "key": KEY,
                               "round": 3, "why": "rerequest"}])

    def test_a_tick_that_finds_the_lock_held_returns_at_once(self):
        with fake.fake_world(), open(scan.TICK_LOCK, "w") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            code, out = run_tick("--quiet")
        self.assertEqual((code, out), (0, "tick already running\n"))
        self.assertFalse(os.path.exists(scan.STATE_FILE))

    def test_a_tick_that_finds_exec_lock_held_scans_but_does_not_wait_to_act(self):
        with fake.fake_world(), mock.patch.dict(os.environ, {"OCTOPILOT_ENGINE": "on"}), \
                open(scan.EXEC_LOCK, "w") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            code, out = run_tick()
        self.assertEqual(code, 0)
        self.assertIn("engine busy", out)

    def test_main_does_not_wrap_tick_in_the_state_lock(self):
        # tick takes the lock itself: main() wrapping it too would deadlock,
        # so count the entries instead of really locking.
        entries = []

        @contextlib.contextmanager
        def counting_lock():
            entries.append(1)
            yield

        with fake.fake_world(pr_detail=pr_detail), \
                mock.patch.object(scan, "locked", counting_lock), \
                mock.patch.object(sys, "argv", ["scan.py", "tick", "--quiet"]):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(scan.main(), 0)
            self.assertTrue(os.path.exists(scan.SNAPSHOT_FILE))
        self.assertEqual(len(entries), 1)

    def test_engine_runs_for_a_scratch_state_dir_or_the_installed_checkout(self):
        with tempfile.TemporaryDirectory() as live, \
                tempfile.TemporaryDirectory() as worktree, \
                mock.patch.object(scan, "installed_dir", return_value=live), \
                mock.patch.object(scan, "OCTOPILOT_DIR", live), \
                mock.patch.dict(os.environ):
            os.environ.pop("OCTOPILOT_STATE_DIR", None)
            self.assertTrue(scan.engine_allowed(live))
            # OCTOPILOT_DIR inherited from the live shell must not decide.
            self.assertFalse(scan.engine_allowed(worktree))
            os.environ["OCTOPILOT_STATE_DIR"] = fake.SCRATCH
            self.assertTrue(scan.engine_allowed(worktree))

    def test_engine_refuses_a_live_state_dir_from_a_worktree(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(scan, "installed_dir", return_value=tmp), \
                mock.patch.dict(os.environ):
            legacy = os.path.join(tmp, "octopilot")
            groups = os.path.join(tmp, "octopilot-groups")
            os.makedirs(legacy)
            os.makedirs(os.path.join(groups, "projects"))
            os.symlink(legacy, os.path.join(groups, "vocdoni"))
            worktree = os.path.join(tmp, "wt")
            with mock.patch.object(scan, "LEGACY_STATE_DIR", legacy), \
                    mock.patch.object(scan, "GROUPS_STATE_DIR", groups):
                for state in (legacy, os.path.join(groups, "vocdoni"),
                              os.path.join(groups, "projects")):
                    with self.subTest(state=state), \
                            mock.patch.object(scan, "STATE_FILE", os.path.join(state, "state.json")):
                        os.environ["OCTOPILOT_STATE_DIR"] = state
                        self.assertFalse(scan.engine_allowed(worktree))
                        self.assertTrue(scan.engine_allowed(tmp))
                scratch = os.path.join(tmp, "octopilot-gui-test")
                with mock.patch.object(scan, "STATE_FILE", os.path.join(scratch, "state.json")):
                    os.environ["OCTOPILOT_STATE_DIR"] = scratch
                    self.assertTrue(scan.engine_allowed(worktree))


SESSION = "1f2e3d4c-0000-4000-8000-000000000001"
RESUMED = "1f2e3d4c-0000-4000-8000-000000000002"


class LauncherSessionsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp(prefix="launcher-", dir=fake.SCRATCH)
        self.addCleanup(shutil.rmtree, folder, True)
        self.projects = os.path.join(folder, "projects")
        self.sessions = os.path.join(folder, "sessions")
        os.makedirs(self.sessions)
        self.addresses, self.infos = {}, {}
        mock.patch.object(scan, "PROJECTS_DIR", self.projects).start()
        mock.patch.object(scan, "SESSIONS_DIR", self.sessions).start()
        mock.patch.object(scan, "agent_address",
                          side_effect=lambda agent: self.addresses.get(agent)).start()
        mock.patch.object(scan, "terminal_info",
                          side_effect=lambda address: self.infos.get(address)).start()
        self.addCleanup(mock.patch.stopall)

    def run_claude(self, agent, session=SESSION, pid=4242, cwd="/work/repo", fg_cwd=None):
        """A terminal running claude in the foreground, as claude's own session file says."""
        self.addresses[agent] = f"t-{agent}"
        fg = {"pid": pid, "name": "claude"}
        if fg_cwd:
            fg["cwd"] = fg_cwd
        self.infos[f"t-{agent}"] = {"foreground": fg, "cwd": cwd}
        with open(os.path.join(self.sessions, f"{pid}.json"), "w") as fh:
            json.dump({"pid": pid, "sessionId": session}, fh)

    def write_transcript(self, session=SESSION):
        folder = os.path.join(self.projects, "-work-repo")
        os.makedirs(folder, exist_ok=True)
        open(os.path.join(folder, f"{session}.jsonl"), "w").close()

    def test_a_running_launcher_stores_its_live_session_and_cwd(self):
        self.run_claude(scan.PROMPTER_AGENT)
        self.run_claude(scan.CODE_AGENT, session=RESUMED, pid=4343, cwd="/work/other")
        self.write_transcript(SESSION)
        self.write_transcript(RESUMED)
        state = {}
        scan.record_launcher_sessions(state)
        self.assertEqual(state["launcher_sessions"], {
            scan.PROMPTER_AGENT: {"session": SESSION, "cwd": "/work/repo"},
            scan.CODE_AGENT: {"session": RESUMED, "cwd": "/work/other"},
        })

    def test_a_clear_in_the_launcher_stores_the_new_session(self):
        self.run_claude(scan.PROMPTER_AGENT)
        self.write_transcript(SESSION)
        state = {}
        scan.record_launcher_sessions(state)
        self.run_claude(scan.PROMPTER_AGENT, session=RESUMED)
        self.write_transcript(RESUMED)
        scan.record_launcher_sessions(state)
        self.assertEqual(state["launcher_sessions"][scan.PROMPTER_AGENT]["session"], RESUMED)

    def test_a_fresh_clear_with_no_transcript_keeps_the_earlier_session(self):
        self.run_claude(scan.PROMPTER_AGENT)
        self.write_transcript(SESSION)
        state = {}
        scan.record_launcher_sessions(state)
        self.run_claude(scan.PROMPTER_AGENT, session=RESUMED)
        scan.record_launcher_sessions(state)
        self.assertEqual(state["launcher_sessions"][scan.PROMPTER_AGENT],
                         {"session": SESSION, "cwd": "/work/repo"})

    def test_the_cwd_is_the_foreground_claudes_folder_when_it_has_one(self):
        self.run_claude(scan.PROMPTER_AGENT, cwd="/work/terminal", fg_cwd="/work/claude")
        self.write_transcript(SESSION)
        state = {}
        scan.record_launcher_sessions(state)
        self.assertEqual(state["launcher_sessions"][scan.PROMPTER_AGENT]["cwd"], "/work/claude")

    def test_a_launcher_not_running_keeps_its_last_value(self):
        before = {scan.PROMPTER_AGENT: {"session": SESSION, "cwd": "/work/repo"}}
        state = {"launcher_sessions": dict(before)}
        scan.record_launcher_sessions(state)
        self.assertEqual(state["launcher_sessions"], before)

    def test_the_launcher_session_prints_id_and_cwd_when_the_transcript_exists(self):
        self.run_claude(scan.PROMPTER_AGENT, pid=999999999)  # no live process on it
        self.write_transcript()
        state = {}
        scan.record_launcher_sessions(state)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scan.launcher_session(["launcher-session", scan.PROMPTER_AGENT], state)
        self.assertEqual((code, out.getvalue()), (0, f"{SESSION}\t/work/repo\n"))

    def test_the_launcher_session_prints_nothing_without_a_transcript(self):
        state = {"launcher_sessions": {scan.PROMPTER_AGENT: {"session": SESSION, "cwd": "/x"}}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scan.launcher_session(["launcher-session", scan.PROMPTER_AGENT], state)
        self.assertEqual((code, out.getvalue()), (0, ""))

    def write_session_file(self, pid, session, proc_start=None):
        """claude's sessions/<pid>.json for a process, with its procStart when given."""
        doc = {"pid": pid, "sessionId": session}
        if proc_start is not None:
            doc["procStart"] = proc_start
        with open(os.path.join(self.sessions, f"{pid}.json"), "w") as fh:
            json.dump(doc, fh)

    def test_the_launcher_session_prints_nothing_while_a_live_claude_runs_it(self):
        self.write_transcript()
        # This test process is alive, and its procStart matches /proc.
        self.write_session_file(os.getpid(), SESSION, scan.proc_start(os.getpid()))
        state = {"launcher_sessions": {scan.PROMPTER_AGENT: {"session": SESSION, "cwd": "/work/repo"}}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scan.launcher_session(["launcher-session", scan.PROMPTER_AGENT], state)
        self.assertEqual((code, out.getvalue()), (0, ""))

    def test_the_launcher_session_ignores_a_dead_or_recycled_claude_on_it(self):
        self.write_transcript()
        self.write_session_file(999999999, SESSION)  # no such process
        self.write_session_file(os.getpid(), SESSION, "0")  # procStart of another process
        state = {"launcher_sessions": {scan.PROMPTER_AGENT: {"session": SESSION, "cwd": "/work/repo"}}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scan.launcher_session(["launcher-session", scan.PROMPTER_AGENT], state)
        self.assertEqual((code, out.getvalue()), (0, f"{SESSION}\t/work/repo\n"))

    def test_the_launcher_session_prints_nothing_for_an_agent_never_recorded(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scan.launcher_session(["launcher-session", scan.CODE_AGENT], {})
        self.assertEqual((code, out.getvalue()), (0, ""))

    def test_tick_records_the_launcher_sessions(self):
        with fake.fake_world(pr_detail=pr_detail) as world:
            scan.save(new_state())
            run_tick("--quiet")
            self.assertEqual(len(world.named("record_launcher_sessions")), 1)


def headless_in(space):
    """own_labels stand-in: this checkout's headless, parked in `space`."""
    def own_labels(agent):
        if agent == scan.HEADLESS_AGENT:
            return {"octopilot.space": space}
        return None
    return own_labels


class OctopilotClosedTest(unittest.TestCase):
    def closed(self, backend="hc", spaces=None, labels=None):
        with mock.patch.object(scan, "OCTOPILOT_BACKEND", backend), \
                mock.patch.object(scan.HC, "spaces", return_value=spaces), \
                mock.patch.object(scan, "own_labels", side_effect=labels):
            return scan.octopilot_closed()

    def test_the_space_of_a_running_headless_is_gone(self):
        self.assertTrue(self.closed(spaces=[], labels=headless_in("sp1")))

    def test_an_open_space_is_not_closed(self):
        self.assertFalse(self.closed(spaces=[{"id": "sp1"}],
                                     labels=headless_in("sp1")))

    def test_herdr_app_not_answering_is_not_closed(self):
        self.assertFalse(self.closed(spaces=None, labels=headless_in("sp1")))

    def test_no_headless_here_is_not_closed(self):
        self.assertFalse(self.closed(spaces=[], labels=lambda agent: None))

    def test_the_herdr_backend_is_never_closed(self):
        self.assertFalse(self.closed(backend="herdr", spaces=[],
                                     labels=headless_in("sp1")))


class OctopilotReopenedTest(unittest.TestCase):
    def reopened(self, spaces=None, labels=None):
        with mock.patch.object(scan.HC, "spaces", return_value=spaces), \
                mock.patch.object(scan, "own_labels", side_effect=labels):
            return scan.octopilot_reopened()

    def test_the_space_listed_again_is_reopened(self):
        self.assertTrue(self.reopened(spaces=[{"id": "sp1"}],
                                      labels=headless_in("sp1")))

    def test_a_space_not_listed_is_not_reopened(self):
        self.assertFalse(self.reopened(spaces=[], labels=headless_in("sp1")))

    def test_herdr_app_not_answering_is_not_reopened(self):
        self.assertFalse(self.reopened(spaces=None, labels=headless_in("sp1")))


class TickWhileOctopilotClosedTest(unittest.TestCase):
    def test_a_closed_space_leaves_the_state_and_the_rows_alone(self):
        gone = {"items": {KEY: {"mode": "fix", "pr": 5, "session": "w1"}}}
        with fake.fake_world(octopilot_closed=True,
                             all_sessions=([], {"hc"}, set()),
                             backend_for=lambda s: FakeBackend(),
                             pr_detail=pr_detail):
            scan.save(dict(scan.EMPTY, **gone))
            with open(scan.STATE_FILE) as fh:
                before = fh.read()
            code, out = run_tick()
            with open(scan.STATE_FILE) as fh:
                self.assertEqual(fh.read(), before)
            self.assertFalse(os.path.exists(scan.SNAPSHOT_FILE))
            self.assertEqual([e["kind"] for e in events()], ["closed"])
        self.assertEqual((code, out), (0, "octopilot closed: its space is gone; "
                                          "run Open Octopilot\n"))

    def test_the_notice_and_the_closed_event_come_once_per_closing(self):
        with fake.fake_world(octopilot_closed=True, pr_detail=pr_detail):
            scan.save(new_state())
            _, first = run_tick()
            _, again = run_tick()
            self.assertIn("octopilot closed", first)
            self.assertEqual(again, "")
            self.assertEqual([e["kind"] for e in events()], ["closed"])

    def test_a_quiet_closed_tick_prints_nothing_but_logs_the_closing(self):
        with fake.fake_world(octopilot_closed=True, pr_detail=pr_detail):
            scan.save(new_state())
            code, out = run_tick("--quiet")
            self.assertEqual((code, out), (0, ""))
            self.assertEqual([e["kind"] for e in events()], ["closed"])

    def test_the_space_back_clears_the_marker_and_the_tick_runs_again(self):
        with fake.fake_world(pr_detail=pr_detail):
            scan.save(new_state())
            with mock.patch.object(scan, "octopilot_closed", return_value=True):
                run_tick("--quiet")
            self.assertTrue(os.path.exists(scan.CLOSED_FILE))
            with mock.patch.object(scan, "octopilot_reopened", return_value=True):
                code, out = run_tick("--quiet")
            self.assertFalse(os.path.exists(scan.CLOSED_FILE))
            with open(scan.STATE_FILE) as fh:
                saved = json.load(fh)
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(saved["items"][KEY]["pending_rerequest"], HEAD)

    def test_a_herdr_app_flap_keeps_the_marker_and_logs_no_second_closed(self):
        with fake.fake_world(pr_detail=pr_detail):
            scan.save(new_state())
            with mock.patch.object(scan, "octopilot_closed", return_value=True):
                run_tick("--quiet")
            # herdr-app does not answer: neither closed nor reopened.
            with mock.patch.object(scan, "octopilot_closed", return_value=False), \
                    mock.patch.object(scan, "octopilot_reopened", return_value=False):
                run_tick("--quiet")
            self.assertTrue(os.path.exists(scan.CLOSED_FILE))
            with mock.patch.object(scan, "octopilot_closed", return_value=True):
                run_tick("--quiet")
            self.assertEqual([e["kind"] for e in events()].count("closed"), 1)

    def test_tick_runs_as_today_when_herdr_app_does_not_answer(self):
        with mock.patch.object(scan, "OCTOPILOT_BACKEND", "hc"), \
                mock.patch.object(scan.HC, "spaces", return_value=None), \
                mock.patch.object(scan, "own_labels", side_effect=headless_in("sp1")), \
                fake.fake_world(octopilot_closed=scan.octopilot_closed,
                                pr_detail=pr_detail):
            scan.save(new_state())
            code, out = run_tick("--quiet")
            with open(scan.STATE_FILE) as fh:
                saved = json.load(fh)
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(saved["items"][KEY]["pending_rerequest"], HEAD)


class ProcStartTest(unittest.TestCase):
    def no_proc(self):
        """open() of /proc/<pid>/stat fails, as on macOS."""
        return mock.patch.object(scan, "open", create=True, side_effect=OSError)

    def test_this_process_has_a_start_that_stays_the_same(self):
        first = scan.proc_start(os.getpid())
        self.assertTrue(first)
        self.assertEqual(scan.proc_start(os.getpid()), first)

    def test_a_pid_with_no_process_has_no_start(self):
        self.assertIsNone(scan.proc_start(999999999))

    def test_without_proc_ps_gives_the_start_in_utc_and_collapsed(self):
        done = subprocess.CompletedProcess([], 0, stdout="Tue Dec  1 10:00:00 2026\n")
        with self.no_proc(), mock.patch.object(scan.os.path, "isdir", return_value=False), \
                mock.patch.object(scan.subprocess, "run", return_value=done) as run:
            self.assertEqual(scan.proc_start(4242), "Tue Dec 1 10:00:00 2026")
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["ps", "-o", "lstart=", "-p", "4242"])
        self.assertEqual((kwargs["env"]["LC_ALL"], kwargs["env"]["TZ"]), ("C", "UTC"))

    def test_without_proc_a_failing_empty_or_timed_out_ps_gives_none(self):
        failed = subprocess.CompletedProcess([], 1, stdout="")
        empty = subprocess.CompletedProcess([], 0, stdout="\n")
        with self.no_proc(), mock.patch.object(scan.os.path, "isdir", return_value=False):
            for result in (failed, empty):
                with mock.patch.object(scan.subprocess, "run", return_value=result):
                    self.assertIsNone(scan.proc_start(4242))
            timeout = subprocess.TimeoutExpired("ps", 5)
            with mock.patch.object(scan.subprocess, "run", side_effect=timeout):
                self.assertIsNone(scan.proc_start(4242))

    def test_with_proc_a_missing_process_is_none_and_ps_is_not_run(self):
        with self.no_proc(), mock.patch.object(scan.os.path, "isdir", return_value=True), \
                mock.patch.object(scan.subprocess, "run") as run:
            self.assertIsNone(scan.proc_start(4242))
        run.assert_not_called()


class ForegroundProgramTest(unittest.TestCase):
    def test_a_claude_named_by_its_version_is_claude(self):
        info = {"foreground": {"argv": ["claude"], "name": "2.1.354"}}
        self.assertEqual(scan.foreground_program(info), "claude")

    def test_a_claude_argv_with_a_path_is_claude(self):
        info = {"foreground": {"argv": ["/opt/bin/claude"], "name": "2.1.354"}}
        self.assertEqual(scan.foreground_program(info), "claude")

    def test_other_programs_keep_their_name(self):
        info = {"foreground": {"argv": ["-zsh"], "name": "zsh"}}
        self.assertEqual(scan.foreground_program(info), "zsh")

    def test_missing_or_null_fields_do_not_fail(self):
        cases = [({}, None), ({"foreground": None}, None), ({"foreground": {}}, None),
                 ({"foreground": {"argv": None, "name": "zsh"}}, "zsh"),
                 ({"foreground": {"argv": [None], "name": "bash"}}, "bash"),
                 ({"foreground": {"argv": [], "name": "claude"}}, "claude")]
        for info, name in cases:
            with self.subTest(info=info):
                self.assertEqual(scan.foreground_program(info), name)


class LiveSessionIdTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp(prefix="live-", dir=fake.SCRATCH)
        self.addCleanup(shutil.rmtree, folder, True)
        self.sessions = folder
        mock.patch.object(scan, "SESSIONS_DIR", folder).start()
        self.addCleanup(mock.patch.stopall)

    def test_the_session_of_a_versioned_claude_in_the_foreground(self):
        # macOS records procStart in the same format, but with the spaces of the day kept.
        with mock.patch.object(scan, "proc_start", return_value="Tue Dec 1 10:00:00 2026"):
            with open(os.path.join(self.sessions, "4242.json"), "w") as fh:
                json.dump({"pid": 4242, "sessionId": SESSION,
                           "procStart": "Tue Dec  1 10:00:00 2026"}, fh)
            info = {"foreground": {"pid": 4242, "argv": ["claude"], "name": "2.1.354"}}
            self.assertEqual(scan.live_session_id(info), SESSION)
