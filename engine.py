"""Rules for which snapshot rows are still worth acting on.

A row is computed from the state at one scan. Actions taken after it (a
cleanup, a feedback mark, a decline) can make it stale, so the executor asks
`revalidate_row` before acting on each row. revalidate_row is pure (no I/O, no
imports from scan); deliver_pending does its I/O through scan.

Rows must come from the tick's saved scan, not from snapshot()'s copy: a
forward re-key (issue key -> PR key) is not mapped by prev_keys, so an issue
row cannot be followed to the PR it became.
"""
import copy
import json
import re
import time
from collections import namedtuple
from dataclasses import dataclass, field, replace
from typing import Callable

import epic
import naming

# Row kinds the executor acts on, and the action each one becomes. None of them
# starts a session: each acts on a session that is already there (send_item and
# reboot refuse when it is not). They still wait for a slot and for a pause (_slot).
PLANNED = {"MERGED": "cleanup", "RESTACK": "restack", "REVIEW": "review",
           "BOOTING": "boot", "FEEDBACK": "feedback", "REBASE": "rebase"}

Action = namedtuple("Action", "kind key data")

# Rows built from a tracked item. GONE is left out: its item was just dropped.
TRACKED = {"BLOCKED", "BOOTING", "CAPPED", "CLOSED", "DONE", "FEEDBACK", "HOLD",
           "MERGED", "PUBLISH", "PUSHED", "READY", "REBASE", "RESTACK", "REVIEW", "STALLED",
           "UNKNOWN", "WORKING"}

# The queued sends that take a rebase slot: a rebase a user asked for, and a restack.
REBASE_REASONS = ("rebase", "restack")


def locate_item(state, key):
    """(key, item) of the item tracked under `key` or a key it was re-keyed
    from, else (None, None)."""
    items = state.get("items", {})
    if key in items:
        return key, items[key]
    for k, it in items.items():
        if key in (it.get("prev_keys") or []):
            return k, it
    return None, None


def find_item(state, key):
    """The item tracked under `key`, or under a key it was re-keyed from."""
    return locate_item(state, key)[1]


def layer_keys(state):
    """Keys of the stack layers above each item's bottom."""
    out = set()
    for k, it in state.get("items", {}).items():
        slug = k.split("#")[0]
        out.update(f"{slug}#{layer['pr']}" for layer in it.get("stack") or [])
    return out


def revalidate_row(row, state):
    """True when the snapshot `row` still holds against `state`."""
    kind, key = row["kind"], row["key"]
    fields = row.get("fields", {})
    # A carried row (scan's read_at mark) is the card's last row, from before GitHub
    # refused the reads: nothing is done on it, and it is not an error either.
    if "read_at" in fields:
        return False
    it = find_item(state, key)
    if kind in TRACKED and it is None:
        return False
    # A held card is not the engine's to act on, whatever the row said when it
    # was built: a hold that landed after the scan wins the race.
    if kind in ("REVIEW", "BOOTING", "FEEDBACK", "REBASE"):
        import scan
        if scan.hold_of(it):
            return False
    # A restack leaves the old key in handled_merges and keeps the item's
    # stack, so the merge check has to come before the stack check.
    if kind in ("MERGED", "RESTACK") and key in state.get("handled_merges", []):
        return False
    if kind == "RESTACK":
        return bool(it.get("stack"))
    if kind == "REVIEW":
        if it.get("phase") == "booting":
            return False
        # A re-request reboot() already acted on has run its cycle: its
        # mark-reviewed sets reviewed_sha to this same head, so the check below
        # would keep the row.
        head = fields.get("head")
        if head and (it.get("rerequest_head") or "").startswith(head):
            return False
        # mark-reviewed since the row was built changes reviewed_sha. Comparing
        # head would drop a fresh re-request, whose head equals reviewed_sha.
        # Rows without the field (or empty) are kept.
        built = fields.get("reviewed")
        now = (it.get("reviewed_sha") or "none")[:7]
        return not built or built == now
    if kind == "BOOTING":
        return it.get("phase") == "booting"
    if kind == "REBASE":
        # Built for a head that a rebase prompt already covers: nothing to send.
        head = fields.get("head")
        return it.get("mode") == "fix" and not (
            head and ((it.get("rebase") or {}).get("head") or "").startswith(head))
    if kind == "FEEDBACK":
        # Same watermark as scan.layer_since: a layer's own, else the item's.
        pr = fields.get("pr")
        seen = (it.get("layer_seen") or {}).get(str(pr)) if pr else None
        seen = seen or it.get("feedback_seen")
        return fields.get("since", "") > (seen or "")
    if kind == "PROPOSE":
        return (it is None and key not in state.get("declined", [])
                and key not in layer_keys(state))
    return True


def plan_rows(rows, state):
    """The actions for the rows still valid against `state`, in row order.

    Every kind not in PLANNED is left to the user, CAPPED included. A pause
    does not change the plan: the actions that wake an agent wait for a slot
    when they run (_slot).
    At most one action per key.
    """
    out = []
    seen = set()
    # Restacks go first: a restack prompt (the one carrying RESTACK_FROM) takes
    # a rebase slot before the REBASE rows do. A stable sort.
    rows = sorted(rows, key=lambda r: r["kind"] != "RESTACK")
    for row in rows:
        kind, key = row["kind"], row["key"]
        if kind not in PLANNED or key in seen:
            continue
        fields = row.get("fields", {})
        # Comment-mode items get their follow-up from the review, so their
        # FEEDBACK row is skipped rather than asserted: an assert would crash
        # the tick, and vanishes under python -O.
        if kind == "FEEDBACK" and fields.get("mode") == "comment":
            continue
        if not revalidate_row(row, state):
            continue
        if kind == "BOOTING":
            data = {"template": fields.get("template"), "prev": fields.get("PREV")}
        elif kind == "FEEDBACK":
            data = {"since": fields.get("since"), "pr": fields.get("pr"),
                    "branch": fields.get("branch")}
        elif kind == "REBASE":
            data = {"head": fields.get("head")}
        else:
            data = {}
        seen.add(key)
        out.append(Action(PLANNED[kind], key, data))
    return out


# Outcomes kept on a pending send's `error`: a blocked entry is logged once.
BLOCKED = "agent blocked"
FAILED = "send failed"

# No action starts this long after the act phase began. Invariant: budget + the
# slowest action (a review, 750s: /clear 120, idle 90, pr_detail 60, 2 fetches,
# 3 git calls of 60, send 120) + the scan < the dashboard's 1200s tick timeout.
ACT_BUDGET_SECS = 240
# git's wait for a worktree's status in the engine: a large repo can take longer
# than the dashboard's few seconds, and a refusal on that is a false one.
GIT_TIMEOUT = 30

# The engine's own git fetch limit: long enough for a big first fetch.
FETCH_TIMEOUT = 90

# A queued prompt older than this is stale: the world it was written for moved.
QUEUE_MAX_AGE_SECS = 24 * 3600

# Failed tries after which a queued send is dropped and the item told.
MAX_TRIES = 5

# A once-guard of an auto-started review is kept this long unseen (not requested, not
# tracked), so a failed search or a detach cannot restart it on the next good scan.
AUTO_GUARD_SECS = 24 * 3600

# A refused automatic go is tried again after these waits; the last one holds.
AUTO_RETRY_WAITS = (600, 1200, 1800)
# At AUTO_VERSION an auto_reviews guard means a started or hand-settled review; older
# guards are checked once by _heal_auto_guards.
AUTO_VERSION = 2


@dataclass
class Ctx:
    """One run of the executor. `sent_keys` holds the identities (sessions) of
    the items already sent to or queued for in this run, so each item gets at
    most one prompt per run."""
    dry_run: bool
    sent_keys: set
    log: Callable
    rows: list
    deadline: float = None          # clock() reading past which nothing starts
    clock: Callable = time.monotonic
    # The live agents (scan.all_live) read when the run began: a silent rebase ages out.
    live: dict = field(default_factory=dict)
    # The agent (its key) whose request this run handles, and the refusals and
    # holds to keep on its card once the request is done (see _handle).
    by: str = None
    told: list = field(default_factory=list)
    # The identities given a slot in this run (_slot), so one agent is counted once.
    woken: set = field(default_factory=set)
    # (key, kind) of the actions and sends that found no slot in this run.
    waited: list = field(default_factory=list)
    # The slots the queued requests and sends take before any row action.
    reserve: int = 0
    # The untracked sessions of this machine, from the snapshot.
    untracked: list = field(default_factory=list)
    # The GitHub record of the last scan while its reads are refused (scan's
    # state["github"]): no automatic start on a rate limit.
    github: dict = None


def _over_budget(ctx):
    return ctx.deadline is not None and ctx.clock() >= ctx.deadline


def _identity(state, key):
    """What names one item across re-keys: its session, else its current key."""
    it = find_item(state, key)
    if it is None:
        return key
    if it.get("session"):
        return it["session"]
    return next(k for k, v in state.get("items", {}).items() if v is it)


def queue_send(state, key, template, subs, reason, mark=None, user=False):
    """Queue a prompt for `key`, replacing a queued one for the same item and reason,
    except messages: each is the user's own words. `mark` is applied once it has gone out.
    `user` marks a prompt the user asked for, which answers the card's need."""
    ident = _identity(state, key)
    sends = [p for p in state.get("pending_sends", [])
             if not (reason != "message" and p.get("reason") == reason
                     and _identity(state, p["key"]) == ident)]
    entry = {"key": key, "template": template, "subs": subs,
             "at": int(time.time()), "tries": 0, "error": None,
             "reason": reason}
    if mark:
        entry["mark"] = mark
    if user:
        entry["user"] = True
    sends.append(entry)
    state["pending_sends"] = sends


def _failed_try(state, ctx, entry, key, out):
    """Count a failed try. After MAX_TRIES the entry is dropped, so it cannot
    hold the item's queue for good, and the item says why (logged once)."""
    entry["tries"] += 1
    if entry["tries"] < MAX_TRIES:
        return
    state["pending_sends"] = [p for p in state["pending_sends"] if p is not entry]
    if entry["reason"] == "epic-news":
        # Not queued again until a new line arrives (epic.add_news).
        find_item(state, key)["epic"]["news_held"] = True
    ctx.log("send-dropped", key, template=entry["template"], tries=entry["tries"])
    _note(state, ctx, key, "engine_error", "engine-error",
          f"{entry['reason']} dropped: {entry['template']} failed "
          f"{entry['tries']} times", action=entry["reason"])
    out.append(f"{key}: dropped after {entry['tries']} tries")


def _stale(entry, it):
    """Why a queued prompt no longer holds for its item, or None. The queue can
    outlive the state it was written for (a review that ran, feedback marked)."""
    import scan
    reason = entry["reason"]
    # Another prompt went out since (a tell, feedback, a fresh review): it woke the session.
    if reason == "resume" and int(it.get("sent_at") or 0) > entry["at"]:
        return "the session got another prompt since"
    # A rebase or the epic news is rendered when it goes out: it never ages.
    if reason not in ("rebase", "restack", "epic-news") \
            and time.time() - entry["at"] > QUEUE_MAX_AGE_SECS:
        return "older than a day"
    # The news waits while its epic is held; it is queued again once the hold lifts.
    if reason == "epic-news" and scan.hold_of(it):
        return "the epic is held"
    if reason == "publish" and not it.get("review_draft"):
        return "no draft to publish"
    if reason == "boot":
        if it.get("phase") != "booting":
            return "item is no longer booting"
        if int(it.get("review_rounds", 0)) >= scan.MAX_REVIEW_ROUNDS:
            return "review cap reached"
    if reason == "feedback" and (entry.get("mark") or {}).get("op") == "feedback":
        mark = entry["mark"]
        if mark["since"] <= (scan.layer_since(it, mark.get("pr")) or ""):
            return "feedback already handled"
    return None


def rebases_running(state, rows, live):
    """The keys of the items with a rebase running: its prompt went out, no report
    came after it, and it is neither STALLED nor silent (scan.rebase_aged_out), so
    a rebase that never reports cannot hold a slot for good."""
    import scan
    stalled = {r["key"] for r in rows if r["kind"] == "STALLED"}
    now = time.time()
    out = set()
    for k, it in state.get("items", {}).items():
        rebase = it.get("rebase")
        if not rebase:
            continue
        if (it.get("last_report") or {}).get("at", 0) > rebase["at"]:
            continue
        if stalled & {k, *(it.get("prev_keys") or [])}:
            continue
        if scan.rebase_aged_out(it, live.get(it.get("session"), {}).get("state"), now):
            continue
        out.add(k)
    return out


BUSY_STATES = ("running", "waiting")
# Orchestrator-driven items never report back: their prompt holds a slot this long.
SENT_GRACE_SECS = 90


def agent_busy(entry):
    """Whether a live agent holds a slot: it is running or asking. An hc error maps
    to waiting, but an errored agent holds none."""
    return entry.get("state") in BUSY_STATES and entry.get("status") != "error"


def busy_items(state, rows, live, now=None):
    """The keys of the items holding a slot: the agent is running or asking, or a
    prompt is still open (sent_at, else added) and unanswered. A held item holds
    one only while its agent is busy."""
    import scan
    stalled = {r["key"] for r in rows if r["kind"] == "STALLED"}
    now = time.time() if now is None else now
    out = set()
    for k, it in state.get("items", {}).items():
        entry = live.get(it.get("session")) or {}
        if agent_busy(entry):
            out.add(k)
            continue
        if entry.get("status") == "error" or scan.hold_of(it):
            continue
        sent = max(int(it.get("sent_at") or 0), int(it.get("added") or 0))
        if not sent:
            continue
        if it.get("driver") != "agent":
            if now - sent < SENT_GRACE_SECS:
                out.add(k)
            continue
        if (it.get("last_report") or {}).get("at", 0) > sent:
            continue
        if stalled & {k, *(it.get("prev_keys") or [])}:
            continue
        seen = max(sent, int(it.get("last_seen") or 0))
        if now - seen >= scan.AGENT_STALL_MIN * 60:
            continue
        out.add(k)
    return out


def slots_in_use(state, snap, live, now=None):
    """The slots taken in a snapshot: the busy items, plus the untracked sessions
    of this machine whose agent is running or asking."""
    untracked = [s for s in snap.get("untracked_sessions") or []
                 if agent_busy(live.get(s) or {})]
    return len(busy_items(state, snap.get("rows") or [], live, now)) + len(untracked)


def slots_in_epics(state, snap, live, now=None):
    """The busy items of slots_in_use that are sessions of an epic. An orchestrator
    is a card of its own, so it is not counted."""
    items = state.get("items") or {}
    return sum(1 for k in busy_items(state, snap.get("rows") or [], live, now)
               if epic.parent_of(state, items.get(k))[0] is not None)


# The requests that start or re-review a session: they wait for a slot in the inbox.
SLOT_VERBS = ("go", "epic", "investigate", "investigate-read-only", "re-review")


