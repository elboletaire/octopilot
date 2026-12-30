// The dashboard's view model: view.json arranged the way the board and the
// Pick next tree show it. No Herdr calls here, so the keys and cards read the
// same numbers the TUI does.

import { addressOn, machineOfAddress } from "./machine.js";

export const REPO_PREFIX = "repo:";
// A second press of the same action within this window confirms it (CONFIRM_SECS).
export const CONFIRM_MS = 4000;
export const FLASH_MS = 6000;
// A view.json older than this has no headless dashboard writing it (CONTRACT.md).
export const STALE_S = 15;
// The kitchen-closed dialog cancels itself after this long (KITCHEN_SECS).
export const KITCHEN_S = 15;
// Global keys, and the view.json global action ids they stand for.
export const GLOBAL_KEYS = {
  r: ["refresh"], P: ["pause", "resume"], i: ["investigate"], a: ["prompter"],
};
// Keys the selected row's own actions answer to: with a repo header selected
// they say so instead of doing nothing.
export const ROW_KEYS = ["v", "t", "o", "g", "n", "R", "e", "x", "z", "b", "d", "p", "delete", "enter"];

export const AGENT_GLYPH = {
  running: ["◐", "working"], waiting: ["⏸", "blocked"], idle: ["○", "dim"],
  stopped: ["■", "dim"], error: ["✗", "blocked"],
};
// The PR's checks, labelled CI so a pass isn't read as the agent's state; no checks, no mark.
export const CI_GLYPH = {
  pass: ["CI ✓", "done"], fail: ["CI ✗", "blocked"], pending: ["CI ⏳", "working"],
};

export const repoKey = (slug) => REPO_PREFIX + slug;
export const slugOf = (key) => key.slice(REPO_PREFIX.length);
export const isRepoKey = (key) => Boolean(key) && key.startsWith(REPO_PREFIX);

