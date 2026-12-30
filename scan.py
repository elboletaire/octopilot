#!/usr/bin/env python3
"""Octopilot reconciler.

Reads GitHub + herdr, diffs against a small state file, prints a compact table of
actionable rows. Deterministic; no model involved. engine.py acts on the rows.
"""
import calendar
import copy
import fcntl
import functools
import glob
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager

import epic as epic_module

HOME_REPOS = os.environ.get("HOME_REPOS", "").split()
ISSUE_ORGS = os.environ.get("ISSUE_ORGS", "").split()
PR_OWNERS = os.environ.get("PR_OWNERS", "").split()
CLONE_ROOTS = os.environ.get("CLONE_ROOTS", "").split()
CLONE_PREFER = [os.path.expanduser(p).rstrip("/")
                for p in os.environ.get("CLONE_PREFER", "").split()]
MAX_ACTIVE = int(os.environ.get("MAX_ACTIVE", "6"))
# Most of one epic's child sessions that hold a slot or are starting at once.
EPIC_MAX_CHILDREN = max(1, int(os.environ.get("EPIC_MAX_CHILDREN", "3")))
# Local HH:MM from which ticks remind the user to close work, not start it.
WIND_DOWN_AT = os.environ.get("WIND_DOWN_AT", "").strip()
# Local HH:MM at which that ends, the next morning when earlier; empty is midnight.
WIND_DOWN_UNTIL = os.environ.get("WIND_DOWN_UNTIL", "").strip()
MAX_REVIEW_ROUNDS = int(os.environ.get("MAX_REVIEW_ROUNDS", "3"))
AGENT_STALL_MIN = int(os.environ.get("AGENT_STALL_MIN", "35"))
# A review-only PR whose author pushed after our review but never re-requested
# it stays On hold, as PUSHED once its head has been unchanged this long.
RE_REVIEW_QUIET_HOURS = float(os.environ.get("RE_REVIEW_QUIET_HOURS", "4"))

# Model per spawn, keyed by the template that creates the session. Pinned onto
# the claude command line, so a worker never runs on the user's default model.
MODEL_FOR = {
    "work": os.environ.get("MODEL_WORK", "claude-opus-5-6[1m]"),
    "investigate": os.environ.get("MODEL_INVESTIGATE", "claude-opus-5-6[1m]"),
    "investigate-readonly": os.environ.get("MODEL_INVESTIGATE",
                                           "claude-opus-5-6[1m]"),
    "review-fix": os.environ.get("MODEL_REVIEW_FIX", "claude-opus-5-6[1m]"),
    "review-stack": os.environ.get("MODEL_REVIEW_COMMENT", "claude-opus-5-6[1m]"),
    "adopt-stack": os.environ.get("MODEL_REVIEW_FIX", "claude-opus-5-6[1m]"),
    "rebase-stack": os.environ.get("MODEL_REVIEW_FIX", "claude-opus-5-6[1m]"),
    "review-comment": os.environ.get("MODEL_REVIEW_COMMENT", "claude-opus-5-6[1m]"),
    "re-review": os.environ.get("MODEL_REVIEW_COMMENT", "claude-opus-5-6[1m]"),
    "epic": os.environ.get("MODEL_EPIC", "claude-opus-5-6[1m]"),
}
# The Agent-tool aliases for the two review passes. A legacy MODEL_COLD_REVIEW
# still sets the verify pass, so an old exported value keeps working.
MODEL_REVIEW_FIND = os.environ.get("MODEL_REVIEW_FIND", "opus")
MODEL_REVIEW_VERIFY = os.environ.get(
    "MODEL_REVIEW_VERIFY", os.environ.get("MODEL_COLD_REVIEW", "opus"))
STALE_HOURS = int(os.environ.get("STALE_HOURS", "48"))
# Whether the engine rebases a fix PR that conflicts with or falls behind its base,
# and how many rebases run at once.
REBASE_AUTO = os.environ.get("REBASE_AUTO", "on") == "on"
REBASE_MAX_CONCURRENT = max(1, int(os.environ.get("REBASE_MAX_CONCURRENT", "2")))
# Whether a requested review starts by itself, and how many such reviews draft at once.
AUTO_REVIEW = os.environ.get("AUTO_REVIEW", "on") == "on"
AUTO_REVIEW_MAX_CONCURRENT = max(1, int(os.environ.get("AUTO_REVIEW_MAX_CONCURRENT", "2")))
# A publish sent this long ago with the agent idle is read as never sent (PUBLISH again).
PUBLISH_TIMEOUT_SECS = 600
ISSUE_MAX_AGE_DAYS = int(os.environ.get("ISSUE_MAX_AGE_DAYS", "120"))
# The legacy state dir: the running vocdoni Octopilot's, and the state of a launcher terminal
# that predates the octopilot.state label. octopilot-groups/<name> holds each group's
# (see is_live_state).
LEGACY_STATE_DIR = os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
    "octopilot")
GROUPS_STATE_DIR = os.path.join(os.path.dirname(LEGACY_STATE_DIR), "octopilot-groups")
STATE_FILE = os.environ.get("STATE_FILE", os.path.join(
    os.environ.get("OCTOPILOT_STATE_DIR") or LEGACY_STATE_DIR, "state.json"))
# Both live next to the state file and exist for the dashboard: the event log
# is appended by every mutating command, the snapshot is the last scan's rows
# rendered as JSON.
EVENTS_FILE = os.path.join(os.path.dirname(STATE_FILE), "events.jsonl")
SNAPSHOT_FILE = os.path.join(os.path.dirname(STATE_FILE), "snapshot.json")
# The last good answer of each GitHub list, kept so a refused read shows the
# last state instead of nothing (see keep_read).
GITHUB_CACHE = os.path.join(os.path.dirname(STATE_FILE), "github.json")
READS_MAX_AGE = 24 * 3600
# The cache name of each gather read, by its job kind (see keep_read).
READ_NAMES = {"prs": "prs {}", "iss": "issues {}", "rr": "search rr {}",
              "as": "search as {}", "mine": "search mine {}", "oi": "org-issues"}
# How old (seconds) a GitHub answer may be and still be used without a read. A
# scheduled tick reads what is past its age; a kicked one also reads what its
# events name (tick --fresh KEY, --all).
DETAIL_TTL = 100
STACK_TTL = 100
BRANCH_TTL = 100
LIST_TTL = 300
SUBS_TTL = 600
HEADS_TTL = 1800
# How long reads are held after a refusal whose probe gave no reset (see github_record).
RATE_RETRY_SECS = 300
# The reads behind the pick list (and the folds of its rows), by their cache names.
PICK_READS = ("prs ", "issues ", "search ", "org-issues", "subs ")
# The first stderr line of each failed gh call in the current scan, and the
# ones that say GitHub refused the call for its rate limit.
GH_FAILS = []
RATE_LIMIT = re.compile(r"rate limit", re.I)
# The headless dashboard's view (dashboard.py VIEW_FILE): speech reads the
# engine's last lines from it, and a view older than VIEW_STALE_SECS is no engine.
VIEW_FILE = os.path.join(os.path.dirname(STATE_FILE), "view.json")
VIEW_STALE_SECS = 15  # three times dashboard.py's VIEW_EVERY
# One tick at a time: a tick that finds it held returns at once.
TICK_LOCK = os.path.join(os.path.dirname(STATE_FILE), "tick.lock")
# Present while the GUI's Octopilot space is closed (see octopilot_closed()).
CLOSED_FILE = os.path.join(os.path.dirname(STATE_FILE), "space-closed")
# Held by each engine phase that acts (engine.run_rows), taken after the state
# lock is released: its steps take that lock one at a time.
EXEC_LOCK = os.path.join(os.path.dirname(STATE_FILE), "exec.lock")
# The layout open-gui.sh built (layout-plan reads it), and the window steps it could not
# do without a window (layout-done removes the pending file).
LAYOUT_FILE = os.path.join(os.path.dirname(STATE_FILE), "layout.json")
LAYOUT_PENDING_FILE = os.path.join(os.path.dirname(STATE_FILE), "layout-pending")
# Review drafts: one payload file per PR, kept with the state, not in the worktree.
DRAFTS_DIR = os.path.join(os.path.dirname(STATE_FILE), "drafts")
EVENTS_MAX_BYTES = 512 * 1024
EVENTS_KEEP = 1000
# Backend new sessions spawn on: "herdr" (the TUI) or "hc" (herdr-app's GUI).
OCTOPILOT_BACKEND = os.environ.get("OCTOPILOT_BACKEND", "herdr")
# Settle a new worker tab at spawn ("1") or leave it as herdr opened it ("0").
SETTLE_WORKER_TABS = os.environ.get("SETTLE_WORKER_TABS", "1") == "1"
# The octopilot code dir: where workers find scan.sh and their plugin.
OCTOPILOT_DIR = (os.environ.get("OCTOPILOT_DIR")
                 or os.path.dirname(os.path.abspath(__file__)))
# herdr-app's terminal running the headless dashboard (open-gui.sh), which writes
# VIEW_FILE.
HEADLESS_AGENT = "octopilot-headless"
# herdr agent in the "Octopilot (code changes)" tab (herdr/open.sh): changes
# and fixes to octopilot itself go there.
CODE_AGENT = "octopilot-code"
# The name herdr/open.sh gives the Octopilot workspace (the TUI's host).
OCTOPILOT_LABEL = "Octopilot"

AGENT_MARKER = "controlled by elboletaire"
# The contributing skill's signature lines. AGENT_MARKER stays for older posts.
AGENT_SIGNATURE = re.compile(
    r"This is [^\n]{1,80}?(?:, working from (?P<acct>[\w-]+)['’]s account"
    r"| speaking on behalf of (?P<owner>[\w-]+))")
FEEDBACK_IGNORE = set(
    (os.environ.get("FEEDBACK_IGNORE_AUTHORS") or "github-actions").split())

EMPTY = {"paused": False, "registry": {}, "declined": [], "handled_merges": [],
         "items": {}, "me": None}


# ---------------------------------------------------------------- utilities

def sh(args, cwd=None, timeout=60):
    try:
        p = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                           timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (subprocess.TimeoutExpired, OSError) as e:
        return 1, "", str(e)


def gh_failure(err):
    """The first stderr line of a failed gh call, for GH_FAILS."""
    return ((err.splitlines() or ["gh gave no answer"])[0])[:200]


def gh_json(args, cwd=None, default=None):
    code, out, err = sh(["gh"] + args, cwd=cwd)
    if code != 0 or not out:
        GH_FAILS.append(gh_failure(err))
        return default
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        GH_FAILS.append("gh gave an unreadable answer")
        return default


def rate_reset():
    """The epoch GitHub's GraphQL rate limit resets at, when it is spent, else None.
    The headers of the answer say it: gh's exit code does not."""
    _, out, _ = sh(["gh", "api", "-i", "graphql", "-f", "query={viewer{login}}"])
    fields = header_fields(out)
    if fields.get("x-ratelimit-remaining") != "0":
        return None
    try:
        return int(fields["x-ratelimit-reset"])
    except (KeyError, ValueError):
        return None


def load_reads():
    """The last good answers of the GitHub lists, by read name (see keep_read)."""
    try:
        with open(GITHUB_CACHE) as fh:
            doc = json.load(fh)
        if doc.get("v") == 1 and isinstance(doc.get("reads"), dict):
            return doc
    except (OSError, ValueError, AttributeError):
        pass
    return {"v": 1, "reads": {}}


def save_reads(cache):
    """Replace GITHUB_CACHE atomically, as save() does."""
    os.makedirs(os.path.dirname(GITHUB_CACHE), exist_ok=True)
    tmp = f"{GITHUB_CACHE}.tmp.{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(cache, fh, sort_keys=True)
    os.replace(tmp, GITHUB_CACHE)


def keep_read(cache, name, value, now, failed, keep=True):
    """A read's answer, stored when good. A failed read (None) is added to `failed`
    and gives the last good answer when `keep`, else None. An empty answer is an answer."""
    if value is not None:
        cache["reads"][name] = {"at": int(now), "value": value}
        return value
    failed.add(name)
    got = cache["reads"].get(name)
    return got["value"] if keep and got else None


def detail_name(slug, number):
    return f"pr {slug}#{number}"


def branch_name(slug, branch):
    return f"branch {slug} {branch}"


def branch_lookup(slug, branch):
    """branch_pr as {"pr": ...}, which keeps a "no PR" answer; None when gh failed."""
    before = len(GH_FAILS)
    pr = branch_pr(slug, branch)
    return None if len(GH_FAILS) > before else {"pr": pr}


def sub_lookup(roots):
    """safe_sub_issues as a read: None when the call failed, so the stored answer stands."""
    errors = []
    found = safe_sub_issues(roots, errors=errors)
    return None if errors else found


def load():
    try:
        with open(STATE_FILE) as fh:
            s = json.load(fh)
    except (OSError, json.JSONDecodeError):
        s = {}
    out = dict(EMPTY)
    out.update(s)
    for k, v in EMPTY.items():
        out.setdefault(k, v)
    # The user's pause used to be `parked` ({at, head, requested}); it is a hold now.
    for it in out.get("items", {}).values():
        if "parked" in it:
            parked = it.pop("parked") or {}
            it.setdefault("hold", {"by": "you", "reason": "",
                                   "since": parked.get("at", 0),
                                   "head": parked.get("head"),
                                   "requested": parked.get("requested", False)})
    return out


def save(state):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = f"{STATE_FILE}.tmp.{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.replace(tmp, STATE_FILE)


@contextmanager
def flock_file(path):
    """Exclusive flock on the file at path, held for the block."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fh = open(path, "w")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


@contextmanager
def locked():
    """Exclusive lock for the whole read-modify-write of the state file.

    save() is atomic on its own, but every mutating command does
    load() -> mutate -> save(); without this, two concurrent writers both read
    the same counter and the second silently discards the first's increment.
    The counter that gets lost is review_rounds -- the cap itself. Readers
    (scan/status) do not take the lock.
    """
    with flock_file(STATE_FILE + ".lock"):
        yield


def log_event(kind, key_=None, **fields):
    """Append one line to the event log the dashboard tails.

    Called from mutating commands, which all hold the state lock, so the
    trim below cannot race another writer. A failed write never fails the
    command: the log is a convenience, the state file is the truth.
    """
    ev = {"at": int(time.time()), "kind": kind}
    if key_:
        ev["key"] = key_
    ev.update({k: v for k, v in fields.items() if v is not None})
    try:
        os.makedirs(os.path.dirname(EVENTS_FILE), exist_ok=True)
        with open(EVENTS_FILE, "a") as fh:
            fh.write(json.dumps(ev, sort_keys=True) + "\n")
        if os.path.getsize(EVENTS_FILE) > EVENTS_MAX_BYTES:
            with open(EVENTS_FILE) as fh:
                keep = fh.readlines()[-EVENTS_KEEP:]
            tmp = f"{EVENTS_FILE}.tmp.{os.getpid()}"
            with open(tmp, "w") as fh:
                fh.writelines(keep)
            os.replace(tmp, EVENTS_FILE)
    except OSError:
        pass


def whoami(state):
    if not state.get("me"):
        state["me"] = gh_json(["api", "user", "--jq", ".login"], default=None) \
            or sh(["gh", "api", "user", "--jq", ".login"])[1]
    return state["me"]


# --------------------------------------------------------------- agent hosts
#
# An item's session id names its backend: a TUI workspace (`w12`) or a herdr-app
# space (`sp<hex>`), or a tab in either (`w12:t3`, `tb<hex>`), since it survives
# restarts that pane ids and names may not.
# New items spawn on OCTOPILOT_BACKEND; a bare agent name is the spawn backend's.

HERDR_WS = re.compile(r"^w[0-9A-Za-z]{1,8}$")
HC_SPACE = re.compile(r"^sp[0-9a-f]+$")
HERDR_TAB = re.compile(r"^w[0-9A-Za-z]{1,8}:t[0-9A-Za-z]{1,8}$")
HC_TAB = re.compile(r"^tb[0-9a-f]+$")
# Agent states in the vocabulary the scan logic speaks.
HERDR_STATE = {"working": "running", "blocked": "waiting", "idle": "idle",
               "done": "idle", "unknown": "unknown"}
HC_STATE = {"working": "running", "blocked": "waiting", "error": "waiting",
            "idle": "idle", "done": "idle"}


def cli(args, timeout=60):
    """-> (code, parsed JSON or None, raw text). The CLIs print results on
    stdout and errors as JSON on stderr."""
    code, out, err = sh(args, timeout=timeout)
    data = None
    for text in (out, err):
        try:
            data = json.loads(text)
            break
        except (json.JSONDecodeError, TypeError):
            continue
    return code, data, (err or out)


def herdr(args, timeout=60):
    return cli(["herdr"] + args, timeout)


# The labels of the terminals read inside a label_scope, by address; None outside one, so
# a long-lived process (the dashboard) never keeps labels that may have changed.
LABEL_CACHE = None


@contextmanager
def label_scope():
    """Reads each terminal's labels once while the block runs. A nested scope joins
    the outer one."""
    global LABEL_CACHE
    if LABEL_CACHE is not None:
        yield
        return
    LABEL_CACHE = {}
    try:
        yield
    finally:
        LABEL_CACHE = None


def label_scoped(fn):
    """fn run inside a label_scope."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        with label_scope():
            return fn(*args, **kwargs)
    return run


def forget_labels():
    """Drops the labels a label_scope holds: a run, kill, label or park may change them."""
    if LABEL_CACHE is not None:
        LABEL_CACHE.clear()


def terminal_labels(address):
    """The labels of a local terminal, from hc get; {} when hc cannot read it. Cached
    inside a label_scope, successful reads only: a transient failure is read again."""
    if LABEL_CACHE is not None and address in LABEL_CACHE:
        return LABEL_CACHE[address]
    code, info, _ = hc(["get", address, "--json"], timeout=10)
    labels = (info or {}).get("labels") or {} if code == 0 else {}
    if LABEL_CACHE is not None and code == 0:
        LABEL_CACHE[address] = labels
    return labels


def hc(args, timeout=60):
    if args[0] not in ("ls", "get"):
        forget_labels()
    return cli(["hc"] + args, timeout)