def _wake_block(state, ctx, key=None, reserve=0):
    """Why a send that wakes an agent must wait -> "paused", "cap", or None. With
    `key`, an item already at work passes even while paused. `reserve` slots are
    kept free."""
    import scan
    if key is not None:
        if _identity(state, key) in ctx.woken:
            return None
        if locate_item(state, key)[0] in busy_items(state, ctx.rows, ctx.live):
            return None
    if state.get("paused"):
        return "paused"
    taken = {_identity(state, k) for k in busy_items(state, ctx.rows, ctx.live)}
    taken |= ctx.woken
    taken |= {s for s in ctx.untracked if agent_busy(ctx.live.get(s) or {})}
    if scan.MAX_ACTIVE - len(taken) - reserve <= 0:
        return "cap"
    return None


def _slot(state, ctx, key, reserve=0):
    """Why the send to `key` must wait (_wake_block), or None; a send that goes
    ahead takes its slot for this run. `reserve` slots are left free."""
    why = _wake_block(state, ctx, key, reserve)
    if why is None:
        ctx.woken.add(_identity(state, key))
    return why


def _wait_label(why):
    import scan
    return "paused" if why == "paused" else f"max {scan.MAX_ACTIVE}"


def _wait(ctx, key, kind, why):
    """Note that `kind` for `key` waits for a slot, so the next tick keeps its place
    -> the outcome line."""
    ctx.waited.append((key, kind))
    return f"{key}: {kind} waits for a slot ({_wait_label(why)})"


def _slot_key(req, state, ctx):
    """The item a re-review wakes (its tracked key), or None: a go or an
    investigation takes a new slot."""
    if req.verb != "re-review":
        return None
    key, err = resolve_target(req.args[0], state, ctx.rows)
    return None if err else (_tracked(state, key) or key)


def _starts_now(req, state, ctx):
    """Whether a go, an investigation or a re-review would go ahead once it has a
    slot: it is not refused, nor held (see _verdict)."""
    if req.verb not in SLOT_VERBS:
        return False
    if req.by and agent_refusal(req, state, req.by):
        return False
    return _verdict(req, state, ctx) == "start"


def _waits_for_cap(req, state, ctx):
    """Whether a request that takes a slot waits for one at the cap. Refusals and
    holds come first, as they need no slot; a go or an investigation confirmed over
    the cap starts anyway."""
    if not _starts_now(req, state, ctx) or (req.over_cap and req.verb != "re-review"):
        return False
    return _wake_block(state, ctx, _slot_key(req, state, ctx)) == "cap"


def _inbox_asks(state, ctx):
    """The inbox's requests that would start and take a slot: each one takes a slot
    before any queued send. A re-review of an item at work takes none."""
    busy = busy_items(state, ctx.rows, ctx.live)
    asks = 0
    for m in state.get("inbox") or []:
        # An auto go is the lowest priority: it waits behind every slot, so it reserves none.
        if not m["text"].startswith("REQUEST ") or m.get("auto"):
            continue
        req = _request_of(m)
        if _starts_now(req, state, ctx):
            key = _slot_key(req, state, ctx)
            if key is None or key not in busy:
                asks += 1
    return asks


def _reserved_slots(state, ctx):
    """The slots the inbox (_inbox_asks) and the queued sends to idle items take
    before any row action; rebase-only sends count no further than the free rebase
    slots."""
    import scan
    busy = busy_items(state, ctx.rows, ctx.live)
    idle = [p for p in state.get("pending_sends", [])
            if scan.resolve_key(state, p["key"]) not in busy]
    other = {_identity(state, p["key"]) for p in idle
             if p["reason"] not in REBASE_REASONS}
    rebase = {_identity(state, p["key"]) for p in idle
              if p["reason"] in REBASE_REASONS} - other
    free = max(0, _rebase_slots(state, ctx))
    return _inbox_asks(state, ctx) + len(other) + min(len(rebase), free)


# Actions that take no slot of their own: a cleanup takes none, and a restack's
# prompt is a queued send (it waits in pending_sends, not in state["waiting"]).
NO_SLOT_KINDS = ("cleanup", "restack")


def _senior_first(plan, state):
    """The plan in the order its actions get a slot: cleanups and restacks first (a
    cleanup takes none; a restack needs a rebase slot before the REBASE rows), then
    the rows waiting longest (their `since` in state["waiting"])."""
    now = int(time.time())
    waiting = state.get("waiting") or {}
    return sorted(plan, key=lambda a: (a.kind not in NO_SLOT_KINDS,
                                       (waiting.get(a.key) or {}).get("since", now)))


def _record_waiting(ctx, left):
    """Keep in state["waiting"] what waited for a slot, and the actions the budget
    cut (`left`), so the next tick ranks the oldest first. An entry keeps the tick it
    began waiting at. Saved only when it changed."""
    import scan
    now = int(time.time())
    pairs = [*ctx.waited, *((a.key, a.kind) for a in left
                            if a.kind not in NO_SLOT_KINDS)]
    with scan.locked():
        state = scan.load()
        old = state.get("waiting") or {}
        new = {}
        for key, kind in pairs:
            if key not in new:
                new[key] = {"kind": kind,
                            "since": (old.get(key) or {}).get("since", now)}
        if new == old:
            return
        state["waiting"] = new
        scan.save(state)


def _rebase_slots(state, ctx):
    """The rebase slots not taken by a running rebase."""
    import scan
    return scan.REBASE_MAX_CONCURRENT - len(rebases_running(state, ctx.rows, ctx.live))


def _rebase_queued(state, k):
    """Whether a rebase or restack prompt is queued for the item `k` names. A
    re-keyed stack's queued restack is found by its session."""
    ident = _identity(state, k)
    return any(p["reason"] in REBASE_REASONS and _identity(state, p["key"]) == ident
               for p in state.get("pending_sends", []))


def deliver_pending(ctx, reserve=0):
    """Try each queued send once, in queue order, one per item per run; `reserve`
    slots are left for the inbox. Returns one outcome line per entry tried. Each
    entry takes the state lock itself, so the caller must not hold it."""
    # Imported late: scan will import engine for the tick.
    import scan
    out = []
    refs = [(p["key"], p["reason"], p["at"])
            for p in scan.load().get("pending_sends", [])]
    for i, (key, reason, at) in enumerate(refs):
        if _over_budget(ctx):
            out.append(f"budget spent: {len(refs) - i} queued send(s) left "
                       "for the next tick")
            break
        with scan.locked():
            state = scan.load()
            entry = next((p for p in state.get("pending_sends", [])
                          if (p["key"], p["reason"], p["at"]) == (key, reason, at)),
                         None)
            if entry is None:
                continue
            # The item may have been re-keyed since queueing: the executor
            # uses the item's current key and identity.
            resolved = scan.resolve_key(state, key)
            ident = _identity(state, key)
            if ident in ctx.sent_keys:
                continue
            # send_item exits on an unknown item, so check before sending.
            if resolved not in state.get("items", {}):
                if ctx.dry_run:
                    out.append(f"{key}: would drop, item gone")
                    continue
                state["pending_sends"] = [p for p in state["pending_sends"]
                                          if p is not entry]
                scan.save(state)
                ctx.log("send-dropped", key, template=entry["template"])
                out.append(f"{key}: dropped, item gone")
                continue
            why = _stale(entry, state["items"][resolved])
            if why:
                if ctx.dry_run:
                    out.append(f"{key}: would drop, {why}")
                    continue
                state["pending_sends"] = [p for p in state["pending_sends"]
                                          if p is not entry]
                scan.save(state)
                ctx.log("send-dropped", key, template=entry["template"], why=why)
                if why == "older than a day":
                    # A one-shot prompt was lost, not made moot: say so.
                    _note(state, ctx, resolved, "engine_error", "engine-error",
                          f"{reason} dropped: {entry['template']} {why}",
                          action=reason)
                    scan.save(state)
                out.append(f"{key}: dropped, {why}")
                continue
            # A rebase waits for a free slot: it is not dropped, and no try counts.
            if reason in REBASE_REASONS and _rebase_slots(state, ctx) <= 0:
                out.append(f"{key}: {entry['template']} waits for a rebase slot")
                continue
            why = _slot(state, ctx, resolved, reserve)
            if why:
                # Not _wait: a queued send is no row and keeps no place in state["waiting"].
                out.append(f"{resolved}: {entry['template']} waits for a slot "
                           f"({_wait_label(why)})")
                continue
            ctx.sent_keys.add(ident)
            if ctx.dry_run:
                out.append(f"{key}: would send {entry['template']}")
                continue
            # A crash here must not wedge the queue: the entry counts as a
            # failed try and the next entry still goes out.
            try:
                text = scan.render_for(state, entry["template"], entry["subs"])
                code = scan.send_item(state, resolved, text)
            except (Exception, SystemExit) as exc:
                # Nothing went out, so the item's slot for this run is free.
                ctx.sent_keys.discard(ident)
                entry["error"] = f"{FAILED}: {type(exc).__name__}: {exc}"
                out.append(f"{key}: failed, try {entry['tries'] + 1}")
                _failed_try(state, ctx, entry, resolved, out)
                scan.save(state)
                continue
            if code == 0:
                _clear_notes(state["items"][resolved])
                _mark_instructions_sent(state["items"][resolved], text)
                if entry.get("mark"):
                    _apply_mark(state, resolved, entry["mark"])
                state["pending_sends"] = [p for p in state["pending_sends"]
                                          if p is not entry]
                out.append(f"{key}: sent")
            elif code == 4:
                if entry["error"] != BLOCKED:
                    _note(state, ctx, resolved, "engine_wait", "send-waiting",
                          f"waiting: {entry['template']}, the agent is on an "
                          "approval or question")
                entry["error"] = BLOCKED
                out.append(f"{key}: blocked, kept for retry")
            else:
                entry["error"] = FAILED
                out.append(f"{key}: failed, try {entry['tries'] + 1}")
                _failed_try(state, ctx, entry, resolved, out)
            scan.save(state)
    return out


# ------------------------------------------------------------------ executor
#
# Each step takes the state lock on its own and re-reads the state: a reboot,
# a checkout or a send in between is slow, and another writer may move the
# item meanwhile. Nothing here merges or pushes.

def _apply_mark(state, key, mark):
    """The state change a prompt stood for, made once the prompt has gone out:
    a review counted (mark_reviewed), a feedback watermark moved, or a rebase stamped."""
    import scan
    if mark["op"] == "reviewed":
        return scan.mark_reviewed(state, key, mark["sha"])
    if mark["op"] == "rebase":
        find_item(state, key)["rebase"] = {"at": int(time.time()),
                                           "by": mark.get("by"),
                                           "head": mark.get("head")}
        return None
    if mark["op"] == "publishing":
        draft = (find_item(state, key) or {}).get("review_draft")
        if draft:
            draft["publishing"] = int(time.time())
        return None
    if mark["op"] == "epic-news":
        # The orchestrator's report after this is its answer to the news (epic.owned_caps).
        rec = find_item(state, key)["epic"]
        rec.update(news=[], news_sent_at=int(time.time()))
        return None
    return scan.mark_feedback(state, key, mark["since"], mark["pr"])


def _note(state, ctx, key, field, event, msg, **fields):
    """Keep `msg` on the item under `field`, where the card shows it, and log
    `event` only when the message is new for that item, so a stuck item logs
    once rather than every tick. Caller holds the lock and saves."""
    it = find_item(state, key)
    if it is not None:
        if it.get(field) == msg:
            return
        it[field] = msg
        if field == "engine_error":
            it["last_note"] = msg
            it["engine_error_action"] = fields.get("action")
            it["engine_error_at"] = int(time.time())
    ctx.log(event, key, msg=msg, **fields)


def _record(ctx, key, field, event, msg, **fields):
    """_note on its own: takes the lock, loads and saves."""
    import scan
    with scan.locked():
        state = scan.load()
        _note(state, ctx, key, field, event, msg, **fields)
        scan.save(state)


def _fail(ctx, key, action, error):
    """An action that could not be done: the reason goes on the item."""
    _record(ctx, key, "engine_error", "engine-error",
            f"{action} failed: {error}", action=action)
    return f"{key}: {action} failed: {error}"


def _mark_instructions_sent(it, text):
    """The user's words went out with the item's first prompt: later prompts leave
    them out. Only a prompt that carries them counts, so a tell or a rebase does not."""
    import scan
    if it.get("instructions") and scan.quote(it["instructions"]) in text:
        it["instructions_sent"] = int(time.time())


def _clear_notes(it):
    """A prompt went out: the item's failure and wait notes no longer hold."""
    if it.get("engine_error") and it.get("last_note") == it["engine_error"]:
        it.pop("last_note")
    it.pop("engine_error", None)
    it.pop("engine_error_action", None)
    it.pop("engine_error_at", None)
    it.pop("engine_wait", None)


def _send_in(state, ctx, key, template, subs, reason, mark=None, rendered=None, user=False):
    """Send `template` to the item under `key`, or queue it when it cannot go
    out now: its agent is busy on an approval (exit 4, logged once as waiting),
    the send failed (logged as an error), or the item already got a prompt this
    run. `rendered` is the prompt if the caller already rendered it, `user` as in
    queue_send. Caller holds the lock and passes the state it loaded."""
    import scan
    k = scan.resolve_key(state, key)
    it = find_item(state, k)
    if it is None:
        return f"{key}: not tracked, nothing sent"
    ident = _identity(state, k)
    if ident in ctx.sent_keys:
        queue_send(state, key, template, subs, reason, mark, user)
        scan.save(state)
        return f"{k}: {template} queued, sent next run"
    ctx.sent_keys.add(ident)
    try:
        text = rendered if rendered is not None \
            else scan.render_for(state, template, dict(subs))
        code = scan.send_item(state, k, text)
    except (Exception, SystemExit) as exc:
        # Nothing went out: queue it and free the item's slot for this run.
        ctx.sent_keys.discard(ident)
        queue_send(state, key, template, subs, reason, mark, user)
        _note(state, ctx, k, "engine_error", "engine-error",
              f"{reason} failed: {type(exc).__name__}: {exc}", action=reason)
        scan.save(state)
        return f"{k}: queued {template}, send raised"
    if code != 0:
        queue_send(state, key, template, subs, reason, mark, user)
        if code == 4:
            _note(state, ctx, k, "engine_wait", "send-waiting",
                  f"waiting: {template}, the agent is on an approval or question")
        else:
            _note(state, ctx, k, "engine_error", "engine-error",
                  f"{reason} failed: the send to the agent failed", action=reason)
        scan.save(state)
        return f"{k}: queued {template}, kept for retry"
    # A fresh prompt supersedes a queued one with the same reason, so that one
    # must not go out later as a stale duplicate.
    state["pending_sends"] = [p for p in state.get("pending_sends", [])
                              if not (reason != "message" and p.get("reason") == reason
                                      and _identity(state, p["key"]) == ident)]
    _clear_notes(it)
    _mark_instructions_sent(it, text)
    if mark:
        _apply_mark(state, k, mark)
    scan.save(state)
    return f"{k}: sent {template}"


