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


def stage(rec, running, report, answered=()):
    """An epic's overall state: the orchestrator's report says whether it ended or waits on
    the user, the sessions give the rest. The `answered` ones (ids, by the user) count as at
    work, not stuck. -> {"id", "head", "progress", "next", "who", "text"}."""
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
    started = [c for c in planned if c["state"] == "started"]
    statuses = [session_status(c) for c in started if c["id"] not in answered]
    ready = merged + statuses.count("ready")
    held = statuses.count("held")
    stuck = sum(1 for s in statuses if s in STUCK)
    active = sum(1 for c in planned if c["state"] in ("queued", "starting")) \
        + sum(1 for c in started if c["id"] in answered or session_status(c) == "working")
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
STUCK_NEXT = re.compile(r"\d+ sessions? needs? you")
APPROVE_NEXT = re.compile(r"you approve \d+ more sessions?")


def session_status(c):
    """A started session's status: the second field of its `seen`, `working` until it reports."""
    return (c.get("seen") or "||").split("|", 2)[1] or "working"


def seen_at(c):
    """When a started session last reported: the third field of its `seen`, "" when none."""
    return (c.get("seen") or "||").split("|", 2)[2]


# A capped session is the orchestrator's to grant for this long, then it is the user's.
EPIC_CAP_GRACE_SECS = 20 * 60


def owned_caps(item, report, now, held=False):
    """The ids of the capped sessions the orchestrator still decides on: within the grace
    and before its report after both the cap and the news. Held, news dropped (news_held)
    or no session of its own: none. The stage, the notice and the card treat them as answered."""
    rec = item["epic"]
    if held or rec.get("news_held") or not item.get("session"):
        return set()
    news = int(rec.get("news_sent_at") or 0)
    out = set()
    for c in rec["children"]:
        if session_status(c) != "capped" or not seen_at(c).isdigit():
            continue
        cap = int(seen_at(c))
        # A report counts as the answer only once this cap's news has reached it.
        if now - cap < EPIC_CAP_GRACE_SECS \
                and (news < cap or int(report.get("at") or 0) <= news):
            out.add(c["id"])
    return out


def _sessions(n):
    return "1 session" if n == 1 else f"{n} sessions"


def _stage(sid, head, progress, nxt, who):
    text = " · ".join(part for part in (head, progress, nxt) if part)
    return {"id": sid, "head": head, "progress": progress, "next": nxt, "who": who,
            "text": text}


def own_keys(it, key):
    """The keys an epic is known by: its own, and the ones it was re-keyed from."""
    return [key, *(it.get("prev_keys") or [])]


def chat_of(rec):
    """The epic's own chat: its agent, claude session and herdr tab, the notices posted
    into it (the last 20) and the plan it was last shown (decision 4)."""
    return rec.setdefault("chat", {"agent": None, "session": None, "tab": None,
                                   "noticed": [], "shown": None})


def first_line(report):
    """A report's first non-empty line, stripped; "" when it has none."""
    return next((ln.strip() for ln in (report.get("msg") or "").splitlines() if ln.strip()), "")


def plan_text(rec, label, report):
    """The plan the user reads in the epic's chat: each proposed session, the orchestrator's
    own words on what the user does at the end, and the sessions already approved. Rendered
    here, not composed by the model. None when nothing is proposed."""
    proposed = [c for c in rec["children"] if c["state"] == "proposed"]
    if not proposed:
        return None
    lines = [f'Plan of {label} "{rec["title"]}", rev {rev_of(rec)}']
    lines += [f"{n}. **{c['title']}** ({c['repo']}, {c['id']}): {c['summary']}"
              for n, c in enumerate(proposed, 1)]
    lines.append("")
    plan_ready = report.get("state") == "blocked" \
        and first_line(report).lower().startswith("plan ready")
    end = [ln.strip() for ln in (report.get("msg") or "").splitlines()
           if plan_ready and ln.strip().startswith(("Order:", "At the end you:"))]
    lines += end
    if not any(ln.startswith("At the end you:") for ln in end):
        lines.append("(the orchestrator did not say what you will have to do at the end)")
    approved = [c["id"] for c in rec["children"] if c["state"] not in ("proposed", "gone")]
    if approved:
        lines.append("Already approved: " + ", ".join(approved))
    return "\n".join(lines)


def notice(rec, stage, report, answered=()):
    """The line the engine types into the epic's chat when the user is needed, as (key, text),
    or None. The first rule that holds wins; the engine posts each key once. `answered` as in
    stage: those sessions are left out of the stuck ones."""
    stage = stage or {}
    sid, nxt = stage.get("id"), stage.get("next") or ""
    proposed = [c for c in rec["children"] if c["state"] == "proposed"]
    rev = rev_of(rec)
    first = first_line(report)
    stuck_cs = [c for c in rec["children"] if c["state"] == "started"
                and session_status(c) in STUCK and c["id"] not in answered]
    stuck = sorted(c["id"] for c in stuck_cs)
    if sid == "finished":
        return (f"finished:{report.get('at')}",
                f"Epic finished: {stage.get('progress')}. Closing the issue is yours.")
    if stuck and STUCK_NEXT.fullmatch(nxt):
        # Keyed by the newest one, so a session stuck again is told, and an older one that
        # was answered is not a reason to tell the rest again.
        at, newest = max((seen_at(c), c["id"]) for c in stuck_cs)
        key = f"stuck:{newest}:{at}"
        ids = ", ".join(stuck)
        if len(stuck) == 1:
            return (key, f'1 session needs you: {ids}. Say "status" for what it asks.')
        return (key, f'{len(stuck)} sessions need you: {ids}. Say "status" for what each one asks.')
    if proposed and APPROVE_NEXT.fullmatch(nxt):
        n = len(proposed)
        return (f"plan:{rev}", f'{n} more {"session" if n == 1 else "sessions"} proposed '
                f'(rev {rev}). Say "plan" to read them.')
    if sid == "plan":
        return f"plan:{rev}", f'Plan ready: {_sessions(len(proposed))} (rev {rev}). ' \
                              'Say "plan" to read it.'
    if report.get("state") == "blocked" and first.lower().startswith("your next step:"):
        return f"step:{report.get('at')}", first
    if sid == "publish":
        return (f"publish:{rev}", "Ready to publish: everything works together on this machine. "
                'Say "status" for your steps.')
    if report.get("state") in ("blocked", "failed", "stalled", "capped") and first \
            and not proposed and not first.lower().startswith(("ready to publish", "plan ready")):
        if first.lower().startswith("your next step:"):
            return f"step:{report.get('at')}", first
        return (f"step:{report.get('at')}",
                f'The orchestrator needs you: {first}. Say "status" for the rest.')
    return None