def hc_rpc(method, params, timeout=10):
    """One herdr-core RPC over `hc connect`, hello first -> its result, or None on
    any error or timeout. Needs no herdr-app window."""
    requests = [{"jsonrpc": "2.0", "id": 1, "method": "hello", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": method, "params": params}]
    stdin = "".join(json.dumps(r) + "\n" for r in requests)
    try:
        p = subprocess.run(["hc", "connect"], input=stdin, capture_output=True,
                           text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None
    replies = {}
    for line in p.stdout.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict):
            replies[msg.get("id")] = msg
    if "error" in replies.get(1, {}) or "error" in replies.get(2, {}):
        return None
    return replies.get(2, {}).get("result")


def app_do(command, args, timeout=60):
    """`herdr-app do <command>`: the GUI's spaces and focus."""
    forget_labels()  # a park or a close changes the terminals' labels
    return cli(["herdr-app", "do", command] + args, timeout)


# herdr-app lists a tab or terminal the core has just made a moment later, so a call that
# answers "no tab" or "no running terminal" is retried, half a second apart, for 15 s.
LISTING_TRIES = 30
NOT_LISTED = re.compile(r"no tab |no running terminal")


def app_do_listed(command, args, timeout=60):
    """app_do, retried while herdr-app does not list the tab or terminal it names yet."""
    code, data, raw = app_do(command, args, timeout)
    for _ in range(LISTING_TRIES - 1):
        if code == 0 or not NOT_LISTED.search(raw or ""):
            break
        time.sleep(0.5)
        code, data, raw = app_do(command, args, timeout)
    return code, data, raw


def window_open():
    """Whether herdr-app answers, so a window on this computer shows the terminals."""
    return cli(["herdr-app", "status"], timeout=10)[0] == 0


def hc_start(argv, cwd, labels, keep):
    """Start argv with no parent, so it outlives this process: in the login shell,
    interactively, so the gateway env reaches it, and leaving a shell once argv
    exits, as tab.new did. -> its address."""
    shell = os.environ.get("SHELL") or pwd.getpwuid(os.getuid()).pw_shell
    args = ["run", "--bg", "--json", "--no-parent", "--cwd", cwd]
    if keep:
        args.append("--keep")
    for key, value in labels.items():
        args += ["--label", f"{key}={value}"]
    code, data, raw = hc(args + ["--", shell, "-ic", '"$@"; exec "$0" -i', shell,
                                 *argv], timeout=60)
    if code != 0 or not isinstance(data, dict) or not data.get("address"):
        raise SystemExit(f"hc run failed: {raw}")
    return data["address"]


def error_code(data):
    """The error's code (herdr) or kind (hc), or ''."""
    err = (data or {}).get("error") or {}
    if not isinstance(err, dict):
        return err or ""
    return err.get("code") or err.get("kind") or ""


def gather(fn):
    """fn(backend) for every backend in parallel, so a hung core cannot stall the other."""
    with ThreadPoolExecutor(max_workers=len(BACKENDS)) as ex:
        return list(ex.map(fn, BACKENDS.values()))


def owned_worktree(wt, repo):
    """Whether wt is a worktree of repo: the only checkouts whose trust dialog
    octopilot answers."""
    return os.path.realpath(wt).startswith(os.path.realpath(repo) + os.sep)


def live_map(agents, states, backend):
    """-> {id: entry}, each agent under every id it carries (its space or
    workspace, and its tab); on a shared id the ap-* agent wins."""
    out = {}
    for a in agents:
        mine = (a.get("agent") or "").startswith("ap-")
        for ws in a.get("ids") or [a.get("session")]:
            if not ws or (ws in out and not mine):
                continue
            out[ws] = {"session": ws, "agent": a.get("agent"), "pane": a.get("pane"),
                       "backend": backend, "claude_session": a.get("claude_session"),
                       "state": states.get(a.get("status"), "unknown"),
                       "status": a.get("status")}
    return out


def session_matches(agent, session):
    """Whether a backend's agent is in session: by its ids when it has them."""
    ids = agent.get("ids")
    if ids:
        return session in ids
    return agent.get("session") == session


def worktree_of(folder):
    """-> (checkout, main repo, branch) when folder is a linked worktree, else
    None."""
    code, out, _ = sh(["git", "rev-parse", "--path-format=absolute",
                       "--show-toplevel", "--git-dir", "--git-common-dir"],
                      cwd=folder, timeout=10)
    if code != 0:
        return None
    top, gitdir, common = out.splitlines()
    if gitdir == common:
        return None
    _, branch, _ = sh(["git", "branch", "--show-current"], cwd=top)
    return top, os.path.dirname(common), branch


def accept_trust(backend, target, wt, repo):
    """Answer claude's "do you trust this folder?" for a worktree of one of our
    own clones, and nothing else. -> True once the agent is idle."""
    if not owned_worktree(wt, repo):
        return False
    _, screen = backend.read(target)
    if "trust this folder" not in screen:
        return False
    # The dialog defaults to "No, exit": move to "Yes" before confirming.
    backend.press(target, ["down", "enter"])
    code, _ = backend.wait_idle(target)
    return code == 0


class HerdrBackend:
    """The herdr TUI, through its `herdr` CLI. A session is a workspace."""
    name = "herdr"
    prefix = "herdr:"
    noun = "herdr workspace"
    remove_label = "herdr worktree remove"

    def workspaces(self):
        """Every open workspace, worktree or not; None when herdr could not be
        asked."""
        if not shutil.which("herdr"):
            return []
        code, data, _ = herdr(["workspace", "list"])
        if code != 0 or not data:
            return None
        return (data.get("result") or {}).get("workspaces", [])

    def sessions(self, workspaces, tabs, panes, launcher_panes):
        """Linked-worktree workspaces as [{id,title,path,backend,worktree}], then
        the worker tabs on a worktree, with their workspace as "space". The panes
        of launcher_panes (the launcher's agents) are no worker."""
        if workspaces is None or tabs is None or panes is None:
            return None
        by_repo = {}
        linked = {}  # workspace id -> its checkout
        for w in workspaces:
            wt = w.get("worktree") or {}
            if wt.get("is_linked_worktree") and wt.get("repo_root"):
                by_repo.setdefault(wt["repo_root"], []).append((w, wt))
                linked[w["workspace_id"]] = wt.get("checkout_path")
        out = []
        for repo, rows in by_repo.items():
            code, d, _ = herdr(["worktree", "list", "--cwd", repo])
            listed_ = ((d or {}).get("result") or {}).get("worktrees", []) \
                if code == 0 else []
            branch = {x.get("open_workspace_id"): x.get("branch") for x in listed_}
            for w, wt in rows:
                out.append({"id": w["workspace_id"], "title": w.get("label"),
                            "path": wt.get("checkout_path"), "backend": self.name,
                            "worktree": {"branch": branch.get(w["workspace_id"]),
                                         "main_repo_path": repo}})
        labels = {t.get("tab_id"): t.get("label") for t in tabs}
        checked, seen = {}, set()
        for p in panes:
            tab, cwd, ws = p.get("tab_id"), p.get("cwd"), p.get("workspace_id")
            if tab in seen or not cwd or p.get("pane_id") in launcher_panes:
                continue
            if cwd not in checked:
                checked[cwd] = worktree_of(cwd)
            if not checked[cwd]:
                continue
            path, repo, branch = checked[cwd]
            # A linked workspace's own checkout is already its row.
            own = linked.get(ws)
            if own and os.path.realpath(own) == os.path.realpath(path):
                continue
            seen.add(tab)
            out.append({"id": tab, "title": labels.get(tab), "path": path,
                        "backend": self.name, "space": p.get("workspace_id"),
                        "worktree": {"branch": branch or None,
                                     "main_repo_path": repo}})
        return out

    def tabs(self):
        """Every open tab, or None when herdr could not be asked."""
        return self.result_list(["tab", "list"], "tabs")

    def panes(self):
        """Every open pane, or None when herdr could not be asked."""
        return self.result_list(["pane", "list"], "panes")

    def result_list(self, args, key):
        if not shutil.which("herdr"):
            return []
        code, data, _ = herdr(args)
        if code != 0 or not data:
            return None
        return (data.get("result") or {}).get(key, [])

    def agents(self):
        """[{session, agent, pane, status, ids}] for every herdr agent; ids are
        its workspace and tab."""
        if not shutil.which("herdr"):
            return []
        code, data, _ = herdr(["agent", "list"])
        if code != 0 or not data:
            return []
        return [{"session": a.get("workspace_id"), "agent": a.get("name"),
                 "pane": a.get("pane_id"), "status": a.get("agent_status"),
                 "ids": [a.get("workspace_id"), a.get("tab_id")]}
                for a in (data.get("result") or {}).get("agents", [])]

    def listing(self):
        """-> (worktree sessions, answered, open session ids)."""
        workspaces, tabs, panes = self.workspaces(), self.tabs(), self.panes()
        launchers = {a["pane"] for a in self.agents()
                     if a["agent"] in (HEADLESS_AGENT, CODE_AGENT, PROMPTER_AGENT)
                     or (a["agent"] or "").startswith(CHAT_PREFIX)}
        rows = self.sessions(workspaces, tabs, panes, launchers)
        ids = {w.get("workspace_id") for w in workspaces or []} \
            | {t.get("tab_id") for t in tabs or []}
        return rows or [], rows is not None, ids

    def live(self):
        return live_map(self.agents(), HERDR_STATE, self.name)

    def target(self, it):
        """The live agent for an item: its name when that still resolves, else
        whichever agent now occupies its workspace."""
        name = it.get("agent")
        if name and herdr(["agent", "get", name])[0] == 0:
            return name
        for a in self.agents():
            if session_matches(a, it.get("session")):
                return a["agent"] or a["pane"]
        return None

    def send(self, target, text):
        code, data, raw = herdr(["agent", "prompt", target, text], timeout=120)
        return (True, "") if code == 0 else (False, error_code(data) or raw)

    def read(self, target):
        """-> (ok, visible screen, or the error)."""
        code, out, err = sh(["herdr", "agent", "read", target, "--source", "visible"])
        return code == 0, (out if code == 0 else err)

    def press(self, target, keys):
        herdr(["agent", "send-keys", target, *keys])

    def wait_idle(self, target):
        code, _, raw = herdr(["agent", "wait", target, "--until", "idle",
                              "--timeout", "60000"], timeout=90)
        return code, raw

    def focus(self, session, target, timeout=60):
        """The agent's pane, else the tab or workspace the session is."""
        if target:
            args = ["agent", "focus", target]
        elif is_tab(session):
            args = ["tab", "focus", session]
        else:
            args = ["workspace", "focus", session]
        code, _, raw = herdr(args, timeout=timeout)
        return code == 0, raw

    def rename(self, entry, name):
        return herdr(["agent", "rename", entry["pane"], name])[0] == 0

    def close(self, session):
        """Close the tab or the workspace."""
        noun = "tab" if is_tab(session) else "workspace"
        code, _, raw = herdr([noun, "close", session])
        return code, raw

    def discard(self, session, wt):
        """Remove the tab or workspace and its worktree -> (code, message)."""
        if is_tab(session):
            # herdr's worktree remove takes only a workspace: git removes the checkout.
            wt = wt or self.checkout_of(session)
            code, data, raw = herdr(["tab", "close", session])
            # A tab already gone leaves its checkout behind: remove that.
            if code != 0 and error_code(data) != "tab_not_found":
                return code, raw
            code, raw = 0, ""
            if wt and os.path.isdir(wt):
                code, out, err = sh(["git", "worktree", "remove", "--force", wt],
                                    cwd=wt, timeout=180)
                raw = err or out
            return code, raw
        code, _, raw = herdr(["worktree", "remove", "--workspace", session,
                              "--force"], timeout=180)
        if code != 0 and wt and os.path.isdir(wt):
            # The workspace is already gone; the checkout may not be.
            code, out, err = sh(["git", "worktree", "remove", "--force", wt],
                                cwd=wt, timeout=180)
            raw = err or out
        return code, raw

    def checkout_of(self, session):
        """The worktree path of a worker tab, or None."""
        rows, _, _ = self.listing()
        return next((r["path"] for r in rows if r["id"] == session), None)

    def spawn(self, key_, path, wt, title, model):
        """A tab of the Octopilot workspace on the worktree when WORKER_HOST is tab,
        else a workspace; either runs a named claude agent."""
        tab = worker_host() == "tab"
        ws = octopilot_workspace() if tab else None
        if ws:
            return self.spawn_tab(ws, key_, path, wt, title, model)
        note = "no Octopilot workspace: the worker opens as its own workspace" \
            if tab else None
        code, data, raw = herdr(["worktree", "open", "--cwd", path, "--path", wt,
                                 "--label", title, "--no-focus"])
        if code != 0:
            raise SystemExit(f"herdr worktree open failed: {raw}")
        res = data["result"]
        ws, pane = res["workspace"]["workspace_id"], res["root_pane"]["pane_id"]
        name = agent_name(key_)
        host = {"backend": self.name, "session": ws, "agent": name, "worktree": wt}
        warning = self.start_agent(pane, name, path, wt, model, f"workspace {ws}")
        if warning:
            host["warning"] = warning
        return add_note(host, note) if note else host

    def spawn_tab(self, ws, key_, path, wt, title, model):
        """A tab of workspace ws on the worktree, its root pane running claude."""
        name = agent_name(key_)
        # The tab inherits herdr's environment, not this one: pass the octopilot settings.
        argv = ["tab", "create", "--workspace", ws, "--cwd", wt,
                "--label", tab_label(title, name), "--no-focus",
                "--env", f"OCTOPILOT_DIR={OCTOPILOT_DIR}",
                "--env", f"OCTOPILOT_STATE_DIR={os.path.dirname(STATE_FILE)}",
                "--env", f"OCTOPILOT_KEY={key_}"]
        code, data, raw = herdr(argv, timeout=90)
        if code != 0:
            raise SystemExit(f"herdr tab create failed: {raw}")
        res = data["result"]
        tab, pane = res["tab"]["tab_id"], res["root_pane"]["pane_id"]
        host = {"backend": self.name, "session": tab, "space": ws, "agent": name,
                "worktree": wt}
        warning = self.start_agent(pane, name, path, wt, model, f"tab {tab}")
        if warning:
            host["warning"] = warning
        return host

    def start_agent(self, pane, name, path, wt, model, where):
        """Start the claude agent name in pane -> its startup warning, or None.
        where names the host in the messages; a failed start raises SystemExit."""
        args = ["agent", "start", name, "--kind", "claude", "--pane", pane,
                "--timeout", "60000"]
        if model:
            # argv straight to claude, no shell: a [1m] suffix needs no quoting here.
            args += ["--", "--model", model]
        # The pane's shell may still be starting; agent start needs its prompt.
        for attempt in range(3):
            code, data, raw = herdr(args, timeout=90)
            if code == 0 or error_code(data) == "agent_not_ready":
                break
            time.sleep(2)
        if code == 0:
            return None
        if error_code(data) == "agent_not_ready":
            if accept_trust(self, name, wt, path):
                return None
            return (f"agent {name} is blocked at startup; check {where} "
                    "before sending it a prompt")
        raise SystemExit(f"herdr agent start failed ({where} kept): {raw}")


def layout_blocks(node):
    """The block nodes under a layout node, in order."""
    if not isinstance(node, dict):
        return []
    if node.get("type") == "block":
        return [node]
    return [b for child in node.get("children", []) for b in layout_blocks(child)]


def core_layout(pending=False):
    """herdr-app's spaces and tabs from herdr-core's document, as core-layout prints
    them ([{id, name, folder, tabs: [{id, name, terminals, mods}]}]). [] for an empty
    document, None when the core does not answer; pending merges in with_labelled_tabs."""
    reply = hc_rpc("doc.get", {"name": "herdr-app"})
    if not isinstance(reply, dict) or "value" not in reply:
        return None
    doc = reply["value"]
    if doc is None:
        doc = {}  # value null: herdr-app never ran here, so nothing is listed
    if not isinstance(doc, dict):
        return None
    spaces = []
    for sp in doc.get("spaces", []):
        tabs = []
        for tab in sp.get("tabs", []):
            terminals, mods = [], []
            for block in layout_blocks(tab.get("root")):
                content = block.get("content") or {}
                pane = {"pane": block.get("id"), "name": block.get("title")}
                if "terminal" in content:
                    terminals.append({"terminal": content["terminal"], **pane})
                elif "mod" in content:
                    mods.append({"mod": content["mod"],
                                 "props": content.get("props", {}), **pane})
            tabs.append({"id": tab.get("id"), "name": tab.get("name"),
                         "terminals": terminals, "mods": mods})
        spaces.append({"id": sp.get("id"), "name": sp.get("name"),
                       "folder": sp.get("folder"), "tabs": tabs})
    if not pending:
        return spaces
    live = live_terminals()
    return None if live is None else with_labelled_tabs(spaces, live)


def live_terminals():
    """The addresses of the terminals hc lists, remote ones too; None when hc does
    not answer."""
    code, data, _ = hc(["ls", "--json"], timeout=10)
    if code != 0 or not isinstance(data, dict):
        return None
    return {t["address"] for t in data.get("terminals", [])}


def with_labelled_tabs(layout, live):
    """layout with the local terminals labelled herdr.space and herdr.tab that it does
    not list: a tab joins its listed space, else a pending space holds it, so a
    windowless space counts as open. Parked and hidden terminals add nothing."""
    listed = {t["terminal"] for sp in layout for tab in sp["tabs"] for t in tab["terminals"]}
    labelled = {}  # herdr.tab -> (herdr.space, [terminal]): every terminal of the tab
    for address in sorted(a for a in live - listed if "/" not in a):
        labels = terminal_labels(address)
        if labels.get("herdr.tab") and labels.get("herdr.space"):
            space, terms = labelled.setdefault(labels["herdr.tab"],
                                               (labels["herdr.space"], []))
            terms.append(address)
    out = [{**sp, "tabs": [{**t, "terminals": list(t["terminals"])} for t in sp["tabs"]]}
           for sp in layout]
    for tab, (space, addresses) in labelled.items():
        sp = next((s for s in out if s["id"] == space), None)
        if sp is None:
            sp = {"id": space, "name": None, "folder": None, "pending": True, "tabs": []}
            out.append(sp)
        found = next((t for t in sp["tabs"] if t["id"] == tab), None)
        if found is None:
            found = {"id": tab, "name": None, "mods": [], "terminals": []}
            sp["tabs"].append(found)
        found["terminals"] += [{"terminal": a, "pane": None, "name": None} for a in addresses]
    return out


def open_tabs(sp, live):
    """The tabs of one core space that are open: a mod pane or a live terminal."""
    return [tab for tab in sp["tabs"]
            if tab["mods"] or any(t["terminal"] in live for t in tab["terminals"])]


def is_checkout(d):
    """True when the octopilot.dir label d names this checkout (a symlink too)."""
    return bool(d) and os.path.realpath(d) == os.path.realpath(OCTOPILOT_DIR)


def is_own(labels):
    """True when a launcher terminal with these labels belongs to this process: its
    octopilot.dir is this checkout and its octopilot.state is this STATE_FILE's dir.
    Without an octopilot.state label it is the legacy dir's (a symlink too)."""
    state = labels.get("octopilot.state") or LEGACY_STATE_DIR
    return is_checkout(labels.get("octopilot.dir")) and \
        os.path.realpath(state) == os.path.realpath(os.path.dirname(STATE_FILE))


class HcBackend:
    """herdr-app's GUI, its terminals run by herdr-core (`hc`). A session is a
    space; an agent is a terminal labelled octopilot.agent=<name> at spawn."""
    name = "hc"
    prefix = "hc:"
    noun = "herdr-app space"
    remove_label = "herdr-app space remove"

    def spaces(self):
        """The open spaces of the core's layout, pending ones included, each with its
        open tabs (see open_tabs). A space with no open tab is closed; None when the
        core or hc does not answer, so nothing is taken for closed."""
        layout = core_layout()
        live = live_terminals() if layout is not None else None
        if layout is None or live is None:
            return None
        out = []
        for sp in with_labelled_tabs(layout, live):
            tabs = open_tabs(sp, live)
            if tabs:
                out.append({**sp, "tabs": tabs})
        return out

    def sessions(self, spaces):
        """Linked-worktree spaces, and the tabs of other local spaces that run in
        a linked worktree (a worker's), shaped like HerdrBackend.sessions()."""
        if spaces is None:
            return None
        checkouts = {}  # worktree_of() once per folder in this scan

        def checkout(folder):
            if folder not in checkouts:
                checkouts[folder] = worktree_of(folder)
            return checkouts[folder]
        cwds = None
        out = []
        for sp in spaces:
            wt = checkout(sp["folder"]) if sp.get("folder") else None
            if wt:
                out.append(self.session_row(sp["id"], sp.get("name"), sp["id"], wt))
                continue
            if cwds is None:
                cwds = self.terminal_cwds()
            for tab in sp.get("tabs", []):
                row = self.tab_row(sp, tab, cwds, checkout)
                if row:
                    out.append(row)
        return out

    def session_row(self, session, title, space, wt):
        """A session row for a checkout: wt is worktree_of()'s (path, repo, branch)."""
        path, repo, branch = wt
        return {"id": session, "title": title, "path": path, "backend": self.name,
                "space": space,
                "worktree": {"branch": branch or None, "main_repo_path": repo}}

    def terminal_cwds(self):
        """{terminal: cwd} for the terminals hc lists, finished ones too (a tab
        whose claude exited keeps its session), {} when it cannot say."""
        code, data, _ = hc(["ls", "--all", "--json"], timeout=10)
        if code != 0 or not data:
            return {}
        return {t["address"]: t.get("cwd") for t in data.get("terminals", [])}

    def tab_row(self, space, tab, cwds, checkout):
        """The row of a tab with a terminal in a linked worktree, or None. The
        launcher's terminals (octopilot.dir) are not a worker's."""
        for t in tab.get("terminals", []):
            folder = cwds.get(t.get("terminal"))
            wt = checkout(folder) if folder else None
            if not wt:
                continue
            code, info, _ = hc(["get", t["terminal"], "--json"], timeout=10)
            if code != 0 or not isinstance(info, dict):
                continue  # labels unknown: not a worker's either
            if (info.get("labels") or {}).get("octopilot.dir"):
                continue
            return self.session_row(tab["id"], tab.get("name"), space["id"], wt)
        return None

    def agents(self):
        """[{session, ids, agent, pane, status}] for every terminal running an agent.
        The agent's name is its octopilot.agent label, else the terminal's name."""
        code, data, _ = hc(["ls", "--json"], timeout=10)
        if code != 0 or not data:
            return []
        out = []
        for t in data.get("terminals", []):
            if not t.get("agent"):
                continue
            _, info, _ = hc(["get", t["address"], "--json"], timeout=10)
            info = info or {}
            labels = info.get("labels") or {}
            out.append({"session": labels.get("herdr.space"),
                        "ids": [labels[k] for k in ("herdr.space", "herdr.tab")
                                if labels.get(k)],
                        "agent": labels.get("octopilot.agent") or info.get("name"),
                        "pane": t["address"], "status": t.get("status"),
                        "claude_session": live_session_id(info)})
        return out

    def listing(self):
        """-> (worktree sessions, answered, open session ids)."""
        spaces = self.spaces()
        rows = self.sessions(spaces)
        return rows or [], rows is not None, open_ids(spaces or [])

    def live(self):
        return live_map(self.agents(), HC_STATE, self.name)

    def target(self, it):
        """The terminal of an item's agent: the one labelled with its name, else
        any agent in its space, else the parked terminal of that name."""
        agents = self.agents()
        found = [a for a in agents if session_matches(a, it.get("session"))]
        for a in found:
            if it.get("agent") and a["agent"] == it["agent"]:
                return a["pane"]
        if found:
            return found[0]["pane"]
        return next((a["pane"] for a in agents
                     if it.get("agent") and a["agent"] == it["agent"]), None)

    def find(self, name, any_group=False):
        """-> "hc:<terminal>" of the octopilot.agent=<name> terminal, or None: a live one
        of this process first (is_own), else with any_group a live one of another group,
        else an unlabelled one (a worker's). A bare shell comes last, and another
        checkout's terminal is never picked."""
        code, data, _ = hc(["ls", "--json", "--label", f"octopilot.agent={name}"],
                           timeout=10)
        terms = (data or {}).get("terminals", []) if code == 0 else []
        other_live = unlabelled = mine_shell = unlabelled_shell = None
        for t in terms:
            code, info, _ = hc(["get", t["address"], "--json"], timeout=10)
            if code != 0 or not isinstance(info, dict):
                continue  # labels unknown: not ours, and not a worker's either
            labels = info.get("labels") or {}
            d = labels.get("octopilot.dir")
            own = is_own(labels)
            other = any_group and is_checkout(d) and not own
            shell = foreground_program(info) in SHELLS
            if shell:
                if own or other:
                    mine_shell = mine_shell or t["address"]
                elif not d:
                    unlabelled_shell = unlabelled_shell or t["address"]
            elif own:
                return f"hc:{t['address']}"
            elif other:
                other_live = other_live or t["address"]
            elif not d:
                unlabelled = unlabelled or t["address"]
        found = other_live or unlabelled or mine_shell or unlabelled_shell
        return f"hc:{found}" if found else None

    def status(self, target):
        _, info, _ = hc(["get", target, "--json"])
        return ((info or {}).get("status") or {}).get("state")

    def send(self, target, text):
        # `--` keeps text that starts with a dash from reading as a flag.
        code, data, raw = hc(["send", target, "--", text], timeout=120)
        if code == 9 or error_code(data) == "blocked":
            return False, "agent_blocked"
        return (True, "") if code == 0 else (False, error_code(data) or raw)

    def read(self, target):
        """-> (ok, visible screen, or the error)."""
        code, data, raw = hc(["read", target, "--json"])
        if code != 0 or data is None:
            return False, raw
        return True, data.get("text", "")

    def press(self, target, keys):
        hc(["keys", target, *keys])

    def wait_idle(self, target):
        code, _, raw = hc(["wait", target, "--timeout", "60"], timeout=90)
        return code, raw

    def focus(self, session, target=None, timeout=60):
        """Show the session's space, then its tab, then the target agent."""
        steps = [("space.select", ["--id", session])]
        if is_tab(session):
            spaces = self.spaces()
            if spaces is None:
                return False, "herdr-core did not answer"
            space = tab_space(spaces, session)
            if space is None:
                return False, f"{session} is not open in herdr-app"
            steps = [("space.select", ["--id", space]),
                     ("tab.select", ["--id", session])]
        if target:
            steps.append(("agent.focus", ["--terminal", target]))
        code, raw = 0, ""
        for command, args in steps:
            code, _, raw = app_do(command, args, timeout=timeout)
            if code != 0:
                break
        return code == 0, raw

    def rename(self, entry, name):
        return hc(["label", entry["pane"], f"octopilot.agent={name}"])[0] == 0

    def close(self, session):
        """Close the session's tab, or its space, in the window. Without a window,
        end and remove the terminals labelled with it."""
        if not window_open():
            return self.remove_terminals(session)
        command = "tab.close" if is_tab(session) else "space.close"
        code, _, raw = app_do(command, ["--id", session, "--confirmed", "true"])
        return code, raw

    def terminals_of(self, session):
        """The terminal records labelled with the session's tab or space, finished
        ones too; None when hc cannot say."""
        label = "herdr.tab" if is_tab(session) else "herdr.space"
        code, data, _ = hc(["ls", "--all", "--json", "--label", f"{label}={session}"],
                           timeout=10)
        if code != 0 or not isinstance(data, dict):
            return None
        return data.get("terminals", [])

    def remove_terminals(self, session):
        """End and remove each terminal labelled with the session -> (code, raw) of
        the first failure."""
        terms = self.terminals_of(session)
        if terms is None:
            return 1, "hc did not answer"
        for term in terms:
            if term.get("finished_ms") is None:
                code, raw = end_terminal(term["address"])
            else:
                code, _, raw = hc(["rm", term["address"]])
            if code != 0:
                return code, raw
        return 0, ""

    def discard(self, session, wt):
        """Close the space or tab, then remove its worktree -> (code, message). A
        tracked item has none on record: its space's worktree stands in, and
        when the space list is unreadable the worktree is kept."""
        spaces = self.spaces()
        if not wt:
            wt = self.checkout_of(spaces, session)
        code, raw = self.close(session)
        # A closed tab is checked against the list too, whatever close said.
        if code != 0 or is_tab(session):
            gone = self.gone(session, TAB_GONE_TRIES if is_tab(session) else 1)
            if gone is None:
                return code or 1, "herdr-core did not answer: its worktree is kept"
            if not gone:
                # Still open: its worktree is still in use.
                return code or 1, raw or "still open: its worktree is kept"
            code, raw = 0, ""
        if not wt and spaces is None:
            spaces = self.spaces()
            if spaces is None:
                return 1, "space closed, worktree kept: its path is unknown"
            wt = self.checkout_of(spaces, session)
        if wt and os.path.isdir(wt):
            code, out, err = sh(["git", "worktree", "remove", "--force", wt],
                                cwd=wt, timeout=180)
            raw = err or out
        return code, raw

    def gone(self, session, tries):
        """True once the session is no longer open, False while it still is after
        `tries` looks, None when that cannot be read. A closed tab can linger in the
        list a moment."""
        window = window_open()
        for attempt in range(tries):
            is_open = self.is_open(session, window)
            if is_open is None:
                return None
            if not is_open:
                return True
            if attempt < tries - 1:
                time.sleep(0.5)
        return False

    def is_open(self, session, window):
        """Whether the session is open: listed by herdr-app when there is a window,
        else labelled on a terminal that still runs. None when that cannot be read."""
        if not window:
            terms = self.terminals_of(session)
            if terms is None:
                return None
            return any(t.get("finished_ms") is None for t in terms)
        spaces = self.spaces()
        return None if spaces is None else session in open_ids(spaces)

    def checkout_of(self, spaces, session):
        """The worktree path of a space, or None."""
        return next((s["path"] for s in self.sessions(spaces) or []
                     if s["id"] == session), None)

    def spawn(self, key_, path, wt, title, model):
        """A worker's tab in the Octopilot space, else a space of its own."""
        if worker_host() == "tab":
            sp = octopilot_space()
            if sp:
                return self.spawn_tab(sp, key_, path, wt, title, model)
            return add_note(
                self.spawn_space(key_, path, wt, title, model),
                "no Octopilot space open; the worker gets a space of its own")
        return self.spawn_space(key_, path, wt, title, model)

    def spawn_command(self, model, session=None, resume=None, cont=False, key_=None,
                      epic=None):
        """The argv of a worker's terminal: a named claude on this octopilot. session
        starts it under that id; resume or cont restores one. key_ is the item's
        OCTOPILOT_KEY; epic is an epic chat's OCTOPILOT_EPIC (a chat never gets a key)."""
        if session and (resume or cont):
            # claude refuses --session-id with --resume or --continue.
            raise ValueError("session cannot be combined with resume or cont")
        # The terminal inherits herdr-core's login environment, not this one,
        # so the octopilot settings the worker needs travel in its argv.
        env = ["OCTOPILOT_BACKEND=hc", f"OCTOPILOT_DIR={OCTOPILOT_DIR}",
               f"OCTOPILOT_STATE_DIR={os.path.dirname(STATE_FILE)}"]
        if key_:
            env.append(f"OCTOPILOT_KEY={key_}")
        if epic:
            env.append(f"OCTOPILOT_EPIC={epic}")
        # A worktree's octopilot replaces the installed plugin through
        # --settings: --plugin-dir would load a second copy, and the installed
        # one wins.
        settings = plugin_settings()
        plugin = ["--settings", settings] if settings else []
        ids = (["--session-id", session] if session else []) \
            + (["--resume", resume] if resume else []) \
            + (["--continue"] if cont else [])
        return (["env"] + env + ["claude"] + plugin + ids
                + (["--model", model] if model else []))

    def spawn_space(self, key_, path, wt, title, model, name=None, resume=None,
                    cont=False):
        """A space on the worktree, its first terminal running a named claude.
        resume or cont restores a conversation instead of starting a new one. The
        ids are ours: the terminal opens the space and its tab, window or none."""
        session = None if resume or cont else str(uuid.uuid4())
        name = name or agent_name(key_)
        sp, tab = f"sp{uuid.uuid4().hex}", f"tb{uuid.uuid4().hex}"
        argv = self.spawn_command(model, session=session, resume=resume, cont=cont,
                                  key_=key_)
        term = hc_start(argv, wt, {"herdr.space": sp, "herdr.tab": tab,
                                   "octopilot.agent": name}, keep=True)
        if window_open():
            code, _, raw = app_do("space.rename", ["--id", sp, "--name", title])
            if code != 0:
                print(f"note: space {sp} not renamed: {raw}")
        warning = self.start_agent(term, wt, path, name, f"space {sp}")
        return self.host_of(sp, name, wt, warning, session or resume)

    def spawn_tab(self, sp, key_, path, wt, title, model, name=None, resume=None,
                  cont=False):
        """A tab of the Octopilot space on the worktree, its terminal running a
        named claude. The ids are ours: the terminal opens the tab, window or none.
        A reserved tab name gets the agent's name after it.
        resume or cont restores a conversation instead of starting a new one."""
        name = name or agent_name(key_)
        session = None if resume or cont else str(uuid.uuid4())
        tab = f"tb{uuid.uuid4().hex}"
        argv = self.spawn_command(model, session=session, resume=resume, cont=cont,
                                  key_=key_)
        term = hc_start(argv, wt, {"herdr.space": sp, "herdr.tab": tab,
                                   "octopilot.agent": name}, keep=True)
        if window_open():
            code, _, raw = app_do_listed("tab.rename", ["--id", tab, "--name",
                                                        tab_label(title, name)])
            if code != 0:
                print(f"note: tab {tab} not renamed: {raw}")
            if SETTLE_WORKER_TABS:
                # A tab the rename gave up on is not listed either: settle once, no retry.
                settle = app_do_listed if code == 0 else app_do
                code, _, raw = settle("tab.settle", ["--id", tab])
                if code != 0:
                    print(f"note: tab {tab} not settled: {raw}")
        warning = self.start_agent(term, wt, path, name, f"tab {tab}")
        host = self.host_of(tab, name, wt, warning, session or resume)
        host["space"] = sp
        return host

    def respawn_tab(self, sp, tab, key_, path, wt, model, name=None, resume=None,
                    cont=False):
        """A named claude started in a tab that already exists, beside its shells: the
        tab keeps its name and place. resume or cont restores a conversation instead
        of starting a new one. The terminal joins the tab through its labels."""
        name = name or agent_name(key_)
        session = None if resume or cont else str(uuid.uuid4())
        argv = self.spawn_command(model, session=session, resume=resume, cont=cont,
                                  key_=key_)
        term = hc_start(argv, wt, {"herdr.space": sp, "herdr.tab": tab,
                                   "octopilot.agent": name}, keep=True)
        warning = self.start_agent(term, wt, path, name, f"tab {tab}")
        host = self.host_of(tab, name, wt, warning, session or resume)
        host["space"] = sp
        return host

    def start_agent(self, term, wt, path, name, where):
        """Answer the trust dialog of the named agent in term and wait for it to
        settle -> the warning when it is blocked, else None. The terminal carries
        its octopilot.agent label from its start. where names the host in messages."""
        # claude draws its trust dialog a moment after it starts: keep looking
        # for it for a while, then wait for the agent to settle.
        for _ in range(30):
            if accept_trust(self, term, wt, path):
                break
            if self.status(term) in ("idle", "blocked"):
                break
            time.sleep(1)
        self.wait_idle(term)
        if self.status(term) == "blocked":
            return (f"agent {name} is blocked at startup; check {where} "
                    "before sending it a prompt")
        return None

    def host_of(self, session, name, wt, warning, claude_session=None):
        """The host a spawn returns: the session, its agent, checkout and the
        claude session id it was started under."""
        host = {"backend": self.name, "session": session, "agent": name,
                "worktree": wt}
        if claude_session:
            host["claude_session"] = claude_session
        if warning:
            host["warning"] = warning
        return host


# Looks at herdr-app's list for a closed tab, half a second apart.
TAB_GONE_TRIES = 5


def open_ids(spaces):
    """Every space and tab id the core document lists, settled tabs included."""
    return ({sp.get("id") for sp in spaces}
            | {t.get("id") for sp in spaces for t in sp.get("tabs", [])})


HERDR = HerdrBackend()
HC = HcBackend()
# Both are listed on every scan; a session id belongs to exactly one of them.
BACKENDS = {"herdr": HERDR, "hc": HC}
# Every label a discard is logged under, so a failed removal is recognised.
REMOVE_LABELS = (HERDR.remove_label, HC.remove_label, "herdr tab remove",
                 "herdr-app tab remove")


def backend_for(session):
    """The backend a session id belongs to, or None."""
    if HERDR_WS.match(session or "") or HERDR_TAB.match(session or ""):
        return HERDR
    if HC_SPACE.match(session or "") or HC_TAB.match(session or ""):
        return HC
    return None


def is_tab(session):
    """True for a worker's tab id, not for a whole workspace or space."""
    return bool(HERDR_TAB.match(session or "") or HC_TAB.match(session or ""))


def short_noun(session):
    """What a detach or park leaves open, short: a tab, else the workspace."""
    return "tab" if is_tab(session) else "workspace"


def host_noun(backend, session):
    """What the session's host is called in messages: a tab for a tab id."""
    if HC_TAB.match(session or ""):
        return "herdr-app tab"
    if HERDR_TAB.match(session or ""):
        return "herdr tab"
    return backend.noun


def remove_label_for(backend, session):
    """The command a discard of the session is logged under, by its host."""
    if HC_TAB.match(session or ""):
        return "herdr-app tab remove"
    if HERDR_TAB.match(session or ""):
        return "herdr tab remove"
    return backend.remove_label


def spawn_backend():
    backend = BACKENDS.get(OCTOPILOT_BACKEND)
    if backend is None:
        raise SystemExit(f"OCTOPILOT_BACKEND must be herdr or hc, not "
                         f"{OCTOPILOT_BACKEND!r}")
    return backend


def own_labels(agent):
    """The labels of this process's terminal running agent, or None: only a
    terminal is_own() takes, as open-gui.sh's is_mine."""
    code, data, _ = hc(["ls", "--json", "--label", f"octopilot.agent={agent}"],
                       timeout=10)
    for t in (data or {}).get("terminals", []) if code == 0 else []:
        code, info, _ = hc(["get", t["address"], "--json"], timeout=10)
        if code != 0 or not isinstance(info, dict):
            continue
        labels = info.get("labels") or {}
        if is_own(labels):
            return labels
    return None


def octopilot_space(spaces=None):
    """The GUI's Octopilot space: that of the headless, code agent or prompter (herdr.space,
    else octopilot.space once parked), when this computer lists it (spaces: HC.spaces(), if the
    caller has it). None when none is found."""
    local = {s.get("id") for s in (HC.spaces() if spaces is None else spaces) or []}
    for label in (HEADLESS_AGENT, CODE_AGENT, PROMPTER_AGENT):
        labels = own_labels(label) or {}
        space = labels.get("herdr.space") or labels.get("octopilot.space")
        if space in local:
            return space
    return None


def octopilot_closed():
    """True when this checkout's headless runs here but its Octopilot space is
    gone: the space was closed, and octopilot with it. False when herdr-app does
    not answer, so nothing is taken for closed."""
    if OCTOPILOT_BACKEND != "hc" or HC.spaces() is None:
        return False
    return own_labels(HEADLESS_AGENT) is not None and octopilot_space() is None


def octopilot_reopened():
    """True when herdr-app answers and the Octopilot space is listed again. False
    when it does not answer, so a flap is not taken for the space back."""
    return HC.spaces() is not None and octopilot_space() is not None


def octopilot_workspace():
    """The TUI's Octopilot workspace (labelled as herdr/open.sh does), else the
    one the prompter runs in. None when neither is found."""
    for w in HERDR.workspaces() or []:
        if w.get("label") == OCTOPILOT_LABEL:
            return w.get("workspace_id")
    code, data, _ = herdr(["agent", "get", PROMPTER_AGENT])
    if code != 0:
        return None
    return (((data or {}).get("result") or {}).get("agent") or {}).get("workspace_id")


def layout_plan(state):
    """layout.json with the live facts the finisher needs (CONTRACT.md, Pieces).
    -> (plan, None), or (None, error) when there is no layout or herdr-core is silent."""
    try:
        with open(LAYOUT_FILE) as fh:
            layout = json.load(fh)
    except (OSError, ValueError):
        return None, f"no layout at {LAYOUT_FILE}: run herdr/open-gui.sh first"
    if not isinstance(layout, dict):
        return None, f"{LAYOUT_FILE} is not a JSON object"
    spaces = HC.spaces()
    if spaces is None:
        return None, "herdr-core did not answer: nothing planned"
    space_id = octopilot_space(spaces)
    space = next((s for s in spaces if s.get("id") == space_id), None)
    found = {"headless": HC.find(HEADLESS_AGENT), "prompter": HC.find(PROMPTER_AGENT),
             "code": HC.find(CODE_AGENT)}
    terminals = {k: v[len(HC.prefix):] if v else None for k, v in found.items()}
    labels = {k: (terminal_info(a) or {}).get("labels") or {}
              for k, a in terminals.items() if a}
    # terminal.park keeps a parked terminal's herdr.tab label, so the tab may be gone:
    # it is planned only while the space still lists it.
    tab_ids = {t.get("id") for t in (space or {}).get("tabs", [])}
    code_tab = labels.get("code", {}).get("herdr.tab")
    engine_tab = labels.get("headless", {}).get("herdr.tab")
    code_tab = code_tab if code_tab in tab_ids else None
    engine_tab = engine_tab if engine_tab in tab_ids else None
    items = state.get("items", {})
    workers = []
    for tab in (space or {}).get("tabs", []):
        agent = None
        for term in tab["terminals"]:
            info = terminal_info(term["terminal"]) or {}
            own = info.get("labels") or {}
            name = own.get("octopilot.agent")
            if name and not own.get("octopilot.dir") \
                    and name not in (HEADLESS_AGENT, PROMPTER_AGENT, CODE_AGENT) \
                    and not name.startswith(CHAT_PREFIX):
                agent = name
                break
        if not agent:
            continue
        key = next((k for k, it in items.items() if it.get("session") == tab["id"]), None)
        label = agent
        if key:
            who = items[key].get("agent") or agent_name(key)
            label = tab_label(items[key].get("title") or who, who)
        workers.append({"tab": tab["id"], "name": tab["name"], "agent": agent,
                        "label": label})
    pending = None
    try:
        with open(LAYOUT_PENDING_FILE) as fh:
            pending = json.load(fh)
    except (OSError, ValueError):
        pass
    return {**layout, "live_space": space_id, "pending": bool((space or {}).get("pending")),
            "terminals": terminals, "code_tab": code_tab, "engine_tab": engine_tab,
            "worker_tabs": workers,
            "settle_worker_tabs": SETTLE_WORKER_TABS, "layout_pending": pending}, None


def worker_host():
    """Where worker sessions open, read at use: "tab" or "space"."""
    host = os.environ.get("WORKER_HOST", "tab")
    if host not in ("tab", "space"):
        raise SystemExit(f"WORKER_HOST must be tab or space, not {host!r}")
    return host


# The launcher's tab titles: keep in step with MAIN_TAB, CODE_TAB, ENGINE_TAB in herdr/open*.sh.
LAUNCHER_TAB_TITLES = ("OCTOPILOT", "engine", "Octopilot (code changes)")


def tab_label(title, name):
    """A worker tab's label: its spawn title, with the agent's name after it when
    the title is a launcher tab's (case-insensitively)."""
    if title.lower() in {t.lower() for t in LAUNCHER_TAB_TITLES}:
        return f"{title} ({name})"
    return title


def add_note(host, note):
    """The host with note: what the spawn did instead of what was asked, not a
    startup problem, so it never holds back the first prompt."""
    host["note"] = note
    return host


def split_address(address):
    """-> (backend, target) for "hc:t7" or "herdr:<agent>". A bare name belongs
    to the spawn backend: under hc, the terminal labelled with it."""
    for backend in (HC, HERDR):
        if address.startswith(backend.prefix):
            return backend, address[len(backend.prefix):]
    if OCTOPILOT_BACKEND == "hc":
        found = HC.find(address)
        return HC, found[len(HC.prefix):] if found else address
    return HERDR, address


def all_sessions():
    """-> (sessions, answered backend names, open session ids). A session missing
    from a listing counts as closed only when its own backend answered."""
    rows, answered, ids = [], set(), set()
    for name, (r, ok, open_ids) in gather(lambda b: (b.name, b.listing())):
        rows += r
        ids |= open_ids
        if ok:
            answered.add(name)
    return rows, answered, ids


def listed(answered, session):
    """Whether the backend holding session answered the listing."""
    backend = backend_for(session)
    return backend is not None and backend.name in answered


def all_live():
    out = {}
    for live in gather(lambda b: b.live()):
        out.update(live)
    return out


def all_agents():
    return [a for backend in BACKENDS.values() for a in backend.agents()]


def parked_agent(it, session, open_ws, agents):
    """The herdr-app terminal named for the item's agent that no open tab holds:
    herdr-app parked it, its claude still runs. agents() is HC.agents(). Else None."""
    if backend_for(session) is not HC or not it.get("agent"):
        return None
    return next((a for a in agents() if a.get("agent") == it["agent"]
                 and not (set(a.get("ids") or []) & open_ws)), None)


def kill_parked(it, sess):
    """hc kill of the item's parked terminal, its claude runs in no tab. None when
    there is none, else (pane, code, raw)."""
    # Without HC's answer every labelled terminal would look parked.
    _, answered, open_ws = all_sessions()[:3]
    if backend_for(sess) is not HC or HC.name not in answered:
        return None
    parked = parked_agent(it, sess, open_ws, HC.agents)
    if not parked:
        return None
    code, _, raw = hc(["kill", parked["pane"]])
    return parked["pane"], code, raw


def session_age(s, live):
    """Seconds since the session did anything: the last commit on the
    worktree's branch stands in."""
    code, out, _ = sh(["git", "log", "-1", "--format=%ct"], cwd=s.get("path"))
    if code == 0 and out.isdigit():
        return int(time.time()) - int(out)
    return 0


def address_of(it):
    backend = backend_for(it.get("session"))
    target = backend.target(it) if backend else None
    return f"{backend.prefix}{target}" if target else None


def send_to(address, text):
    """-> (ok, error code or message)."""
    backend, target = split_address(address)
    return backend.send(target, text)


def sid(session_id):
    return (session_id or "")[:8]


# ------------------------------------------------------------------ registry

def resolve_repo(path):
    info = gh_json(["repo", "view", "--json", "nameWithOwner,defaultBranchRef"],
                   cwd=path)
    if not info:
        return None
    slug = info.get("nameWithOwner")
    default = (info.get("defaultBranchRef") or {}).get("name") or "main"
    # Ask origin, not the local ref: a deleted develop can leave its ref behind.
    code, _, _ = sh(["git", "ls-remote", "--exit-code", "--heads", "origin",
                     "develop"], cwd=path)
    if code not in (0, 2):
        # Origin unreachable (2 is "no develop"): the local ref is the best guess.
        code, _, _ = sh(["git", "rev-parse", "--verify", "--quiet",
                         "refs/remotes/origin/develop"], cwd=path)
    base = "develop" if code == 0 else default
    return slug, base


NEW_IGNORED = []


def is_clone(path):
    """A real `.git` directory: a worktree's `.git` is a file, so worktrees are skipped."""
    return os.path.isdir(os.path.join(path, ".git"))


def home_path(entry):
    """The clone folder a HOME_REPOS entry names, or None when it is a slug.
    Only a path (`/` or `~`) is a folder: a slug may be a directory under the cwd."""
    if entry.startswith(("/", "~")):
        return os.path.abspath(os.path.expanduser(entry))
    return None


def home_owners(reg):
    """Clone path -> slug, for the registry's clones and the home folders that
    resolved to them (a loser of a CLONE_PREFER clash too). A HOME_REPOS symlink
    to one of them is found by its realpath."""
    owner = {}
    for slug, v in reg.items():
        for path in [v["path"], *v.get("folders", [])]:
            owner[path] = slug
    for path, slug in list(owner.items()):
        owner.setdefault(os.path.realpath(path), slug)
    return owner


def home_slug_of(owner, path):
    return owner.get(path) or owner.get(os.path.realpath(path))


def home_slugs(reg):
    """The GitHub slugs HOME_REPOS names: every reader goes through here. A slug
    is taken as given; a folder is the slug it resolved to, so a folder that is
    not a registered clone adds nothing (home_skipped says why)."""
    owner = home_owners(reg)
    slugs = []
    for entry in HOME_REPOS:
        path = home_path(entry)
        slug = entry if path is None else home_slug_of(owner, path)
        if slug and slug not in slugs:
            slugs.append(slug)
    return slugs


def home_skipped(reg):
    """A note for each HOME_REPOS folder that is not a registered clone."""
    owner = home_owners(reg)
    notes = []
    for entry in HOME_REPOS:
        path = home_path(entry)
        if path is None or home_slug_of(owner, path):
            continue
        if not is_clone(path):
            notes.append(f"HOME_REPOS {entry}: not a git clone, skipped")
        else:
            notes.append(f"HOME_REPOS {entry}: no GitHub slug resolved, skipped")
    return notes


def clone_dirs():
    """Git clones directly under each CLONE_ROOTS folder (see is_clone).

    A symlink to a clone that is already listed is the same clone: it is
    dropped, or `gh repo view` would re-probe it on every tick."""
    found = []
    for root in CLONE_ROOTS:
        root = os.path.expanduser(root)
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for n in names:
            p = os.path.join(root, n)
            if is_clone(p):
                found.append(p)
    keep, seen = set(), set()
    # Real directories first, so the symlink is the one dropped.
    for p in sorted(found, key=os.path.islink):
        real = os.path.realpath(p)
        if real not in seen:
            seen.add(real)
            keep.add(p)
    return [p for p in found if p in keep]


def build_registry(old, refresh=False, old_ignored=None):
    """slug -> {path, base}, from the clones on disk and the folders HOME_REPOS
    names. Folders are listed under "folders" (see home_owners), and one that
    HOME_REPOS drops leaves the registry. Unresolvable folders are memoised;
    `refresh` clears the memo. A CLONE_PREFER clone wins a slug clash.
    """
    homes = {p for p in map(home_path, HOME_REPOS) if p}
    dirs = clone_dirs()
    reg = {} if refresh else dict(old)
    for slug, v in list(reg.items()):
        if v["path"] in v.get("folders", []) and v["path"] not in homes \
                and v["path"] not in dirs:
            del reg[slug]
            continue
        folders = [f for f in v.get("folders", []) if f in homes]
        if folders:
            v["folders"] = folders
        else:
            v.pop("folders", None)
    known = set(home_owners(reg))
    memo = set() if refresh else set(old_ignored or [])
    dirs_real = {os.path.realpath(d) for d in dirs}
    extra = sorted(p for p in homes if p not in dirs and is_clone(p)
                   and os.path.realpath(p) not in dirs_real)
    todo = [p for p in dirs + extra if p not in known and p not in memo]
    if todo:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for p, res in zip(todo, ex.map(resolve_repo, todo)):
                if not res:
                    NEW_IGNORED.append(p)
                    continue
                slug, base = res
                cur = reg.get(slug)
                if cur and (cur["path"].rstrip("/") in CLONE_PREFER
                            or (p.rstrip("/") not in CLONE_PREFER
                                and cur["path"] < p)):
                    if p in homes:
                        cur["folders"] = [*cur.get("folders", []), p]
                    continue
                folders = list(cur.get("folders", [])) if cur else []
                if p in homes:
                    folders.append(p)
                reg[slug] = {"path": p, "base": base}
                if folders:
                    reg[slug]["folders"] = folders
    return reg


def registry_base(state, slug, strict=True):
    """slug's registry base, re-resolved after a fetch --prune when origin no longer
    has it. The caller saves state; a base still missing raises SystemExit when
    strict, else the stored base is returned."""
    r = state.get("registry", {}).get(slug)
    if not r:
        return "main"
    base, path = r["base"], r["path"]
    if sh(["git", "rev-parse", "--verify", "--quiet",
           f"refs/remotes/origin/{base}"], cwd=path)[0] == 0:
        return base
    sh(["git", "fetch", "--prune", "origin"], cwd=path, timeout=180)
    res = resolve_repo(path)
    fresh = res[1] if res else None
    if not fresh or sh(["git", "rev-parse", "--verify", "--quiet",
                        f"refs/remotes/origin/{fresh}"], cwd=path)[0] != 0:
        if strict:
            raise SystemExit(f"{slug}: origin/{base} is gone and no base resolves "
                             f"in {path} -- check the clone's remote")
        return base
    r["base"] = fresh
    print(f"registry: {slug} base {base} -> {fresh} (origin/{base} is gone)",
          file=sys.stderr)
    return fresh


# ----------------------------------------------------------------- discovery

PR_FIELDS = ("number,headRefName,headRefOid,state,isDraft,baseRefName,"
             "author,assignees,url,title,mergedAt")


def home_prs(slug):
    """The open PRs of a home repo, or None when gh failed."""
    rows = gh_json(["pr", "list", "-R", slug, "--state", "open", "--limit", "50",
                    "--json", PR_FIELDS + ",closingIssuesReferences"], default=None)
    if rows is None:
        return None
    for r in rows:
        r["repo"] = slug
    return rows


def closed_issue_keys(pr):
    """The issue keys a PR row closes, from its closingIssuesReferences."""
    out = []
    for ref in pr.get("closingIssuesReferences") or []:
        repo = ref.get("repository") or {}
        out.append(f"{(repo.get('owner') or {}).get('login')}/{repo.get('name')}"
                   f"!{ref.get('number')}")
    return out


def stack_prs(slug):
    """The open PRs of a repo, or None when gh failed (scan then keeps its last answer)."""
    return gh_json(["pr", "list", "-R", slug, "--state", "open", "--limit", "200",
                    "--json", PR_FIELDS], default=None)


def branch_pr(slug, branch):
    """The PR on a branch, open or not, or None. --state all: a PR opened and
    merged between two ticks must still be found, or its session lingers as WORKING."""
    got = gh_json(["pr", "list", "-R", slug, "--state", "all", "--head", branch,
                   "--json", PR_FIELDS], default=[]) or []
    return got[0] if got else None


def owners(reg):
    """The GitHub owners of the cloned repos and HOME_REPOS: the default scope."""
    return sorted({slug.partition("/")[0] for slug in [*reg, *home_slugs(reg)]})


def pr_scope(reg):
    """The owners each PR search runs for; ["*"] is the whole account, and nothing
    derived means no search at all."""
    scope = PR_OWNERS or owners(reg)
    return ["*"] if "*" in scope else sorted(set(scope))


def search_prs(me, *query_flags):
    """The PRs a search finds, or None when gh failed."""
    rows = gh_json(["search", "prs", *query_flags, "--state", "open",
                    "--archived=false", "--limit",
                    "60", "--json",
                    "number,repository,title,author,assignees,url,isDraft"],
                   default=None)
    if rows is None:
        return None
    for r in rows:
        r["repo"] = (r.get("repository") or {}).get("nameWithOwner")
    return [r for r in rows if r.get("repo")]


def merge_prs(*lists):
    """The rows of several searches, once per repo and number."""
    merged = {}
    for rows in lists:
        for r in rows or []:
            merged.setdefault((r["repo"], r["number"]), r)
    return list(merged.values())


def cutoff():
    import datetime
    d = datetime.date.today() - datetime.timedelta(days=ISSUE_MAX_AGE_DAYS)
    return d.isoformat()


def home_issues(slug, me):
    """The open issues of a home repo that are mine, or None if either list failed."""
    out = {}
    fresh = f"updated:>={cutoff()}"
    for args in (["--assignee", me, "--search", fresh],
                 ["--author", me, "--search", f"no:assignee {fresh}"]):
        rows = gh_json(["issue", "list", "-R", slug, "--state", "open",
                        "--limit", "50", "--json", "number,title,url"] + args,
                       default=None)
        if rows is None:
            return None
        for r in rows:
            r["repo"] = slug
            out[r["number"]] = r
    return list(out.values())


def org_issues(me, orgs):
    """The issues of the orgs that are mine, or None if any org's search failed."""
    rows = []
    for org in orgs:
        got = gh_json(["search", "issues", "--assignee", me, "--state", "open",
                       "--owner", org, "--archived=false",
                       "--updated", f">={cutoff()}",
                       "--limit", "60", "--json",
                       "number,repository,title,url"], default=None)
        if got is None:
            return None
        for r in got:
            r["repo"] = (r.get("repository") or {}).get("nameWithOwner")
        rows += [r for r in got if r.get("repo")]
    return rows


def open_heads(slug):
    """The head branches of the open PRs of a repo, or None when gh failed."""
    rows = gh_json(["pr", "list", "-R", slug, "--state", "open", "--limit",
                    "100", "--json", "headRefName"], default=None)
    return None if rows is None else [r["headRefName"] for r in rows]


# The fields `gh pr view --json` reads for a detail, as pr_detail asks for them.
PR_VIEW_FIELDS = ("number,state,mergedAt,headRefOid,headRefName,baseRefName,"
                  "statusCheckRollup,isDraft,url,title,reviews,comments,"
                  "reviewRequests,reviewDecision,mergeable,mergeStateStatus")
# The batched read (pr_details): PRs per GraphQL call, and the page each list is read
# in. A PR with more than a page of a list is read by pr_detail, which reads them all.
PR_BATCH = 20
PAGE = {"reviews": 100, "comments": 100, "checks": 100, "requests": 20}
# GitHub's messages for a query it calls too large or too costly: the batch is split.
SPLIT_MARKS = re.compile(r"node limit|too large|too complex|timed? ?out|something went wrong",
                         re.I)
# The reset of each refused batch, for github_record (so no probe is made that scan).
GH_RESETS = []
PR_BATCH_FIELDS = (
    "number state mergedAt headRefOid headRefName baseRefName isDraft url title "
    "reviewDecision mergeable mergeStateStatus "
    "commits(last: 1) { nodes { commit { statusCheckRollup { "
    f"contexts(first: {PAGE['checks']}) {{ totalCount nodes {{ __typename "
    "... on CheckRun { name status conclusion } ... on StatusContext { context state } } } } } } } "
    f"reviews(last: {PAGE['reviews']}) {{ totalCount nodes {{ author {{ login }} state "
    "submittedAt body commit { oid } } } "
    f"comments(last: {PAGE['comments']}) {{ totalCount nodes {{ author {{ login }} body "
    "createdAt } } "
    f"reviewRequests(first: {PAGE['requests']}) {{ totalCount nodes {{ requestedReviewer "
    "{ __typename ... on User { login } ... on Team { name slug } ... on Bot { login } } } }")


def slim_checks(d):
    """checks_of reads only a check's conclusion or state: the rest is cache bulk."""
    if d:
        d["statusCheckRollup"] = [{k: c[k] for k in ("conclusion", "state") if k in c}
                                  for c in d.get("statusCheckRollup") or []]
    return d


def pr_detail(slug, number):
    d = gh_json(["pr", "view", str(number), "-R", slug, "--json", PR_VIEW_FIELDS],
                default=None)
    return slim_checks(d)


def batch_query(pairs):
    """The GraphQL query reading pairs, a list of (slug, number): one repository alias
    r<n> per slug, one pullRequest alias p<i> per pair (i is its index in pairs)."""
    by_slug = {}
    for i, (slug, number) in enumerate(pairs):
        by_slug.setdefault(slug, []).append((i, number))
    repos = []
    for n, (slug, prs) in enumerate(by_slug.items()):
        owner, _, name = slug.partition("/")
        prs_text = " ".join(f"p{i}: pullRequest(number: {number}) {{ {PR_BATCH_FIELDS} }}"
                            for i, number in prs)
        repos.append(f"r{n}: repository(owner: {json.dumps(owner)}, "
                     f"name: {json.dumps(name)}) {{ {prs_text} }}")
    return "query { " + " ".join(repos) + " rateLimit { cost remaining resetAt } }"


def _rollup(node):
    """The head commit's statusCheckRollup of a batch node, or {}."""
    commits = (node.get("commits") or {}).get("nodes") or []
    if not commits:
        return {}
    return (commits[0].get("commit") or {}).get("statusCheckRollup") or {}


def flatten_pr(node):
    """A batch node in the shape of `gh pr view --json`, its checks slimmed as pr_detail
    slims them."""
    d = {k: node.get(k) for k in ("number", "state", "mergedAt", "headRefOid",
                                  "headRefName", "baseRefName", "isDraft", "url", "title",
                                  "reviewDecision", "mergeable", "mergeStateStatus")}
    d["statusCheckRollup"] = [c for c in (_rollup(node).get("contexts") or {})
                              .get("nodes") or [] if c]
    d["reviews"] = (node.get("reviews") or {}).get("nodes") or []
    d["comments"] = (node.get("comments") or {}).get("nodes") or []
    requests = []
    for r in (node.get("reviewRequests") or {}).get("nodes") or []:
        reviewer = (r or {}).get("requestedReviewer") or {}
        if reviewer:
            requests.append({k: reviewer[k] for k in ("__typename", "login", "name", "slug")
                             if k in reviewer})
    d["reviewRequests"] = requests
    return slim_checks(d)


def cut_list(node):
    """Whether one of the node's lists is past its page, so the page would hide some."""
    lists = [(node.get("reviews"), PAGE["reviews"]), (node.get("comments"), PAGE["comments"]),
             (node.get("reviewRequests"), PAGE["requests"]),
             (_rollup(node).get("contexts"), PAGE["checks"])]
    return any((conn or {}).get("totalCount", 0) > size for conn, size in lists)


def header_fields(out):
    """The headers of a `gh api -i` answer, lower-cased, without the status line."""
    fields = {}
    for line in out.replace("\r\n", "\n").partition("\n\n")[0].splitlines()[1:]:
        name, _, value = line.partition(":")
        fields[name.strip().lower()] = value.strip()
    return fields


def pr_batches(ex, pairs):
    """{pair: future} for pairs: each PR_BATCH PRs read by one job of ex (read_batch).
    The jobs share a stop flag, so a refusal leaves the batches not yet started unread."""
    stop = threading.Event()
    futures = {}
    pairs = list(dict.fromkeys(pairs))
    for i in range(0, len(pairs), PR_BATCH):
        chunk = pairs[i:i + PR_BATCH]
        job = ex.submit(read_batch, chunk, stop)
        for pair in chunk:
            futures[pair] = _Pick(job, pair)
    return futures


def read_batch(pairs, stop):
    """{pair: detail or None} for one batch. An answer of a shape nobody expected leaves
    its PRs unread, so it cannot break the scan."""
    if stop.is_set():
        return {pair: None for pair in pairs}
    try:
        return _batch_answer(pairs, stop)
    except Exception as e:
        GH_FAILS.append(f"GraphQL: unexpected answer ({type(e).__name__}: {e})"[:200])
        return {pair: None for pair in pairs}


def _batch_answer(pairs, stop):
    """read_batch's one GraphQL call. A call GitHub calls too large is split in two; a
    refused one sets `stop`, and the batches that start after that answer nothing."""
    code, out, err = sh(["gh", "api", "-i", "graphql", "-f", f"query={batch_query(pairs)}"])
    fields = header_fields(out)
    reset = fields.get("x-ratelimit-reset") or ""
    if fields.get("x-ratelimit-remaining") == "0" and reset.isdigit():
        GH_RESETS.append(int(reset))
    try:
        doc = json.loads(out.replace("\r\n", "\n").partition("\n\n")[2])
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        GH_FAILS.append(gh_failure(err))
        return {pair: None for pair in pairs}
    errors = doc.get("errors") or []
    messages = [e.get("message") or "" for e in errors]
    data = doc.get("data")
    # A refusal is an answer with no data, or errors that say the limit is spent.
    refused = any(e.get("type") == "RATE_LIMITED" for e in errors) or (
        data is None and (fields.get("x-ratelimit-remaining") == "0"
                          or any(RATE_LIMIT.search(m) for m in messages)))
    if refused:
        GH_FAILS.append("GraphQL: API rate limit already exceeded")
        stop.set()
        return {pair: None for pair in pairs}
    if len(pairs) > 1 and any(SPLIT_MARKS.search(m) for m in messages):
        half = len(pairs) // 2
        return {**read_batch(pairs[:half], stop), **read_batch(pairs[half:], stop)}
    data = data or {}
    alias = {slug: f"r{n}" for n, slug in enumerate(dict.fromkeys(s for s, _ in pairs))}
    out = {}
    for i, (slug, number) in enumerate(pairs):
        # An error on the repository, or on this PR's alias, fails this PR alone.
        mine = [e for e in errors if not e.get("path")
                or (e["path"][0] == alias[slug]
                    and (len(e["path"]) == 1 or e["path"][1] == f"p{i}"))]
        node = (data.get(alias[slug]) or {}).get(f"p{i}")
        if node is None or mine:
            why = (mine[0].get("message") if mine else None) or "no answer"
            GH_FAILS.append(f"{slug}#{number}: {why}"[:200])
            out[(slug, number)] = None
        elif cut_list(node):
            out[(slug, number)] = pr_detail(slug, number)
        else:
            out[(slug, number)] = flatten_pr(node)
    return out


class _Pick:
    """One pair's answer from its batch's future, read the way answer() reads a future."""

    def __init__(self, job, pair):
        self.job, self.pair = job, pair

    def result(self):
        return self.job.result().get(self.pair)


def last_own_review(detail, me):
    """Commit the user's latest submitted review was made at, or None.

    GitHub keeps the commit of every review, so this survives a detach or a
    lost state.json. A thread reply is an empty COMMENTED review at the head
    commit; counting it would skip commits nobody reviewed."""
    own = [r for r in (detail or {}).get("reviews") or []
           if (r.get("author") or {}).get("login") == me
           and r.get("submittedAt")
           and (r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
                or (r.get("state") == "COMMENTED"
                    and (r.get("body") or "").strip()))]
    if not own:
        return None
    last = max(own, key=lambda r: r["submittedAt"])
    return (last.get("commit") or {}).get("oid") or None


def review_requested(detail, me):
    """Whether `me` is asked to review the PR in `detail` now: a draft PR's request
    waits until it is ready."""
    return asks_me(detail, me) and not detail.get("isDraft")


def asks_me(detail, me):
    """Whether `me` has a review request pending on the PR in `detail`, draft or not."""
    return me in [(r.get("login") or r.get("name"))
                  for r in (detail or {}).get("reviewRequests") or []]


def review_asked(detail, me):
    """Whether a review of the PR in `detail` is still asked of `me`, directly or of a
    team (a team request carries no login). Drafts do not count, as in review_requested."""
    if (detail or {}).get("isDraft"):
        return False
    return asks_me(detail, me) or any(not r.get("login")
                                      for r in (detail or {}).get("reviewRequests") or [])


def only_team_asks(detail, me):
    """Whether `me` already reviewed the PR's head and only a team is still asked."""
    head = (detail or {}).get("headRefOid")
    return bool(head) and not asks_me(detail, me) and last_own_review(detail, me) == head


def own_decision(detail, me):
    """State of `me`'s latest review with a decision on the PR in `detail`, or None: a
    thread reply is none. DISMISSED is one that no longer counts, so not an approval,
    but we did review."""
    mine = [r for r in (detail or {}).get("reviews") or []
            if (r.get("author") or {}).get("login") == me
            and r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")]
    return mine[-1].get("state") if mine else None


def moved_past_review(detail, me):
    """Whether a PR's head is past the commit `me` last reviewed it at."""
    own = last_own_review(detail, me)
    return bool(own) and not ((detail or {}).get("headRefOid") or "").startswith(own)


def own_review_after(detail, me, sha, at):
    """Whether `me` submitted a decision on commit `sha` after the epoch time `at`."""
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
    return any((r.get("author") or {}).get("login") == me
               and r.get("state") in ("APPROVED", "CHANGES_REQUESTED")
               and ((r.get("commit") or {}).get("oid") or "") == sha
               and (r.get("submittedAt") or "") > since
               for r in (detail or {}).get("reviews") or [])


def rerequested(detail, me):
    """Whether `me` is asked again for a review of a PR it already decided on.
    After our approval only with commits past it: the request alone brings
    nothing new to read."""
    decision = own_decision(detail, me)
    if not decision or not review_requested(detail, me):
        return False
    return decision != "APPROVED" or moved_past_review(detail, me)


def review_layers(it, detail_of):
    """(pr, detail) of each layer of an item, bottom up; a plain PR is its own
    one layer. detail_of(pr) is layer_detail for a tracked item."""
    prs = [layer["pr"] for layer in it["stack"]] if it.get("stack") else [it["pr"]]
    return [(pr, detail_of(pr)) for pr in prs]


def stack_heads(it, head, detail_of):
    """The head a review of the item covers: one short sha per layer, bottom up,
    joined by "+" for a stack; the plain PR's head otherwise."""
    if not it.get("stack"):
        return head
    return "+".join(((ld or {}).get("headRefOid") or "")[:7]
                    for _, ld in review_layers(it, detail_of))


def review_blocks(detail, me):
    """Reviews by others that still block: each author's latest APPROVED,
    CHANGES_REQUESTED or DISMISSED review is the one that counts for them."""
    latest = {}
    for r in sorted((detail or {}).get("reviews") or [],
                    key=lambda r: r.get("submittedAt") or ""):
        if r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[(r.get("author") or {}).get("login")] = r
    return [r for who, r in latest.items()
            if who != me and r.get("state") == "CHANGES_REQUESTED"]


def rebase_need(detail):
    """"conflict" or "behind" when GitHub says the PR needs its base merged in,
    else None. UNKNOWN is None: GitHub has not computed it yet."""
    if (detail or {}).get("mergeable") == "CONFLICTING" \
            or (detail or {}).get("mergeStateStatus") == "DIRTY":
        return "conflict"
    if (detail or {}).get("mergeStateStatus") == "BEHIND":
        return "behind"
    return None


REBASE_WHY = {"conflict": "conflicts with its base", "behind": "behind its base"}


def rebase_tried(it, head):
    """Whether a rebase prompt already went out for this head."""
    sent = (it.get("rebase") or {}).get("head") or ""
    return bool(sent) and head.startswith(sent)


def rebase_aged_out(it, agent_state, now):
    """Whether a rebase has gone silent: its agent is not running and nothing has
    come from it for AGENT_STALL_MIN. A rebase whose head never moved gets no
    STALLED row, so only this frees its slot."""
    seen = max(int((it.get("rebase") or {}).get("at") or 0),
               int(it.get("last_seen") or 0))
    return agent_state != "running" and now - seen >= AGENT_STALL_MIN * 60


def review_wait(detail, me):
    """The row note for a review `me` waits on in `detail`, or None.
    A set reviewDecision decides; without one only others' pending requests count.
    An approved PR still asked of others waits on them, named in the note.
    """
    d = detail or {}
    decision = d.get("reviewDecision")
    asked = [r for r in d.get("reviewRequests") or []
             if (r.get("login") or r.get("name")) != me]
    if decision == "REVIEW_REQUIRED":
        # Asked alone, `me` is the one who must review: not a wait.
        if not asked and d.get("reviewRequests"):
            return None
        return "waiting on review"
    if decision == "CHANGES_REQUESTED":
        # Only `me` still asking for changes: the user must act, not wait.
        return "waiting on re-review" if review_blocks(d, me) else None
    if decision == "APPROVED" and asked:
        # A team request carries its name, not a login.
        names = [r.get("login") or r.get("name") or "a team" for r in asked]
        return "waiting on review (" + ", ".join(names) + ")"
    if decision:
        return None
    return "waiting on review" if asked else None


def rereview_hours(it, head, review):
    """Hours the PR has waited on a re-review of the blocking review at `review`
    on `head`, or None before RE_REVIEW_QUIET_HOURS. The clock starts at the
    first scan that sees that pair, not when the reviewer asked."""
    wait = it.get("rereview_wait") or {}
    if (wait.get("head"), wait.get("review")) != (head, review):
        wait = it["rereview_wait"] = {"head": head, "review": review,
                                      "at": int(time.time())}
    hours = (time.time() - wait["at"]) / 3600
    return hours if hours >= RE_REVIEW_QUIET_HOURS else None


def pr_review_comments(detail):
    """REST review comments for the PR in `detail` (gh pr view has none)."""
    url = (detail or {}).get("url") or ""
    m = re.search(r"github\.com/([^/]+/[^/]+)/pull/(\d+)", url)
    if not m:
        return []
    return gh_json(["api", f"repos/{m.group(1)}/pulls/{m.group(2)}/comments"
                    "?per_page=100"], default=[]) or []


def agent_wrote(body, author, me):
    """True when octopilot's agent wrote the post. It posts with the user's
    token, so the author alone does not tell; the signature does, and only
    counts for the user's own account."""
    if AGENT_MARKER in body:
        return True
    m = AGENT_SIGNATURE.match(body.lstrip("\ufeff \t\r\n"))
    return bool(me) and author == me and bool(m) \
        and me in (m.group("acct"), m.group("owner"))


def agent_comment(c, me):
    """agent_wrote for a REST review comment. The agent's thread replies carry
    no signature, so a reply by the user's account counts too."""
    login = (c.get("user") or {}).get("login")
    return agent_wrote(c.get("body") or "", login, me) \
        or (bool(me) and login == me and bool(c.get("in_reply_to_id")))


def new_feedback(detail, since, me):
    """Reviews/comments newer than `since` that octopilot did not itself write.

    Unsigned posts by the user's account are not feedback: the agent's inline
    thread replies look like that. A hand-written comment by the user still
    counts."""
    out = []
    since = since or ""
    review_comments = None
    for r in (detail or {}).get("reviews") or []:
        when = r.get("submittedAt") or ""
        body = r.get("body") or ""
        author = (r.get("author") or {}).get("login", "?")
        # FEEDBACK_IGNORE has to cover reviews as well as comments: a CI bot
        # that reviews on every push would otherwise reset the review-round
        # counter forever and defeat MAX_REVIEW_ROUNDS.
        if when <= since or agent_wrote(body, author, me) \
                or author in FEEDBACK_IGNORE:
            continue
        state_ = r.get("state") or ""
        if state_ not in ("CHANGES_REQUESTED", "COMMENTED", "APPROVED"):
            continue
        # A reply on a review thread arrives as an empty-body COMMENTED
        # review; the agent's signature is then only in the inline comment.
        # Without this check the agent's own reply re-triggers FEEDBACK every
        # tick, forever. Review comments are fetched once per PR, lazily.
        if not body.strip() and state_ == "COMMENTED":
            if review_comments is None:
                review_comments = pr_review_comments(detail)
            mine = [c for c in review_comments
                    if (c.get("created_at") or "") == when]
            if mine and all(agent_comment(c, me) for c in mine):
                continue
        # A bare approval is "ship it", not feedback. Only an approval that
        # carries an actual note is worth waking the agent for.
        if state_ == "APPROVED" and not body.strip():
            continue
        out.append((author, when, r.get("state", "REVIEW"), body[:60]))
    for c in (detail or {}).get("comments") or []:
        when = c.get("createdAt") or ""
        body = c.get("body") or ""
        author = (c.get("author") or {}).get("login", "?")
        if when <= since or agent_wrote(body, author, me) \
                or author in FEEDBACK_IGNORE:
            continue
        out.append((author, when, "comment", body[:60]))
    return sorted(out, key=lambda x: x[1])


def worst_checks(details):
    """checks_of over several PRs: the worst result wins."""
    rank = {"fail": 0, "pending": 1, "none": 2, "pass": 3}
    return min((checks_of(d) for d in details), key=rank.get)


def checks_of(detail):
    roll = (detail or {}).get("statusCheckRollup") or []
    if not roll:
        return "none"
    states = set()
    for c in roll:
        states.add(c.get("conclusion") or c.get("state") or "")
    if {"FAILURE", "TIMED_OUT", "CANCELLED", "ERROR", "ACTION_REQUIRED"} & states:
        return "fail"
    if {"PENDING", "IN_PROGRESS", "QUEUED", ""} & states:
        return "pending"
    return "pass"


# ---------------------------------------------------------------------- mode

def mode_for(pr_row, me):
    """'fix' for PRs you own, 'comment' for everyone else's.

    You own a PR when you opened it, or when it is assigned to you (as
    assignee, not reviewer) -- the explicit signal to adopt someone else's
    PR. On any other PR the useful output is a review they can act on, not
    commits pushed over their work. The repo does not change this.
    """
    author = (pr_row.get("author") or {}).get("login")
    assignees = [a.get("login") for a in (pr_row.get("assignees") or [])]
    return "fix" if author == me or me in assignees else "comment"


def concerns_me(pr_row, me, asked):
    """Whether an open PR is proposed: it is assigned to me, my review is asked
    (its key is in `asked`), or I opened it and nobody is assigned."""
    assignees = [a.get("login") for a in (pr_row.get("assignees") or [])]
    mine = (pr_row.get("author") or {}).get("login") == me and not assignees
    return mine or me in assignees or key(pr_row["repo"], pr_row["number"]) in asked


# ---------------------------------------------------------------------- main

SEP = {"pr": "#", "issue": "!", "investigate": "?"}


def key(slug, num, kind="pr"):
    return f"{slug}{SEP[kind]}{num}"


# A stack item's `stack` is its layers bottom to top: [{pr, branch}], the
# bottom included. Each layer keeps its own feedback watermark, in layer_seen.

def layer_since(it, pr):
    """Feedback watermark of one layer; a layer with no mark of its own starts
    from the item's feedback_seen, as a plain PR does."""
    return (it.get("layer_seen") or {}).get(str(pr)) or it.get("feedback_seen")


def stack_feedback(it, detail_of, me):
    """The first layer, bottom up, with feedback past its watermark, as
    (layer, feedback); (None, []) when no layer has any."""
    for layer in it["stack"]:
        fb = new_feedback(detail_of(layer["pr"]), layer_since(it, layer["pr"]), me)
        if fb:
            return layer, fb
    return None, []


def parked_feedback(it, d, detail_of, me):
    """The feedback a parked fix item has waiting, as (layer, feedback), as the
    FEEDBACK path would see it, but marks nothing: the watermark stays put."""
    if it["mode"] != "fix" or "feedback_seen" not in it:
        return None, []
    if it.get("stack"):
        return stack_feedback(it, detail_of, me)
    return None, new_feedback(d, it["feedback_seen"], me)


def closed_layer(layers, detail_of):
    """The first of `layers` that GitHub reports CLOSED (not merged), or None."""
    for layer in layers:
        if (detail_of(layer["pr"]) or {}).get("state") == "CLOSED":
            return layer
    return None


def stack_rest(it, detail_of):
    """Drop the merged layers from the bottom of a stack -> (merged, left).

    Several can merge between two ticks, so all of them are dropped."""
    left, merged = list(it["stack"]), []
    while left and (detail_of(left[0]["pr"]) or {}).get("state") == "MERGED":
        merged.append(left.pop(0))
    return merged, left


def grow_stack(it, open_prs, me, taken, branches):
    """Append the open PRs chained on top of a stack, bottom up -> their numbers.

    Two PRs on one top branch are a fork and grow nothing. A PR of the other
    mode, one in `taken` (tracked or declined), or one on a branch an item
    already works (`branches`) does not join."""
    if not any(r["number"] == it["stack"][-1]["pr"] for r in open_prs or []):
        return []
    added = []
    while True:
        top = it["stack"][-1]
        kids = [r for r in open_prs if r.get("baseRefName") == top["branch"]]
        if len(kids) != 1 or kids[0]["number"] in taken \
                or kids[0]["headRefName"] in branches \
                or mode_for(kids[0], me) != it["mode"]:
            return added
        kid = kids[0]
        it["stack"].append({"pr": kid["number"], "branch": kid["headRefName"]})
        taken.add(kid["number"])
        added.append(kid["number"])
        if it["mode"] == "comment":
            new = it.setdefault("new_layers", [])
            if kid["number"] not in new:
                new.append(kid["number"])


def slug_claims(items, declined, slug):
    """The PR numbers and the branches the items of one repo hold, as (taken,
    branches): a tracked PR, a stack layer or a declined PR is not free for another."""
    same = [it2 for k2, it2 in items.items() if (key_parts(k2) or (None,))[0] == slug]
    taken = {layer["pr"] for it2 in same
             for layer in it2.get("stack") or [{"pr": it2.get("pr")}]}
    taken |= {parts[1] for parts in map(key_parts, declined)
              if parts and parts[0] == slug and parts[2] == "pr"}
    return taken, {it2.get("branch") for it2 in same}


def iso_epoch(text):
    """The epoch seconds of a GitHub UTC timestamp, or None."""
    try:
        return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return None


def closing_pr(roots, closers, slug, me, taken, branches, other_roots, added,
               handled):
    """The closer (see sub_issues) of an item's issues that is a PR of mine on
    another branch, or None: of a chain the bottom one, open ones first, then the
    lowest number. Only a PR created after the item was added (`added`, epoch) and
    not in `handled` counts: an older one is the user's own work."""
    cands = [c for c in closers
             if c["repo"] == slug and c["author"] == me
             and c["state"] in ("OPEN", "MERGED")
             and c.get("created") is not None and added is not None
             and c["created"] >= added and key(slug, c["number"]) not in handled
             and c["number"] not in taken and c["head"] not in branches
             and (c["issue"] in roots or c["issue"] not in other_roots)]
    heads = {c["head"] for c in cands}
    bottom = [c for c in cands if c["base"] not in heads]
    bottom.sort(key=lambda c: (c["state"] != "OPEN", c["number"]))
    return bottom[0] if bottom else None


def boot_template(it, d, me):
    """The review prompt a booting item gets: -> (template, prev), prev the sha
    a re-review covers from. A reviewed comment item gets a follow-up on the
    author's new commits, not a second full review."""
    prev = it.get("reviewed_sha")
    # A comment review covers what GitHub shows us posted: an unposted draft is no review.
    if it["mode"] == "comment":
        prev = last_own_review(d, me)
    if it.get("stack") and it["mode"] == "comment":
        return "review-stack", None
    if it["mode"] == "comment" and prev:
        return "re-review", prev
    if it["mode"] == "comment":
        return "review-comment", None
    return "review-fix", None


def session_checkout(sessions, session, repo):
    """The checkout of an open session when it is a worktree of repo (the registry's
    path), else None. An item tracked by hand has no checkout on record: its session's is."""
    if not repo:
        return None
    for s in sessions:
        if s.get("id") != session:
            continue
        main = (s.get("worktree") or {}).get("main_repo_path")
        if s.get("path") and main and os.path.realpath(main) == os.path.realpath(repo):
            return s["path"]
    return None


def rehome_of(it, sessions, live, open_ws, held):
    """-> (session, space) of the open tab or space the item's agent is live in,
    or None. A session in held is another item's: it is never taken."""
    name = it.get("agent")
    rows = {s["id"]: s for s in sessions}
    homes = [sess for sess, a in live.items()
             if name and a.get("agent") == name and sess in open_ws
             and sess in rows and sess not in held and sess != it.get("session")]
    if not homes:
        return None
    home = next((h for h in homes if is_tab(h)), homes[0])
    return home, rows[home].get("space")


def one_line(text, limit=80):
    """Text as one short row note. Quotes would be read as a row title, and a
    newline would split the row."""
    return " ".join((text or "").replace('"', "").split())[:limit]


def report_line(msg):
    """A report's first non-empty line as a short row note: the rest of the
    message stays in state, and a newline would split a row."""
    for line in (msg or "").split("\n"):
        if line.strip():
            return one_line(line)
    return ""


def live_report(it, live):
    """The item's last report while its agent has shown no sign of life since,
    else {}: a later heartbeat, or a running agent, makes it history."""
    rep = it.get("last_report") or {}
    if rep.get("at", 0) < int(it.get("last_seen") or 0) or \
            live.get(it.get("session"), {}).get("state") == "running":
        return {}
    return rep


def hold_of(it):
    """The item's hold, {by, reason, since, ...}, or None. Only the user's hold
    is stored so far."""
    return (it or {}).get("hold") or None


def hold_wake(it, d, me, detail_of):
    """Why a card held by you wakes, or None. A newer needs report, an approval,
    a draft turned ready, new feedback or a re-request of review wake it; CI
    going red does not. d is None for an item without a PR; detail_of(pr) is
    layer_detail for a stack."""
    h = hold_of(it)
    rep = it.get("last_report") or {}
    if rep.get("state") in ("blocked", "failed", "stalled", "capped") \
            and rep.get("at", 0) > h.get("since", 0):
        return f"report: {rep['state']}"
    if d is None:
        return None
    if it["mode"] == "fix":
        if h.get("approved") is False and d.get("reviewDecision") == "APPROVED":
            return "approved"
        if h.get("draft") and not d.get("isDraft"):
            return "draft→ready"
        fb = stack_feedback(it, detail_of, me)[1] if it.get("stack") \
            else new_feedback(d, it.get("feedback_seen"), me)
        if fb:
            return "new feedback"
    # A layer added since the hold: its token has one more part than the hold's.
    # A fix stack grows silently, and a hold migrated from `parked` has no token.
    if it["mode"] == "comment" and it.get("stack") and h.get("head") and \
            len(it["stack"]) > len(h["head"].split("+")):
        return "stack grew"
    asked = any(review_requested(ld, me) for _, ld in review_layers(it, detail_of))
    if asked and (not h.get("requested")
                  or stack_heads(it, d.get("headRefOid"), detail_of) != h.get("head")):
        return "re-requested"
    return None


def wake_item(it, reason):
    """Clear the hold; the card says 'back from hold' until it moves kind. The
    hold's since stamps the wake, so a later hold and wake is a new cause."""
    since = it.pop("hold").get("since")
    it["woke"] = {"reason": reason, "kind": None, "since": since}


def woke_note(it, kind, extra):
    """The row's extra with 'back from hold: <reason>' while the card stays the
    kind it woke into. The first row after a wake fixes that kind; a different
    kind drops the mark."""
    woke = (it or {}).get("woke")
    if not woke:
        return extra
    if woke["kind"] is None:
        woke["kind"] = kind
    elif woke["kind"] != kind:
        it.pop("woke")
        return extra
    note = f"back from hold: {one_line(woke['reason'], 60)}"
    if " -> " in ROW_TITLE.sub("", extra):
        return f"{extra}; {note}"
    return f"{extra} -> {note}"


def carried_row(it, smeta):
    """(kind, extra) for a card GitHub did not answer for: its hold, else its last
    row, marked with when it was read (read_at=0 when never), else WORKING. A
    last HOLD the user has since lifted is not carried."""
    last = it.get("last_row") or {}
    if hold_of(it):
        note = one_line(hold_of(it).get("reason")) or "held as you asked"
        return "HOLD", (f"read_at={last.get('at', 0)} mode={it['mode']} {smeta} "
                        f"hold=you -> {note}")
    if last and last["kind"] != "HOLD":
        return last["kind"], f"read_at={last['at']} {last['extra']}"
    return "WORKING", (f"read_at=0 mode={it['mode']} {smeta} "
                       "-> not read from GitHub yet")


def github_record(prior, cards, lists, now, refused_until=None, held=False):
    """The state's record of a scan GitHub refused or failed: the cards carried,
    whether a list failed, and GitHub's reset (until) when it gave one. A refusal
    with no reset holds reads for RATE_RETRY_SECS (retry), which is not a reset
    the header may name. `held` is a scan that made no read for that hold."""
    limited = bool(refused_until or held or any(RATE_LIMIT.search(line)
                                                for line in GH_FAILS))
    until = refused_until or next(iter(GH_RESETS), None) \
        or (rate_reset() if limited and not held else None)
    retry = None
    if limited and until is None:
        retry = prior.get("retry") if held else int(now) + RATE_RETRY_SECS
    return {"why": "rate-limit" if limited else "error",
            "since": prior.get("since") or int(now), "until": until, "retry": retry,
            "cards": cards, "lists": lists,
            "error": GH_FAILS[0][:120] if GH_FAILS else None}


def scan(state, refresh=False, info=None, links=False, save_cache=True,
         fresh=(), read_all=False):
    """Reconcile and return the table rows.

    `info`, when given, is filled with what the rows only summarise -- full
    titles, URLs and the tracked PRs' details -- for the dashboard snapshot.
    `links` looks up the stale epic and stack links of the items (tick only).
    `save_cache` is False for a snapshot, which reads GITHUB_CACHE but never writes it.
    `fresh` (item keys) and `read_all` make the named reads, or all, regardless of age.
    """
    del GH_FAILS[:]
    del GH_RESETS[:]
    now = time.time()
    cache = load_reads()
    failed = set()
    prior = state.get("github") or {}
    me = whoami(state)
    sessions, answered, open_ws = all_sessions()
    live = all_live()
    reg = build_registry(state.get("registry", {}), refresh,
                         state.get("ignored_paths", []))
    state["registry"] = reg
    state["ignored_paths"] = sorted(
        (set() if refresh else set(state.get("ignored_paths", [])))
        | set(NEW_IGNORED))
    home_repos = home_slugs(reg)
    if info is not None:
        info["home_skipped"] = home_skipped(reg)

    path_to_slug = {v["path"].rstrip("/"): k for k, v in reg.items()}
    session_paths = {s["id"]: s.get("path") for s in sessions}
    for k, it in state.get("items", {}).items():
        if it.get("worktree"):
            continue
        slug = k.split("#")[0].split("!")[0].split("?")[0]
        path = session_checkout(sessions, it.get("session"), reg.get(slug, {}).get("path"))
        if path:
            it["worktree"] = path

    # branch -> session, per repo path
    by_branch = {}
    for s in sessions:
        wt = s.get("worktree")
        if not wt:
            continue
        mp = (wt.get("main_repo_path") or "").rstrip("/")
        br = wt.get("branch")
        if mp and br:
            by_branch.setdefault((mp, br), s)

    declined = set(state.get("declined", []))
    handled = set(state.get("handled_merges", []))
    items = state.get("items", {})

    # The back-off: while GitHub refuses reads (its reset is still ahead, or our
    # retry hold is), a scan makes none, and every read it needs counts as failed.
    refused_until = rate_reset() if (prior.get("until") or 0) > now else None
    backed_off = (prior.get("retry") or 0) > now
    refused = refused_until is not None or backed_off
    # What a caller named: the reads of each item in `fresh` (its detail, its
    # layers and its branch lookup) are made again.
    forced_names = set()
    for k in fresh:
        it = items.get(k) or {}
        if not it:
            continue
        slug = key_parts(k)[0]
        for pr in [it.get("pr"), *(layer["pr"] for layer in it.get("stack") or [])]:
            if pr:
                forced_names.add(detail_name(slug, pr))
        if it.get("branch"):
            forced_names.add(branch_name(slug, it["branch"]))
    if fresh:
        # A card's action can end a review request the pick list still shows (a remove,
        # a published review), so the review-requested searches are made again too.
        forced_names.update(READ_NAMES["rr"].format(owner) for owner in pr_scope(reg))

    # Every read name asked for this scan: the cache keeps no other pr or branch entry.
    asked_reads = set()

    def due(name, ttl):
        """True when the read must be made: forced, or no stored answer younger than ttl."""
        asked_reads.add(name)
        got = cache["reads"].get(name)
        return read_all or name in forced_names or got is None \
            or now - got["at"] >= ttl

    def submit(ex, name, ttl, fn, *args):
        """fn(*args) on the executor when the read is due and not refused, else None."""
        return ex.submit(fn, *args) if due(name, ttl) and not refused else None

    def answer(name, ttl, fut, keep=True):
        """A read's answer: the stored one while it is not due, else its future's."""
        if not due(name, ttl):
            return cache["reads"][name]["value"]
        return keep_read(cache, name, fut.result() if fut else None, now, failed, keep)

    def read_now(name, ttl, fn, *args, keep=True):
        """answer() for a read made in this thread: fn(*args) unless it is not due."""
        if not due(name, ttl):
            return cache["reads"][name]["value"]
        return keep_read(cache, name, None if refused else fn(*args), now, failed, keep)

    # A stack grows by the open PRs chained on its top layer, before the gather,
    # so the new layers' details are fetched in this same scan.
    grown = []
    open_by_slug = {}
    for k, it in items.items():
        # An epic's child fix PR is a one-layer stack while it is tracked, so a PR
        # chained on it joins; a stack that grows nothing drops the layer again.
        seeded = not it.get("stack") and it.get("pr") and it.get("mode") == "fix" \
            and it.get("driver") == "agent" and it.get("parent")
        if seeded:
            it["stack"] = [{"pr": it["pr"], "branch": it.get("branch")}]
        if it.get("stack") and it.get("pr"):
            slug = key_parts(k)[0]
            if slug not in open_by_slug:
                open_by_slug[slug] = read_now(f"stack {slug}", STACK_TTL,
                                              stack_prs, slug)
            # Taken per item: a layer one stack took is not free for the next.
            # Issue items count too: their branch may get a PR before they re-key.
            taken, branches = slug_claims(items, declined, slug)
            added = grow_stack(it, open_by_slug[slug], me, taken, branches)
            if added:
                grown.append((k, added))
            elif seeded:
                del it["stack"]
    # The issues the tracked items work on: what GitHub spun off from them is
    # not a pick of its own.
    roots = sorted({root for k, it in items.items() for root in issue_roots(k, it)})

    # ---- gather (parallel)
    scope = pr_scope(reg)
    with ThreadPoolExecutor(max_workers=10) as ex:
        lists = {}   # (kind, what) -> (cache name, future)

        def list_job(kind, what, fn, *args):
            name = READ_NAMES[kind].format(what)
            lists[(kind, what)] = (name, submit(ex, name, LIST_TTL, fn, *args))

        for slug in home_repos:
            list_job("prs", slug, home_prs, slug)
            if slug in reg:
                list_job("iss", slug, home_issues, slug, me)
        # One search per owner in scope, merged below; "*" is account-wide.
        for owner in scope:
            scoped = [] if owner == "*" else ["--owner", owner]
            list_job("rr", owner, search_prs, me, f"--review-requested={me}", *scoped)
            list_job("as", owner, search_prs, me, f"--assignee={me}", *scoped)
            # Your own PRs nobody was assigned to are yours to drive too.
            list_job("mine", owner, search_prs, me, f"--author={me}",
                     "--no-assignee", *scoped)
        list_job("oi", "*", org_issues, me, ISSUE_ORGS or owners(reg))
        # The tracked PRs and their layers, every layer of a stack included: feedback
        # and merges are checked per layer. The reads due now go out as one batch.
        detail_pairs = {}
        for k, v in items.items():
            if v.get("pr"):
                detail_pairs.setdefault((k.split("#")[0], v["pr"]), None)
            for layer in (v.get("stack") or []) if v.get("pr") else []:
                detail_pairs.setdefault((k.split("#")[0], layer["pr"]), None)
        due_pairs = [pair for pair in detail_pairs
                     if due(detail_name(*pair), DETAIL_TTL) and not refused]
        batch = pr_batches(ex, due_pairs)

        def detail_read(slug, number):
            """answer()'s future for one PR's detail: its pick of its batch, or None."""
            return batch.get((slug, number))

        tracked = {}
        for k, v in items.items():
            if v.get("pr"):
                slug = k.split("#")[0]
                tracked[k] = (detail_name(slug, v["pr"]), detail_read(slug, v["pr"]))
        layer_jobs = {}
        for k, v in items.items():
            for layer in (v.get("stack") or []) if v.get("pr") else []:
                if layer["pr"] != v["pr"]:
                    slug = k.split("#")[0]
                    layer_jobs[(k, layer["pr"])] = (detail_name(slug, layer["pr"]),
                                                    detail_read(slug, layer["pr"]))
        stale = [k for k, v in items.items() if links and links_stale(k, v, now)]
        link_jobs = {k: ex.submit(safe_links, k, items[k])
                     for k in stale[:LINKS_PER_TICK]}
        sub_name = "subs " + " ".join(roots)
        sub_fut = submit(ex, sub_name, SUBS_TTL, sub_lookup, roots) if roots else None
        results = {}
        for (kind, what), (name, fut) in lists.items():
            results[(kind, what)] = answer(name, LIST_TTL, fut)
        for kind in ("rr", "as", "mine"):
            results[(kind, "*")] = merge_prs(*(results.pop((kind, owner))
                                               for owner in scope))
        details = {k: answer(name, DETAIL_TTL, fut, keep=False)
                   for k, (name, fut) in tracked.items()}
        layer_details = {kp: answer(name, DETAIL_TTL, fut, keep=False)
                         for kp, (name, fut) in layer_jobs.items()}
        found_links = {k: f.result() for k, f in link_jobs.items()}
        subs = (answer(sub_name, SUBS_TTL, sub_fut) if roots else None) or {}

    # A lookup that failed (None) keeps what the item had, if the item has not
    # changed since. Stored before the loop below, which can re-key items.
    for k, found in found_links.items():
        it = items[k]
        old = it.get("web") or {}
        same = old.get("sig") == links_sig(k, it)
        web = {"sig": links_sig(k, it), "at": int(now) - link_offset(k)}
        for field, value in found.items():
            web[field] = old.get(field) if value is None and same else value
        it["web"] = web

    def layer_detail(k, it, pr):
        """GitHub's view of one layer of a tracked stack item."""
        return details.get(k) if pr == it.get("pr") else layer_details.get((k, pr))

    def unread(k, it):
        """True when GitHub did not answer for the item's PR or one of its layers.
        Its row is carried from its last scan, with no row logic on the old data."""
        if not it.get("pr"):
            return False
        return details.get(k) is None or any(
            layer_detail(k, it, layer["pr"]) is None
            for layer in it.get("stack") or [] if layer["pr"] != it["pr"])

    meta = {}
    # Revivals are reported, not logged, here: snapshot() runs this on a
    # copy and must not write the event log. dispatch() logs them on save.
    revived = []
    # Re-requests that capped for the first time on a head, as (key, rounds):
    # the tick logs them, as it does revivals.
    capped = []
    # Drafts published since the last tick, as (key, verdict, files): the tick logs
    # them and deletes the files, as it does revivals.
    published = []
    # Re-homed items, as (key, session): the tick logs them, as it does revivals.
    rehomed = []
    if info is not None:
        info["details"] = details
        info["live"] = live
        info["meta"] = meta
        info["revived"] = revived
        info["capped"] = capped
        info["published"] = published
        info["rehomed"] = rehomed
        info["grown"] = grown

    rows = []
    active = 0
    # The keys whose rows are carried from their last scan (see unread).
    carried = set()
    # The rebase each tracked fix PR needs, as "conflict" or "behind".
    needs = {}

    # ---- tracked items
    # Every item's session: a re-home never takes one of them.
    held = {it.get("session") for it in items.values()}
    # herdr-app's agents, listed on first use this scan (only a gone item asks).
    hc_listed = []

    def hc_agents():
        if not hc_listed:
            hc_listed.append(HC.agents())
        return hc_listed[0]

    for k, it in list(items.items()):
        slug = k.split("#")[0].split("!")[0].split("?")[0]
        d = details.get(k)
        sess = it.get("session")
        smeta = f"session={sid(sess)}"

        # A session closed by hand follows its agent if live elsewhere, stays
        # tracked if herdr-app parked it, else is untracked (slot freed). Only when
        # its backend answered; a merged PR still reaches MERGED below.
        parked_term = None
        if sess and sess not in open_ws \
                and listed(answered, sess) and not (
                it.get("pr") and d and d.get("state") == "MERGED"):
            home = rehome_of(it, sessions, live, open_ws, held)
            if home is None:
                parked_term = parked_agent(it, sess, open_ws, hc_agents)
                if parked_term is None and not unread(k, it):
                    items.pop(k)
                    rows.append(("GONE", k, f"{smeta} removed outside octopilot "
                                            "-> untracked, slot freed"))
                    continue
            else:
                # Its agent is live in another tab or space: the item follows it.
                sess, space = home
                held.add(sess)
                it["session"], it["backend"] = sess, backend_for(sess).name
                if space:
                    it["space"] = space
                else:
                    it.pop("space", None)
                smeta = f"session={sid(sess)}"
                rehomed.append((k, sess))

        # Its own agent's live claude session: it follows /clear, and an item
        # tracked before claude_session was stored gets it here. A session with
        # no transcript yet (a /clear with nothing typed) does not replace one.
        own = live.get(sess) if sess else None
        new = own.get("claude_session") if own and own.get("agent") == it.get("agent") \
            else None
        if new and new != it.get("claude_session") and transcript_file(new):
            it["claude_session"] = new

        if unread(k, it):
            # GitHub did not answer for this card: its row is carried, and no row
            # logic runs (it would write holds, watermarks and drafts on old data).
            carried.add(k)
            last = it.get("last_row") or {}
            if last.get("show"):
                meta[k] = dict(last["show"])
            kind, extra = carried_row(it, smeta)
            rows.append((kind, k, extra))
            if kind not in ("HOLD", "DONE", "PUSHED", "PUBLISH", "CLOSED", "MERGED",
                            "RESTACK"):
                active += 1
            continue

        if it.get("pr") and d and d.get("state") == "MERGED":
            # A fix stack whose bottom merged, with layers still open, is
            # restacked, not cleaned up. Comment stacks are never restacked:
            # nothing of theirs is pushed to.
            if it.get("stack") and it["mode"] == "fix":
                merged, left = stack_rest(it, lambda pr: layer_detail(k, it, pr))
                cl = closed_layer(left, lambda pr: layer_detail(k, it, pr))
                if cl:
                    rows.append(("CLOSED", k, f"branch={it.get('branch')} "
                                              f"{smeta} layer=#{cl['pr']} -> not "
                                              f"merged; bottom=#{merged[0]['pr']} "
                                              "merged"))
                    continue
                if left:
                    gone = ",".join(f"#{m['pr']}" for m in merged)
                    rows.append(("RESTACK", k,
                                 f"merged={gone} next=#{left[0]['pr']} "
                                 f"branch={left[0]['branch']} {smeta}"))
                    continue
            if k not in handled:
                rows.append(("MERGED", k, f"branch={it.get('branch')} {smeta}"))
            continue

        if it.get("pr") and d and d.get("state") == "CLOSED":
            rows.append(("CLOSED", k, f"branch={it.get('branch')} {smeta} "
                                      "-> not merged; session left alone"))
            continue

        if it.get("stack") and it["mode"] == "fix":
            cl = closed_layer(it["stack"], lambda pr: layer_detail(k, it, pr))
            if cl:
                rows.append(("CLOSED", k, f"branch={it.get('branch')} {smeta} "
                                          f"layer=#{cl['pr']} -> not merged; "
                                          "session left alone"))
                continue

        def hold_row(rk):
            # The user's hold: no slot, and no prompt goes out until it wakes.
            note = one_line(hold_of(it).get("reason")) or "held as you asked"
            rows.append(("HOLD", rk, f"mode={it['mode']} {smeta} hold=you -> {note}"))

        def held_now(rk, pr, row=True):
            # True when the card is still held (its HOLD row is out, unless row is
            # False). A hold that wakes is cleared here, so every path wakes the same way.
            if not hold_of(it):
                return False
            reason = hold_wake(it, pr, me, lambda p: layer_detail(k, it, p))
            if reason is None:
                if row:
                    hold_row(rk)
                return True
            wake_item(it, reason)
            revived.append((rk, reason))
            return False

        def parked_row(rk):
            # herdr-app parked the agent's terminal: nothing to send to until it is
            # shown again, so no prompt goes out, and a held card holds no slot.
            nonlocal active
            if held_now(rk, d):
                return
            active += 1
            waits = parked_feedback(it, d, lambda pr: layer_detail(k, it, pr), me)[1]
            wait = (f"{len(waits)} new feedback item(s) wait until then" if waits
                    else "feedback waits until then")
            rows.append(("WORKING", rk, f"mode={it['mode']} {smeta} parked in "
                                        "herdr-app with no tab: `herdr-app do "
                                        "terminal.keep --terminal "
                                        f"{parked_term['pane']}` shows it; "
                                        f"{wait}"))

        # Without a PR the branch lookup below runs first, so a PR the parked
        # claude opened still re-keys and reaches MERGED or CLOSED.
        if parked_term and it.get("pr"):
            parked_row(k)
            continue

        if it.get("phase") == "booting" and not parked_term and not hold_of(it):
            active += 1
            # A reboot whose wait timed out leaves a busy agent: a BOOTING row
            # would have the engine prompt it mid-task.
            if live.get(sess, {}).get("state") == "running":
                rows.append(("WORKING", k, f"mode={it['mode']} {smeta} "
                                           "booting, agent not idle yet"))
                continue
            tmpl, prev = boot_template(it, d, me)
            tmpl = f"template={tmpl}" + (f" PREV={prev}" if tmpl == "re-review" else "")
            rows.append(("BOOTING", k, f"mode={it['mode']} {smeta} {tmpl}"))
            continue

        if not it.get("pr"):
            # issue-driven work, PR not opened yet
            repo_path = reg.get(slug, {}).get("path", "").rstrip("/")
            # The agent may have switched its worktree to another branch and
            # opened the PR from there; the branch recorded at spawn/track time
            # would then never match. Follow the worktree's live branch.
            wt_path = session_paths.get(sess)
            if wt_path and os.path.isdir(wt_path):
                code, cur, _ = sh(["git", "branch", "--show-current"],
                                  cwd=wt_path)
                if code == 0 and cur and cur != it.get("branch"):
                    it["branch"] = cur
            found = None
            # An epic is never re-keyed: its PRs are its children's.
            if not it.get("epic"):
                for pr in results.get(("prs", slug), []) or []:
                    if pr["headRefName"] == it.get("branch"):
                        found = pr
                        break
                if found is None and repo_path:
                    hit = read_now(branch_name(slug, it.get("branch", "")),
                                   BRANCH_TTL, branch_lookup, slug,
                                   it.get("branch", ""))
                    found = (hit or {}).get("pr")
                if found is None:
                    # The PR may sit on another branch, closing the item's issue.
                    roots = issue_roots(k, it)
                    closers = [c for root in roots
                               for c in subs.get(root, {}).get("closers", [])]
                    taken, branches = slug_claims(items, declined, slug)
                    other_roots = {root for k2, it2 in items.items() if k2 != k
                                   for root in issue_roots(k2, it2)}
                    closer = closing_pr(roots, closers, slug, me, taken, branches,
                                        other_roots, it.get("added"), handled)
                    if closer:
                        # A reused branch can answer with another PR: only the closer.
                        found = branch_pr(slug, closer["head"])
                        if found and found["number"] == closer["number"]:
                            it["branch"] = closer["head"]
                        else:
                            found = None
            if found:
                it["pr"] = found["number"]
                nk = key(slug, found["number"])
                # The agent was handed the issue key in its prompt and will
                # keep using it for claim-round/heartbeat; remember it so those
                # calls still resolve after the re-key.
                it.setdefault("prev_keys", []).append(k)
                items[nk] = items.pop(k)
                # The list row has no checks; without the detail the new PR
                # shows with no title or CI until the next scan.
                d = pr_detail(slug, found["number"])
                if d:
                    details[nk] = d
                if found.get("state") == "MERGED":
                    if nk not in handled:
                        rows.append(("MERGED", nk, f"branch={it.get('branch')} {smeta}"))
                    continue
                if found.get("state") == "CLOSED":
                    rows.append(("CLOSED", nk, f"branch={it.get('branch')} {smeta} "
                                               "-> not merged; session left alone"))
                    continue
                if parked_term:
                    parked_row(nk)
                    continue
                if held_now(nk, d):
                    continue
                active += 1
                # An agent-driven item runs its own review loop; a REVIEW row
                # here would tell the engine to reboot it mid-flight.
                if it.get("driver") == "agent":
                    rows.append(("WORKING", nk,
                                 f"branch={it.get('branch')} {smeta} driver=agent "
                                 f"rounds={int(it.get('review_rounds', 0))}/"
                                 f"{MAX_REVIEW_ROUNDS} quiet=0m"))
                else:
                    rows.append(("REVIEW", nk,
                                 f"mode={it['mode']} {smeta} head={found['headRefOid'][:7]} "
                                 f"reviewed=none"))
                continue
            if parked_term:
                parked_row(k)
                continue
            if held_now(k, None):
                continue
            rep = live_report(it, live)
            if rep.get("state") in ("blocked", "failed", "stalled"):
                active += 1
                note = report_line(rep.get("msg")) or f"agent stopped ({rep['state']})"
                rows.append(("BLOCKED", k, f"mode={it['mode']} {smeta} "
                                           f"report={rep['state']} -> {note}"))
                continue
            if rep.get("state") == "held":
                note = report_line(rep.get("msg")) or "held, no reason given"
                rows.append(("HOLD", k, f"mode={it['mode']} {smeta} hold=agent "
                                        f"-> {note}"))
                continue
            # A read-only investigation's (and an epic's) ready report is read by the
            # user, then it is done. It holds no slot either way.
            if (it.get("read_only") or it.get("epic")) and rep.get("state") == "ready":
                if it.get("report_acked") == rep.get("at"):
                    rows.append(("DONE", k, f"mode={it['mode']} {smeta} "
                                            "report read"))
                    continue
                note = report_line(rep.get("msg")) or "finished"
                rows.append(("READY", k, f"mode={it['mode']} {smeta} "
                                         f"report to read -> {note}"))
                continue
            if note_said(it, live):
                active += 1
                rows.append(("STALLED", k, f"mode={it['mode']} {smeta} asked=1 "
                                           f"-> {quiet_note(it)}"))
                continue
            st = live.get(sess, {}).get("state", "?")
            age = live.get(sess, {}).get("age_secs")
            if age is None:
                age = int(time.time()) - int(it.get("added") or time.time())
            active += 1
            rows.append(("WORKING", k, f"branch={it.get('branch')} {smeta} "
                                       f"state={st} age={age // 60}m"))
            continue

        # tracked open PR
        head = (d or {}).get("headRefOid", "")
        # d is a stack's bottom layer, whose conflicts block its merge.
        need = rebase_need(d) if it["mode"] == "fix" else None
        if need:
            needs[k] = need
        # A card held by you holds no slot, but it is still tracked: its merge
        # is still seen, and the first sign that it needs you wakes it. A held
        # draft goes on to the draft block, so its PUBLISH row stays on the card.
        on_hold = held_now(k, d, row=not it.get("review_draft"))
        if on_hold and not it.get("review_draft"):
            continue
        active += 1
        rv = it.get("reviewed_sha") or ""

        # A human (or review bot) leaving a review outranks everything below:
        # it is explicit instruction, where REVIEW is only octopilot's own
        # second guess. Items tracked before feedback_seen existed get it
        # stamped now, so pre-existing reviews do not stampede on first scan.
        if it["mode"] == "fix":
            if "feedback_seen" not in it:
                it["feedback_seen"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                    time.gmtime())
            if it.get("stack"):
                layer, fb = stack_feedback(it, lambda pr: layer_detail(k, it, pr), me)
            else:
                layer, fb = None, new_feedback(d, it.get("feedback_seen"), me)
            if fb:
                it.pop("rereview_wait", None)
                who, when, kind, snippet = fb[-1]
                # since= is the newest feedback's timestamp: mark-feedback
                # needs it to move the watermark past this feedback.
                where = f" pr={layer['pr']} branch={layer['branch']}" \
                    if layer else ""
                rows.append(("FEEDBACK", k,
                             f"mode=fix {smeta}{where} since={when} "
                             f"{who} {kind} \"{one_line(snippet, 60)}\""))
                continue

        rounds = int(it.get("review_rounds", 0))
        # A stack's agent reports its top layer's head, so READY and REVIEW
        # compare that one. Without its detail the item stays WORKING.
        top = layer_detail(k, it, it["stack"][-1]["pr"]) if it.get("stack") \
            else d
        if it.get("stack") and not top:
            rows.append(("WORKING", k, f"mode={it['mode']} {smeta} "
                                       f"layer=#{it['stack'][-1]['pr']} "
                                       "detail unavailable"))
            continue
        cmp_head = (top or {}).get("headRefOid", "") if it.get("stack") \
            else head

        # An agent-driven item runs its own loop: it waits on its own CI,
        # claims its own rounds and reports when it is done. The engine
        # never sends it a review prompt -- it only watches for the agent
        # going quiet, because a dead agent and a working one look identical
        # from here.
        #
        # Its state comes from what the agent says, not from the counter:
        # claim-round counts a round when it starts, so rounds == MAX while
        # the last round is still running. Only a `capped` report or a
        # refused claim means it stopped, and only a `ready` report for this
        # head means it is done (the agent never calls mark-reviewed). A
        # report is current until the agent shows a later sign of life.
        if it.get("driver") == "agent":
            rep = live_report(it, live)
            if rep.get("state") == "capped" or it.get("capped_at"):
                rows.append(("CAPPED", k,
                             f"mode={it['mode']} {smeta} head={head[:7]} "
                             f"rounds={rounds}/{MAX_REVIEW_ROUNDS} cap=agent "
                             "-> round limit reached: the agent stopped after "
                             "its last round"))
                continue
            # A blocked or failed agent says so instead of going quiet: it keeps
            # its slot. Held is the user's pause, so it gives the slot back.
            if rep.get("state") in ("blocked", "failed", "stalled"):
                note = report_line(rep.get("msg")) or f"agent stopped ({rep['state']})"
                rows.append(("BLOCKED", k,
                             f"mode={it['mode']} {smeta} head={head[:7]} "
                             f"report={rep['state']} "
                             f"rounds={rounds}/{MAX_REVIEW_ROUNDS} -> {note}"))
                continue
            if rep.get("state") == "held":
                active -= 1
                note = report_line(rep.get("msg")) or "held, no reason given"
                rows.append(("HOLD", k,
                             f"mode={it['mode']} {smeta} hold=agent -> {note}"))
                continue
            if rep.get("state") == "ready" and rep.get("sha") \
                    and cmp_head.startswith(rep["sha"]):
                rv = cmp_head   # falls through to READY below
            if not rv or not cmp_head.startswith(rv):
                quiet = (int(time.time()) - int(it.get("last_seen")
                         or it.get("added") or 0)) // 60
                if note_said(it, live):
                    rows.append(("STALLED", k,
                                 f"mode={it['mode']} {smeta} head={head[:7]} "
                                 f"rounds={rounds}/{MAX_REVIEW_ROUNDS} "
                                 f"quiet={quiet}m asked=1 -> {quiet_note(it)}"))
                # Mid-turn (a long review subagent, say) sends no heartbeat
                # but is plainly alive.
                elif quiet >= AGENT_STALL_MIN and \
                        live.get(sess, {}).get("state") != "running":
                    rows.append(("STALLED", k,
                                 f"mode={it['mode']} {smeta} head={head[:7]} "
                                 f"rounds={rounds}/{MAX_REVIEW_ROUNDS} "
                                 f"quiet={quiet}m -> {quiet_note(it)}"))
                else:
                    rows.append(("WORKING", k,
                                 f"branch={it.get('branch')} {smeta} "
                                 f"driver=agent rounds={rounds}/"
                                 f"{MAX_REVIEW_ROUNDS} quiet={quiet}m"))
                continue
            it.pop("said", None)  # finished work is not quiet

        # Approved on every layer, someone else's PR is finished for us, unless
        # the author pushed past the approval and re-requested us: then the
        # round below reviews the new commits. A push alone triggers nothing.
        if it["mode"] == "comment":
            # A stack is finished only when we approved every layer.
            layers = review_layers(it, lambda pr: layer_detail(k, it, pr))
            # A draft waits for the user's publish. It is checked before the approval
            # and re-request rows, so a pending draft is never read as finished.
            if it.get("review_draft"):
                draft = it["review_draft"]
                details_of = {dl["pr"]: layer_detail(k, it, dl["pr"])
                              for dl in draft["layers"]}
                if all(own_review_after(details_of[dl["pr"]], me, dl["head"], draft["at"])
                       for dl in draft["layers"]):
                    it.pop("review_draft")
                    published.append((k, draft["verdict"],
                                      [dl["file"] for dl in draft["layers"]]))
                    if on_hold:
                        active -= 1
                        hold_row(k)
                        continue
                else:
                    stale = [dl["pr"] for dl in draft["layers"]
                             if bool(details_of[dl["pr"]])
                             and details_of[dl["pr"]].get("headRefOid") != dl["head"]]
                    shown = stack_heads(it, head, lambda pr: layer_detail(k, it, pr)) \
                        if it.get("stack") else head[:7]
                    pub = draft.get("publishing")
                    # A publish sent moments ago is still starting: not idle yet.
                    publishing = bool(pub) and int(time.time()) - pub < PUBLISH_TIMEOUT_SECS
                    if live.get(sess, {}).get("state") == "running" or publishing:
                        note = ("the PR moved: reviewing the new commits, nothing posted"
                                if stale else "publishing your review" if pub
                                else "reviewing, not posted yet")
                        moved = ",".join(f"#{pr}" for pr in stale)
                        rows.append(("WORKING", k, f"mode=comment {smeta} "
                                                   f"head={shown} "
                                                   + (f"stale={moved} " if stale else "")
                                                   + note))
                        continue
                    active -= 1
                    n = draft["comments"]
                    moved = ",".join(f"#{pr}" for pr in stale)
                    tail = ("; the PR moved since the draft: the agent updates it, "
                            "then asks again") if stale else ""
                    rows.append(("PUBLISH", k, f"mode=comment {smeta} head={shown} "
                                               f"drafted={draft['at']} "
                                               f"verdict={draft['verdict']} comments={n}"
                                               + (f" stale={moved}" if stale else "")
                                               + f" -> review ready: "
                                               f"{DRAFT_LABEL[draft['verdict']]}, "
                                               f"{plural(n, 'comment')}{tail}"))
                    continue
            if all(own_decision(ld, me) == "APPROVED" for _, ld in layers):
                # A review the user asked for anyway (`go`) is still work in
                # progress, and holds its slot, until its agent stops.
                if live.get(sess, {}).get("state") == "running":
                    rows.append(("WORKING", k, f"mode=comment {smeta} "
                                               "reviewing (approved before)"))
                    continue
                again = rv and any(rerequested(ld, me) for _, ld in layers) \
                    and it.get("rerequest_head") != stack_heads(
                        it, head, lambda pr: layer_detail(k, it, pr))
                if not again:
                    it.pop("pending_rerequest", None)
                    active -= 1
                    rows.append(("DONE", k, f"mode=comment {smeta} approved by you "
                                            "-> no further reviews"))
                    continue

        # Follow-up reviews of someone else's PR run when the author asks for
        # one (re-requests the review), not on every push. A push that is never
        # followed by a re-request is PUSHED once the branch has been quiet for
        # RE_REVIEW_QUIET_HOURS: still On hold, but its card says so.
        if it["mode"] == "comment" and rv:
            running = live.get(sess, {}).get("state") == "running"
            # A request on any layer counts, once we have reviewed that layer.
            requested_on = [pr for pr, ld in layers if rerequested(ld, me)]
            # A layer the tick added and we have not reviewed is owed a review.
            # Our review on it settles it, so it drops out here.
            owed = [pr for pr, ld in layers
                    if pr in it.get("new_layers", []) and not last_own_review(ld, me)]
            if owed:
                it["new_layers"] = owed
            else:
                it.pop("new_layers", None)
            # A draft PR is not ready for review, asked or not: it waits.
            fresh = [pr for pr, ld in layers if pr in owed and not ld.get("isDraft")]
            fresh_names = ", ".join(f"#{pr}" for pr in fresh)
            if running:
                rows.append(("WORKING", k, f"mode=comment {smeta} "
                                           "reviewing, not posted yet"))
                continue
            active -= 1
            sig = stack_heads(it, head, lambda pr: layer_detail(k, it, pr))
            shown = sig if it.get("stack") else head[:7]
            names = ", ".join(f"#{pr}" for pr in requested_on)
            on = f" on {names}" if it.get("stack") else ""
            # A pending request is a re-request, as our review is posted. Once per
            # head token on a stack (rerequest_head, set by reboot()), so a
            # request left pending cannot loop. The draft layers it left out are in
            # the token too, so each one gets its round when it turns ready.
            waiting = [pr for pr, ld in layers if ld.get("isDraft")
                       and (pr in owed or asks_me(ld, me))]
            token = sig + "".join(f"~{pr}" for pr in waiting)
            if (requested_on or fresh) and it.get("rerequest_head") != token:
                if rounds >= MAX_REVIEW_ROUNDS:
                    it.pop("pending_rerequest", None)
                    # The time of the request is kept once per head, so the
                    # card shows when the author asked, not when we looked.
                    asked = it.get("capped_rerequest") or {}
                    if asked.get("head") != sig:
                        asked = it["capped_rerequest"] = {
                            "head": sig, "at": int(time.time())}
                        capped.append((k, rounds,
                                       "rerequest" if requested_on else "grew"))
                    if requested_on:
                        why = (f"cap=rerequest asked={asked['at']} -> round limit "
                               "reached: the author re-requested a review" + on)
                    else:
                        why = (f"cap=grew asked={asked['at']} -> round limit "
                               f"reached: the stack grew (new layer {fresh_names})")
                    rows.append(("CAPPED", k,
                                 f"mode=comment {smeta} head={shown} "
                                 f"rounds={rounds}/{MAX_REVIEW_ROUNDS} " + why))
                    continue
                if wind_down() == "yes":
                    it.pop("pending_rerequest", None)
                    rows.append(("HOLD", k, f"mode=comment {smeta} hold=wind-down -> "
                                            "review requested: it starts when the "
                                            "wind-down ends"))
                    continue
                it["pending_rerequest"] = token
                active += 1
                asks = []
                if requested_on:
                    asks.append("re-requested" + on)
                if fresh:
                    asks.append(f"new layer {fresh_names}")
                rows.append(("REVIEW", k, f"mode=comment {smeta} "
                                          f"head={shown} reviewed={rv[:7]} "
                                          f"round={rounds + 1}/{MAX_REVIEW_ROUNDS} "
                                          + "; ".join(asks)))
                continue
            # The round for these layers has run (reboot() set the token) and
            # posted nothing on them: they are no longer owed.
            if it.get("rerequest_head") == token:
                it["new_layers"] = [pr for pr in owed if pr in waiting]
                if not it["new_layers"]:
                    it.pop("new_layers")
            # The request was withdrawn before reboot() acted on it.
            it.pop("pending_rerequest", None)
            if waiting:
                rows.append(("HOLD", k, f"mode=comment {smeta} hold=author -> "
                                        "draft: its review starts once it is ready"))
                continue
            # Pushed past our review: the bottom past reviewed_sha, or an upper
            # layer past our last review of it. A stack layer we approved, the
            # bottom included, is not re-reviewed, so its push does not count.
            bottom_done = it.get("stack") and own_decision(d, me) == "APPROVED"
            pushed = (not head.startswith(rv) and not bottom_done) or any(
                moved_past_review(ld, me) for _, ld in layers[1:]
                if own_decision(ld, me) != "APPROVED")
            if pushed:
                if it.get("head_seen") != sig:
                    it["head_seen"] = sig
                    it["head_seen_at"] = int(time.time())
                quiet_h = (int(time.time()) - int(it["head_seen_at"])) / 3600
                if it.get("push_acked") == sig:
                    rows.append(("HOLD", k, f"mode=comment {smeta} hold=author -> "
                                            "new commits acknowledged -> "
                                            "waiting on re-request"))
                elif quiet_h >= RE_REVIEW_QUIET_HOURS:
                    rows.append(("PUSHED", k, f"mode=comment {smeta} head={shown} "
                                              f"reviewed={rv[:7]} quiet={quiet_h:.0f}h hold=author "
                                              "-> waiting on re-request: pushed since our review"))
                else:
                    rows.append(("HOLD", k, f"mode=comment {smeta} hold=author -> "
                                            f"waiting on author (new commits "
                                            f"{quiet_h:.1f}h ago)"))
                continue
            # An agent that ended without a draft or a posted review: silence is not a wait.
            since = max(int(it.get("sent_at") or 0), int(it.get("added") or 0))
            none = it.get("draft_none") or {}
            no_review = not it.get("review_draft") and all(
                last_own_review(ld, me) is None for _, ld in layers)
            # A `review-draft --none` after this prompt is a decision, not a stall.
            if no_review and none and none.get("at", 0) >= since:
                rows.append(("HOLD", k, f"mode=comment {smeta} hold=author -> "
                                        f"no review: {none.get('reason') or 'none given'}"))
                continue
            if since and no_review and none.get("at", 0) < since \
                    and time.time() - since >= AGENT_STALL_MIN * 60:
                rows.append(("STALLED", k, f"mode=comment {smeta} head={shown} "
                                           f"quiet={(int(time.time()) - since) // 60}m "
                                           "-> review ended without a draft"))
                continue
            rows.append(("HOLD", k, f"mode=comment {smeta} hold=author -> "
                                    "waiting on author (not yours to merge)"))
            continue

        # the table prints head[:7] and mark-reviewed stores whatever it was
        # given, so compare by prefix rather than exact match
        if not rv or not cmp_head.startswith(rv):
            if rounds >= MAX_REVIEW_ROUNDS:
                rows.append(("CAPPED", k,
                             f"mode={it['mode']} {smeta} head={head[:7]} "
                             f"rounds={rounds}/{MAX_REVIEW_ROUNDS} cap=push "
                             f"-> round limit reached: head {head[:7]} "
                             "not reviewed"))
                continue
            rows.append(("REVIEW", k, f"mode={it['mode']} {smeta} "
                                      f"head={head[:7]} "
                                      f"reviewed={(it.get('reviewed_sha') or 'none')[:7]} "
                                      f"round={rounds + 1}/{MAX_REVIEW_ROUNDS}"))
        elif it["mode"] == "comment":
            # mark-reviewed runs right after the prompt is sent, so the sha
            # match alone does not mean the review is posted: while the session
            # is still running it is in flight and holds its slot. Once idle,
            # the review waits on the author, not on an agent -- no slot. It is
            # still tracked, so a new push brings back REVIEW.
            if live.get(sess, {}).get("state") == "running":
                rows.append(("WORKING", k, f"mode=comment {smeta} "
                                           "reviewing, not posted yet"))
            else:
                active -= 1
                rows.append(("HOLD", k, f"mode=comment {smeta} hold=author -> "
                                        "waiting on author (not yours to merge)"))
        else:
            checks = worst_checks([layer_detail(k, it, layer["pr"])
                                   for layer in it["stack"]]) \
                if it.get("stack") else checks_of(d)
            # The PR that merges first is the one that needs the review. Until
            # it lands the user cannot merge, so the card holds no slot, as a
            # comment PR waiting on its author does.
            first = layer_detail(k, it, it["stack"][0]["pr"]) \
                if it.get("stack") else d
            if it.get("stack") and not first:
                rows.append(("WORKING", k, f"mode=fix {smeta} "
                                           f"layer=#{it['stack'][0]['pr']} "
                                           "detail unavailable"))
                continue
            note = review_wait(first, me)
            overdue = None
            if note == "waiting on re-review":
                blocked = max(r.get("submittedAt") or ""
                              for r in review_blocks(first, me))
                overdue = rereview_hours(it, cmp_head, blocked)
            else:
                it.pop("rereview_wait", None)
            # First match wins. A draft waits on its author; failing CI needs
            # you; an overdue re-review needs a nudge; a review still owed waits
            # on its reviewer (no slot); otherwise it is yours to merge.
            if first.get("isDraft"):
                active -= 1
                rows.append(("HOLD", k, f"mode=fix {smeta} checks={checks} "
                                        "hold=author -> draft"))
            elif checks == "fail":
                rows.append(("READY", k, f"mode=fix {smeta} checks=fail ci=red "
                                         "-> CI is red; you or the agent must fix it"))
            elif overdue is not None:
                # Nothing re-requests a review by itself: once it has waited
                # too long, the user is asked to nudge, dismiss or merge. The
                # wait marker tells the dashboard to notify it on its own.
                rows.append(("READY", k, f"mode=fix {smeta} checks={checks} "
                                         "wait=overdue -> re-review overdue "
                                         f"({overdue:.0f}h): nudge the reviewer, "
                                         "dismiss the review or merge"))
            elif note:
                active -= 1
                rows.append(("HOLD", k, f"mode=fix {smeta} checks={checks} "
                                        f"hold=reviewer -> {note}"))
            elif need and REBASE_AUTO and checks in ("pass", "none") \
                    and not rebase_tried(it, head) \
                    and live.get(sess, {}).get("state") != "running":
                rows.append(("REBASE", k, f"mode=fix {smeta} checks={checks} "
                                          f"head={head[:7]} -> "
                                          f"{REBASE_WHY[need]}: octopilot rebases it"))
            else:
                verdict = f"-> needs a rebase: {REBASE_WHY[need]}" if need \
                    else "-> you merge"
                rows.append(("READY", k, f"mode=fix {smeta} checks={checks} "
                                         f"{verdict}"))

    # ---- candidates
    # prev_keys too: an issue re-keyed to its PR is still being worked on, and
    # proposing it again would let "go N" spawn a second agent on it.
    seen = set(items) | declined | {pk for it in items.values()
                                    for pk in it.get("prev_keys") or []}
    # The layers above a stack's bottom belong to its item: never their own
    # row, never a proposal.
    seen |= {f"{k.split('#')[0]}#{layer['pr']}" for k, it in items.items()
             for layer in it.get("stack") or []}
    # What a tracked item covers on GitHub is not proposed on its own: its
    # sub-issues, the PRs that close them, and the issues an open PR closes.
    owner_of = {root: k for k, it in items.items() for root in issue_roots(k, it)}
    owned = {}
    for root, found in subs.items():
        owner = owner_of.get(root)
        if owner is None:  # the item was dropped by this scan (GONE)
            continue
        for other in [*found["issues"], *found["prs"]]:
            owned.setdefault(other, owner)
    closing = {}
    for slug in home_repos:
        for pr in results.get(("prs", slug), []) or []:
            for issue in closed_issue_keys(pr):
                closing.setdefault(issue, []).append(key(slug, pr["number"]))
    folded = {}
    cand = {}

    asked = {key(pr["repo"], pr["number"]) for pr in results.get(("rr", "*"), []) or []}
    for slug in home_repos:
        for pr in results.get(("prs", slug), []) or []:
            if concerns_me(pr, me, asked):
                cand[key(slug, pr["number"])] = (slug, pr, mode_for(pr, me))
    for pr in results.get(("as", "*"), []) or []:
        k = key(pr["repo"], pr["number"])
        if k not in cand:
            cand[k] = (pr["repo"], pr, mode_for(pr, me))
    for pr in results.get(("rr", "*"), []) or []:
        k = key(pr["repo"], pr["number"])
        if k not in cand:
            cand[k] = (pr["repo"], pr, mode_for(pr, me))
    # Only in cloned repos: the rest (advisory forks, old experiments) would
    # flood the UNCLONED notes.
    for pr in results.get(("mine", "*"), []) or []:
        k = key(pr["repo"], pr["number"])
        if k not in cand and pr["repo"] in reg:
            cand[k] = (pr["repo"], pr, mode_for(pr, me))

    for k, (slug, pr, mode) in sorted(cand.items()):
        if k in seen:
            continue
        if k in owned and mode == "fix":
            folded[k] = owned[k]
            continue
        # Someone else's draft is not ready for review: it is listed once it is.
        if mode == "comment" and pr.get("isDraft"):
            continue
        # a session may already exist on this branch without being tracked
        branch = pr.get("headRefName")
        author = (pr.get("author") or {}).get("login", "?")
        title = (pr.get("title") or "")[:52]
        meta[k] = {"title": pr.get("title"), "url": pr.get("url"),
                   "author": author, "mode": mode, "item_kind": "pr"}
        # A review someone asked us for: it starts by itself and waits for a publish.
        req = "requested=1 " if mode == "comment" and k in asked else ""
        if req:
            meta[k]["requested"] = True
        if slug not in reg:
            rows.append(("UNCLONED", k, f"mode={mode} {req}{author} \"{title}\""))
            continue
        rows.append(("PROPOSE", k, f"mode={mode} {req}{author} \"{title}\""))

    for iss in ((sum((results.get(("iss", s), []) or [] for s in home_repos), []))
                + (results.get(("oi", "*"), []) or [])):
        k = key(iss["repo"], iss["number"], "issue")
        if k in seen:
            continue
        seen.add(k)
        if k in owned:
            folded[k] = owned[k]
            continue
        if closing.get(k):
            folded[k] = next((pk for pk in closing[k] if pk not in declined),
                             closing[k][0])
            continue
        meta[k] = {"title": iss.get("title"), "url": iss.get("url"),
                   "mode": "fix", "item_kind": "issue"}
        if iss["repo"] not in reg:
            rows.append(("UNCLONED", k, f"mode=fix issue \"{iss['title'][:52]}\""))
        else:
            rows.append(("PROPOSE", k, f"mode=fix issue \"{iss['title'][:52]}\""))
    if info is not None:
        info["folded"] = folded

    # ---- stale worktree sessions with no tracked item and no open PR
    tracked_sessions = {v.get("session") for v in items.values()}
    old = [(mp, br, s, session_age(s, live)) for (mp, br), s in sorted(by_branch.items())
           if s["id"] not in tracked_sessions and mp in path_to_slug]
    old = [c for c in old if c[3] >= STALE_HOURS * 3600]
    # A session on a non-home repo with a live PR is not stale. Its repo's PRs are read
    # only for this, so only the repos with such a session cost a call.
    open_branches = set()
    for slug in home_repos:
        for pr in results.get(("prs", slug), []) or []:
            open_branches.add((reg.get(slug, {}).get("path", "").rstrip("/"),
                               pr["headRefName"]))
    others = sorted({path_to_slug[mp] for mp, *_ in old} - set(home_repos))
    heads = {}
    if others:
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {slug: submit(ex, f"heads {slug}", HEADS_TTL, open_heads, slug)
                    for slug in others}
            heads = {slug: answer(f"heads {slug}", HEADS_TTL, fut)
                     for slug, fut in futs.items()}
    # A repo whose open PRs are unknown has no STALE notes: its sessions may have one.
    unknown = {slug for slug in home_repos if results.get(("prs", slug)) is None} \
        | {slug for slug, brs in heads.items() if brs is None}
    for slug, brs in heads.items():
        path = reg[slug]["path"].rstrip("/")
        for br in brs or []:
            open_branches.add((path, br))
    for mp, br, s, age in old:
        if (mp, br) in open_branches or path_to_slug[mp] in unknown:
            continue
        rows.append(("STALE", path_to_slug[mp],
                     f"branch={br} session={sid(s['id'])} "
                     "nopr "
                     f"idle={age // 3600}h"))

    # Sessions running on this machine that octopilot did not start. They are
    # real load even though they are not tracked, so the header shows them --
    # otherwise ACTIVE reads 0/6 while 15 agents are already running.
    untracked_sessions = [
        s2["id"] for (mp, br), s2 in by_branch.items()
        if s2["id"] not in tracked_sessions and mp in path_to_slug]
    untracked = len(untracked_sessions)
    if info is not None:
        info["untracked_sessions"] = untracked_sessions

    rows = [(kind, k, extra if k in carried else woke_note(
                items.get(k), kind, f"rebase={needs[k]} {extra}" if k in needs else extra))
            for kind, k, extra in rows]
    # A fresh row is what a card shows while GitHub is refused (see carried_row).
    for kind, k, extra in rows:
        if k in items and k not in carried:
            d = details.get(k)
            show = {"title": d.get("title"), "url": d.get("url"),
                    "checks": checks_of(d), "head": (d.get("headRefOid") or "")[:7],
                    "draft": bool(d.get("isDraft"))} if d else {}
            items[k]["last_row"] = {"kind": kind, "extra": extra, "at": int(now),
                                    "show": show}
    cache["reads"] = {name: got for name, got in cache["reads"].items()
                      if now - got["at"] < READS_MAX_AGE
                      and (name in asked_reads or not name.startswith(("pr ", "branch ")))}
    if save_cache:
        save_reads(cache)
    if carried or failed or backed_off:
        # Only the reads behind the pick list make the header say it is stale.
        lists = any(name.startswith(PICK_READS) for name in failed)
        state["github"] = github_record(prior, len(carried), lists, now, refused_until,
                                        backed_off)
    else:
        state.pop("github", None)
    state["items"] = items
    return rows, active, len(reg), untracked


# ------------------------------------------------------- render & spawn

def resolve_key(state, k):
    """Exact key, else an item that used to be known by it.

    An issue-driven item is re-keyed from owner/repo!ISSUE to owner/repo#PR the
    moment its PR appears, but the agent's prompt still carries the old key.
    Without this, its first claim-round after opening the PR fails and the
    round is never counted."""
    items = state.get("items", {})
    if k in items:
        return k
    for cand, it in items.items():
        if k in (it.get("prev_keys") or []):
            return cand
    return k


def split_key(k):
    """'owner/repo#123' -> (slug, 123, 'pr'); '...!123' -> (slug, 123, 'issue')"""
    if "#" in k:
        slug, num = k.split("#", 1)
        return slug, int(num), "pr"
    if "!" in k:
        slug, num = k.split("!", 1)
        return slug, int(num), "issue"
    if "?" in k:
        slug, name = k.split("?", 1)
        return slug, name, "investigate"
    raise SystemExit(f"bad key {k!r} (want owner/repo#PR, owner/repo!ISSUE "
                     f"or owner/repo?investigation)")


GH_WEB = "https://github.com"
# How long a card's epic and stack links are kept before GitHub is asked again.
LINKS_TTL = 3600
# Link lookups started per tick; the rest of the stale items wait for the next.
LINKS_PER_TICK = 8
# A GitHub issue or PR URL, or a bare owner/repo#N not part of a longer path.
REF = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull)/(\d+)\b"
                 r"|(?<![\w./-])([\w.-]+/[\w.-]+)#(\d+)\b")


def key_parts(k):
    """(slug, number, 'pr' or 'issue') of a PR or issue key; None for the rest."""
    if "?" in k:
        return None
    for sep, kind in (("#", "pr"), ("!", "issue")):
        slug, found, num = k.partition(sep)
        if found and num.isdigit():
            return slug, int(num), kind
    return None


def key_url(k):
    parts = key_parts(k)
    if not parts:
        return None
    slug, num, kind = parts
    return f"{GH_WEB}/{slug}/{'pull' if kind == 'pr' else 'issues'}/{num}"


def browse_url(k, it, own=None):
    """The page the card's browser action opens: its stack page, else its own PR
    or issue, else its epic, else a related one. None when there is none. A
    single PR opens itself; the epic is for the epic's card and investigations."""
    it = it or {}
    web = it.get("web") or {}
    slug = k.split("#")[0].split("!")[0].split("?")[0]
    prev = [key_url(pk) for pk in it.get("prev_keys") or []]
    for url in [web.get("stack"), own, key_url(k),
                f"{GH_WEB}/{slug}/pull/{it['pr']}" if it.get("pr") else None,
                web.get("epic"), key_url(it.get("handed_from") or ""),
                next((u for u in reversed(prev) if u), None)]:
        if url:
            return url
    for text in (it.get("question") or "", it.get("instructions") or ""):
        m = REF.search(text)
        if m:
            slug, num = m.group(1) or m.group(3), m.group(2) or m.group(4)
            return f"{GH_WEB}/{slug}/issues/{num}"
    return None


def links_sig(k, it):
    """What the card's links depend on: a new PR or stack layer looks them up again."""
    it = it or {}
    stack = ",".join(str(layer["pr"]) for layer in it.get("stack") or [])
    return f"{k}|{it.get('pr') or ''}|{stack}"


def links_stale(k, it, now):
    web = (it or {}).get("web")
    if not web or web.get("sig") != links_sig(k, it):
        return True
    return now - int(web.get("at") or 0) > LINKS_TTL


def issue_roots(k, it):
    """The issue keys a tracked item works on: its own and the keys it was re-keyed from."""
    roots = []
    for other in [k, *(it.get("prev_keys") or [])]:
        parts = key_parts(other)
        if parts and parts[2] == "issue" and other not in roots:
            roots.append(other)
    return roots


PR_CLOSERS = ("closedByPullRequestsReferences(first:10,includeClosedPrs:false)"
              "{nodes{number repository{nameWithOwner} state headRefName baseRefName "
              "createdAt author{login}}}")
ISSUE_SELECTION = ("{" + PR_CLOSERS + " subIssues(first:50){nodes{number "
                   "repository{nameWithOwner} " + PR_CLOSERS + "}}}")


def sub_issues(roots, errors=None):
    """{root: {"issues", "prs", "closers"}} for each issue root, from one GraphQL
    call; {} when it failed, and `errors` (a list) gets why. "closers" are the
    PRs that close the root or a sub-issue, as dicts with an epoch "created"."""
    selections = []
    for n, root in enumerate(roots):
        slug, num, _ = key_parts(root)
        owner, name = slug.split("/", 1)
        selections.append(f"r{n}: repository(owner:{json.dumps(owner)},"
                          f"name:{json.dumps(name)}){{issue(number:{num})"
                          f"{ISSUE_SELECTION}}}")
    query = "{" + " ".join(selections) + "}"
    # As in item_links: the data is the test, gh exits 1 when one alias fails.
    _, out, err = sh(["gh", "api", "graphql", "-f", f"query={query}"])
    try:
        data = json.loads(out).get("data") if out else None
    except (json.JSONDecodeError, AttributeError):
        data = None
    if not isinstance(data, dict):
        GH_FAILS.append(gh_failure(err))
        if errors is not None:
            errors.append(gh_failure(err))
        return {}
    found = {}
    for n, root in enumerate(roots):
        issue = (data.get(f"r{n}") or {}).get("issue")
        if not issue:
            continue
        # GitHub answers null for a node the token cannot see.
        subs = [s for s in (issue.get("subIssues") or {}).get("nodes") or [] if s]
        sub_keys = [key(s["repository"]["nameWithOwner"], s["number"], "issue")
                    for s in subs]
        closers = [{"number": p["number"], "repo": p["repository"]["nameWithOwner"],
                    "state": p["state"], "head": p["headRefName"],
                    "base": p["baseRefName"], "created": iso_epoch(p.get("createdAt")),
                    "author": (p.get("author") or {}).get("login"), "issue": issue_key}
                   for issue_key, node in [(root, issue), *zip(sub_keys, subs)]
                   for p in (node.get("closedByPullRequestsReferences") or {})
                   .get("nodes") or [] if p]
        found[root] = {
            "issues": sub_keys,
            "prs": list(dict.fromkeys(key(c["repo"], c["number"]) for c in closers)),
            "closers": closers}
    return found


def safe_sub_issues(roots, errors=None):
    """sub_issues, but a failure is an empty lookup, not a failed tick."""
    try:
        return sub_issues(roots, errors=errors)
    except Exception as e:
        if errors is not None:
            errors.append(str(e))
        return {}


def item_links(k, it):
    """The card's epic and stack page, from GitHub, as {"epic", "stack"}: None
    where the lookup failed, "" where there is none."""
    it = it or {}
    slug = k.split("#")[0].split("!")[0].split("?")[0]
    # Candidate issues in order: the item's own, the earlier keys, the one it
    # was handed from; then the issues each PR of its stack closes.
    issues = []
    for other in [k, *(it.get("prev_keys") or []), it.get("handed_from") or ""]:
        parts = key_parts(other)
        if parts and parts[2] == "issue" and parts[:2] not in issues:
            issues.append(parts[:2])
    prs = [pr for pr in [it.get("pr"), *(layer["pr"] for layer in
                                         it.get("stack") or [])] if pr]
    repos, refs = {}, []  # GraphQL selections per slug; (slug, alias, kind)
    for n, (s, num) in enumerate(issues):
        repos.setdefault(s, []).append(
            f"i{n}: issue(number:{num}){{url parent{{url}} "
            "subIssuesSummary{total}}")
        refs.append((s, f"i{n}", "issue"))
    for n, pr in enumerate(prs):
        repos.setdefault(slug, []).append(
            f"p{n}: pullRequest(number:{pr}){{closingIssuesReferences(first:5)"
            "{nodes{url parent{url} subIssuesSummary{total}}}}")
        refs.append((slug, f"p{n}", "pr"))
    epic = ""
    if repos:
        query = "{" + " ".join(
            f"r{i}: repository(owner:{json.dumps(s.split('/')[0])},"
            f"name:{json.dumps(s.split('/')[1])}){{{''.join(sel)}}}"
            for i, (s, sel) in enumerate(repos.items())) + "}"
        # gh exits 1 when one alias does not resolve, but still prints the data
        # of the others: the exit code is not the test, the data is.
        _, out, _ = sh(["gh", "api", "graphql", "-f", f"query={query}"])
        try:
            data = json.loads(out).get("data") if out else None
        except (json.JSONDecodeError, AttributeError):
            data = None
        if not isinstance(data, dict):
            epic = None
        else:
            index = {s: f"r{i}" for i, s in enumerate(repos)}
            nodes = []
            for s, alias, kind in refs:
                repo = data.get(index[s]) or {}
                node = repo.get(alias) or {}
                if kind == "pr":
                    node = node.get("closingIssuesReferences") or {}
                    nodes.extend(node.get("nodes") or [])
                elif node:
                    nodes.append(node)
            for node in nodes:
                if node.get("parent"):
                    epic = node["parent"]["url"]
                    break
                if (node.get("subIssuesSummary") or {}).get("total"):
                    epic = node["url"]
                    break
    stack = ""
    if it.get("pr"):
        layers = gh_json(["api", f"repos/{slug}/stacks?pull_request={it['pr']}"],
                         default=None)
        dicts = [s for s in layers or [] if isinstance(s, dict)] \
            if isinstance(layers, list) else None
        if dicts is None:
            stack = None
        elif dicts:
            picked = next((s for s in dicts if s.get("open")), dicts[0])
            stack = f"{GH_WEB}/{slug}/stack/{picked['number']}" \
                if "number" in picked else None
    return {"epic": epic, "stack": stack}


def safe_links(k, it):
    """item_links, but a failure is a failed lookup, not a failed tick."""
    try:
        return item_links(k, it)
    except Exception:
        return {"epic": None, "stack": None}


def link_offset(k):
    """A stable share of the TTL, so items looked up together do not expire together."""
    return zlib.crc32(k.encode()) % (LINKS_TTL // 2)


def issue_context(slug, number, body_max=8000, comment_max=1500, keep=8):
    """The issue, verbatim, for splicing into the prompt.

    Fetched here rather than summarised: a paraphrase of a requirement is lossy
    in exactly the way that matters, and an agent that reads only the title and
    body misses the discussion, which often lives in the comments.

    Body and comments get separate budgets. A single overlong body must never
    be able to push the comments out -- the comments are the part the
    agent has not seen, so they are the last thing to drop.
    """
    d = gh_json(["issue", "view", str(number), "-R", slug, "--json",
                 "number,title,body,labels,comments"], default=None)
    if not d:
        return ""

    def clip(text, limit, hint):
        text = (text or "").strip()
        if len(text) <= limit:
            return text
        return text[:limit] + f"\n\n[...{hint} truncated at {limit} chars]"

    out = [f"### {slug}#{d['number']}: {d.get('title') or ''}"]
    labels = ", ".join(l.get("name", "") for l in (d.get("labels") or []))
    if labels:
        out.append(f"labels: {labels}")
    out += ["", clip(d.get("body"), body_max, "body") or "_(no description)_"]

    comments = d.get("comments") or []
    dropped = max(0, len(comments) - keep)
    if dropped:
        out += ["", f"[{dropped} earlier comment(s) omitted -- read them with "
                    f"`gh issue view {number} -R {slug} --comments`]"]
    for c in comments[-keep:]:
        who = (c.get("author") or {}).get("login", "?")
        when = (c.get("createdAt") or "")[:10]
        out += ["", f"--- comment by {who} ({when}) ---",
                clip(c.get("body"), comment_max, "comment")]
    return "\n".join(out)


COMMENT_REVIEWS = ("review-comment", "re-review", "review-stack")


# The user's own words. They are quoted in after the sweep below, so a {{NAME}}
# they typed comes out as typed.
VERBATIM = ("INSTRUCTIONS", "MESSAGE", "NEWS")


def quote(text):
    """The user's words as a quote block, each line after "> ". A "Prompter notes:" line
    and what follows it are the prompter's, so they stay outside the block."""
    words, notes = (re.split(r"^(?=Prompter notes:)", text, maxsplit=1, flags=re.M) + [""])[:2]
    block = "\n".join(("> " + line).rstrip() for line in words.rstrip().splitlines())
    return "\n\n".join(part for part in (block, notes.strip()) if part)


def render_prompt(name, subs):
    pdir = os.environ.get("PROMPT_DIR") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "prompts")
    path = os.path.join(pdir, name if name.endswith(".md") else name + ".md")
    with open(path) as fh:
        body = fh.read()
    words = {k: subs[k] for k in VERBATIM if subs.get(k)}
    spliced = {k: f"\0{k}\0" for k in words}
    if "INSTRUCTIONS" in words:
        # The frame says how the instructions bind: a comment review may not lift its rules,
        # and an epic's orchestrator may not implement whatever the user asks.
        frame = "instructions.md"
        if name == "epic":
            frame = "instructions-epic.md"
        elif name in COMMENT_REVIEWS:
            frame = "instructions-review.md"
        with open(os.path.join(pdir, "shared", frame)) as fh:
            spliced["INSTRUCTIONS"] = fh.read().strip() + "\n\n" + spliced["INSTRUCTIONS"] \
                + "\n\n"
    with open(os.path.join(pdir, "shared", "pr-hygiene.md")) as fh:
        subs.setdefault("HYGIENE", fh.read().strip())
    with open(os.path.join(pdir, "shared", "branch-sync.md")) as fh:
        subs.setdefault("BRANCH_SYNC", fh.read().strip())
    # {{LOOP}} is only substituted for templates that actually carry it, so
    # review-comment.md (someone else's branch) never gets a push loop. Only
    # address-feedback on a stack layer gets the stack loop: it restacks and
    # pushes the layers above, and the feedback stays on its one PR.
    stacked = name == "address-feedback" and bool(subs.get("STACK"))
    if "{{LOOP}}" in body:
        loop = "stack-loop.md" if stacked else "agent-loop.md"
        with open(os.path.join(pdir, "shared", loop)) as fh:
            subs.setdefault("LOOP", fh.read().strip())
    # The stack-only wording: a sync before anything else, and a restack with
    # one atomic push in place of the plain push. Both empty for a plain PR.
    if stacked:
        with open(os.path.join(pdir, "shared", "stack-feedback.md")) as fh:
            subs.setdefault("STACK_FEEDBACK", "\n" + fh.read().strip() + "\n")
        with open(os.path.join(pdir, "shared", "stack-push.md")) as fh:
            subs.setdefault("STACK_PUSH", " " + fh.read().strip())
    if "{{STACK_LOOP}}" in body:
        with open(os.path.join(pdir, "shared", "stack-loop.md")) as fh:
            subs.setdefault("STACK_LOOP", fh.read().strip())
    # Read whenever the file exists, as MERGE is: REQUESTS sits inside the
    # LOOP and STACK_LOOP fragments as well as in investigate-readonly.
    requests = os.path.join(pdir, "shared", "requests.md")
    if os.path.exists(requests):
        with open(requests) as fh:
            subs.setdefault("REQUESTS", fh.read().strip())
    # The review prompts' draft rules, read whenever the file exists, as REQUESTS is.
    draft = os.path.join(pdir, "shared", "review-draft.md")
    if os.path.exists(draft):
        with open(draft) as fh:
            subs.setdefault("DRAFT", fh.read().strip())
    # An epic's child gets the epic-child fragment; {{EPIC_KEY}} is filled here, not by
    # the pass below, so it does not depend on the order of subs.
    fragment = os.path.join(pdir, "shared", "epic-child.md")
    if subs.get("EPIC_KEY") and os.path.exists(fragment):
        with open(fragment) as fh:
            text = fh.read().strip().replace("{{EPIC_KEY}}", subs["EPIC_KEY"])
        subs.setdefault("EPIC", text + "\n\n")
    # Set unconditionally: FIND_MODEL and VERIFY_MODEL also live inside the
    # LOOP fragment, not only in the template body, so an `in body` test would
    # never fire.
    subs.setdefault("FIND_MODEL", MODEL_REVIEW_FIND)
    subs.setdefault("VERIFY_MODEL", MODEL_REVIEW_VERIFY)
    # Read whenever the file exists, for the same reason: MERGE may sit inside
    # the LOOP fragment. Without the file the sweep below strips the placeholder.
    merge = os.path.join(pdir, "shared", "merge-result.md")
    if os.path.exists(merge):
        with open(merge) as fh:
            subs.setdefault("MERGE", fh.read().strip())
    # A conflicting merge of someone else's PR is still reviewed, as its own
    # diff; the user's own PR is rebased onto its base first.
    conflict = "merge-conflict-review.md" if name in COMMENT_REVIEWS \
        else "merge-conflict.md"
    conflict = os.path.join(pdir, "shared", conflict)
    if os.path.exists(conflict):
        with open(conflict) as fh:
            subs.setdefault("MERGE_CONFLICT", fh.read().strip())
    if "{{CONTEXT}}" in body and "CONTEXT" not in subs and subs.get("ISSUE") \
            and subs.get("REPO"):
        subs["CONTEXT"] = issue_context(subs["REPO"], subs["ISSUE"])
    # Fail before the KEY autofill below, which would turn a layer's PR into
    # its own key instead of the stack's.
    if name in ("adopt-stack", "rebase-stack"):
        required = ("STACK", "KEY")
    elif name == "review-stack":
        required = ("STACK",)
    elif name == "address-feedback" and subs.get("STACK"):
        required = ("KEY",)
    else:
        required = ()
    missing = [k for k in required if not subs.get(k)]
    if missing:
        hint = "" if missing == ["STACK"] else \
            " (a stack item's KEY is its bottom PR's key)"
        raise SystemExit(f"render {name} needs {' and '.join(missing)}{hint}")
    if "KEY" not in subs and subs.get("REPO"):
        if subs.get("PR"):
            subs["KEY"] = f"{subs['REPO']}#{subs['PR']}"
        elif subs.get("ISSUE"):
            subs["KEY"] = f"{subs['REPO']}!{subs['ISSUE']}"
    subs.setdefault("REVIEW_CMD", os.environ.get("REVIEW_CMD", "/review"))
    if name in COMMENT_REVIEWS:
        subs.setdefault("REVIEW_LEVEL",
                        os.environ.get("REVIEW_LEVEL_COMMENT", "medium"))
    subs.setdefault("REVIEW_LEVEL", os.environ.get("REVIEW_LEVEL", "high"))
    subs.setdefault("REVIEW_LEVEL_FOLLOWUP",
                    os.environ.get("REVIEW_LEVEL_FOLLOWUP", "high"))
    # Shared fragments are spliced in FIRST: they carry their own {{REPO}},
    # {{PR}} and {{BRANCH}} placeholders, and if they were substituted in the
    # same pass as everything else those would survive the pass and then be
    # stripped to empty by the sweep below -- yielding `gh pr checks  -R  `.
    for frag in ("CONTEXT", "EPIC", "LOOP", "STACK_LOOP", "REQUESTS", "DRAFT", "MERGE",
                 "MERGE_CONFLICT", "HYGIENE", "STACK_FEEDBACK", "STACK_PUSH", "BRANCH_SYNC"):
        if frag in subs:
            body = body.replace("{{" + frag + "}}", str(subs[frag]))
    for k, v in {**subs, **spliced}.items():
        if k in ("CONTEXT", "EPIC", "LOOP", "STACK_LOOP", "REQUESTS", "DRAFT", "MERGE",
                 "MERGE_CONFLICT", "HYGIENE", "STACK_FEEDBACK", "STACK_PUSH", "BRANCH_SYNC"):
            continue
        body = body.replace("{{" + k + "}}", str(v))
    body = re.sub(r"\{\{[A-Z_]+\}\}", "", body)
    for k, text in words.items():
        body = body.replace(f"\0{k}\0", quote(text))
    return body.strip()


def drafts_text(draft):
    """One line per drafted layer, bottom to top, for publish-review.md."""
    return "\n".join(
        f"- #{layer['pr']}: payload `{layer['file']}`, commit_id {layer['head']}, "
        f"{layer['event']}, {plural(layer['comments'], 'comment')}"
        for layer in draft["layers"])


def render_for(state, template, subs):
    """The prompt `template` renders to for `subs`, with the facts of the item
    it is for (KEY, question, branch, stack, read-only) filled in from state.
    Works on a copy of `subs`, so a queued entry is never saved with the item's facts;
    the caller's own KEY=VAL values win over the item's."""
    subs = dict(subs)
    if "KEY" not in subs and subs.get("REPO") and subs.get("PR"):
        # BOOTING rows send no KEY: a layer's PR resolves to its stack.
        found = item_key_for(state, subs["REPO"], subs["PR"])
        if found:
            subs["KEY"] = found
    it_ = state.get("items", {}).get(subs.get("KEY", ""), {})
    if it_.get("question"):
        subs.setdefault("QUESTION", it_["question"])
        subs.setdefault("BRANCH", it_.get("branch", ""))
    if it_.get("stack"):
        subs.setdefault("STACK", stack_text(it_["stack"]))
    if it_.get("review_draft"):
        # publish-review.md lists the drafted layers and compares reviews with the drafted time.
        draft = it_["review_draft"]
        # The base the review ran against, as the review prompts get it from the registry.
        base = state.get("registry", {}).get(split_key(subs["KEY"])[0], {}).get("base", "main")
        subs.setdefault("BASE", base)
        subs.setdefault("DRAFTS", drafts_text(draft))
        subs.setdefault("DRAFTED_AT",
                        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(draft["at"])))
    if it_.get("handed_from"):
        # The value carries its own blank line, so an unset ORIGIN leaves no gap.
        subs.setdefault("ORIGIN", "Handed off by session "
                        f"{it_['handed_from']} on the user's word.\n\n")
    # A read-only item never gets a prompt that tells it to commit and
    # open a PR, whatever template the caller asked for.
    tmpl = "investigate-readonly" if it_.get("read_only") and \
        template not in ("message", "message-epic", "resume") else template
    # A child of an epic is told which epic it is in; the news goes to the orchestrator.
    if it_.get("parent"):
        subs.setdefault("EPIC_KEY", it_["parent"])
    if template == "epic-news":
        subs.setdefault("NEWS", "\n".join((it_.get("epic") or {}).get("news") or []))
    # The user's words that started the item go in its first prompt only: once one
    # has gone out, later prompts leave them out.
    if it_.get("instructions") and not it_.get("instructions_sent"):
        subs.setdefault("INSTRUCTIONS", it_["instructions"])
    return render_prompt(tmpl, subs)


