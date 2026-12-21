"""open-gui.sh with and without a herdr-app window: the engine's locks, the window check, the
layout read through scan.sh core-layout, the windowless build (hc runs, labels-only spaces), the
window steps left in layout-pending, and layout.json. Runs the real launcher with herdr-app, hc and
scan.sh shimmed on PATH; each shim appends its argv to a trace. No window is ever opened, and
nothing is read from herdr-core but through the shim."""
import hashlib
import json
import os
import pty
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

from tests import SCRATCH

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(REPO, "herdr", "open-gui.sh")

# A shim logs its argv, and a line in $SHIM/fds when fd 8 or 9 (the engine's locks) is open.
# herdr-app status exits 2 with no window, 0 with $SHIM/window ($SHIM/hang: 124, which is no
# window too; $SHIM/on_status runs first). With $SHIM/space, `do` commands answer (pane.split
# tp, tab.new tc, space.new s1 and th), other commands exit 1: no window, no answer.
# A run without a window must make no herdr-app `do` call at all.
LOCKFREE = """import fcntl, sys
for path in sys.argv[1:]:
    with open(path, "a") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.exit(1)
"""


def lock_free(path):
    return subprocess.run([sys.executable, "-c", LOCKFREE, path])


SHIMS = {
    "herdr-app": '''#!/bin/sh
echo "herdr-app $*" >> "$SHIM/trace"
( : >&8 ) 2>/dev/null && echo "herdr-app 8" >> "$SHIM/fds"
( : >&9 ) 2>/dev/null && echo "herdr-app 9" >> "$SHIM/fds"
if [ "$1" = status ]; then
  [ -f "$SHIM/on_status" ] && sh "$SHIM/on_status"
  [ -f "$SHIM/hang" ] && exit 124
  [ -f "$SHIM/window" ] && exit 0
  echo "herdr-app: no Herdr window at $SHIM/herdr-app.sock: No such file or directory" >&2
  exit 2
fi
if [ -f "$SHIM/space" ]; then
  # keep_refusals: that many terminal.keep calls are refused, as herdr-app refuses a terminal it
  # does not list yet; a kept terminal is listed in $SHIM/kept (layout.py shows it).
  if [ "$2" = terminal.keep ]; then
    n=$(cat "$SHIM/keep_refusals" 2>/dev/null || echo 0)
    if [ "$n" -gt 0 ]; then
      echo $((n - 1)) > "$SHIM/keep_refusals"
      echo 'no running terminal "'"$4"'"' >&2
      exit 1
    fi
    echo "$4" >> "$SHIM/kept"
    echo '{}'
    exit 0
  fi
  case "$2" in
    pane.split) echo '{"terminal":"tp","pane":"p2"}' ;;
    tab.new) [ -f "$SHIM/core-after-tab-new.json" ] && cp "$SHIM/core-after-tab-new.json" "$SHIM/core-layout.json"
      echo '{"terminal":"tc","pane":"p4"}' ;;
    tab.close) [ -f "$SHIM/core-after-close.json" ] && cp "$SHIM/core-after-close.json" "$SHIM/core-layout.json"
      echo '{}' ;;
    space.new) echo '{"space":"s1","terminal":"th"}' ;;
    *) echo '{}' ;;
  esac
  exit 0
fi
exit 1
''',
    "hc": '''#!/bin/sh
echo "hc $*" >> "$SHIM/trace"
( : >&8 ) 2>/dev/null && echo "hc 8" >> "$SHIM/fds"
# run starts a terminal (hc_run.py records it for layout.py); kill and rm end one.
if [ "$1" = run ]; then exec python3 "$SHIM/hc_run.py" "$@"; fi
if [ "$1" = kill ] || [ "$1" = rm ]; then echo "$2" >> "$SHIM/ended"; fi
case "$1 $2" in
  "ls --json")
    # ls --label <label> reads ls-<label>.json, a plain ls reads ls.json; none means no terminals.
    if [ "$3" = --label ]; then f="$SHIM/ls-$4.json"; else f="$SHIM/ls.json"; fi
    # headless_hidden: that many listings of the headless answer none, as the core does before it lists it.
    if [ "$4" = octopilot.agent=octopilot-headless ] && [ -f "$SHIM/headless_hidden" ] \
      && [ "$(cat "$SHIM/headless_hidden")" -gt 0 ]; then
      echo $(( $(cat "$SHIM/headless_hidden") - 1 )) > "$SHIM/headless_hidden"
      echo '{"terminals": []}'
      exit 0
    fi
    if [ -f "$f" ]; then cat "$f"; else echo '{"terminals": []}'; fi ;;
  "get "*) [ -f "$SHIM/get-$2.gone" ] && exit 1; cat "$SHIM/get-$2.json" 2>/dev/null || echo '{}' ;;
esac
''',
    # hc run: the address is t-<agent> for a labelled agent, else t-<n>. Each run is kept in runs.jsonl.
    "hc_run.py": '''import json, os, sys
shim = os.environ["SHIM"]
args = sys.argv[1:]
labels, cwd, i = {}, None, 0
while i < len(args) and args[i] != "--":
    if args[i] == "--label":
        key, _, value = args[i + 1].partition("=")
        labels[key] = value
        i += 2
        continue
    if args[i] == "--cwd":
        cwd = args[i + 1]
    i += 1
runs = os.path.join(shim, "runs.jsonl")
count = len(open(runs).read().splitlines()) if os.path.exists(runs) else 0
agent = labels.get("octopilot.agent", "")
address = "t-" + agent[len("octopilot-"):] if agent.startswith("octopilot-") else f"t-{count + 1}"
with open(runs, "a") as fh:
    fh.write(json.dumps({"address": address, "labels": labels, "cwd": cwd,
                         "keep": "--keep" in args, "argv": args[i + 1:]}) + "\\n")
print(json.dumps({"address": address}))
''',
    # core-layout: the layout file, minus the terminals ended since, plus the terminals hc run
    # started with a herdr.space and herdr.tab label, in that tab (created if missing).
    "layout.py": '''import json, os, sys
shim = os.environ["SHIM"]
# Spaces made of labels only (no document entry) are listed with pending: true when the launcher
# asks for pending spaces (no window), and as they are when a window is there to adopt them.
window = os.path.exists(os.path.join(shim, "window"))
pending = "--pending" in sys.argv[1:]
def read(name, default):
    path = os.path.join(shim, name)
    if not os.path.exists(path):
        return default
    return json.load(open(path))
ended = set(open(os.path.join(shim, "ended")).read().split()) if os.path.exists(os.path.join(shim, "ended")) else set()
spaces = read("core-layout.json", [])
for space in spaces:
    for tab in space["tabs"]:
        tab["terminals"] = [t for t in tab["terminals"] if t["terminal"] not in ended]
runs = [json.loads(line) for line in open(os.path.join(shim, "runs.jsonl"))] \\
    if os.path.exists(os.path.join(shim, "runs.jsonl")) else []
for run in runs:
    labels, address = run["labels"], run["address"]
    space_id, tab_id = labels.get("herdr.space"), labels.get("herdr.tab")
    if not space_id or not tab_id or address in ended:
        continue
    space = next((s for s in spaces if s["id"] == space_id), None)
    if space is None:
        if not (window or pending):
            continue
        space = {"id": space_id, "name": "", "folder": None, "tabs": []}
        if pending:
            space["pending"] = True
        spaces.append(space)
    tab = next((t for t in space["tabs"] if t["id"] == tab_id), None)
    if tab is None:
        tab = {"id": tab_id, "name": "", "terminals": [], "mods": []}
        space["tabs"].append(tab)
    pane = None if space.get("pending") else "p-" + address
    tab["terminals"].append({"terminal": address, "pane": pane, "name": None})
# The terminals herdr-app showed with terminal.keep, in a tab of their own (tk) of the first space.
kept = open(os.path.join(shim, "kept")).read().split() if os.path.exists(os.path.join(shim, "kept")) else []
listed = {t["terminal"] for s in spaces for tab in s["tabs"] for t in tab["terminals"]}
for address in kept:
    if address in ended or address in listed:
        continue
    tab = next((t for t in spaces[0]["tabs"] if t["id"] == "tk"), None)
    if tab is None:
        tab = {"id": "tk", "name": "", "terminals": [], "mods": []}
        spaces[0]["tabs"].append(tab)
    tab["terminals"].append({"terminal": address, "pane": "p-" + address, "name": None})
print(json.dumps(spaces))
''',
}

# The checkout's scan.sh: core-layout (--pending too) prints $SHIM/core-layout.json (no spaces when
# there is none), or null as scan.py does when the core does not answer ($SHIM/core_down, or once more
# calls than $SHIM/core_down_after: the first N calls answer). restore-sessions
# and request are logged with whether the engine's locks are free (flock -n) at that moment;
# restore-sessions exits with $SHIM/restore_rc when there is one. Every other subcommand runs
# the real scan.sh (REAL below).
SCAN_SHIM = '''#!/bin/sh
locks() {
  if python3 "$SHIM/lockfree.py" "$OCTOPILOT_STATE_DIR/tick.lock" "$OCTOPILOT_STATE_DIR/exec.lock"
  then echo free; else echo held; fi
}
case "$1" in
  core-layout)
    shift
    n=$(( $(cat "$SHIM/core-calls" 2>/dev/null || echo 0) + 1 ))
    echo "$n" > "$SHIM/core-calls"
    if [ -f "$SHIM/core_down" ]; then echo null; exit 0; fi
    if [ -f "$SHIM/core_down_after" ] && [ "$n" -gt "$(cat "$SHIM/core_down_after")" ]; then
      echo null; exit 0
    fi
    exec python3 "$SHIM/layout.py" "$@" ;;
  restore-sessions)
    echo "scan restore-sessions locks=$(locks)" >> "$SHIM/trace"
    ( : >&8 ) 2>/dev/null && echo "scan restore-sessions 8" >> "$SHIM/fds"
    echo "$OCTOPILOT_LAUNCHER_LOCKED" > "$SHIM/restore_env"
    [ -f "$SHIM/restore_rc" ] && exit "$(cat "$SHIM/restore_rc")"
    exit 0 ;;
  request)
    echo "scan $* locks=$(locks)" >> "$SHIM/trace"
    exit 0 ;;
  installed-dir)
    if [ -n "$OCTOPILOT_TEST_LIVE" ]; then echo "$OCTOPILOT_TEST_LIVE"; exit 0; fi ;;
esac
exec "REAL" "$@"
'''