def _send(ctx, key, template, subs, reason, mark=None):
    import scan
    with scan.locked():
        return _send_in(scan.load(), ctx, key, template, subs, reason, mark)


def _rebase_prompt(slug, base, key, it):
    """The prompt that rebases a fix PR onto its base: a stack's, else the PR's own."""
    if it.get("stack"):
        return "rebase-stack", {"REPO": slug, "BASE": base, "KEY": key}
    return "rebase", {"REPO": slug, "PR": it["pr"], "BRANCH": it["branch"],
                      "BASE": base}


def _send_rebase(ctx, key, template, subs, reason, by, head, queue, row=False):
    """Send a rebase or restack prompt under REBASE_MAX_CONCURRENT and a global slot;
    its mark stamps the head it covers. A row keeps the reserved slots free. Queued
    when `queue` is set, else left to the next tick."""
    import scan
    mark = {"op": "rebase", "by": by, "head": head}
    with scan.locked():
        state = scan.load()
        free = _rebase_slots(state, ctx)
        if not queue:
            free -= sum(1 for p in state.get("pending_sends", [])
                        if p["reason"] in REBASE_REASONS)
        if free > 0:
            why = _slot(state, ctx, key, ctx.reserve if row else 0)
            if why is None:
                return _send_in(state, ctx, key, template, subs, reason, mark)
            if not queue:
                return _wait(ctx, key, "rebase", why)
            queue_send(state, key, template, subs, reason, mark)
            scan.save(state)
            return f"{key}: {template} queued, waits for a slot ({_wait_label(why)})"
        cap = f"max {scan.REBASE_MAX_CONCURRENT}"
        if not queue:
            ctx.waited.append((key, "rebase"))
            return f"{key}: rebase waits for a slot ({cap})"
        queue_send(state, key, template, subs, reason, mark)
        scan.save(state)
        return f"{key}: {template} queued, waits for a rebase slot ({cap})"


def _rebase(ctx, key, data):
    """The engine's rebase of a fix PR that conflicts with or is behind its base."""
    import scan
    with scan.locked():
        state = scan.load()
        k, it = locate_item(state, key)
        if it is None or it.get("mode") != "fix":
            return f"{key}: not a tracked fix PR, nothing sent"
        if _identity(state, k) in ctx.sent_keys:
            return f"{k}: rebase deferred, the agent got a prompt this run"
        if k in rebases_running(state, ctx.rows, ctx.live) or _rebase_queued(state, k):
            return f"{k}: rebase deferred, a rebase is already running or queued"
        slug = scan.split_key(k)[0]
        base = scan.registry_base(state, slug, strict=False)
        template, subs = _rebase_prompt(slug, base, k, it)
    return _send_rebase(ctx, k, template, subs, "rebase", by="engine",
                        head=data.get("head"), queue=False, row=True)


def checkout_pr_head(wt, pr, branch):
    """Detach the worktree `wt` on the head of PR `pr`. -> (sha, note): sha is
    the head it now sits on, or None with the reason in note. The worktree is
    never moved over uncommitted changes."""
    import scan
    if not wt:
        return None, "no worktree for the item"
    code, _, err = scan.sh(["git", "-C", wt, "fetch", "origin", f"pull/{pr}/head"],
                           timeout=FETCH_TIMEOUT)
    if code != 0:
        # The PR's own ref can be missing (a fork); its branch may still be there.
        code, _, err = scan.sh(["git", "-C", wt, "fetch", "origin", branch],
                               timeout=FETCH_TIMEOUT)
    if code != 0:
        return None, f"fetch failed: {err}"
    _, sha, _ = scan.sh(["git", "-C", wt, "rev-parse", "FETCH_HEAD"])
    if not sha:
        return None, "no FETCH_HEAD"
    code, dirty, err = scan.sh(["git", "-C", wt, "status", "--porcelain"])
    if code != 0:
        return None, f"git status failed: {err}"
    if dirty:
        return None, "worktree has uncommitted changes"
    code, _, err = scan.sh(["git", "-C", wt, "checkout", "--detach", "FETCH_HEAD"])
    if code != 0:
        return None, f"checkout failed: {err}"
    return sha, ""


def _worktree(it):
    """The item's worktree, see scan.item_worktree."""
    import scan
    return scan.item_worktree(it)


def _cleanup(ctx, key):
    import scan
    with scan.locked():
        state = scan.load()
        item_key = scan.resolve_key(state, key)
        sess = state.get("items", {}).get(item_key, {}).get("session")
        r = scan.cleanup_item(state, item_key)
    if not r["ok"]:
        return _fail(ctx, key, "cleanup", r["error"])
    if r["discard_error"]:
        noun = scan.host_noun(scan.backend_for(sess), sess)
        _record(ctx, key, "engine_error", "engine-error",
                f"cleanup: removing the {noun} failed: {r['discard_error']}",
                action="cleanup")
    return f"{key}: cleaned up"


def _removal_block(state, item_key, rows, verb="remove"):
    """Why tracked item `item_key` cannot be removed without losing work, or None:
    unsaved files, unpushed commits, or an unreadable worktree (git waits GIT_TIMEOUT).
    `verb` names the request: Del, which forces a remove, is only named for it.
    Caller holds the lock."""
    import scan
    row = next((r for r in rows if r["key"] == item_key), {})
    if row.get("kind") in ("MERGED", "RESTACK"):
        return f"{row['kind']} rows are handled by the engine itself"
    dirty, unpushed, err = scan.worktree_unsaved(
        scan.item_worktree(state["items"][item_key]), row.get("head"),
        timeout=GIT_TIMEOUT)
    if err:
        return f"could not read its worktree: {err}"
    force = verb == "remove"
    if dirty:
        return (f"{scan.plural(len(dirty), 'uncommitted file')} in its "
                "worktree" + (" (Del forces it)" if force else ""))
    if unpushed:
        return (f"{scan.plural(unpushed, 'commit')} on no remote (push them"
                + (", or Del forces it)" if force else ")"))
    return None


def _remove(ctx, key, by=None, verb="remove"):
    """Remove the tracked item `key`'s session and worktree and untrack it, unless
    that loses work: uncommitted or untracked files, or commits on no remote. Del
    in the dashboard forces it. `by` names who asked, for the event log; `verb`
    is the request, as _removal_block words its refusal."""
    import scan
    with scan.locked():
        state = scan.load()
        item_key = _tracked(state, key)
        if item_key is None:
            return _refuse(ctx, "remove", key, "not tracked")
        why = _removal_block(state, item_key, _snapshot().get("rows", []), verb)
        if why:
            return _refuse(ctx, "remove", item_key, why)
        it = state["items"][item_key]
        sess = it.get("session")
        r = scan.cleanup_item(state, item_key, event="remove", by=by)
    if not r["ok"]:
        return _fail(ctx, item_key, "remove", r["error"])
    if r["discard_error"]:
        noun = scan.host_noun(scan.backend_for(sess), sess)
        _record(ctx, item_key, "engine_error", "engine-error",
                f"remove: removing the {noun} failed: {r['discard_error']}",
                action="remove")
    return f"{item_key}: removed"


def _restack(ctx, key):
    import scan
    with scan.locked():
        r = scan.restack_item(scan.load(), key)
    if not r["ok"]:
        return _fail(ctx, key, "restack", r["error"])
    return _send_rebase(ctx, r["new_key"], r["template"], r["subs"], "restack",
                        by="engine", head=None, queue=True, row=True)


def _review(ctx, key):
    import scan
    with scan.locked():
        state = scan.load()
        k = scan.resolve_key(state, key)
        it = state.get("items", {}).get(k)
        if it is None:
            return f"{key}: not tracked, nothing to review"
        rounds = int(it.get("review_rounds", 0))
        if rounds >= scan.MAX_REVIEW_ROUNDS:
            ctx.log("engine-skip", k, reason="review cap reached", rounds=rounds)
            return f"{k}: capped at {rounds}, skipped"
        # A prompt already went to this agent this run: a /clear now would wipe
        # it. The REVIEW row is still there next tick.
        if _identity(state, k) in ctx.sent_keys:
            return f"{k}: review deferred, the agent got a prompt this run"
        why = _slot(state, ctx, k, ctx.reserve)
        if why:
            return _wait(ctx, k, "review", why)
        code = scan.reboot(state, k)
    if code == 0:
        return _boot(ctx, k)
    if code == 3:
        return f"{k}: rebooting, not idle yet; booting next tick"
    if code == 4:
        msg = "waiting: reboot, the agent is on an approval or question"
        _record(ctx, k, "engine_wait", "send-waiting", msg)
        return f"{k}: {msg}"
    return _fail(ctx, k, "review", f"reboot exit {code}")


def _boot(ctx, key):
    import scan
    with scan.locked():
        state = scan.load()
        k = scan.resolve_key(state, key)
        it = state.get("items", {}).get(k)
        if it is None or it.get("phase") != "booting":
            return f"{key}: not booting, nothing sent"
        why = _slot(state, ctx, k, ctx.reserve)
        if why:
            return _wait(ctx, k, "boot", why)
        me = scan.whoami(state)
    slug = scan.split_key(k)[0]
    pr, branch = it.get("pr"), it.get("branch")
    # gh and git are slow: neither runs under the lock.
    d = scan.pr_detail(slug, pr) if pr else None
    if d is None:
        # GitHub did not answer: the boot waits for the next tick, and is no error.
        msg = "waiting: boot, GitHub did not answer"
        _record(ctx, k, "engine_wait", "send-waiting", msg)
        return f"{k}: {msg}"
    template, prev = scan.boot_template(it, d, me)
    head, note = checkout_pr_head(_worktree(it), pr, branch)
    if head is None:
        # Not sent: a review of a worktree that is not on the PR's head would
        # be a review of the wrong code. The row is still BOOTING next tick.
        return _fail(ctx, k, "boot", note)
    with scan.locked():
        state = scan.load()
        k = scan.resolve_key(state, k)
        if state.get("items", {}).get(k, {}).get("phase") != "booting":
            return f"{k}: no longer booting, nothing sent"
        base = scan.registry_base(state, slug, strict=False)
        subs = {"REPO": slug, "PR": pr, "BRANCH": branch, "BASE": base}
        if template == "re-review":
            subs["PREV"] = prev
        return _send_in(state, ctx, k, template, subs, "boot",
                        mark={"op": "reviewed", "sha": head})


def _feedback(ctx, key, data):
    import scan
    with scan.locked():
        state = scan.load()
        k = scan.resolve_key(state, key)
        it = state.get("items", {}).get(k)
        if it is None:
            return f"{key}: not tracked, nothing sent"
        slug = scan.split_key(k)[0]
        base = scan.registry_base(state, slug, strict=False)
        pr = data.get("pr")
        if pr:
            # A stack: the layer's PR and branch, with the stack's key.
            pr = int(pr)
            subs = {"REPO": slug, "PR": pr, "BRANCH": data["branch"],
                    "BASE": base, "KEY": k}
        else:
            pr = None
            subs = {"REPO": slug, "PR": it["pr"], "BRANCH": it["branch"],
                    "BASE": base}
        why = _slot(state, ctx, k, ctx.reserve)
        if why:
            return _wait(ctx, k, "feedback", why)
        mark = {"op": "feedback", "since": data["since"], "pr": pr}
        return _send_in(state, ctx, k, "address-feedback", subs, "feedback",
                        mark=mark)


def execute(action, ctx):
    """Act on one planned action -> one outcome line. An action that fails is
    recorded on its item and returned, never raised, so the next one still
    runs. Under dry_run it changes nothing."""
    if ctx.dry_run:
        return f"{action.key}: would {action.kind}"
    try:
        if action.kind == "cleanup":
            return _cleanup(ctx, action.key)
        if action.kind == "restack":
            return _restack(ctx, action.key)
        if action.kind == "review":
            return _review(ctx, action.key)
        if action.kind == "boot":
            return _boot(ctx, action.key)
        if action.kind == "feedback":
            return _feedback(ctx, action.key, action.data)
        if action.kind == "rebase":
            return _rebase(ctx, action.key, action.data)
        raise ValueError(f"no executor for {action.kind}")
    except (Exception, SystemExit) as exc:
        return _fail(ctx, action.key, action.kind,
                     f"{type(exc).__name__}: {exc}")


def _deliver_code():
    """Deliver the code-changes requests the dashboard queued, on each run:
    under the state lock, so each goes out once."""
    import scan
    with scan.locked():
        state = scan.load()
        if not state.get("code_pending"):
            return []
        sent, err = scan.send_code(state)
    return [f"{scan.CODE_AGENT}: {sent} request(s) delivered"
            + (f", still pending ({err})" if err else "")]


def _record_skip(cut):
    """Log `engine-skip` when the budget cut work, once per change of what was
    cut (like engine_plan): the dashboard runs the tick quiet."""
    import scan
    with scan.locked():
        state = scan.load()
        if cut == (state.get("engine_skip") or []):
            return
        state["engine_skip"] = cut
        scan.save(state)
    if cut:
        scan.log_event("engine-skip", "budget", reason="act budget spent",
                       left=", ".join(cut))


# A resumed claude writes what it lost as it starts: its transcript is read after this long.
RESUME_SETTLE_SECS = 60
# The rows of a session that may have been at work. The others are finished, wait for
# the user, or get a prompt from the engine anyway.
RESUME_KINDS = ("WORKING", "STALLED", "HOLD", "PUSHED")


def _resume_step(ctx):
    """Each session restore-sessions reopened (its `restored_at`) is checked once, when
    idle: one cut off at work (scan.cut_off) gets a queued `resume` prompt and its epic
    the news. A held item waits for its hold to lift. No lock is held while reading."""
    import scan
    if ctx.dry_run:
        return
    now = int(time.time())
    found = {}
    for k, it in scan.load().get("items", {}).items():
        since = it.get("restored_at")
        if not since:
            continue
        if now - since > QUEUE_MAX_AGE_SECS:
            found[k] = (since, None)
            continue
        if scan.hold_of(it) or now - since < RESUME_SETTLE_SECS:
            continue
        row = next((r for r in ctx.rows if r["key"] == k), None)
        entry = ctx.live.get(it.get("session")) or {}
        if row is None or entry.get("state") != "idle":
            continue
        why = None
        if row["kind"] in RESUME_KINDS and not (row.get("fields") or {}).get("asked") \
                and not it.get("review_draft"):
            try:
                why = scan.cut_off(entry.get("claude_session") or it.get("claude_session"),
                                   since)
            except Exception as exc:
                # A transcript that cannot be read must not stop the tick.
                ctx.log("cut-off-failed", k, error=f"{type(exc).__name__}: {exc}")
        found[k] = (since, why)
    if not found:
        return
    with scan.locked():
        state = scan.load()
        for k, (since, why) in found.items():
            it = state.get("items", {}).get(k)
            if it is None or it.get("restored_at") != since:
                continue
            it.pop("restored_at")
            if not why:
                continue
            queue_send(state, k, "resume", {"KEY": k}, "resume")
            ctx.log("cut-off", k, why=why)
            _, parent = epic.parent_of(state, it)
            if parent is not None:
                child = epic.child_for(parent["epic"], {k, *(it.get("prev_keys") or [])})
                if child:
                    epic.add_news(parent["epic"],
                                  f"`{child['id']}` (`{k}`) was cut off by a restart of "
                                  "Octopilot: it is told to continue")
        scan.save(state)