// dashboard.py's ago(): 12s, 5m, 2h05, 3d.
export function ago(secs) {
  if (secs == null) return "–";
  const s = Math.max(0, Math.floor(secs));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}`;
  return `${Math.floor(s / 86400)}d`;
}

// Seconds since view.json was written, so ages keep counting between writes.
export const elapsed = (view, now) => Math.max(0, now / 1000 - (view.generated_at ?? 0));
export const liveAge = (secs, view, now) => (secs == null ? null : secs + elapsed(view, now));
export const isStale = (view, now) => elapsed(view, now) > STALE_S;

// The header's GitHub text, { head, rest }: the refusal's label, split so that a narrow pane cuts
// what it affects and never until when it lasts, or else the snapshot's age.
export function githubText(gh, elapsedSecs) {
  if (gh.refused) {
    const [head, ...rest] = gh.refused.label.split(" · ");
    return { head, rest: rest.length ? ` · ${rest.join(" · ")}` : null };
  }
  const age = gh.age_s == null ? null : gh.age_s + elapsedSecs;
  return { head: gh.state === "none" || age == null ? "GitHub: no snapshot yet" : `GitHub ${ago(age)} ago`, rest: null };
}

// The card's mark on a row kept from an unread GitHub; null for a row read this tick, or from an older backend.
export function staleMark(e, view, now) {
  if (!e.stale) return null;
  const age = liveAge(e.stale_s, view, now);
  return age == null ? "◌ not read yet" : `◌ ${ago(age)} old`;
}

// The header's engine label (CONTRACT.md header.engine), or null for a view with no
// engine block (one written before the header had it, still on disk during a switch).
export function engineLabel(engine, view, now) {
  if (!engine) return null;
  const since = liveAge(engine.since_s, view, now);
  if (engine.state === "stale") return { text: `engine running ${ago(since)}+ (hung?)`, tone: "blocked" };
  if (engine.mode === "off") return { text: "engine off here", tone: "dim" };
  if (engine.state === "acting") return { text: `⏭ acting ${ago(since)}`, tone: "working" };
  if (engine.mode === "plan") return { text: "engine plan (logs only)", tone: "dim" };
  return { text: "engine on", tone: "dim" };
}

// The board's columns in this order, found by id; a column with any other id is skipped
// (CONTRACT.md).
const COLUMN_ORDER = ["running", "needs", "hold", "done"];

// Board columns with the rows they show, and the Pick next tree as the lines it draws, plus
// every key the cursor can stand on, in the order j/k walk them. Done is left out until D
// toggles it, so the other columns take its width.
export function arrange(view, { showDone, expanded }) {
  const columns = COLUMN_ORDER.flatMap((id) => {
    const c = view.columns.find((x) => x.id === id);
    if (!c || (id === "done" && !showDone)) return [];
    return [{ ...c, shown: c.entries }];
  });
  const order = columns.flatMap((c) => c.shown.map((e) => e.key));
  const repoOf = {};
  const tree = [];
  for (const group of view.pick ?? []) {
    const key = repoKey(group.repo);
    const open = expanded.has(group.repo);
    tree.push({ kind: "repo", key, slug: group.repo, entries: group.entries, open });
    order.push(key);
    for (const e of group.entries) repoOf[e.key] = key;
    if (!open) continue;
    group.entries.forEach((e, i) => {
      tree.push({ kind: "row", key: e.key, entry: e, last: i === group.entries.length - 1 });
      order.push(e.key);
    });
  }
  return { columns, tree, repoOf, selectable: [...new Set(order)] };
}

// The cursor stays where it is; a row hidden by its repo's fold falls back to
// that repo's header, and anything gone falls back to the first row.
export function resolveSel(sel, arr) {
  if (arr.selectable.includes(sel)) return sel;
  const header = arr.repoOf[sel];
  if (header && arr.selectable.includes(header)) return header;
  return arr.selectable[0] ?? null;
}

// The engine's next action on a card (CONTRACT.md, Engine badge), or null when none is pending.
export function engineBadge(engine) {
  if (!engine) return null;
  return `⏭ ${engine.label}`;
}

// A card's queue badge (CONTRACT.md, queue): its wait for a slot, null when it is not queued.
export function queueBadge(e) {
  return e.queue ? `⏳ ${e.queue.label}` : null;
}

// The badge a card shows beside its agent state: the queue's wait while it is queued (the engine
// has nothing more to show then), else the engine's next action.
export function cardBadge(e) {
  return queueBadge(e) ?? engineBadge(e.engine);
}

// The header's slot count (CONTRACT.md, header.slots and header.queued), or null when the header
// has none. header.running is the Running column's count, so a view without slots counts active.
export function slotsLabel(h) {
  const slots = h.slots ?? h.active;
  if (slots == null) return null;
  // A view from before slots_epics has none: the count then has no epic part.
  const epics = h.slots_epics > 0 ? ` (${h.slots_epics} in epics)` : "";
  const untracked = h.untracked ? ` (+${h.untracked} untracked)` : "";
  const queued = h.queued > 0 ? ` · ${h.queued} queued` : "";
  return `${slots}/${h.max_active} active${epics}${untracked}${queued}`;
}

// A card's rebase pill (CONTRACT.md, rebase): null when the card has none.
export function rebaseBadge(rebase) {
  if (!rebase) return null;
  return { text: rebase.label, tone: rebase.state === "running" ? "accent" : "working" };
}

// The pill a card shows for its rebase: none while its engine badge already says rebasing.
export function rebasePill(e) {
  return e.engine?.action === "rebase" ? null : rebaseBadge(e.rebase);
}

// A card's hold line (CONTRACT.md, hold): who holds it and why, the reason left out when none was given.
export function holdLabel(hold) {
  if (!hold) return null;
  return hold.reason ? `on hold: ${hold.by} — ${hold.reason}` : `on hold: ${hold.by}`;
}

// A CAPPED card's round limit (CONTRACT.md, cap): its label, why it stopped and the action
// that clears it, null when the row has none. null for a card without a cap.
export function capView(e) {
  if (!e.cap) return null;
  return { label: e.cap.label, reason: e.cap.reason, action: e.actions?.find((a) => a.id === e.cap.action) ?? null };
}

// A closed card's marker: the pill, the struck label (not for a closed stack layer),
// the reason and the remove action (null when the row cannot be removed).
export function closedView(e) {
  if (!e.closed) return null;
  return { text: "✕ " + e.closed.label, reason: e.closed.reason, struck: !e.closed.layer,
    action: e.actions?.find((a) => a.id === e.closed.action) ?? null };
}

// A drafted review's verdict: the pill's text and tone (CONTRACT.md, Entry review). The colour only
// reinforces the glyph and word.
const VERDICT = {
  approve: { text: "✓ approve", tone: "done" },
  changes: { text: "± changes", tone: "blocked" },
  mixed: { text: "± mixed", tone: "working" },
};
const REVIEW_TONE = { ready: "foreground", stale: "working", publishing: "accent" };
// A stack shows this many layer lines, then "+N more layers".
const LAYER_LINES = 3;

// "" for none, else "1 comment" or "N comments".
const commentsText = (n) => (n ? `${n} comment${n === 1 ? "" : "s"}` : "");

// A card's review view (CONTRACT.md, Entry review), null without a draft. Layer lines are for a stack
// only; the button is null while publishing.
export function reviewView(e) {
  const r = e.review;
  if (!r) return null;
  const stack = (r.layers ?? []).length > 1;
  const layers = stack ? r.layers.slice(0, LAYER_LINES).map((l) => {
    const v = l.event === "APPROVE" ? VERDICT.approve : VERDICT.changes;
    return { pr: `#${l.pr}`, tone: v.tone, verdict: v.text, comments: commentsText(l.comments), moved: Boolean(l.stale) };
  }) : [];
  const more = stack && r.layers.length > LAYER_LINES ? `+${r.layers.length - LAYER_LINES} more layers` : null;
  const verdict = VERDICT[r.verdict] ?? VERDICT.mixed;
  const button = { ready: "read & publish", stale: "read & update" }[r.state] ?? null;
  return {
    state: r.state,
    label: r.label,
    statusTone: REVIEW_TONE[r.state] ?? "muted",
    pill: verdict,
    comments: commentsText(r.comments),
    layers,
    more,
    button,
    action: e.actions?.find((a) => a.id === r.action) ?? null,
  };
}