def resolve_mode(slug, num, kind, me):
    """Re-derived here, never taken on trust from the caller."""
    if kind in ("issue", "investigate"):
        return "fix"
    d = gh_json(["pr", "view", str(num), "-R", slug, "--json",
                 "author,assignees"],
                default={}) or {}
    return mode_for(d, me)


def find_session(repo_path, branch):
    for s in all_sessions()[0]:
        wt = s.get("worktree") or {}
        if (wt.get("main_repo_path") or "").rstrip("/") == repo_path.rstrip("/") \
                and wt.get("branch") == branch:
            return s
    return None


def flag_value(args, flag):
    """The word after `flag` in argv, or None when the flag is absent."""
    if flag not in args:
        return None
    i = args.index(flag)
    if i + 1 >= len(args):
        raise SystemExit(f"{flag} needs a value")
    return args[i + 1]


def parse_stack(spec):
    """'704:payg/0-prep 705:payg/1-foundation' -> [{pr, branch}], bottom up."""
    layers = []
    for part in spec.split():
        num, _, branch = part.partition(":")
        if not num.isdigit() or not branch:
            raise SystemExit(f"bad --stack entry {part!r} (want PR:branch)")
        layers.append({"pr": int(num), "branch": branch})
    if len(layers) < 2:
        raise SystemExit("--stack needs at least two PR:branch entries")
    if len({layer["pr"] for layer in layers}) != len(layers):
        raise SystemExit("--stack lists a PR twice")
    return layers