def run_rows(rows, mode, started, clock=time.monotonic):
    """Plan the tick's `rows` (scan's (kind, key, extra) tuples) and, in on
    mode, act on the plan. Plan mode logs what would happen, when the planned
    set changes, and changes nothing else. Starts no action once ACT_BUDGET_SECS
    past `started` (a clock() reading taken when the act phase began).
    Caller holds exec.lock, not the state lock. -> the outcome lines."""
    import scan
    state = scan.load()
    dict_rows = [{"kind": kind, "key": key,
                  "fields": scan.parse_extra(extra)["fields"]}
                 for kind, key, extra in sorted(rows, key=scan.row_order)]
    dry = mode == "plan"
    plan = plan_rows(dict_rows, state)
    snap = _snapshot()
    ctx = Ctx(dry_run=dry, sent_keys=set(), log=scan.log_event, rows=dict_rows,
              deadline=started + ACT_BUDGET_SECS, clock=clock, live=scan.all_live(),
              untracked=snap.get("untracked_sessions") or [],
              github=snap.get("github"))
    if dry:
        planned = [f"{a.key} {a.kind}" for a in plan]
        auto = _auto_candidate(state, ctx)
        if auto:
            planned.append(f"{auto['key']} auto-review")
        if planned != (state.get("engine_plan") or []):
            with scan.locked():
                state = scan.load()
                state["engine_plan"] = planned
                scan.save(state)
            for a in plan:
                scan.log_event("engine-plan", a.key, action=a.kind)
        return [f"{a.key}: would {a.kind}" for a in plan] \
            + ([f"{auto['key']}: would auto-review"] if auto else [])
    try:
        _resume_step(ctx)
    except Exception as exc:
        # Its stamps wait for the next tick: the rows must not wait with them.
        ctx.log("cut-off-failed", None, error=f"{type(exc).__name__}: {exc}")
    # Before the rows: a session merged in this tick is still known to the epic.
    _epic_step(ctx)
    state = scan.load()
    asks = _inbox_asks(state, ctx)
    ctx.reserve = _reserved_slots(state, ctx)
    plan = _senior_first(plan, state)
    lines = []
    cut = []
    left = []
    for i, action in enumerate(plan):
        if _over_budget(ctx):
            lines.append(f"budget spent: {len(plan) - i} action(s) left for the next tick")
            left = plan[i:]
            cut = [f"{a.key} {a.kind}" for a in left]
            break
        lines.append(execute(action, ctx))
    _epic_step(ctx)
    _epic_chat_step(ctx)
    delivered = deliver_pending(ctx, reserve=asks)
    if any(line.startswith("budget spent") for line in delivered):
        cut.append("queued sends")
    _record_skip(cut)
    _record_waiting(ctx, left)
    lines += delivered
    lines += _deliver_code()
    lines += _auto_reviews(ctx)
    return lines


# ------------------------------------------------------------------ auto-start
#
# A requested review starts by itself, at the lowest priority: one go a tick, only into
# a slot nothing waited for, and it stays a draft until the user publishes it.

def _auto_refused(ctx, key, reason, title, state=None):
    """An automatic go refused for a reason that may pass: no guard, a retry once its
    wait is up. The reason is logged when it changes. With a state, the caller saves
    it. -> the outcome line."""
    import scan
    if state is None:
        with scan.locked():
            state = scan.load()
            line = _auto_refused(ctx, key, reason, title, state)
            scan.save(state)
        return line
    now = int(time.time())
    retry = state.setdefault("auto_retry", {})
    old = retry.get(key) or {}
    tries = old.get("tries", 0) + 1
    wait = AUTO_RETRY_WAITS[min(tries, len(AUTO_RETRY_WAITS)) - 1]
    if old.get("why") != reason:
        ctx.log("go-refused", key, verb="go", reason=reason, title=title)
    retry[key] = {"at": now, "why": reason, "tries": tries, "next": now + wait}
    return f"go {key} refused: {reason}"


def _auto_settled(key, state=None):
    """Spend the once-guard of `key` without a start (given by hand, merged, closed or
    tracked): an automatic go must not queue it again. With a state, the caller saves it."""
    import scan
    if state is None:
        with scan.locked():
            state = scan.load()
            _auto_settled(key, state)
            scan.save(state)
        return
    state.setdefault("auto_reviews", {})[key] = int(time.time())


# Refusals that end a go for good: the PR is merged, closed or already tracked.
FINAL_REFUSALS = ("PR is merged", "PR is closed")


def _refused_for_a_pass(events_file, keys):
    """The keys whose last go event is a refusal that may pass (not FINAL_REFUSALS, not
    tracked) -> set. Read only: a log that is unreadable gives none."""
    last = {}
    try:
        with open(events_file) as fh:
            for line in fh:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                k = ev.get("key")
                if k not in keys:
                    continue
                if ev.get("kind") == "go":
                    last[k] = None
                elif ev.get("kind") == "go-refused" and ev.get("verb") == "go":
                    last[k] = ev.get("reason") or ""
    except OSError:
        return set()
    return {k for k, why in last.items() if why is not None and why not in FINAL_REFUSALS
            and not why.startswith("already tracked")}


def _heal_auto_guards(state, wanted):
    """Give back the guards a refused automatic go spent before AUTO_VERSION, on evidence
    only: the PR is requested, not tracked, and its last go event is a passable refusal.
    Caller holds the state lock."""
    import scan
    guard = state.get("auto_reviews") or {}
    suspects = {k for k in guard if k in wanted and _tracked(state, k) is None}
    for k in _refused_for_a_pass(scan.EVENTS_FILE, suspects):
        del guard[k]
    state["auto_version"] = AUTO_VERSION


def _drafting_auto(state, ctx):
    """How many auto-started reviews are drafting: their agent is busy, no draft kept."""
    n = 0
    for k in busy_items(state, ctx.rows, ctx.live):
        it = state["items"][k]
        if it.get("auto") and it.get("mode") == "comment" and not it.get("review_draft"):
            n += 1
    return n


def _retry_due(rec, now):
    """Whether a refused automatic go may be queued again: no record, or its wait is up."""
    return rec is None or now >= rec.get("next", 0)


def _rate_limited(ctx):
    """Whether GitHub refuses every read, so an automatic start would run on old rows.
    Not for another error: one repo that always fails would hold them all for good."""
    return (ctx.github or {}).get("why") == "rate-limit"


def _auto_candidate(state, ctx):
    """The requested review that may start by itself now -> its row, or None. Nothing
    starts while paused, past wind-down, after a wait or the budget, beside a queued
    auto start, with no slot beyond the reserved ones, or at the drafting limit."""
    import scan
    if not scan.AUTO_REVIEW or state.get("paused") or scan.wind_down() == "yes":
        return None
    if _rate_limited(ctx):
        return None
    if ctx.waited or _over_budget(ctx):
        return None
    if any(m.get("auto") for m in state.get("inbox") or []):
        return None
    if _wake_block(state, ctx, None, reserve=_reserved_slots(state, ctx)):
        return None
    if _drafting_auto(state, ctx) >= scan.AUTO_REVIEW_MAX_CONCURRENT:
        return None
    guard = state.get("auto_reviews") or {}
    retry = state.get("auto_retry") or {}
    now = time.time()
    for row in ctx.rows:
        fields = row["fields"]
        if row["kind"] == "PROPOSE" and fields.get("mode") == "comment" \
                and fields.get("requested") == "1" and row["key"] not in guard \
                and _retry_due(retry.get(row["key"]), now) and revalidate_row(row, state):
            return row
    return None


def _auto_reviews(ctx):
    """Queue at most one requested review as an auto go, refreshing the once-guards and
    pruning the retry records of the PRs no longer requested -> the outcome lines."""
    import scan
    with scan.locked():
        state = scan.load()
        wanted = {r["key"] for r in ctx.rows
                  if r["kind"] == "PROPOSE" and r["fields"].get("requested") == "1"}
        now = int(time.time())
        guard = state.get("auto_reviews") or {}
        changed = False
        if state.get("auto_version") != AUTO_VERSION and not _rate_limited(ctx):
            _heal_auto_guards(state, wanted)
            changed = True
        for k in list(guard):
            if k in wanted or find_item(state, k) is not None:
                # Restamped hourly, not every tick, to keep state.json quiet.
                if now - guard[k] > 3600:
                    guard[k] = now
                    changed = True
            elif now - guard[k] > AUTO_GUARD_SECS:
                del guard[k]
                changed = True
        retry = state.get("auto_retry") or {}
        for k in list(retry):
            if k not in wanted or k in guard or _tracked(state, k) is not None:
                del retry[k]
                changed = True
        row = _auto_candidate(state, ctx)
        if row is None:
            if changed:
                scan.save(state)
            return []
        key = row["key"]
        retrying = key in retry
        scan.to_inbox(state, f"REQUEST go {key}", auto=True)
    if not retrying:
        ctx.log("request", None, text=f"go {key}", auto=True)
    return [f"{key}: auto-review queued"]


# ------------------------------------------------------------------ epics
#
# An epic's orchestrator hears its sessions' news, and its approved sessions start
# through the inbox, as the user's own go would (epic.py holds the rules).

def _session_info(state, ctx, key, ekey):
    """What epic.sync reads of the item tracked under `key` (or a key it had), or None.
    An item another epic or no epic parents is not this session."""
    import scan
    k, it = locate_item(state, key)
    if it is None or it.get("parent") != ekey:
        return None
    kind = next((r["kind"] for r in ctx.rows if r["key"] == k), None)
    rep = scan.live_report(it, ctx.live)
    return {"key": k, "pr": it.get("pr"), "status": epic.status_of(kind, rep.get("state")),
            "at": rep.get("at"), "line": rep.get("msg") or ""}


def _inbox_has(state, ekey, key):
    """Whether the inbox still holds the start of session `key` of the epic `ekey`."""
    return any(m.get("epic") == ekey and m["text"].startswith("REQUEST ")
               and _request_of(m).args[0] == key for m in state.get("inbox") or [])


def _answered_keys(state, rows, live):
    """The keys of the items whose need the user has answered: their work waits for a
    slot (work_queue's user entries). Waiting rows answer nothing, so none are read."""
    return {q["key"] for q in work_queue(state, rows, live, "off") if q["user"]}


def _answered_ids(state, rec, answered):
    """The ids of the epic's started sessions whose item is in `answered` (_answered_keys)."""
    import scan
    return {c["id"] for c in rec["children"] if c["state"] == "started"
            and scan.resolve_key(state, c["key"]) in answered}


def _epic_step(ctx):
    """Each epic's step, under the lock: the news of its sessions, the news queued for
    its orchestrator, a start the inbox lost queued again, and the queued sessions
    released into the inbox up to EPIC_MAX_CHILDREN. A dry run, or no epic, changes
    nothing and takes no lock."""
    import scan
    if ctx.dry_run or not any(epic.is_epic(it)
                              for it in scan.load().get("items", {}).values()):
        return
    with scan.locked():
        state = scan.load()
        now = int(time.time())
        stamp = scan.wind_down_day()
        busy = busy_items(state, ctx.rows, ctx.live)
        answered = _answered_keys(state, ctx.rows, ctx.live)
        changed = False
        for ekey, it in list(state.get("items", {}).items()):
            if not epic.is_epic(it):
                continue
            rec = it["epic"]
            if epic.sync(rec, lambda key: _session_info(state, ctx, key, ekey),
                         state.get("handled_merges", []), now):
                changed = True
            for c in rec["children"]:
                if c["state"] == "starting" and not _inbox_has(state, ekey, c["key"]):
                    changed = True
                    c["lost"] = c.get("lost", 0) + 1
                    if c["lost"] >= 2:
                        c.update(state="failed", error="start lost twice", at=now)
                        epic.add_news(rec, f"start of `{c['id']}` failed: `start lost twice`")
                    else:
                        c.update(state="queued", at=now)
                        epic.add_news(rec, f"start of `{c['id']}` (`{c['key']}`) was lost: "
                                           "queued again")
            running = (ctx.live.get(it.get("session")) or {}).get("state") == "running"
            report = it.get("last_report") or {}
            owned = epic.owned_caps(it, report, now, bool(scan.hold_of(it)))
            st = epic.stage(rec, running, report, _answered_ids(state, rec, answered) | owned)
            old = rec.get("stage") or {}
            if old.get("text") != st["text"]:
                at = now if old.get("id") != st["id"] else old.get("at", now)
                rec["stage"] = dict(st, at=at)
                changed = True
            held = scan.hold_of(it)
            if rec["news"] and not held and not rec.get("news_held") and not any(
                    p["reason"] == "epic-news" and p["key"] == ekey
                    for p in state.get("pending_sends", [])):
                queue_send(state, ekey, "epic-news", {"KEY": ekey}, "epic-news",
                           mark={"op": "epic-news"})
                changed = True
            past = rec.get("past_wind_down") == stamp
            if held or state.get("paused") or (scan.wind_down() == "yes" and not past):
                continue
            working = sum(1 for c in rec["children"] if c["state"] == "starting" or (
                c["state"] == "started" and locate_item(state, c["key"])[0] in busy))
            for c in epic.releasable(rec, working, scan.EPIC_MAX_CHILDREN):
                text = f"REQUEST go {c['key']}" + (f" {CONFIRMED_PAST}" if past else "")
                c.update(state="starting", at=now)
                scan.to_inbox(state, text, epic=ekey)
                ctx.log("request", None, text=f"go {c['key']}", epic=ekey)
                changed = True
        if changed:
            scan.save(state)


# A plan the user was shown holds the epic's notices this long: the answer is in the chat.
PLAN_HOLD_SECS = 600
# A chat that failed to start is tried again after this long.
CHAT_RETRY_SECS = 300


def _epic_chat_step(ctx):
    """Each epic's notice for its own chat, once per key. No lock is held while a chat
    starts or a notice is sent, so a failure keeps the notice for the next step."""
    import scan
    if ctx.dry_run or not any(epic.is_epic(it)
                              for it in scan.load().get("items", {}).values()):
        return
    now = int(time.time())
    with scan.locked():
        state = scan.load()
        due = []
        answered = _answered_keys(state, ctx.rows, ctx.live)
        for ekey, it in state.get("items", {}).items():
            if not epic.is_epic(it) or scan.hold_of(it):
                continue
            rec = it["epic"]
            chat = epic.chat_of(rec)
            failed = chat.get("failed") or {}
            if failed and now - failed.get("at", 0) < CHAT_RETRY_SECS:
                continue
            shown = chat.get("shown") or {}
            if shown.get("rev") == epic.rev_of(rec) and now - shown.get("at", 0) < PLAN_HOLD_SECS:
                continue
            report = it.get("last_report") or {}
            owned = epic.owned_caps(it, report, now)
            found = epic.notice(rec, rec.get("stage"), report,
                                _answered_ids(state, rec, answered) | owned)
            if found and found[0] not in chat["noticed"]:
                due.append((ekey, found))
    for ekey, (nkey, text) in due:
        try:
            posted, typed = _post_epic_notice(ctx, ekey, text)
        except Exception as exc:
            ctx.log("epic-notice-failed", ekey, error=f"{type(exc).__name__}: {exc}")
            continue
        if posted:
            _record_epic_notice(ctx, ekey, nkey, text, typed)


