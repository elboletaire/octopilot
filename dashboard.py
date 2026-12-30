#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["rich>=13.7"]
# ///
"""Octopilot live dashboard.

A read-only view over three sources, each refreshed at its own pace:

- agent state from herdr (`herdr agent list`), every few seconds;
- octopilot's own state.json and events.jsonl, the moment they change;
- GitHub, through `scan.py tick` (the scan that saves its transitions) when
  this checkout may run it, else `scan.py snapshot` (a scan that saves
  nothing), every DASHBOARD_REFRESH_SECS and right after any event that
  changes the table.

It never acts on the table: the engine does. The things it sends are the ones
you ask for: requests queued for the engine (go/no, re-review, investigate) and
pause/resume.
Run it through dashboard.sh so config.sh is loaded.
"""
import argparse
import collections
import fcntl
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import termios
import threading
import time
import textwrap
import tty

from rich import box
from rich.align import Align
from rich.cells import cell_len
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

DIR = os.path.dirname(os.path.abspath(__file__))
# scan.py's herdr layer is the one source of truth for where an agent runs and
# how to reach it.
sys.path.insert(0, DIR)
import scan  # noqa: E402
import engine  # noqa: E402
import epic  # noqa: E402
STATE_FILE = os.environ.get("STATE_FILE", os.path.join(
    os.environ.get("OCTOPILOT_STATE_DIR") or scan.LEGACY_STATE_DIR, "state.json"))
STATE_DIR = os.path.dirname(STATE_FILE)
EVENTS_FILE = os.path.join(STATE_DIR, "events.jsonl")
SNAPSHOT_FILE = os.path.join(STATE_DIR, "snapshot.json")
SNAPSHOT_LOCK = SNAPSHOT_FILE + ".lock"
# What each item last sent a desktop notification for, shared by every open
# dashboard so only one of them notifies.
NOTIFIED_FILE = os.path.join(STATE_DIR, "notified.json")
NOTIFIED_LOCK = NOTIFIED_FILE + ".lock"
# The format of notified.json: {"v": 2, "seen": {item: [cause, ...]}}.
NOTIFIED_VERSION = 2
# GitHub notifications watermark, shared so whichever dashboard polls next
# carries on from it; only the lock holder polls.
NOTIFY_WATCH_FILE = os.path.join(STATE_DIR, "notifications.json")
NOTIFY_LOCK = os.path.join(STATE_DIR, "notifications.lock")
NOTIFY_WHY = {"READY": "ready to merge", "overdue": "re-review overdue",
              "CAPPED": "round limit reached",
              "STALLED": "agent not reporting", "stalled": "agent not reporting",
              "asked": "agent asked you something", "CLOSED": "closed without merging",
              "BLOCKED": "agent blocked, failed or stalled",
              "blocked": "agent is blocked", "failed": "agent reported failed",
              "capped": "round limit reached", "asking": "agent is asking something",
              "ready": "report to read", "woke": "back from hold",
              "engine_error": "engine failed", "send_failed": "engine failed",
              "rebase": "needs a rebase", "PUBLISH": "review ready to publish"}
# The verdict in words: a draft's verdict, as the notification and kitchen say it.
VERDICT_WORDS = {"approve": "approve", "changes": "request changes",
                 "mixed": "mixed"}
REFRESH_SECS = int(os.environ.get("DASHBOARD_REFRESH_SECS", "120"))
NOTIFY_POLL_SECS = int(os.environ.get("NOTIFY_POLL_SECS", "60"))
MAX_REVIEW_ROUNDS = int(os.environ.get("MAX_REVIEW_ROUNDS", "3"))
AGENT_STALL_MIN = int(os.environ.get("AGENT_STALL_MIN", "35"))
PLUGIN_ID = "elboletaire.octopilot"
IN_HERDR = os.environ.get("HERDR_ENV") == "1"

LIVE_SECS = 3          # herdr agent list
SESSIONS_SECS = 30     # herdr workspaces (titles, worktree paths)
META_SOURCE = "octopilot"
META_TTL_MS = 10 * 60 * 1000   # sidebar tokens vanish if the dashboard dies
META_EVERY = 180               # re-push unchanged tokens before they expire
KICK_DEBOUNCE = 15     # min seconds between event-triggered GitHub refreshes
CONFIRM_SECS = 4       # window for the second press of g / n / P
KITCHEN_SECS = 15      # the held-start alert cancels itself after this
KITCHEN_GRACE = 0.5    # a g this soon after the alert opened is a typed-ahead
                       # ggg, not a confirmation of something seen
# A y this soon after the last is a held key's repeat, not a second press.
READER_REPEAT_SECS = 1.0

# The headless dashboard writes its view here; a `refresh` action touches
# KICK_FILE to ask it for a forced GitHub refresh.
VIEW_FILE = os.path.join(STATE_DIR, "view.json")
VIEW_EVERY = 5         # rewrite at least this often, even when unchanged
KICK_FILE = os.path.join(STATE_DIR, "kick")
# A refresh is refused when view.json is older than this: no daemon is running.
VIEW_STALE_SECS = scan.VIEW_STALE_SECS
# How long the chef rests after the last event before dozing (register.tsx).
DOZE_SECS = 10 * 60
# Clock-relative fields move every second: left out of the change check.
VIEW_VOLATILE = ("generated_at", "quiet_s", "age_s", "last_tick_s", "heat",
                 "since_s", "stale_s")
INVESTIGATE_ARGS = ["repo", "question", "read_only"]
# Row actions: id, the TUI key that runs it, and its footer label. The order
# is the order the mods list them in.
ROW_ACTIONS = (
    ("focus", "\r", "open"), ("peek", "v", "agent"), ("shell", "t", "shell"),
    ("browser", "o", "browser"), ("draft", "p", "read & publish"),
    ("plan", "p", "epic chat"), ("go", "g", "go"), ("no", "n", "no"),
    ("grant", "R", "reset rounds"), ("rereview", "e", "re-review"),
    ("rebase", "b", "rebase"), ("ack", "x", "ack"), ("detach", "z", "detach"), ("hold", "d", "hold"),
    ("unhold", "d", "resume"), ("remove", "\x1b[3~", "remove"),
)
ROW_KEYS = {aid: key for aid, key, _ in ROW_ACTIONS}
# The older names of hold and unhold, still accepted by --action.
ROW_ALIASES = {"park": "hold", "unpark": "unhold"}
ROW_IDS = set(ROW_KEYS) | set(ROW_ALIASES)
# The TUI keys that map straight to a row action (d picks hold or unhold).
KEY_ROW = {"\r": "focus", "\n": "focus", "v": "peek", "t": "shell",
           "o": "browser", "g": "go", "n": "no", "R": "grant", "e": "rereview",
           "b": "rebase", "x": "ack", "z": "detach", "\x1b[3~": "remove"}
KEY_NAMES = {"\r": "Enter", "\x1b[3~": "Delete"}
# Terminals send Backspace (Shift+Backspace too) as these bytes; Macs have no Delete key.
KEY_ALIASES = {"\x7f": "\x1b[3~", "\x08": "\x1b[3~"}

# Rows by who has the next move: column_of() places them. A live report is
# read by scan.live_report(), the rule the scan itself uses.
NEEDS_ROWS = {"CAPPED", "READY", "STALLED", "BLOCKED", "CLOSED", "PUBLISH"}
RUN_ROWS = {"WORKING"}
# Needs that a queued answer does not clear: the card stays in Needs you.
STILL_NEEDS = {"CLOSED", "engine_error", "send_failed", "asking"}
# The engine's next action on a card: the ⏭ badge (herdr-app/CONTRACT.md).
ENGINE_ACTIONS = {"MERGED": ("cleanup", "cleaning up"),
                  "RESTACK": ("restack", "restacking"),
                  "REVIEW": ("review", "starting review"),
                  "BOOTING": ("boot", "sending review"),
                  "FEEDBACK": ("feedback", "sending feedback"),
                  "REBASE": ("rebase", "rebasing")}
PICK_ROWS = {"PROPOSE"}
NOTE_ROWS = {"UNCLONED", "STALE", "UNKNOWN"}
REPORT_NEEDS = {"blocked", "failed", "stalled", "capped"}
# Events after which the GitHub view is worth refreshing early.
KICK_EVENTS = {"report", "spawn", "sent", "cleanup", "remove", "track", "detach",
               "hold", "unhold", "park", "unpark", "untrack", "decline", "undecline",
               "merged", "reset-rounds", "tick-asked", "draft", "published"}
# Events that name the item whose GitHub data a kicked tick re-reads: a user's action on
# a card, or an agent's report. The engine's own sent and cleanup only recompute rows.
FRESH_EVENTS = KICK_EVENTS - {"sent", "cleanup", "tick-asked"}
# Events that ask for every GitHub read again.
KICK_ALL_EVENTS = {"tick-asked"}
# Events that wake the engine's drain: a request queued, or a grant whose resume prompt waits.
DRAIN_EVENTS = {"request", "reset-rounds"}
# The drain runs at once on those, and at least this often otherwise.
DRAIN_EVERY = 60
# Approximate, not a bound: engine.ACT_BUDGET_SECS (240) plus one go's worst case
# (about 1380 of timeouts). Left out: the wait for the state lock behind a tick's
# GitHub pass, and spawn_item's own gh calls (2 x 60). The margin is for those.
DRAIN_TIMEOUT_SECS = 2400
# A tick or drain running longer than this is reported as hung (the header's
# red flag).
TICK_STALE_SECS = 900

AGENT_GLYPH = {"running": ("◐", "yellow"), "waiting": ("⏸", "bold red"),
               "idle": ("○", "dim"), "stopped": ("■", "dim"),
               "error": ("✗", "red")}
CI_GLYPH = {"pass": ("✓", "green"), "fail": ("✗", "bold red"),
            "pending": ("⏳", "yellow"), "none": ("–", "dim")}
# A verdict is not a fault: its red is the word's, not the card's.
REVIEW_STYLE = {"ready": "bold", "stale": "bold yellow", "publishing": "bold cyan"}
REVIEW_VERDICT = {"approve": ("✓", "approve"), "changes": ("±", "changes"),
                  "mixed": ("±", "mixed")}
VERDICT_MARK = {"APPROVE": ("✓", "approve", "green"),
                "REQUEST_CHANGES": ("±", "changes", "red")}
# The pick tree's room the board never takes: its title, eight rows, "+N more".
PICK_MIN_LINES = 10
# Pick repo headers are selectable under this prefix, which no row key has.
REPO_PREFIX = "repo:"


# ----------------------------------------------------------------- helpers

def sh(args, timeout=30, cwd=None, env=None):
    try:
        p = subprocess.run(args, capture_output=True, text=True,
                           timeout=timeout, cwd=cwd, env=env)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (subprocess.TimeoutExpired, OSError) as e:
        return 1, "", str(e)


def scan_sh(*args, timeout=30):
    """Run a scan.py command through scan.sh, with config.sh's values as they are now
    and not as this process got them at its start."""
    keys = os.environ.get("OCTOPILOT_CONFIG_KEYS", "").split()
    env = {k: v for k, v in os.environ.items()
           if k not in keys and k != "OCTOPILOT_CONFIG_KEYS"}
    return sh([os.path.join(DIR, "scan.sh"), *args], timeout=timeout, env=env)


def read_json(path, default=None):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return default


def ago(secs):
    if secs is None:
        return "–"
    secs = max(0, int(secs))
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m"
    if secs < 86400:
        return f"{secs // 3600}h{(secs % 3600) // 60:02d}"
    return f"{secs // 86400}d"


def short(key):
    """vocdoni/vocdoni-app#452 -> vocdoni-app#452"""
    return key.split("/", 1)[1] if "/" in key else key


def notifier():
    """The desktop notifier this machine has, or None: osascript on macOS,
    where Homebrew's notify-send has no D-Bus to reach, else notify-send."""
    if sys.platform == "darwin" and shutil.which("osascript"):
        return "osascript"
    return "notify-send" if shutil.which("notify-send") else None


def desktop(title, body):
    """Fire-and-forget desktop notification. The title and body go to
    osascript as argv, never into the script; the "--" keeps a leading "-"
    from being read as an option."""
    kind = notifier()
    if kind == "notify-send":
        argv = ["notify-send", "-a", "Octopilot", title, body]
    elif kind == "osascript":
        argv = ["osascript", "-e", "on run argv", "-e",
                "display notification (item 2 of argv) with title (item 1 of argv)",
                "-e", "end run", "--", title, body]
    else:
        return
    try:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError:
        pass


def plan_waits(e):
    """An epic card whose plan waits for the user's approval: sessions proposed,
    and the orchestrator not running."""
    return bool(e.get("epic") and e["epic"]["counts"]["proposed"]
                and e.get("agent") != "running")


def notify_text(e):
    """The headline of a desktop notification for a card in Needs you."""
    if plan_waits(e):
        plan = e["epic"]
        sessions = scan.plural(plan["counts"]["proposed"], "session")
        if plan["approved"]:
            return f"{sessions} proposed, p opens its chat"
        return f"plan ready: {sessions}, p opens its chat"
    why = e["why"] or "needs you"
    note = e["note"] or ""
    if e.get("epic") and why == "ready":
        return "epic finished"
    if e.get("epic") and why == "blocked":
        return note.removeprefix("blocked: ") or NOTIFY_WHY["blocked"]
    if why == "woke" and "back from hold" in note:
        return note[note.index("back from hold"):]
    if why in ("engine_error", "send_failed"):
        eng = e["engine"] or {}
        subject = eng.get("label") if eng.get("action") == "send" \
            else eng.get("action")
        if subject:
            return f"engine: {subject} failed"
    if why in ("CAPPED", "capped") and e.get("cap"):
        return e["cap"]["label"]
    if why == "PUBLISH" and e.get("review"):
        rv = e["review"]
        n = rv["comments"]
        return (f"review ready: {VERDICT_WORDS[rv['verdict']]}"
                + (f", {scan.plural(n, 'comment')}" if n else ""))
    return NOTIFY_WHY.get(why, why)


def poll_notifications(watch):
    """One conditional read of the user's notifications, updating `watch`
    (Last-Modified, newest updated_at). True when something is newer than the
    newest seen; the first read only records it. gh exits 1 on a 304, so the
    status line decides, not the exit code."""
    args = ["gh", "api", "-i"]
    if watch.get("modified"):
        args += ["-H", f"If-Modified-Since: {watch['modified']}"]
    _, out, _ = sh(args + ["notifications"])
    head, _, body = out.replace("\r\n", "\n").partition("\n\n")
    lines = head.splitlines()
    # No status line: gh failed (no auth, no network).
    if not lines or not lines[0].startswith("HTTP/"):
        return False
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if name.lower() == "last-modified":
            watch["modified"] = value.strip()
    if lines[0].split()[1:2] != ["200"]:
        return False
    try:
        items = json.loads(body)
    except ValueError:
        return False
    newest = max([watch.get("newest", "")]
                 + [n.get("updated_at") or "" for n in items])
    fresh = "newest" in watch and newest > watch["newest"]
    watch["newest"] = newest
    return fresh


def check_notifications():
    """poll_notifications under a lock, so one dashboard polls for all of
    them. The watermark is persisted; a busy lock means another one polls."""
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(NOTIFY_LOCK, "w") as lk:
        try:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        watch = read_json(NOTIFY_WATCH_FILE)
        if not isinstance(watch, dict):
            watch = {}
        before = dict(watch)
        fresh = poll_notifications(watch)
        if watch != before or not os.path.exists(NOTIFY_WATCH_FILE):
            tmp = f"{NOTIFY_WATCH_FILE}.tmp.{os.getpid()}"
            with open(tmp, "w") as fh:
                json.dump(watch, fh)
            os.replace(tmp, NOTIFY_WATCH_FILE)
        return fresh


def split_key(key):
    for sep, kind in (("#", "pr"), ("!", "issue"), ("?", "investigate")):
        if sep in key:
            slug, num = key.split(sep, 1)
            return slug, num, kind
    return key, "", "?"


def pick_ref(key):
    """vocdoni/vocdoni-app#452 -> #452 (the repo is the header above it)"""
    return key[len(split_key(key)[0]):] or key


def repo_key(slug):
    """The key of a pick repo's header line, so the header can be selected."""
    return REPO_PREFIX + slug


# ----------------------------------------------------------------- backend

class Hosts:
    """Where the agents live: herdr workspaces and herdr-app spaces, through
    scan.py so the dashboard and the engine agree on them."""

    def live(self):
        return scan.all_live()

    def sessions(self):
        return {r["id"]: r for r in scan.all_sessions()[0]}

    def send(self, address, text):
        return scan.send_to(address, text)

    def focus(self, session, live):
        """Bring the session forward in its own backend: its tab, space or
        workspace, and the item's agent in it."""
        backend = scan.backend_for(session)
        if backend is None:
            return False
        target = (live.get(session) or {}).get("pane")
        return backend.focus(session, target, timeout=10)[0]

    def publish(self, entries):
        """Octopilot's view of each herdr agent, as pane metadata tokens the
        herdr sidebar renders ($ap_kind, $ap_pr, ...; see herdr/README.md)."""
        for pane, tokens in entries:
            args = ["pane", "report-metadata", pane, "--source", META_SOURCE,
                    "--ttl-ms", str(META_TTL_MS)]
            for k, v in tokens.items():
                args += ["--token", f"{k}={v}"] if v else ["--clear-token", k]
            scan.herdr(args, timeout=10)


# ------------------------------------------------------------------- model