// The draft reader's grace: y and its publish button ignore the presses in the first moments after it opens.
export const DRAFT_GRACE_MS = 500;

// Whether the draft reader may publish now: a loaded draft not already publishing, past the grace
// period, with no press in flight.
export function canPublish({ review, loaded, busy, openedAt, now }) {
  const rv = reviewView({ review });
  return Boolean(rv) && rv.state !== "publishing" && loaded && !busy && now - openedAt >= DRAFT_GRACE_MS;
}

// The session lines an epic card shows at most, unless its fold is open.
export const EPIC_LINES = 6;
// The stage ids the card leaves out: the plan block and the empty line already say them.
const STAGE_QUIET = ["assessing", "planning", "plan"];
// A child's mark, GUI tone and word; "" when the line has no word.
const EPIC_STATE = {
  proposed: ["◇", "working", ""], approved: ["◆", "muted", "approved"], queued: ["⏳", "muted", "queued"],
  starting: ["⏭", "working", "starting"], failed: ["✗", "blocked", "start failed"], running: ["◐", "working", ""],
  needs: ["●", "blocked", "needs you"], hold: ["‖", "accent", "on hold"], done: ["✓", "done", "done"],
  merged: ["✓", "done", "merged"], gone: ["–", "muted", "gone"],
};
// The order that decides which lines a full card keeps and what its "+N more" names; the lines
// themselves stay in record order.
const EPIC_ORDER = ["needs", "failed", "running", "starting", "hold", "proposed", "queued", "approved", "done", "merged", "gone"];
const EPIC_COUNTS = ["total", "proposed", "approved", "queued", "starting", "failed", "running", "needs", "hold", "done", "merged", "gone"];
const EPIC_WORD = {
  needs: "needs you", failed: "failed", running: "running", starting: "starting", hold: "on hold",
  proposed: "proposed", queued: "queued", approved: "approved", done: "done", merged: "merged", gone: "gone",
};
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
// An unknown state ranks after the known ones, so it is the first to be left out.
const rank = (state) => (EPIC_ORDER.includes(state) ? EPIC_ORDER.indexOf(state) : EPIC_ORDER.length);
// Only the one-needs-you form is "needs"; every other count reads "need you".
const count = (n, state) => (state === "needs" ? plural(n, "needs you", "need you") : `${n} ${EPIC_WORD[state] ?? state}`);
const tally = (states) => [...new Set(states)].sort((a, b) => rank(a) - rank(b))
  .map((s) => count(states.filter((x) => x === s).length, s)).join(", ");