def _post_epic_notice(ctx, ekey, text):
    """Start the epic's chat when it is missing, then type the text under hc into a chat
    idle at its prompt. A chat started now shows the state in its own turn, and herdr types
    nothing. -> (posted, typed); holds no lock."""
    import scan
    try:
        reply = scan.epic_chat_ensure(ekey)
    except Exception as exc:
        _chat_failed(ctx, ekey, f"{type(exc).__name__}: {exc}")
        return False, False
    if not reply["ok"]:
        _chat_failed(ctx, ekey, reply["error"])
        return False, False
    if reply["started"] or reply["backend"] != scan.HC.name:
        return True, False
    address = reply["target"][len(scan.HC.prefix):]
    if not _chat_ready(address):
        return False, False
    ok, _ = scan.HC.send(address, "[octopilot notice] " + text)
    return ok, ok


def _chat_ready(address):
    """Whether the chat's claude is at its prompt: hc says idle or done, and the foreground
    is not a shell. A booting, working or blocked chat is not."""
    import scan
    return scan.HC.status(address) in ("idle", "done") \
        and scan.terminal_state(address, int(time.time() * 1000)) == "busy"


def _chat_failed(ctx, ekey, error):
    """Keep a start's failure on the epic's chat record, so the next try waits
    CHAT_RETRY_SECS. The error is logged when it changes."""
    import scan
    with scan.locked():
        state = scan.load()
        it = state.get("items", {}).get(ekey)
        if not epic.is_epic(it):
            return
        chat = epic.chat_of(it["epic"])
        before = (chat.get("failed") or {}).get("error")
        chat["failed"] = {"at": int(time.time()), "error": error}
        scan.save(state)
    if error != before:
        ctx.log("epic-chat-failed", ekey, error=error)


def _record_epic_notice(ctx, ekey, nkey, text, typed):
    """Keep the notice's key (the last 20). A notice typed clears the plan shown, since the
    user is asked to read it again. The epic may have left the state meanwhile: then nothing."""
    import scan
    with scan.locked():
        state = scan.load()
        it = state.get("items", {}).get(ekey)
        if not epic.is_epic(it):
            return
        chat = epic.chat_of(it["epic"])
        chat["noticed"] = (chat["noticed"] + [nkey])[-20:]
        if typed:
            chat["shown"] = None
        scan.save(state)
    ctx.log("epic-notice", ekey, text=text)


def _settle_child(req, ctx, outcome):
    """A session's start the orchestrator queued has been taken: the session is started,
    queued again (the wind-down holds it), or failed with `outcome`, which the
    orchestrator hears of."""
    import scan
    with scan.locked():
        state = scan.load()
        it = find_item(state, scan.resolve_key(state, req.opts["epic"]))
        if not epic.is_epic(it):
            return
        rec = it["epic"]
        c = epic.child_for(rec, [req.args[0]])
        if c is None or c["state"] != "starting":
            return
        own = find_item(state, c["key"])
        if own is not None and own.get("parent") == req.opts["epic"]:
            c.update(state="started", lost=0)
        elif _held(req, state):
            c.update(state="queued", lost=0)
        else:
            c.update(state="failed", error=outcome)
            epic.add_news(rec, f"start of `{c['id']}` failed: `{outcome}`")
            ctx.log("start-failed", c["key"], id=c["id"], reason=outcome[:200])
        scan.save(state)


def _child_start(req, ctx):
    """A session's start queued by its orchestrator (_epic_step): do_go, then the
    session's state from the outcome (_settle_child). A raise is settled too. A start
    still in the inbox when the user holds or removes the epic does not spawn."""
    import scan
    ekey = req.opts["epic"]
    with scan.locked():
        state = scan.load()
        it = find_item(state, ekey)
        if not epic.is_epic(it):
            return _refuse(ctx, req.verb, req.args[0], "its epic is no longer tracked")
        if scan.hold_of(it):
            c = epic.child_for(it["epic"], [req.args[0]])
            if c is not None and c["state"] == "starting":
                c.update(state="queued", lost=0, at=int(time.time()))
                scan.save(state)
            return _hold(ctx, req.args[0], c["id"] if c else "", "the epic is held")
    try:
        line = do_go(req, ctx)
    except (Exception, SystemExit) as exc:
        _settle_child(req, ctx, f"{type(exc).__name__}: {exc}")
        raise
    _settle_child(req, ctx, line)
    return line


def _orchestrator_refusal(state, req, key, rec):
    """Why an epic's orchestrator may not make request `req`, or None: only /child,
    /start, tell and grant for its own sessions, and remove of its own key."""
    import scan
    if req.verb not in ("child", "start", "tell", "grant", "remove"):
        return "an epic's orchestrator may queue only /child, /start, tell and grant (its " \
            "own sessions) and remove (its own key)"
    if req.verb == "remove":
        return None if scan.resolve_key(state, req.args[0]) == key \
            else "remove takes only the orchestrator's own key"
    if req.verb == "tell":
        target = find_item(state, req.args[0])
        if target is None or target.get("parent") != key:
            return f"{req.args[0]} is not a session of this epic"
        return None
    if req.verb == "grant":
        # A stack layer's key names its stack, as do_grant resolves it.
        found = _tracked(state, req.args[0])
        target = state["items"].get(found) if found else None
        if target is None or target.get("parent") != key:
            return f"{req.args[0]} is not a session of this epic"
        if len(req.args) < 2:
            return "grant needs a reason: grant <key> -- <reason>"
        # Only a capped session: the grant lifts a cap, it does not cut a review short.
        return None if scan.is_capped(target) else f"{req.args[0]} is not at its round limit"
    # A repeat of a start under way is not refused: do_start answers it.
    if req.verb == "start" and _start_under_way(state, rec, *req.args):
        return None
    return _epic_refusal(state, req, rec)


def _canonical_issue(key):
    """owner/repo!N with N as a number (owner/repo!012 is owner/repo!12), or None when
    the key is not an issue key."""
    import scan
    parts = scan.key_parts(key)
    if parts is None or parts[2] != "issue":
        return None
    return scan.key(parts[0], parts[1], "issue")


def _epic_refusal(state, req, rec):
    """Why /child or /start is refused on the epic record `rec` now, or None. The
    record is checked on a copy: the answer is the one epic.propose or epic.bind gives."""
    import scan
    now = int(time.time())
    probe = copy.deepcopy(rec)
    if req.verb == "child":
        slug, err = _repo_for(state, req.args[0])
        if err:
            return err
        return epic.propose(probe, req.opts["name"], slug, req.opts["title"],
                            req.args[1], now)
    cid, token = req.args
    key = _canonical_issue(token)
    if key is None:
        return f"{token} is not an issue: a session starts on its sub-issue (owner/repo!N)"
    slug = scan.key_parts(key)[0]
    child = epic.child(rec, cid)
    if child is not None and child["repo"] != slug:
        return f"`{cid}` is in {child['repo']}, not {slug}"
    if slug not in state.get("registry", {}):
        return f"{slug} has no local clone under CLONE_ROOTS: clone it first"
    tracked = _tracked(state, key)
    if tracked:
        return f"already tracked as {tracked}"
    return epic.bind(probe, cid, key, now)


def do_child(req, ctx):
    """/child --name <id> --title "<title>" <owner/repo> <summary>: the orchestrator
    proposes one session of its epic. Nothing starts until the user approves it."""
    import scan
    if not req.by:
        return _refuse(ctx, req.verb, None, "only an epic's orchestrator proposes a session")
    with scan.locked():
        state = scan.load()
        key = scan.resolve_key(state, req.by)
        rec = state["items"][key]["epic"]
        why = _epic_refusal(state, req, rec)
        if why:
            return _refuse(ctx, req.verb, None, why)
        slug, _ = _repo_for(state, req.args[0])
        epic.propose(rec, req.opts["name"], slug, req.opts["title"], req.args[1],
                     int(time.time()))
        scan.save(state)
        ctx.log("child", key, id=req.opts["name"], repo=slug)
    return f"{key}: session `{req.opts['name']}` proposed in {slug}"


def _start_under_way(state, rec, cid, token):
    """The state of session `cid` when `token` is its sub-issue and the session is
    queued, starting or started, else None. Its item may have been re-keyed since."""
    key = _canonical_issue(token)
    c = epic.child(rec, cid)
    if key is None or c is None or c["state"] not in ("queued", "starting", "started"):
        return None
    return c["state"] if c["key"] == key or _tracked(state, key) == c["key"] else None


def do_start(req, ctx):
    """/start <id> <owner/repo!N>: the orchestrator queues an approved session's start on
    its sub-issue. The engine releases it into the inbox (_epic_step). A repeat of a start
    already under way is answered, not refused."""
    import scan
    if not req.by:
        return _refuse(ctx, req.verb, None, "only an epic's orchestrator starts a session")
    cid, token = req.args
    with scan.locked():
        state = scan.load()
        ekey = scan.resolve_key(state, req.by)
        rec = state["items"][ekey]["epic"]
        under_way = _start_under_way(state, rec, cid, token)
        if under_way:
            return f"{cid}: its start is already {under_way}"
        why = _epic_refusal(state, req, rec)
        if why:
            return _refuse(ctx, req.verb, token, why)
        key = _canonical_issue(token)
        epic.bind(rec, cid, key, int(time.time()))
        scan.save(state)
        ctx.log("start-queued", key, id=cid, epic=ekey)
    return f"{cid}: start of {key} queued"


def do_approve(req, ctx):
    """approve <epic> rev=<N>: the user approves the epic's proposed sessions, so the
    orchestrator may start them. N is the plan's revision the user read: a plan changed
    since (a session proposed) is refused, and read again. With the wind-down marker, the
    epic's starts pass this wind-down, until it ends."""
    import scan
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    with scan.locked():
        state = scan.load()
        it = find_item(state, key)
        if not epic.is_epic(it):
            return _refuse(ctx, req.verb, key, "not an epic")
        rec = it["epic"]
        rev = (req.opts or {}).get("rev")
        if rev is None:
            return _refuse(ctx, req.verb, key, "approve needs the plan's rev")
        if rev != epic.rev_of(rec):
            return _refuse(ctx, req.verb, key,
                           "the plan changed since you read it: read it again")
        if (req.opts or {}).get("chat") not in epic.own_keys(it, key):
            return _refuse(ctx, req.verb, key, "approve is given only in the epic's chat: "
                           "p on its card")
        shown = ((rec.get("chat") or {}).get("shown") or {}).get("rev")
        if shown != rev:
            return _refuse(ctx, req.verb, key, "the plan must be shown again before it is "
                           "approved: in the epic's chat, p on its card")
        ids = epic.approve(rec, int(time.time()))
        if not ids:
            return _refuse(ctx, req.verb, key, "no session is proposed")
        if req.confirmed:
            rec["past_wind_down"] = scan.wind_down_day()
        rec["chat"]["shown"] = None
        names = ", ".join("`" + cid + "`" for cid in ids)
        epic.add_news(rec, f"The user approved: {names}. Open their sub-issues, then /start each.")
        scan.save(state)
        ctx.log("approve", key, ids=" ".join(ids), confirmed=req.confirmed)
    return f"{key}: approved {' '.join(ids)}"


# ------------------------------------------------------------------ requests
#
# One request, as the prompter and the dashboard queue it (the inbox's
# `REQUEST <text>`, without the prefix), or an agent report queued as
# `REQUEST OCTOPILOT ...`. Bare report lines from before layer 4 are dropped.

# opts: the --name and --title of an investigation or hand-off, or None.
Request = namedtuple("Request", "verb args confirmed over_cap by opts", defaults=(None, None))

# Appended by the kitchen-closed dialog and by the prompter, after the user
# confirmed a request past wind-down or over MAX_ACTIVE.
CONFIRMED_PAST = "(confirmed past wind-down)"
CONFIRMED_OVER = "(confirmed over cap)"

ONE_TARGET = ("go", "epic", "no", "detach", "remove", "re-review", "rebase",
              "ack", "unhold", "grant", "undecline", "publish")
# The older names of hold and unhold, which the prompter and the dashboard may
# still queue. They run as the new verbs.
REQUEST_ALIASES = {"park": "hold", "unpark": "unhold"}
NO_ARGS = ("pause", "resume", "tick")
INVESTIGATE = re.compile(r"/investigate\s+(.+)", re.DOTALL)
HANDOFF = re.compile(r"/handoff\s+(.+)", re.DOTALL)
# The flags before the repo, in any order: --read-only, --name <slug>, --title "<title>".
FLAG = re.compile(r'--(?:(read-only)|(name|title)\s+("[^"]*"|\S+))\s+')
# The repo, then the question or task verbatim. A repo never starts with "-", so an
# unknown or valueless flag is not taken for one.
REPO_AND_TEXT = re.compile(r"([^\s-]\S*)\s+(.+)", re.DOTALL)
CODE = re.compile(r"/octopilot-code\s+(.+)", re.DOTALL)
# The user's own words after `--`. A tell keeps its confirmation markers, since they
# are part of what the user said; a go's are the user's flags, stripped first.
TELL = re.compile(r"tell\s+(\S+)\s+--\s+(\S.*)", re.DOTALL)
# An epic's orchestrator gives its reason after `--`, as its tell gives its words.
GRANT = re.compile(r"grant\s+(\S+)\s+--\s+(\S.*)", re.DOTALL)
GO_WITH = re.compile(r"(go|epic)\s+(\S+)\s+--\s+(\S.*)", re.DOTALL)
# The orchestrator's forms: /child proposes a session, /start queues an approved one.
CHILD = re.compile(r"/child\s+(.+)", re.DOTALL)
START = re.compile(r"/start\s+(\S+)\s+(\S+)")
# The user's approval names the plan revision it read (epic.rev_of): any other is refused.
APPROVE = re.compile(r"approve\s+(\S+)(?:\s+rev=(\d+))?")
# What an agent may queue (agent_refusal): its own remove, a hand-off, an investigation.
AGENT_VERBS = ("remove", "handoff", "investigate", "investigate-read-only")