def check_stack(slug, num, branch, base, layers, me):
    """Refuses unless the layers are open PRs chained bottom to top onto base.
    -> each layer's mode, bottom up. One gh call covers the whole repo."""
    if layers[0] != {"pr": num, "branch": branch}:
        raise SystemExit(f"the first --stack entry must be {num}:{branch}, "
                         "the PR this key names")
    open_prs = {r["number"]: r for r in gh_json(
        ["pr", "list", "-R", slug, "--state", "open", "--limit", "200",
         "--json", PR_FIELDS], default=[]) or []}
    modes, below = [], base
    for layer in layers:
        pr = open_prs.get(layer["pr"])
        if pr is None:
            raise SystemExit(f"#{layer['pr']} is not an open PR in {slug}")
        if pr.get("headRefName") != layer["branch"]:
            raise SystemExit(f"#{layer['pr']} is on {pr.get('headRefName')}, "
                             f"not {layer['branch']}")
        if pr.get("baseRefName") != below:
            raise SystemExit(f"#{layer['pr']} targets {pr.get('baseRefName')}, "
                             f"not {below}: the stack is not chained")
        modes.append(mode_for(pr, me))
        below = layer["branch"]
    return modes


def spawn_item(state, key_, branch, title, new_branch, question=None,
               read_only=False, stack_spec=None, origin=None, instructions=None,
               epic=None, parent=None):
    """Create the item's worktree and session, and track it. `parent` is the epic whose
    session it is. `origin` is the key of
    the session that handed this one over (handed_from). `instructions` are the
    user's words for its first prompt (go <key> -- <text>). `epic` is the issue's
    title for an epic's orchestrator: the key must be an issue, and the item holds
    the epic's record.

    Raises SystemExit on a refusal (unknown repo, a stack that does not check
    out, a session already open on the branch), on a failed git fetch, and when
    the host cannot start the session. A host failure can come after
    add_worktree has created the worktree, which is left in place.

    -> {"ok", "error", "key", "template", "base", "slug", "prev", "stack",
    "warning", "note", "model"}: ok is always True here (refusals raise), template
    is the prompt to render, prev the sha a re-review follows (or None), stack the
    parsed layers (or None), warning the host's startup warning (or None), note
    what the host did instead of what was asked (or None)."""
    me = whoami(state)
    slug, num, kind = split_key(key_)
    if epic is not None and kind != "issue":
        raise SystemExit(f"an epic is an issue: {key_} is not one")
    reg = state.get("registry", {})
    if slug not in reg:
        raise SystemExit(f"{slug} is not in the registry -- no local clone under "
                         f"CLONE_ROOTS ({' '.join(CLONE_ROOTS)}). Clone it first.")
    path = reg[slug]["path"]
    # Pruned, so a deleted base is not still listed as origin's.
    code, _, err = sh(["git", "fetch", "--prune", "origin"], cwd=path, timeout=180)
    if code != 0:
        raise SystemExit(f"git fetch failed in {path}: {err}")
    base = registry_base(state, slug)
    mode = resolve_mode(slug, num, kind, me)

    # Validated before anything is created: a refused stack creates nothing (no worktree,
    # session or item).
    stack = None
    if stack_spec is not None:
        if kind != "pr" or new_branch:
            raise SystemExit("--stack takes an existing PR key, without --new")
        stack = parse_stack(stack_spec)
        modes = check_stack(slug, num, branch, base, stack, me)
        not_mine = [f"#{layer['pr']}" for layer, m in zip(stack, modes)
                    if m != "fix"]
        if not_mine and len(not_mine) < len(stack):
            raise SystemExit(f"mixed stack: {' '.join(not_mine)} not yours "
                             "(mode=comment). A stack is all yours or none of "
                             "it: spawn the yours and the others separately")
        held = {layer["pr"] for k2, it2 in state.get("items", {}).items()
                if k2 != key_ and k2.startswith(slug + "#")
                for layer in it2.get("stack") or [{"pr": it2.get("pr")}]}
        busy = [f"#{layer['pr']}" for layer in stack[1:] if layer["pr"] in held]
        if busy:
            raise SystemExit(f"{' '.join(busy)} already tracked by octopilot")

    if new_branch:
        sh(["git", "pull", "--ff-only"], cwd=path, timeout=180)

    if find_session(path, branch):
        raise SystemExit(f"a session already exists on {branch} in {slug}")

    # Someone else's PR the user already reviewed (possibly before a detach)
    # gets a follow-up, not a second full review.
    reviewed = None
    if kind == "pr" and mode == "comment" and not stack:
        reviewed = last_own_review(pr_detail(slug, num), me)
    tmpl = {"issue": "work", "investigate": "investigate"}.get(
        kind, "review-fix" if mode == "fix" else "review-comment")
    if epic is not None:
        tmpl = "epic"
    if reviewed:
        tmpl = "re-review"
    if stack:
        tmpl = "adopt-stack" if mode == "fix" else "review-stack"
    if read_only:
        tmpl = "investigate-readonly"
    model = MODEL_FOR.get(tmpl, "")

    host = spawn_host(key_, path, base, branch, title, new_branch, model)

    item = {"mode": mode, "branch": branch, "pr": num if kind == "pr" else None,
            "reviewed_sha": reviewed, "phase": "working", "added": int(time.time()),
            "driver": "agent" if mode == "fix" else "orchestrator"}
    item.update({k: v for k, v in host.items() if k not in ("warning", "note")})
    item.update({"model": model, "title": title})
    if stack:
        item["stack"] = stack
    if question:
        item["question"] = question
    if read_only:
        item["read_only"] = True
    if origin:
        item["handed_from"] = origin
    if instructions:
        item["instructions"] = instructions
    if epic is not None:
        item["epic"] = epic_module.new_record(epic)
    if parent:
        item["parent"] = parent
    state["items"][key_] = item
    save(state)
    log_event("spawn", key_, mode=mode, branch=branch, session=item["session"],
              title=title)
    return {"ok": True, "error": None, "key": key_, "template": tmpl, "base": base,
            "slug": slug, "prev": reviewed, "stack": stack,
            "warning": host.get("warning"), "note": host.get("note"),
            "model": model}