class Model:
    """Everything the screen shows, refreshed by background threads."""

    def __init__(self, backend):
        self.backend = backend
        self.lock = threading.Lock()
        self.snap = read_json(SNAPSHOT_FILE)
        self.snap_mtime = 0
        self.snap_err = None
        self.snap_running = False
        self.snap_started = 0
        self.state = read_json(STATE_FILE, {}) or {}
        self.state_mtime = 0
        # The cards in Needs you at the last notify(), for its tick-to-tick check.
        self.needs_before = set()
        self.events = []
        self.events_size = 0
        self.live = {}
        self.sessions = {}
        self.kick = threading.Event()
        # What the kicks since the last GitHub pass name (see take_kicks).
        self.kick_keys = set()
        self.kick_all = False
        self.drain_kick = threading.Event()
        # Set and read under self.lock together: a drain is acting from its start.
        self.drain_running = False
        self.drain_started = None
        # The last lines a tick or drain printed, for the header and the kitchen.
        self.engine_last = None
        # Where the headless dashboard logs those lines; the TUI keeps stderr clean.
        self.log_engine = None
        self.changed = threading.Event()
        # Set by a headless refresh: the GitHub loop then skips its debounce.
        self.urgent = threading.Event()

    # -- sources

    def poll_files(self):
        """state.json, events.jsonl and snapshot.json: cheap stat()s, run
        every loop. The snapshot is re-read here rather than only after our
        own refresh, so every open dashboard shows whichever refresh ran."""
        try:
            m = os.stat(SNAPSHOT_FILE).st_mtime
        except OSError:
            m = 0
        if m != self.snap_mtime:
            snap = read_json(SNAPSHOT_FILE)
            if snap is not None:
                with self.lock:
                    self.snap, self.snap_mtime = snap, m
                self.changed.set()
        try:
            m = os.stat(STATE_FILE).st_mtime
        except OSError:
            m = 0
        if m != self.state_mtime:
            st = read_json(STATE_FILE)
            if st is not None:
                with self.lock:
                    self.state, self.state_mtime = st, m
                self.changed.set()
        try:
            size = os.stat(EVENTS_FILE).st_size
        except OSError:
            size = 0
        if size != self.events_size:
            fresh = []
            try:
                with open(EVENTS_FILE) as fh:
                    if 0 < self.events_size < size:
                        fh.seek(self.events_size)
                    lines = fh.readlines()
            except OSError:
                lines = []
            for line in lines:
                try:
                    fresh.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
            first = self.events_size == 0
            with self.lock:
                # A shrink means the log was trimmed: start over from it.
                self.events = (fresh if first or size < self.events_size
                               else self.events + fresh)[-200:]
                self.events_size = size
            if not first and any(e.get("kind") in KICK_EVENTS for e in fresh):
                with self.lock:
                    for e in fresh:
                        if e.get("kind") in KICK_ALL_EVENTS:
                            self.kick_all = True
                        elif e.get("kind") in FRESH_EVENTS and e.get("key"):
                            self.kick_keys.add(e["key"])
                self.kick.set()
            if not first and any(e.get("kind") in DRAIN_EVENTS for e in fresh):
                self.drain_kick.set()
            self.changed.set()

    def kick_everything(self):
        """A refresh that re-reads every GitHub answer (the r key, a notification)."""
        with self.lock:
            self.kick_all = True
        self.kick.set()

    def take_kicks(self):
        """The item keys and the full-read flag the kicks since the last pass name."""
        with self.lock:
            keys, every = set(self.kick_keys), self.kick_all
            self.kick_keys.clear()
            self.kick_all = False
        return keys, every

    def refresh_snapshot(self, force=False, verb="snapshot", fresh=(), read_all=False):
        """Refresh snapshot.json by running scan.py `verb`, unless another
        dashboard (the pane and a peek overlay, say) is already running one or
        ran one recently: they all read the same snapshot.json."""
        if not force:
            gen = (read_json(SNAPSHOT_FILE) or {}).get("generated_at") or 0
            if time.time() - gen < REFRESH_SECS - 5:
                return
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(SNAPSHOT_LOCK, "w") as lk:
            try:
                fcntl.flock(lk.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return
            self.snap_running, self.snap_started = True, time.time()
            self.changed.set()
            flags = []
            if verb == "tick":
                flags = ["--all"] if read_all else \
                    [a for k in sorted(fresh) for a in ("--fresh", k)]
            code, out, err = scan_sh(verb, "--quiet", *flags, timeout=1200)
            if verb == "tick":
                self.engine_output("tick", out)
            with self.lock:
                self.snap_err = None if code == 0 else \
                    (err or "snapshot failed").splitlines()[-1][:120]
                self.snap_running = False
        self.changed.set()

    def github_loop(self):
        force, keys, every = False, set(), False
        deadline = time.time()
        while True:
            self.github_pass(force, keys, every)
            deadline = next_deadline(deadline, time.time(), kicked=force, full=every)
            force, keys, every = False, set(), False
            while time.time() < deadline:
                if self.kick.wait(timeout=max(0.1, deadline - time.time())):
                    self.kick.clear()
                    wait = KICK_DEBOUNCE - (time.time() - self.snap_started)
                    if wait > 0 and not self.urgent.is_set():
                        time.sleep(wait)
                    self.urgent.clear()
                    keys, every = self.take_kicks()
                    force = True
                    break

    def github_pass(self, force, keys=(), every=False):
        """One snapshot refresh; an error must not end the loop. The scheduled pass
        names nothing: it reads what is past its age."""
        try:
            self.refresh_snapshot(force, "tick" if scan.engine_allowed(DIR)
                                  else "snapshot", keys, every)
        except Exception:
            # Silent like notify_loop: the next pass retries.
            pass

    def engine_output(self, verb, out):
        """Keep the lines a tick or drain printed for the header, and log each one
        when headless. Both callers run --quiet, so a busy note is only a guard."""
        lines = [l for l in out.splitlines()
                 if l.strip() and not l.startswith("engine busy")]
        if not lines:
            return
        self.engine_last = {"at": time.time(), "verb": verb, "lines": lines[-12:]}
        if self.log_engine:
            for line in lines:
                self.log_engine(line)

    def engine_loop(self):
        """Drain the engine's inbox (scan.py drain): once at start, then on each
        request in the events log, and at least every DRAIN_EVERY seconds. Only
        where the engine is on."""
        while True:
            # Cleared before the drain, so a request that lands during it wakes the next.
            self.drain_kick.clear()
            try:
                if scan.engine_mode(checkout=DIR) == "on":
                    with self.lock:
                        self.drain_started, self.drain_running = time.time(), True
                    try:
                        _, out, _ = scan_sh("drain", "--quiet", timeout=DRAIN_TIMEOUT_SECS)
                        self.engine_output("drain", out)
                    finally:
                        with self.lock:
                            self.drain_running = False
            except Exception:
                # Silent like the other loops: the next wake retries.
                pass
            self.drain_kick.wait(timeout=DRAIN_EVERY)

    def notify_loop(self):
        """Kick the GitHub loop when the user's notifications bring something
        new, so a review request or a comment reaches the engine within
        about a minute, not at the next scheduled refresh."""
        while True:
            try:
                if check_notifications():
                    self.kick_everything()
            except Exception:
                # Silent by design: the snapshot still catches up on its own.
                pass
            time.sleep(NOTIFY_POLL_SECS)

    def agents_loop(self):
        last_sessions = 0
        while True:
            live = self.backend.live()
            sessions = None
            if time.time() - last_sessions > SESSIONS_SECS:
                sessions = self.backend.sessions()
                last_sessions = time.time()
            with self.lock:
                self.live = live
                if sessions is not None:
                    self.sessions = sessions
            self.changed.set()
            time.sleep(LIVE_SECS)

    def publish_loop(self):
        """Mirror each herdr agent's row into the herdr sidebar: on change,
        and again before the tokens' TTL runs out."""
        last, last_at = {}, 0
        while True:
            time.sleep(5)
            data, _ = self.build()
            self.notify(data)
            cur = {}
            rows = [(section, e) for section in ("needs", "running", "hold", "done")
                    for e in data[section]]
            rows += [(e["section"], e) for e in data.get("members", [])]
            for section, e in rows:
                # The sidebar is herdr's TUI: herdr-app agents have none.
                if e["pane"] and scan.backend_for(e["session"]) is not scan.HC:
                    cur[e["pane"]] = sidebar_tokens(e, section)
            stale = time.time() - last_at > META_EVERY
            push = [(p, t) for p, t in cur.items() if stale or last.get(p) != t]
            if push:
                self.backend.publish(push)
            if stale:
                last_at = time.time()
            last = cur

    def notify(self, data):
        """A desktop notification when a card enters Needs you for a cause it
        has not notified for. Once per (item, cause): a card that bounces out
        of Needs and back with the same cause stays quiet, and a new cause
        (a new head, a new report) notifies again. The first run, with no
        notified.json or one of an older format, only records the causes
        already there, so a fresh dashboard does not replay old news. The
        file's "needs" list (missing: empty) is the Needs set at the last
        write, which the wait guard reads across a restart."""
        members = data.get("members", [])
        needs_now = {e["key"] for e in data["needs"]} | \
            {e["key"] for e in members if e["section"] == "needs"}
        before, self.needs_before = self.needs_before, needs_now
        if self.snap is None or not notifier():
            return
        with self.lock:
            items = dict((self.state or {}).get("items") or {})
        # An empty read is no reason to forget every item: skip it.
        if not items:
            return
        tracked = set(items)
        for it in items.values():
            tracked.update(it.get("prev_keys") or [])
        with open(NOTIFIED_LOCK, "w") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            sent = read_json(NOTIFIED_FILE)
            first = not (isinstance(sent, dict)
                         and sent.get("v") == NOTIFIED_VERSION)
            seen = {} if first else {k: set(c) for k, c in
                                     (sent.get("seen") or {}).items()}
            # Still in Needs you since the last tick, before or across a
            # restart: the same wait, however its last_seen moved.
            kept = set() if first else set(sent.get("needs") or [])
            stayed = needs_now & (before | kept)
            for e in data["needs"] + [m for m in members if m["section"] == "needs"]:
                # An epic's session is ready to merge only after the epic's end, so it is silent.
                if e.get("rolled") or (e.get("parent") and e["why"] == "READY"):
                    continue
                causes = seen.setdefault(e["key"], set())
                cause = e["cause"] or e["why"] or "needs you"
                if cause in causes:
                    continue
                if cause.startswith("asking:") and e["key"] in stayed and \
                        any(c.startswith("asking:") for c in causes):
                    # A heartbeat moved last_seen mid-wait: keep one notice.
                    causes -= {c for c in causes if c.startswith("asking:")}
                    causes.add(cause)
                    continue
                causes.add(cause)
                if not first:
                    name = short(e["key"]) + (f" +{e['stack'] - 1}"
                                              if e["why"] == "PUBLISH" and e["stack"] > 1
                                              else "")
                    if e.get("parent"):
                        name = f"{short(e['parent'])} > {name}"
                    desktop(f"🔴 {name}: {notify_text(e)}",
                            f"{e['title']}\n{(e['note'] or '')[:200]}")
            out = {"v": NOTIFIED_VERSION, "needs": sorted(needs_now),
                   "seen": {k: sorted(c) for k, c in seen.items()
                            if k in tracked}}
            if first or out != sent:
                tmp = f"{NOTIFIED_FILE}.tmp.{os.getpid()}"
                with open(tmp, "w") as fh:
                    json.dump(out, fh)
                os.replace(tmp, NOTIFIED_FILE)

    def start(self):
        for fn in (self.github_loop, self.agents_loop, self.publish_loop,
                   self.notify_loop, self.engine_loop):
            threading.Thread(target=fn, daemon=True).start()

    # -- view

    def item_for(self, items, key):
        if key in items:
            return key, items[key]
        for k, it in items.items():
            if key in (it.get("prev_keys") or []):
                return k, it
        return key, None

    def build(self):
        """Snapshot rows + live state -> {running, needs, hold, done, pick,
        notes} lists of entry dicts, plus the header numbers."""
        with self.lock:
            snap = self.snap or {}
            state = self.state or {}
            live = dict(self.live)
            sessions = dict(self.sessions)
        now = time.time()
        items = state.get("items", {}) or {}
        declined = set(state.get("declined", []) or [])
        me = state.get("me")
        out = {s: [] for s in ("running", "needs", "hold", "done", "pick",
                               "notes")}
        seen = set()
        # A queued send sits on the item it resolves to, if the item is there.
        sends = collections.defaultdict(list)
        for p in state.get("pending_sends") or []:
            _, owner = self.item_for(items, p.get("key"))
            if owner is not None:
                sends[id(owner)].append(p)

        def place(row, key, it):
            """A tracked row's entry, and the column it sits in."""
            queued = sends.get(id(it), [])
            e = self.entry(row, key, it, live, sessions, now, me, queued)
            ctx = {"live": live, "stalled": e["stalled"], "sends": queued,
                   "answered": key in answered, "owned": key in owned}
            section, extras = column_of(row, it,
                                        live.get(e["session"], {}), ctx)
            e.update(extras, section=section, needs=section == "needs")
            if e["kind"] == "CAPPED":
                e["cap"] = cap_view(row, it)
                # A report or an engine refusal says more than the cap does.
                if e["note"] == row.get("note"):
                    e["note"] = e["cap"]["reason"]
            if e["kind"] == "CAPPED" and ctx["owned"]:
                e["note"] = OWNED_CAP_NOTE
            if e["kind"] == "CLOSED":
                e["closed"] = closed_view(row, e,
                                          row_refusal(self, "remove", e) is None)
            # herdr's live state is seconds old; the snapshot can be minutes
            # old. An agent at work is running whatever its last row or
            # report says, and the note says what it was.
            kind = row.get("kind")
            if section == "running" and e["agent"] == "running" and \
                    kind not in RUN_ROWS | {"NEW", "GONE"} | set(ENGINE_ACTIONS):
                e["note"] = f"working again · was {kind.lower()}"
            return section, e

        paused = bool(state.get("paused"))
        queue = engine.work_queue(state, snap.get("rows") or [], live,
                                  scan.engine_mode(checkout=DIR))
        answered = {q["key"] for q in queue if q["user"]}
        owned = owned_cap_keys(state, time.time())

        for row in snap.get("rows", []):
            kind, key = row.get("kind"), row.get("key")
            cur_key, it = self.item_for(items, key)
            tracked_kind = kind not in PICK_ROWS | NOTE_ROWS
            # Cleaned up, detached or untracked since the snapshot.
            if tracked_kind and it is None and kind != "GONE":
                continue
            # Picked or declined since the snapshot. `it`, not `key in items`:
            # an issue re-keyed to its PR is only in its item's prev_keys.
            if kind in PICK_ROWS and (it is not None or key in declined):
                continue
            seen.add(cur_key)
            if kind in NOTE_ROWS or kind in PICK_ROWS:
                e = self.entry(row, cur_key, it, live, sessions, now, me)
                out["notes" if kind in NOTE_ROWS else "pick"].append(e)
            else:
                section, e = place(row, cur_key, it)
                out[section].append(e)

        # Spawned or tracked since the last snapshot: show them right away.
        for k, it in items.items():
            if k in seen:
                continue
            section, e = place({"kind": "NEW", "key": k,
                                "title": it.get("question")}, k, it)
            out[section].append(e)

        # The queue's places: a card shows the first place its key takes.
        places = {}
        for i, q in enumerate(queue):
            if q["key"] is not None:
                places.setdefault(q["key"], i)
        for entries in out.values():
            for e in entries:
                e["queue"] = queue_view(places.get(e["key"]), paused)
                if e["queue"] and e["kind"] == "REBASE":
                    e["rebase"] = {"state": "running", "why": None,
                                   "label": "rebase queued"}
        # Folded once the places are known, so a session's view carries its place.
        fold_epics(out, state, places, paused, answered | owned)
        # Oldest wait first: the longer something has waited on you, the
        # more it is costing.
        out["needs"].sort(key=lambda e: -(e["quiet"] or 0))
        hdr = {"paused": paused,
               "active": snap.get("active"), "max_active": snap.get("max_active"),
               "slots": engine.slots_in_use(state, snap, live),
               "slots_epics": engine.slots_in_epics(state, snap, live),
               "queued": len(queue),
               "untracked": snap.get("untracked") or 0,
               "generated_at": snap.get("generated_at"),
               "github": snap.get("github"),
               "last_tick": state.get("last_tick")}
        return out, hdr

    def engine_status(self, now):
        """The engine for the header and the pan: its mode, what it is doing
        (off, idle, scanning a GitHub pass, acting on the table, or a tick
        hung past TICK_STALE_SECS) and the last lines it printed."""
        mode = scan.engine_mode(checkout=DIR)
        with self.lock:
            running, started = self.snap_running, self.snap_started
            generated = (self.snap or {}).get("generated_at") or 0
            drain_running, drain_started = self.drain_running, self.drain_started
            last = self.engine_last
        # generated_at is whole seconds: compare it with the start's second.
        if mode == "off":
            state, since = "off", None
        elif running and now - started > TICK_STALE_SECS:
            state, since = "stale", started
        elif drain_running and now - drain_started > TICK_STALE_SECS:
            state, since = "stale", drain_started
        elif drain_running:
            state, since = "acting", drain_started
        elif running and generated >= int(started):
            state, since = "acting", started
        elif running:
            state, since = "scanning", started
        else:
            state, since = "idle", None
        return {"mode": mode, "state": state,
                "since_s": int(now - since) if since else None, "last": last}

    def entry(self, row, key, it, live, sessions, now, me, sends=()):
        it = it or {}
        kind = row.get("kind")
        sess = it.get("session")
        ag = live.get(sess, {}) if sess else {}
        agent_state = ag.get("state")
        last = it.get("last_seen") or it.get("added")
        quiet = (now - last) if last else None
        rep = scan.live_report(it, live)
        # An engine refusal newer than the report is the news on the card: the
        # report is history for it, even when no sign of life has moved since.
        report_at = int((it.get("last_report") or {}).get("at") or 0)
        err_newer = bool(it.get("engine_error")) and \
            int(it.get("engine_error_at") or 0) > report_at
        # scan.py's STALLED rule, applied live: the snapshot can be two
        # minutes behind, and the red Quiet column used to say "stalled"
        # while the row still sat under Running.
        # An agent that reported and stopped is not stalled, it is done. A PR never
        # read (stale 0) says WORKING only for want of its real row.
        stalled = (it.get("driver") == "agent" and kind in RUN_ROWS | {"NEW"}
                   and row.get("stale") != 0
                   and quiet is not None and quiet >= AGENT_STALL_MIN * 60
                   and agent_state != "running" and not rep)
        hold = scan.hold_of(it) or {}
        if rep and not err_newer:
            note = f"{rep.get('state')}: {scan.report_line(rep.get('msg'))}"
        elif stalled:
            note = scan.quiet_note(it)
        elif hold.get("by") == "you":
            note = (f"held: {hold['reason']}" if hold.get("reason")
                    else "held by you")
        elif it.get("engine_error"):
            note = it["engine_error"]
        elif it.get("handed_from") and not it.get("last_report"):
            note = f"handed off from {short(it['handed_from'])}"
        elif kind == "NEW":
            note = "spawned, waiting for the next GitHub refresh"
        else:
            note = row.get("note") or it.get("last_note") or ""
        # Cut off by a restart: its prompt to continue waits in the queue.
        if any(p.get("reason") == "resume" for p in sends) and not it.get("engine_error"):
            note = "cut off by the restart: waits to continue"
        if agent_state == "waiting" and not rep:
            note = "agent is asking something" + (f" · {note}" if note else "")
        review = review_view(row, it, sends, agent_state)
        if review and review["note"] and kind == "PUBLISH":
            note = review["note"]
        mode = it.get("mode") or row.get("mode") or \
            (row.get("fields") or {}).get("mode")
        requested = (row.get("fields") or {}).get("requested") == "1"
        if row.get("item_kind") == "issue" or split_key(key)[2] == "issue":
            pick_kind = "issue"
        elif mode == "comment":
            pick_kind = "review requested" if requested else "review only"
        elif row.get("author") and me and row.get("author") != me:
            pick_kind = "adopt PR"
        else:
            pick_kind = "your PR"
        sinfo = sessions.get(sess, {}) if sess else {}
        # herdr-app's space holds the session; a tab is not one. The TUI has none.
        space = None
        if scan.backend_for(sess) is scan.HC:
            space = (sinfo.get("space") or it.get("space")
                     or (None if scan.is_tab(sess) else sess))
        pr = it.get("pr") or (split_key(key)[1] if split_key(key)[2] == "pr"
                              else None)
        # A row the scan carried over from its last read: the epoch it was read
        # at, 0 when it never was.
        stale = row.get("stale")
        # build() places the card: its section, needs, engine, cause, report.
        title = row.get("title") or it.get("branch") or ""
        if epic.is_epic(it):
            title = it["epic"]["title"]
        return {"kind": kind, "key": key, "title": title,
                "url": scan.browse_url(key, it, row.get("url")),
                "checks": row.get("checks"), "draft": row.get("draft"),
                "head": row.get("head"),
                "session": sess, "space": space, "agent": agent_state,
                "stalled": stalled,
                "rounds": it.get("review_rounds"), "driver": it.get("driver"),
                "quiet": quiet, "note": note, "needs": False,
                "rolled": False, "parent": None,
                "pick_kind": pick_kind, "path": sinfo.get("path"),
                "branch": it.get("branch"), "pr": pr,
                "stack": len(it.get("stack") or []),
                "pane": ag.get("pane"), "open": bool(sess and sess in sessions),
                "why": None, "hold": hold_view(row, it),
                "rebase": rebase_view(row, it, agent_state, now, sends),
                "engine": None, "cause": None, "report": None, "cap": None,
                "closed": None, "requested": requested, "review": review,
                "auto": auto_view(key, it, requested,
                                  self.state if requested else None),
                "stale": stale is not None,
                "stale_age": now - stale if stale else None}


# Keeps an epic card to a screenful; the sessions past it are counted, not listed.
EPIC_LINES = 6
EPIC_ORDER = ("needs", "failed", "running", "starting", "hold", "proposed",
              "queued", "approved", "done", "merged", "gone")
EPIC_TALLY = {"needs": ("needs you", "need you"), "failed": "failed",
              "running": "running", "starting": "starting", "hold": "on hold",
              "proposed": "proposed", "queued": "queued", "approved": "approved",
              "done": "done", "merged": "merged", "gone": "gone"}
EPIC_WORD = {"needs": "needs you", "failed": "start failed", "hold": "on hold",
             "starting": "starting", "queued": "queued", "approved": "approved",
             "done": "done", "merged": "merged", "gone": "gone", "proposed": ""}
EPIC_MARK = {"proposed": ("◇", "yellow"), "approved": ("◆", ""),
             "queued": ("⏳", ""), "starting": ("⏭", "cyan"),
             "failed": ("✗", "bold red"), "running": ("◐", "yellow"),
             "needs": ("●", "bold red"), "hold": ("‖", "blue"),
             "done": ("✓", "green"), "merged": ("✓", "green"),
             "gone": ("–", "dim")}


def item_keys(state, key):
    """An item's key and the keys it had: a session re-keyed since the engine's last
    sync is still its record's session."""
    items = state.get("items") or {}
    return [key, *((items.get(key) or {}).get("prev_keys") or [])]


def fold_epics(out, state, places, paused, answered=()):
    """Fold each epic's tracked sessions into its card (plan section 4): a session
    leaves its column for out["members"], and the epic moves to the most urgent
    column among its own and its sessions' (epic.rollup). Each epic gets `epic`."""
    items = state.get("items") or {}
    columns = ("running", "needs", "hold", "done")
    members = collections.defaultdict(list)
    taken = set()
    out["members"] = []
    for section in columns:
        kept = []
        for e in out[section]:
            parent, parent_item = epic.parent_of(state, items.get(e["key"]))
            child = None if parent is None else \
                epic.child_for(parent_item["epic"], item_keys(state, e["key"]))
            # A session with no record in its epic, or a second one on the same record,
            # stays a card of its own, and so does an epic.
            if child is None or (parent, child["id"]) in taken \
                    or epic.is_epic(items.get(e["key"])):
                kept.append(e)
            else:
                taken.add((parent, child["id"]))
                e.update(parent=parent, child_id=child["id"])
                members[parent].append(e)
                out["members"].append(e)
        out[section] = kept
    # Decided before any move, so an epic moved into Needs you is not moved again.
    rolls = [(section, e, epic.rollup(section, [m["section"] for m in members[e["key"]]]))
             for section in columns for e in out[section]
             if epic.is_epic(items.get(e["key"]))]
    for section, e, col in rolls:
        if col != section:
            out[section] = [x for x in out[section] if x is not e]
            out[col].append(e)
        # Needs you from a session alone: the epic's own notice stays quiet.
        e.update(own=section, section=col, needs=col == "needs",
                 rolled=col == "needs" and section != "needs")
    for section in columns:
        for e in out[section]:
            if epic.is_epic(items.get(e["key"])):
                it = items[e["key"]]
                e["epic"] = epic_view(e, it, members[e["key"]], places, paused, answered)
                # A repeated "ready to publish" notifies once per plan revision, and a
                # repeated "your next step:" once per step, however often it is reported.
                line = scan.report_line((it.get("last_report") or {}).get("msg"))
                if (e["cause"] or "").startswith("report:blocked:"):
                    if line.lower().startswith("ready to publish"):
                        e["cause"] = f"publish:{epic.rev_of(it['epic'])}"
                    elif line.lower().startswith("your next step:"):
                        e["cause"] = f"step:{line}"


def epic_view(e, item, kids, places, paused, answered=()):
    """An epic card's `epic` (plan section 4): the record's counts and sessions, in
    record order. A tracked session takes its fields from its member entry. Its stage
    is computed here, from the record, so it holds while the orchestrator is silent."""
    rec = item["epic"]
    member = {m["child_id"]: m for m in kids}
    sections = {cid: m["section"] for cid, m in member.items()}
    # A started session whose item is gone is gone, whatever its record still says.
    for c in rec["children"]:
        if c["state"] == "started" and c["id"] not in sections:
            sections[c["id"]] = "gone"
    children = [epic_child(c, member.get(c["id"]), places, paused)
                for c in rec["children"]]
    needs = next((c for c in children if c["state"] == "needs"), None)
    headline = None
    if needs:
        headline = f"{needs['label']} {needs['why'] or 'needs you'}"
        if needs["note"]:
            headline += f": {needs['note']}"
    answered_ids = {m["child_id"] for m in kids if m["key"] in answered}
    stage = epic.stage(rec, e["agent"] == "running", item.get("last_report") or {},
                       answered_ids)
    return {"approved": rec["approved_at"] is not None,
            "limit": scan.EPIC_MAX_CHILDREN,
            "counts": epic.counts(rec, sections),
            "headline": headline, "stage": stage,
            "chat": {"agent": scan.epic_chat_name(e["key"])}, "children": children}


def epic_child(c, m, places, paused):
    """One session of an epic card. A tracked one (m, its member entry) takes its
    fields from the entry, an untracked one from its record."""
    key = m["key"] if m else c["key"]
    if m:
        layers = m["stack"]
        label = short(key) + (f" +{layers - 1}" if layers > 1 else "")
    else:
        label = short(key) if key else None
    pr = m["pr"] if m else c["pr"]
    # The entry's note leads with its report's state, which the why already says.
    note = m["note"] if m else None
    why = m["why"] if m else None
    if why and note and note.startswith(why + ": "):
        note = note[len(why) + 2:]
    return {"id": c["id"], "title": c["title"], "repo": c["repo"],
            "summary": c["summary"],
            "state": m["section"] if m else ("gone" if c["state"] == "started"
                                             else c["state"]),
            "tracked": m is not None, "key": key, "label": label,
            "kind": m["kind"] if m else None, "agent": m["agent"] if m else None,
            "checks": m["checks"] if m else None,
            "pr": int(pr) if str(pr or "").isdigit() else None,
            "stack": m["stack"] if m else 0,
            "note": note, "why": why,
            "url": m["url"] if m else None, "error": c["error"],
            "queue": queue_view(places.get(key), paused) if key else None,
            "session": m["session"] if m else None,
            "pane": m["pane"] if m else None, "open": bool(m and m["open"])}


def epic_tally(children):
    """'3 merged, 1 gone': the children's states in the card's order, counted."""
    out = []
    for state in EPIC_ORDER:
        n = sum(1 for c in children if c["state"] == state)
        if n:
            word = EPIC_TALLY[state]
            if isinstance(word, tuple):
                word = word[0] if n == 1 else word[1]
            out.append(f"{n} {word}")
    return ", ".join(out)


def rebase_view(row, it, agent_state, now, sends=()):
    """The card's rebase line: queued while a rebase or restack send waits, running
    for a REBASE row or for a rebase with no report after it that is not silent
    (scan.rebase_aged_out), else needed when the scan says the PR needs one; None
    otherwise."""
    kind = row.get("kind")
    marker = (it or {}).get("rebase")
    report_at = int(((it or {}).get("last_report") or {}).get("at") or 0)
    if any(p["reason"] in engine.REBASE_REASONS for p in sends):
        return {"state": "running", "why": None, "label": "rebase queued"}
    if kind == "REBASE" or (marker and kind != "STALLED" and
                            report_at <= int(marker.get("at") or 0) and
                            not scan.rebase_aged_out(it, agent_state, now)):
        return {"state": "running", "why": None, "label": "rebasing"}
    why = (row.get("fields") or {}).get("rebase")
    if why:
        return {"state": "needed", "why": why, "label": "needs rebase"}
    return None


def review_view(row, it, sends, agent_state):
    """The entry's `review`: the draft's verdict, comments and layers, and its state
    (ready, stale, publishing). None without a draft, or on a WORKING card that only
    re-reviews it. `action` is set by entry_view."""
    draft = (it or {}).get("review_draft")
    kind = row.get("kind")
    if not draft or kind not in ("PUBLISH", "WORKING"):
        return None
    fields = row.get("fields") or {}
    moved = {int(pr.lstrip("#")) for pr in fields.get("stale", "").split(",")
             if pr.lstrip("#").isdigit()}
    pub = draft.get("publishing")
    # A publish stamped within the scan's timeout is under way, whatever the row says.
    recent = bool(pub) and time.time() - pub < scan.PUBLISH_TIMEOUT_SECS
    queued = any(p["reason"] == "publish" for p in sends)
    if queued or (recent and agent_state == "running"):
        state = "publishing"
        label = "updating the draft" if moved else "publishing"
    elif moved and kind == "WORKING":
        state, label = "publishing", "updating the draft"
    elif moved:
        state, label = "stale", "PR moved since the draft"
    elif recent:
        state, label = "publishing", "posted, waiting for GitHub"
    elif kind == "PUBLISH":
        state, label = "ready", "review ready"
    else:
        return None
    layers = [{"pr": layer["pr"], "event": layer["event"],
               "comments": layer["comments"], "head": layer["head"][:7],
               "stale": layer["pr"] in moved} for layer in draft["layers"]]
    return {"state": state, "verdict": draft["verdict"], "label": label,
            "comments": draft["comments"], "layers": layers, "at": draft["at"],
            "note": draft.get("note") or "", "action": None}


def auto_view(key, it, requested, state):
    """The entry's auto: a tracked item that auto-started is `started`; a requested
    Pick row says whether it will start by itself (`on`), or waits for the user (`held`:
    paused, past wind-down, a rate limit, or the refusal its next try waits for). None
    otherwise, and once a key has auto-started."""
    if it:
        return {"state": "started", "label": "auto"} if it.get("auto") else None
    state = state or {}
    if not (requested and scan.AUTO_REVIEW) or scan.engine_mode(checkout=DIR) != "on" \
            or key in (state.get("auto_reviews") or {}):
        return None
    if state.get("paused"):
        return {"state": "held", "label": "auto: paused"}
    if scan.wind_down() == "yes":
        return {"state": "held", "label": f"auto: past {scan.WIND_DOWN_AT}"}
    if (state.get("github") or {}).get("why") == "rate-limit":
        return {"state": "held", "label": "auto: GitHub refuses"}
    rec = (state.get("auto_retry") or {}).get(key) or {}
    if rec and time.time() < rec.get("next", 0):
        why = rec.get("why") or ""
        why = why if len(why) <= 40 else why[:39] + "…"
        return {"state": "held", "label": f"auto: {why}"}
    return {"state": "on", "label": "auto"}


def sidebar_tokens(e, section):
    """Row -> the $ap_* tokens herdr/README.md's sidebar layout shows."""
    kind = "review ready" if e["kind"] == "PUBLISH" else e["kind"].lower()
    rnd = f"{e['rounds'] or 0}/{MAX_REVIEW_ROUNDS}" \
        if (e["rounds"] is not None or e["driver"] == "agent") \
        and e["kind"] != "PUBLISH" else ""
    return {"ap_kind": ("🔴 " if section == "needs" else "") + kind,
            "ap_pr": f"#{e['pr']}" if e["pr"] else "",
            "ap_rounds": rnd,
            "ap_ci": CI_GLYPH.get(e["checks"] or "", ("", ""))[0],
            "ap_note": (e["note"] or "")[:48]}


def held_by_you(it):
    """Whether the user holds the item (`d`): its hold is by you."""
    return (scan.hold_of(it) or {}).get("by") == "you"


def hold_view(row, it):
    """The entry's hold, whatever its section: the item's, else the row's (a
    reviewer or author hold, its note as the reason). None when there is none."""
    hold = scan.hold_of(it) or row.get("hold")
    if not hold:
        return None
    return {"by": hold.get("by"), "reason": hold.get("reason") or ""}


def send_failed(p):
    """A queued send that went out and failed. A blocked one is waiting on
    the agent, not failed."""
    return bool(p.get("error")) and p["error"] != engine.BLOCKED


def engine_badge(kind, sends, failed=None):
    """The ⏭ badge: the row's own engine action, then the action that failed
    (a send's reason fails as a send), then a queued send (the failing one
    first). None when nothing is pending; no pause holds these (engine.PLANNED)."""
    if kind in ENGINE_ACTIONS:
        action, label = ENGINE_ACTIONS[kind]
    elif failed:
        labels = dict(ENGINE_ACTIONS.values())
        action, label = (failed, labels[failed]) if failed in labels \
            else ("send", failed)
    elif sends:
        first = next((p for p in sends if send_failed(p)), sends[0])
        action, label = "send", first["reason"]
    else:
        return None
    return {"action": action, "label": label}


def asked_when(epoch):
    """When the author asked for a re-review, short enough for a card's
    reason: "at 14:00" today, else the day and the time."""
    when = time.localtime(int(epoch))
    if time.localtime()[:3] == when[:3]:
        return time.strftime("at %H:%M", when)
    return time.strftime("%a %-d %b %H:%M", when)


def cap_view(row, it):
    """A CAPPED row's round limit: its label, and the reason it stopped. The
    reason is scan.py's cap= field; a row without one says only that the
    rounds are used up."""
    it = it or {}
    fields = row.get("fields") or {}
    rounds = fields.get("rounds") or \
        f"{it.get('review_rounds') or 0}/{MAX_REVIEW_ROUNDS}"
    cap = fields.get("cap")
    if cap == "rerequest":
        asked = fields.get("asked", "")
        reason = f"re-requested {asked_when(asked)}" \
            if asked.isdigit() else "re-requested"
    elif cap == "push":
        head = (row.get("head") or fields.get("head") or "")[:7]
        reason = f"new commits ({head}) after the last round"
    elif cap == "grew":
        reason = "the stack grew after the last round"
    elif cap == "agent":
        reason = f"the agent used its {it.get('review_rounds') or 0} rounds and stopped"
    else:
        reason = "review rounds used up"
    return {"label": f"Round limit reached ({rounds})", "reason": reason}


def closed_view(row, e, removable):
    """A CLOSED row's closed PR: the stack layer the row names (layer=#N, the
    upper layer closed), else the card's own PR."""
    layer = (row.get("fields") or {}).get("layer", "").lstrip("#")
    pr = layer if layer.isdigit() else str(e["pr"])
    layered = pr != str(e["pr"])
    return {"pr": int(pr) if pr.isdigit() else None, "layer": layered,
            "label": f"#{pr} closed" if layered else "closed",
            "reason": NOTIFY_WHY["CLOSED"],
            "action": "remove" if removable else None}


OWNED_CAP_NOTE = "round limit · the orchestrator decides"


def owned_cap_keys(state, now):
    """The keys of the capped sessions an epic's orchestrator still decides on (epic.owned_caps)."""
    keys = set()
    for it in (state.get("items") or {}).values():
        if epic.is_epic(it):
            ids = epic.owned_caps(it, it.get("last_report") or {}, now,
                                  bool(scan.hold_of(it)))
            keys |= {c["key"] for c in it["epic"]["children"] if c["id"] in ids and c["key"]}
    return keys


def column_of(row, it, ag, ctx):
    """Where a tracked row sits on the board: (section, extras). The first
    placement rule that matches wins (herdr-app/CONTRACT.md, Placement).
    extras: engine (the ⏭ badge), why (the reason a Needs card gives, for the
    notification's text), cause (the key a notification is once per, or None)
    and report (the live report state behind a BLOCKED or HOLD card, or None).
    ctx: live (the scan's agents), sends (the item's queued sends), stalled (the
    dashboard's live check), answered (the user asked for work on the item that
    waits for a slot)."""
    kind = row.get("kind")
    it = it or {}
    sends = ctx.get("sends") or []
    failing = next((p for p in sends if send_failed(p)), None)
    rep = scan.live_report(it, ctx["live"])
    state = rep.get("state")
    failed = it.get("engine_error_action") if it.get("engine_error") else None
    # The engine takes no action on a row GitHub refused to refresh.
    acts = kind if row.get("stale") is None else None
    extras = {"engine": engine_badge(acts, sends, failed),
              "why": None, "cause": None, "report": None}
    agent = ag.get("state")

    def needs(why, cause):
        # The user has answered this need and the answer waits for a slot: the card runs.
        if ctx.get("answered") and why not in STILL_NEEDS:
            return "running", extras
        extras.update(why=why, cause=cause)
        return "needs", extras

    if kind in ("MERGED", "RESTACK"):
        return "running", extras
    if kind == "GONE":
        return "done", extras
    if kind == "CLOSED":
        return needs("CLOSED", f"CLOSED:{row.get('head') or ''}")
    if it.get("engine_error"):
        return needs("engine_error", f"engine-error:{it['engine_error']}:"
                                     f"{it.get('engine_error_at')}")
    if failing:
        return needs("send_failed",
                     f"send:{failing['reason']}:{failing['at']}")
    if agent == "waiting":
        # The episode: the last sign of life before the question.
        return needs("asking", f"asking:{it.get('last_seen') or it.get('added')}")
    if kind in ("REVIEW", "BOOTING", "FEEDBACK", "REBASE") or agent == "running":
        return "running", extras
    # A capped session its orchestrator still decides on runs; the user's need comes after.
    if kind == "CAPPED" and ctx.get("owned"):
        return "running", extras
    hold = scan.hold_of(it) or {}
    last = it.get("last_report") or {}
    newer = last.get("state") in REPORT_NEEDS and \
        last.get("at", 0) > hold.get("since", 0)
    if hold.get("by") == "you" and not newer:
        return "hold", extras
    if state in REPORT_NEEDS:
        if state != "capped":
            extras["report"] = state
        return needs(state, f"report:{state}:{rep.get('at')}")
    if state == "held":
        extras["report"] = state
        return "hold", extras
    if state == "ready" and (it.get("read_only") or epic.is_epic(it)):
        if it.get("report_acked") == rep.get("at"):
            return "done", extras
        return needs("ready", f"report:ready:{rep.get('at')}")
    if kind in NEEDS_ROWS:
        fields = row.get("fields") or {}
        why = "overdue" if kind == "READY" and \
            fields.get("wait") == "overdue" else kind
        # A READY PR the scan says is behind or in conflict needs a rebase first.
        # Red CI keeps its own reason: the rebase waits for the fix.
        if why == "READY" and fields.get("rebase") and fields.get("ci") != "red":
            why = "rebase"
        if kind == "BLOCKED" and fields.get("report") in REPORT_NEEDS:
            why = fields["report"]
        # Each kind's episode: the head of a READY card, the head
        # and rounds of a CAPPED one, the last sign of life of a STALLED one
        # and the report's time of a BLOCKED one.
        # A stack's CAPPED row names its token, so a move on an upper layer is a new
        # episode.
        head = fields.get("head") or row.get("head")
        episode = {"READY": row.get("head"),
                   "PUBLISH": fields.get("drafted"),
                   "CAPPED": f"{head}:{it.get('review_rounds')}",
                   "STALLED": it.get("last_seen") or it.get("added"),
                   "BLOCKED": (it.get("last_report") or {}).get("at")}
        # A question is its own episode: a second one notifies again.
        if kind == "STALLED" and fields.get("asked"):
            why = "asked"
            episode["STALLED"] = (it.get("said") or {}).get("at")
        cause = f"{why}:{episode[kind] or ''}" if kind in episode else why
        # A card the user woke from a hold notifies once for its wake.
        if "back from hold" in (row.get("note") or ""):
            since = (it.get("woke") or {}).get("since")
            return needs("woke", f"woke:{cause}:{since}")
        return needs(why, cause)
    # A push after our review waits for the author's re-request.
    if kind in ("HOLD", "PUSHED"):
        return "hold", extras
    if kind == "DONE":
        return "done", extras
    if ctx.get("stalled"):
        return needs("stalled",
                     f"stalled:{it.get('last_seen') or it.get('added')}")
    return "running", extras


# ---------------------------------------------------------------- actions
#
# What a key does, and what --action does: the TUI and the headless dashboard
# both come here. A row action is checked with row_refusal() and, when it
# asks, confirmed with row_confirm(); perform() then runs it.

Result = collections.namedtuple("Result", "ok message kitchen holds",
                                defaults=(False, ()))


def truthy(value):
    return str(value or "").lower() in ("1", "y", "yes", "true")


def tracked_item(model, key):
    return ((model.state or {}).get("items") or {}).get(key)


def kitchen_message():
    return f"🍳 The kitchen is closed ({scan.wind_down_span()})"


# A start held past wind-down: hold name (as engine._held names it) -> the marker
# the request ends with, and the short reason the row prompt gives.
HOLDS = {
    "wind-down": (engine.CONFIRMED_PAST, "🍳 kitchen closed"),
}


def start_holds(model):
    """What a go or an investigation started now must be confirmed past: a list
    of (hold name, the message). Only wind-down holds a start; at the cap it queues."""
    holds = []
    if scan.wind_down() == "yes":
        holds.append(("wind-down", kitchen_message()))
    return holds


def queue_view(index, paused):
    """A card's place in the queue (index, None when not queued) -> the view's
    queue: how many are ahead of it, and its label."""
    if index is None:
        return None
    if paused:
        label = "queued (paused)"
    elif index == 0:
        label = "waits for a slot, next"
    else:
        label = f"waits for a slot, {index} ahead"
    return {"ahead": index, "label": label}


def queue_request(text):
    """Queue a request for the engine (scan.py request). Nothing is typed into a
    pane, which would also send whatever the user is half-way through."""
    code, out, err = scan_sh("request", text)
    if code == 0:
        return Result(True, f"queued '{text}'")
    return Result(False, f"queue failed: {(err or out)[:100]}")


def start_request(model, cmd, confirmed=False):
    """Queue cmd, a go or an investigation, past its holds. `confirmed` is the
    hold names the user was shown: a hold not among them asks again, with the
    message of each hold now. True is an old mod's confirmed=1: every hold now."""
    holds = start_holds(model)
    if not holds:
        return queue_request(cmd)
    names = [name for name, _ in holds]
    if confirmed is True:
        confirmed = names
    if not confirmed or any(name not in confirmed for name in names):
        return Result(False, "\n".join(msg for _, msg in holds), kitchen=True,
                      holds=tuple(names))
    return queue_request(cmd + "".join(f" {HOLDS[name][0]}"
                                       for name in names))


def draft_request(key):
    """`scan.py draft <key>`: the review draft as markdown, the reader's text."""
    code, out, err = scan_sh("draft", key, timeout=120)
    if code == 0:
        return Result(True, out)
    return Result(False, (err or out)[:200])


def plan_request(e, show=True):
    """p on an epic card: its own chat, started when it is missing (scan.epic_chat_ensure)
    and shown unless show is False. Nothing is typed into it."""
    label = short(e["key"])
    res = scan.epic_chat_ensure(e["key"])
    if not res["ok"]:
        return Result(False, f"could not open the chat of {label}: {res['error']}")
    if not show:
        return Result(True, f"chat of {label} started" if res["started"] or res["resumed"]
                      else f"chat of {label} is running")
    if res["target"].startswith(scan.HC.prefix):
        shown = peek_hc(res["target"][len(scan.HC.prefix):])
    else:
        shown = scan.herdr(["agent", "focus", res["target"]], timeout=10)[0] == 0
    if not shown:
        return Result(False, f"chat of {label} is running, but it could not be shown")
    if not res["started"]:
        return Result(True, f"chat of {label} opened")
    when = "it shows the plan in a moment" if plan_waits(e) \
        else "it shows where it stands in a moment"
    return Result(True, f"opening the chat of {label}: {when}")


def publish_request(model, key):
    """publish <key>: queued for the engine, which has the session post the draft. Only
    a PUBLISH card that is not publishing yet; the reader is the way to ask for it."""
    e = find_row(model, key)
    rv = (e or {}).get("review")
    if not rv:
        return Result(False, "no review draft to publish")
    if rv["state"] == "publishing":
        return Result(False, "already publishing")
    if e["kind"] != "PUBLISH":
        return Result(False, "no review draft to publish")
    res = queue_request(f"publish {key}")
    if res.ok and rv["state"] == "stale":
        return Result(True, f"queued 'publish {key}': the PR moved, the agent updates "
                            "the draft first")
    return res


def go_request(model, key, confirmed=False):
    """`go KEY`. A start held past wind-down needs confirmed: the second press of
    the held-start alert."""
    return start_request(model, f"go {key}", confirmed)


def investigate_request(model, repo, question, read_only, confirmed=False):
    """`/investigate`, which a hold needs confirmed like go_request."""
    cmd = f"/investigate {'--read-only ' if read_only else ''}{repo} {question}"
    return start_request(model, cmd, confirmed)


def set_paused(verb):
    """`pause` or `resume` through scan.py; its output is the message."""
    code, out, err = scan_sh(verb)
    return Result(code == 0, out or err)


def scan_run(args, timeout=30):
    """A scan.py command that needs no judgement, as its one-line outcome."""
    code, out, err = scan_sh(*args, timeout=timeout)
    lines = (out or err).splitlines()
    # cleanup ends with its SIBLINGS output; show a failed removal first,
    # else its "cleaned up" line.
    removed = tuple(f"{label} " for label in scan.REMOVE_LABELS)
    failed = next((l for l in lines if not l.endswith(": ok")
                   and l.startswith(removed)), None)
    done = next((l for l in lines if l.startswith("cleaned up")), None)
    message = failed or done or (lines[-1] if lines
                                 else f"{args[0]} exit {code}")
    return Result(code == 0 and failed is None, message)


def popup(entrypoint, env, cwd=None):
    """Open one of the plugin's popups -> (opened, error). Nothing opens
    outside herdr."""
    if not IN_HERDR:
        return False, ""
    args = ["herdr", "plugin", "pane", "open", "--plugin", PLUGIN_ID,
            "--entrypoint", entrypoint, "--placement", "popup",
            "--width", "92%", "--height", "88%"]
    for k, v in env.items():
        args += ["--env", f"{k}={v}"]
    if cwd:
        args += ["--cwd", cwd]
    code, out, err = sh(args, timeout=20)
    if code != 0:
        return False, f"herdr popup failed: {(err or out)[:100]}"
    return True, ""


def peek_hc(terminal):
    """Peek at an hc terminal over its tab (herdr-app's terminal.peek), which
    works on a parked one: agent.focus needs a pane -> bool."""
    return scan.app_do("terminal.peek", ["--terminal", terminal], timeout=10)[0] == 0


def open_prompter():
    """Focus the prompter, where the user types. It is looked up only in the
    dashboard's own backend."""
    own = scan.HC if scan.OCTOPILOT_BACKEND == "hc" else scan.HERDR
    if own is scan.HC:
        # Peek, not agent.focus: the engine terminals are parked (no pane).
        prompter = scan.agent_address(scan.PROMPTER_AGENT)
        if prompter and peek_hc(prompter):
            return Result(True, "")
    elif scan.herdr(["agent", "focus", scan.PROMPTER_AGENT], timeout=10)[0] == 0:
        return Result(True, "")
    return Result(False, "no prompter running")


def focus_row(model, e):
    """Bring the row's agent forward in its own backend."""
    with model.lock:
        live = dict(model.live)
    if model.backend.focus(e["session"], live):
        # From the GUI, a TUI session comes forward in the herdr TUI, not here: say so.
        gui_on_tui = scan.OCTOPILOT_BACKEND == "hc" and scan.backend_for(e["session"]) is scan.HERDR
        return Result(True, "focused in the herdr TUI (this session lives there)" if gui_on_tui else "")
    return Result(False, f"could not focus session {e['session']}")


def peek_row(model, e):
    """The row's agent in a popup over the dashboard, without leaving it.
    `ctrl+b q` detaches herdr's attach client, which closes the popup."""
    if scan.backend_for(e["session"]) is scan.HC:
        # herdr-app's peek is its popup: the terminal over this tab.
        code, _, raw = scan.app_do("terminal.peek",
                                   ["--terminal", e["pane"]], timeout=10)
        if code != 0:
            return Result(False, f"peek failed: {raw[:100]}")
        return Result(True, "")
    opened, err = popup("agent", {"AP_AGENT": e["pane"] or
                                  tracked_item(model, e["key"])["agent"]})
    if opened:
        return Result(True, "ctrl+b q closes the popup")
    return Result(False, err or "peek needs herdr")


def shell_row(model, e, suspend=None):
    """A shell in the row's worktree: a herdr-app tab in its space, or the
    herdr popup, or else `suspend` runs one in the dashboard's own terminal."""
    path = e["path"]
    if scan.backend_for(e["session"]) is scan.HC:
        if not e["space"]:
            return Result(False, "no space for this row")
        code, _, raw = scan.app_do("tab.new", ["--space", e["space"],
                                               "--folder", path], timeout=10)
        if code != 0:
            return Result(False, f"new tab failed: {raw[:100]}")
        return Result(True, "")
    opened, err = popup("shell", {}, cwd=path)
    if opened:
        return Result(True, "")
    if suspend is None:
        return Result(False, err or "shell needs herdr or a terminal")
    suspend([os.environ.get("SHELL", "sh")])
    return Result(True, err)


def browse_row(e):
    """The row's link in the browser: the card's epic, stack page or PR or
    issue (e["url"]), else its GitHub page through gh --web."""
    if e.get("url"):
        url = e["url"]
        if os.environ.get("BROWSER"):
            args = [os.environ["BROWSER"], url]
        elif sys.platform == "darwin":
            args = ["open", url]
        else:
            args = ["xdg-open", url]
        subprocess.Popen(args, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return Result(True, f"opening {url} in the browser")
    slug, num, kind = split_key(e["key"])
    args = ["gh", "pr" if kind == "pr" else "issue", "view", num, "-R",
            slug, "--web"]
    subprocess.Popen(args, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return Result(True, f"opening {short(e['key'])} in the browser")


def agent_holds(model, it):
    """Whether the item's agent reported held: its hold is the agent's, and
    only the agent resumes it (by a message)."""
    with model.lock:
        live = dict(model.live)
    return scan.live_report(it or {}, live).get("state") == "held"


def unread_report(model, it):
    """Whether a read-only investigation's (or an epic's) ready report is still to
    be read: the report `x` acknowledges."""
    if not ((it or {}).get("read_only") or epic.is_epic(it)):
        return False
    with model.lock:
        live = dict(model.live)
    rep = scan.live_report(it, live)
    return rep.get("state") == "ready" and it.get("report_acked") != rep.get("at")


def epic_capped(e):
    """An epic card's sessions at their round limit: the tracked children whose row is
    CAPPED. R on the epic's card resets these, and only these."""
    return [c for c in (e.get("epic") or {}).get("children") or []
            if c["tracked"] and c["kind"] == "CAPPED"]


def row_refusal(model, aid, e):
    """Why the TUI refuses aid on this row, as its message; None when it runs."""
    kind = e["kind"]
    it = tracked_item(model, e["key"])
    if aid == "focus":
        return None if e["session"] else "no session for this row"
    if aid == "shell":
        if not (e["path"] and os.path.isdir(e["path"])):
            return "no worktree for this row"
        if scan.backend_for(e["session"]) is scan.HC and not e["space"]:
            return "no space for this row"
        return None
    if aid in ("go", "no"):
        return None if kind == "PROPOSE" else \
            "go/no only applies to Pick next rows"
    if aid == "grant":
        if e.get("epic"):
            return None if epic_capped(e) else \
                "no session of this epic is at its round limit"
        return None if kind == "CAPPED" else "R only applies to CAPPED rows"
    if aid == "rereview":
        return None if kind == "PUSHED" else \
            "e only applies to a PR pushed since our review"
    if aid == "rebase":
        if it is None:
            return "rebase only applies to tracked items"
        if it.get("mode") != "fix":
            return "b only applies to your own PRs"
        if not e["pr"]:
            return "no PR to rebase yet"
        if kind in ("MERGED", "RESTACK", "CLOSED", "GONE", "DONE"):
            return f"{kind} rows can't be rebased"
        if (e.get("rebase") or {}).get("label") == "rebase queued":
            return "already queued"
        if kind == "REBASE" or (e.get("rebase") or {}).get("state") == "running":
            return "already rebasing"
        if held_by_you(it):
            return "on hold: resume it first"
        return None
    if aid == "ack":
        return None if unread_report(model, it) else "x only applies to reports to read"
    if aid == "detach":
        return None if it is not None else \
            "detach only applies to tracked items"
    if aid in ("hold", "unhold"):
        if it is None:
            return "d only applies to tracked items"
        if aid == "unhold":
            if held_by_you(it):
                return None
            if agent_holds(model, it):
                return "the agent is holding it; message it to resume"
            return f"{e['key']} is not on hold"
        if kind in ("MERGED", "RESTACK", "CLOSED", "GONE", "DONE", "BOOTING"):
            return f"{kind} rows can't be held now"
        # Its pending feedback would revive the card on the next tick.
        if kind == "FEEDBACK":
            return "FEEDBACK rows can't be held: the feedback is pending"
        if held_by_you(it):
            return f"{e['key']} is already on hold"
        return None
    if aid == "peek":
        if scan.backend_for(e["session"]) is scan.HC:
            return None if e["pane"] else "no live agent for this row"
        if not (e["pane"] or (it or {}).get("agent")):
            return "no live agent for this row"
        return None if IN_HERDR else "peek needs herdr"
    if aid == "browser":
        if (e.get("url") or "").startswith("http"):
            return None
        return "nothing to open in the browser for this card"
    if aid == "draft":
        return None if (it or {}).get("review_draft") else \
            "p only applies to cards with a review draft"
    if aid == "plan":
        return None if e.get("epic") else "not an epic card"
    if aid == "remove":
        if it is None:
            return "remove only applies to tracked items"
        # MERGED needs a cleanup, RESTACK a restack, not a removal.
        if kind in ("MERGED", "RESTACK"):
            return "octopilot handles MERGED and RESTACK rows itself"
    return None


# view.json is built twice a second, and each tracked row's Del confirm reads
# its worktree: the reading is kept this long.
UNSAVED_SECS = 3
UNSAVED_CACHE = {}


def unsaved_work(wt, pr_head):
    """scan.worktree_unsaved(wt, pr_head), kept UNSAVED_SECS. No worktree, no git."""
    if not wt:
        return [], 0, ""
    now = time.monotonic()
    key = (wt, pr_head)
    hit = UNSAVED_CACHE.get(key)
    if hit is None or now - hit[0] > UNSAVED_SECS:
        hit = UNSAVED_CACHE[key] = (now, scan.worktree_unsaved(wt, pr_head))
    return hit[1]


def row_confirm(model, aid, e, unsaved=True):
    """The prompt shown before aid runs here (a second press confirms), or
    None when it runs at once. `unsaved` reads the worktree for remove's
    warning: the view leaves it out, so building it runs no git."""
    key = e["key"]
    it = tracked_item(model, key) or {}
    if aid == "go":
        holds = start_holds(model)
        used = engine.slots_in_use(model.state, model.snap, model.live)
        wait = (f" ({used}/{scan.MAX_ACTIVE} active: it starts when a slot frees)"
                if used >= scan.MAX_ACTIVE else "")
        if holds:
            why = " · ".join(HOLDS[name][1] for name, _ in holds)
            return f"{why} -- press g again to start {key} anyway{wait}"
        return f"press g again to queue 'go {key}'{wait}"
    if aid == "no":
        return f"press n again to decline {key}"
    if aid == "grant" and e.get("epic"):
        # Names first and short: the GUI cuts the confirm to one line.
        caps = epic_capped(e)
        names = ", ".join(c["label"] for c in caps)
        agents = [(tracked_item(model, c["key"]) or {}).get("driver") == "agent" for c in caps]
        one = len(caps) == 1
        after = (("its agent carries on" if one else "their agents carry on") if all(agents) else
                 f"octopilot reviews {'it' if one else 'them'} again" if not any(agents) else
                 "the agent-driven ones' agents carry on, octopilot reviews the others again")
        return f"press R again to reset the rounds of {names} to 0/{MAX_REVIEW_ROUNDS} ({after})"
    if aid == "grant":
        # An agent-driven item's agent carries on by itself; octopilot reviews the rest.
        after = "its agent carries on" if e["driver"] == "agent" else "octopilot reviews again"
        return (f"press R again to reset {key}'s review rounds to 0/"
                f"{MAX_REVIEW_ROUNDS} ({after})")
    if aid == "rebase":
        return (f"press b again to rebase {key} onto its base now (runs its tests; "
                f"at most {scan.REBASE_MAX_CONCURRENT} at once)")
    if aid == "rereview":
        return f"press e again to ask for a re-review of {key}"
    if aid == "ack":
        return f"press x again to ack {key}"
    if aid == "detach":
        return f"press z again to detach {key} (worktree kept, untracked)"
    if aid == "hold":
        return f"press d again to put {key} on hold (session kept; gives its slot back once its agent stops)"
    if aid == "unhold":
        return f"press d again to take {key} off hold"
    if aid == "remove":
        busy = ("⚠ its agent is working -- " if e["kind"] in
                ("WORKING", "BOOTING", "REVIEW", "FEEDBACK") else "")
        # An item without a workspace is only untracked by cleanup.
        gone = ("tab and worktree deleted" if scan.is_tab(it.get("session"))
                else "workspace and worktree deleted" if it.get("session")
                else "worktree kept")
        warn = ""
        if unsaved:
            wt = scan.item_worktree(it, [{"id": it.get("session"), "path": e.get("path")}])
            dirty, unpushed, err = unsaved_work(wt, e.get("head"))
            if err:
                warn = f": could not read its worktree: {err}"
            else:
                lost = []
                if dirty:
                    lost.append(scan.plural(len(dirty), "uncommitted file"))
                if unpushed:
                    lost.append(scan.plural(unpushed, "unpushed commit"))
                warn = f": {' and '.join(lost)} will be lost" if lost else ""
        discard = "; its review draft is discarded" if it.get("review_draft") else ""
        return (f"{busy}press del (⌫) again to remove {key} "
                f"({gone}, untracked{discard}){warn}")
    return None


def reset_epic_rounds(e):
    """R on an epic card: reset each capped session as reset-rounds does for one. A
    session that fails does not stop the others, and the message names both."""
    done, failed = [], []
    for c in epic_capped(e):
        res = scan_run(["reset-rounds", c["key"]])
        if res.ok:
            done.append(c["label"])
        else:
            failed.append(f"{c['label']} ({res.message})")
    message = f"rounds reset: {', '.join(done)}" if done else "no rounds reset"
    if failed:
        message += f"; not reset: {'; '.join(failed)}"
    return Result(not failed, message)


def perform(model, aid, e, confirmed=False, suspend=None):
    """Run the row action aid on e; the caller has checked row_refusal().
    `confirmed` lets go past its holds (wind-down) through. `suspend`
    runs a shell in the dashboard's own terminal when no popup can."""
    key = e["key"]
    if aid == "focus":
        return focus_row(model, e)
    if aid == "peek":
        return peek_row(model, e)
    if aid == "shell":
        return shell_row(model, e, suspend)
    if aid == "browser":
        return browse_row(e)
    if aid == "draft":
        return draft_request(key)
    if aid == "plan":
        return plan_request(e)
    if aid == "go":
        return go_request(model, key, confirmed)
    if aid == "no":
        return queue_request(f"no {key}")
    if aid == "grant" and e.get("epic"):
        return reset_epic_rounds(e)
    if aid == "grant":
        return scan_run(["reset-rounds", key])
    if aid == "rebase":
        return queue_request(f"rebase {key}")
    if aid == "rereview":
        return queue_request(f"re-review {key}")
    if aid == "ack":
        return scan_run(["ack-push", key])
    if aid == "detach":
        return scan_run(["detach", key])
    if aid in ("hold", "unhold"):
        return scan_run([aid, key])
    if aid == "remove":
        return scan_run(["force-remove", key], timeout=400)
    return Result(False, f"unknown action {aid}")


def pick_groups(rows):
    """[(repo slug, [(#, entry)])], repos in order of first appearance. The #
    is the row's place in rows, which `go N` and the engine both count
    by, so rows are not re-sorted, even when a repo's rows are not together."""
    groups = {}
    for i, e in enumerate(rows):
        groups.setdefault(split_key(e["key"])[0], []).append((i, e))
    return list(groups.items())


# -------------------------------------------------------------- view.json

def event_detail(e):
    out = []
    for f in ("state", "round", "phase", "branch", "to", "by", "msg", "note",
              "reason", "left", "text", "error"):
        if e.get(f) in (None, ""):
            continue
        if f == "msg":
            out.append(scan.report_line(str(e[f])))
        elif f in ("to", "by"):
            out.append(f"{f} {short(str(e[f]))}")
        else:
            out.append(str(e[f]))
    return " ".join(out)


def activity_rows(model):
    """The last six events but ticks, newest first, as the activity panel
    shows them."""
    with model.lock:
        evs = [e for e in model.events if e.get("kind") != "tick"][-6:]
    return [{"at": e.get("at", 0), "kind": e.get("kind", ""),
             "key": short(e.get("key", "")), "detail": event_detail(e)}
            for e in reversed(evs)]


def kitchen_reaction(ev):
    """feed.ts's react(): the mood and how long it lasts, the burst, the item
    it is about (None unless the kind carries one) and the log line (None for
    a heartbeat)."""
    kind = ev.get("kind") or ""
    key = ev.get("key") if isinstance(ev.get("key"), str) else None
    k = short(key or "")

    def text(name):
        v = ev.get(name)
        return v if isinstance(v, str) else ""

    def rx(mood, ms, burst=None, keyed=False, line=None, good=False, bad=False):
        tone = "good" if good else "bad" if bad else "info"
        return {"mood": mood, "ms": ms, "burst": burst,
                "key": key if keyed else None, "text": line,
                "good": good, "tone": tone}

    if kind == "engine-error":
        return rx("worried", 3000, "smoke", True, text("msg") or f"engine-error {k}",
                  bad=True)
    if kind == "engine-skip":
        return rx("worried", 3000, "smoke", line=f"skipped: {text('left') or text('reason')}",
                  bad=True)
    if kind == "held":
        return rx("worried", 2500, "smoke", True,
                  f"held {short(key or 'request')}: {text('reason')}")
    if kind in ("go-refused", "request-refused"):
        verb = text("verb") or ("go" if kind == "go-refused" else "request")
        return rx("sad", 3500, "smoke", True,
                  " ".join(p for p in (verb, k, "refused:", text("reason")) if p),
                  bad=True)
    if kind == "go":
        if ev.get("auto"):
            return rx("flip", 2000, None, True,
                      f"auto-started {k} {text('title')}".strip(), True)
        return rx("flip", 2000, None, True, f"started {k} {text('title')}".strip(),
                  True)
    if kind == "tick":
        active = ev.get("active")
        active = int(active) if isinstance(active, (int, float)) else 0
        return rx("flip", 2500, "steam", line=f"tick · {active} cooking")
    if kind == "spawn":
        return rx("pour", 2500, "batter", True,
                  f"new order {k} {text('title')}".strip(), True)
    if kind == "sent":
        return rx("flip", 1500, None, True, f"→ {k} {text('text')}".strip())
    if kind == "report":
        state, msg = text("state"), scan.report_line(text("msg"))
        line = f"{state} {k}" + (f": {msg}" if msg else "")
        if state == "ready":
            return rx("happy", 4000, "sparkle", True, line, True)
        if state == "capped":
            return rx("happy", 3000, "steam", True, line)
        if state == "held":
            return rx("flip", 2000, "zzz", True, line)
        if state == "stalled":
            return rx("worried", 3000, "smoke", True, line, bad=True)
        return rx("sad", 4500, "smoke", True, line, bad=True)
    if kind == "request" and ev.get("auto"):
        words = text("text").split()
        return rx("flip", 1500, line=f"auto-review: go {short(words[-1] if words else '')}")
    if kind == "request":
        return rx("surprised", 2000, "bang", line=f"asked: {text('text')}")
    if kind == "draft":
        n = ev.get("comments")
        n = n if isinstance(n, int) else 0
        line = f"review ready {k}: {VERDICT_WORDS.get(text('verdict'), text('verdict'))}"
        return rx("happy", 4000, "sparkle", True,
                  line + (f", {scan.plural(n, 'comment')}" if n else ""), True)
    if kind == "published":
        verdict = VERDICT_WORDS.get(text("verdict"), text("verdict"))
        return rx("serve", 3500, "heart", True,
                  f"review posted {k}" + (f" ({verdict})" if verdict else ""), True)
    if kind == "draft-none":
        reason = text("reason")
        return rx("flip", 2000, None, True,
                  f"nothing to post {k}" + (f": {reason}" if reason else ""))
    if kind in ("hold", "park"):
        reason = text("reason")
        return rx("flip", 1500, "zzz", True,
                  f"on hold {k}" + (f": {reason}" if reason else ""))
    if kind in ("unhold", "unpark"):
        reason = text("reason")
        if reason:
            return rx("surprised", 2000, "bang", True,
                      f"back from hold {k}: {reason}", True)
        return rx("flip", 1500, None, True, f"unhold {k}")
    if kind in ("cleanup", "merged"):
        return rx("serve", 3500, "heart", True, f"served {k} (merged)", True)
    if kind == "remove":
        return rx("flip", 2000, "ink", True, f"removed {k}")
    if kind == "handoff":
        to = short(text("to"))
        return rx("flip", 2000, None, True,
                  f"handed off {k} → {to}" if to else f"handed off {k}")
    if kind == "approve":
        return rx("flip", 2000, None, True, f"plan approved {k}")
    if kind == "child":
        proposed = text("id")
        return rx("flip", 1500, None, True,
                  f"session proposed {k}" + (f": {proposed}" if proposed else ""))
    if kind == "start-queued":
        return rx("flip", 1500, None, True, f"start queued {k}")
    if kind == "start-failed":
        return rx("worried", 2500, None, True, f"start failed {k}", bad=True)
    if kind == "pause":
        return rx("flip", 2000, line="paused: no new sessions")
    if kind == "resume":
        return rx("surprised", 1500, line="resumed")
    if kind in ("round", "reviewed"):
        return rx("flip", 2000, None, True, f"review round {k}")
    if kind == "capped":
        line = f"round limit {k}" + (": re-review requested"
                                     if ev.get("why") == "rerequest" else "")
        return rx("worried", 2500, None, True, line, bad=True)
    if kind == "reset-rounds":
        return rx("flip", 2000, None, True, f"rounds reset {k}", True)
    if kind == "feedback":
        return rx("flip", 1500, None, True, f"feedback {k}")
    if kind == "heartbeat":
        return rx("idle", 0, "steam", True)
    if kind == "reboot":
        return rx("surprised", 2000, "bang", True, f"reboot {k}", bad=True)
    if kind in ("decline", "untrack", "detach"):
        return rx("worried", 1500, "ink", line=f"{kind} {k}".strip())
    if kind == "track":
        return rx("pour", 2000, "batter", True, f"track {k}")
    return rx("idle", 0, line=f"{kind} {k}".strip())


def reader_lines(markdown, width):
    """The draft's markdown as (line, style) rows at width: the ## and ### markers and
    the backticks round a path go, the rest is printed as written."""
    out = []
    for raw in markdown.splitlines():
        style, line = "", raw
        if raw.startswith("## "):
            style, line = "bold", raw[3:]
        elif raw.startswith("### "):
            style, line = "cyan", raw[4:].replace("`", "")
        out += [(part, style) for part in textwrap.wrap(line, width) or [""]]
    return out


def stale_banner(rv):
    """The reader's first lines when a drafted PR moved since the draft."""
    moved = [f"#{layer['pr']}" for layer in rv["layers"] if layer["stale"]]
    names = " and ".join(moved) if moved else "The PR"
    verb = "have" if len(moved) > 1 else "has"
    return [(f"↻ {names} {verb} new commits since this draft.", "bold yellow"),
            ("Nothing is posted now: the agent reviews the new commits, updates the "
             "draft, and the card comes back to Needs you for you to publish.", "yellow"),
            ("", "")]


def kitchen_view(evs):
    """The kitchen log: the last 20 events that have a line, oldest first."""
    out = []
    for ev in evs:
        r = kitchen_reaction(ev)
        if r["text"]:
            out.append({"at": ev.get("at", 0), "kind": ev.get("kind") or "",
                        "mood": r["mood"], "text": r["text"], "good": r["good"],
                        "tone": r["tone"],
                        "key": r["key"], "ms": r["ms"], "burst": r["burst"]})
    return out[-20:]


def pick_mark(e):
    """A Pick row's mark after its kind: the queued go, else its auto state (⏭ auto,
    or ⏸ auto held). None for a row with neither, and for any other row."""
    if e.get("queue"):
        return Text(f"⏳ {e['queue']['label']}", no_wrap=True, overflow="ellipsis",
                    style="cyan")
    auto = e.get("auto")
    if not auto or auto["state"] == "started":
        return None
    if auto["state"] == "on":
        return Text(f"⏭ {auto['label']}", no_wrap=True, overflow="ellipsis",
                    style="cyan")
    return Text(f"⏸ {auto['label']}", no_wrap=True, overflow="ellipsis", style="dim")


def ball_state(item, section):
    """A takoyaki's state is its card's column, never its last report, which can
    be older than the work: it burns in Needs you, else it cooks once it has a session."""
    if section == "needs":
        return "burnt"
    return "cooking" if item.get("session") else "raw"


def kitchen_pan(model, hdr, evs, now, busy, data):
    """The pan and the chef: the tracked items, the focus of the newest event
    on the pan, and the chef's mood (register.tsx's frame() and resting()).
    This pan is the reference: the board decides where an item sits (the pan
    holds the items in neither On hold nor Done, the ones in Needs you first in
    line for a hole, the shelf is Done's, and On hold has its own list). The
    plugin's band approximates it from the snapshot rows and may differ (a held
    card with a running agent, an engine_error card)."""
    state = model.state or {}
    items = state.get("items") or {}
    # A folded epic's ball follows its own column, not the rollup a session set.
    section = {e["key"]: e.get("own", sec) for sec in ("running", "needs", "hold", "done")
               for e in data[sec]}
    section.update({e["key"]: e["section"] for e in data.get("members", [])})

    def added_of(item):
        v = item.get("added")
        return float(v) if isinstance(v, (int, float)) else 0.0

    holes = hdr["max_active"] or 6
    ordered = sorted(items.items(), key=lambda kv: added_of(kv[1]))
    balls = []
    for key, item in ordered:
        if section.get(key) in ("hold", "done"):
            continue
        added = added_of(item)
        age = max(0.0, (now - added) / 60) if added else 0.0
        balls.append({"key": key, "label": short(key),
                      "state": ball_state(item, section.get(key)),
                      "heat": round(min(1.0, age / 25), 2)})
    on_hold = [{"key": k, "label": short(k)} for k, _ in ordered
               if section.get(k) == "hold"]
    served = [{"key": k, "label": short(k)} for k, _ in ordered
              if section.get(k) == "done"]
    burning = [b for b in balls if b["state"] == "burnt"]
    kept = {b["key"] for b in (burning + [b for b in balls if b not in burning])[:holes]}
    on_pan = [b for b in balls if b["key"] in kept]
    on_pan_keys = {b["key"] for b in on_pan}
    focus = next((r["key"] for r in map(kitchen_reaction, reversed(evs))
                  if r["key"] in on_pan_keys), None)
    for b in on_pan:
        b["focus"] = b["key"] == focus

    paused = state.get("paused") is True
    last = evs[-1].get("at", 0) if evs else now
    # A pause starts no session, so the chef still works while the engine acts.
    if busy:
        rest = "busy"
    elif now - last > DOZE_SECS:
        rest = "doze"
    else:
        rest = "idle"
    chef = {"mood": rest, "since": last, "ms": 0, "resting": rest}
    # The newest event that sets a mood decides it, while its time lasts.
    for ev in reversed(evs):
        r = kitchen_reaction(ev)
        if r["ms"] > 0:
            at = ev.get("at", 0)
            if now < at + r["ms"] / 1000:
                chef = {"mood": r["mood"], "since": at, "ms": r["ms"],
                        "resting": rest}
            break
    return {"holes": holes, "paused": paused, "busy": busy, "balls": on_pan,
            "shelf": served[:8], "shelf_total": len(served),
            "hold": on_hold[:8], "hold_total": len(on_hold), "chef": chef}


def row_actions(model, e, unsaved=False):
    """The row's actions, the ones the TUI would run on its keys. The confirm
    text leaves out the unsaved-work warning unless `unsaved`: that needs git,
    and only a press that asks for it reads the worktree."""
    out = []
    for aid, key, label in ROW_ACTIONS:
        if row_refusal(model, aid, e) is None:
            if aid == "peek" and e.get("epic"):
                label = "orchestrator"
            out.append({"id": aid, "key": KEY_NAMES.get(key, key),
                        "label": label,
                        "confirm": row_confirm(model, aid, e, unsaved)})
    return out


def global_actions(model):
    verb = "resume" if (model.state or {}).get("paused") else "pause"
    return [
        {"id": "refresh", "key": "r", "label": "refresh", "confirm": None},
        {"id": verb, "key": "P", "label": verb,
         "confirm": f"press P again to {verb} octopilot"},
        {"id": "investigate", "key": "i", "label": "investigate",
         "confirm": None, "args": INVESTIGATE_ARGS},
        {"id": "toggle_done", "key": "D", "label": "done", "confirm": None},
        {"id": "prompter", "key": "a", "label": "prompter", "confirm": None},
    ]


def next_deadline(deadline, now, kicked=False, full=False):
    """When the scheduled GitHub pass is next due, after a pass at `now`. A kicked pass
    leaves the schedule where it was, so kicks cannot push a card's refresh back; a
    full one restarts it, and a scheduled one moves it on by REFRESH_SECS."""
    if full:
        return now + REFRESH_SECS
    if kicked:
        return deadline
    return max(deadline + REFRESH_SECS, now)


def github_refusal(g, now):
    """The header's line while GitHub refuses reads, from the record the scan
    keeps (None when every read answered)."""
    if not g:
        return None
    if g.get("why") == "rate-limit":
        head = "GitHub refuses reads (rate limit)"
        if g.get("until") and g["until"] > now:
            head += f" until {time.strftime('%H:%M', time.localtime(g['until']))}"
    else:
        head = "GitHub reads fail"
    n = g.get("cards") or 0
    if n and g.get("lists"):
        tail = f"{scan.plural(n, 'card')} and the pick list show their last state"
    elif n:
        verb, own = ("shows", "its") if n == 1 else ("show", "their")
        tail = f"{scan.plural(n, 'card')} {verb} {own} last state"
    else:
        tail = "the pick list shows its last state" if g.get("lists") else None
    return {"why": g.get("why"), "since": g.get("since"), "until": g.get("until"),
            "cards": n, "lists": bool(g.get("lists")),
            "label": f"{head} · {tail}" if tail else head}


def entry_view(model, e, section, index=None):
    """A row as view.json has it: what the TUI draws, plus what a mod needs
    to show it and act on it."""
    it = tracked_item(model, e["key"])
    layers = e.get("stack") or 0
    backend = scan.backend_for(e["session"])
    pr = e["pr"]
    # The TUI card shows 0/3 for an agent-driven row whose count is not set yet.
    rounds = e["rounds"]
    if rounds is None and e["driver"] == "agent":
        rounds = 0
    actions = row_actions(model, e)
    cap = e["cap"]
    if cap:
        cap = dict(cap, action="grant" if any(a["id"] == "grant" for a in actions)
                   else None)
    review = e.get("review")
    if review:
        review = dict(review, action="draft" if any(a["id"] == "draft" for a in actions)
                      else None)
    view = {
        "key": e["key"],
        "label": short(e["key"]) + (f" +{layers - 1}" if layers > 1 else ""),
        "kind": e["kind"], "section": section, "title": e["title"],
        "draft": bool(e["draft"]), "url": e["url"], "checks": e["checks"],
        "agent": e["agent"], "rounds": rounds,
        "max_rounds": MAX_REVIEW_ROUNDS, "driver": e["driver"],
        "quiet_s": None if e["quiet"] is None else int(e["quiet"]),
        "stalled": e["stalled"], "needs": e["needs"],
        "why": notify_text(e) if e["why"] else None,
        "note": e["note"], "pick_kind": e["pick_kind"],
        "session": e["session"], "space": e["space"],
        "backend": backend.name if backend else None,
        "pane": e["pane"], "path": e["path"], "branch": e["branch"],
        "pr": int(pr) if str(pr or "").isdigit() else None,
        "stack": layers, "open": e["open"],
        "parked": held_by_you(it),
        "hold": e["hold"], "engine": e["engine"], "cause": e["cause"],
        "report": e["report"], "cap": cap, "closed": e.get("closed"),
        "rebase": e.get("rebase"),
        "queue": e.get("queue"),
        "review": review, "requested": e.get("requested", False),
        "auto": e.get("auto"),
        "tracked": it is not None, "actions": actions,
        "epic": e.get("epic"),
        "stale": bool(e.get("stale")),
        "stale_s": None if e.get("stale_age") is None else int(e["stale_age"]),
    }
    if index is not None:
        view["index"] = index
    return view


def view_for(model):
    """The document view.json holds: the board the TUI draws, read from the
    same build()."""
    data, hdr = model.build()
    now = time.time()
    gen = hdr["generated_at"]
    if model.snap_running:
        github = "refreshing"
    elif not gen:
        github = "none"
    else:
        age = now - gen
        github = ("ok" if age < REFRESH_SECS * 1.5 else
                  "stale" if age < REFRESH_SECS * 4 else "old")
    last_tick = hdr["last_tick"]

    def column(cid, title, section, rows, **extra):
        return {"id": cid, "title": title,
                "entries": [entry_view(model, e, section) for e in rows],
                **extra}

    with model.lock:
        evs = list(model.events)
    engine = model.engine_status(now)
    busy = engine["state"] == "acting"
    return {
        "v": 1,
        "generated_at": now,
        "header": {
            "needs": len(data["needs"]),
            "running": len(data["running"]),
            "hold": len(data["hold"]),
            "pick": len(data["pick"]),
            "active": hdr["active"], "max_active": hdr["max_active"],
            "slots": hdr["slots"], "slots_epics": hdr["slots_epics"],
            "queued": hdr["queued"],
            "untracked": hdr["untracked"],
            "github": {"state": github,
                       "age_s": None if not gen else int(now - gen),
                       "error": model.snap_err,
                       "refused": github_refusal(hdr.get("github"), now)},
            "last_tick_s": int(now - last_tick) if last_tick else None,
            "engine": engine,
            "paused": hdr["paused"],
            "wind_down": {"state": scan.wind_down() or "off",
                          "at": scan.WIND_DOWN_AT or None},
        },
        "columns": [
            column("running", "🟡 Running", "running", data["running"],
                   hint="agents at work, their own CI waits and review loops "
                        "included; ⏭ = the engine acts on it next"),
            column("needs", "🔴 Needs you", "needs", data["needs"],
                   hint="waiting on you"),
            column("hold", "💤 On hold", "hold", data["hold"],
                   hint="waiting on someone else, or held by you; gives its slot "
                        "back once its agent stops"),
            column("done", "✔ Done", "done", data["done"],
                   hint="finished; gives its slot back once its agent stops",
                   hidden=len(data["done"])),
        ],
        "pick": [{"repo": slug,
                  "entries": [entry_view(model, e, "pick", i + 1)
                              for i, e in grp]}
                 for slug, grp in pick_groups(data["pick"])],
        "notes": [{"kind": e["kind"], "key": e["key"]} for e in data["notes"]],
        "activity": activity_rows(model),
        "kitchen": kitchen_view(evs),
        "pan": kitchen_pan(model, hdr, evs, now, busy, data),
        "global_actions": global_actions(model),
    }


def find_row(model, key):
    data, _ = model.build()
    return next((e for rows in data.values() for e in rows
                 if e["key"] == key), None)


def confirmed_holds(args):
    """The holds a --action confirm answers: the names the alert showed
    (holds=wind-down), True for an old mod's confirmed=1 alone, False when
    nothing was confirmed."""
    if not truthy(args.get("confirmed")):
        return False
    if "holds" in args:
        return [name for name in args["holds"].split(",") if name]
    return True


def run_action(model, aid, key, args):
    """--action: one row or global action by its id, through the TUI key's
    code path. The mod asks the second press (`confirm`), so this runs at
    once; confirmed=1 with holds=<the shown names> is the kitchen alert's
    second press."""
    aid = ROW_ALIASES.get(aid, aid)
    if aid == "refresh":
        # Only a running headless dashboard rewrites view.json; it watches the
        # kick file's mtime (see headless()).
        view = read_json(VIEW_FILE) or {}
        if time.time() - (view.get("generated_at") or 0) > VIEW_STALE_SECS:
            return Result(False, "no headless dashboard running")
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(KICK_FILE, "a"):
            pass
        os.utime(KICK_FILE)
        return Result(True, "refreshing from GitHub…")
    if aid in ("pause", "resume"):
        return set_paused(aid)
    if aid == "investigate":
        repo = args.get("repo", "").strip()
        question = args.get("question", "").strip()
        if not (repo and question):
            return Result(False, "investigate needs a repo and a question")
        return investigate_request(model, repo, question,
                                   truthy(args.get("read_only")),
                                   confirmed_holds(args))
    if aid == "prompter":
        return open_prompter()
    if aid == "toggle_done":
        return Result(False, "toggle_done is the mod's own: the mod filters "
                             "Done")
    if aid == "remove_warning":
        # The mod's first Del press: the prompt a removal would show, nothing run. Its
        # own id, so an older dashboard refuses it as an unknown action instead of
        # running remove.
        e = find_row(model, key) if key else None
        if e is None:
            return Result(False, f"no row {key}" if key
                          else "remove_warning needs a row key")
        refused = row_refusal(model, "remove", e)
        if refused:
            return Result(False, refused)
        return Result(True, row_confirm(model, "remove", e) or "")
    if aid == "publish":
        return publish_request(model, key) if key else \
            Result(False, "publish needs a row key")
    if aid not in ROW_IDS:
        return Result(False, f"unknown action {aid}")
    e = find_row(model, key) if key else None
    if e is None:
        return Result(False, f"no row {key}" if key
                      else f"{aid} needs a row key")
    refused = row_refusal(model, aid, e)
    if refused:
        return Result(False, refused)
    if aid == "plan":
        return plan_request(e, show=args.get("open") != "0")
    return perform(model, aid, e, confirmed=confirmed_holds(args))


# -------------------------------------------------------------------- view

class Dashboard:
    reading = None   # the review draft reader: {e, lines, top, opened}

    def __init__(self, model, console):
        self.m = model
        self.console = console
        self.sel_key = None
        self.show_done = False
        self.hidden_done = 0
        self.flash = ("", 0)
        self.confirm = None   # (action, key, deadline)
        self.alert = None     # (key, title, deadline, message, holds): a start is held
        self.selectable = []
        self.groups = []      # keys per board column, then the pick list
        self.expanded = set() # pick repos showing their rows; the rest collapse
        self.repos = []       # pick repo slugs, in order, as last rendered
        self.repo_of = {}     # item key -> its repo header's key

    def say(self, msg):
        self.flash = (msg, time.time())

    # -- rendering

    def render(self):
        now = time.time()
        if self.alert and now >= self.alert[2]:
            self.alert = None
            self.say("start cancelled")
        if self.alert:
            return self.kitchen()
        if self.reading:
            return self.reader()
        data, hdr = self.m.build()
        head = [self.header(data, hdr, now)]
        if hdr["paused"]:
            head.append(Text(" ⏸  PAUSED — no new sessions start until resumed (P); "
                             "everything else runs", style="bold black on yellow"))
        # Done is hidden until D shows it; the footer counts what D would show.
        self.hidden_done = 0 if self.show_done else len(data["done"])
        columns = [("🟡 Running", data["running"], "yellow"),
                   ("🔴 Needs you", data["needs"], "red"),
                   ("💤 On hold", data["hold"], "blue")]
        if self.show_done:
            columns.append(("✔ Done", data["done"], "green"))
        # The selection state first: the footer reads it, and it needs no
        # heights, so it is settled before anything is measured.
        groups = pick_groups(data["pick"])
        self.repos = [slug for slug, _ in groups]
        self.repo_of = {e["key"]: repo_key(slug)
                        for slug, grp in groups for _, e in grp}
        # The order j/k walk and h/l jump across: board columns, then picks.
        # A collapsed repo's rows are not in it; its header is.
        pick_keys = []
        for slug, grp in groups:
            pick_keys.append(repo_key(slug))
            if slug in self.expanded:
                pick_keys += [e["key"] for _, e in grp]
        self.groups = [[e["key"] for e in rows] for _, rows, _ in columns]
        self.groups.append(pick_keys)
        # move() navigates by key, so a key listed twice would send ↓ back
        # to its first copy and trap the cursor. Keep the first of each.
        self.selectable = list(dict.fromkeys(k for g in self.groups for k in g))
        if self.sel_key not in self.selectable:
            # A row hidden by its repo's collapse falls back to that header.
            fallback = self.repo_of.get(self.sel_key)
            if fallback not in self.selectable:
                fallback = self.selectable[0] if self.selectable else None
            self.sel_key = fallback
        tail = [self.notes(data["notes"])] if data["notes"] else []
        tail += [self.activity(now), self.footer(data, now)]
        # Everything measured: the board gets what is left after the pick
        # tree's minimum, and the pick tree whatever the board did not take.
        fixed = sum(self.height(p) for p in head + tail)
        board = self.board(columns, self.console.height - fixed - PICK_MIN_LINES)
        head.append(board)
        pick_room = self.console.height - fixed - self.height(board) - 2
        pick = self.pick_tree(groups, max(PICK_MIN_LINES - 2, pick_room))
        return Group(*head, pick, *tail)

    def reader(self):
        """The review draft, full screen: its markdown, scrolled. y publishes it."""
        r = self.reading
        e = r["e"]
        rv = e.get("review") or {}
        body_h = max(1, self.console.height - 4)
        r["top"] = min(max(0, r["top"]), max(0, len(r["lines"]) - body_h))
        shown = r["lines"][r["top"]:r["top"] + body_h]
        body = Text()
        for line, style in shown:
            body.append(line + "\n", style=style)
        title = f"📝 Review draft · {short(e['key'])}"
        if rv:
            glyph, word = REVIEW_VERDICT[rv["verdict"]]
            title += f" · {glyph} {word}"
            if rv["comments"]:
                title += f" · {scan.plural(rv['comments'], 'comment')}"
            title += f" · drafted {ago(time.time() - rv['at'])} ago"
        panel = Panel(body, title=title, title_align="left", box=box.ROUNDED,
                      border_style="cyan", height=self.console.height - 1,
                      padding=(0, 1))
        keys = []
        if rv.get("state") in ("ready", "stale"):
            keys.append(("y", "publish as your review" if rv["state"] == "ready"
                         else "update the draft"))
        if (e.get("url") or "").startswith("http"):
            keys.append(("o", "browser"))
        keys += [("j/k", "scroll"), ("q/esc", "back")]
        foot = Text()
        for k, what in keys:
            foot.append(f" {k}", style="bold")
            foot.append(f" {what} ", style="dim")
        foot.append(f" {r['top'] + 1}-{r['top'] + len(shown)} of {len(r['lines'])}",
                    style="dim")
        return Group(panel, foot)

    def open_reader(self, e):
        """p: the review draft in the reader, or the refusal as the footer's message."""
        refused = row_refusal(self.m, "draft", e)
        if refused:
            self.say(refused)
            return
        res = perform(self.m, "draft", e)
        if not res.ok:
            self.say(res.message)
            return
        width = max(10, self.console.width - 4)
        lines = reader_lines(res.message, width)
        rv = e.get("review") or {}
        if rv.get("state") == "stale":
            lines = stale_banner(rv) + lines
        elif rv.get("state") == "publishing":
            lines = [("publishing…", "bold cyan"), ("", "")] + lines
        self.reading = {"e": e, "lines": lines, "top": 0, "opened": time.time()}

    def read_key(self, key):
        """A key while the reader is open: scrolls, y publishes, o opens the PR, q and
        esc go back. Other keys do nothing, so reading is not cancelled by a stray one."""
        r = self.reading
        e = r["e"]
        page = max(1, self.console.height - 5)
        if key in ("q", "\x1b"):
            self.reading = None
        elif key in ("j", "\x1b[B"):
            r["top"] += 1
        elif key in ("k", "\x1b[A"):
            r["top"] -= 1
        elif key in (" ", "\x1b[6~"):
            r["top"] += page
        elif key == "\x1b[5~":
            r["top"] -= page
        elif key == "o":
            self.report(browse_row(e))
        elif key == "y":
            # Every y is stamped: a press inside the grace, or a held key's repeat,
            # must not publish when a later repeat clears the grace.
            now, last = time.time(), r.get("y")
            r["y"] = now
            fresh = last is None or now - last > READER_REPEAT_SECS
            if fresh and now - r["opened"] >= KITCHEN_GRACE and \
                    (e.get("review") or {}).get("state") != "publishing":
                self.reading = None
                self.report(publish_request(self.m, e["key"]))
        return True

    def kitchen(self):
        """The held-start alert (wind-down or cap), alone and centered on the screen."""
        key, title, _, message, _ = self.alert
        body = Text(justify="center")
        body.append(f"{message}\n\n", style="bold red")
        body.append(f"{key}\n", style="bold")
        body.append(f"{title or ''}\n\n")
        body.append("Press g to start it anyway", style="bold yellow")
        body.append(" · any other key cancels", style="dim")
        panel = Panel(body, title="🍳 Start held", border_style="bold red",
                      box=box.DOUBLE, padding=(1, 4), expand=False)
        return Align.center(panel, vertical="middle",
                            height=self.console.height)

    def height(self, renderable):
        """Lines the renderable takes on this console."""
        return len(self.console.render_lines(renderable, self.console.options))

    def header(self, data, hdr, now):
        t = Text()
        t.append(" Octopilot ", style="bold reverse")
        t.append("  ")
        t.append(f"🔴 {len(data['needs'])} needs you", style="bold red"
                 if data["needs"] else "dim")
        t.append(" · ")
        t.append(f"🟡 {len(data['running'])} running",
                 style="yellow")
        t.append(" · ")
        t.append(f"💤 {len(data['hold'])} on hold")
        t.append(" · ")
        t.append(f"⚪ {len(data['pick'])} to pick")
        if hdr["active"] is not None:
            t.append(f" · {hdr['slots']}/{hdr['max_active']} active")
            if hdr.get("slots_epics"):
                t.append(f" ({hdr['slots_epics']} in epics)")
            if hdr["untracked"]:
                t.append(f" (+{hdr['untracked']} untracked)", style="dim")
            if hdr["queued"]:
                t.append(f" · {hdr['queued']} queued")
        t.append("\n ")
        gen = hdr["generated_at"]
        refused = github_refusal(hdr.get("github"), now)
        engine = self.m.engine_status(now)
        if engine["state"] == "acting":
            t.append("⏭ acting", style="cyan")
        elif engine["state"] == "stale":
            t.append(f"engine running {ago(engine['since_s'])}+ (hung?)",
                     style="red")
        elif self.m.snap_running:
            t.append("GitHub ⟳ refreshing", style="cyan")
        elif refused:
            t.append(refused["label"], style="red")
        elif gen:
            age = now - gen
            style = "green" if age < REFRESH_SECS * 1.5 else \
                "yellow" if age < REFRESH_SECS * 4 else "red"
            t.append(f"GitHub {ago(age)} ago", style=style)
        else:
            t.append("GitHub: no snapshot yet", style="yellow")
        if self.m.snap_err:
            t.append(f" ({self.m.snap_err})", style="red")
        t.append("  ·  last tick ")
        t.append(ago(now - hdr["last_tick"]) + " ago" if hdr["last_tick"]
                 else "never", style="dim")
        label = {"on": "engine on", "plan": "engine plan (logs only)",
                 "off": "engine off here"}[engine["mode"]]
        t.append(f"  ·  {label}", style="dim")
        t.append(f"  ·  {time.strftime('%H:%M:%S')}", style="dim")
        return t

    def board(self, columns, budget):
        """Equal columns, one per entry of columns (Done only while D shows it).
        A column too tall for budget lines shows the cards around the selected
        one and a "+N more" line for the rest."""
        width = self.card_width(len(columns))
        cells = []
        for title, rows, color in columns:
            bodies = [self.card_body(e, width) for e in rows]
            sel = next((i for i, e in enumerate(rows)
                        if e["key"] == self.sel_key), None)
            a, b = self.card_window([len(x) + 2 for x in bodies], budget - 1,
                                    sel)
            cards = [self.card(e, color, x)
                     for e, x in zip(rows[a:b], bodies[a:b])]
            if b - a < len(rows):
                cards.append(Text(f"+{len(rows) - (b - a)} more", style="dim"))
            cells.append(Group(Text(f"{title} ({len(rows)})", no_wrap=True,
                                    overflow="ellipsis", style=f"bold {color}"),
                               *(cards or [Text("—", style="dim")])))
        # A one-cell gap between columns: the narrowest is card_width(n) + 4.
        grid = Table.grid(expand=True)
        row = []
        for i, cell in enumerate(cells):
            if i:
                grid.add_column(width=1)
                row.append("")
            grid.add_column(ratio=1)
            row.append(cell)
        grid.add_row(*row)
        return grid

    def card_window(self, heights, limit, sel):
        """[a, b) of the cards shown: all when they fit in limit lines, else
        the ones around the selected card that fit beside a "+N more" line."""
        if sum(heights) <= limit:
            return 0, len(heights)
        budget = limit - 1
        a, b = (sel, sel + 1) if sel is not None else (0, 0)
        used = heights[a] if sel is not None else 0
        grew = True
        while grew:
            grew = False
            if b < len(heights) and used + heights[b] <= budget:
                used += heights[b]
                b += 1
                grew = True
            if a > 0 and used + heights[a - 1] <= budget:
                a -= 1
                used += heights[a]
                grew = True
        return a, b

    def card_width(self, n):
        """Text width inside a card on an n-column board: the narrowest column
        less the card's borders and padding, the gaps taken out first."""
        return max(4, (self.console.width - (n - 1)) // n - 4)

    def two_lines(self, text, width, style=""):
        """At most two lines of text, measured in cells, the second ellipsised."""
        lines = list(Text(text).wrap(self.console, width)) or [Text("")]
        if len(lines) > 2:
            rest = Text(" ".join(line.plain for line in lines[1:]))
            rest.truncate(width, overflow="ellipsis")
            lines = [lines[0], rest]
        if style:
            for line in lines:
                line.stylize(style)
        return lines

    def card_body(self, e, width):
        """A card's lines inside its border: title, status, note."""
        if e.get("epic"):
            return self.epic_body(e, width)
        title = ("[draft] " if e["draft"] else "") + (e["title"] or "")
        status = Text(no_wrap=True, overflow="ellipsis")
        cap = e.get("cap")
        rv = e.get("review")
        if e["agent"]:
            g, st = AGENT_GLYPH.get(e["agent"], ("?", "dim"))
            status.append(g + " ", style=st)
        closed = e.get("closed")
        if cap:
            status.append(f"⛔ {cap['label']}", style="bold red")
        elif closed:
            layer = f"#{closed['pr']} " if closed["layer"] else ""
            status.append(f"✕ {layer}{closed['reason']}", style="bold red")
        elif rv:
            moved = "↻ " if rv["state"] == "stale" else ""
            status.append(moved + rv["label"],
                          style=REVIEW_STYLE[rv["state"]])
        else:
            status.append(e["kind"].lower())
            if (e.get("auto") or {}).get("state") == "started":
                status.append(" · auto", style="dim")
        if e["checks"] in CI_GLYPH and not closed:
            g, st = CI_GLYPH[e["checks"]]
            status.append(f" {g}", style=st)
        if e.get("stale"):
            mark = f"{ago(e['stale_age'])} old" if e.get("stale_age") is not None \
                else "not read yet"
            status.append(f" ◌ {mark}", style="yellow")
        if not cap and not closed and not rv and \
                (e["rounds"] is not None or e["driver"] == "agent"):
            status.append(f" {e['rounds'] or 0}/{MAX_REVIEW_ROUNDS}")
        stalled = e["stalled"] or e["kind"] == "STALLED"
        status.append(f" {ago(e['quiet'])}", style="red" if stalled else "")
        badge = []
        if e.get("queue"):
            badge = [Text(f"⏳ {e['queue']['label']}", no_wrap=True,
                          overflow="ellipsis", style="cyan")]
        elif e.get("engine"):
            eng = e["engine"]
            badge = [Text(f"⏭ {eng['label']}", no_wrap=True, overflow="ellipsis",
                          style="cyan")]
        # The engine badge already says rebasing for a REBASE row.
        if e.get("rebase") and (e.get("engine") or {}).get("action") != "rebase":
            badge.append(Text(f"↻ {e['rebase']['label']}", no_wrap=True,
                              overflow="ellipsis", style="yellow"))
        # An empty note under a badge is a blank line: leave it out.
        note = [] if badge and not e["note"] else \
            self.two_lines(e["note"] or "", width, "dim")
        if cap:
            # The reason is the card's note, so it is not repeated; R sits
            # under it because a capped card waits on that key.
            reason = self.two_lines(cap["reason"], width, "dim")
            if e["note"] == cap["reason"]:
                note = []
            hint = [Text("R reset rounds", no_wrap=True, overflow="ellipsis",
                         style="yellow")]
            return self.two_lines(title, width) + [status] + reason + hint \
                + badge + note
        # A closed card's next step is the remove key, as a capped card's is R.
        hint = [Text("del remove", no_wrap=True, overflow="ellipsis",
                     style="yellow")] if closed and closed["action"] else []
        if rv and rv["state"] != "publishing" and row_refusal(self.m, "draft", e) is None:
            hint = [Text("p read & " + ("update" if rv["state"] == "stale" else "publish"),
                         no_wrap=True, overflow="ellipsis", style="yellow")]
        lines = self.review_lines(rv) if rv else []
        return self.two_lines(title, width, "dim" if closed else "") \
            + [status] + lines + hint + badge + note

    def epic_body(self, e, width):
        """An epic's card: its status and the plan it waits on, its rollup, then one
        line per session, the most urgent first and in record order."""
        ep = e["epic"]
        counts = ep["counts"]
        waiting = plan_waits(e)
        status = Text(no_wrap=True, overflow="ellipsis")
        if e["agent"]:
            g, st = AGENT_GLYPH.get(e["agent"], ("?", "dim"))
            status.append(g + " ", style=st)
        n = counts["proposed"]
        if waiting and ep["approved"]:
            status.append(f"{n} more {'session' if n == 1 else 'sessions'} proposed",
                          style="bold yellow")
        elif waiting:
            status.append(f"plan ready: {scan.plural(n, 'session')}", style="bold yellow")
        elif e["kind"] == "READY":
            status.append("epic finished", style="bold green")
        elif e["report"] == "held":
            status.append("waiting on sessions")
        else:
            status.append(e["kind"].lower())
        status.append(f" {ago(e['quiet'])}", style="red" if e["stalled"] else "")
        if e["queue"]:
            status.append(f" ⏳ {e['queue']['label']}", style="cyan")
        elif e["engine"]:
            status.append(f" ⏭ {e['engine']['label']}", style="cyan")
        out = self.two_lines("[epic] " + (e["title"] or ""), width) + [status]
        if waiting:
            out.append(Text("p read & approve in its chat", no_wrap=True,
                            overflow="ellipsis", style="bold yellow"))
            out.append(Text("they start only once you approve" if ep["approved"]
                            else "nothing starts until you approve",
                            no_wrap=True, overflow="ellipsis"))
        if row_refusal(self.m, "grant", e) is None:
            out.append(Text("R reset rounds", no_wrap=True, overflow="ellipsis",
                            style="yellow"))
        if not counts["total"]:
            out.append(Text("no sessions proposed yet", no_wrap=True,
                            overflow="ellipsis", style="dim"))
        stage = ep["stage"]
        if stage["id"] not in ("assessing", "planning", "plan"):
            line = Text(stage["head"], no_wrap=True, overflow="ellipsis", style="bold")
            # The user's own step outlives the progress on a narrow card.
            if stage["progress"] and (stage["who"] != "you"
                                      or cell_len(stage["text"]) <= width):
                line.append(f" · {stage['progress']}")
            if stage["next"]:
                line.append(" · ")
                line.append(stage["next"],
                            style="bold yellow" if stage["who"] == "you" else None)
            out.append(line)
        rollup = self.epic_rollup(counts, waiting)
        if rollup.plain:
            out.append(rollup)
        limit = 0 if e["section"] == "done" else EPIC_LINES
        rank = {state: i for i, state in enumerate(EPIC_ORDER)}
        kids = ep["children"]
        first = set(sorted(range(len(kids)),
                           key=lambda i: (rank.get(kids[i]["state"], len(rank)), i))[:limit])
        repo = e["key"].split("!")[0]
        for i, c in enumerate(kids):
            if i not in first:
                continue
            out.append(self.epic_line(c, repo, width))
            text = ""
            if c["state"] == "needs":
                text = ": ".join(x for x in (c["why"], c["note"]) if x)
            elif c["state"] == "failed":
                text = c["error"] or ""
            if text:
                out += [Text("   ") + line for line in self.two_lines(text, width - 3)]
        hidden = [c for i, c in enumerate(kids) if i not in first]
        if hidden:
            lead = f"+{len(hidden)} more: " if first else \
                f"{scan.plural(len(hidden), 'session')}: "
            out.append(Text(lead + epic_tally(hidden), no_wrap=True,
                            overflow="ellipsis", style="dim"))
        if row_refusal(self.m, "ack", e) is None:
            out.append(Text("x ack · closing the issue is yours", no_wrap=True,
                            overflow="ellipsis", style="yellow"))
        if e["note"] and not waiting:
            out += self.two_lines(e["note"], width, "dim")
        return out

    def epic_rollup(self, counts, waiting):
        """The epic's rollup line: its progress, then what needs you, failed, runs,
        waits or is proposed. Empty while the plan alone waits for approval."""
        c = counts
        out = Text(no_wrap=True, overflow="ellipsis")
        if not c["total"] or (waiting and c["total"] == c["proposed"]):
            return out
        if c["total"] == c["proposed"]:
            parts = [(f"{c['proposed']} proposed so far", "")]
        else:
            parts = [(f"{c['merged'] + c['done']}/{c['total'] - c['gone']} done", "bold")]
            if c["needs"]:
                parts.append((f"{c['needs']} {'needs you' if c['needs'] == 1 else 'need you'}",
                              "bold red"))
            if c["failed"]:
                parts.append((f"{c['failed']} failed", "bold red"))
            if c["running"]:
                parts.append((f"{c['running']} running", ""))
            if c["queued"] + c["starting"]:
                parts.append((f"{c['queued'] + c['starting']} queued", ""))
            if c["hold"]:
                parts.append((f"{c['hold']} on hold", ""))
            if c["proposed"]:
                parts.append((f"{c['proposed']} proposed", ""))
            if c["approved"]:
                parts.append((f"{c['approved']} approved", ""))
            if c["gone"]:
                parts.append((f"{c['gone']} gone", ""))
        for i, (text, style) in enumerate(parts):
            if i:
                out.append(" · ")
            out.append(text, style=style)
        return out

    def epic_line(self, c, repo, width):
        """One session's line: mark, repo and ref, title, word and CI. Cut in the
        design's order: the title, then the repo name (shortened, then dropped), then
        the CI glyph. The ref and the word stay."""
        state = c["state"]
        glyph, style = EPIC_MARK.get(state, ("–", "dim"))
        if state == "running":
            glyph = AGENT_GLYPH.get(c["agent"], ("◐", ""))[0]
        quiet = state in ("merged", "done", "gone")
        label = c["label"] or ""
        cut = next((i for i, ch in enumerate(label) if ch in "#!"), len(label))
        ref = label[cut:]
        repo_name = "" if c["repo"] == repo else \
            (label[:cut] if label else c["repo"].split("/", 1)[-1])
        name_style = "dim" if quiet or not label else "bold"
        if state == "gone":
            name_style += " strike"
        if state in ("running", "starting") and c["queue"]:
            word = c["queue"]["label"]
        elif state == "running":
            word = (c["kind"] or "").lower()
        else:
            word = EPIC_WORD.get(state, "")
        mark = glyph + " " * (2 - cell_len(glyph)) + " "
        ci = c["checks"] if c["tracked"] and c["checks"] in CI_GLYPH \
            and c["checks"] != "none" else None

        def right_of(with_ci):
            right = Text(no_wrap=True, overflow="ellipsis")
            if word:
                right.append(word, style="dim" if quiet else style)
            if with_ci:
                g, st = CI_GLYPH[ci]
                right.append(f"{' ' if word else ''}{g}", style=st)
            return right

        def head_of(name):
            head = Text(no_wrap=True, overflow="ellipsis")
            head.append(mark, style=style)
            if name:
                head.append(name, style=name_style)
            if ref:
                head.append(ref, style=name_style)
            if name or ref:
                head.append(" ")
            return head

        title = c["title"] or ""
        right = right_of(ci is not None)
        head = head_of(repo_name)

        def room():
            return width - cell_len(head.plain) - cell_len(right.plain) - 1

        if label:
            if room() < 4:
                title = ""
            if cell_len(head.plain) + cell_len(right.plain) > width:
                space = width - cell_len(head_of("").plain) - cell_len(right.plain)
                name = Text(repo_name)
                name.truncate(max(space, 0), overflow="ellipsis")
                head = head_of(name.plain if space >= 2 else "")
            if cell_len(head.plain) + cell_len(right.plain) > width and ci is not None:
                right = right_of(False)
        elif repo_name and room() < 12:
            # Unkeyed, the repo name is the only name: it goes before the title is cut.
            head = head_of("")
        line = head
        if title and room() >= 1:
            t = Text(title, style="dim" if quiet or label else "")
            t.truncate(room(), overflow="ellipsis")
            line.append_text(t)
            # The title's gap fills the card; without one, the head's space is the gap.
            line.append(" " * max(1, width - cell_len(line.plain) - cell_len(right.plain)))
        line.append_text(right)
        return line

    def review_lines(self, rv):
        """A drafted review's verdict under its status: one line per layer (a plain
        PR's only line), at most three, then the rest counted."""
        out = []
        for layer in rv["layers"][:3]:
            glyph, word, style = VERDICT_MARK[layer["event"]]
            line = Text(no_wrap=True, overflow="ellipsis")
            if len(rv["layers"]) > 1:
                line.append(f"#{layer['pr']} ")
            line.append(f"{glyph} {word}", style=style)
            if layer["comments"]:
                line.append(f" · {scan.plural(layer['comments'], 'comment')}")
            if layer["stale"]:
                line.append(" · moved", style="yellow")
            out.append(line)
        if len(rv["layers"]) > 3:
            out.append(Text(f"+{len(rv['layers']) - 3} more layers", no_wrap=True,
                            overflow="ellipsis", style="dim"))
        return out

    def card(self, e, color, body):
        sel = e["key"] == self.sel_key
        # A stack's card shows its bottom PR and the layers above: #2022 +8.
        layers = e.get("stack") or 0
        name = short(e["key"]) + (f" +{layers - 1}" if layers > 1 else "")
        closed = e.get("closed")
        struck = bool(closed) and not closed["layer"]
        return Panel(Group(*body),
                     title=Text(name, style="bold strike" if struck else "bold"),
                     title_align="left", box=box.HEAVY if sel else box.ROUNDED,
                     border_style=f"bold {color}" if sel else color,
                     style="bold" if sel else "none", padding=(0, 1),
                     expand=True)

    def pick_tree(self, groups, limit):
        """Pick next as a tree by repo. A collapsed repo is its header alone,
        with a summary of what it holds."""
        rows = [e for _, grp in groups for _, e in grp]
        nw = len(str(len(rows)))
        rw = max((len(pick_ref(e["key"])) for e in rows), default=0)
        kw = max((len(e["pick_kind"]) for e in rows), default=0)
        width = self.console.width
        lines = []   # (Text, key, is a repo header, is an open repo's header)
        for slug, grp in groups:
            is_open = slug in self.expanded
            hdr = repo_key(slug)
            lines.append((self.repo_line(slug, grp, is_open, hdr == self.sel_key,
                                         width), hdr, True, is_open))
            if is_open:
                for pos, (i, e) in enumerate(grp):
                    lines.append((self.pick_line(i + 1, e, pos == len(grp) - 1,
                                                 nw, rw, kw, width),
                                  e["key"], False, False))
        # Scroll only once the selection falls below the window. An open
        # header is aimed past itself, so its first row is on screen with it.
        sel = next((p for p, line in enumerate(lines)
                    if line[1] == self.sel_key), None)
        aim = sel + 1 if sel is not None and lines[sel][3] else sel
        start = aim - limit + 1 if aim is not None and aim >= limit else 0
        end = min(start + limit, len(lines))
        if start and not lines[start][2]:
            # Never open mid-repo: the repo's header takes the top row.
            head = max(p for p in range(start) if lines[p][2])
            shown = [head] + list(range(start + 1, end))
        else:
            shown = list(range(start, end))
        if len(shown) > 1 and lines[shown[-1]][3] and shown[-1] != sel:
            shown.pop()   # an open header with none of its rows under it
        out = [lines[p][0] for p in shown]
        # Hidden rows: each item, and each collapsed repo's header (it stands
        # for the rows under it). An open header is not counted: its rows are.
        hidden = sum(1 for p, line in enumerate(lines)
                     if p not in shown and not (line[2] and line[3]))
        if hidden:
            out.append(Text(f"+{hidden} more (↑/↓ to scroll)", style="dim"))
        return Group(Text(f"⚪ Pick next ({len(rows)})", style="bold"), *out)

    def repo_line(self, slug, grp, is_open, sel, width):
        line = Text()
        line.append("▶ " if sel else "  ")
        line.append("▾ " if is_open else "▸ ")
        line.append(slug.rsplit("/", 1)[-1], style="bold")
        line.append(f"  {len(grp)}", style="dim")
        if not is_open:
            kinds = collections.Counter(e["pick_kind"] for _, e in grp)
            line.append("  " + " · ".join(f"{n} {k}" for k, n in kinds.items()),
                        style="dim")
        line.truncate(width - 1, overflow="ellipsis")
        if sel:
            line.stylize("reverse")
        return line

    def pick_line(self, n, e, last, nw, rw, kw, width):
        sel = e["key"] == self.sel_key
        mark = pick_mark(e)
        # Marker, connector, number, ref and kind keep fixed columns; the
        # title takes the middle, cut by cell width so wide glyphs fit.
        fixed = 2 + 3 + nw + 2 + rw + 2
        room = max(1, width - 1 - fixed - 2 - kw - (mark.cell_len + 2 if mark else 0))
        title = Text(e["title"] or "")
        title.truncate(room, overflow="ellipsis", pad=True)
        line = Text()
        line.append("▶ " if sel else "  ")
        line.append("└─ " if last else "├─ ", style="dim")
        line.append(f"{n:>{nw}}  ", style="dim")
        line.append(f"{pick_ref(e['key']):<{rw}}  ", style="bold")
        line.append(title)
        line.append("  ")
        line.append(e["pick_kind"].ljust(kw), style="dim")
        if mark:
            line.append("  ")
            line.append(mark)
        if sel:
            line.stylize("reverse")
        return line

    def notes(self, rows):
        t = Text(" notes: ", style="dim")
        for e in rows:
            t.append(f"{e['kind'].lower()} {short(e['key'])}  ", style="dim")
        return t

    def activity(self, now):
        tb = Table(title="Activity", title_justify="left", title_style="bold dim",
                   box=None, expand=True, show_header=False, pad_edge=False)
        tb.add_column(no_wrap=True, style="dim")
        tb.add_column(no_wrap=True)
        tb.add_column(no_wrap=True, style="bold")
        tb.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        rows = activity_rows(self.m)
        if not rows:
            tb.add_row("", Text("no events yet", style="dim"), "", "")
        for r in rows:
            style = {"report": "magenta", "spawn": "cyan", "cleanup": "green",
                     "capped": "red"}.get(r["kind"], "")
            tb.add_row(time.strftime("%H:%M", time.localtime(r["at"])),
                       Text(r["kind"], style=style), r["key"], r["detail"])
        return tb

    def footer(self, data, now):
        msg, at = self.flash
        t = Text()
        if self.confirm and now < self.confirm[2]:
            t.append(f" {self.confirm[3]} ", style="bold black on yellow")
            t.append("\n")
        elif msg and now - at < 6:
            t.append(f" {msg}", style="bold cyan")
            t.append("\n")
        # The row's own decisions first, then what works everywhere.
        sel = next((e for rows in data.values() for e in rows
                    if e["key"] == self.sel_key), None)
        kind = sel["kind"] if sel else None
        items = (self.m.state or {}).get("items") or {}
        tracked = sel and sel["key"] in items
        repo = self.sel_repo()
        acts = {a["id"] for a in row_actions(self.m, sel)} if sel else set()
        keys = []
        if repo:
            keys.append(("spc", "fold" if repo in self.expanded else "open"))
        elif self.sel_key in self.repo_of:
            keys.append(("spc", "fold"))
        keys += [("g/n", "go/no")] if kind == "PROPOSE" else []
        if "grant" in acts:
            keys.append(("R", "reset rounds"))
        if "rereview" in acts:
            keys.append(("e", "re-review"))
        if "rebase" in acts:
            keys.append(("b", "rebase"))
        if "ack" in acts:
            keys.append(("x", "ack"))
        if "draft" in acts:
            keys.append(("p", "read & publish"))
        if "plan" in acts:
            keys.append(("p", "epic chat"))
        if tracked:
            keys.append(("z", "detach"))
            if kind not in ("MERGED", "RESTACK"):
                keys.append(("del/⌫", "remove"))
        if acts & {"hold", "unhold"}:
            keys.append(("d", "resume" if "unhold" in acts else "hold"))
        if not repo:
            keys += [("v", "orchestrator" if sel and sel.get("epic") else "agent"),
                     ("t", "shell"), ("o", "browser")]
        keys += [("i", "investigate"), ("a", "prompter"),
                 ("r", "refresh"),
                 ("D", "hide done" if self.show_done else
                  f"show done (+{self.hidden_done} hidden)" if self.hidden_done
                  else "show done"),
                 ("C", "open all" if self.any_collapsed() else "fold all"),
                 ("P", "pause"), ("q", "quit")]
        for k, what in keys:
            t.append(f" {k}", style="bold")
            t.append(f" {what} ", style="dim")
        return t

    # -- actions

    def selected(self):
        data, _ = self.m.build()
        for section in data.values():
            for e in section:
                if e["key"] == self.sel_key:
                    return e
        return None

    def sel_repo(self):
        """The slug of the selected pick repo's header, else None."""
        if self.sel_key and self.sel_key.startswith(REPO_PREFIX):
            return self.sel_key[len(REPO_PREFIX):]
        return None

    def any_collapsed(self):
        return any(slug not in self.expanded for slug in self.repos)

    def toggle_all(self):
        """C: expand every repo if any is collapsed, else collapse them all."""
        if self.any_collapsed():
            self.expanded.update(self.repos)
        else:
            self.expanded.clear()

    def move(self, d):
        if not self.selectable:
            return
        try:
            i = self.selectable.index(self.sel_key)
        except ValueError:
            i = 0
        self.sel_key = self.selectable[max(0, min(len(self.selectable) - 1,
                                                  i + d))]

    def jump(self, d):
        """h/l: the first card of the previous or next non-empty column, or of
        the pick list past the last column."""
        cur = next((i for i, g in enumerate(self.groups) if self.sel_key in g),
                   None)
        if cur is None:
            return
        i = cur + d
        while 0 <= i < len(self.groups) and not self.groups[i]:
            i += d
        if 0 <= i < len(self.groups):
            self.sel_key = self.groups[i][0]

    def tree_step(self, d):
        """h/l on the pick tree act like a file tree: l opens a repo, then steps
        into it; h closes it, or from a row closes its repo and goes to the
        header. A collapsed header passes h on to the board."""
        repo = self.sel_repo()
        if d > 0:
            if repo is None:
                return
            if repo not in self.expanded:
                self.expanded.add(repo)
            else:
                # repo_of, not the last frame's pick list: a fast `ll` lands
                # here before the render that shows the repo's rows.
                self.sel_key = next((k for k, h in self.repo_of.items()
                                     if h == self.sel_key), self.sel_key)
        elif repo is not None and repo not in self.expanded:
            self.jump(-1)
        elif repo is None:
            self.expanded.discard(split_key(self.sel_key)[0])
            self.sel_key = self.repo_of[self.sel_key]
        else:
            self.expanded.discard(repo)

    def ask(self, action, key, prompt):
        """Second press of the same key within CONFIRM_SECS confirms."""
        now = time.time()
        c = self.confirm
        if c and c[0] == action and c[1] == key and now < c[2]:
            self.confirm = None
            return True
        self.confirm = (action, key, now + CONFIRM_SECS, prompt)
        return False

    def report(self, res):
        """Show an action's outcome in the footer, when it has one."""
        if res.message:
            self.say(res.message)

    def row_action(self, aid, e, live, term):
        """A row key: refused with its message, or run once a second press
        confirms it. Past wind-down, go opens the kitchen alert instead."""
        refused = row_refusal(self.m, aid, e)
        if refused:
            self.say(refused)
            return
        prompt = row_confirm(self.m, aid, e)
        if prompt and not self.ask(ROW_KEYS[aid], e["key"], prompt):
            return
        res = perform(self.m, aid, e, suspend=lambda cmd: term.suspend(
            live, cmd, cwd=e["path"]))
        if res.kitchen:
            self.hold_alert(e["key"], e["title"], res)
        else:
            self.report(res)

    def hold_alert(self, key, title, res):
        """Open the held-start alert for res, keeping the holds it shows: the
        second press confirms those and no others."""
        self.alert = (key, title, time.time() + KITCHEN_SECS, res.message,
                      res.holds)

    def handle(self, key, live, term):
        if self.reading:
            return self.read_key(key)
        if self.alert:
            opened = self.alert[2] - KITCHEN_SECS
            if key == "g" and time.time() - opened < KITCHEN_GRACE:
                return True
            # Only g gets through the alert; anything else (q too) cancels.
            k, title, _, _, shown = self.alert
            self.alert = None
            if key == "g":
                res = go_request(self.m, k, confirmed=shown)
                # A hold that came up since the alert is asked again, not sent.
                if res.kitchen:
                    self.hold_alert(k, title, res)
                else:
                    self.report(res)
            else:
                self.say("start cancelled")
            return True
        e = self.selected()
        repo = self.sel_repo()
        if key in ("q", "\x03"):
            return False
        if key in ("j", "\x1b[B"):
            self.move(1)
        elif key in ("k", "\x1b[A"):
            self.move(-1)
        elif key in ("h", "\x1b[D", "l", "\x1b[C") and (
                repo or self.sel_key in self.repo_of):
            self.tree_step(1 if key in ("l", "\x1b[C") else -1)
        elif key in ("h", "\x1b[D"):
            self.jump(-1)
        elif key in ("l", "\x1b[C"):
            self.jump(1)
        elif key in ("\x1b[5~",):
            self.move(-10)
        elif key in ("\x1b[6~",):
            self.move(10)
        elif key == "r":
            self.m.kick_everything()
            self.say("refreshing from GitHub…")
        elif key == "D":
            self.show_done = not self.show_done
        elif key == "C":
            self.toggle_all()
        elif key == "P":
            paused = bool((self.m.state or {}).get("paused"))
            verb = "resume" if paused else "pause"
            if self.ask("P", "", f"press P again to {verb} octopilot"):
                self.report(set_paused(verb))
        elif key == "a":
            self.report(open_prompter())
        elif key == "i":
            self.investigate(live, term)
        elif key in (" ", "\r", "\n") and repo:
            if repo in self.expanded:
                self.expanded.discard(repo)
            else:
                self.expanded.add(repo)
        elif key == " " and self.sel_key in self.repo_of:
            # Collapse the item's repo and put the cursor on its header.
            self.expanded.discard(split_key(self.sel_key)[0])
            self.sel_key = self.repo_of[self.sel_key]
        elif not e:
            # A repo header has no row, so the row keys have nothing to act on.
            if repo and key in ("v", "t", "o", "p", "g", "n", "R", "e", "b", "x", "z",
                                "d", "\x1b[3~"):
                self.say("select a row, not a repo header")
            return True
        elif key == "d":
            it = tracked_item(self.m, e["key"])
            self.row_action("unhold" if held_by_you(it) else "hold",
                            e, live, term)
        elif key == "p" and row_refusal(self.m, "draft", e) is None:
            self.open_reader(e)
        elif key == "p" and row_refusal(self.m, "plan", e) is None:
            self.row_action("plan", e, live, term)
        elif key == "p":
            self.open_reader(e)
        elif key in KEY_ROW:
            self.row_action(KEY_ROW[key], e, live, term)
        return True

    def investigate(self, live, term):
        """/investigate [--read-only] <repo> <question>, typed here and
        queued."""
        repo = term.read_line(live, "Investigate -- repo (owner/repo or name): ")
        question = repo and term.read_line(live, "Question: ")
        if not (repo and question):
            self.say("investigation cancelled")
            return
        ro = term.read_line(live, "Read-only (a report, no commits or PR)? "
                            "[y/N] ")
        read_only = ro.lower() in ("y", "yes")
        res = investigate_request(self.m, repo, question, read_only)
        if res.kitchen:
            held = " · ".join(res.message.splitlines())
            ok = term.read_line(live, f"{held} -- start it anyway? [y/N] ")
            if ok.lower() not in ("y", "yes"):
                self.say("investigation not started (held)")
                return
            res = investigate_request(self.m, repo, question, read_only,
                                      confirmed=res.holds)
            if res.kitchen:
                held = " · ".join(res.message.splitlines())
                self.say(f"investigation not started (held again: {held})")
                return
        self.report(res)


# --------------------------------------------------------------- terminal

def split_keys(data):
    out, i = [], 0
    while i < len(data):
        if data[i] == "\x1b" and i + 1 < len(data) and data[i + 1] in "[O":
            j = i + 2
            while j < len(data) and not (data[j].isalpha() or data[j] == "~"):
                j += 1
            out.append(data[i:j + 1])
            i = j + 1
        else:
            out.append(data[i])
            i += 1
    return out


class Terminal:
    """cbreak stdin for single-key input, restorable around child programs."""

    def __init__(self):
        self.fd = sys.stdin.fileno()
        self.saved = termios.tcgetattr(self.fd)

    def __enter__(self):
        tty.setcbreak(self.fd)
        return self

    def __exit__(self, *a):
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

    def keys(self, timeout):
        """Keys typed since the last call. One read can carry several
        (fast typing, key repeat), so it is split into single characters
        and whole escape sequences."""
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return []
        data = os.read(self.fd, 64).decode(errors="ignore")
        return [KEY_ALIASES.get(k, k) for k in split_keys(data)]

    def read_line(self, live, prompt):
        """One line typed by the user, with the dashboard paused around it.
        Empty on Ctrl-C or Ctrl-D, which callers treat as cancel."""
        live.stop()
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
        try:
            return input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            return ""
        finally:
            tty.setcbreak(self.fd)
            live.start(refresh=True)

    def suspend(self, live, cmd, cwd=None):
        live.stop()
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
        try:
            subprocess.run(cmd, cwd=cwd)
        except OSError as e:
            print(f"failed: {e}")
            time.sleep(2)
        finally:
            tty.setcbreak(self.fd)
            live.start(refresh=True)


# ---------------------------------------------------------------- headless

def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", file=sys.stderr, flush=True)


def kick_mtime():
    try:
        return os.stat(KICK_FILE).st_mtime
    except OSError:
        return 0


def write_json_atomic(path, doc):
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(doc, fh)
    os.replace(tmp, path)


def stable(node):
    """The view without its clock-relative fields, for the change check."""
    if isinstance(node, dict):
        return {k: stable(v) for k, v in node.items()
                if k not in VIEW_VOLATILE}
    if isinstance(node, list):
        return [stable(v) for v in node]
    return node


def headless(model):
    """dashboard.sh --headless: the TUI's loops with no screen, and the view
    written to view.json for the herdr-app mods."""
    # A plain list, not an Event: a signal handler that takes a lock the
    # interrupted thread holds would wedge the daemon.
    stopping = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda signum, _frame: stopping.append(signum))
    model.poll_files()
    model.log_engine = log
    model.start()
    log(f"headless dashboard: writing {VIEW_FILE}")
    kick_seen = kick_mtime()
    last_sig, last_write, last_err = None, 0, None
    while not stopping:
        try:
            model.poll_files()
            mtime = kick_mtime()
            if mtime != kick_seen:
                # A refresh action: skip the GitHub loop's debounce.
                kick_seen = mtime
                model.urgent.set()
                model.kick_everything()
            view = view_for(model)
            sig = json.dumps(stable(view), sort_keys=True)
            if sig != last_sig or time.time() - last_write >= VIEW_EVERY:
                write_json_atomic(VIEW_FILE, view)
                last_sig, last_write = sig, time.time()
        except Exception as e:
            # Once per distinct error, not once a second while it lasts.
            if repr(e) != last_err:
                last_err = repr(e)
                log(f"view failed: {last_err}")
        # Half a second: a refresh action starts its scan within a second.
        time.sleep(0.5)
    log("headless dashboard: stopped")
    return 0


# ------------------------------------------------------------------- main

class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        # --action always answers with one JSON line, usage errors included.
        if any(a == "--action" or a.startswith("--action=") for a in sys.argv):
            print(json.dumps({"ok": False, "message": message}))
            sys.exit(0)
        super().error(message)


def main():
    ap = ArgParser(
        description="Octopilot live dashboard (run it through dashboard.sh).")
    ap.add_argument("--once", action="store_true",
                    help="one frame on stdout, for checking the layout")
    ap.add_argument("--refresh", action="store_true",
                    help="with --once: refresh GitHub first")
    ap.add_argument("--headless", action="store_true",
                    help="run the loops and write view.json, no screen")
    ap.add_argument("--action", metavar="ID",
                    help="run one action and print its result as JSON")
    ap.add_argument("key", nargs="?",
                    help="with --action: the row it acts on")
    ap.add_argument("--arg", action="append", default=[], metavar="NAME=VALUE",
                    help="with --action: an argument")
    opts = ap.parse_args()
    backend = Hosts()
    model = Model(backend)

    if opts.action:
        args = {}
        for pair in opts.arg:
            name, _, value = pair.partition("=")
            args[name] = value
        try:
            model.poll_files()
            # Only the row actions and the prompter need the live agents.
            if opts.action in ROW_IDS or opts.action in ("prompter", "remove_warning"):
                model.live = backend.live()
                model.sessions = backend.sessions()
            res = run_action(model, opts.action, opts.key, args)
            out = {"ok": res.ok, "message": res.message}
            if res.kitchen:
                out["kitchen"] = True
                out["holds"] = list(res.holds)
        except Exception as e:
            out = {"ok": False, "message": f"{type(e).__name__}: {e}"}
        print(json.dumps(out))
        return 0

    if opts.headless:
        return headless(model)

    if opts.once:
        # One frame on stdout, for checking the layout without a TTY.
        if opts.refresh:
            model.refresh_snapshot(force=True)
        model.poll_files()
        model.live = backend.live()
        model.sessions = backend.sessions()
        width = int(os.environ.get("COLUMNS", "160"))
        height = int(os.environ.get("LINES", "50"))
        console = Console(width=width, height=height, force_terminal=True)
        console.print(Dashboard(model, console).render())
        return 0

    if not sys.stdin.isatty():
        print("dashboard needs a terminal (or pass --once)", file=sys.stderr)
        return 1

    console = Console()
    dash = Dashboard(model, console)
    model.poll_files()
    model.start()
    with Terminal() as term, Live(dash.render(), console=console, screen=True,
                                  auto_refresh=False) as live:
        last_draw = 0
        while True:
            quit_ = False
            for k in term.keys(0.25):
                if not dash.handle(k, live, term):
                    quit_ = True
                    break
                model.changed.set()
            if quit_:
                break
            model.poll_files()
            now = time.time()
            if model.changed.is_set() or now - last_draw >= 1:
                model.changed.clear()
                live.update(dash.render(), refresh=True)
                last_draw = now
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