def _strip_confirmations(text):
    """-> (text, confirmed past wind-down, confirmed over cap). Only markers at
    the very end count: one inside a question is part of the question."""
    confirmed = over_cap = False
    text = text.rstrip()
    while text.endswith((CONFIRMED_PAST, CONFIRMED_OVER)):
        if text.endswith(CONFIRMED_PAST):
            confirmed = True
            text = text[:-len(CONFIRMED_PAST)]
        else:
            over_cap = True
            text = text[:-len(CONFIRMED_OVER)]
        text = text.rstrip()
    return text, confirmed, over_cap


def _leading_flags(text):
    """-> (flags, rest): the flags at the start of `text`, and the text after them.
    flags has "read-only": True and/or "name" and "title" as given."""
    flags = {}
    m = FLAG.match(text)
    while m:
        if m.group(1):
            flags["read-only"] = True
        else:
            flags[m.group(2)] = " ".join(m.group(3).strip('"').split())[:60]
        text = text[m.end():]
        m = FLAG.match(text)
    return flags, text


def _repo_form(verb, text, confirmed, over_cap):
    """The text after /investigate, /handoff or /child -> its Request, or None when the
    repo or the question or task is missing. /handoff and /child take no --read-only.
    With --name or --title the repo must name an owner: an unquoted title must not pick one."""
    flags, rest = _leading_flags(text)
    m = REPO_AND_TEXT.fullmatch(rest)
    if not m or (verb in ("handoff", "child") and "read-only" in flags):
        return None
    if ("name" in flags or "title" in flags) and "/" not in m.group(1):
        return None
    if verb == "investigate" and flags.get("read-only"):
        verb = "investigate-read-only"
    opts = {k: flags[k] for k in ("name", "title") if k in flags} or None
    return Request(verb, m.groups(), confirmed, over_cap, None, opts)


def parse_request(text):
    """A queued request or report line -> Request. Anything outside the grammar
    is verb "unknown" with the text as given, for the caller to refuse."""
    unknown = Request("unknown", (text,), False, False)
    line = text.strip()
    # A report's message is the agent's own text: no confirmation markers.
    if line.startswith("OCTOPILOT "):
        parts = line.split(maxsplit=4)
        if len(parts) < 4:
            return unknown
        msg = parts[4] if len(parts) > 4 else ""
        return Request("report", (parts[1], parts[2], parts[3], msg), False, False)
    # Code text is verbatim: nothing appends a marker to it, so a trailing one
    # is part of what the user wrote.
    m = CODE.fullmatch(line)
    if m:
        return Request("code", (m.group(1),), False, False)
    m = TELL.fullmatch(line)
    if m:
        return Request("tell", m.groups(), False, False)
    m = GRANT.fullmatch(line)
    if m:
        return Request("grant", m.groups(), False, False)
    line, confirmed, over_cap = _strip_confirmations(line)
    m = GO_WITH.fullmatch(line)
    if m:
        return Request(m.group(1), (m.group(2),), confirmed, over_cap, None,
                       {"instructions": m.group(3)})
    m = INVESTIGATE.fullmatch(line)
    if m:
        return _repo_form("investigate", m.group(1), confirmed, over_cap) or unknown
    m = HANDOFF.fullmatch(line)
    if m:
        return _repo_form("handoff", m.group(1), confirmed, over_cap) or unknown
    m = CHILD.fullmatch(line)
    if m:
        req = _repo_form("child", m.group(1), confirmed, over_cap)
        return req if req and {"name", "title"} <= set(req.opts or {}) else unknown
    m = START.fullmatch(line)
    if m:
        return Request("start", m.groups(), confirmed, over_cap)
    m = APPROVE.fullmatch(line)
    if m:
        rev = m.group(2)
        return Request("approve", (m.group(1),), confirmed, over_cap, None,
                       {"rev": int(rev) if rev else None})
    words = line.split(maxsplit=1)
    if not words:
        return unknown
    verb = REQUEST_ALIASES.get(words[0], words[0])
    rest = words[1] if len(words) > 1 else ""
    # hold <target> [reason]: the reason is free text, so only the target is split off.
    if verb == "hold" and rest:
        parts = rest.split(maxsplit=1)
        return Request(verb, (parts[0], parts[1] if len(parts) > 1 else ""),
                       confirmed, over_cap)
    if verb in ONE_TARGET and len(rest.split()) == 1:
        return Request(verb, (rest,), confirmed, over_cap)
    if verb in NO_ARGS and not rest:
        return Request(verb, (), confirmed, over_cap)
    return unknown


def agent_refusal(req, state, by):
    """Why the agent whose key is `by` may not make request `req` -> the reason, or
    None. The queue asks the same question, so the agent is refused at once."""
    import scan
    key = scan.resolve_key(state, by)
    if key not in state.get("items", {}):
        return f"{by} is not a tracked item"
    if epic.is_epic(state["items"][key]):
        return _orchestrator_refusal(state, req, key, state["items"][key]["epic"])
    if req.verb not in AGENT_VERBS:
        return "an agent may queue only remove (its own key), /handoff or /investigate"
    if req.verb == "remove" and scan.resolve_key(state, req.args[0]) \
            != scan.resolve_key(state, by):
        return "remove takes only the agent's own key"
    return None


def _key_number(key):
    """The number in owner/repo#N or owner/repo!N, else None."""
    m = re.search(r"[#!](\d+)$", key)
    return int(m.group(1)) if m else None


def _known_key(state, snap_rows, key):
    """The item key `key` names: a tracked item's, by its key or a re-keyed
    one, else `key` itself when a row has it, else None."""
    item_key, _ = locate_item(state, key)
    if item_key:
        return item_key
    if any(r["key"] == key for r in snap_rows):
        return key
    return None


def resolve_target(token, state, snap_rows):
    """Resolves a request target to an item key -> (key, error).

    Accepts a key or prev_key, repo#N or repo!N (either separator, repo a
    registry slug or a unique suffix of one), or a bare N naming one row.
    Pick-list numbers are the prompter's job, so they are not read here."""
    key = _known_key(state, snap_rows, token)
    if key:
        return key, None
    m = re.fullmatch(r"(.+?)([#!])(\d+)", token)
    if m:
        repo, sep, num = m.groups()
        slug, err = _repo_for(state, repo)
        if err:
            return None, err
        # Either separator names an item: prefer the one that is tracked or
        # proposed, else keep the one typed.
        built = f"{slug}{sep}{int(num)}"
        other = f"{slug}{'!' if sep == '#' else '#'}{int(num)}"
        return (_known_key(state, snap_rows, built)
                or _known_key(state, snap_rows, other) or built), None
    if token.isdigit():
        n = int(token)
        keys = sorted({r["key"] for r in snap_rows
                       if (r["kind"] == "PROPOSE" or r["kind"] in TRACKED)
                       and _key_number(r["key"]) == n})
        if not keys:
            return None, f"no proposed or tracked item #{n}"
        if len(keys) > 1:
            return None, f"#{n} is ambiguous: {' '.join(keys)}"
        return keys[0], None
    return None, f"unknown target {token!r}"


# ------------------------------------------------------------------- stacks

def _children(open_prs, pr):
    """The open PRs based on `pr`'s branch."""
    return [p for p in open_prs if p["baseRefName"] == pr["headRefName"]]


def stack_from(open_prs, num, base):
    """The stack PR `num` is in, as [{pr, branch}] bottom to top -> (layers, error).

    (None, None) is a plain PR: alone, or its bottom is not based on `base`.
    (None, error) names a fork or an unknown PR; no layer may have two children."""
    by_num = {p["number"]: p for p in open_prs}
    if num not in by_num:
        return None, f"#{num} is not an open PR"
    seen = {num}
    below = []
    cur = by_num[num]
    while cur["baseRefName"] != base:
        found = [p for p in open_prs if p["headRefName"] == cur["baseRefName"]]
        if not found:
            return None, None
        if len(found) > 1:
            return None, f"stack is ambiguous below #{cur['number']}"
        cur = found[0]
        if cur["number"] in seen:
            return None, f"stack loops at #{cur['number']}"
        seen.add(cur["number"])
        below.insert(0, cur)
    above = []
    top = by_num[num]
    while True:
        kids = _children(open_prs, top)
        if len(kids) != 1 or kids[0]["number"] in seen:
            break
        top = kids[0]
        seen.add(top["number"])
        above.append(top)
    chain = below + [by_num[num]] + above
    for p in chain:
        if len(_children(open_prs, p)) > 1:
            return None, f"stack forks at #{p['number']}"
    if len(chain) < 2:
        return None, None
    return [{"pr": p["number"], "branch": p["headRefName"]} for p in chain], None


def walk_stack(slug, num, base):
    """stack_from over the repo's open PRs, from one gh call."""
    import scan  # lazy: scan reads its state at import
    rows = scan.gh_json(["pr", "list", "-R", slug, "--state", "open",
                         "--limit", "200", "--json", scan.PR_FIELDS], default=None)
    if rows is None:
        return None, f"could not list the open PRs of {slug}"
    return stack_from(rows, num, base)


# ------------------------------------------------------------ starting work
#
# Request handlers: each returns its outcome line, or None for a report. A
# refusal or a hold is logged and consumed, never retried by the engine.

def _snapshot():
    """The last tick's snapshot, or {} before the first one. Read only: a request
    resolves against the rows the user is looking at."""
    import scan
    try:
        with open(scan.SNAPSHOT_FILE) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _tell(ctx, msg):
    """Keep `msg` on the requesting agent's card. Only an agent's request has one:
    _handle writes it once the handler is done, outside the state lock, which a
    refusal may be inside."""
    if ctx.by:
        ctx.told.append(msg)


def _refuse(ctx, verb, key, reason, **fields):
    """A request that cannot be done, logged with why."""
    kind = "go-refused" if verb == "go" else "request-refused"
    ctx.log(kind, key, verb=verb, reason=reason, **fields)
    line = f"{verb} {key} refused: {reason}" if key else f"{verb} refused: {reason}"
    _tell(ctx, line)
    return line


def _hold(ctx, key, title, reason):
    """A start that the wind-down holds back: logged, not retried."""
    ctx.log("held", key, title=title, reason=reason)
    line = f"{key or 'request'} held ({reason}): {title}"
    _tell(ctx, line)
    return line


def _held(req, state):
    """Why a session may not start now -> "wind-down" or None. A request confirmed past
    wind-down passes, and so does an agent's investigation: the user asked that agent for
    it (shared/requests.md). The cap queues a start (_next_request), not holds it."""
    import scan
    asked = req.by and req.verb in ("investigate", "investigate-read-only")
    if scan.wind_down() == "yes" and not (req.confirmed or asked):
        return "wind-down"
    return None


def _tracked(state, key):
    """The key of the item holding `key`: itself, a key it was re-keyed from, or
    the stack a PR is a layer of. None when nothing does."""
    import scan
    found, _ = locate_item(state, key)
    if found:
        return found
    slug, num, kind = scan.split_key(key)
    return (scan.item_key_for(state, slug, num) or None) if kind == "pr" else None


def _row_title(rows, key):
    """The title the snapshot shows for `key`, else the key itself."""
    return next((r["title"] for r in rows if r["key"] == key and r.get("title")), key)


def _base(slug):
    """The registry base of slug, healed first when origin lost it. The git runs
    outside the lock; only a changed base is saved under it."""
    import scan
    state = scan.load()
    before = state.get("registry", {}).get(slug, {}).get("base")
    base = scan.registry_base(state, slug, strict=False)
    if base != before:
        with scan.locked():
            current = scan.load()
            if slug in current.get("registry", {}):
                current["registry"][slug]["base"] = base
                scan.save(current)
    return base


def _repo_for(state, token, hint=""):
    """The registry slug a request names: exact, or the one slug ending in
    /token -> (slug, error). `hint` follows the error when the repo is unknown."""
    slugs = list(state.get("registry", {}))
    if token in slugs:
        return token, None
    found = sorted(s for s in slugs if s.endswith("/" + token))
    if not found:
        return None, f"{token} is not in the registry{hint}"
    if len(found) > 1:
        return None, f"{token} is ambiguous: {' '.join(found)}"
    return found[0], None


def _behind(path, base, branch):
    """True when origin/<branch> does not contain origin/<base>: a rebase is due.
    Reads the refs the spawn just fetched."""
    import scan
    code, _, _ = scan.sh(["git", "-C", path, "merge-base", "--is-ancestor",
                          f"origin/{base}", f"origin/{branch}"])
    return code != 0