def spawn(state, key_, branch, title, new_branch, question=None,
          read_only=False, stack_spec=None):
    """spawn <key> <branch> <title> [--new] [--stack "PR:branch ..."]: prints
    what the caller needs to send the first prompt."""
    r = spawn_item(state, key_, branch, title, new_branch, question=question,
                   read_only=read_only, stack_spec=stack_spec)
    it = state["items"][key_]
    where = f"agent={it['agent']} worktree={it['worktree']}"
    print(f"spawned {key_} mode={it['mode']} branch={branch} "
          f"session={it['session']} {where} model={r['model'] or 'default'}")
    if r["note"]:
        print(f"NOTE: {r['note']}")
    if r["warning"]:
        print(f"WARNING: {r['warning']}")
    tmpl, prev = r["template"], r["prev"]
    print(f"next: `$A send {key_} ...` with the '{tmpl}' prompt"
          + (" (PREV= from the last line)" if prev else ""))
    prev_arg = f" PREV={prev}" if prev else ""
    print(f"PROMPT_TEMPLATE={tmpl} BASE={r['base']} REPO={r['slug']}{prev_arg}")
    if r["stack"]:
        print(f"STACK=\"{stack_text(r['stack'])}\"")
    return 0


def stack_text(stack):
    """[{pr, branch}] -> '704:payg/0-prep 705:payg/1-foundation' (STACK=)."""
    return " ".join(f"{layer['pr']}:{layer['branch']}" for layer in stack)


def item_key_for(state, slug, pr):
    """The key of the item at slug#pr, or else of the stack item that has
    slug#pr as a layer (a layer is never an item of its own); '' for neither."""
    items = state.get("items") or {}
    k = key(slug, pr)
    if k in items:
        return k
    for k_, it in items.items():
        if k_.startswith(f"{slug}#") and any(
                str(layer["pr"]) == str(pr) for layer in it.get("stack") or []):
            return k_
    return ""


def worktree_dir(repo, branch):
    """<repo>/.worktrees/<branch with / as ->."""
    return os.path.join(repo.rstrip("/"), ".worktrees", branch.replace("/", "-"))


def agent_name(key_):
    """A herdr agent name ([a-z][a-z0-9_-]{0,31}) unique among live agents:
    ap-<repo>-<number>, e.g. ap-vocdoni-app-1782."""
    slug, num, _ = split_key(key_)
    base = re.sub(r"[^a-z0-9_-]+", "-",
                  f"ap-{slug.split('/', 1)[-1]}-{num}".lower()).strip("-")
    taken = {a.get("agent") for a in all_agents()}
    name, n = base[:32], 2
    while name in taken:
        sfx = f"-{n}"
        name, n = base[:32 - len(sfx)] + sfx, n + 1
    return name


def add_worktree(path, base, branch, new_branch, pr=None):
    """Create the branch's worktree with git, not `herdr worktree create` (that
    makes a local branch off HEAD for an origin-only PR). A fork PR's branch is
    not on origin, so it is fetched from pull/<pr>/head. -> the worktree's path."""
    wt = worktree_dir(path, branch)
    porcelain = sh(["git", "worktree", "list", "--porcelain"], cwd=path)[1]
    if f"worktree {wt}" not in porcelain.splitlines():
        if new_branch:
            args = ["git", "worktree", "add", "--no-track", "-b", branch, wt,
                    f"origin/{base}"]
        elif sh(["git", "rev-parse", "--verify", "--quiet",
                 f"refs/heads/{branch}"], cwd=path)[0] == 0:
            args = ["git", "worktree", "add", wt, branch]
        elif pr and sh(["git", "rev-parse", "--verify", "--quiet",
                        f"refs/remotes/origin/{branch}"], cwd=path)[0] != 0:
            code, out, err = sh(["git", "fetch", "origin",
                                 f"pull/{pr}/head:{branch}"], cwd=path, timeout=180)
            if code != 0:
                raise SystemExit(f"git fetch pull/{pr}/head failed: {err or out}")
            args = ["git", "worktree", "add", wt, branch]
        else:
            args = ["git", "worktree", "add", "--track", "-b", branch, wt,
                    f"origin/{branch}"]
        code, out, err = sh(args, cwd=path, timeout=180)
        if code != 0:
            raise SystemExit(f"git worktree add failed: {err or out}")
    return wt


def spawn_host(key_, path, base, branch, title, new_branch, model):
    """git worktree, then a session on OCTOPILOT_BACKEND running a named claude."""
    backend = spawn_backend()
    _, num, kind = split_key(key_)
    wt = add_worktree(path, base, branch, new_branch, num if kind == "pr" else None)
    return backend.spawn(key_, path, wt, title, model)


def siblings(state, slug, exclude=None):
    """Tracked mode=fix items in `slug` with an open PR -- the repo's other open
    fix PRs. mode=comment items are never included: they are other people's
    branches and must not be pushed to."""
    out = []
    for k, it in sorted(state.get("items", {}).items()):
        if k == exclude:
            continue
        if not k.startswith(slug + "#") and not k.startswith(slug + "!"):
            continue
        if it.get("mode") != "fix" or not it.get("pr") or not it.get("session"):
            continue
        out.append((k, it))
    return out


def print_sibling_rows(rows, base):
    if not rows:
        print("SIBLINGS: none")
        return
    print("SIBLINGS:")
    for k, it in rows:
        # A trailing `stack` marks a sibling that needs rebase-stack, not rebase.
        marker = " stack" if it.get("stack") else ""
        print(f"  {it['session']} {it['branch']} {it['pr']} {base} {k}{marker}")


