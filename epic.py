"""An epic's record: its orchestrator's child sessions, their states and the news the
orchestrator hears. Pure: no I/O, and no scan or engine imports (Python 3.9)."""
import re

NEWS_MAX = 40
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
COLUMNS = ("needs", "running", "hold", "done")
COUNTS = ("total", "proposed", "approved", "queued", "starting", "failed",
          "running", "needs", "hold", "done", "merged", "gone")


def is_epic(it):
    return isinstance((it or {}).get("epic"), dict)


def new_record(title):
    return {"title": title, "rev": 0, "approved_at": None, "past_wind_down": None,
            "news": [], "children": []}


def rev_of(rec):
    """The plan's revision: raised by every proposal, so an approval names the plan read."""
    return rec.get("rev", 0)


def child(rec, cid):
    return next((c for c in rec["children"] if c["id"] == cid), None)


def child_for(rec, keys):
    """The child whose item key is one of `keys`: one that is not gone first, else
    a gone one (a gone session keeps its key until it is bound again), or None."""
    hits = [c for c in rec["children"] if c["key"] and c["key"] in keys]
    return next((c for c in hits if c["state"] != "gone"), hits[0] if hits else None)


def parent_of(state, it):
    """(key, item) of the tracked epic that `it` names as its parent, else (None, None)."""
    key = (it or {}).get("parent")
    parent = (state.get("items") or {}).get(key) if key else None
    if is_epic(parent):
        return key, parent
    return None, None


def propose(rec, cid, repo, title, summary, now):
    """Register a session proposal, or replace a proposed or gone one, and raise the
    plan's rev. -> error or None."""
    if not ID_RE.fullmatch(cid):
        return (f"`{cid}` is not a session name: lower-case letters, digits and `-`, "
                "at most 40 characters")
    old = child(rec, cid)
    if old is not None and old["state"] not in ("proposed", "gone"):
        return f"`{cid}` is already `{old['state']}`"
    new = {"id": cid, "repo": repo, "title": title, "summary": summary,
           "state": "proposed", "key": None, "pr": None, "seen": None,
           "error": None, "at": now, "removed": False}
    if old is None:
        rec["children"].append(new)
    else:
        old.update(new)
    rec["rev"] = rev_of(rec) + 1
    return None


def approve(rec, now):
    """Approve every proposed session. -> their ids, in list order."""
    ids = []
    for c in rec["children"]:
        if c["state"] == "proposed":
            c.update(state="approved", at=now)
            ids.append(c["id"])
    if ids and rec["approved_at"] is None:
        rec["approved_at"] = now
    return ids


def removed_by_user(state, key, it):
    """The user removed or detached item `key`: when it is an epic's session, it needs a
    new proposal and approval before it starts (bind refuses it until then)."""
    parent = parent_of(state, it)[1]
    c = parent and child_for(parent["epic"], [key, *(it.get("prev_keys") or [])])
    if c:
        c["removed"] = True


def bind(rec, cid, key, now):
    """Bind an approved, failed or gone session to its sub-issue and queue it. A gone
    session starts fresh: its PR and news watermark are dropped. A session the user
    removed is refused until it is proposed again. -> error or None."""
    c = child(rec, cid)
    if c is None:
        return f"no session `{cid}` in this epic"
    if c["state"] == "gone" and c.get("removed"):
        return f"the user removed `{cid}`: propose it again"
    if c["state"] == "proposed":
        return f"`{cid}` is not approved yet: the user approves the plan"
    if c["state"] not in ("approved", "failed", "gone"):
        return f"`{cid}` is already `{c['state']}`"
    other = child_for(rec, [key])
    if other is not None and other is not c and other["state"] != "gone":
        return f"`{key}` is already the session of `{other['id']}`"
    c.update(state="queued", key=key, pr=None, seen=None, error=None, lost=0, at=now)
    return None


def releasable(rec, working, limit):
    """The queued sessions the engine may start now, in list order: `limit` less
    the `working` ones that hold a slot or are starting."""
    room = max(0, limit - working)
    return [c for c in rec["children"] if c["state"] == "queued"][:room]


def status_of(row_kind, report_state):
    """A started session's status, for the news and the card."""
    if row_kind == "CLOSED":
        return "closed"
    return report_state or "working"


def add_news(rec, line):
    """Queue one line for the orchestrator, keeping the last NEWS_MAX. A new line also
    lifts the stop set when the news could not be delivered (engine's epic-news)."""
    rec["news"].append(line)
    del rec["news"][:-NEWS_MAX]
    rec["news_held"] = False