def do_go(req, ctx):
    """go <target> [-- <instructions>]: work on an issue (a branch named by
    naming.choose_names), or on a PR. A PR's stack is one item, keyed by its bottom
    layer. The instructions, the user's words, lead the first prompt."""
    import scan
    state = scan.load()
    snap = _snapshot()
    rows = snap.get("rows", [])
    key, err = resolve_target(req.args[0], state, rows)
    if err:
        if (req.opts or {}).get("auto"):
            return _auto_refused(ctx, req.args[0], err, None)
        return _refuse(ctx, req.verb, None, err)
    title = _row_title(rows, key)
    slug, num, kind = scan.split_key(key)
    if kind == "investigate":
        return _refuse(ctx, req.verb, key, "an investigation starts with /investigate",
                       title=title)
    if req.verb == "epic" and kind != "issue":
        return _refuse(ctx, req.verb, key, "an epic is an issue", title=title)
    auto = bool((req.opts or {}).get("auto"))
    tracked = _tracked(state, key)
    if tracked:
        if auto:
            _auto_settled(key)
        return _refuse(ctx, req.verb, key, f"already tracked as {tracked}", title=title)
    if slug not in state.get("registry", {}):
        reason = f"{slug} has no local clone under CLONE_ROOTS: clone it first"
        if auto:
            return _auto_refused(ctx, key, reason, title)
        return _refuse(ctx, req.verb, key, reason, title=title)
    if auto and key in state.get("declined", []):
        return None
    held = _held(req, state)
    if held:
        return _hold(ctx, key, title, held)

    # GitHub is read before the lock: the spawn holds it through its git fetch.
    base = _base(slug)
    layers, stack_spec, start = None, None, key
    if kind == "issue":
        iss = scan.gh_json(["issue", "view", str(num), "-R", slug, "--json",
                            "title,labels,state"], default=None)
        if not iss:
            return _refuse(ctx, req.verb, key, "could not read the issue", title=title)
        if iss.get("state") != "OPEN":
            return _refuse(ctx, req.verb, key, "issue is closed", title=title)
        branch, title = naming.choose_names("issue", number=num,
                                            title=iss.get("title") or "",
                                            labels=iss.get("labels") or [])
    else:
        d = scan.pr_detail(slug, num)
        if not d:
            if auto:
                return _auto_refused(ctx, key, "could not read the PR", title)
            return _refuse(ctx, req.verb, key, "could not read the PR", title=title)
        if d.get("state") != "OPEN":
            reason = "PR is merged" if d.get("state") == "MERGED" else "PR is closed"
            if auto:
                _auto_settled(key)
            return _refuse(ctx, req.verb, key, reason, title=title)
        if auto and not scan.review_asked(d, scan.whoami(state)):
            # The list that queued it is stale: the review was given or the request
            # withdrawn. Nothing is spent, so a later real request can still start.
            return None
        if auto and scan.only_team_asks(d, scan.whoami(state)):
            # Reviewed by hand at this head: settled, or the team's request would queue
            # it again on every tick.
            _auto_settled(key)
            return None
        layers, err = walk_stack(slug, num, base)
        if err:
            if auto:
                return _auto_refused(ctx, key, err, title)
            return _refuse(ctx, req.verb, key, err, title=title)
        branch, title = d["headRefName"], (d.get("title") or "")[:60]
        if layers:
            start = scan.key(slug, layers[0]["pr"])
            branch = layers[0]["branch"]
            stack_spec = " ".join(f"{layer['pr']}:{layer['branch']}" for layer in layers)

    with scan.locked():
        state = scan.load()
        tracked = _tracked(state, start)
        if tracked:
            if auto:
                _auto_settled(key, state)
                scan.save(state)
            return _refuse(ctx, req.verb, start, f"already tracked as {tracked}", title=title)
        held = _held(req, state)
        if held:
            return _hold(ctx, start, title, held)
        epic_title = (iss.get("title") or "") if req.verb == "epic" else None
        try:
            r = scan.spawn_item(state, start, branch, title, kind == "issue",
                                stack_spec=stack_spec,
                                instructions=(req.opts or {}).get("instructions"),
                                epic=epic_title, parent=(req.opts or {}).get("epic"))
        except (Exception, SystemExit) as exc:
            if auto:
                line = _auto_refused(ctx, key, f"spawn failed: {exc}", title, state)
                scan.save(state)
                return line
            return _refuse(ctx, req.verb, start, f"spawn failed: {exc}", title=title)
        ctx.woken.add(_identity(state, start))
        # The review started: its PRs' retry records go, and an automatic start spends
        # the once-guard of each of them (the requested PR and the stack's layers).
        started = {key} | {scan.key(slug, layer["pr"]) for layer in layers or []}
        for k in started:
            (state.get("auto_retry") or {}).pop(k, None)
            if auto:
                state.setdefault("auto_reviews", {})[k] = int(time.time())
        if auto:
            state["items"][start]["auto"] = True
        scan.save(state)
        wt, path = _worktree(state["items"][start]), state["registry"][slug]["path"]
    # git runs with the lock released: a checkout or the behind check can take minutes.
    tmpl, subs = _first_prompt_for(r, start, branch, slug, num, layers, kind == "issue",
                                   path)
    mark, failure = None, None
    if tmpl in COMMENT_TEMPLATES:
        head, note = checkout_pr_head(wt, layers[0]["pr"] if layers else num, branch)
        if head:
            mark = {"op": "reviewed", "sha": head}
        else:
            failure = note
    # The prompt is rendered without the lock: its issue context is a gh call. A
    # render that fails here is left to _send_in, which queues it under its guard.
    try:
        rendered = scan.render_for(scan.load(), tmpl, dict(subs))
    except (Exception, SystemExit):
        rendered = None
    with scan.locked():
        return _send_first(scan.load(), ctx, start, r, title, tmpl, subs, mark, failure,
                           rendered)


# Templates that review someone else's PR on its head, and mark that head reviewed.
COMMENT_TEMPLATES = ("review-comment", "re-review", "review-stack")


def _first_prompt_for(r, start, branch, slug, num, layers, is_issue, path):
    """The template and substitutions of a fresh session's first prompt. A fix PR
    behind its base gets the rebase alone: it runs the review loop itself."""
    base, tmpl = r["base"], r["template"]
    if is_issue:
        return tmpl, {"REPO": slug, "ISSUE": num, "BRANCH": branch, "BASE": base,
                      "KEY": start}
    if r["stack"]:
        return tmpl, {"REPO": slug, "BASE": base, "KEY": start}
    subs = {"REPO": slug, "PR": num, "BRANCH": branch, "BASE": base}
    if r["prev"]:
        subs["PREV"] = r["prev"]
    if tmpl == "review-fix" and _behind(path, base, branch):
        tmpl = "rebase"
    return tmpl, subs


def _send_first(state, ctx, start, r, title, tmpl, subs, mark, failure, rendered=None):
    """Send the first prompt, or queue it when the host warned. A checkout that
    failed leaves the item booting: the executor's BOOTING row retries it. Caller
    holds the lock."""
    import scan
    k = scan.resolve_key(state, start)
    it = state.get("items", {}).get(k)
    if it is None:
        return _refuse(ctx, "go", start, "gone before its first prompt", title=title)
    if failure:
        it["phase"] = "booting"
        _note(state, ctx, k, "engine_error", "engine-error", f"go failed: {failure}",
              action="go")
        scan.save(state)
        return f"go {k} failed: {failure}; the next tick retries it"
    # The user's words are logged with the start, cut short.
    words = {"instructions": it["instructions"][:200]} if it.get("instructions") else {}
    if it.get("auto"):
        words["auto"] = True
    if r["warning"]:
        queue_send(state, k, tmpl, subs, "go", mark, user=not it.get("auto"))
        scan.save(state)
        ctx.log("go", k, title=title, template=tmpl, queued=True, warning=r["warning"],
                **words)
        return f"{k}: {tmpl} queued, the host warned: {r['warning']}"
    # A note (the host did something else) is logged; the prompt still goes out.
    fields = {"note": r["note"]} if r["note"] else {}
    fields.update(words)
    ctx.log("go", k, title=title, template=tmpl, **fields)
    return _send_in(state, ctx, k, tmpl, subs, "go", mark, rendered,
                    user=not it.get("auto"))


def do_investigate(req, ctx):
    """/investigate [--read-only] <repo> <question>: a session for a question, not
    for a GitHub item. The question goes on the item verbatim; the name and
    branch are picked so no other investigation has them."""
    import scan
    repo, question = req.args
    state = scan.load()
    slug, err = _repo_for(state, repo, hint=": clone it under CLONE_ROOTS first")
    if err:
        return _refuse(ctx, req.verb, None, err)
    title = question.split("\n", 1)[0][:60]
    held = _held(req, state)
    if held:
        return _hold(ctx, None, title, held)
    read_only = req.verb == "investigate-read-only"
    with scan.locked():
        held = _held(req, scan.load())
        if held:
            return _hold(ctx, None, title, held)
        return _start_investigation(req, ctx, slug, question, read_only)[1]


def _start_investigation(req, ctx, slug, question, read_only, origin=None):
    """Spawn the session for `question` in repo `slug` and send it its first prompt.
    Caller holds the lock. `origin` is the key of the session that handed it over.
    -> (key, the outcome line), or (None, the refusal) when the spawn failed."""
    import scan
    state = scan.load()
    title = question.split("\n", 1)[0][:60]
    opts = req.opts or {}
    name, branch, title = naming.choose_names(
        "investigation", question=question, read_only=read_only,
        repo_path=state["registry"][slug]["path"], repo_slug=slug,
        taken_keys=list(state.get("items", {})),
        taken_branches=[it.get("branch") for it in state.get("items", {}).values()],
        name=opts.get("name"), title=opts.get("title"))
    key = scan.key(slug, name, "investigate")
    try:
        r = scan.spawn_item(state, key, branch, title, True, question=question,
                            read_only=read_only, origin=origin)
    except (Exception, SystemExit) as exc:
        return None, _refuse(ctx, req.verb, key, f"spawn failed: {exc}", title=title)
    ctx.woken.add(_identity(state, key))
    ctx.log("investigate", key, title=title, template=r["template"])
    return key, _send_in(state, ctx, key, r["template"],
                         {"KEY": key, "REPO": slug, "BASE": r["base"]}, "go")


def do_handoff(req, ctx):
    """/handoff <repo> <task>, from an agent: start a session for <task>, then remove
    the agent's own. Nothing starts with unsaved work; the agent goes only after the
    new session is up. It passes the wind-down and the cap: the user asked for it,
    and it frees the slot it takes."""
    import scan
    if not req.by:
        return _refuse(ctx, req.verb, None, "only an agent hands its session off")
    repo, task = req.args
    state = scan.load()
    slug, err = _repo_for(state, repo, hint=": clone it under CLONE_ROOTS first")
    if err:
        return _refuse(ctx, req.verb, req.by, err)
    rows = _snapshot().get("rows", [])
    with scan.locked():
        state = scan.load()
        mine = _tracked(state, req.by)
        if mine is None:
            return _refuse(ctx, req.verb, req.by, "not tracked")
        why = _removal_block(state, mine, rows, verb=req.verb)
        if why:
            return _refuse(ctx, req.verb, mine, f"{why}: nothing started")
        new_key, line = _start_investigation(req, ctx, slug, task, False, origin=mine)
    if new_key is None:
        return line
    ctx.log("handoff", mine, to=new_key, by=req.by)
    gone = _remove(ctx, mine, by=mine, verb=req.verb)
    if gone != f"{mine}: removed":
        _tell(ctx, f"handed off to {new_key}; not removed: {gone}")
        return f"{mine}: handed off to {new_key}; not removed: {gone}"
    return f"{mine}: handed off to {new_key}, removed"


def _target_of(req, ctx):
    """The item key a one-target request names -> (key, None), or (None, the
    refusal line) when the target is unknown or ambiguous. A stack layer names
    its stack's item."""
    import scan
    state = scan.load()
    key, err = resolve_target(req.args[0], state, _snapshot().get("rows", []))
    if err:
        return None, _refuse(ctx, req.verb, None, err)
    return _tracked(state, key) or key, None


def do_no(req, ctx):
    """no <target>: the item is declined and not proposed again."""
    import scan
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    with scan.locked():
        scan.decline(scan.load(), [key])
    return f"{key}: declined"


def do_grant(req, ctx):
    """grant <target>: another MAX_REVIEW_ROUNDS for the item, as R grants it
    (scan.grant_rounds), resuming an agent-driven item. An epic's orchestrator grants
    its own capped session with a reason (grant <key> -- <reason>), logged and told to
    the agent."""
    import scan
    # The reason is the orchestrator's form only: the user's grant has none.
    if len(req.args) > 1 and not req.by:
        return _refuse(ctx, req.verb, req.args[0], "only an epic's orchestrator gives a reason")
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    reason = req.args[1] if len(req.args) > 1 else None
    with scan.locked():
        r = scan.grant_rounds(scan.load(), key, by=req.by, reason=reason)
    if not r["ok"]:
        return _refuse(ctx, req.verb, key, r["error"])
    return r["msg"]


def do_undecline(req, ctx):
    """undecline <target>: the declined item is proposed again. Not declined is refused."""
    import scan
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    with scan.locked():
        state = scan.load()
        if key not in state.get("declined", []):
            return _refuse(ctx, req.verb, key, "not declined")
        scan.undecline(state, [key])
    return f"{key}: undeclined"


def do_detach(req, ctx):
    """detach <target>: close the item's session, keep its worktree and branch,
    and untrack it so it is proposed again."""
    import scan
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    with scan.locked():
        r = scan.detach_item(scan.load(), key)
    if not r["ok"]:
        return _refuse(ctx, req.verb, key, r["error"])
    return r["msg"]


def do_remove(req, ctx):
    """remove <target>: the item's session and worktree go, unless they hold work
    the removal would lose (see _remove). Unlike Del, it never forces."""
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    return _remove(ctx, key, by=req.by)


def do_ack(req, ctx):
    """ack <target>: the user has seen the PUSHED flag; stop flagging this head."""
    import scan
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    with scan.locked():
        r = scan.ack_item(scan.load(), key)
    if not r["ok"]:
        return _refuse(ctx, req.verb, key, r["error"])
    return f"{key}: acked"


def do_hold(req, ctx):
    """hold <target> [reason]: the user holds the item: no slot, and no prompt
    goes out until it wakes (scan.hold_item)."""
    import scan
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    with scan.locked():
        r = scan.hold_item(scan.load(), key, req.args[1])
    if not r["ok"]:
        return _refuse(ctx, req.verb, key, r["error"])
    return r["msg"]


def do_unhold(req, ctx):
    """unhold <target>: the user lets a held item go again. Not held is refused."""
    import scan
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    with scan.locked():
        r = scan.unhold_item(scan.load(), key)
    if not r["ok"]:
        return _refuse(ctx, req.verb, key, r["error"])
    return r["msg"]


def do_tell(req, ctx):
    """tell <target> -- <text>: the user's words to the item's agent, sent at once. With
    anything queued for the item, it waits behind that: never before its first prompt."""
    import scan
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    text = req.args[1]
    # An orchestrator's words are marked as its coordination, not the user's.
    tmpl = "message-epic" if req.by else "message"
    with scan.locked():
        state = scan.load()
        it = find_item(state, key)
        if it is None:
            return _refuse(ctx, req.verb, key, f"not tracked: start it with `go {key} -- …`")
        if scan.address_of(it) is None:
            return _refuse(ctx, req.verb, key, "no live agent: restore or focus it first")
        ctx.log("tell", key, text=text[:200])
        ident = _identity(state, key)
        subs = {"KEY": key, "MESSAGE": text}
        ahead = [p for p in state.get("pending_sends", []) if _identity(state, p["key"]) == ident]
        if ahead:
            queue_send(state, key, tmpl, subs, "message", user=not req.by)
            scan.save(state)
            last = ahead[-1]["template"]
            what = "an earlier message" if last in ("message", "message-epic") \
                else f"the queued {last} prompt"
            return f"{key}: message queued behind {what}"
        why = _slot(state, ctx, key)
        if why:
            queue_send(state, key, tmpl, subs, "message", user=not req.by)
            scan.save(state)
            return f"{key}: message queued, waits for a slot ({_wait_label(why)})"
        return _send_in(state, ctx, key, tmpl, subs, "message", user=not req.by)


def do_publish(req, ctx):
    """publish <target>: the session posts the review it drafted (publish-review.md),
    through the slot rules as tell does. Only the user's word: an agent may not queue it."""
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    import scan
    with scan.locked():
        state = scan.load()
        it = find_item(state, key)
        if it is None or it.get("mode") != "comment":
            return _refuse(ctx, req.verb, key, "not a tracked comment review")
        draft = it.get("review_draft")
        if not draft:
            return _refuse(ctx, req.verb, key, "no review draft")
        if scan.address_of(it) is None:
            return _refuse(ctx, req.verb, key, "no live agent: restore or focus it first")
        # A publish stamped within PUBLISH_TIMEOUT_SECS, or one whose agent is still
        # busy, is in progress: a stamp older than that with an idle agent is retried.
        pub = draft.get("publishing")
        recent = bool(pub) and int(time.time()) - pub < scan.PUBLISH_TIMEOUT_SECS
        busy = agent_busy(ctx.live.get(it.get("session")) or {})
        ident = _identity(state, key)
        ahead = [p for p in state.get("pending_sends", []) if _identity(state, p["key"]) == ident]
        if any(p["reason"] == "publish" for p in ahead) or (pub and (recent or busy)):
            return _refuse(ctx, req.verb, key, "already publishing")
        subs = {"REPO": scan.split_key(key)[0], "KEY": key}
        mark = {"op": "publishing"}
        if ahead:
            queue_send(state, key, "publish-review", subs, "publish", mark, user=True)
            scan.save(state)
            return f"{key}: publish queued behind the queued {ahead[-1]['template']}"
        why = _slot(state, ctx, key)
        if why:
            queue_send(state, key, "publish-review", subs, "publish", mark, user=True)
            scan.save(state)
            return f"{key}: publish queued, waits for a slot ({_wait_label(why)})"
        return _send_in(state, ctx, key, "publish-review", subs, "publish", mark, user=True)