def print_siblings(state, slug, exclude=None):
    base = state.get("registry", {}).get(slug, {}).get("base", "main")
    print_sibling_rows(siblings(state, slug, exclude), base)


def plural(n, noun):
    """'1 commit', '2 commits': noun in its singular form."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def item_worktree(it, sessions=None):
    """The worktree removing item `it` deletes: the one it records, else its
    session's folder (items added by `track` record none). `sessions` is a list
    of {id, path} the caller has; without it all_sessions() is read."""
    if it.get("worktree"):
        return it["worktree"]
    if not it.get("session"):
        return None
    if sessions is None:
        sessions, _, _ = all_sessions()
    return next((s.get("path") for s in sessions
                 if s.get("id") == it.get("session")), None)


def worktree_unsaved(wt, pr_head=None, timeout=3):
    """-> (dirty_lines, unpushed_n, error): unsaved files, and commits on no remote.
    Commits under pr_head count as pushed (a fork PR's head is fetched, not tracked).
    A git error is error and the counts void. `timeout` is each git call's wait."""
    if not wt or not os.path.isdir(wt):
        return [], 0, ""
    code, status, err = sh(["git", "status", "--porcelain"], cwd=wt, timeout=timeout)
    if code != 0:
        return [], 0, err or "git status failed"
    dirty = status.splitlines()
    rev = ["--not", "--remotes"]
    if pr_head and sh(["git", "cat-file", "-e", f"{pr_head}^{{commit}}"],
                      cwd=wt, timeout=timeout)[0] == 0:
        rev.append(pr_head)
    code, count, err = sh(["git", "rev-list", "--count", "HEAD", *rev],
                          cwd=wt, timeout=timeout)
    if code != 0:
        return [], 0, err or "git rev-list failed"
    return dirty, int(count or 0), ""


def cleanup_item(state, key_, event="cleanup", **fields):
    """Remove an item's session and worktree, then untrack it. A merged item is
    marked handled; `event` names the log entry (remove for a request's removal,
    with its extra fields, such as by=).

    -> {"ok", "error", "msg", "discard_error", "siblings", "base"}: error is the
    refusal (untracked item); msg is the text the CLI prints for it, including
    the failed discard line; discard_error is the backend's message when its
    discard failed, which does not stop the cleanup; siblings are the repo's other
    open fix PRs afterwards and base the repo's base branch."""
    it = state.get("items", {}).get(key_)
    if not it:
        return {"ok": False, "error": f"{key_} is not tracked; nothing to clean up",
                "msg": None, "discard_error": None, "siblings": [], "base": None}
    lines, discard_error = [], None
    sess = it.get("session")
    backend = backend_for(sess)
    # A parked terminal keeps its claude running in no tab: end it before its
    # worktree goes, or keep the item tracked when that fails.
    killed = kill_parked(it, sess)
    if killed:
        pane, code, raw = killed
        if code != 0:
            return {"ok": False, "msg": None, "siblings": [], "base": None,
                    "discard_error": None,
                    "error": f"could not end parked terminal {pane}: {raw}; "
                             f"{key_} stays tracked"}
        lines.append(f"hc kill {pane}: ok")
    if backend:
        code, raw = backend.discard(sess, it.get("worktree"))
        lines.append(f"{remove_label_for(backend, sess)} {sess}: "
                     f"{'ok' if code == 0 else raw}")
        if code != 0:
            discard_error = raw
    chat = epic_chat_close(it)
    if chat:
        lines.append(chat)
    if event == "cleanup" and key_ not in state["handled_merges"]:
        state["handled_merges"].append(key_)
    # An agent's removal passes its `by`; the user's (the prompter's, Del's) does not.
    if event == "remove" and not fields.get("by"):
        epic_module.removed_by_user(state, key_, it)
    drop_draft(it)
    state["items"].pop(key_, None)
    slug = key_.split("#")[0].split("!")[0]
    base = registry_base(state, slug, strict=False)
    save(state)
    log_event(event, key_, **fields)
    lines.append(f"{'cleaned up' if event == 'cleanup' else 'removed'} {key_}")
    return {"ok": True, "error": None, "msg": "\n".join(lines),
            "discard_error": discard_error, "siblings": siblings(state, slug),
            "base": base}


def cleanup(state, key_):
    """cleanup <key>: remove a merged item's session and worktree."""
    r = cleanup_item(state, key_)
    if not r["ok"]:
        print(r["error"], file=sys.stderr)
        return 1
    print(r["msg"])
    print_sibling_rows(r["siblings"], r["base"])
    return 0


def force_remove(state, key_):
    """force-remove <key>: the dashboard's Del, which removes the item even with
    unsaved work (the dashboard has warned first). Logged as remove, not cleanup:
    the item was not merged, so the kitchen does not serve it."""
    r = cleanup_item(state, key_, event="remove", forced=True)
    if not r["ok"]:
        print(r["error"], file=sys.stderr)
        return 1
    print(r["msg"])
    return 0


def restack_item(state, k):
    """Drop a stack's merged bottom layers and re-key the item to the new
    bottom. Its session and worktree stay; everything else on the item moves
    with it. A single layer left is no stack: the item becomes a plain PR.

    -> {"ok", "error", "new_key", "template", "subs", "siblings"}: error is the
    refusal the CLI prints (stderr); on success template and subs are the next
    prompt to render, and siblings the repo's other open fix PRs, without the item."""
    def refused(error):
        return {"ok": False, "error": error, "new_key": None, "template": None,
                "subs": {}, "siblings": [], "base": None}

    k = resolve_key(state, k)
    it = state.get("items", {}).get(k)
    if it is None:
        return refused(f"unknown item {k}")
    if not it.get("stack"):
        return refused(f"{k} is not a stack")
    if it.get("mode") != "fix":
        return refused(f"{k} is mode={it.get('mode')}: never restacked, nothing "
                       "of theirs is pushed to")
    slug = k.split("#")[0]
    # Asked again rather than taken from the row: the row is one tick old.
    merged, left = stack_rest(it, lambda pr: pr_detail(slug, pr))
    if not merged:
        return refused(f"{k}: the bottom PR is not merged; nothing to restack")
    if not left:
        return refused(f"{k}: every layer is merged; cleanup takes it from here")
    nxt = left[0]
    nk = key(slug, nxt["pr"])
    if nk in state["items"]:
        return refused(f"{nk} is already tracked")
    nxt_d = pr_detail(slug, nxt["pr"])
    if nxt_d is None:
        return refused(f"{k}: gh pr view failed for #{nxt['pr']}")
    if nxt_d.get("state") == "MERGED":
        return refused(f"{k}: #{nxt['pr']} is merged too; the next tick restacks past it")
    if nxt_d.get("state") == "CLOSED":
        return refused(f"{k}: #{nxt['pr']} is closed, not merged; the stack "
                       "cannot restack past it -- you decide")
    # rebase-stack replays the layers above from this head, passed on the
    # command line: a squash merge leaves it out of base's history.
    top_head = (pr_detail(slug, merged[-1]["pr"]) or {}).get("headRefOid")
    if not top_head:
        return refused(f"{k}: could not read the merged head of "
                       f"#{merged[-1]['pr']}")
    try:
        base = registry_base(state, slug)
    except SystemExit as exc:
        return refused(str(exc))

    for layer in merged:
        (it.get("layer_seen") or {}).pop(str(layer["pr"]), None)
    if len(left) > 1:
        it["stack"] = left
    else:
        # The last layer keeps its feedback mark as the plain PR watermark,
        # so feedback it already had does not come back.
        seen_next = (it.get("layer_seen") or {}).get(str(nxt["pr"]))
        if seen_next and seen_next > (it.get("feedback_seen") or ""):
            it["feedback_seen"] = seen_next
        it.pop("stack")
        it.pop("layer_seen", None)
    it["pr"], it["branch"] = nxt["pr"], nxt["branch"]
    # The row kept under the old key is of the old layer: the next scan writes the new.
    it.pop("last_row", None)
    it.setdefault("prev_keys", []).append(k)
    state["items"][nk] = state["items"].pop(k)
    if k not in state["handled_merges"]:
        state["handled_merges"].append(k)
    save(state)
    gone = ",".join(f"#{layer['pr']}" for layer in merged)
    log_event("restack", nk, old=k, merged=gone, next=f"#{nxt['pr']}")
    if len(left) > 1:
        template = "rebase-stack"
        subs = {"REPO": slug, "BASE": base, "KEY": nk, "RESTACK_FROM": top_head}
    else:
        template = "rebase"
        subs = {"REPO": slug, "PR": nxt["pr"], "BRANCH": nxt["branch"], "BASE": base}
    return {"ok": True, "error": None, "new_key": nk, "template": template,
            "subs": subs, "siblings": siblings(state, slug, exclude=nk),
            "base": base}


def restack(state, k):
    """restack <key>: drop a stack's merged bottom layers and re-key it."""
    k = resolve_key(state, k)
    r = restack_item(state, k)
    if not r["ok"]:
        print(r["error"], file=sys.stderr)
        return 1
    nk, subs = r["new_key"], r["subs"]
    it = state["items"][nk]
    layers = len(it["stack"]) if it.get("stack") else 1
    print(f"restacked {k} -> {nk} branch={it['branch']} "
          f"layers={layers} session={sid(it.get('session'))}")
    if r["template"] == "rebase-stack":
        print(f"next: `$A send {nk} \"$($A render rebase-stack REPO={subs['REPO']} "
              f"BASE={subs['BASE']} KEY={nk} RESTACK_FROM={subs['RESTACK_FROM']})\"`")
    else:
        print(f"next: `$A send {nk} \"$($A render rebase REPO={subs['REPO']} "
              f"PR={subs['PR']} BRANCH={subs['BRANCH']} BASE={subs['BASE']})\"`")
    print_sibling_rows(r["siblings"], r["base"])
    return 0


def mark_reviewed(state, k, sha):
    """Record a review of `k` at `sha`: the item moves to fixing and counts one
    more round. -> {"ok", "error", "round"}; error names an untracked item."""
    it = state["items"].get(k)
    if it is None:
        return {"ok": False, "error": f"{k} is not tracked", "round": None}
    it["reviewed_sha"] = sha
    it["phase"] = "fixing"
    it["review_rounds"] = int(it.get("review_rounds", 0)) + 1
    save(state)
    log_event("reviewed", k, sha=sha[:7], round=it["review_rounds"])
    return {"ok": True, "error": None, "round": it["review_rounds"]}


def mark_feedback(state, k, since, pr=None):
    """Move `k`'s feedback watermark to `since` and reset its review rounds. On a
    stack, `pr` names the layer whose watermark moves; a plain PR ignores it.
    -> {"ok", "error", "pr"}: error names an untracked item or a `pr` that is
    not one of the stack's layers."""
    it = state["items"].get(k)
    if it is None:
        return {"ok": False, "error": f"{k} is not tracked", "pr": None}
    if it.get("stack"):
        if pr not in [layer["pr"] for layer in it["stack"]]:
            names = " ".join(str(layer["pr"]) for layer in it["stack"])
            return {"ok": False, "pr": None, "error": f"{k} is a stack: name one "
                    f"of its layers ({names})"}
        it.setdefault("layer_seen", {})[str(pr)] = since
    else:
        pr = None
        it["feedback_seen"] = since
    it["review_rounds"] = 0
    it.pop("capped_at", None)
    save(state)
    log_event("feedback", k, since=since, pr=pr)
    return {"ok": True, "error": None, "pr": pr}


def is_capped(it):
    """Whether the item is at its round limit: the cap is recorded, or its last report says so."""
    return bool(it.get("capped_at")) or live_report(it, {}).get("state") == "capped"


def grant_rounds(state, k, by=None, reason=None):
    """Reset the rounds of the item (or stack) `k` and lift its cap. A capped agent-driven
    item is resumed through a queued prompt. `by` is the epic's orchestrator that granted
    it, with its `reason`; the user's grant has neither. -> {"ok", "error", "msg"}."""
    import engine  # lazy: engine imports scan
    item_key = engine._tracked(state, k)
    if item_key is None:
        return {"ok": False, "error": f"{k} is not tracked", "msg": None}
    it = state["items"][item_key]
    # Only a capped agent is resumed: one mid-round would be told to claim a round it holds.
    capped = is_capped(it)
    it["review_rounds"] = 0
    it.pop("capped_at", None)
    it.pop("capped_rerequest", None)
    msg = f"{item_key} rounds=0/{MAX_REVIEW_ROUNDS}"
    if capped and it.get("driver") == "agent":
        # live_report keeps a report unless last_seen is past it (strictly), so a
        # stamp in the report's own second would leave the card CAPPED.
        rep = it.get("last_report") or {}
        it["last_seen"] = max(int(time.time()), int(rep.get("at", 0)) + 1)
        subs = {"KEY": item_key, "MAX": MAX_REVIEW_ROUNDS, "WHO": "The user", "WHY": ""}
        if by:
            subs.update(WHO="Your epic's orchestrator", WHY=f": {reason}")
        engine.queue_send(state, item_key, "rounds-reset", subs, "grant", user=not by)
        msg += ", the agent is resumed"
    save(state)
    log_event("reset-rounds", item_key, by=by, reason=reason)
    return {"ok": True, "error": None, "msg": msg}


def decline(state, keys):
    """Add `keys` to the declined list, each once, and log each. -> {"ok",
    "error", "added"}: added holds the keys this call added."""
    added = []
    for k in keys:
        if k not in state["declined"]:
            state["declined"].append(k)
            added.append(k)
    save(state)
    for k in keys:
        log_event("decline", k)
    return {"ok": True, "error": None, "added": added}


def undecline(state, keys):
    """Take `keys` off the declined list and log each, so they are proposed again.
    -> {"ok", "error", "removed"}."""
    state["declined"] = [k for k in state["declined"] if k not in keys]
    save(state)
    for k in keys:
        log_event("undecline", k)
    return {"ok": True, "error": None, "removed": list(keys)}


def ack_push(state, k):
    """The user has seen the PUSHED flag: stop flagging this head. A re-request
    or a further push brings the PR back. -> {"ok", "error", "push_acked"}; error
    names an untracked item or one without a PR yet."""
    it = state["items"].get(k)
    if it and it.get("pr"):
        slug = k.split("#")[0]
        d = pr_detail(slug, it["pr"]) or {}
        it["push_acked"] = stack_heads(
            it, d.get("headRefOid"),
            lambda pr: d if pr == it["pr"] else pr_detail(slug, pr))
        save(state)
        return {"ok": True, "error": None, "push_acked": it["push_acked"]}
    return {"ok": False, "error": f"unknown item {k}", "push_acked": None}


def hold_item(state, k, reason=""):
    """hold <key> [reason]: the user holds a card, with or without a PR. It holds
    no slot until hold_wake clears it. -> {"ok", "error", "msg"}."""
    it = state["items"].get(k)
    if it is None:
        return {"ok": False, "error": f"unknown item {k}", "msg": None}
    hold = {"by": "you", "reason": " ".join(reason.split()),
            "since": int(time.time())}
    if it.get("pr"):
        slug = k.split("#")[0]
        d = pr_detail(slug, it["pr"])
        if d is None:
            return {"ok": False, "error": f"gh pr view failed for {k}", "msg": None}
        details = {it["pr"]: d}
        for layer in it.get("stack") or []:
            if layer["pr"] not in details:
                details[layer["pr"]] = pr_detail(slug, layer["pr"])
        me = whoami(state)
        # A later wake is measured against these: the head, the pending request,
        # the approval and the draft state at the time of the hold.
        hold.update(head=stack_heads(it, d.get("headRefOid") or None, details.get),
                    requested=any(review_requested(ld, me) for ld in details.values()),
                    approved=d.get("reviewDecision") == "APPROVED",
                    draft=bool(d.get("isDraft")))
    it["hold"] = hold
    it.pop("woke", None)
    it.setdefault("feedback_seen", time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                 time.gmtime()))
    save(state)
    log_event("hold", k, **({"reason": one_line(hold["reason"])}
                            if hold["reason"] else {}))
    return {"ok": True, "error": None,
            "msg": f"held {k} session={sid(it.get('session'))} "
                   f"-> {short_noun(it.get('session'))} kept, gives its slot back once its agent stops"}


def unhold_item(state, k):
    """unhold <key>: the user lets a card go again. -> {"ok", "error", "msg"}."""
    it = state["items"].get(k)
    if it is None:
        return {"ok": False, "error": f"unknown item {k}", "msg": None}
    if not hold_of(it):
        return {"ok": False, "error": f"{k} is not on hold", "msg": None}
    it.pop("hold")
    save(state)
    log_event("unhold", k)
    return {"ok": True, "error": None, "msg": f"unheld {k} -> holds a slot again"}


def ack_item(state, k):
    """ack <key>: the user has read a read-only investigation's ready report, or
    seen a PUSHED flag. -> {"ok", "error", "msg"}."""
    it = state["items"].get(k) or {}
    rep = it.get("last_report") or {}
    if (it.get("read_only") or it.get("epic")) and rep.get("state") == "ready":
        it["report_acked"] = rep.get("at")
        chat = epic_chat_close(it)
        save(state)
        return {"ok": True, "error": None,
                "msg": "\n".join([f"{k} report read"] + ([chat] if chat else []))}
    r = ack_push(state, k)
    if not r["ok"]:
        return {"ok": False, "error": r["error"], "msg": None}
    acked = r["push_acked"] if it.get("stack") else str(r["push_acked"])[:7]
    return {"ok": True, "error": None, "msg": f"{k} push_acked={acked}"}


def detach_item(state, k):
    """Close the item's workspace or space, keep its worktree and branch, and
    drop the item so it holds no slot (it is proposed again). -> {"ok", "error",
    "msg"}: msg is the line to print on success; error is the refusal."""
    it = state["items"].get(k)
    if not it:
        return {"ok": False, "error": f"unknown item {k}", "msg": None}
    sess = it.get("session")
    backend = backend_for(sess)
    closed = "no session to close"
    killed = kill_parked(it, sess)
    if killed:
        pane, code, raw = killed
        if code != 0:
            return {"ok": False, "msg": None,
                    "error": f"parked terminal {pane} kill failed: {raw}"}
        closed = f"parked terminal {pane} ended"
    elif backend:
        code, raw = backend.close(sess)
        if code != 0:
            return {"ok": False,
                    "error": f"{host_noun(backend, sess)} close failed: {raw}",
                    "msg": None}
        closed = f"{short_noun(sess)} closed"
    chat = epic_chat_close(it)
    if chat:
        closed = f"{closed}; {chat}"
    epic_module.removed_by_user(state, k, it)
    drop_draft(it)
    state["items"].pop(k)
    save(state)
    log_event("detach", k, branch=it.get("branch"))
    worktree = f", worktree kept at {it['worktree']}" if it.get("worktree") \
        else ", worktree kept"
    return {"ok": True, "error": None,
            "msg": (f"detached {k} session={sid(sess)} branch={it.get('branch')} "
                    f"-> {closed}{worktree}, untracked")}


def set_paused(state, paused):
    """Pause or resume agent work: new sessions and the sends that wake an agent wait
    (the rest keeps running). -> {"ok", "error", "paused"}."""
    state["paused"] = paused
    save(state)
    log_event("pause" if paused else "resume")
    return {"ok": True, "error": None, "paused": paused}


ORDER = ["MERGED", "RESTACK", "REVIEW", "FEEDBACK", "BOOTING", "REBASE", "WORKING",
         "STALLED", "BLOCKED", "READY", "PUBLISH", "CAPPED", "PUSHED", "HOLD", "DONE",
         "CLOSED", "GONE",
         "PROPOSE", "UNCLONED", "STALE", "UNKNOWN"]


def row_order(r):
    return (ORDER.index(r[0]) if r[0] in ORDER else 99, r[1])


def wind_down(now=None):
    """'yes'/'no' for the local time against WIND_DOWN_AT to WIND_DOWN_UNTIL, None when
    unset."""
    if not WIND_DOWN_AT:
        return None
    clock = time.strftime("%H:%M", time.localtime(now))
    start, end = WIND_DOWN_AT.zfill(5), WIND_DOWN_UNTIL.zfill(5)
    if end > start:
        return "yes" if start <= clock < end else "no"
    return "yes" if clock >= start or clock < end else "no"


def wind_down_day(now=None):
    """The day (YYYY-MM-DD) whose wind-down `now` belongs to: before it ends in the
    morning, that is still yesterday's."""
    now = time.time() if now is None else now
    local = time.localtime(now)
    if WIND_DOWN_AT and WIND_DOWN_UNTIL.zfill(5) <= WIND_DOWN_AT.zfill(5) \
            and time.strftime("%H:%M", local) < WIND_DOWN_UNTIL.zfill(5):
        # Noon keeps a clock change from skipping a day.
        local = time.localtime(time.mktime((*local[:3], 12, 0, 0, 0, 0, -1)) - 86400)
    return time.strftime("%Y-%m-%d", local)


def wind_down_span():
    """The wind-down's hours, for the texts that name them."""
    return f"{WIND_DOWN_AT} to {WIND_DOWN_UNTIL or '00:00'}" if WIND_DOWN_AT else "-"


def render(rows, active, nrepos, state, untracked=0, slots=None):
    extra = f"   UNTRACKED {untracked}" if untracked else ""
    wd = wind_down()
    if wd:
        extra += f"   WIND_DOWN {wd} ({wind_down_span()})"
    box = state.get("inbox") or []
    if box:
        extra += f"   INBOX {len(box)} (run inbox)"
    print(f"PAUSED {'yes' if state.get('paused') else 'no'}   "
          f"REPOS {nrepos}   ACTIVE {active if slots is None else slots}"
          f"/{MAX_ACTIVE}{extra}")
    rows.sort(key=row_order)
    if not rows:
        print("(nothing actionable)")
    for kind, k, extra in rows:
        print(f"{kind:<9}{k:<38}{extra}")


ROW_TITLE = re.compile(r'"(.*)"')
ROW_FIELD = re.compile(r"(\w+)=(\S+)")
# Item fields the dashboard shows; the rest of an item is bookkeeping.
SNAPSHOT_ITEM_FIELDS = ("mode", "branch", "session", "pr", "driver", "phase",
                        "review_rounds", "last_seen", "last_note",
                        "last_report", "added", "question", "reviewed_sha",
                        "read_only", "hold", "review_draft", "draft_none",
                        "said")


def parse_extra(extra):
    """A row's free-text tail -> {fields, title, note}.

    The quoted title goes first: it may itself contain `=` or `->`."""
    out = {}
    m = ROW_TITLE.search(extra)
    if m:
        out["title"] = m.group(1)
        extra = extra[:m.start()] + extra[m.end():]
    head, _, note = extra.partition(" -> ")
    out["fields"] = dict(ROW_FIELD.findall(head))
    if note.strip():
        out["note"] = note.strip()
    return out


def snapshot(state):
    """Run a scan on a throwaway copy of the state and publish it as JSON.

    Nothing is saved: this runs where `tick` may not (see engine_allowed), and
    a worktree must not consume the live state's transitions.
    """
    work = copy.deepcopy(state)
    info = {}
    rows, active, nrepos, untracked = scan(work, info=info, save_cache=False)
    snap = snapshot_doc(state, work, rows, active, nrepos, untracked, info)
    write_snapshot(snap)
    return snap


def snapshot_doc(state, work, rows, active, nrepos, untracked, info):
    """The dashboard's JSON view of one scan: its rows with their item and
    GitHub details, and the header numbers. `work` is the scanned state."""
    items = work.get("items", {})
    out = []
    for kind, k, extra in sorted(rows, key=row_order):
        r = {"kind": kind, "key": k, "extra": extra}
        r.update(parse_extra(extra))
        if "read_at" in r["fields"]:
            r["stale"] = int(r["fields"]["read_at"])
        if "hold" in r["fields"]:
            r["hold"] = {"by": r["fields"]["hold"], "reason": r.get("note", "")}
        it = items.get(k)
        if it:
            r["item"] = {f: it[f] for f in SNAPSHOT_ITEM_FIELDS
                         if it.get(f) is not None}
        d = info["details"].get(k)
        m = info["meta"].get(k)
        if d:
            r.update(title=d.get("title"), url=d.get("url"),
                     checks=checks_of(d), head=(d.get("headRefOid") or "")[:7],
                     draft=bool(d.get("isDraft")))
        elif m:
            r.update({f: v for f, v in m.items() if v is not None})
        out.append(r)
    import engine
    doc = {"generated_at": int(time.time()),
           "paused": bool(state.get("paused")),
           "repos": nrepos, "active": active, "max_active": MAX_ACTIVE,
           "untracked": untracked, "max_rounds": MAX_REVIEW_ROUNDS,
           "stall_min": AGENT_STALL_MIN,
           "last_tick": state.get("last_tick"),
           "untracked_sessions": info.get("untracked_sessions") or [],
           "folded": info.get("folded") or {},
           "github": work.get("github"),
           "rows": out}
    doc["slots"] = engine.slots_in_use(work, doc, info.get("live") or {})
    return doc


def write_snapshot(snap):
    """Replace SNAPSHOT_FILE atomically: the dashboard reads it at any time."""
    os.makedirs(os.path.dirname(SNAPSHOT_FILE), exist_ok=True)
    tmp = f"{SNAPSHOT_FILE}.tmp.{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(snap, fh, indent=2, sort_keys=True)
    os.replace(tmp, SNAPSHOT_FILE)


def item_or_exit(state, k):
    k = resolve_key(state, k)
    it = state["items"].get(k)
    if it is None:
        raise SystemExit(f"unknown item {k}")
    return k, it


def send_item(state, k, text):
    """Exit 4 when the agent is sitting on an approval or question: that is
    the user's call, and typing a prompt into it would answer it blindly."""
    k, it = item_or_exit(state, k)
    addr = address_of(it)
    if not addr:
        print(f"{k}: no live agent to send to", file=sys.stderr)
        return 1
    ok, err = send_to(addr, text)
    if not ok:
        if err == "agent_blocked":
            print(f"{k}: agent is waiting on an approval or a question; "
                  "nothing sent -- report it to the user", file=sys.stderr)
            return 4
        print(f"{k}: send to {addr} failed: {err}", file=sys.stderr)
        return 1
    # A new prompt makes the agent's last report history, and opens a prompt
    # marker that holds the item's slot until the agent answers (engine.busy_items).
    it["last_seen"] = it["sent_at"] = int(time.time())
    save(state)
    log_event("sent", k, text=text.strip().splitlines()[0][:80] if text.strip()
              else "")
    print(f"sent to {k} ({addr})")
    return 0


def reboot(state, k):
    """Give an item's agent a fresh conversation for its next review prompt,
    then mark it booting. herdr clears the conversation in place, keeping
    the pinned model."""
    k, it = item_or_exit(state, k)
    backend = backend_for(it.get("session"))
    target = backend.target(it) if backend else None
    if not target:
        where = host_noun(backend, it.get("session")) if backend else "workspace"
        print(f"{k}: no live agent in {where} {it.get('session')}",
              file=sys.stderr)
        return 1
    ok, err = send_to(f"{backend.prefix}{target}", "/clear")
    if not ok:
        print(f"{k}: /clear failed: {err}", file=sys.stderr)
        return 4 if err == "agent_blocked" else 1
    code, raw = backend.wait_idle(target)
    it["phase"] = "booting"
    it["sent_at"] = int(time.time())
    if it.get("pending_rerequest"):
        it["rerequest_head"] = it.pop("pending_rerequest")
    it.pop("capped_rerequest", None)
    drop_draft(it)
    save(state)
    log_event("reboot", k)
    # Still booting either way; a non-zero exit tells the engine not to
    # send the prompt in this same tick to an agent that is not idle yet.
    if code != 0:
        print(f"{k} cleared but not idle yet -> booting: {raw}",
              file=sys.stderr)
        return 3
    print(f"{k} rebooted -> booting")
    return 0


def read_item(state, k):
    """Print the visible screen of an item's agent, whichever backend runs it."""
    k, it = item_or_exit(state, k)
    backend = backend_for(it.get("session"))
    target = backend.target(it) if backend else None
    if not target:
        print(f"{k}: no live agent to read", file=sys.stderr)
        return 1
    ok, text = backend.read(target)
    if not ok:
        print(f"{k}: read failed: {text}", file=sys.stderr)
        return 1
    print(text.rstrip("\n"))
    return 0


def focus_item(state, k):
    """Show an item's agent in the window: its workspace or space."""
    k, it = item_or_exit(state, k)
    backend = backend_for(it.get("session"))
    target = backend.target(it) if backend else None
    if not target:
        print(f"{k}: no live agent to focus", file=sys.stderr)
        return 1
    ok, err = backend.focus(it["session"], target)
    if not ok:
        print(f"{k}: focus failed: {err}", file=sys.stderr)
        return 1
    print(f"focused {k} ({backend.prefix}{target})")
    return 0


# ------------------------------------------------------------ review drafts
#
# A comment review is drafted, not posted: the agent registers GitHub's create-review
# payload for each PR, and the user publishes it from the board (publish-review.md).

DRAFT_VERDICT = {"APPROVE": "approve", "REQUEST_CHANGES": "changes"}
DRAFT_EVENT_LABEL = {"APPROVE": "Approve", "REQUEST_CHANGES": "Request changes"}
DRAFT_LABEL = {"approve": "Approve", "changes": "Request changes", "mixed": "mixed"}
DRAFT_KEYS = {"commit_id", "event", "body", "comments"}
DRAFT_COMMENT_KEYS = {"path", "line", "body", "side", "start_line", "start_side"}


def draft_file(slug, pr):
    return os.path.join(DRAFTS_DIR, f"{slug.replace('/', '__')}__{pr}.json")


def positive_int(v):
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def draft_problem(payload, me):
    """Why a review payload cannot be registered as a draft, or None."""
    if not isinstance(payload, dict) or set(payload) != DRAFT_KEYS:
        return ("the payload is a JSON object with commit_id, event, body and "
                "comments, and nothing else")
    if not re.fullmatch(r"[0-9a-f]{40}", str(payload["commit_id"])):
        return "commit_id is not a full 40-character commit sha"
    if payload["event"] not in ("APPROVE", "REQUEST_CHANGES"):
        return "event is not APPROVE or REQUEST_CHANGES"
    body = payload["body"].strip() if isinstance(payload["body"], str) else ""
    sig = AGENT_SIGNATURE.match(body)
    if not sig or sig.group("owner") != me:
        return f"the body must open with 'This is <model> speaking on behalf of {me}.'"
    if not isinstance(payload["comments"], list):
        return "comments is not a list"
    for c in payload["comments"]:
        if not isinstance(c, dict) or not {"path", "line", "body"} <= set(c) <= DRAFT_COMMENT_KEYS:
            return "a comment is {path, line, body}, with side, start_line and start_side optional"
        if not (isinstance(c["path"], str) and c["path"]) or not positive_int(c["line"]) \
                or not (isinstance(c["body"], str) and c["body"].strip()):
            return "a comment needs a path, a line above 0 and a body"
        if ("start_line" in c and not positive_int(c["start_line"])) or any(
                side in c and c[side] not in ("LEFT", "RIGHT")
                for side in ("side", "start_side")):
            return "start_line must be above 0, and side and start_side LEFT or RIGHT"
    return None


def write_json(path, doc):
    """Atomic write of one JSON file, as save() does for the state."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(doc, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


def remove_files(paths):
    for path in paths:
        if os.path.exists(path):
            os.remove(path)


def drop_draft(it):
    """Forget an item's review draft and delete its payload files."""
    draft = it.pop("review_draft", None) or {}
    remove_files([layer["file"] for layer in draft.get("layers", [])])


def register_draft(state, args):
    """review-draft <key> <pr>=<file>... [--note <text>], or review-draft <key> --none
    <reason>. Stores the agent's review payloads as the item's draft; nothing is posted.
    A refusal is one line on stderr and stores nothing."""
    if len(args) < 3:
        print("usage: review-draft <key> <pr>=<file>... [--note <text>] | "
              "review-draft <key> --none <reason>", file=sys.stderr)
        return 1
    k = resolve_key(state, args[1])
    it = state["items"].get(k)
    if it is None or it.get("mode") != "comment":
        print(f"{k} is not a tracked comment review: no review draft", file=sys.stderr)
        return 1
    rest, note = args[2:], ""
    if "--note" in rest:
        i = rest.index("--note")
        note = rest[i + 1] if i + 1 < len(rest) else ""
        rest = rest[:i] + rest[i + 2:]
    now = int(time.time())
    if "--none" in rest:
        i = rest.index("--none")
        reason = rest[i + 1] if i + 1 < len(rest) else ""
        if not reason.strip():
            print(f"{k}: --none needs a reason", file=sys.stderr)
            return 1
        drop_draft(it)
        it.pop("auto", None)
        it["draft_none"] = {"at": now, "reason": reason[:200]}
        it["last_seen"] = now
        save(state)
        log_event("draft-none", k, reason=reason[:200])
        print(f"{k}: no review draft: {reason}")
        return 0
    me = whoami(state)
    slug = split_key(k)[0]
    prs = [layer["pr"] for layer in it["stack"]] if it.get("stack") else [it["pr"]]
    paths = {}
    for arg in rest:
        m = re.fullmatch(r"#?(\d+)=(.+)", arg)
        if m:
            pr, path = int(m.group(1)), m.group(2)
        elif not it.get("stack"):
            pr, path = it["pr"], arg
        else:
            print(f"{arg}: give each layer of a stack as <pr>=<file>", file=sys.stderr)
            return 1
        if pr not in prs:
            print(f"#{pr} is not a layer of {k}", file=sys.stderr)
            return 1
        if pr in paths:
            print(f"#{pr} is given twice", file=sys.stderr)
            return 1
        paths[pr] = path
    if not paths:
        print(f"{k}: no payload given", file=sys.stderr)
        return 1
    payloads = {}
    for pr in prs:
        if pr not in paths:
            continue
        try:
            with open(paths[pr]) as fh:
                payload = json.load(fh)
        except (OSError, json.JSONDecodeError) as e:
            print(f"#{pr}: cannot read {paths[pr]}: {e}", file=sys.stderr)
            return 1
        why = draft_problem(payload, me)
        if why:
            print(f"#{pr}: {why}", file=sys.stderr)
            return 1
        payloads[pr] = payload
    verdicts = {DRAFT_VERDICT[p["event"]] for p in payloads.values()}
    verdict = verdicts.pop() if len(verdicts) == 1 else "mixed"
    layers = []
    for pr in prs:
        if pr not in payloads:
            continue
        payload = payloads[pr]
        path = draft_file(slug, pr)
        write_json(path, payload)
        layers.append({"pr": pr, "head": payload["commit_id"],
                       "event": payload["event"],
                       "comments": len(payload["comments"]), "file": path})
    total = sum(layer["comments"] for layer in layers)
    kept = {layer["file"] for layer in layers}
    remove_files([layer["file"] for layer in
                  (it.get("review_draft") or {}).get("layers", [])
                  if layer["file"] not in kept])
    it["review_draft"] = {"at": now, "note": note, "verdict": verdict,
                          "comments": total, "layers": layers}
    it.pop("draft_none", None)
    it.pop("auto", None)
    it["last_seen"] = now
    save(state)
    log_event("draft", k, verdict=verdict, comments=total)
    print(f"drafted {k}: {plural(len(layers), 'layer')}, {plural(total, 'comment')}; "
          "nothing is posted until you publish it")
    return 0


def show_draft(state, args):
    """draft <key> [--json]: the item's review draft as the reader shows it: markdown,
    or JSON with each layer's payload and whether its PR moved since the draft."""
    if len(args) < 2:
        print("usage: draft <key> [--json]", file=sys.stderr)
        return 1
    k, it = item_or_exit(state, args[1])
    draft = it.get("review_draft")
    if not draft:
        print(f"{k}: no review draft", file=sys.stderr)
        return 1
    slug = split_key(k)[0]
    layers = []
    for layer in draft["layers"]:
        detail = pr_detail(slug, layer["pr"])
        try:
            with open(layer["file"]) as fh:
                payload = json.load(fh)
        except (OSError, json.JSONDecodeError) as e:
            print(f"{k}: cannot read the draft of #{layer['pr']}: {e}", file=sys.stderr)
            return 1
        stale = bool(detail) and detail.get("headRefOid") != layer["head"]
        layers.append({**layer, "stale": stale, "payload": payload})
    if "--json" in args:
        print(json.dumps({**draft, "key": k, "layers": layers}, indent=2,
                         sort_keys=True))
        return 0
    out = []
    for layer in layers:
        payload = layer["payload"]
        n = len(payload["comments"])
        moved = " · moved since the draft" if layer["stale"] else ""
        count = plural(n, "comment") if n else "no comments"
        out += [f"## #{layer['pr']} · {DRAFT_EVENT_LABEL[layer['event']]} · "
                f"{layer['head'][:7]} · {count}{moved}", "",
                payload["body"].strip(), ""]
        for c in payload["comments"]:
            loc = f"{c['path']}:{c['start_line']}-{c['line']}" if "start_line" in c \
                else f"{c['path']}:{c['line']}"
            out += [f"### `{loc}`", "", c["body"].strip(), ""]
    print("\n".join(out).rstrip())
    return 0


REPORT_STATES = ("ready", "capped", "blocked", "failed", "stalled", "held")
# The message kept on the item (`status` shows it whole) and the part of it the
# event log keeps. The card and the kitchen show only its first line.
REPORT_MSG_MAX = 16000
REPORT_EVENT_MSG_MAX = 2000


def report_msg(msg):
    """The message kept on the item: whole up to REPORT_MSG_MAX characters,
    then cut with a marker that says how many were dropped."""
    if len(msg) <= REPORT_MSG_MAX:
        return msg
    return msg[:REPORT_MSG_MAX] + f"[… {len(msg) - REPORT_MSG_MAX} chars cut]"