// A child's line: its label split at the first # or ! into repo and ref, the repo left out in the epic's own repo.
function epicLine(k, repo) {
  const [glyph, tone, word] = EPIC_STATE[k.state] ?? ["?", "muted", k.state ?? ""];
  const label = k.label ?? (k.key ? k.key.split("/")[1] : null);
  const at = label ? label.search(/[#!]/) : -1;
  const shortRepo = (k.repo ?? "").split("/")[1] ?? "";
  const rp = k.repo === repo ? "" : !label ? shortRepo : at < 0 ? label : label.slice(0, at);
  const rf = label && at >= 0 ? label.slice(at) : "";
  const quiet = ["merged", "gone", "done"].includes(k.state);
  return {
    child: k,
    mark: k.state === "running" ? AGENT_GLYPH[k.agent]?.[0] ?? glyph : glyph,
    tone,
    word: k.state === "running" ? k.queue?.label ?? (k.kind ?? "").toLowerCase()
      : k.state === "starting" ? k.queue?.label ?? word : word,
    keyed: Boolean(label),
    rp,
    rf,
    title: k.title ?? "",
    ci: k.tracked ? CI_GLYPH[k.checks] ?? null : null,
    problem: k.state === "needs" || k.state === "failed",
    lead: k.state === "needs" ? k.why ?? null : null,
    detail: k.state === "needs" ? k.note ?? null : k.state === "failed" ? k.error ?? null : null,
    quiet,
    struck: k.state === "gone",
    click: Boolean(k.tracked && k.session),
  };
}

// The child's entry for focus: the epic's space and backend stand in where the child has none, so
// a child still opens when the orchestrator's own session is gone.
export function childEntry(e, child) {
  const backend = child.backend ?? e.backend ?? (isTabId(child.session) ? "hc" : null);
  return { ...child, space: child.space ?? e.space, backend };
}

// An epic card's view, null without Entry.epic. Everything the card draws is computed here, so the
// parts only place it.
export function epicView(e, open = false) {
  if (!e.epic) return null;
  const ep = e.epic;
  const kids = ep.children ?? [];
  // A count that is missing or not a number reads as 0, so no rollup part or bar gets a nil.
  const c = Object.fromEntries(EPIC_COUNTS.map((k) => [k, Number(ep.counts?.[k]) || 0]));
  const waiting = c.proposed > 0 && e.agent !== "running";
  const finished = e.kind === "READY" || e.kind === "DONE";
  const status = waiting ? { text: "waiting for your approval", tone: "working" }
    : e.kind === "READY" ? { text: "epic finished", tone: "done" }
      : e.report === "held" ? { text: "waiting on sessions", tone: null }
        : { text: e.kind.toLowerCase(), tone: null };
  const pill = waiting ? { text: "◇ plan ready", tone: "working", tint: "40" }
    : c.needs ? { text: `● ${count(c.needs, "needs")}`, tone: "blocked", tint: "40" }
      : finished ? { text: "✓ all done", tone: "done" }
        : { text: "epic", tone: "muted" };
  const done = c.merged + c.done;
  const of = c.total - c.gone;
  const parts = [{ text: `${done}/${of} done`, tone: "foreground" }];
  if (c.needs) parts.push({ text: count(c.needs, "needs"), tone: "blocked" });
  if (c.failed) parts.push({ text: count(c.failed, "failed"), tone: "blocked" });
  if (c.running) parts.push({ text: count(c.running, "running") });
  if (c.queued + c.starting) parts.push({ text: count(c.queued + c.starting, "queued") });
  if (c.hold) parts.push({ text: count(c.hold, "hold") });
  if (c.proposed) parts.push({ text: count(c.proposed, "proposed") });
  if (c.approved) parts.push({ text: count(c.approved, "approved") });
  if (c.gone) parts.push({ text: count(c.gone, "gone") });
  const rollup = c.total === 0 ? null
    : c.total === c.proposed ? (waiting ? null : [{ text: `${c.proposed} proposed so far` }]) : parts;
  const bar = rollup && c.total !== c.proposed ? [
    { n: done, tone: "done" }, { n: c.needs + c.failed, tone: "blocked" }, { n: c.running, tone: "working" },
    { n: c.hold, tone: "accent" }, { n: c.queued + c.starting + c.proposed + c.approved, tone: "input" },
  ].filter((s) => s.n) : null;

  // The overall state line, none while the issue is assessed or planned: those already say it.
  const stage = ep.stage && !STAGE_QUIET.includes(ep.stage.id) ? {
    head: ep.stage.head, progress: ep.stage.progress ?? null, next: ep.stage.next ?? null, you: ep.stage.who === "you",
  } : null;

  const limit = open ? kids.length : e.section === "done" ? 0 : EPIC_LINES;
  const byRank = (i) => rank(kids[i].state);
  const shown = new Set(kids.map((_, i) => i).sort((a, b) => byRank(a) - byRank(b) || a - b).slice(0, limit));
  const repo = e.key.split("!")[0];
  const lines = kids.filter((_, i) => shown.has(i)).map((k) => epicLine(k, repo));
  const hidden = kids.filter((_, i) => !shown.has(i)).map((k) => k.state);
  const more = hidden.length
    ? `${lines.length ? `+${hidden.length} more` : plural(hidden.length, "session", "sessions")}: ${tally(hidden)}`
    : open && kids.length > (e.section === "done" ? 0 : EPIC_LINES) ? "show fewer" : null;
  const num = e.key.slice(e.key.search(/[#!]/) + 1);
  const plan = (e.actions ?? []).find((a) => a.id === "plan") ?? null;
  const banner = waiting ? {
    head: ep.approved ? `${plural(c.proposed, "more session", "more sessions")} proposed`
      : `Plan ready: ${plural(c.proposed, "session", "sessions")}`,
    body: ep.approved ? "They start only once you approve them." : "Nothing starts until you approve it.",
    how: plan
      ? "p opens this epic's own chat, which shows the plan. Answer yes there, not in the orchestrator's session (v) or the prompter (a)."
      : `Say in the prompter, your chat with Octopilot: approve ${num}. The orchestrator's own session (v) is not the place to answer.`,
  } : null;
  return {
    status, pill, rollup, bar, stage, lines, more, banner, plan, waiting, chat: ep.chat?.agent ?? null,
    empty: kids.length === 0, finished: e.kind === "READY", opened: !hidden.length && more != null,
  };
}

// An epic card's reset rounds action (CONTRACT.md, grant): offered while one of its sessions is at
// the round limit, else null. A card without an epic has none here.
export function epicGrant(e) {
  if (!e.epic) return null;
  return (e.actions ?? []).find((a) => a.id === "grant") ?? null;
}

// The epic's chat terminal on the machine `on`, by its agent label; null while it is not there.
export function chatTerminal(terminals, on, agent) {
  return terminals.find((x) => x.labels?.["octopilot.agent"] === agent && machineOfAddress(x.address) === on) ?? null;
}

// A pick row's mark: its queue badge while the go waits, else its auto state (CONTRACT.md, Pick next).
// null when the row has neither.
export function pickMark(e) {
  const queued = queueBadge(e);
  if (queued) return { text: queued, tone: "working" };
  if (!e.auto) return null;
  const on = e.auto.state === "on";
  return { text: `${on ? "⏭" : "⏸"} ${e.auto.label}`, tone: on ? "working" : "muted" };
}

// The card's note, unless it only repeats the cap's reason.
export function noteBelowCap(e) {
  return e.cap && e.note === e.cap.reason ? null : e.note;
}

// The pane of a mod when it is the only one in the window, else null (several copies
// cannot be told apart from panes()).
export function soloPane(panes, mod) {
  const mine = panes.filter((p) => p.mod === mod);
  return mine.length === 1 ? mine[0] : null;
}

// This copy's own pane: the one of its mod named for it (open-gui.sh names them), else
// the mod's only pane, else null.
export function ownPane(panes, mod, name) {
  return panes.find((p) => p.mod === mod && p.name === name) ?? soloPane(panes, mod);
}

// The id of the shown tab, from spaces().
export function shownTab(spaces) {
  return spaces.find((s) => s.active)?.tabs.find((t) => t.active)?.id ?? null;
}

// Whether a pane may take the keyboard: nothing has it, or no terminal and no other pane
// does (focused() as herdr reports it).
export function keyboardFree(f, pane) {
  return !f || (f.terminal == null && (f.pane == null || f.pane === pane));
}

export function entryOf(view, key) {
  if (!key || isRepoKey(key)) return null;
  for (const c of view.columns) {
    const e = c.entries.find((x) => x.key === key);
    if (e) return e;
  }
  for (const g of view.pick ?? []) {
    const e = g.entries.find((x) => x.key === key);
    if (e) return e;
  }
  return null;
}

export function stepSel(arr, sel, d) {
  const i = arr.selectable.indexOf(sel);
  const j = Math.max(0, Math.min(arr.selectable.length - 1, (i < 0 ? 0 : i) + d));
  return arr.selectable[j] ?? sel;
}

// h/l between board columns and then the pick tree, skipping empty ones.
export function jumpSel(arr, sel, d) {
  const groups = [...arr.columns.map((c) => c.shown.map((e) => e.key)), arr.tree.map((l) => l.key)];
  const cur = groups.findIndex((g) => g.includes(sel));
  if (cur < 0) return sel;
  let i = cur + d;
  while (i >= 0 && i < groups.length && !groups[i].length) i += d;
  return i >= 0 && i < groups.length ? groups[i][0] : sel;
}

// "2 issue · 1 your PR", in the order the kinds first appear.
export function pickSummary(entries) {
  const counts = new Map();
  for (const e of entries) counts.set(e.pick_kind, (counts.get(e.pick_kind) ?? 0) + 1);
  return [...counts].map(([kind, n]) => `${n} ${kind}`).join(" · ");
}

// The key a keypress names: printable text as typed (so D is shift-d), else
// the key's own name. Chords with ctrl, alt or cmd belong to Herdr.
export function keyName(e) {
  const m = e.modifiers ?? {};
  if (m.control || m.alt || m.platform) return null;
  // Macs have no Delete key: Shift+Backspace is remove's alias.
  if (e.key === "backspace" && m.shift) return "delete";
  const ch = e.key_char;
  if (ch && ch.length === 1 && ch >= " " && ch !== "\x7f") return ch === " " ? "space" : ch;
  return e.key;
}

// Action keys come as "Delete", "Enter" or a single letter.
export const actionKey = (k) => (k.length === 1 ? k : k.toLowerCase());

// Why a parsed view.json can't be drawn, or null when it can.
export function viewError(v) {
  if (!v || typeof v !== "object" || v.v !== 1) return "view.json is not version 1";
  if (!Array.isArray(v.columns)) return "view.json has no columns";
  if (!v.header || typeof v.header !== "object") return "view.json has no header";
  return null;
}

// The shell's JSON answer: the last line of stdout.
export function parseAnswer(stdout) {
  const text = (stdout ?? "").trim();
  const line = text.split("\n").filter(Boolean).pop() ?? "";
  try {
    const j = JSON.parse(line);
    const answer = { ok: Boolean(j.ok), kitchen: Boolean(j.kitchen), message: String(j.message ?? "") };
    if (Array.isArray(j.holds)) answer.holds = j.holds.map(String);
    return answer;
  } catch {
    return { ok: false, kitchen: false, message: text || "no answer from octopilot" };
  }
}

// The --action args of a held start's second press. holds are the names the
// alert showed; without them (an older dashboard) only confirmed=1 is sent.
export function confirmArgs(args, holds) {
  return { ...(args ?? {}), confirmed: 1, ...(holds ? { holds: holds.join(",") } : {}) };
}

// A herdr-app tab id: `tb…`, or `w…:t…` in the TUI's form. Anything else is a space or workspace.
export const isTabId = (id) => /^tb/.test(id ?? "") || /^w[^:]+:t/.test(id ?? "");

// The remote epic chat is a hidden hc terminal: on a row of the herdr TUI there is none to peek, so
// the press says so instead of starting a tab on that machine. An unknown backend (no live session) passes.
export function chatBackendRefusal(entry, on) {
  return entry?.backend === "herdr" ? `this row lives in the herdr TUI on ${on}` : null;
}

// The herdr-app commands a remote row's focus or shell runs on machine `on` (see CONTRACT.md, Remote
// spaces). The space is entry.space, else the session when it is a space (an old-style session in
// its own space). A tab session is selected in its space, then as a tab. [] when no space is known.
export function remoteSteps(id, entry, on) {
  const session = entry.session ?? null;
  const space = entry.space ?? (isTabId(session) ? null : session);
  if (!space) return [];
  if (id === "shell") return [{ cmd: "tab.new", args: { space: `${on}/${space}`, folder: entry.path } }];
  const steps = [{ cmd: "space.select", args: { id: `${on}/${space}` } }];
  if (isTabId(session)) steps.push({ cmd: "tab.select", args: { id: `${on}/${session}` } });
  if (entry.pane) steps.push({ cmd: "agent.focus", args: { terminal: addressOn(on, entry.pane) } });
  return steps;
}