def do_pause(req, ctx):
    """pause / resume: while paused, new sessions wait in the inbox, and the sends and
    row actions that wake an agent wait for a slot; see HELD_WHILE_PAUSED and _slot."""
    import scan
    paused = req.verb == "pause"
    with scan.locked():
        scan.set_paused(scan.load(), paused)
    return "paused" if paused else "resumed"


def do_re_review(req, ctx):
    """re-review <target>: a follow-up review of a comment PR's new commits, through
    the executor's review path, so the review cap and the reboot apply."""
    import scan
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    it = find_item(scan.load(), key)
    if it is None:
        return _refuse(ctx, req.verb, key, "not tracked")
    if it.get("mode") != "comment":
        return _refuse(ctx, req.verb, key, "only a comment PR gets a re-review")
    rounds = int(it.get("review_rounds", 0))
    if rounds >= scan.MAX_REVIEW_ROUNDS:
        return _refuse(ctx, req.verb, key,
                       f"at the review cap ({rounds}/{scan.MAX_REVIEW_ROUNDS})")
    return execute(Action("review", key, {}), ctx)


def do_rebase(req, ctx):
    """rebase <target>: a fix PR is rebased onto its base now, queued behind the cap
    like the engine's own rebases. Its agent must be live, and it must not be held."""
    import scan
    key, line = _target_of(req, ctx)
    if key is None:
        return line
    rows = _snapshot().get("rows", [])
    with scan.locked():
        state = scan.load()
        k, it = locate_item(state, key)
        if it is None:
            return _refuse(ctx, req.verb, key, "not tracked")
        if it.get("mode") != "fix":
            return _refuse(ctx, req.verb, key, "only your own PRs are rebased")
        if not it.get("pr"):
            return _refuse(ctx, req.verb, key, "no PR to rebase yet")
        if scan.hold_of(it):
            return _refuse(ctx, req.verb, key, "on hold: resume it first")
        if scan.address_of(it) is None:
            return _refuse(ctx, req.verb, key, "no live agent: restore or focus it first")
        row = next((r for r in rows if r["key"] == k), {})
        if row.get("kind") in ("MERGED", "RESTACK", "CLOSED"):
            return _refuse(ctx, req.verb, key, f"{row['kind']} rows can't be rebased")
        if k in rebases_running(state, rows, ctx.live):
            return _refuse(ctx, req.verb, key, "already rebasing")
        if _rebase_queued(state, k):
            return _refuse(ctx, req.verb, key, "already queued")
        slug = scan.split_key(k)[0]
        base = scan.registry_base(state, slug, strict=False)
        template, subs = _rebase_prompt(slug, base, k, it)
        # READY and HOLD rows carry no head=: the snapshot's head is the bottom's.
        head = (row.get("fields") or {}).get("head") or row.get("head")
    return _send_rebase(ctx, k, template, subs, "rebase", by="you", head=head,
                        queue=True)


def do_code(req, ctx):
    """/octopilot-code <text>: a request for the code-changes agent, verbatim. It
    holds no slot and is never tracked."""
    import scan
    with scan.locked():
        sent, err = scan.send_code(scan.load(), req.args[0])
    if err:
        return f"{scan.CODE_AGENT}: kept, still pending ({err})"
    return f"{scan.CODE_AGENT}: {sent} request(s) delivered"


def do_tick(req, ctx):
    """tick: a full tick was asked for. A drain runs no scan of its own: the
    dashboard's GitHub loop is kicked by the event, and that tick acts."""
    ctx.log("tick-asked", None)
    return "tick: the next tick acts, asked soon"


def _unknown(req, ctx):
    """A request outside the grammar: logged and refused, never guessed at."""
    ctx.log("request-unknown", None, text=req.args[0][:200])
    return f"unknown request: {req.args[0][:120]}"


HANDLERS = {"go": do_go, "epic": do_go, "child": do_child, "start": do_start,
            "approve": do_approve, "no": do_no, "detach": do_detach, "remove": do_remove,
            "ack": do_ack, "hold": do_hold, "unhold": do_unhold, "grant": do_grant,
            "undecline": do_undecline,
            "pause": do_pause, "resume": do_pause, "re-review": do_re_review,
            "investigate": do_investigate, "investigate-read-only": do_investigate,
            "handoff": do_handoff, "code": do_code, "tick": do_tick, "tell": do_tell,
            "rebase": do_rebase, "publish": do_publish}


def _run(req, ctx):
    if req.verb == "unknown":
        return _unknown(req, ctx)
    if req.verb == "go" and (req.opts or {}).get("epic"):
        return _child_start(req, ctx)
    return HANDLERS[req.verb](req, ctx)


def _handle(req, ctx):
    """One request -> its outcome line, or None for a report (already on its item).
    An agent's request is checked again here, and its refusals, holds and errors
    are kept on its card (ctx.told)."""
    if req.verb == "report":
        return None
    if not req.by:
        return _run(req, ctx)
    import scan
    ctx = replace(ctx, by=req.by, told=[])
    try:
        why = agent_refusal(req, scan.load(), req.by)
        line = _refuse(ctx, req.verb, None, why) if why else _run(req, ctx)
    except (Exception, SystemExit) as exc:
        # As _run_inbox does for any request: consumed, logged, and kept on the card.
        ctx.log("request-failed", None, verb=req.verb,
                error=f"{type(exc).__name__}: {exc}"[:200])
        line = f"{req.verb} failed: {type(exc).__name__}: {exc}"
        _tell(ctx, line)
    for msg in ctx.told:
        _record(ctx, req.by, "engine_error", "engine-error", msg, action=req.verb)
    return line


# ------------------------------------------------------------------- drain
#
# The inbox takes one message at a time under the state lock, so a request
# that arrives mid-drain waits for its turn rather than being overwritten.

# Requests that wait in the inbox while paused: the ones that start a session, and
# a re-review, which wakes its item's agent as a row action does (see _slot).
HELD_WHILE_PAUSED = {"go", "epic", "investigate", "investigate-read-only", "handoff",
                     "re-review"}
# _next_request's answer when the budget is spent and a request is waiting.
SPENT = Request("spent", (), False, False)


def _request_text(message):
    """A REQUEST inbox message as the request it carries: the prefix goes."""
    return message[len("REQUEST "):]


def _request_of(message):
    """An inbox message as the Request it carries. A message with `from` is an
    agent's: it names the agent (by) and carries none of the user's confirmations."""
    req = parse_request(_request_text(message["text"]))
    if message.get("auto"):
        req = req._replace(opts={"auto": True})
    if message.get("epic"):
        req = req._replace(opts={**(req.opts or {}), "epic": message["epic"]})
    if message.get("chat"):
        req = req._replace(opts={**(req.opts or {}), "chat": message["chat"]})
    if message.get("from") is None:
        return req
    return req._replace(by=message["from"], confirmed=False, over_cap=False)


def _next_request(ctx):
    """Pop the first inbox message this drain handles -> its Request. None when
    none is left, SPENT when the budget is gone with one left. Held messages and
    starts or re-reviews waiting for a slot stay in place, the latter flagged once.
    Bare agent reports (queued before layer 4) are dropped."""
    import scan
    with scan.locked():
        state = scan.load()
        box = state.get("inbox") or []
        requests = [m for m in box if m["text"].startswith("REQUEST ")]
        if len(requests) != len(box):
            state["inbox"] = box = requests
            scan.save(state)
        i = 0
        while i < len(box):
            m = box[i]
            req = _request_of(m)
            # Read per message: a resume earlier in this drain releases the held ones.
            if state.get("paused") and req.verb in HELD_WHILE_PAUSED:
                i += 1
                continue
            if _over_budget(ctx):
                return SPENT
            if m.get("auto") and _rate_limited(ctx):
                # Waits in place until GitHub answers again; a user's go is not held.
                i += 1
                continue
            if m.get("auto") and _wake_block(state, ctx, None,
                                              reserve=_reserved_slots(state, ctx)):
                # An auto go never holds a slot others are owed: it goes, and a later
                # tick queues it again once one is free.
                state["inbox"] = box = box[:i] + box[i + 1:]
                scan.save(state)
                continue
            if _waits_for_cap(req, state, ctx):
                if not m.get("waiting"):
                    m["waiting"] = "cap"
                    first = (_request_text(m["text"]).strip().splitlines() or [""])[0]
                    ctx.log("queued", None, text=first[:120], reason="cap")
                    scan.save(state)
                i += 1
                continue
            state["inbox"] = box[:i] + box[i + 1:]
            scan.save(state)
            return req
    return None


def _run_inbox(ctx):
    """Handle the inbox's requests in order -> their outcome lines."""
    lines = []
    while True:
        req = _next_request(ctx)
        if req is None:
            return lines
        if req is SPENT:
            lines.append("budget spent: the inbox waits for the next drain")
            return lines
        try:
            line = _handle(req, ctx)
        except (Exception, SystemExit) as exc:
            # The request is consumed; one bad request must not end the drain.
            ctx.log("request-failed", None, verb=req.verb,
                    error=f"{type(exc).__name__}: {exc}"[:200])
            line = f"{req.verb} failed: {type(exc).__name__}: {exc}"
        if line:
            lines.append(line)


def _re_review_refusal(state, key):
    """Why a re-review of the tracked item `key` would be refused, or None: only a
    comment-mode item under the review cap. Reads the state, changes nothing."""
    import scan
    it = find_item(state, key)
    if it is None:
        return "refuse (not tracked)"
    if it.get("mode") != "comment":
        return "refuse (only a comment PR gets a re-review)"
    rounds = int(it.get("review_rounds", 0))
    if rounds >= scan.MAX_REVIEW_ROUNDS:
        return f"refuse (at the review cap ({rounds}/{scan.MAX_REVIEW_ROUNDS}))"
    return None


def _verdict(req, state, ctx):
    """What a go, an investigation or a re-review would do now, from the state and
    the drain's rows: refuse (why), hold (why) or start. None of them takes a slot."""
    import scan
    if req.verb in ("go", "epic", "re-review"):
        key, err = resolve_target(req.args[0], state, ctx.rows)
        if err:
            return f"refuse ({err})"
    if req.verb in ("go", "epic"):
        # do_go refuses these; a refusal must not wait for a slot.
        slug, _, kind = scan.split_key(key)
        if kind == "investigate":
            return "refuse (an investigation starts with /investigate)"
        if req.verb == "epic" and kind != "issue":
            return "refuse (an epic is an issue)"
        tracked = _tracked(state, key)
        if tracked:
            return f"refuse (already tracked as {tracked})"
        if slug not in state.get("registry", {}):
            return f"refuse ({slug} has no local clone)"
    if req.verb in ("investigate", "investigate-read-only"):
        _, err = _repo_for(state, req.args[0])
        if err:
            return f"refuse ({err})"
    if req.verb == "re-review":
        return _re_review_refusal(state, _tracked(state, key) or key) or "start"
    held = _held(req, state)
    return f"hold ({held})" if held else "start"


def work_queue(state, rows, live, mode):
    """The work waiting for a slot, in the order it gets one -> [{"key", "what",
    "since", "source", "user"}]: inbox starts, queued sends that have not failed, then
    waiting rows (engine on only). The key is None for an investigation or unknown
    target. `user` is set for the work the user asked for."""
    import scan
    busy = busy_items(state, rows, live)
    out = []
    for m in state.get("inbox") or []:
        if not m["text"].startswith("REQUEST "):
            continue
        req = _request_of(m)
        if req.verb not in SLOT_VERBS:
            continue
        key = None
        if req.verb in ("go", "epic", "re-review"):
            key, err = resolve_target(req.args[0], state, rows)
            key = None if err else (_tracked(state, key) or key)
        # Only a re-review the user asked for, which would be accepted, answers its card's
        # need. A go never does: it starts an item that is not tracked yet.
        user = req.verb == "re-review" and key is not None and not m.get("from") \
            and not m.get("auto") and _re_review_refusal(state, key) is None
        out.append({"key": key, "what": req.verb, "since": m["at"], "source": "inbox",
                    "user": user})
    for p in state.get("pending_sends") or []:
        key = scan.resolve_key(state, p["key"])
        if key not in busy and p.get("error") in (None, BLOCKED):
            out.append({"key": key, "what": p["reason"], "since": p["at"],
                        "source": "send", "user": bool(p.get("user"))})
    if mode != "on":
        return out
    waiting = sorted((state.get("waiting") or {}).items(),
                     key=lambda kv: kv[1]["since"])
    for key, rec in waiting:
        out.append({"key": key, "what": rec["kind"], "since": rec["since"],
                    "source": "row", "user": False})
    return out


def _plan_inbox(ctx):
    """What a drain would do with each inbox message, changing nothing."""
    import scan
    state = scan.load()
    lines = []
    for m in state.get("inbox") or []:
        if not m["text"].startswith("REQUEST "):
            first = (m["text"].strip().splitlines() or [""])[0][:120]
            lines.append(f"would drop (agent report, already on its item): {first}")
            continue
        text = _request_text(m["text"])
        req = _request_of(m)
        first = (text.strip().splitlines() or [""])[0][:120]
        if req.by and agent_refusal(req, state, req.by):
            lines.append(f"would refuse: {first}")
        elif state.get("paused") and req.verb in HELD_WHILE_PAUSED:
            lines.append(f"held while paused: {first}")
        elif _waits_for_cap(req, state, ctx):
            lines.append(f"would wait for a slot: {first}")
        elif req.verb in SLOT_VERBS:
            lines.append(f"would {_verdict(req, state, ctx)}: {first}")
        else:
            lines.append(f"would handle: {first}")
    return lines


def drain(mode, started, clock=time.monotonic):
    """Handle the inbox's requests in order, then the queued sends -> the outcome
    lines. Plan mode changes nothing. Caller holds exec.lock, not the state lock."""
    import scan
    snap = _snapshot()
    ctx = Ctx(dry_run=mode == "plan", sent_keys=set(), log=scan.log_event,
              rows=snap.get("rows", []),
              deadline=started + ACT_BUDGET_SECS, clock=clock, live=scan.all_live(),
              untracked=snap.get("untracked_sessions") or [],
              github=snap.get("github"))
    lines = _plan_inbox(ctx) if ctx.dry_run else _run_inbox(ctx)
    _epic_step(ctx)
    _epic_chat_step(ctx)
    return lines + deliver_pending(ctx, reserve=_inbox_asks(scan.load(), ctx))