def report(state, args):
    """report <key> <state> <sha> <message...> [--to <session>]

    Records the agent's final report on its item and logs it as a `report`
    event: the dashboard, the kitchen and the Needs-you list show it from there.

    `--to` is accepted and ignored: agents spawned earlier still pass it.
    """
    if "--to" in args:
        i = args.index("--to")
        args = args[:i] + args[i + 2:]
    if len(args) < 4:
        print("usage: report <key> <state> <sha> <message...> [--to <session>]",
              file=sys.stderr)
        return 1
    k = resolve_key(state, args[1])
    st, sha, msg = args[2], args[3], " ".join(args[4:])
    if st not in REPORT_STATES:
        print(f"bad report state {st!r} (want {'|'.join(REPORT_STATES)})",
              file=sys.stderr)
        return 1
    now = int(time.time())
    it = state["items"].get(k)
    if it is None:
        # Detached or cleaned up while its agent was still mid-turn: nobody
        # is waiting for this, so nothing acts on it. Keep a neutral trace in
        # the log and tell the agent to stop.
        log_event("orphan-report", k, state=st, sha=sha[:7],
                  msg=msg[:REPORT_EVENT_MSG_MAX], msg_chars=len(msg))
        print(f"{k} is no longer tracked by octopilot (detached or cleaned "
              "up): report not delivered. Stop here; there is nothing left "
              "to do for this item.")
        return 0
    it["last_report"] = {"state": st, "sha": sha, "msg": report_msg(msg),
                         "at": now}
    it["last_seen"] = now
    save(state)
    log_event("report", k, state=st, sha=sha[:7],
              msg=msg[:REPORT_EVENT_MSG_MAX], msg_chars=len(msg))
    print(f"reported {k} {st}")
    return 0


INBOX_MAX = 200


def code_address():
    """The address send_code delivers to. Under hc the code-changes tab lives in one
    group's space, so its agent is found by octopilot.dir alone, in any group."""
    if OCTOPILOT_BACKEND == "hc":
        found = HC.find(CODE_AGENT, any_group=True)
        if found:
            return found
    return CODE_AGENT


def send_code(state, text=None):
    """Queue `text` for the code-changes agent and deliver the queue, oldest
    first. -> (delivered, error of the first failed send or None).

    A request that cannot be delivered (the tab closed, the agent gone) stays
    queued in `code_pending` and is retried on every tick, so it is never
    lost. Caller holds the lock."""
    q = state.setdefault("code_pending", [])
    if text:
        q.append({"at": int(time.time()), "text": text})
    sent, err = 0, None
    while q:
        ok, err = send_to(code_address(), q[0]["text"])
        if not ok:
            if text:  # once per request, not once per tick
                log_event("send-code-pending", text=text[:200],
                          error=str(err)[:200])
            break
        log_event("send-code", text=q.pop(0)["text"][:200])
        sent, err = sent + 1, None
    if not q:
        state.pop("code_pending", None)
    save(state)
    return sent, err


def to_inbox(state, text, sender=None, auto=False, epic=None, chat=None):
    """Queue one message for the engine's drain. `sender` is the agent's key when an
    agent queued it (`from`): the drain checks its request as an agent's. `auto` marks
    a review the engine started by itself. `epic` is the key of the epic whose child
    this start is. `chat` is the epic whose own chat queued it (`approve` needs it).
    Caller holds the lock."""
    box = state.setdefault("inbox", [])
    entry = {"at": int(time.time()), "text": text}
    if sender is not None:
        entry["from"] = sender
    if auto:
        entry["auto"] = True
    if epic is not None:
        entry["epic"] = epic
    if chat is not None:
        entry["chat"] = chat
    box.append(entry)
    del box[:-INBOX_MAX]
    save(state)


def inbox(state):
    """List the queued requests, oldest first, without clearing them: the
    engine's drain takes them. Continuation lines are indented, so every
    message starts at column 0."""
    print("pending requests (the engine drains them; act on none)")
    box = state.get("inbox") or []
    if not box:
        print("(inbox empty)")
        return 0
    for m in box:
        first, *rest = m["text"].splitlines() or [""]
        who = f" [from {m['from']}]" if m.get("from") is not None else ""
        print(f"{time.strftime('%H:%M', time.localtime(m['at']))}{who} {first}")
        for line in rest:
            print(f"    {line}")
    return 0


# ------------------------------------------------------------ speech and chat
#
# The GUI's two chats, read from the claudes' transcripts (CONTRACT.md, "Speech
# and chat"). open-gui.sh labels each claude octopilot.session=<uuid>.

PROMPTER_AGENT = "octopilot-prompter"
PROJECTS_DIR = os.path.expanduser("~/.claude/projects")
SESSIONS_DIR = os.path.expanduser("~/.claude/sessions")
# A transcript can run to hundreds of MB: only this tail is parsed.
TRANSCRIPT_TAIL_BYTES = 5 * 1024 * 1024
# The last words of a quiet agent, read from the tail of its transcript.
SAID_TAIL_BYTES = 256 * 1024
SAID_MAX = 160
CHAT_LIMIT = 50
TOOL_INPUT_KEYS = ("command", "file_path", "path", "pattern", "url", "query",
                   "description", "skill")
TOOL_SUMMARY_MAX = 100
# User entries the harness writes for itself (command output, notifications,
# other sessions' messages, interrupts); a person's text starts with none of them.
INJECTED_PREFIXES = ("<command-", "<local-command-", "<bash-", "<task-notification>",
                     "<system-reminder>", "[Request interrupted",
                     "Another Claude session sent a message")
HC_WRAPPER = re.compile(r"^<hc\b[^>]*>(.*)</hc>$", re.S)
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def agent_address(agent):
    """The address of the hc terminal labelled octopilot.agent=<agent>, or None."""
    found = HC.find(agent)
    return found[len(HC.prefix):] if found else None


def terminal_info(address):
    """`hc get --json` of a terminal, or None when it is gone."""
    code, info, _ = hc(["get", address, "--json"], timeout=10)
    return info if code == 0 and isinstance(info, dict) else None


def view_doc():
    """The headless dashboard's view.json, or None when it is missing, unreadable
    or older than VIEW_STALE_SECS (no headless dashboard is writing it)."""
    try:
        with open(VIEW_FILE) as fh:
            view = json.load(fh)
    except (OSError, ValueError):
        return None
    gen = view.get("generated_at") if isinstance(view, dict) else None
    if not isinstance(gen, (int, float)) or time.time() - gen > VIEW_STALE_SECS:
        return None
    return view


def proc_start(pid):
    """A process's start time as a string, else None: /proc/<pid>/stat's field 22
    on Linux, `ps -o lstart=` where /proc does not exist (macOS)."""
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        if os.path.isdir("/proc/self"):
            return None
    return ps_start(pid)


def ps_start(pid):
    """The start time from ps, in UTC and the C locale to match claude's procStart,
    with whitespace collapsed ("Dec  1" becomes "Dec 1"); None when ps fails."""
    env = dict(os.environ, LC_ALL="C", TZ="UTC")
    try:
        done = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], env=env,
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    start = " ".join(done.stdout.split())
    return start if done.returncode == 0 and start else None


def foreground_program(info):
    """The program in a terminal's foreground. macOS herdr-core names a versioned
    claude by its version ("2.1.354"), so claude is also recognised by argv[0]."""
    fg = info.get("foreground") or {}
    argv = fg.get("argv")
    first = argv[0] if isinstance(argv, list) and argv and isinstance(argv[0], str) else ""
    if fg.get("name") == "claude" or os.path.basename(first) == "claude":
        return "claude"
    return fg.get("name")


def live_session_id(info):
    """The session id of the claude in a terminal's foreground, from claude's own
    ~/.claude/sessions/<pid>.json (rewritten when /clear starts a new session),
    or None when no claude runs there or the file is not that process's."""
    fg = info.get("foreground") or {}
    pid = fg.get("pid")
    if foreground_program(info) != "claude" or not isinstance(pid, int):
        return None
    try:
        with open(os.path.join(SESSIONS_DIR, f"{pid}.json")) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("pid") != pid:
        return None
    start = data.get("procStart")
    now = proc_start(pid)
    if start is not None and now is not None and " ".join(str(start).split()) != now:
        return None  # a recycled pid: the file is an earlier process's
    sid = data.get("sessionId")
    return sid if isinstance(sid, str) and UUID_RE.match(sid) else None


def transcript_file(session):
    """The transcript file of a claude session id, or None when none is written."""
    if not session:
        return None
    hits = glob.glob(os.path.join(PROJECTS_DIR, "*", f"{session}.jsonl"))
    return hits[0] if hits else None


def transcript_path(info):
    """The transcript of a terminal's claude: the session of the claude running
    in its foreground (claude's sessions/<pid>.json, which follows /clear), else
    the octopilot.session label's, else None. A live session whose transcript is
    not written yet gives None, never the stale label. No guess from the folder:
    other claude sessions, the user's own included, may run in the prompter's folder."""
    session = live_session_id(info) or (info.get("labels") or {}).get("octopilot.session") or ""
    return transcript_file(session)


# The launchers' claude sessions, kept in state so open-gui.sh can resume them
# after a reboot (launcher_sessions[agent] = {"session", "cwd"}).
LAUNCHER_AGENTS = (PROMPTER_AGENT, CODE_AGENT)


def record_launcher_sessions(state):
    """Store the live claude session and cwd of each launcher that runs. A launcher
    that is not running, or whose session has no transcript yet (a fresh /clear),
    keeps the value it had."""
    for agent in LAUNCHER_AGENTS:
        address = agent_address(agent)
        info = terminal_info(address) if address else None
        session = live_session_id(info) if info else None
        if session is None or not transcript_file(session):
            continue
        cwd = (info.get("foreground") or {}).get("cwd") or info.get("cwd")
        if not isinstance(cwd, str) or not cwd:
            continue
        state.setdefault("launcher_sessions", {})[agent] = {"session": session, "cwd": cwd}


def session_live(session):
    """True when a claude of this machine runs the session now: its sessions/<pid>.json
    names it, the pid is alive, and procStart matches the process's start as live_session_id checks."""
    for path in glob.glob(os.path.join(SESSIONS_DIR, "*.json")):
        try:
            with open(path) as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("sessionId") != session:
            continue
        pid = data.get("pid")
        now = proc_start(pid) if isinstance(pid, int) else None
        if now is None:
            continue  # no such process: the file is left over
        if data.get("procStart") is not None and " ".join(str(data["procStart"]).split()) != now:
            continue  # a recycled pid: the file is an earlier process's
        return True
    return False


def launcher_session(args, state):
    """launcher-session <agent>: print "<session>\\t<cwd>" of a launcher's recorded
    claude, only when its transcript exists and no live claude runs it; print nothing otherwise."""
    if len(args) < 2:
        print("usage: scan.sh launcher-session <agent>", file=sys.stderr)
        return 1
    record = (state.get("launcher_sessions") or {}).get(args[1]) or {}
    session = record.get("session") or ""
    if transcript_file(session) and not session_live(session):
        print(f"{session}\t{record.get('cwd') or ''}")
    return 0


# A shell in the foreground this long after its start is bare: the same wait as
# open-gui.sh's reap_dead.
BARE_SHELL_MS = 30000
SHELLS = ("zsh", "bash", "sh", "fish")


def terminal_state(term, now_ms):
    """Whether a terminal is a bare shell: "bare" for a shell started more than
    BARE_SHELL_MS ago, "young" for one still starting, else "busy" (anything
    else in the foreground, or a terminal hc cannot read). Under the launcher
    (OCTOPILOT_LAUNCHER_LOCKED=1, which holds the engine's locks) no shell is
    still starting, so every shell is bare."""
    code, info, _ = hc(["get", term, "--json"], timeout=10)
    if code != 0 or not isinstance(info, dict):
        return "busy"
    if foreground_program(info) not in SHELLS:
        return "busy"
    if os.environ.get("OCTOPILOT_LAUNCHER_LOCKED") == "1":
        return "bare"
    if now_ms - (info.get("created_ms") or 0) > BARE_SHELL_MS:
        return "bare"
    return "young"


def end_terminal(term):
    """hc kill, wait (bounded) until hc lists the terminal no more, then hc rm of a
    bare shell -> (code, raw) of the first failure."""
    code, _, raw = hc(["kill", term])
    if code != 0:
        return code, raw
    for _ in range(10):
        code, data, _ = hc(["ls", "--json"], timeout=10)
        if code != 0 or not any(t.get("address") == term
                                for t in (data or {}).get("terminals", [])):
            break
        time.sleep(0.5)
    code, _, raw = hc(["rm", term])
    return code, raw


def session_terminals(spaces, session):
    """The terminal addresses the core document lists in a tab, or in every tab of a space."""
    addresses = []
    for sp in spaces:
        for tab in sp.get("tabs", []):
            if session in (sp.get("id"), tab.get("id")):
                addresses += [t.get("terminal") for t in tab.get("terminals", [])]
    return addresses


def tab_space(spaces, tab):
    """The id of the space the core document lists a tab in, or None."""
    return next((sp.get("id") for sp in spaces for t in sp.get("tabs", [])
                 if t.get("id") == tab), None)


def worktree_has_transcript(wt):
    """Whether claude has a transcript for the worktree's folder, which --continue
    resumes. claude names the project folder after the path, non-alphanumerics as -."""
    folder = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(wt))
    return bool(glob.glob(os.path.join(PROJECTS_DIR, folder, "*.jsonl")))


def labelled_terminals(tab):
    """The addresses of the hc terminals labelled herdr.tab=<tab>: a claude still
    starting may carry it before it shows as an agent."""
    code, data, _ = hc(["ls", "--json", "--label", f"herdr.tab={tab}"], timeout=10)
    if code != 0:
        return []
    return [t["address"] for t in (data or {}).get("terminals", [])]


def restore_model(k, it):
    """The model an item's session was spawned on: its own, else the one its
    template pins (see spawn_item and boot_template)."""
    if it.get("model"):
        return it["model"]
    # The template choice of spawn_item, in its order.
    _, _, kind = split_key(k)
    tmpl = {"issue": "work", "investigate": "investigate"}.get(
        kind, "review-fix" if it.get("mode") == "fix" else "review-comment")
    if kind == "pr" and it.get("mode") == "comment" and not it.get("stack") \
            and it.get("reviewed_sha"):
        tmpl = "re-review"
    if it.get("stack"):
        tmpl = "adopt-stack" if it.get("mode") == "fix" else "review-stack"
    if it.get("read_only"):
        tmpl = "investigate-readonly"
    return MODEL_FOR.get(tmpl, "")


def restore_item(state, k, it, ctx):
    """Reopen one herdr-app item's session and resume its claude -> (the line to
    print, the five keys to write back or None). A None value is a key to drop.
    Takes no state lock: restore_sessions writes the keys back. ctx: what
    restore_sessions read once."""
    sess = it.get("session")
    if backend_for(sess) is HERDR:
        return (f"{k}: herdr TUI worker, restore not supported: see the prompter "
                "skill's \"Reversing a detach\" section"), None
    if backend_for(sess) is not HC:
        return f"{k}: not on herdr-app, left alone", None
    slug = split_key(k)[0]
    repo = state.get("registry", {}).get(slug, {}).get("path")
    wt = it.get("worktree") or session_checkout(ctx["sessions"], sess, repo)
    if not wt or not os.path.isdir(wt):
        return f"{k}: worktree {wt or '(none)'} is missing, skipped", None
    if not repo:
        return f"{k}: {slug} is not in the registry, skipped", None
    # An agent live or parked elsewhere is never closed or resumed a second time.
    home = rehome_of(it, ctx["sessions"], ctx["live"], ctx["open"], ctx["held"])
    if home:
        return f"{k}: its agent is live in {home[0]}, left alone", None
    parked = parked_agent(it, sess, ctx["open"], HC.agents)
    if parked:
        return (f"{k}: its agent is parked in terminal {parked['pane']}, "
                "left alone"), None
    shells = None   # the bare shells of an open tab, ended once its claude starts
    if sess in ctx["open"]:
        # Open with a live agent, the session is fine. Only bare shells are restored.
        if sess in ctx["live"]:
            return f"{k}: its agent is live in {sess}, left alone", None
        terms = session_terminals(ctx["spaces"], sess)
        if not terms and labelled_terminals(sess):
            return (f"{k}: a terminal is labelled for {sess}, still starting: "
                    "left alone"), None
        now_ms = int(time.time() * 1000)
        states = {t: terminal_state(t, now_ms) for t in terms}
        busy = [t for t, st in states.items() if st == "busy"]
        if busy:
            return (f"{k}: terminal {busy[0]} in {sess} runs something other than "
                    "a shell: left alone"), None
        if "young" in states.values():
            return f"{k}: a shell in {sess} is still starting, left alone", None
        if is_tab(sess):
            # The tab stays: its claude starts beside the shells, which end after it.
            if tab_space(ctx["spaces"], sess) is None:
                return f"{k}: {sess} is in no space, left alone", None
            shells = terms
        else:
            for t in terms:
                code, raw = end_terminal(t)
                if code != 0:
                    return f"{k}: could not end terminal {t}: {raw}, left as it is", None
            code, raw = HC.close(sess)
            # A space that is already gone (its shells ended it) is closed all the same.
            if code != 0 and HC.gone(sess, 1) is not True:
                return f"{k}: closing {sess} failed: {raw}, left as it is", None
    name = it.get("agent") or agent_name(k)
    claude = it.get("claude_session")
    resume = claude if transcript_file(claude) else None
    # A session another claude has open is never resumed twice: this one starts
    # apart from it, and --continue (which may pick that session) is not used either.
    shared = resume is not None and session_live(resume)
    if shared:
        resume = None
    # Without a transcript in the worktree's folder, --continue has nothing to
    # resume: neither flag starts a fresh session.
    cont = resume is None and not shared and worktree_has_transcript(wt)
    title = it.get("title") or name
    model = restore_model(k, it)
    started = int(time.time())
    try:
        if shells is not None:
            host = HC.respawn_tab(tab_space(ctx["spaces"], sess), sess, k, repo, wt,
                                  model, name=name, resume=resume, cont=cont)
        elif worker_host() == "space":
            host = HC.spawn_space(k, repo, wt, title, model, name=name,
                                  resume=resume, cont=cont)
        else:
            host = HC.spawn_tab(ctx["space"], k, repo, wt, title, model, name=name,
                                resume=resume, cont=cont)
    except SystemExit as err:
        if shells is not None:
            return (f"{k}: reopening in {sess} failed: {err}; its shells are left "
                    "as they were"), None
        return f"{k}: reopening failed: {err}", None
    notes = [host["warning"]] if host.get("warning") else []
    for t in shells or []:
        code, raw = end_terminal(t)
        if code != 0:
            notes.append(f"could not end shell {t}: {raw}")
    fields = {"session": host["session"], "backend": host["backend"],
              "space": host.get("space") or None,
              "claude_session": host.get("claude_session") or None,
              "restored_at": started}
    log_event("restore", k, session=host["session"])
    how = (f"resumed {resume}" if resume else "continued the last conversation"
           if cont else f"started fresh, {claude} is open in another claude" if shared
           else "started fresh, no transcript to resume")
    line = f"{k}: restored in {host['session']} ({how})"
    if notes:
        line += f"; WARNING: {'; '.join(notes)}"
    return line, fields


def name_numbered_tabs(state, sessions):
    """Renames each worker tab still under Herdr's number (a tab opened with no window
    gets one) to its item's tab label. Best effort: a refusal is noted, not fatal."""
    for k, it in state.get("items", {}).items():
        sess = it.get("session")
        row = next((s for s in sessions if s.get("id") == sess), None)
        if not row or not is_tab(sess) or backend_for(sess) is not HC:
            continue
        if not re.fullmatch(r"[0-9]+", row.get("title") or ""):
            continue
        name = it.get("agent") or agent_name(k)
        code, _, raw = app_do("tab.rename", ["--id", sess, "--name",
                                             tab_label(it.get("title") or name, name)])
        if code != 0:
            print(f"note: tab {sess} not renamed: {raw}")


def restore_sessions(args):
    """Reopen each tracked herdr-app worker and resume its claude; README has the flow.
    The launcher holds tick.lock and exec.lock, never taken here. The spawn runs outside
    the state lock; the lock is taken to write back the item's five keys, if still tracked.
    Refused (exit 1) without herdr-app or an Octopilot space."""
    sessions, answered, open_ws = all_sessions()
    spaces = HC.spaces() if HC.name in answered else None
    if spaces is None:
        print("herdr-core did not answer: nothing restored", file=sys.stderr)
        return 1
    space = octopilot_space()
    if space is None:
        print("no Octopilot space open in herdr-app: open it, then run again",
              file=sys.stderr)
        return 1
    state = load()
    ctx = {"sessions": sessions, "spaces": spaces, "open": open_ws,
           "live": all_live(), "space": space,
           "held": {it.get("session") for it in state["items"].values()}}
    for k in list(state["items"]):
        it = load()["items"].get(k)
        if it is None:
            continue
        line, fields = restore_item(state, k, it, ctx)
        if fields:
            with locked():
                current = load()
                if k in current["items"]:
                    for key, value in fields.items():
                        if value is None:
                            current["items"][k].pop(key, None)
                        else:
                            current["items"][k][key] = value
                    save(current)
                else:
                    line += f"; {k} is no longer tracked, its session {fields['session']} is left open"
        print(line)
    # Read again: the restored tabs are new ids, and a restored item's old tab is closed.
    now_sessions, _, _ = all_sessions()
    name_numbered_tabs(load(), now_sessions)
    return 0


def parse_line(raw):
    try:
        entry = json.loads(raw)
    except ValueError:
        return None
    return entry if isinstance(entry, dict) else None


def tail_entries(path):
    """The entries in the last TRANSCRIPT_TAIL_BYTES of a transcript, oldest
    first. The line the window cuts is dropped."""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        start = max(0, fh.tell() - TRANSCRIPT_TAIL_BYTES)
        fh.seek(start)
        lines = fh.read().split(b"\n")
    if start:
        lines = lines[1:]
    return [e for e in map(parse_line, lines) if e]


# What claude writes, as it resumes, for each background task its old process took with it.
LOST_WORK = "didn't finish before the previous session ended"
USER_STOP = "[Request interrupted by user"


def cut_off(session, since):
    """Why the claude session `session`, resumed at `since` (epoch), was cut off at work:
    "background" (claude says background work did not finish), "turn" (its last turn
    never ended), or None, also when it ended a turn since."""
    path = transcript_file(session)
    if not path:
        return None
    try:
        entries = tail_entries(path)
    except OSError:
        return None
    last, lost = None, False
    for e in entries:
        if e.get("isSidechain"):
            continue
        at = iso_epoch((e.get("timestamp") or "")[:19] + "Z") or 0
        kind = e.get("type")
        if kind == "system" and e.get("subtype") == "turn_duration":
            if at >= since:
                return None
            last = "end"
        elif kind == "assistant" and at < since:
            last = "open"
        elif kind == "user" and not e.get("isMeta") and not e.get("isCompactSummary"):
            content = (e.get("message") or {}).get("content")
            if isinstance(content, list):
                content = "\n".join(b.get("text") or "" for b in content
                                    if isinstance(b, dict) and b.get("type") == "text")
            text = (content if isinstance(content, str) else "").lstrip()
            if at >= since:
                lost = lost or (text.startswith("<task-notification>") and (
                    "<status>stopped</status>" in text or LOST_WORK in text))
            elif text.startswith(USER_STOP):
                last = "end"
            elif not text.startswith(("<command-", "<local-command-")):
                last = "open"
    if lost:
        return "background"
    return "turn" if last == "open" else None


PR_FOOTER = re.compile(r"[*_`]*PR:?[*_`]*\s*#?\d+[*_`.]*$")


def last_said(session):
    """The last text a claude said in the main chain, read from the tail of its
    transcript: {text, at, asks}, or None. asks is True when that text is the very
    last entry and its last line ends in a question."""
    path = transcript_file(session)
    if not path:
        return None
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            start = max(0, fh.tell() - SAID_TAIL_BYTES)
            fh.seek(start)
            lines = fh.read().split(b"\n")
    except OSError:
        return None
    if start:
        lines = lines[1:]
    final = True
    for raw in reversed(lines):
        entry = parse_line(raw)
        if not entry or entry.get("isSidechain") \
                or entry.get("type") not in ("assistant", "user"):
            continue
        if entry["type"] == "user":
            final = False
            continue
        blocks = (entry.get("message") or {}).get("content")
        if not isinstance(blocks, list):
            blocks = []
        if any(isinstance(b, dict) and b.get("type") == "tool_use" for b in blocks):
            final = False
        texts = [b["text"] for b in blocks if isinstance(b, dict)
                 and b.get("type") == "text" and (b.get("text") or "").strip()]
        if not texts:
            continue
        said = [ln.strip() for ln in texts[-1].split("\n") if ln.strip()]
        # A worker ends its replies with a `PR: 12` line (prompts/work.md): not its words.
        line = next((ln for ln in reversed(said) if not PR_FOOTER.match(ln)), said[-1])
        asks = final and line.rstrip("*_`\"') ").endswith("?")
        text = one_line(line, len(line))
        # A long question keeps its end, where the question is.
        if asks and len(text) > SAID_MAX:
            text = "…" + text[1 - SAID_MAX:]
        return {"text": text[:SAID_MAX], "asks": asks,
                "at": iso_epoch((entry.get("timestamp") or "")[:19] + "Z") or 0}
    return None


def quiet_note(it):
    """The row note of an agent gone quiet: its last words, or that it has not
    reported when there are none."""
    said = (it or {}).get("said")
    if said and said.get("asks"):
        return f"asked you: {said['text']}"
    if said:
        return f"last said: {said['text']}"
    return "agent not reporting"


def note_said(it, live):
    """Keeps it["said"] current for an agent-driven item, and returns whether its
    agent asked the user something: it is idle, its last text is a question and
    nothing newer than that question was sent. A running agent keeps none."""
    state = live.get(it.get("session"), {}).get("state")
    if state == "running" or it.get("driver") != "agent":
        it.pop("said", None)
        return False
    said = last_said(it.get("claude_session"))
    if not said:
        it.pop("said", None)
        return False
    # An epic's orchestrator plan has its own approval flow, not a question.
    # A heartbeat (last_seen) does not answer it; a prompt sent after it does.
    sent = max(int(it.get("sent_at") or 0), int(it.get("added") or 0))
    said["asks"] = said["asks"] and state == "idle" and not it.get("epic") \
        and said["at"] >= sent
    it["said"] = said
    return said["asks"]


def stream_entries(path):
    """Every entry of a transcript, oldest first, one line at a time."""
    with open(path, "rb") as fh:
        for raw in fh:
            entry = parse_line(raw)
            if entry:
                yield entry


def typed_text(entry):
    """The text a person typed in a user entry, else None (tool results, meta
    and the harness's own messages are not the person's). An hc message loses
    its wrapper; an image alone reads as [image]."""
    if entry.get("isMeta") or entry.get("isCompactSummary") \
            or entry.get("isVisibleInTranscriptOnly"):
        return None
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        blocks = [b for b in content if isinstance(b, dict)]
        if any(b.get("type") == "tool_result" for b in blocks):
            return None
        text = "\n".join(b.get("text") or "" for b in blocks if b.get("type") == "text")
        if not text.strip() and any(b.get("type") == "image" for b in blocks):
            text = "[image]"
    else:
        return None
    text = text.strip()
    wrapped = HC_WRAPPER.match(text)
    if wrapped:
        text = wrapped.group(1).strip()
    if not text or text.startswith(INJECTED_PREFIXES):
        return None
    return text


def tool_summary(block):
    """'<name>: <short input>' for a tool_use block."""
    name = block.get("name") or "tool"
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
    short = next((str(inp[k]) for k in TOOL_INPUT_KEYS if inp.get(k)), "")
    if not short and inp:
        short = json.dumps(inp, ensure_ascii=False)
    short = " ".join(short.split())
    if len(short) > TOOL_SUMMARY_MAX:
        short = short[:TOOL_SUMMARY_MAX - 3] + "..."
    return f"{name}: {short}" if short else name


def finish_turn(turn):
    return {"id": turn["id"], "role": "assistant",
            "text": "\n\n".join(turn["texts"]).strip(), "at": turn["at"],
            "tools": turn["tools"]}


def chat_messages(entries):
    """Chat messages, oldest first: what a person typed, and each assistant turn.
    Claude writes one entry per content block, all with the API message id, so
    they merge into one turn."""
    turn = None
    for e in entries:
        if e.get("isSidechain"):
            continue
        if e.get("type") == "user":
            text = typed_text(e)
            if text is None:
                continue
            if turn is not None:
                yield finish_turn(turn)
                turn = None
            yield {"id": e.get("uuid"), "role": "user", "text": text,
                   "at": e.get("timestamp"), "tools": []}
        elif e.get("type") == "assistant":
            msg = e.get("message") or {}
            api_id = msg.get("id") or e.get("uuid")
            if turn is None or turn["api"] != api_id:
                if turn is not None:
                    yield finish_turn(turn)
                turn = {"api": api_id, "id": e.get("uuid"), "at": e.get("timestamp"),
                        "texts": [], "tools": []}
            content = msg.get("content")
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and block.get("text"):
                    turn["texts"].append(block["text"])
                elif block.get("type") == "tool_use":
                    turn["tools"].append(tool_summary(block))
    if turn is not None:
        yield finish_turn(turn)


def status_of(info):
    return (info.get("status") or {}).get("state") or "idle"


def blocked_of(info):
    status = info.get("status") or {}
    if status.get("state") != "blocked":
        return None
    return {"kind": status.get("kind"), "msg": status.get("msg")}


def speech_cmd(state):
    """The engine's last lines (view.json's header.engine.last) and its state."""
    out = {"agent": None, "terminal": None, "status": "offline",
           "paused": bool(state.get("paused")), "text": "", "at": None, "seq": 0}
    view = view_doc()
    engine = ((view or {}).get("header") or {}).get("engine") or {}
    if view is None or engine.get("mode") == "off":
        return out
    address = agent_address(HEADLESS_AGENT)
    # A hung engine is one the user must look at: the kitchen shows it as blocked.
    status = {"acting": "working", "stale": "blocked"}.get(engine.get("state"), "idle")
    out.update(terminal=address, agent=HC.prefix + address if address else None,
               status=status)
    last = engine.get("last")
    if last:
        text = "\n".join("- " + line for line in last.get("lines") or [])
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(last["at"]))
        # seq moves with the text, so a re-read of the same lines is a no-op.
        out.update(text=text, at=at, seq=zlib.crc32(f"{at}\n{text}".encode()))
    return out


def chat_page(path, after, limit):
    """-> (messages, reset): the newest `limit`, or the anchor then up to `limit`
    newer ones (the anchor first, since the mod updates by id). An unknown
    anchor (a session after /clear) gives the newest with reset set."""
    tail = list(chat_messages(tail_entries(path)))
    if after is None:
        return tail[-limit:], False
    ids = [m["id"] for m in tail]
    if after in ids:
        at = ids.index(after)
        return tail[at:at + 1 + limit], False
    # Older than the tail: stream from the start, keeping the anchor and the
    # messages after it.
    page = []
    for m in chat_messages(stream_entries(path)):
        if page:
            page.append(m)
            if len(page) > limit:
                break
        elif m["id"] == after:
            page.append(m)
    if page:
        return page, False
    return tail[-limit:], True


def chat_cmd(args):
    """The prompter's conversation (see chat_page) and its state."""
    after = flag_value(args, "--after")
    try:
        limit = int(flag_value(args, "--limit") or CHAT_LIMIT)
    except ValueError:
        raise SystemExit("--limit needs a number")
    limit = max(1, limit)
    out = {"terminal": None, "session": None, "status": "offline", "blocked": None,
           "reset": False, "messages": []}
    address = agent_address(PROMPTER_AGENT)
    info = terminal_info(address) if address else None
    if info is None:
        return out
    path = transcript_path(info)
    out.update(terminal=address, status=status_of(info), blocked=blocked_of(info))
    if path:
        out["session"] = os.path.basename(path)[:-len(".jsonl")]
        out["messages"], out["reset"] = chat_page(path, after, limit)
    elif after is not None:
        # A new session that has no transcript yet: what the mod holds is stale.
        out["reset"] = True
    return out


def chat_result(ok, error=None):
    """-> (exit code, the JSON to print) for chat-send and chat-keys."""
    if ok:
        return 0, {"ok": True}
    return (4 if error == "agent_blocked" else 1), {"ok": False, "error": error}


def chat_send(args):
    """chat-send <text...>: type it into the prompter. Exit 4 when the prompter
    is blocked on a prompt (answer that with chat-keys), 3 when none runs."""
    text = " ".join(args[1:]).strip()
    if not text:
        print("usage: scan.sh chat-send <text...>", file=sys.stderr)
        return 1
    if text == "/clear":
        # A /clear typed in the chat is the Clear button: the skill has to follow it.
        return chat_clear(args)
    address = agent_address(PROMPTER_AGENT)
    if address is None:
        print(json.dumps({"ok": False, "error": "no prompter running"}))
        return 3
    ok, error = HC.send(address, text)
    code, out = chat_result(ok, error)
    print(json.dumps(out))
    return code


CHAT_CLEAR_WAIT = 20  # seconds for /clear to start a new session


def chat_clear(_args):
    """chat-clear: /clear the prompter, wait for it to settle, then start the
    skill again with /octopilot:prompter. Exits as chat-send does."""
    address = agent_address(PROMPTER_AGENT)
    if address is None:
        print(json.dumps({"ok": False, "error": "no prompter running"}))
        return 3
    info = terminal_info(address) or {}
    before = live_session_id(info)
    ok, error = HC.send(address, "/clear")
    if ok:
        # The prompter is idle before /clear too, so wait for its new session first:
        # a command typed while the conversation resets is lost.
        deadline = time.time() + CHAT_CLEAR_WAIT
        while time.time() < deadline:
            info = terminal_info(address) or {}
            if before is None or live_session_id(info) not in (None, before):
                break
            time.sleep(0.5)
        time.sleep(1)
        HC.wait_idle(address)
        ok, error = HC.send(address, "/octopilot:prompter")
    code, out = chat_result(ok, error)
    print(json.dumps(out))
    return code


def chat_keys(args):
    """chat-keys <keys...>: press keys in the prompter, e.g. 1, 2 or esc to
    answer a permission prompt. Exit 4 when it is not blocked on a prompt, so
    no stray keystrokes reach it."""
    keys = args[1:]
    if not keys:
        print("usage: scan.sh chat-keys <keys...>", file=sys.stderr)
        return 1
    address = agent_address(PROMPTER_AGENT)
    info = terminal_info(address) if address else None
    if info is None:
        print(json.dumps({"ok": False, "error": "no prompter running"}))
        return 3
    if status_of(info) != "blocked":
        print(json.dumps({"ok": False, "error": "prompter is not blocked"}))
        return 4
    code, data, raw = hc(["keys", address, *keys])
    result_code, out = chat_result(code == 0, None if code == 0 else (error_code(data) or raw))
    print(json.dumps(out))
    return result_code


SELF_LOCKING = {"tick", "drain", "restore-sessions", "adopt-legacy-state", "epic-chat"}
# --------------------------------------------------------------- epic chats
#
# Each epic has its own claude, apart from the prompter: the user reads its plan and
# approves it there. It holds no slot and no OCTOPILOT_KEY, so it is never a worker.
# Its agent is chat-<repo>-<number>; a worker's is ap-, so the two never collide.

CHAT_PREFIX = "chat-"
CHAT_NAME_MAX = 32  # herdr's agent name limit
EPIC_CHAT_COMMAND = "/octopilot:epic-chat"
EPIC_CHAT_LOCK = "epic-chat.lock"  # in the state dir: its starters take turns


def epic_chat_name(key_):
    """chat-<repo>-<number>, cut to CHAT_NAME_MAX characters with the number kept."""
    slug, num, _ = split_key(key_)
    repo = re.sub(r"[^a-z0-9_-]+", "-", slug.split("/", 1)[-1].lower()).strip("-")
    suffix = f"-{num}"
    return f"{CHAT_PREFIX}{repo}"[:CHAT_NAME_MAX - len(suffix)].rstrip("-") + suffix


def epic_record(state, key_):
    """The epic record of the tracked epic key_, or None."""
    it = state.get("items", {}).get(key_)
    return it["epic"] if epic_module.is_epic(it) else None


def epic_chat_folder():
    """Where an epic's chat starts: the orchestrator's folder, else the home folder."""
    return os.environ.get("OCTOPILOT_ORCH_CWD") or os.path.expanduser("~")


def epic_chat_reply(error=None, target=None, started=False, resumed=False):
    return {"ok": error is None, "error": error, "target": target, "started": started,
            "resumed": resumed, "backend": spawn_backend().name}


@contextmanager
def epic_chat_locked():
    """Held while an epic's chat is found or started: the engine and p start one chat."""
    with flock_file(os.path.join(os.path.dirname(STATE_FILE) or ".", EPIC_CHAT_LOCK)):
        yield


def epic_chat_record(key_, **fields):
    """Write fields into the epic's chat record, under the state lock. -> False when the
    epic is no longer tracked."""
    with locked():
        state = load()
        rec = epic_record(state, key_)
        if rec is None:
            return False
        epic_module.chat_of(rec).update(fields)
        save(state)
        return True


def epic_chat_find(key_):
    """The epic's running chat: "hc:<terminal>" or the herdr agent's name, else None. A
    bare shell in the chat's terminal is a chat that exited: it is ended, and None says so."""
    name = epic_chat_name(key_)
    if spawn_backend() is not HC:
        return name if herdr(["agent", "get", name])[0] == 0 else None
    target = HC.find(name)
    if target is None:
        return None
    address = target[len(HC.prefix):]
    if terminal_state(address, int(time.time() * 1000)) == "bare":
        end_terminal(address)
        return None
    return target