# A terminal's `hc get --json` as the labels, foreground and creation time the launcher reads.
def terminal_json(dir_, labels=None, fg="zsh", created_ms=0, argv=None):
    doc = {"labels": {"octopilot.dir": dir_, **(labels or {})},
           "foreground": {"name": fg}, "created_ms": created_ms}
    if argv is not None:
        doc["argv"] = argv
    return doc


def now_ms():
    return int(time.time() * 1000)


class OpenGuiWindowTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="open-gui-", dir=SCRATCH)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.shim = os.path.join(self.root, "shim")
        # The legacy state dir is the test state: a terminal without octopilot.state is this one's.
        self.xdg = os.path.join(self.root, "xdg")
        self.state = os.path.join(self.xdg, "octopilot")
        os.makedirs(self.shim)
        os.makedirs(self.state)
        for name, body in SHIMS.items():
            path = os.path.join(self.shim, name)
            with open(path, "w") as fh:
                fh.write(body)
            os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        self.write("lockfree.py", LOCKFREE)
        self.checkout = self.copy_checkout()

    def write(self, name, text):
        with open(os.path.join(self.shim, name), "w") as fh:
            fh.write(text)

    def copy_checkout(self):
        """A checkout with the launcher and config.sh copied, and the shim scan.sh (SCAN_SHIM).
        The tests' checkout (self.checkout): its launcher, the one run."""
        checkout = os.path.join(self.root, "octopilot")
        os.makedirs(os.path.join(checkout, "herdr"))
        shutil.copy(LAUNCHER, os.path.join(checkout, "herdr", "open-gui.sh"))
        shutil.copy(os.path.join(REPO, "config.sh"), checkout)
        shutil.copy(os.path.join(REPO, "group-name.sh"), checkout)
        scan = os.path.join(checkout, "scan.sh")
        with open(scan, "w") as fh:
            fh.write(SCAN_SHIM.replace('"REAL"', '"' + os.path.join(REPO, "scan.sh") + '"'))
        os.chmod(scan, os.stat(scan).st_mode | stat.S_IEXEC)
        return checkout

    def launcher_env(self, home=None):
        env = {
            **os.environ,
            "SHIM": self.shim,
            "PATH": self.shim + os.pathsep + os.environ["PATH"],
            "OCTOPILOT_STATE_DIR": self.state,
            "XDG_STATE_HOME": self.xdg,
            "OCTOPILOT_CODE_TAB": "1",
            "HERDR_APP_HOME": os.path.join(self.root, "app-home"),
            "HOME_REPOS": "none/none",
            "ISSUE_ORGS": "none-org",
            "CLONE_ROOTS": os.path.join(self.root, "no-clones"),
            # The copy stands for the live checkout: the legacy state is the test state. A test
            # of the non-live guard unsets it.
            "OCTOPILOT_TEST_LIVE": os.path.realpath(self.checkout),
        }
        if home:
            env["HOME"] = home  # where scan.py finds the claude transcripts
        return env

    def launch(self, *args, home=None, checkout=None, extra_env=None, unset=()):
        launcher = os.path.join(checkout or self.checkout, "herdr", "open-gui.sh")
        env = {**self.launcher_env(home), **(extra_env or {})}
        for name in unset:
            env.pop(name, None)
        return subprocess.run(["bash", launcher, *args], env=env, cwd=self.root, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)

    def trace(self):
        path = os.path.join(self.shim, "trace")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return fh.read().splitlines()

    def runs(self):
        """Every hc run the launcher made, as layout.py reads them (labels, keep, argv)."""
        path = os.path.join(self.shim, "runs.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [json.loads(line) for line in fh.read().splitlines()]

    def run_of(self, agent):
        """The hc run labelled octopilot.agent=<agent>, which must be the only one."""
        found = [r for r in self.runs() if r["labels"].get("octopilot.agent") == agent]
        self.assertEqual(len(found), 1, (agent, self.runs()))
        return found[0]

    def assert_no_window_calls(self, res):
        """A run without a window makes no herdr-app do call at all."""
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse([t for t in self.trace() if t.startswith("herdr-app do")], self.trace())

    def argv_of(self, verb):
        """The argv (a JSON array) that the first `herdr-app do <verb>` call was given."""
        for line in self.trace():
            if line.startswith(f"herdr-app do {verb} "):
                argv, _ = json.JSONDecoder().raw_decode(line.split(" --argv ", 1)[1])
                return argv
        self.fail(f"no herdr-app do {verb} with an argv in {self.trace()}")

    def record_sessions(self, sessions, home, transcripts=True):
        """The state's launcher_sessions ({agent: (session, cwd)}), and each session's transcript."""
        with open(os.path.join(self.state, "state.json"), "w") as fh:
            json.dump({"launcher_sessions": {
                agent: {"session": sid, "cwd": cwd} for agent, (sid, cwd) in sessions.items()}}, fh)
        if not transcripts:
            return
        folder = os.path.join(home, ".claude", "projects", "scratch")
        os.makedirs(folder, exist_ok=True)
        for sid, _ in sessions.values():
            open(os.path.join(folder, sid + ".jsonl"), "w").close()

    def app_listing(self):
        """The space s1 with the host th (tab OCTOPILOT, pane p1), tp and tc, as scan.sh core-layout lists them."""
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t1", "name": "OCTOPILOT", "terminals": [{"terminal": "th", "pane": "p1", "name": None}], "mods": []},
            {"id": "t3", "name": "engine", "terminals": [{"terminal": "tp", "pane": "p2", "name": None}], "mods": []},
            {"id": "t5", "name": "scratch", "terminals": [{"terminal": "tc", "pane": "p4", "name": None}], "mods": []},
        ]}]))

    def running_app(self):
        """A herdr-app that answers (its window is open), with the app_listing."""
        self.write("window", "")
        self.write("space", "")
        self.app_listing()

    def shown_host(self):
        """This checkout's headless, shown in space s1 (tab OCTOPILOT, pane p1) of a running herdr-app."""
        self.running_app()
        self.write("ls-octopilot.agent=octopilot-headless.json",
                   json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"},
            fg="uv")))

    def test_no_window_and_no_space_builds_a_labels_only_space(self):
        res = self.launch()
        out = res.stdout + res.stderr
        self.assert_no_window_calls(res)
        self.assertNotIn("No Octopilot space", out)
        headless = self.run_of("octopilot-headless")
        space = headless["labels"]["herdr.space"]
        self.assertRegex(space, r"^sp[0-9a-f]{32}$")
        self.assertRegex(headless["labels"]["herdr.tab"], r"^tb[0-9a-f]{32}$")
        self.assertEqual(headless["labels"]["octopilot.space"], space)
        self.assertEqual(headless["labels"]["octopilot.dir"], os.path.realpath(self.checkout))
        self.assertEqual(headless["labels"]["octopilot.state"], self.state)
        self.assertIn("--headless", headless["argv"])
        self.assertFalse(headless["keep"])
        # The prompter is hidden from birth (octopilot.space only); the code agent is in a tab of its own.
        prompter = self.run_of("octopilot-prompter")
        self.assertEqual(prompter["labels"]["octopilot.space"], space)
        self.assertNotIn("herdr.space", prompter["labels"])
        code = self.run_of("octopilot-code")
        self.assertEqual(code["labels"]["herdr.space"], space)
        self.assertRegex(code["labels"]["herdr.tab"], r"^tb[0-9a-f]{32}$")
        self.assertNotEqual(code["labels"]["herdr.tab"], headless["labels"]["herdr.tab"])
        self.assertTrue(code["keep"])
        self.assert_restored_between_runs_and_tick(self.trace())

    def test_a_window_that_does_not_answer_in_time_builds_without_one(self):
        self.write("hang", "")
        res = self.launch()
        self.assert_no_window_calls(res)
        self.assertRegex(self.run_of("octopilot-headless")["labels"]["herdr.space"], r"^sp[0-9a-f]{32}$")

    def test_lock_wait_says_so_before_it_blocks(self):
        tick_lock = os.path.join(self.state, "tick.lock")
        holder = subprocess.Popen([sys.executable, "-c", "import fcntl, sys, time; fh = open(sys.argv[1], 'a'); fcntl.flock(fh.fileno(), fcntl.LOCK_EX); time.sleep(2)", tick_lock])
        self.addCleanup(holder.wait)
        for _ in range(100):
            if lock_free(tick_lock).returncode != 0:
                break
            time.sleep(0.05)
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertIn("waiting for the engine's tick to finish", out)

    def test_children_do_not_inherit_the_locks(self):
        self.write("window", "")
        self.app_listing()
        self.launch()
        fds = os.path.join(self.shim, "fds")
        opened = open(fds).read().splitlines() if os.path.exists(fds) else []
        self.assertEqual(opened, [])

    def test_no_window_with_a_labelled_space_runs_to_the_end(self):
        self.app_listing()
        self.write("ls-octopilot.agent=octopilot-headless.json",
                   json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"},
            fg="uv")))
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertNotIn("No Octopilot space", out)
        self.assertNotIn("does not answer", out)
        self.assertEqual(res.returncode, 0, out)
        self.assert_no_window_calls(res)
        self.assertIn("skipped the tab order", out)
        self.assertIn("skipped parking the engine terminals", out)
        # The prompter is hidden from birth; the code agent is in the space's own new tab.
        prompter = self.run_of("octopilot-prompter")
        self.assertEqual(prompter["labels"]["octopilot.space"], "s1")
        self.assertNotIn("herdr.space", prompter["labels"])
        code = self.run_of("octopilot-code")
        self.assertEqual(code["labels"]["herdr.space"], "s1")
        self.assertTrue(code["labels"]["herdr.tab"].startswith("tb"), code)
        self.assertEqual(len(code["labels"]["herdr.tab"]), 34, code)
        self.assertTrue(code["keep"])
        self.assert_restored_between_runs_and_tick(self.trace())

    def test_no_window_with_the_dashboard_pane_of_this_checkout_carries_on(self):
        self.write("core-layout.json", json.dumps([{"id": "s9", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t9", "name": "OCTOPILOT", "terminals": [], "mods": [
                {"mod": "octopilot-dashboard", "pane": "p9", "name": None,
                 "props": {"dir": os.path.realpath(self.checkout), "state_dir": self.state}}]}]}]))
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertNotIn("No Octopilot space", out)
        self.assert_no_window_calls(res)
        self.assertEqual(self.run_of("octopilot-headless")["labels"]["octopilot.space"], "s9")
        self.assertEqual(self.run_of("octopilot-code")["labels"]["herdr.space"], "s9")

    def test_the_dashboard_pane_of_another_checkout_is_not_this_space(self):
        self.write("core-layout.json", json.dumps([{"id": "s9", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t9", "name": "OCTOPILOT", "terminals": [], "mods": [
                {"mod": "octopilot-dashboard", "pane": "p9", "name": None,
                 "props": {"dir": "/elsewhere/octopilot", "state_dir": self.state}}]}]}]))
        res = self.launch()
        self.assert_no_window_calls(res)
        self.assertRegex(self.run_of("octopilot-headless")["labels"]["herdr.space"], r"^sp[0-9a-f]{32}$")

    def test_a_failed_layout_read_stops_before_any_change(self):
        # The headless is this checkout's and runs: a closed-space stop would end it.
        self.write("core_down", "")
        self.write("ls-octopilot.agent=octopilot-headless.json",
                   json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"},
            fg="uv")))
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 1, out)
        self.assertIn("herdr-core on", out)
        self.assertIn("does not answer (scan.sh core-layout)", out)
        trace = self.trace()
        for prefix in ("hc run", "hc kill", "hc rm", "hc label", "herdr-app do", "herdr-app ls"):
            self.assertFalse([t for t in trace if t.startswith(prefix)], trace)

    def test_a_failed_read_after_the_gate_makes_no_space_or_tab(self):
        # The gate reads the layout; the read that decides a new space fails: no space.new, no tab.new.
        self.write("window", "")
        self.write("core_down_after", "1")
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 1, out)
        self.assertIn("does not answer (scan.sh core-layout)", out)
        self.assertNotIn("nothing is changed", out)
        trace = self.trace()
        for prefix in ("herdr-app do space.new", "herdr-app do tab.new", "hc run", "hc kill", "hc rm",
                       "hc label"):
            self.assertFalse([t for t in trace if t.startswith(prefix)], trace)
        for name in ("tick.lock", "exec.lock"):
            held = lock_free(os.path.join(self.state, name))
            self.assertEqual(held.returncode, 0, name)

    def test_a_failed_read_in_a_subshell_ends_the_run_before_any_tab_is_made(self):
        # The space and its host are shown; the layout reads fail at each point of the run in turn
        # (some inside $(...) subshells). Wherever it fails, no tab is made and the run exits 1.
        self.shown_host()
        failed = 0
        for n in range(1, 7):
            self.write("core_down_after", str(n))
            self.write("core-calls", "0")
            if os.path.exists(os.path.join(self.shim, "trace")):
                os.remove(os.path.join(self.shim, "trace"))
            res = self.launch()
            out = res.stdout + res.stderr
            if "does not answer (scan.sh core-layout)" not in out:
                continue
            failed += 1
            self.assertEqual(res.returncode, 1, (n, out))
            trace = self.trace()
            self.assertFalse([t for t in trace if t.startswith(("herdr-app do tab.new",
                                                              "herdr-app do space.new"))], (n, trace))
        self.assertGreater(failed, 0)

    def test_a_closed_space_without_a_window_is_stopped_and_built_again(self):
        # The headless's space is gone: as with a window, the engine is stopped and built again,
        # in a new labels-only space (a window is not needed for it).
        self.write("core-layout.json", json.dumps([{"id": "s2", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t2", "name": "OCTOPILOT", "terminals": [], "mods": [
                {"mod": "octopilot-dashboard", "pane": "p2", "name": None,
                 "props": {"dir": os.path.realpath(self.checkout), "state_dir": self.state}}]}]}]))
        self.write("ls-octopilot.agent=octopilot-headless.json",
                   json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"herdr.space": "gone", "octopilot.agent": "octopilot-headless"},
            fg="uv")))
        res = self.launch()
        out = res.stdout + res.stderr
        self.assert_no_window_calls(res)
        self.assertIn("is closed; stopping octopilot and building it again", out)
        trace = self.trace()
        self.assertIn("hc kill th", trace)
        self.assertRegex(self.run_of("octopilot-headless")["labels"]["herdr.space"], r"^sp[0-9a-f]{32}$")

    def test_held_lock_makes_a_tick_say_so(self):
        # Runs while the launcher holds tick.lock: the status check is its first herdr call.
        self.write("on_status", (
            f'OCTOPILOT_STATE_DIR={self.state} HOME_REPOS=none/none ISSUE_ORGS=none-org '
            f'CLONE_ROOTS={self.root}/no-clones STATE_FILE= '
            f'{REPO}/scan.sh tick > {self.shim}/tick.out 2>&1\n'))
        res = self.launch()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        with open(os.path.join(self.shim, "tick.out")) as fh:
            self.assertEqual(fh.read().strip(), "tick already running")
        # Released with the launcher: a second holder of the same file gets it at once.
        held = lock_free(os.path.join(self.state, "tick.lock"))
        self.assertEqual(held.returncode, 0)
        held = lock_free(os.path.join(self.state, "exec.lock"))
        self.assertEqual(held.returncode, 0)

    def test_recorded_sessions_are_resumed_in_their_folders(self):
        self.shown_host()
        home = os.path.join(self.root, "home")
        prompter, code = str(uuid.uuid4()), str(uuid.uuid4())
        prompter_dir, code_dir = os.path.join(self.root, "prompter-dir"), os.path.join(self.root, "code-dir")
        os.makedirs(prompter_dir)
        os.makedirs(code_dir)
        self.record_sessions({"octopilot-prompter": (prompter, prompter_dir),
                              "octopilot-code": (code, code_dir)}, home)
        self.launch(home=home)
        argv = self.run_of("octopilot-prompter")["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], prompter)
        self.assertEqual(argv[argv.index("-C") + 1], prompter_dir)
        self.assertNotIn("/octopilot:prompter", argv)
        self.assertNotIn("--session-id", argv)
        run = self.run_of("octopilot-code")
        argv = run["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], code)
        self.assertEqual(argv[argv.index("-C") + 1], code_dir)
        self.assertNotIn("--session-id", argv)
        self.assertTrue(run["keep"])
        self.assertEqual(self.run_of("octopilot-prompter")["labels"]["octopilot.session"], prompter)
        self.assertEqual(run["labels"]["octopilot.session"], code)

    def test_no_transcript_means_a_fresh_start(self):
        self.shown_host()
        home = os.path.join(self.root, "home")
        self.record_sessions({"octopilot-prompter": (str(uuid.uuid4()), self.root),
                              "octopilot-code": (str(uuid.uuid4()), self.root)},
                             home, transcripts=False)
        self.launch(home=home)
        argv = self.run_of("octopilot-prompter")["argv"]
        self.assertIn("/octopilot:prompter", argv)
        self.assertIn("--session-id", argv)
        self.assertNotIn("--resume", argv)
        argv = self.run_of("octopilot-code")["argv"]
        self.assertIn("--session-id", argv)
        self.assertNotIn("--resume", argv)

    def test_terminals_layout_resumes_the_recorded_code_session(self):
        self.running_app()
        home = os.path.join(self.root, "home")
        code, code_dir = str(uuid.uuid4()), os.path.join(self.root, "code-dir")
        os.makedirs(code_dir)
        self.record_sessions({"octopilot-code": (code, code_dir)}, home)
        self.launch("--terminals", home=home)
        argv = self.argv_of("tab.new")
        self.assertEqual(argv[argv.index("--resume") + 1], code)
        self.assertEqual(argv[argv.index("-C") + 1], code_dir)
        self.assertNotIn("--session-id", argv)
        self.assertTrue(any(t.startswith("hc label tc ") and f"octopilot.session={code}" in t
                            for t in self.trace()), self.trace())

    def test_terminals_layout_starts_the_code_agent_fresh_without_a_transcript(self):
        self.running_app()
        home = os.path.join(self.root, "home")
        self.record_sessions({"octopilot-code": (str(uuid.uuid4()), self.root)}, home,
                             transcripts=False)
        self.launch("--terminals", home=home)
        argv = self.argv_of("tab.new")
        self.assertNotIn("--resume", argv)
        self.assertNotIn("--session-id", argv)
        self.assertNotIn("-C", argv)

    def test_a_recorded_folder_that_is_gone_starts_fresh(self):
        self.shown_host()
        home = os.path.join(self.root, "home")
        gone = os.path.join(self.root, "removed-folder")
        self.record_sessions({"octopilot-prompter": (str(uuid.uuid4()), gone),
                              "octopilot-code": (str(uuid.uuid4()), gone)}, home)
        res = self.launch(home=home)
        self.assertNotIn("Traceback", res.stdout + res.stderr)
        self.assertIn(f"folder {gone} is gone", res.stdout + res.stderr)
        argv = self.run_of("octopilot-prompter")["argv"]
        self.assertIn("/octopilot:prompter", argv)
        self.assertNotIn("--resume", argv)
        argv = self.run_of("octopilot-code")["argv"]
        self.assertIn("--session-id", argv)
        self.assertNotIn("--resume", argv)

    def test_bare_shell_code_terminal_is_reaped_but_not_a_running_claude(self):
        self.write("window", "")
        real = os.path.realpath(self.checkout)
        old = now_ms() - 60000
        self.write("ls-octopilot.agent=octopilot-code.json", json.dumps({"terminals": [
            {"address": "t-shell"}, {"address": "t-young"}, {"address": "t-claude"}]}))
        code = {"octopilot.agent": "octopilot-code"}
        self.write("get-t-shell.json", json.dumps(terminal_json(real, code, "zsh", old)))
        self.write("get-t-young.json", json.dumps(terminal_json(real, code, "zsh", now_ms())))
        self.write("get-t-claude.json", json.dumps(terminal_json(real, code, "claude", old)))
        self.launch()
        trace = self.trace()
        # Under the launcher's locks a shell of any age is bare: the young one goes too.
        for t in ("t-shell", "t-young"):
            self.assertIn(f"hc kill {t}", trace)
            self.assertIn(f"hc rm {t}", trace)
        self.assertFalse([line for line in trace if line.startswith(("hc kill t-claude", "hc rm t-claude"))],
                         trace)

    def test_prompter_claude_named_by_its_version_is_kept(self):
        # macOS herdr-core names claude by its version: the argv says it is claude.
        self.write("window", "")
        real = os.path.realpath(self.checkout)
        label = {"octopilot.agent": "octopilot-prompter"}
        self.write("ls-octopilot.agent=octopilot-prompter.json", json.dumps({"terminals": [
            {"address": "t-prompt"}]}))
        doc = terminal_json(real, label, "zsh", 0)
        doc["foreground"] = {"name": "2.1.354", "argv": ["claude"]}
        self.write("get-t-prompt.json", json.dumps(doc))
        self.launch()
        trace = self.trace()
        self.assertFalse([line for line in trace if line.startswith(("hc kill t-prompt", "hc rm t-prompt"))],
                         trace)
        self.assertFalse([line for line in trace if line.startswith("hc run") and
                          "octopilot.agent=octopilot-prompter" in line], trace)

    def assert_restored_between_tabs_and_tick(self, trace):
        """restore-sessions runs after the tabs are set up, with the locks still held; the
        tick is requested after it, with the locks released."""
        restores = [t for t in trace if t.startswith("scan restore-sessions")]
        requests = [t for t in trace if t.startswith("scan request tick")]
        self.assertEqual(restores, ["scan restore-sessions locks=held"], trace)
        self.assertEqual(requests, ["scan request tick locks=free"], trace)
        restore = trace.index(restores[0])
        tabs = [i for i, t in enumerate(trace) if t.startswith("herdr-app do ")]
        self.assertLess(max(i for i in tabs if i < restore), restore, trace)
        self.assertLess(restore, trace.index(requests[0]), trace)
        self.assertNotIn("scan restore-sessions 8", trace)

    def assert_restored_between_runs_and_tick(self, trace):
        """Without a window, restore-sessions runs after the last hc run (the terminals are
        started), with the locks still held; the tick is requested after it, with them released."""
        restores = [t for t in trace if t.startswith("scan restore-sessions")]
        requests = [t for t in trace if t.startswith("scan request tick")]
        self.assertEqual(restores, ["scan restore-sessions locks=held"], trace)
        self.assertEqual(requests, ["scan request tick locks=free"], trace)
        restore = trace.index(restores[0])
        self.assertLess(max(i for i, t in enumerate(trace) if t.startswith("hc run")), restore, trace)
        self.assertLess(restore, trace.index(requests[0]), trace)

    def test_restore_runs_after_the_tabs_and_before_the_tick_on_the_existing_space(self):
        checkout = self.checkout
        self.shown_host()
        res = self.launch(checkout=checkout)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assert_restored_between_tabs_and_tick(self.trace())
        for name in ("tick.lock", "exec.lock"):
            held = lock_free(os.path.join(self.state, name))
            self.assertEqual(held.returncode, 0, name)

    def test_restore_runs_on_a_new_space(self):
        checkout = self.checkout
        self.running_app()
        res = self.launch(checkout=checkout)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assert_restored_between_tabs_and_tick(self.trace())

    def test_restore_runs_on_terminals(self):
        checkout = self.checkout
        self.running_app()
        res = self.launch("--terminals", checkout=checkout)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assert_restored_between_tabs_and_tick(self.trace())

    def test_a_refused_restore_is_warned_about_and_the_run_succeeds(self):
        checkout = self.checkout
        self.shown_host()
        self.write("restore_rc", "1")
        res = self.launch(checkout=checkout)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("restore-sessions refused", res.stdout + res.stderr)
        self.assertIn("scan request tick locks=free", self.trace())

    def test_a_failed_launch_does_not_restore_and_releases_the_locks(self):
        checkout = self.checkout
        self.write("core_down", "")
        res = self.launch(checkout=checkout)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertFalse([t for t in self.trace() if t.startswith("scan ")], self.trace())
        for name in ("tick.lock", "exec.lock"):
            held = lock_free(os.path.join(self.state, name))
            self.assertEqual(held.returncode, 0, name)


    def test_a_failed_run_frees_the_locks_while_it_waits_for_enter(self):
        checkout = self.checkout
        # The run fails at its first layout read (no herdr-core answer); the Enter wait needs a terminal on stdin.
        self.write("core_down", "")
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        proc = subprocess.Popen(["bash", os.path.join(checkout, "herdr", "open-gui.sh"), "--close-launcher"],
                                env=self.launcher_env(), cwd=self.root,
                                stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        self.addCleanup(proc.kill)
        output = b""
        deadline = time.time() + 60
        while b"Press Enter" not in output and time.time() < deadline and proc.poll() is None:
            if select.select([master], [], [], 1)[0]:
                try:
                    output += os.read(master, 4096)
                except OSError:
                    break
        self.assertIn(b"Press Enter", output)
        self.assertIsNone(proc.poll(), "the run must wait for Enter")
        for name in ("tick.lock", "exec.lock"):
            held = lock_free(os.path.join(self.state, name))
            self.assertEqual(held.returncode, 0, name)
        os.write(master, b"\n")
        self.assertEqual(proc.wait(timeout=60), 1)

    def test_young_bare_shells_are_reaped_on_a_space_with_no_window(self):
        checkout = self.checkout
        self.write("space", "")
        self.app_listing()
        real = os.path.realpath(checkout)
        # Shells started just now, as a restore leaves them: the launcher's locks mean
        # nothing is still starting, so they are reaped all the same.
        young = {"octopilot-headless": "ys1", "octopilot-prompter": "ys2", "octopilot-code": "ys3"}
        for agent, term in young.items():
            self.write(f"ls-octopilot.agent={agent}.json", json.dumps({"terminals": [{"address": term}]}))
            self.write(f"get-{term}.json", json.dumps(terminal_json(
                real, {"herdr.space": "s1", "octopilot.agent": agent}, "zsh", now_ms())))
        res = self.launch(checkout=checkout)
        trace = self.trace()
        self.assert_no_window_calls(res)
        for term in young.values():
            self.assertIn(f"hc kill {term}", trace)
            self.assertIn(f"hc rm {term}", trace)
        first_run = next(i for i, t in enumerate(trace) if t.startswith("hc run"))
        self.assertLess(trace.index("hc rm ys1"), first_run, trace)
        self.assertLess(trace.index("hc rm ys3"), first_run, trace)
        with open(os.path.join(self.shim, "restore_env")) as fh:
            self.assertEqual(fh.read().strip(), "1")


    def test_bare_shells_after_a_reboot_keep_their_space(self):
        self.running_app()
        # The headless of the restored space is a bare shell: it still names the space.
        self.write("ls-octopilot.agent=octopilot-headless.json",
                   json.dumps({"terminals": [{"address": "ys1"}]}))
        self.write("get-ys1.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"},
            "zsh", 0)))
        res = self.launch()
        trace = self.trace()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("hc kill ys1", trace)
        self.assertFalse([t for t in trace if t.startswith("herdr-app do space.new")], trace)
        self.assertEqual(self.run_of("octopilot-headless")["labels"]["octopilot.space"], "s1")
        self.assertNotIn("herdr.space", self.run_of("octopilot-headless")["labels"])


    def test_a_bare_code_shell_in_the_code_tab_gets_the_claude_and_ends(self):
        real = os.path.realpath(self.checkout)
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t1", "name": "OCTOPILOT", "terminals": [{"terminal": "th", "pane": "p1", "name": None}],
             "mods": []},
            {"id": "t5", "name": "Octopilot (code changes)",
             "terminals": [{"terminal": "tshell", "pane": "p5", "name": None}], "mods": []},
        ]}]))
        self.write("ls-octopilot.agent=octopilot-headless.json",
                   json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            real, {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"}, fg="uv")))
        # The shell a --keep claude leaves keeps the code agent's labels: reap_dead leaves it in its tab.
        self.write("ls-octopilot.agent=octopilot-code.json", json.dumps({"terminals": [{"address": "tshell"}]}))
        self.write("get-tshell.json", json.dumps(terminal_json(
            real, {"octopilot.agent": "octopilot-code"}, fg="zsh")))
        res = self.launch()
        self.assert_no_window_calls(res)
        code = self.run_of("octopilot-code")
        self.assertEqual(code["labels"]["herdr.space"], "s1")
        self.assertEqual(code["labels"]["herdr.tab"], "t5")
        self.assertTrue(code["keep"])
        # The claude starts in the tab first; the bare shell ends after it.
        trace = self.trace()
        started = trace.index(next(t for t in trace if t.startswith("hc run") and "herdr.tab=t5" in t))
        self.assertLess(started, trace.index("hc kill tshell"), trace)
        self.assertLess(trace.index("hc kill tshell"), trace.index("hc rm tshell"), trace)

    def test_with_a_window_the_engine_is_started_by_hc_and_the_tabs_are_set_up(self):
        self.shown_host()
        res = self.launch()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        trace = self.trace()
        self.assertFalse([t for t in trace if t.startswith("herdr-app do pane.split")], trace)
        self.assertNotIn("herdr.space", self.run_of("octopilot-prompter")["labels"])
        tab = self.run_of("octopilot-code")["labels"]["herdr.tab"]
        self.assertIn(f"herdr-app do tab.rename --id {tab} --name Octopilot (code changes)", trace)
        self.assertIn("herdr-app do space.select --id s1", trace)

    def test_terminals_needs_a_window_and_starts_nothing(self):
        self.app_listing()
        res = self.launch("--terminals")
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 1, out)
        self.assertIn("--terminals needs a herdr-app window", out)
        trace = self.trace()
        for prefix in ("hc run", "hc kill", "hc rm", "hc label", "herdr-app do"):
            self.assertFalse([t for t in trace if t.startswith(prefix)], trace)

    def test_show_engine_without_a_window_is_skipped_and_the_run_completes(self):
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t1", "name": "OCTOPILOT", "terminals": [{"terminal": "th", "pane": "p1", "name": None}],
             "mods": []}]}]))
        self.write("ls-octopilot.agent=octopilot-headless.json",
                   json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"},
            fg="uv")))
        # The prompter is parked (no pane), so there is an engine terminal to show.
        self.write("ls-octopilot.agent=octopilot-prompter.json", json.dumps({"terminals": [{"address": "tp"}]}))
        self.write("get-tp.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"octopilot.space": "s1", "octopilot.agent": "octopilot-prompter"},
            fg="claude")))
        res = self.launch("--show-engine")
        self.assert_no_window_calls(res)
        self.assertIn("skipped showing the engine terminals (--show-engine)", res.stdout + res.stderr)
        self.assert_restored_between_runs_and_tick(self.trace())


    def code_tab_layout(self, shell_labels, claude=False):
        """Space s1: OCTOPILOT (the headless th) and the code tab t5, holding the bare shell tshell.
        With claude, a code claude (tclaude) runs in tab t3 instead."""
        real = os.path.realpath(self.checkout)
        tabs = [
            {"id": "t1", "name": "OCTOPILOT", "terminals": [{"terminal": "th", "pane": "p1", "name": None}],
             "mods": []},
            {"id": "t5", "name": "Octopilot (code changes)",
             "terminals": [{"terminal": "tshell", "pane": "p5", "name": None}], "mods": []},
        ]
        if claude:
            tabs.append({"id": "t3", "name": "scratch",
                         "terminals": [{"terminal": "tclaude", "pane": "p3", "name": None}], "mods": []})
            self.write("ls-octopilot.agent=octopilot-code.json", json.dumps({"terminals": [
                {"address": "tclaude"}, {"address": "tshell"}]}))
            self.write("get-tclaude.json", json.dumps(terminal_json(
                real, {"octopilot.agent": "octopilot-code"}, fg="claude")))
        else:
            self.write("ls-octopilot.agent=octopilot-code.json", json.dumps({"terminals": [{"address": "tshell"}]}))
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": tabs}]))
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            real, {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"}, fg="uv")))
        self.write("get-tshell.json", json.dumps(terminal_json(real, shell_labels, fg="zsh")))

    def test_an_unlabelled_bare_shell_in_the_code_tab_is_refused_and_not_ended(self):
        self.code_tab_layout({})
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 1, out)
        self.assertIn("holds tshell, which is not the octopilot-code agent", out)
        trace = self.trace()
        self.assertFalse([t for t in trace if t.startswith(("hc kill", "hc rm"))], trace)
        self.assertFalse([t for t in trace if t.startswith("hc run") and "herdr.tab=" in t], trace)

    def test_the_launchers_own_terminal_is_never_ended(self):
        self.code_tab_layout({"octopilot.agent": "octopilot-code"})
        res = self.launch(extra_env={"HC_TERMINAL_ID": "tshell"})
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 1, out)
        self.assertIn("holds tshell", out)
        trace = self.trace()
        self.assertFalse([t for t in trace if t.startswith(("hc kill tshell", "hc rm tshell"))], trace)

    def test_a_labelled_code_shell_beside_a_running_code_claude_is_ended_silently(self):
        self.code_tab_layout({"octopilot.agent": "octopilot-code"}, claude=True)
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertNotIn("holds tshell", out)
        trace = self.trace()
        self.assertIn("hc kill tshell", trace)
        self.assertFalse([t for t in trace if t.startswith("hc run") and "herdr.tab=" in t], trace)

    def test_show_engine_shows_the_engine_after_its_terminals_start(self):
        # A parked headless (octopilot.space, no herdr.space, no pane) in a space that is open.
        self.write("window", "")
        self.write("space", "")
        real = os.path.realpath(self.checkout)
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t1", "name": "OCTOPILOT", "terminals": [], "mods": []}]}]))
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            real, {"octopilot.space": "s1", "octopilot.agent": "octopilot-headless"}, fg="uv")))
        res = self.launch("--show-engine")
        trace = self.trace()
        self.assertFalse([t for t in trace if t.startswith("herdr-app do pane.split")], trace)
        started = trace.index(next(t for t in trace if t.startswith("hc run") and "octopilot-prompter" in t
                                   or t.startswith("hc run") and "/octopilot:prompter" in t))
        self.assertLess(started, trace.index("herdr-app do terminal.keep --terminal th"), trace)
        self.assertIn("herdr-app do terminal.keep --terminal th", trace)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


    def test_a_code_tab_listing_a_gone_terminal_does_not_refuse_the_run(self):
        self.shown_host()
        # The code tab still lists a terminal that hc no longer knows: it is not in the way.
        def tab(tid, name, terminal, pane):
            return {"id": tid, "name": name, "folder": None, "terminals": [
                {"terminal": terminal, "pane": pane, "name": None}], "mods": []}
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t1", "name": "OCTOPILOT", "terminals": [{"terminal": "th", "pane": "p1", "name": None}],
             "mods": []},
            {"id": "t6", "name": "Octopilot (code changes)", "terminals": [
                {"terminal": "tg", "pane": "p6", "name": None}], "mods": []}]}]))
        self.write("get-tg.gone", "")
        res = self.launch()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn("which is not the", res.stdout + res.stderr)
        self.assertIn("hc get tg --json", self.trace())

    def group_launch(self, folder, *args, extra_env=None):
        """A launch of the folder's group with no OCTOPILOT_STATE_DIR: the checkout is named the live one,
        so the non-live guard lets the run through, and the group's state is octopilot-groups/<name>."""
        env = {"OCTOPILOT_TEST_LIVE": os.path.realpath(self.checkout), **(extra_env or {})}
        return self.launch(folder, *args, extra_env=env, unset=("OCTOPILOT_STATE_DIR",))

    def group_record(self, name):
        with open(os.path.join(self.xdg, "octopilot-groups", name, "group")) as fh:
            return fh.read().strip()

    def test_a_folder_argument_creates_its_group_state_and_names_the_space(self):
        self.running_app()
        folder = os.path.join(self.root, "src", "projects")
        os.makedirs(folder)
        res = self.group_launch(folder)
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertEqual(self.group_record("projects"), f"folder={os.path.realpath(folder)}")
        group_dir = os.path.join(self.xdg, "octopilot-groups", "projects")
        self.assertTrue(os.path.exists(os.path.join(group_dir, "last-open")))
        self.assertEqual(self.run_of("octopilot-prompter")["labels"]["octopilot.state"], group_dir)
        self.assertTrue(any(t.startswith("herdr-app do space.new --name Octopilot projects ")
                            for t in self.trace()), self.trace())
        self.assertIn(f"OCTOPILOT_STATE_DIR={group_dir}", self.argv_of("space.new"))

    def test_a_group_folder_of_another_folder_with_the_same_name_is_refused(self):
        folder = os.path.join(self.root, "src", "projects")
        os.makedirs(folder)
        group_dir = os.path.join(self.xdg, "octopilot-groups", "projects")
        os.makedirs(group_dir)
        with open(os.path.join(group_dir, "group"), "w") as fh:
            fh.write("folder=/elsewhere/projects\n")
        res = self.group_launch(folder)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("the group projects is /elsewhere/projects", res.stdout + res.stderr)
        self.assertEqual(self.trace(), [])

    def named_folder(self, name, folder_name="projects"):
        """A group folder whose .octopilot.sh names it OCTOPILOT_NAME=<name>."""
        folder = os.path.join(self.root, "src", folder_name)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, ".octopilot.sh"), "w") as fh:
            fh.write(f"OCTOPILOT_NAME={name}\n")
        return folder

    def test_octopilot_name_names_the_space_and_the_state_dir(self):
        self.running_app()
        folder = self.named_folder("personal")
        res = self.group_launch(folder)
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertEqual(self.group_record("personal"), f"folder={os.path.realpath(folder)}")
        self.assertFalse(os.path.exists(os.path.join(self.xdg, "octopilot-groups", "projects")))
        group_dir = os.path.join(self.xdg, "octopilot-groups", "personal")
        self.assertEqual(self.run_of("octopilot-prompter")["labels"]["octopilot.state"], group_dir)
        self.assertTrue(any(t.startswith("herdr-app do space.new --name Octopilot personal ")
                            for t in self.trace()), self.trace())

    def test_octopilot_name_is_the_picker_label(self):
        folder = self.named_folder("personal")
        os.makedirs(os.path.join(self.xdg, "octopilot-groups", "personal"))
        with open(os.path.join(self.xdg, "octopilot-groups", "personal", "group"), "w") as fh:
            fh.write(f"folder={os.path.realpath(folder)}\n")
        res = self.launch(unset=("OCTOPILOT_STATE_DIR",), extra_env={
            "OCTOPILOT_TEST_LIVE": os.path.realpath(self.checkout)})
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn(f"personal  ({os.path.realpath(folder)})", res.stdout + res.stderr)

    def test_octopilot_name_that_is_not_a_name_is_refused(self):
        folder = self.named_folder("a/b")
        res = self.group_launch(folder)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("is not a name", res.stdout + res.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.xdg, "octopilot-groups")))
        self.assertEqual(self.trace(), [])

    def test_octopilot_name_collision_is_refused_with_a_hint(self):
        folder = self.named_folder("personal")
        group_dir = os.path.join(self.xdg, "octopilot-groups", "personal")
        os.makedirs(group_dir)
        with open(os.path.join(group_dir, "group"), "w") as fh:
            fh.write("folder=/elsewhere/personal\n")
        res = self.group_launch(folder)
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 1, out)
        self.assertIn("the group personal is /elsewhere/personal", out)
        self.assertIn(f"not {os.path.realpath(folder)}", out)
        self.assertIn("set OCTOPILOT_NAME in", out)
        self.assertEqual(self.trace(), [])

    def test_renamed_octopilot_name_is_refused_with_the_rename_hint(self):
        folder = self.named_folder("personal")
        old_dir = os.path.join(self.xdg, "octopilot-groups", "projects")
        os.makedirs(old_dir)
        with open(os.path.join(old_dir, "group"), "w") as fh:
            fh.write(f"folder={os.path.realpath(folder)}\n")
        res = self.group_launch(folder)
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 1, out)
        self.assertIn("is the group projects (octopilot-groups/projects)", out)
        self.assertIn("move octopilot-groups/projects to octopilot-groups/personal", out)
        self.assertIn("remove the octopilot-projects entry from programs.json", out)
        self.assertFalse(os.path.exists(os.path.join(self.xdg, "octopilot-groups", "personal")))
        self.assertEqual(self.trace(), [])

    def test_a_state_dir_of_another_folder_is_refused(self):
        folder = os.path.join(self.root, "src", "projects")
        os.makedirs(folder)
        with open(os.path.join(self.state, "group"), "w") as fh:
            fh.write("folder=/elsewhere/other\n")
        res = self.launch(folder)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("is the state of /elsewhere/other, not", res.stdout + res.stderr)
        self.assertEqual(self.trace(), [])

    def test_a_folder_with_a_state_dir_without_a_record_is_recorded_there(self):
        folder = os.path.join(self.root, "src", "projects")
        os.makedirs(folder)
        res = self.launch(folder)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn("No Octopilot space", res.stdout + res.stderr)
        with open(os.path.join(self.state, "group")) as fh:
            self.assertEqual(fh.read().strip(), f"folder={os.path.realpath(folder)}")

    def test_no_folder_and_no_terminal_prints_the_usage_and_the_groups(self):
        folder = os.path.join(self.root, "src", "projects")
        os.makedirs(folder)
        group_dir = os.path.join(self.xdg, "octopilot-groups", "projects")
        os.makedirs(group_dir)
        with open(os.path.join(group_dir, "group"), "w") as fh:
            fh.write(f"folder={os.path.realpath(folder)}\n")
        res = self.launch(unset=("OCTOPILOT_STATE_DIR",), extra_env={
            "OCTOPILOT_TEST_LIVE": os.path.realpath(self.checkout)})
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 2, out)
        self.assertIn("usage: open-gui.sh [<group folder>]", out)
        self.assertIn(f"projects  ({os.path.realpath(folder)})", out)
        self.assertEqual(self.trace(), [])

    def test_the_non_live_guard_still_refuses_without_a_state_dir(self):
        folder = os.path.join(self.root, "src", "projects")
        os.makedirs(folder)
        res = self.launch(folder, unset=("OCTOPILOT_STATE_DIR", "OCTOPILOT_TEST_LIVE"))
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("Set OCTOPILOT_STATE_DIR to a scratch state dir", res.stdout + res.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.xdg, "octopilot-groups")))

    def refused_live(self, state_dir):
        """A launch from a checkout that is not the live one, with OCTOPILOT_STATE_DIR set to a live state."""
        res = self.launch(extra_env={"OCTOPILOT_STATE_DIR": state_dir}, unset=("OCTOPILOT_TEST_LIVE",))
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 1, out)
        self.assertIn("is a live state. Set OCTOPILOT_STATE_DIR to a scratch state dir outside", out)
        self.assertEqual(self.trace(), [])

    def test_a_non_live_checkout_refuses_the_legacy_state_dir(self):
        self.refused_live(self.state)

    def test_a_non_live_checkout_refuses_a_symlink_to_the_legacy_state_dir(self):
        link = os.path.join(self.root, "legacy-link")
        os.symlink(self.state, link)
        self.refused_live(link)

    def test_a_non_live_checkout_refuses_a_group_state_dir(self):
        group_dir = os.path.join(self.xdg, "octopilot-groups", "projects")
        os.makedirs(group_dir)
        self.refused_live(group_dir)

    def test_a_non_live_checkout_refuses_a_group_symlink_to_the_legacy_state_dir(self):
        groups = os.path.join(self.xdg, "octopilot-groups")
        os.makedirs(groups)
        os.symlink(self.state, os.path.join(groups, "vocdoni"))
        self.refused_live(os.path.join(groups, "vocdoni"))

    def test_a_non_live_checkout_allows_a_scratch_state_dir(self):
        scratch = os.path.join(self.root, "octopilot-gui-test")
        res = self.launch(extra_env={"OCTOPILOT_STATE_DIR": scratch}, unset=("OCTOPILOT_TEST_LIVE",))
        out = res.stdout + res.stderr
        self.assertNotIn("is a live state", out)
        self.assertNotIn("is not the live octopilot", out)
        self.assertIn("herdr-app status", self.trace())

    def test_the_live_checkout_keeps_the_legacy_state_dir(self):
        res = self.launch(extra_env={"OCTOPILOT_TEST_LIVE": os.path.realpath(self.checkout)})
        out = res.stdout + res.stderr
        self.assertNotIn("is a live state", out)
        self.assertIn("herdr-app status", self.trace())

    def test_two_groups_of_one_checkout_keep_their_own_terminals(self):
        # A headless of another state dir (group) of this checkout runs in space s1: it is not ours.
        self.running_app()
        other = os.path.join(self.xdg, "octopilot-groups", "other")
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "tother"}]}))
        self.write("get-tother.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout),
            {"herdr.space": "s1", "octopilot.agent": "octopilot-headless", "octopilot.state": other},
            fg="uv")))
        res = self.launch()
        trace = self.trace()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn("hc kill tother", trace)
        self.assertNotIn("hc rm tother", trace)
        self.assertIn("herdr-app do space.new --name Octopilot --folder", " ".join(trace))
        self.assertEqual(self.run_of("octopilot-prompter")["labels"]["octopilot.state"], self.state)

    def test_a_legacy_terminal_is_adopted_and_labelled_with_its_state(self):
        self.shown_host()
        res = self.launch()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn(f"hc label th octopilot.state={self.state}", self.trace())

    def test_code_tab_off_starts_no_code_agent(self):
        self.shown_host()
        res = self.launch(extra_env={"OCTOPILOT_CODE_TAB": "0"})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual([r for r in self.runs() if r["labels"].get("octopilot.agent") == "octopilot-code"], [])
        self.assertFalse([t for t in self.trace() if "Octopilot (code changes)" in t], self.trace())

    def test_code_tab_on_starts_the_code_agent_in_its_tab(self):
        self.shown_host()
        res = self.launch(extra_env={"OCTOPILOT_CODE_TAB": "1"})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.run_of("octopilot-code")["labels"]["herdr.space"], "s1")

    def test_a_stale_main_tab_of_another_state_is_closed_and_rebuilt(self):
        # The OCTOPILOT tab (t1) has no terminal, and its dashboard is of another state dir.
        self.write("window", "")
        self.write("space", "")
        real = os.path.realpath(self.checkout)
        def tab(tid, name, terminals, mods):
            return {"id": tid, "name": name, "folder": None, "terminals": terminals, "mods": mods}
        headless = [{"terminal": "th", "pane": "p3", "name": None}]
        dashboard = {"mod": "octopilot-dashboard", "pane": "p1", "name": None,
                     "props": {"dir": real, "state_dir": "/elsewhere/state"}}
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            tab("t1", "OCTOPILOT", [], [dashboard]), tab("t3", "engine", headless, [])]}]))
        self.write("core-after-close.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            tab("t7", "OCTOPILOT", [], [])]}]))
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            real, {"herdr.space": "s1", "octopilot.agent": "octopilot-headless", "octopilot.state": self.state},
            fg="uv")))
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertIn("herdr-app do tab.close --id t1", self.trace())
        self.assertIn("rebuilding the tab", out)

    def test_the_picker_lists_the_groups_most_recent_first_and_takes_a_choice(self):
        self.write("window", "")
        self.write("space", "")
        self.app_listing()
        for name, stamp in (("other", 0), ("projects", None)):
            folder = os.path.join(self.root, "src", name)
            os.makedirs(folder, exist_ok=True)
            group_dir = os.path.join(self.xdg, "octopilot-groups", name)
            os.makedirs(group_dir)
            with open(os.path.join(group_dir, "group"), "w") as fh:
                fh.write(f"folder={os.path.realpath(folder)}\n")
            if stamp is not None:
                os.utime(os.path.join(group_dir, "group"), (stamp, stamp))
        # Opened last: its last-open stamp is the newest of the two.
        with open(os.path.join(self.xdg, "octopilot-groups", "projects", "last-open"), "w"):
            pass
        env = self.launcher_env()
        env.pop("OCTOPILOT_STATE_DIR")
        env["OCTOPILOT_TEST_LIVE"] = os.path.realpath(self.checkout)
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        proc = subprocess.Popen(["bash", os.path.join(self.checkout, "herdr", "open-gui.sh")], env=env,
                                cwd=self.root, stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        self.addCleanup(proc.kill)
        output = b""
        deadline = time.time() + 60
        while b"Group [1]" not in output and time.time() < deadline and proc.poll() is None:
            if select.select([master], [], [], 1)[0]:
                chunk = os.read(master, 4096)
                if not chunk:
                    break
                output += chunk
        self.assertIn(b"Group [1]", output)
        os.write(master, b"1\n")
        self.assertEqual(proc.wait(timeout=60), 0, output)
        text = output.decode(errors="replace")
        self.assertLess(text.index("1) projects"), text.index("2) other"), text)
        self.assertIn("3) a folder", text)
        self.assertIn(f"  2) other  ({os.path.realpath(os.path.join(self.root, 'src', 'other'))})", text)
        self.assertTrue(os.path.exists(os.path.join(self.xdg, "octopilot-groups", "projects", "open-gui.log")))

    def run_picker(self, *inputs, home=None):
        """The launcher on a terminal with no folder and no state dir, answering each input line
        once the picker's prompt shows. Returns (exit status, output)."""
        env = self.launcher_env(home)
        env.pop("OCTOPILOT_STATE_DIR")
        env["OCTOPILOT_TEST_LIVE"] = os.path.realpath(self.checkout)
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        proc = subprocess.Popen(["bash", os.path.join(self.checkout, "herdr", "open-gui.sh")], env=env,
                                cwd=self.root, stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        self.addCleanup(proc.kill)
        output = b""
        deadline = time.time() + 60
        while b"Group [1]" not in output and time.time() < deadline and proc.poll() is None:
            if select.select([master], [], [], 1)[0]:
                chunk = os.read(master, 4096)
                if not chunk:
                    break
                output += chunk
        for line in inputs:
            os.write(master, line)
        # Read while it runs: macOS drops what is still in the pty once the last slave closes.
        deadline = time.time() + 60
        while time.time() < deadline:
            done = proc.poll() is not None
            if select.select([master], [], [], 0.2)[0]:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
            elif done:
                break
        status = proc.wait(timeout=60)
        return status, output.decode(errors="replace")

    def test_an_empty_typed_folder_is_refused(self):
        status, text = self.run_picker(b"1\n", b"\n")
        self.assertEqual(status, 2, text)
        self.assertIn("the group folder is empty", text)
        self.assertFalse(os.path.exists(os.path.join(self.xdg, "octopilot-groups")))

    def test_the_picker_refuses_end_of_input_at_the_group_prompt(self):
        status, text = self.run_picker(b"\x04")
        self.assertEqual(status, 2, text)
        self.assertIn("no group chosen", text)
        self.assertFalse(os.path.exists(os.path.join(self.xdg, "octopilot-groups")))

    def test_a_typed_folder_has_its_tilde_expanded(self):
        home = os.path.join(self.root, "home")
        folder = os.path.join(home, "src", "tilde")
        os.makedirs(folder)
        status, text = self.run_picker(b"1\n", b"~/src/tilde\n", home=home)
        self.assertEqual(status, 0, text)  # no window: the group is recorded, and its space built
        self.assertEqual(self.group_record("tilde"), f"folder={os.path.realpath(folder)}")

    def test_the_config_sees_the_group_state_dir(self):
        folder = os.path.join(self.root, "src", "projects")
        os.makedirs(folder)
        with open(os.path.join(self.checkout, "config.sh"), "w") as fh:
            fh.write(f'echo "$OCTOPILOT_STATE_DIR" >| "{self.shim}/config_state"\n. "{REPO}/config.sh"\n')
        self.group_launch(folder)
        with open(os.path.join(self.shim, "config_state")) as fh:
            self.assertEqual(fh.read().strip(), os.path.join(self.xdg, "octopilot-groups", "projects"))

    def test_an_unmigrated_legacy_state_is_not_orphaned_by_a_new_group(self):
        with open(os.path.join(self.state, "state.json"), "w") as fh:
            fh.write("{}")
        folder = os.path.join(self.root, "src", "projects")
        os.makedirs(folder)
        res = self.group_launch(folder)
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 2, out)
        self.assertIn(f"the existing Octopilot state in {self.state} isn't a group yet", out)
        self.assertIn(f"scan.sh adopt-legacy-state {os.path.realpath(folder)}", out)
        self.assertFalse(os.path.exists(os.path.join(self.xdg, "octopilot-groups")))
        self.assertEqual(self.trace(), [])

    def test_no_terminal_without_a_folder_shows_the_legacy_hint(self):
        with open(os.path.join(self.state, "state.json"), "w") as fh:
            fh.write("{}")
        res = self.launch(unset=("OCTOPILOT_STATE_DIR",),
                          extra_env={"OCTOPILOT_TEST_LIVE": os.path.realpath(self.checkout)})
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("isn't a group yet", res.stdout + res.stderr)

    def test_a_migrated_legacy_state_opens_as_its_group(self):
        # What adopt-legacy-state leaves: the legacy dir records its folder, and the group is a symlink to it.
        folder = os.path.join(self.root, "src", "projects")
        os.makedirs(folder)
        with open(os.path.join(self.state, "group"), "w") as fh:
            fh.write(f"folder={os.path.realpath(folder)}\n")
        os.makedirs(os.path.join(self.xdg, "octopilot-groups"))
        group_dir = os.path.join(self.xdg, "octopilot-groups", "projects")
        os.symlink(self.state, group_dir)
        self.shown_host()
        res = self.group_launch(folder)
        trace = self.trace()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse([t for t in trace if t.startswith("herdr-app do space.new")], trace)
        self.assertNotIn("hc kill th", trace)
        self.assertIn(f"hc label th octopilot.state={group_dir}", trace)
        self.assertEqual(self.run_of("octopilot-prompter")["labels"]["octopilot.state"], group_dir)

    def test_a_dashboard_of_this_state_keeps_a_tab_with_terminals(self):
        self.write("window", "")
        self.write("space", "")
        real = os.path.realpath(self.checkout)
        dashboard = {"mod": "octopilot-dashboard", "pane": "p1", "name": None,
                     "props": {"dir": real, "state_dir": "/elsewhere/state"}}
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t1", "name": "OCTOPILOT", "terminals": [{"terminal": "tx", "pane": "px", "name": None}],
             "mods": [dashboard]},
            {"id": "t3", "name": "engine", "terminals": [{"terminal": "th", "pane": "p3", "name": None}],
             "mods": []}]}]))
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            real, {"herdr.space": "s1", "octopilot.agent": "octopilot-headless", "octopilot.state": self.state},
            fg="uv")))
        res = self.launch()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse([t for t in self.trace() if t.startswith("herdr-app do tab.close")], self.trace())

    def test_the_state_of_each_group_is_forwarded_to_its_terminals(self):
        self.shown_host()
        res = self.launch()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        for agent in ("octopilot-prompter", "octopilot-code"):
            argv = self.run_of(agent)["argv"]
            self.assertIn(f"OCTOPILOT_STATE_DIR={self.state}", argv)

    def pane_name(self, role):
        """A mod pane's name, as the launcher's pane_name gives it for this checkout and state."""
        text = f"{os.path.realpath(self.checkout)}\n{os.path.realpath(self.state)}"
        return f"{role}-{hashlib.sha1(text.encode()).hexdigest()[:8]}"

    def mod_layout(self, mods, engine=True):
        """Space s1 of a running herdr-app: the OCTOPILOT tab holding these mods, and the engine tab
        holding th."""
        self.write("window", "")
        self.write("space", "")
        tabs = [{"id": "t1", "name": "OCTOPILOT", "terminals": [], "mods": mods}]
        if engine:
            tabs.append({"id": "t3", "name": "engine",
                         "terminals": [{"terminal": "th", "pane": "p1", "name": None}], "mods": []})
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None,
                                                    "tabs": tabs}]))

    def headless_in_the_engine_tab(self):
        """The headless th, a labelled terminal of this checkout running its uv, in space s1."""
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout),
            {"herdr.space": "s1", "octopilot.agent": "octopilot-headless", "octopilot.state": self.state},
            fg="uv")))

    def mods_of_the_tab(self):
        """The OCTOPILOT tab's mods a rerun finds: the dashboard of this state, and the chat pane."""
        return [
            {"mod": "octopilot-dashboard", "pane": "p9", "name": self.pane_name("octopilot-dashboard"),
             "props": {"dir": os.path.realpath(self.checkout), "state_dir": self.state}},
            {"mod": "octopilot-chat", "pane": "p-chat", "name": self.pane_name("octopilot-prompter"),
             "props": {}},
        ]

    def test_a_terminal_herdr_app_does_not_list_yet_is_shown_on_a_retry(self):
        self.shown_host()
        self.write("ls-octopilot.agent=octopilot-code.json", json.dumps({"terminals": [{"address": "t-code"}]}))
        self.write("get-t-code.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout),
            {"octopilot.agent": "octopilot-code", "octopilot.state": self.state}, fg="claude")))
        self.write("keep_refusals", "2")
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertNotIn("could not show", out)
        self.assertNotIn("did not show", out)
        keeps = [t for t in self.trace() if t.startswith("herdr-app do terminal.keep")]
        self.assertEqual(len(keeps), 3, keeps)
        with open(os.path.join(self.shim, "kept")) as fh:
            self.assertEqual(fh.read().split(), ["t-code"])

    def test_a_rerun_records_the_chat_pane_it_finds_by_name(self):
        self.mod_layout(self.mods_of_the_tab())
        self.headless_in_the_engine_tab()
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        trace = self.trace()
        self.assertIn("hc label th octopilot.chat=t1:p-chat", trace)
        self.assertTrue([t for t in trace if t.startswith(
            "herdr-app do pane.split --direction down --pane p-chat --mod octopilot-kitchen")], trace)
        self.assertIn("hc label th octopilot.kitchen=t1:p2", trace)
        self.assertNotIn("is not added", out)

    def test_a_rerun_keeps_a_kitchen_it_finds_by_name_without_a_record(self):
        kitchen = {"mod": "octopilot-kitchen", "pane": "p-kitchen", "name": self.pane_name("octopilot-kitchen"),
                   "props": {}}
        self.mod_layout(self.mods_of_the_tab() + [kitchen])
        self.headless_in_the_engine_tab()
        res = self.launch()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        trace = self.trace()
        self.assertIn("hc label th octopilot.kitchen=t1:p-kitchen", trace)
        self.assertFalse([t for t in trace if "--mod octopilot-kitchen" in t], trace)

    def test_the_chat_record_waits_for_the_headless_to_show(self):
        # The OCTOPILOT tab appears with tab.new, and the headless shows a moment later: its record
        # must wait for it, never go on an empty address.
        self.write("window", "")
        self.write("space", "")
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t3", "name": "engine", "terminals": [{"terminal": "th", "pane": "p1", "name": None}],
             "mods": []}]}]))
        self.write("core-after-tab-new.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t1", "name": "OCTOPILOT", "terminals": [], "mods": []},
            {"id": "t3", "name": "engine", "terminals": [{"terminal": "th", "pane": "p1", "name": None}],
             "mods": []}]}]))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout),
            {"herdr.space": "s1", "octopilot.agent": "octopilot-headless", "octopilot.state": self.state},
            fg="uv")))
        # The core lists the headless only after its first nine listings, so the record, which the
        # launcher makes after eight others, must wait for it. The count is the run's own (8 before it).
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("headless_hidden", "9")
        res = self.launch()
        out = res.stdout + res.stderr
        trace = self.trace()
        self.assertEqual(res.returncode, 0, out)
        self.assertIn("hc label th octopilot.chat=t1:p4", trace)
        self.assertFalse([t for t in trace if t.startswith("hc label  ")], trace)
        self.assertNotIn("could not record", out)

    def test_no_headless_to_record_on_is_warned_about_and_nothing_is_recorded(self):
        self.mod_layout(self.mods_of_the_tab())
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertIn("no OCTOPILOT tab or octopilot-headless agent", out)
        trace = self.trace()
        self.assertFalse([t for t in trace if "octopilot.chat=" in t or "octopilot.kitchen=" in t], trace)
        self.assertFalse([t for t in trace if "--mod octopilot-kitchen" in t], trace)

    def adopt_run(self, agent, fg="claude"):
        """Lists the hc run labelled octopilot.agent=<agent> as this checkout's live terminal, as hc ls
        and hc get show a terminal that is running."""
        run = self.run_of(agent)
        self.write(f"ls-octopilot.agent={agent}.json", json.dumps({"terminals": [{"address": run["address"]}]}))
        self.write(f"get-{run['address']}.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), run["labels"], fg=fg)))

    def test_a_windowless_rerun_reuses_the_space_and_restarts_a_dead_host_in_it(self):
        self.assertEqual(self.launch().returncode, 0)
        space = self.run_of("octopilot-headless")["labels"]["herdr.space"]
        # The code agent runs in its tab; the headless is not listed (it is dead).
        self.adopt_run("octopilot-code")
        res = self.launch()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        headlesses = [r for r in self.runs() if r["labels"].get("octopilot.agent") == "octopilot-headless"]
        self.assertEqual(len(headlesses), 2, headlesses)
        self.assertEqual(headlesses[1]["labels"]["herdr.space"], space)
        self.assertEqual(headlesses[1]["labels"]["octopilot.space"], space)
        self.assertNotEqual(headlesses[1]["labels"]["herdr.tab"], headlesses[0]["labels"]["herdr.tab"])
        self.assertEqual(len([r for r in self.runs() if r["labels"].get("octopilot.agent") == "octopilot-code"]), 1)
        self.assertFalse([t for t in self.trace() if t.startswith("herdr-app do")], self.trace())

    def test_a_windowless_run_leaves_the_window_steps_in_layout_pending(self):
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        space = self.run_of("octopilot-headless")["labels"]["herdr.space"]
        with open(os.path.join(self.state, "layout-pending")) as fh:
            pending = json.load(fh)
        self.assertEqual(pending, {"space": space, "steps": [
            "code_tab_name", "engine_tab", "kitchen", "main_tab", "name_space", "park_engine",
            "tab_order"]})
        self.assertEqual(out.count("are left for a run with a herdr-app window"), 1, out)

    def test_a_windowless_rerun_of_a_finished_layout_records_nothing(self):
        # The layout a window run leaves: the space named, the OCTOPILOT tab with its kitchen, the code
        # tab in place, and the engine parked (its terminals keep octopilot.space and have no pane).
        real = os.path.realpath(self.checkout)
        dash = {"dir": real, "state_dir": self.state}
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t1", "name": "OCTOPILOT", "terminals": [], "mods": [
                {"mod": "octopilot-chat", "pane": "pc", "name": self.pane_name("octopilot-prompter"), "props": dash},
                {"mod": "octopilot-dashboard", "pane": "pd", "name": self.pane_name("octopilot-dashboard"),
                 "props": dash},
                {"mod": "octopilot-kitchen", "pane": "pk", "name": self.pane_name("octopilot-kitchen"),
                 "props": dash}]},
            {"id": "t2", "name": "Octopilot (code changes)",
             "terminals": [{"terminal": "tc", "pane": "p4", "name": None}], "mods": []}]}]))
        labels = {"octopilot.space": "s1", "octopilot.dir": real, "octopilot.state": self.state}
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(real, {**labels, "octopilot.agent": "octopilot-headless"},
                                                           fg="uv")))
        self.write("ls-octopilot.agent=octopilot-prompter.json", json.dumps({"terminals": [{"address": "tp"}]}))
        self.write("get-tp.json", json.dumps(terminal_json(real, {**labels, "octopilot.agent": "octopilot-prompter"},
                                                           fg="claude")))
        self.write("ls-octopilot.agent=octopilot-code.json", json.dumps({"terminals": [{"address": "tc"}]}))
        self.write("get-tc.json", json.dumps(terminal_json(real, {
            "herdr.space": "s1", "herdr.tab": "t2", "octopilot.agent": "octopilot-code",
            "octopilot.dir": real, "octopilot.state": self.state}, fg="claude")))
        res = self.launch()
        out = res.stdout + res.stderr
        self.assert_no_window_calls(res)
        self.assertEqual(res.returncode, 0, out)
        self.assertFalse(os.path.exists(os.path.join(self.state, "layout-pending")))
        self.assertNotIn("are left for a run", out)
        self.assertNotIn("skipped", out)
        self.assertFalse([t for t in self.trace() if t.startswith("hc run")], self.trace())

    def test_every_run_writes_layout_json_for_the_finisher(self):
        res = self.launch()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        space = self.run_of("octopilot-headless")["labels"]["herdr.space"]
        real = os.path.realpath(self.checkout)
        with open(os.path.join(self.state, "layout.json")) as fh:
            layout = json.load(fh)
        self.assertEqual(layout, {
            "version": 1, "space": space, "label": "Octopilot",
            "tabs": {"main": "OCTOPILOT", "engine": "engine", "code": "Octopilot (code changes)"},
            "panes": {"dashboard": self.pane_name("octopilot-dashboard"),
                      "chat": self.pane_name("octopilot-prompter"),
                      "kitchen": self.pane_name("octopilot-kitchen"), "headless": "headless"},
            "mods": {
                "dashboard": {"dir": real, "state_dir": self.state, "pane_name": self.pane_name("octopilot-dashboard")},
                "chat": {"dir": real, "state_dir": self.state, "pane_name": self.pane_name("octopilot-prompter")},
                "kitchen": {"dir": real, "state_dir": self.state, "pane_name": self.pane_name("octopilot-kitchen")},
            },
            "kitchen_px": 300, "hide_engine": True, "settle_worker_tabs": True})

    def test_a_window_run_finishes_the_steps_a_windowless_run_left(self):
        real = os.path.realpath(self.checkout)
        self.write("window", "")
        self.write("space", "")
        self.write("core-layout.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t3", "name": "", "terminals": [{"terminal": "th", "pane": "p1", "name": None}], "mods": []}]}]))
        self.write("core-after-tab-new.json", json.dumps([{"id": "s1", "name": "Octopilot", "folder": None, "tabs": [
            {"id": "t1", "name": "OCTOPILOT", "terminals": [], "mods": []},
            {"id": "t3", "name": "", "terminals": [{"terminal": "th", "pane": "p1", "name": None}], "mods": []}]}]))
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            real, {"herdr.space": "s1", "octopilot.agent": "octopilot-headless", "octopilot.state": self.state},
            fg="uv")))
        with open(os.path.join(self.state, "layout-pending"), "w") as fh:
            json.dump({"space": "s1", "steps": ["main_tab", "park_engine"]}, fh)
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        trace = self.trace()
        self.assertIn("herdr-app do tab.rename --id t3 --name engine", trace)
        self.assertTrue([t for t in trace if t.startswith("herdr-app do tab.new --space s1 --name OCTOPILOT")], trace)
        self.assertIn("herdr-app do terminal.park --terminal th", trace)
        self.assertFalse(os.path.exists(os.path.join(self.state, "layout-pending")))
        self.assertNotIn("are left for a run", out)

    def test_close_launcher_without_a_window_ends_its_own_terminal(self):
        self.app_listing()
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"},
            fg="uv")))
        res = self.launch("--close-launcher", extra_env={"HC_TERMINAL_ID": "tlauncher"})
        self.assert_no_window_calls(res)
        kills = [t for t in self.trace() if t.startswith("hc kill")]
        self.assertEqual(kills, ["hc kill tlauncher"], self.trace())

    def test_close_launcher_without_a_window_never_ends_the_code_agents_terminal(self):
        self.app_listing()
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"},
            fg="uv")))
        self.write("ls-octopilot.agent=octopilot-code.json", json.dumps({"terminals": [{"address": "tcode"}]}))
        self.write("get-tcode.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"octopilot.agent": "octopilot-code"}, fg="claude")))
        res = self.launch("--close-launcher", extra_env={"HC_TERMINAL_ID": "tcode"})
        self.assert_no_window_calls(res)
        self.assertFalse([t for t in self.trace() if t.startswith("hc kill")], self.trace())

    def test_a_windowless_rerun_with_a_live_headless_in_a_pending_space_keeps_it(self):
        self.assertEqual(self.launch().returncode, 0)
        space = self.run_of("octopilot-headless")["labels"]["herdr.space"]
        self.adopt_run("octopilot-headless", fg="uv")
        self.adopt_run("octopilot-code")
        res = self.launch()
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        trace = self.trace()
        headlesses = [r for r in self.runs() if r["labels"].get("octopilot.agent") == "octopilot-headless"]
        self.assertEqual(len(headlesses), 1, headlesses)
        self.assertFalse([t for t in trace if t.startswith("hc kill t-headless")], trace)
        self.assertFalse([t for t in trace if t.startswith("herdr-app do")], trace)
        with open(os.path.join(self.state, "layout-pending")) as fh:
            pending = json.load(fh)
        self.assertEqual(pending["space"], space)
        self.assertIn("engine_tab", pending["steps"])

    def test_a_parked_code_agent_gets_a_tab_when_shown_without_a_window(self):
        self.app_listing()
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"},
            fg="uv")))
        self.write("ls-octopilot.agent=octopilot-code.json", json.dumps({"terminals": [{"address": "tparked"}]}))
        self.write("get-tparked.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"octopilot.agent": "octopilot-code", "octopilot.state": self.state},
            fg="claude")))
        res = self.launch()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        labels = [t for t in self.trace() if t.startswith("hc label tparked ")]
        self.assertTrue(any("herdr.space=s1" in t and "herdr.tab=tb" in t for t in labels), labels)

    def test_close_launcher_without_a_window_never_ends_a_labelled_bare_shell(self):
        # The launcher runs in a code agent's bare shell (its claude ended): that terminal is the agent's.
        self.app_listing()
        self.write("ls-octopilot.agent=octopilot-headless.json", json.dumps({"terminals": [{"address": "th"}]}))
        self.write("get-th.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"herdr.space": "s1", "octopilot.agent": "octopilot-headless"},
            fg="uv")))
        self.write("ls-octopilot.agent=octopilot-code.json", json.dumps({"terminals": [{"address": "tcode"}]}))
        self.write("get-tcode.json", json.dumps(terminal_json(
            os.path.realpath(self.checkout), {"octopilot.agent": "octopilot-code"}, fg="zsh")))
        res = self.launch("--close-launcher", extra_env={"HC_TERMINAL_ID": "tcode"})
        self.assert_no_window_calls(res)
        self.assertFalse([t for t in self.trace() if t.startswith("hc kill")], self.trace())


if __name__ == "__main__":
    unittest.main()