def sync(rec, lookup, handled, now):
    """Compare each starting or started session with what the epic last saw, and queue
    the news for it. -> the new lines (each also added with add_news).

    lookup(key) -> None, or {"key", "pr", "status", "at", "line"} of the tracked item, found
    by any key it has had. `handled` is state["handled_merges"]. Call it after the scan and
    before the cleanup: a PR opened and merged in one tick is known only in between."""
    new = []
    for c in rec["children"]:
        if c["state"] not in ("starting", "started"):
            continue
        info = lookup(c["key"])
        if info is None and c["state"] == "starting":
            continue
        if info is not None:
            first = c["seen"] is None
            c.update(state="started", key=info["key"], pr=info["pr"])
        else:
            merged = c["key"] in handled
            c.update(state="merged" if merged else "gone", at=now)
            new.append(f"`{c['id']}` (`{c['key']}`): " + (
                "PR merged, session cleaned up" if merged else
                "the user removed it" if c.get("removed") else "its session is gone"))
            continue
        pr = "" if info["pr"] is None else str(info["pr"])
        old_pr, old_status, old_at = (c["seen"] or "||").split("|", 2)
        if first:
            c["at"] = now
            new.append(f"`{c['id']}` (`{c['key']}`): started")
        if pr and pr != old_pr:
            verb = "is now on" if old_pr else "opened"
            new.append(f"`{c['id']}` (`{c['key']}`) {verb} PR #{pr}")
        if info["status"] == "closed":
            if old_status != "closed":
                new.append(f"`{c['id']}` (`{c['key']}`): its PR was closed without merging")
        elif info["status"] != "working" and \
                (info["status"] != old_status or str(info["at"]) != old_at):
            new.append(f"`{c['id']}` reported `{info['status']}`: `{info['line']}`")
        c["seen"] = f"{pr}|{info['status']}|{info['at']}"
    for line in new:
        add_news(rec, line)
    return new


def rollup(own, sections):
    """The most urgent column among the epic's own and its children's sections, or None."""
    present = {own, *sections}
    return next((col for col in COLUMNS if col in present), None)


def counts(rec, sections_by_id):
    """The per-state tally of the epic card. A started session is counted in its
    column (running when the board gave none)."""
    out = dict.fromkeys(COUNTS, 0)
    out["total"] = len(rec["children"])
    for c in rec["children"]:
        state = c["state"]
        if state == "started":
            state = sections_by_id.get(c["id"]) or "running"
        out[state] += 1
    return out


def stage(rec, running, report):
    """An epic's overall state, for its card and the prompter. The orchestrator's report
    says only whether it called the end; the rest counts the sessions, so it holds while
    the orchestrator is silent. -> {"id", "head", "progress", "next", "who", "text"}."""
    planned = [c for c in rec["children"] if c["state"] not in ("proposed", "gone")]
    total = len(planned)
    proposed = sum(1 for c in rec["children"] if c["state"] == "proposed")
    if total == 0:
        if proposed and running:
            return _stage("planning", "Writing the plan", f"{proposed} proposed so far", None,
                          "orchestrator")
        if proposed:
            return _stage("plan", "Plan ready", _sessions(proposed), "you approve it", "you")
        if rec.get("approved_at"):
            return _stage("none", "No sessions left", None, "the orchestrator is next",
                          "orchestrator")
        return _stage("assessing", "Assessing the issue", None, None, "orchestrator")

    merged = sum(1 for c in planned if c["state"] == "merged")
    statuses = [_status(c) for c in planned if c["state"] == "started"]
    ready = merged + statuses.count("ready")
    held = statuses.count("held")
    stuck = sum(1 for s in statuses if s in STUCK)
    active = sum(1 for c in planned if c["state"] in ("queued", "starting")) \
        + statuses.count("working")
    last = report.get("state")
    first = next((ln.strip() for ln in (report.get("msg") or "").splitlines() if ln.strip()), "")
    publish = last == "blocked" and first.lower().startswith(
        ("ready to publish", "your next step:"))
    orch_stuck = not running and not publish and last in ("blocked", "failed", "stalled", "capped")
    if merged == total:
        sid, head = "merged", "All merged"
    elif merged:
        sid, head = "publishing", "Publishing"
    else:
        sid, head = "building", "Building"
    progress = f"{merged}/{total} merged" if merged else f"{ready}/{total} ready"

    if stuck:
        nxt = "1 session needs you" if stuck == 1 else f"{stuck} sessions need you"
        return _stage(sid, head, progress, nxt, "you")
    if proposed and not running:
        nxt = ("you approve 1 more session" if proposed == 1
               else f"you approve {proposed} more sessions")
        return _stage(sid, head, progress, nxt, "you")
    if orch_stuck:
        return _stage(sid, head, progress, "the orchestrator needs you", "you")
    if last == "ready":
        return _stage("finished", "Finished", f"{merged}/{total} merged", "you close the issue",
                      "you")
    if active:
        return _stage(sid, head, progress, "sessions at work", "sessions")
    if publish and not merged:
        return _stage("publish", "Ready to publish", f"{ready + held}/{total} ready",
                      "you merge and release", "you")
    if publish:
        return _stage(sid, head, progress, "you do the steps left", "you")
    if merged == total:
        return _stage(sid, head, progress, "the orchestrator wraps up", "orchestrator")
    return _stage(sid, head, progress, "the orchestrator is next", "orchestrator")


STUCK = ("blocked", "failed", "stalled", "capped", "closed")


def _status(c):
    """A started session's status: the second field of its `seen`, `working` until it reports."""
    return (c.get("seen") or "||").split("|", 2)[1] or "working"


def _sessions(n):
    return "1 session" if n == 1 else f"{n} sessions"


def _stage(sid, head, progress, nxt, who):
    text = " · ".join(part for part in (head, progress, nxt) if part)
    return {"id": sid, "head": head, "progress": progress, "next": nxt, "who": who,
            "text": text}