def epic_chat_start_hc(key_, chat):
    """Start the chat in a hidden hc terminal: resumed when its recorded claude has a
    transcript and runs nowhere, else new, with the opening command. -> (fields, None)
    with fields target, session, tab and resumed, or (None, error)."""
    old = chat.get("session")
    resume = old if transcript_file(old) and not session_live(old) else None
    model = os.environ.get("MODEL_PROMPTER", "")
    if resume:
        session = resume
        argv = HC.spawn_command(model, resume=resume, epic=key_)
    else:
        session = str(uuid.uuid4())
        argv = HC.spawn_command(model, session=session, epic=key_) + [EPIC_CHAT_COMMAND]
    # The login environment may carry a key: the chat must not get one.
    argv = ["env", "-u", "OCTOPILOT_KEY"] + argv[1:]
    name = epic_chat_name(key_)
    labels = {"octopilot.agent": name, "octopilot.epic": key_, "octopilot.dir": OCTOPILOT_DIR,
              "octopilot.state": os.path.dirname(STATE_FILE), "octopilot.session": session}
    space = octopilot_space()
    if space:
        labels["octopilot.space"] = space
    try:
        address = hc_start(argv, epic_chat_folder(), labels, keep=False)
    except SystemExit as e:
        return None, str(e.code)
    return {"target": f"{HC.prefix}{address}", "session": session, "tab": None,
            "resumed": resume is not None}, None


def epic_chat_start_herdr(key_):
    """Start the chat in a new tab of the Octopilot workspace, then give it the opening
    command. -> (fields, None) with fields target, session, tab and resumed, or (None, error)."""
    ws = octopilot_workspace()
    if ws is None:
        return None, "no Octopilot workspace open"
    slug, num, _ = split_key(key_)
    code, data, raw = herdr(["tab", "create", "--workspace", ws, "--cwd", epic_chat_folder(),
                             "--label", f"chat {slug.split('/', 1)[-1]}!{num}", "--no-focus",
                             "--env", f"OCTOPILOT_DIR={OCTOPILOT_DIR}",
                             "--env", f"OCTOPILOT_STATE_DIR={os.path.dirname(STATE_FILE)}",
                             "--env", f"OCTOPILOT_EPIC={key_}",
                             "--env", "OCTOPILOT_KEY="], timeout=90)
    if code != 0:
        return None, f"herdr tab create failed: {raw}"
    tab, pane = data["result"]["tab"]["tab_id"], data["result"]["root_pane"]["pane_id"]
    name = epic_chat_name(key_)
    args = ["agent", "start", name, "--kind", "claude", "--pane", pane, "--timeout", "60000"]
    model = os.environ.get("MODEL_PROMPTER", "")
    if model:
        args += ["--", "--model", model]
    # The same retry as HerdrBackend.start_agent: its pane's shell may still be starting.
    for _ in range(3):
        code, data, raw = herdr(args, timeout=90)
        if code == 0 or error_code(data) == "agent_not_ready":
            break
        time.sleep(2)
    if code != 0:
        herdr(["tab", "close", tab])
        if error_code(data) == "agent_not_ready":
            return None, (f"claude is waiting on a question in {epic_chat_folder()}, probably "
                          "whether to trust it: open claude there once and answer it")
        return None, f"herdr agent start failed: {raw}"
    code, _, raw = herdr(["agent", "prompt", name, EPIC_CHAT_COMMAND], timeout=120)
    if code != 0:
        herdr(["tab", "close", tab])
        return None, f"herdr agent prompt failed: {raw}"
    return {"target": name, "session": None, "tab": tab, "resumed": False}, None


def epic_chat_ensure(key_):
    """Find the epic's chat, or start it, once. It reads the record under the chat lock, so
    never call it under locked(): the writes take that lock after it. A found chat is never
    typed into. -> {"ok", "error", "target", "started", "resumed", "backend"}."""
    name = epic_chat_name(key_)
    with epic_chat_locked():
        rec = epic_record(load(), key_)
        if rec is None:
            return epic_chat_reply(error="not an epic")
        chat = epic_module.chat_of(rec)
        target = epic_chat_find(key_)
        started = resumed = False
        if target is not None:
            fields = {"session": chat.get("session"), "tab": chat.get("tab")}
            if target.startswith(HC.prefix):
                live = live_session_id(terminal_info(target[len(HC.prefix):]) or {})
                if live and transcript_file(live):
                    fields["session"] = live
        else:
            if spawn_backend() is HC:
                fields, error = epic_chat_start_hc(key_, chat)
            else:
                fields, error = epic_chat_start_herdr(key_)
            if error:
                return epic_chat_reply(error=error)
            target = fields.pop("target")
            resumed = fields.pop("resumed")
            started = not resumed
        if not epic_chat_record(key_, agent=name, failed=None, **fields):
            # The epic left the state while its chat started: the new chat goes with it.
            if started or resumed:
                epic_chat_close({"epic": {"chat": {"agent": name, "tab": fields.get("tab")}}})
            return epic_chat_reply(error="not an epic")
    return epic_chat_reply(target=target, started=started, resumed=resumed)


def epic_chat_close(it):
    """Close the epic's chat: end its hc terminal, or close its herdr tab. -> the line for
    the log, or None when the epic has no chat. A failure is the line, never an exception."""
    chat = (it.get("epic") or {}).get("chat") or {}
    name = chat.get("agent")
    if not name:
        return None
    if spawn_backend() is HC:
        target = HC.find(name)
        if target is None:
            return f"chat {name} was not running"
        code, raw = end_terminal(target[len(HC.prefix):])
        return f"chat {name} ended" if code == 0 else f"chat {name} end failed: {raw}"
    if not chat.get("tab"):
        return f"chat {name} was not running"
    code, _, raw = herdr(["tab", "close", chat["tab"]])
    return f"chat {name} closed" if code == 0 else f"chat {name} close failed: {raw}"


def epic_plan(state, args):
    """epic-plan <key>: print the plan the epic's chat shows, and record its rev as shown,
    which lets approve take that rev (decision 4). Only the user's chat may run it."""
    if os.environ.get("OCTOPILOT_KEY"):
        print("only the user's chat shows a plan", file=sys.stderr)
        return 1
    if len(args) < 2:
        print("usage: scan.sh epic-plan <key>", file=sys.stderr)
        return 1
    key_ = resolve_key(state, args[1])
    it = state["items"].get(key_)
    if not epic_module.is_epic(it):
        print("not an epic", file=sys.stderr)
        return 1
    if os.environ.get("OCTOPILOT_EPIC") not in epic_module.own_keys(it, key_):
        print("only the epic's own chat shows its plan", file=sys.stderr)
        return 1
    rec = it["epic"]
    text = epic_module.plan_text(rec, key_, it.get("last_report") or {})
    if text is None:
        print("no session is proposed", file=sys.stderr)
        return 1
    epic_module.chat_of(rec)["shown"] = {"rev": epic_module.rev_of(rec), "at": int(time.time())}
    save(state)
    print(text)
    return 0


def epic_show(state, args):
    """epic-show <key>: the epic's state as JSON, read fresh by its chat on every answer."""
    if len(args) < 2:
        print("usage: scan.sh epic-show <key>", file=sys.stderr)
        return 1
    it = state["items"].get(resolve_key(state, args[1]))
    if not epic_module.is_epic(it):
        print("not an epic", file=sys.stderr)
        return 1
    rec = it["epic"]
    rep = it.get("last_report") or {}
    owned = epic_module.owned_caps(it, rep, time.time(), bool(hold_of(it)))
    stage = rec.get("stage")
    if not stage:
        backend = backend_for(it.get("session"))
        live = backend.live().get(it["session"]) if backend else None
        stage = epic_module.stage(rec, (live or {}).get("state") == "running", rep, owned)
    sessions = []
    for c in rec["children"]:
        item = state["items"].get(c["key"]) if c["key"] else None
        srep = (item or {}).get("last_report") or {}
        sessions.append({
            "id": c["id"], "key": c["key"], "repo": c["repo"], "title": c["title"],
            "state": c["state"],
            "status": epic_module.session_status(c) if c["state"] == "started" else None,
            "deciding": c["id"] in owned,
            "pr": c["pr"],
            "report": {"state": srep.get("state"), "at": srep.get("at"),
                       "line": report_line(srep.get("msg"))}})
    doc = {"key": args[1], "title": rec["title"], "rev": epic_module.rev_of(rec),
           "stage": stage,
           "report": {"state": rep.get("state"), "at": rep.get("at"), "msg": rep.get("msg")},
           "sessions": sessions}
    print(json.dumps(doc, indent=2, sort_keys=True))
    return 0


def epic_chat_cmd(args):
    """epic-chat <key> [--close]: find or start the epic's chat, and print its target; with
    --close, end it instead (a trial, or an orphan whose epic left the state)."""
    if len(args) < 2:
        print("usage: scan.sh epic-chat <key> [--close]", file=sys.stderr)
        return 1
    key_ = args[1]
    if "--close" in args[2:]:
        it = load()["items"].get(key_)
        if not epic_module.is_epic(it):
            print("not an epic", file=sys.stderr)
            return 1
        print(epic_chat_close(it) or f"chat of {key_} has no agent recorded")
        return 0
    r = epic_chat_ensure(key_)
    if not r["ok"]:
        print(r["error"], file=sys.stderr)
        return 1
    print(r["target"])
    return 0


READ_ONLY = {"render", "status", "siblings", "snapshot", "wind-down", "plugin-settings",
             "inbox", "installed-dir", "speech", "chat", "chat-send", "chat-clear", "chat-keys",
             "launcher-session", "host-space", "core-layout", "layout-plan", "layout-done",
             "draft", "epic-show"}


def claude_plugin_dirs():
    """The entries of CLAUDE_CODE_PLUGIN_DIRS in ~/.claude/settings.json, as listed."""
    try:
        with open(os.path.expanduser("~/.claude/settings.json")) as f:
            settings = json.load(f)
    except (OSError, ValueError):
        return []
    env = settings.get("env") if isinstance(settings, dict) else None
    listed = env.get("CLAUDE_CODE_PLUGIN_DIRS") if isinstance(env, dict) else None
    return [e for e in (listed if isinstance(listed, str) else "").split(":") if e]


def is_octopilot_plugin(entry):
    """True when the plugin dir of a settings entry (~ expanded) is octopilot's,
    by the name in its manifest."""
    try:
        with open(os.path.join(os.path.expanduser(entry), ".claude-plugin", "plugin.json")) as f:
            return json.load(f).get("name") == "octopilot"
    except (OSError, ValueError, AttributeError):
        return False


def installed_dir():
    """The live checkout: the parent of the octopilot plugin dir that settings.json
    loads. ~/src/octopilot when settings.json lists none."""
    for entry in claude_plugin_dirs():
        if is_octopilot_plugin(entry):
            return os.path.dirname(os.path.realpath(os.path.expanduser(entry)))
    return os.path.realpath(os.path.expanduser("~/src/octopilot"))


def plugin_settings():
    """--settings JSON that loads this checkout's octopilot plugin in place of
    the installed one, keeping the other plugin dirs of settings.json. Empty on
    the live checkout, which already loads its own plugin."""
    if os.path.realpath(OCTOPILOT_DIR) == os.path.realpath(installed_dir()):
        return ""
    own = os.path.join(OCTOPILOT_DIR, "plugin")
    dirs, placed = [], False
    for entry in claude_plugin_dirs():
        # Every octopilot copy goes, so only the worktree's loads; the first one's
        # place is kept.
        if is_octopilot_plugin(entry):
            if not placed:
                dirs.append(own)
                placed = True
        else:
            dirs.append(entry)
    if not placed:
        dirs.insert(0, own)
    return json.dumps({"env": {"CLAUDE_CODE_PLUGIN_DIRS": ":".join(dirs)}})


def is_live_state(d):
    """True when the state dir d is a running Octopilot's: the legacy one, or one under
    octopilot-groups/ (realpaths, so a symlink to either counts)."""
    real = os.path.realpath(d)
    groups = os.path.realpath(GROUPS_STATE_DIR)
    return real == os.path.realpath(LEGACY_STATE_DIR) or real.startswith(groups + os.sep)


def engine_allowed(checkout):
    """Whether the checkout may run tick, which saves state: the live one, or one whose
    OCTOPILOT_STATE_DIR is a scratch dir, not a live state (a code-changes claude has
    one set)."""
    if os.path.realpath(checkout) == os.path.realpath(installed_dir()):
        return True
    return bool(os.environ.get("OCTOPILOT_STATE_DIR")) and \
        not is_live_state(os.path.dirname(STATE_FILE))


def engine_mode(args=(), checkout=None):
    """off, plan or on: OCTOPILOT_ENGINE picks it, and `tick --plan` forces plan.
    Off wherever engine_allowed() refuses the checkout (this one unless
    `checkout` names the caller's): a worktree's events would land in the live
    log."""
    mode = "plan" if "--plan" in args else os.environ.get("OCTOPILOT_ENGINE", "on")
    if mode not in ("plan", "on") or not engine_allowed(checkout or OCTOPILOT_DIR):
        return "off"
    return mode


@contextmanager
def exec_lock():
    """Yields True while holding exec.lock, False at once when another run holds
    it. Waiting would spend the dashboard's timeout on someone else's actions."""
    os.makedirs(os.path.dirname(EXEC_LOCK), exist_ok=True)
    with open(EXEC_LOCK, "w") as ex:
        try:
            fcntl.flock(ex.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def adopt_legacy_state(args):
    """adopt-legacy-state <folder>: make the legacy state dir the state of a group for
    <folder>, in place (nothing moves, so running workers keep their state dir).
    Its `group` record names the folder and octopilot-groups/<name> links to it.
    Both engine locks are held while it writes."""
    if len(args) != 2:
        print("usage: scan.sh adopt-legacy-state <folder>", file=sys.stderr)
        return 1
    if not os.path.isdir(args[1]):
        print(f"not a folder: {args[1]}", file=sys.stderr)
        return 1
    folder = os.path.realpath(args[1])
    config = os.path.join(folder, ".octopilot.sh")
    # Without it config.sh drops the default repos and narrows the scan, so a
    # scan.sh run would remove the live state's sessions from the scope.
    if not os.path.isfile(config):
        print(f"refused: {config} is missing: write it first", file=sys.stderr)
        return 1
    code, _, err = sh(["bash", "-n", config])
    if code != 0:
        print(f"refused: {config} does not parse: {err}", file=sys.stderr)
        return 1
    # The group's name, as the launcher and config.sh give it (group-name.sh).
    code, name, err = sh(["bash", "-c", 'source "$1" && group_name_of "$2"', "bash",
                          os.path.join(os.path.dirname(os.path.abspath(__file__)), "group-name.sh"),
                          folder])
    if code != 0:
        print(f"refused: {err}", file=sys.stderr)
        return 1
    legacy = LEGACY_STATE_DIR
    record = os.path.join(legacy, "group")
    groups = os.path.join(os.path.dirname(legacy), "octopilot-groups")
    target = os.path.join(groups, name)
    # The launcher's rename check: a second group for this folder would be refused there, and
    # adopt could not be run again, so refuse here with the same hint.
    for rec in glob.glob(os.path.join(groups, "*", "group")):
        other_dir = os.path.dirname(rec)
        other = os.path.basename(other_dir)
        if other == name or os.path.realpath(other_dir) == os.path.realpath(legacy):
            continue
        try:
            with open(rec) as fh:
                recorded = next((ln[len("folder="):].strip() for ln in fh if ln.startswith("folder=")), "")
        except OSError:
            continue
        if recorded == folder:
            print(f"refused: {folder} is the group {other} (octopilot-groups/{other}), and its "
                  f"OCTOPILOT_NAME now names it {name}. To rename it, close Octopilot and move "
                  f"octopilot-groups/{other} to octopilot-groups/{name}, then re-run "
                  f"herdr-app/install.sh and remove the octopilot-{other} entry from programs.json "
                  f"by hand; or set OCTOPILOT_NAME back to {other}", file=sys.stderr)
            return 1
    if os.path.islink(legacy):
        print(f"refused: {legacy} is a symlink", file=sys.stderr)
        return 1
    if not os.path.isdir(legacy):
        print(f"refused: no legacy state dir at {legacy}", file=sys.stderr)
        return 1
    with ExitStack() as stack:
        for name in ("tick.lock", "exec.lock"):
            fh = stack.enter_context(open(os.path.join(legacy, name), "w"))
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                print(f"refused: {name} is held, an Octopilot run is acting; "
                      "run again when it is idle", file=sys.stderr)
                return 1
        if os.path.lexists(record):
            try:
                with open(record) as fh:
                    owner = fh.read().strip()
            except OSError:
                owner = "(unreadable)"
            print(f"refused: {legacy} is already a group: {owner}", file=sys.stderr)
            return 1
        if os.path.lexists(target) and not (
                os.path.islink(target)
                and os.path.realpath(target) == os.path.realpath(legacy)):
            print(f"refused: {target} already exists", file=sys.stderr)
            return 1
        # The link goes first: a failure after the record is written would leave
        # "already a group" with no way to repair it. A link without a record is
        # accepted by the check above, so a re-run finishes the job.
        os.makedirs(groups, exist_ok=True)
        if not os.path.lexists(target):
            try:
                os.symlink(legacy, target)
            except OSError as e:
                print(f"refused: cannot link {target}: {e}", file=sys.stderr)
                return 1
        tmp = f"{record}.tmp.{os.getpid()}"
        with open(tmp, "w") as fh:
            fh.write(f"folder={folder}\n")
        os.replace(tmp, record)
    print(f"adopted {legacy} as the state of {folder}")
    print(f"  {record}: folder={folder}")
    print(f"  {target} -> {legacy}")
    print("next: open it with herdr/open-gui.sh " + folder)
    print("the running Octopilot keeps its old scope until its headless engine restarts")
    return 0


@label_scoped
def tick(args):
    """tick [--quiet] [--plan] [--refresh] [--legacy] [--all] [--fresh KEY]...: one scan
    that saves the transitions it finds, writes the dashboard's snapshot from the same
    rows, then runs the engine. --fresh KEY re-reads that item's GitHub data and --all
    every read, whatever its age. `scan` and `refresh` are this command with --legacy:
    an orchestrator still running them is told to stop, and gets no engine rows."""
    mode = engine_mode(args)
    os.makedirs(os.path.dirname(TICK_LOCK), exist_ok=True)
    with open(TICK_LOCK, "w") as lk:
        try:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("tick already running")
            return 0
        if octopilot_closed():
            # Every worker tab is gone with the space: keep the rows, untouched.
            # The check calls herdr-app, so it runs outside the state lock.
            with locked():
                entered = not os.path.exists(CLOSED_FILE)
                if entered:
                    open(CLOSED_FILE, "w").close()
                    log_event("closed")
            if entered and "--quiet" not in args:
                print("octopilot closed: its space is gone; run Open Octopilot")
            return 0
        if os.path.exists(CLOSED_FILE) and octopilot_reopened():
            os.remove(CLOSED_FILE)
        with locked():
            state = load()
            info = {}
            # A plain tick makes the call it always made: only named reads add keywords.
            reads = {}
            if "--all" in args:
                reads["read_all"] = True
            fresh = [resolve_key(state, args[i + 1]) for i, a in enumerate(args[:-1])
                     if a == "--fresh"]
            if fresh:
                reads["fresh"] = fresh
            rows, active, n, untracked = scan(state, refresh="--refresh" in args,
                                              info=info, links=True, **reads)
            # The notes print when they change, not on every tick.
            notes = info.get("home_skipped", [])
            if notes != state.get("home_notes", []):
                for note in notes:
                    print(note, file=sys.stderr)
            state["home_notes"] = notes
            for k, reason in info["revived"]:
                log_event("unhold", k, reason=reason)
            for k, rounds, why in info["capped"]:
                log_event("capped", k, round=rounds, why=why)
            for k, verdict, files in info["published"]:
                log_event("published", k, verdict=verdict)
                remove_files(files)
            for k, session in info["rehomed"]:
                log_event("rehome", k, session=session)
            for k, added in info["grown"]:
                log_event("stack-grew", k,
                          added=" ".join(f"#{n}" for n in added))
            for kind, k, _ in rows:
                if kind == "GONE":
                    log_event("gone", k)
            record_launcher_sessions(state)
            counts = {}
            for kind, _, _ in rows:
                counts[kind] = counts.get(kind, 0) + 1
            # The event log is shown on every dashboard; log a tick only when
            # the table changed, not once per two minutes.
            changed = counts != state.get("tick_counts")
            state["tick_counts"] = counts
            state["last_tick"] = int(time.time())
            state.pop("orch", None)
            save(state)
            snap = snapshot_doc(state, state, rows, active, n, untracked, info)
            write_snapshot(snap)
            if changed:
                log_event("tick", active=active, counts=counts)
            # `shown` is only what is printed: the engine below gets every row.
            shown = rows
            if "--legacy" in args and mode == "on":
                # The engine acts on these kinds itself: the table leaves them out.
                import engine
                print("octopilot has no orchestrator any more: stop ticking, "
                      "the engine acts on every row")
                shown = [r for r in rows if r[0] not in engine.PLANNED]
            if "--quiet" not in args:
                render(shown, active, n, state, untracked, snap["slots"])
        if mode == "off" and "--plan" in args and "--quiet" not in args:
            print(f"engine off here: {OCTOPILOT_DIR} is not the live checkout "
                  "and OCTOPILOT_STATE_DIR is unset or a live state; a scratch "
                  "OCTOPILOT_STATE_DIR outside the live state dirs lets it run")
        # A legacy tick never acts: the dashboard runs the engine, and a
        # leftover orchestrator's Bash call would time out mid-action.
        if mode != "off" and "--legacy" not in args:
            import engine
            with exec_lock() as held:
                # The budget counts from here: the scan is not the engine's to pay for.
                if held:
                    lines = engine.run_rows(rows, mode, time.monotonic())
                elif "--quiet" not in args:
                    lines = ["engine busy: another run acts, the next tick does"]
                else:
                    lines = []
            if lines:
                print("\n".join(lines))
    return 0


@label_scoped
def drain(args):
    """drain [--quiet] [--plan]: handle the inbox's requests in order, then the
    queued sends. The dashboard runs it quiet when a request lands; --quiet
    hides only the off and busy notices, never the outcome lines."""
    if octopilot_closed():
        if "--quiet" not in args:
            print("octopilot closed: nothing drained")
        return 0
    mode = engine_mode(args)
    if mode == "off":
        if "--quiet" not in args:
            print("engine off here: nothing drained")
        return 0
    import engine
    with exec_lock() as held:
        if not held:
            # The dashboard's next wake (a minute at most) drains again.
            if "--quiet" not in args:
                print("engine busy: another run acts, the drain retries later")
            return 0
        lines = engine.drain(mode, time.monotonic())
    if lines:
        print("\n".join(lines))
    return 0


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else "scan"
    # scan and refresh are tick: mapped before the lock checks below, or tick
    # would take the state lock twice in one process and deadlock.
    if cmd in ("scan", "refresh"):
        args = ["tick", *args[1:], "--legacy"]
        args += ["--refresh"] if cmd == "refresh" else []
        cmd = "tick"
    if cmd in READ_ONLY:
        return dispatch(cmd, args, load())
    # These take the state lock themselves, step by step, rather than for the
    # whole command.
    if cmd in SELF_LOCKING:
        return dispatch(cmd, args, None)
    # scan mutates (registry memo, feedback_seen stamps) and every other
    # command is a read-modify-write, so both run under the lock.
    with locked():
        return dispatch(cmd, args, load())


def dispatch(cmd, args, state):
    if cmd == "tick":
        return tick(args)
    if cmd == "drain":
        return drain(args)
    if cmd == "snapshot":
        snap = snapshot(state)
        if "--quiet" not in args:
            print(json.dumps(snap, indent=2, sort_keys=True))
        return 0
    if cmd == "report":
        return report(state, args)
    if cmd == "review-draft":
        # review-draft <key> <pr>=<file>... [--note <text>]: an agent's review, drafted, not posted.
        return register_draft(state, args)
    if cmd == "draft":
        return show_draft(state, args)
    if cmd == "inbox":
        return inbox(state)
    if cmd == "request":
        # A command from the dashboard, the prompter or a worker, queued for the
        # engine's drain. A worker's --from defaults to $OCTOPILOT_KEY (herdr/README.md).
        rest = args[1:]
        sender = os.environ.get("OCTOPILOT_KEY") or None
        if rest[:1] == ["--from"]:
            if len(rest) < 2:
                print("usage: request [--from <key>] <command...>", file=sys.stderr)
                return 1
            sender, rest = rest[1], rest[2:]
        text = " ".join(rest).strip()
        if not text:
            print("usage: request [--from <key>] <command...>", file=sys.stderr)
            return 1
        if sender is not None:
            import engine  # lazy: only an agent's request needs the engine's checks
            why = engine.agent_refusal(engine.parse_request(text), state, sender)
            if why:
                print(f"request refused: {why}", file=sys.stderr)
                return 1
            sender = resolve_key(state, sender)
            # Queueing is a sign of life: the agent's last report is history now.
            state["items"][sender]["last_seen"] = int(time.time())
        to_inbox(state, f"REQUEST {text}", sender=sender,
                 chat=os.environ.get("OCTOPILOT_EPIC") or None)
        log_event("request", sender, text=text[:200])
        print(f"queued: {text}")
        return 0
    if cmd == "send":
        # send <key> <text...>: prompt the item's agent, wherever it runs.
        return send_item(state, args[1], " ".join(args[2:]))
    if cmd == "send-code":
        # send-code <text...>: prompt the code-changes agent. Not an item: it
        # holds no slot and is never scanned.
        text = " ".join(args[1:]).strip()
        if not text:
            print("usage: send-code <text...>", file=sys.stderr)
            return 1
        sent, err = send_code(state, text)
        if err:
            # Kept, not dropped: the tab may just be closed for now.
            print(f"{CODE_AGENT}: {err} -- kept, {len(state['code_pending'])} "
                  "pending; the engine retries them on its next run. Do not resend.")
            return 0
        print(f"sent to {CODE_AGENT}" + (f" ({sent} with earlier queued)"
                                         if sent > 1 else ""))
        return 0
    if cmd == "host-space":
        # host-space: the Octopilot space (GUI) or workspace (TUI) that worker tabs open in.
        # With WORKER_HOST=space nothing: workers open as spaces, the old layout.
        host = None
        if worker_host() == "tab":
            host = octopilot_space() if spawn_backend() is HC else octopilot_workspace()
        if host:
            print(host)
        return 0
    if cmd == "core-layout":
        # core-layout: herdr-app's layout as herdr-core holds it, no window needed.
        # --pending adds the labelled tabs no window has adopted yet.
        print(json.dumps(core_layout(pending="--pending" in args)))
        return 0
    if cmd == "layout-plan":
        # layout-plan: layout.json with the live facts the finisher needs (layout_plan).
        plan, err = layout_plan(state)
        if err:
            print(err, file=sys.stderr)
            return 1
        print(json.dumps(plan))
        return 0
    if cmd == "layout-done":
        # layout-done: the window steps are finished, so the pending file goes.
        try:
            os.remove(LAYOUT_PENDING_FILE)
        except FileNotFoundError:
            pass
        return 0
    if cmd == "speech":
        print(json.dumps(speech_cmd(state)))
        return 0
    if cmd == "chat":
        print(json.dumps(chat_cmd(args)))
        return 0
    if cmd == "chat-send":
        return chat_send(args)
    if cmd == "chat-clear":
        return chat_clear(args)
    if cmd == "chat-keys":
        return chat_keys(args)
    if cmd == "launcher-session":
        return launcher_session(args, state)
    if cmd == "epic-plan":
        # epic-plan <key>: the plan the epic's chat shows; records its rev as shown.
        return epic_plan(state, args)
    if cmd == "epic-show":
        return epic_show(state, args)
    if cmd == "epic-chat":
        # epic-chat <key> [--close]: find or start the epic's chat, or close it.
        return epic_chat_cmd(args)
    if cmd == "reboot":
        return reboot(state, args[1])
    if cmd == "restore-sessions":
        return restore_sessions(args)
    if cmd == "adopt-legacy-state":
        return adopt_legacy_state(args)
    if cmd in ("read", "focus") and len(args) < 2:
        print(f"usage: scan.sh {cmd} <item>", file=sys.stderr)
        return 1
    if cmd == "read":
        # read <item>: the item's agent screen, whichever backend runs it.
        return read_item(state, args[1])
    if cmd == "focus":
        # focus <item>: show the item's agent in its workspace or space.
        return focus_item(state, args[1])
    if cmd == "render":
        # render <template> KEY=VAL ...
        subs = dict(kv.split("=", 1) for kv in args[2:] if "=" in kv)
        print(render_for(state, args[1], subs))
        return 0
    if cmd == "spawn":
        # spawn <key> <branch> <title> [--new] [--stack "PR:branch ..."]
        return spawn(state, args[1], args[2], args[3], "--new" in args[4:],
                     stack_spec=flag_value(args, "--stack"))
    if cmd == "restack":
        return restack(state, args[1])
    if cmd == "investigate":
        # investigate <slug> <name> <branch> <title> <question> [--read-only]
        slug_, name, branch, title, question = args[1:6]
        return spawn(state, key(slug_, name, "investigate"), branch, title,
                     True, question=question,
                     read_only="--read-only" in args[6:])
    if cmd == "siblings":
        print_siblings(state, args[1],
                       args[2] if len(args) > 2 else None)
        return 0
    if cmd == "cleanup":
        return cleanup(state, args[1])
    if cmd == "force-remove":
        return force_remove(state, args[1])
    if cmd == "wind-down":
        print(f"WIND_DOWN {wind_down() or 'off'} ({wind_down_span()})")
        return 0
    if cmd == "status":
        print(json.dumps(state, indent=2, sort_keys=True))
        return 0
    if cmd in ("pause", "resume"):
        print(f"paused={set_paused(state, cmd == 'pause')['paused']}")
        return 0
    if cmd == "decline":
        decline(state, args[1:])
        print("declined:", " ".join(args[1:]))
        return 0
    if cmd == "undecline":
        undecline(state, args[1:])
        print("undeclined:", " ".join(args[1:]))
        return 0
    if cmd == "installed-dir":
        # installed-dir: the live checkout, as settings.json loads it (open-gui.sh uses it).
        print(installed_dir())
        return 0
    if cmd == "plugin-settings":
        # plugin-settings: the --settings JSON for a worktree's claude, nothing
        # on the live checkout (open-gui.sh uses it).
        settings = plugin_settings()
        if settings:
            print(settings)
        return 0
    if cmd == "track":
        # track <key> <mode> <branch> <session> [pr]
        k, mode, branch, session = args[1:5]
        pr = int(args[5]) if len(args) > 5 else None
        backend = backend_for(session)
        if backend is None:
            print(f"{session} is not a herdr workspace (w12), herdr tab (w12:t1), "
                  "herdr-app space (sp<hex>) or herdr-app tab (tb<hex>) id",
                  file=sys.stderr)
            return 1
        sessions, answered, open_ws = all_sessions()
        if listed(answered, session) and session not in open_ws:
            print(f"{session} is not an open {host_noun(backend, session)}",
                  file=sys.stderr)
            return 1
        reviewed = None
        if pr and mode == "comment":
            reviewed = last_own_review(
                pr_detail(k.split("#")[0], pr), whoami(state))
        state["items"][k] = {"mode": mode, "branch": branch, "session": session,
                             "pr": pr, "reviewed_sha": reviewed,
                             "phase": "working", "added": int(time.time()),
                             "driver": "agent" if mode == "fix" else "orchestrator"}
        # Name its agent so it can be addressed.
        it = state["items"][k]
        it["backend"] = backend.name
        space = next((s.get("space") for s in sessions if s["id"] == session), None) \
            if is_tab(session) else None
        if space:
            it["space"] = space
        occupant = backend.live().get(session) or {}
        if occupant.get("agent"):
            it["agent"] = occupant["agent"]
        elif occupant.get("pane"):
            name = agent_name(k)
            if backend.rename(occupant, name):
                it["agent"] = name
        save(state)
        log_event("track", k, mode=mode, branch=branch, session=session)
        print(f"tracked {k} mode={mode} branch={branch} session={sid(session)}")
        return 0
    if cmd == "ack-push":
        # ack-push <key>: the user has read the report or seen the PUSHED flag.
        # A PUSHED card's new commits are acknowledged until a re-request or
        # a further push; a read-only investigation's report is read.
        r = ack_item(state, args[1])
        if not r["ok"]:
            print(r["error"], file=sys.stderr)
            return 1
        print(r["msg"])
        return 0
    if cmd in ("hold", "park"):
        # hold <key> [reason]: the dashboard's `d` holds a card. It stays
        # tracked, holds no slot, and wakes on new activity (see hold_wake).
        # park is the old name.
        r = hold_item(state, args[1], " ".join(args[2:]))
        if not r["ok"]:
            print(r["error"], file=sys.stderr)
            return 1
        print(r["msg"])
        return 0
    if cmd in ("unhold", "unpark"):
        r = unhold_item(state, args[1])
        if not r["ok"]:
            print(r["error"], file=sys.stderr)
            return 1
        print(r["msg"])
        return 0
    if cmd == "detach":
        # detach <key>: close its workspace or space, keep the worktree and
        # branch, and drop the item so it holds no slot (it is proposed again).
        # Reverse by hand: reopen the worktree, start claude in it, then `track`.
        r = detach_item(state, args[1])
        if not r["ok"]:
            print(r["error"], file=sys.stderr)
            return 1
        print(r["msg"])
        return 0
    if cmd == "untrack":
        for k in args[1:]:
            state["items"].pop(k, None)
            log_event("untrack", k)
        save(state)
        print("untracked:", " ".join(args[1:]))
        return 0
    if cmd == "set-phase":
        k, phase = args[1], args[2]
        if k in state["items"]:
            state["items"][k]["phase"] = phase
            save(state)
            log_event("phase", k, phase=phase)
            print(f"{k} phase={phase}")
        else:
            print(f"unknown item {k}", file=sys.stderr)
            return 1
        return 0
    if cmd == "mark-feedback":
        # mark-feedback <key> <since> [<layer PR>]: a stack needs the layer's
        # PR, so one layer's mark never hides another layer's feedback.
        k, when = args[1], args[2]
        pr = int(args[3]) if len(args) > 3 and args[3].isdigit() else None
        r = mark_feedback(state, k, when, pr)
        if not r["ok"]:
            # An untracked key is a silent no-op.
            if k in state["items"]:
                print(r["error"], file=sys.stderr)
                return 1
            return 0
        layer = f" layer=#{r['pr']}" if r["pr"] else ""
        print(f"{k}{layer} feedback_seen={when} rounds=0")
        return 0
    if cmd == "mark-reviewed":
        k, sha = args[1], args[2]
        r = mark_reviewed(state, k, sha)
        if not r["ok"]:
            # An untracked key is a silent no-op.
            return 0
        print(f"{k} reviewed={sha[:7]} round={r['round']}/{MAX_REVIEW_ROUNDS}")
        return 0
    if cmd == "review-base":
        # The base sha a review merged the PR into, so a later base move
        # is detectable.
        k = resolve_key(state, args[1])
        it = state["items"].get(k)
        if it is None:
            print(f"unknown item {k}", file=sys.stderr)
            return 1
        sha = args[2]
        it["reviewed_base"] = sha
        save(state)
        log_event("review-base", k, sha=sha[:7])
        print(f"{k} reviewed_base={sha[:7]}")
        return 0
    if cmd == "claim-round":
        k = resolve_key(state, args[1])
        it = state["items"].get(k)
        if it is None:
            print(f"unknown item {k}", file=sys.stderr)
            return 1
        n = int(it.get("review_rounds", 0))
        if n >= MAX_REVIEW_ROUNDS:
            # The scan shows CAPPED from here even if the agent dies before
            # its `capped` report; reset-rounds and mark-feedback clear it.
            it["capped_at"] = int(time.time())
            save(state)
            log_event("capped", k, round=n)
            print(f"CAPPED rounds={n}/{MAX_REVIEW_ROUNDS}")
            return 3
        n += 1
        it["review_rounds"] = n
        it["phase"] = "fixing"
        it["last_seen"] = int(time.time())
        save(state)
        log_event("round", k, round=n)
        print(f"PROCEED round={n}/{MAX_REVIEW_ROUNDS}")
        return 0
    if cmd == "heartbeat":
        # heartbeat [--bg] <key> [note]: --bg is a CI wait's beat, which can
        # outlive the agent's report. It must not turn a current report into
        # history, or the card flips to WORKING and then STALLED.
        bg = len(args) > 1 and args[1] == "--bg"
        if bg:
            del args[1]
        k = resolve_key(state, args[1])
        if k in state["items"] and bg and live_report(state["items"][k], {}):
            return 0
        if k in state["items"]:
            state["items"][k]["last_seen"] = int(time.time())
            if len(args) > 2:
                state["items"][k]["last_note"] = " ".join(args[2:])[:200]
            save(state)
            log_event("heartbeat", k, note=state["items"][k].get("last_note"))
            print(f"{k} last_seen=now")
        return 0
    if cmd == "reset-rounds":
        code = 0
        for k in args[1:]:
            r = grant_rounds(state, k)
            if r["ok"]:
                print(r["msg"])
            else:
                print(r["error"], file=sys.stderr)
                code = 1
        return code
    if cmd == "mark-merged":
        for k in args[1:]:
            if k not in state["handled_merges"]:
                state["handled_merges"].append(k)
            state["items"].pop(k, None)
            log_event("merged", k)
        save(state)
        print("merged:", " ".join(args[1:]))
        return 0

    print(f"unknown command: {cmd}", file=sys.stderr)
    print("usage: scan.sh [tick|drain|status|pause|resume|decline|undecline|"
          "track|untrack|detach|hold|unhold|park|unpark|set-phase|mark-reviewed|claim-round|heartbeat [--bg]|"
          "reset-rounds|review-base|"
          "mark-merged|restack|"
          "render|spawn|"
          "investigate|snapshot|report|inbox|request|send|send-code|reboot|restore-sessions|adopt-legacy-state|read|focus|wind-down|"
          "speech|chat|chat-send|chat-clear|chat-keys|launcher-session|epic-plan|epic-show|epic-chat|"
          "core-layout [--pending]|layout-plan|layout-done]",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
