import { test } from "node:test";
import assert from "node:assert/strict";
import { epicView, epicGrant, EPIC_LINES, chatTerminal } from "../model.js";

const A = "vocdoni/vocdoni-app";
const S = "vocdoni/saas-backend";
const kid = (id, repo, title, state, x = {}) => ({
  id, repo, title, state, tracked: false, key: null, label: null, kind: null, agent: null,
  checks: null, why: null, note: null, error: null, queue: null, session: null, ...x,
});
const tracked = (id, repo, title, state, key, label, kind, agent, checks, x = {}) =>
  kid(id, repo, title, state, { tracked: true, key, label, kind, agent, checks, session: "tb1", ...x });
const counts = (children) => {
  const c = {
    total: children.length, proposed: 0, approved: 0, queued: 0, starting: 0, failed: 0,
    running: 0, needs: 0, hold: 0, done: 0, merged: 0, gone: 0,
  };
  for (const k of children) c[k.state] += 1;
  return c;
};
const entry = (o, children, approved = true) => ({
  key: `${A}!1861`, label: "vocdoni-app!1861", title: "Memberbase 2.0", section: "running",
  kind: "WORKING", agent: "running", report: null, note: "", actions: [], quiet_s: 1, ...o,
  epic: { approved, limit: 3, counts: counts(children), children },
});
const plan5 = [
  kid("labels-api", S, "Labels API", "proposed"), kid("members-shell", A, "Members shell", "proposed"),
  kid("members-import", A, "CSV import", "proposed"), kid("census", A, "Census builder", "proposed"),
  kid("activity", A, "Activity tab", "proposed"),
];
const live = [
  kid("labels-api", S, "Labels API", "merged", { key: `${S}#996`, label: "saas-backend#996" }),
  tracked("members-shell", A, "Members shell", "running", `${A}#2216`, "vocdoni-app#2216 +1", "WORKING", "running", "pass"),
  tracked("members-import", A, "CSV import", "needs", `${A}#2217`, "vocdoni-app#2217", "BLOCKED", "idle", null,
    { why: "agent is blocked", note: "keep the column order?" }),
  kid("activity", A, "Activity tab", "queued", { key: `${A}!2219` }),
];

test("a card without epic, or with epic null, has no epic view", () => {
  assert.equal(epicView({ key: "o/r#1", kind: "WORKING", section: "running" }), null);
  assert.equal(epicView({ key: "o/r#1", kind: "WORKING", section: "running", epic: null }), null);
});

test("a still-assessing epic says so with no rollup and no bar", () => {
  const v = epicView(entry({ report: null }, []));
  assert.deepEqual(v.pill, { text: "epic", tone: "muted" });
  assert.equal(v.empty, true);
  assert.equal(v.rollup, null);
  assert.equal(v.bar, null);
  assert.deepEqual(v.lines, []);
});

test("a plan waiting for approval: amber pill, banner naming the number, no rollup while it waits", () => {
  const v = epicView(entry({ report: "blocked", agent: "idle", note: "plan ready" }, plan5, false));
  assert.deepEqual(v.pill, { text: "◇ plan ready", tone: "working", tint: "40" });
  assert.equal(v.waiting, true);
  assert.deepEqual(v.status, { text: "waiting for your approval", tone: "working" });
  assert.deepEqual(v.banner, {
    head: "Plan ready: 5 sessions",
    body: "Nothing starts until you approve it.",
    how: "Say in the prompter, your chat with Octopilot: approve 1861. The orchestrator's own session (v) is not the place to answer.",
  });
  assert.equal(v.plan, null);
  assert.equal(v.rollup, null);
  assert.equal(v.bar, null);
  assert.equal(v.lines.length, 5);
});

test("a waiting plan with a plan action: the banner points at p, the epic's own chat", () => {
  const plan = { id: "plan", key: "p", label: "epic chat", confirm: null };
  const v = epicView(entry({ report: "blocked", agent: "idle", note: "plan ready", actions: [plan] }, plan5, false));
  assert.equal(v.plan.id, "plan");
  assert.equal(
    v.banner.how,
    "p opens this epic's own chat, which shows the plan. Answer yes there, not in the orchestrator's session (v) or the prompter (a).",
  );
});

test("the chat's agent name is the epic's chat, null when the entry has none", () => {
  const withChat = entry({}, live);
  withChat.epic.chat = { agent: "chat-app-1861" };
  assert.equal(epicView(withChat).chat, "chat-app-1861");
  assert.equal(epicView(entry({}, live)).chat, null);
});

test("the epic's chat terminal is the one labelled with its agent, on the machine that holds it", () => {
  const terms = [
    { address: "m1/t1", labels: { "octopilot.agent": "chat-app-1861" } },
    { address: "m2/t9", labels: { "octopilot.agent": "chat-app-1861" } },
    { address: "m1/t3", labels: { "octopilot.agent": "octopilot-prompter" } },
    { address: "m1/t4" },
  ];
  assert.equal(chatTerminal(terms, "m1", "chat-app-1861"), terms[0]);
  assert.equal(chatTerminal(terms, "m2", "chat-app-1861"), terms[1]);
  assert.equal(chatTerminal(terms, "m1", "octopilot-prompter"), terms[2]);
  assert.equal(chatTerminal(terms, "m3", "chat-app-1861"), null);
  assert.equal(chatTerminal(terms, "m1", "chat-app-9"), null);
  assert.equal(chatTerminal([], "m1", "chat-app-1861"), null);
});

test("proposals after an approval read as more, not as a new plan", () => {
  const v = epicView(entry({ agent: "idle" }, [...live, kid("rate", S, "Rate limits", "proposed")]));
  assert.equal(v.banner.head, "1 more session proposed");
  assert.equal(v.banner.body, "They start only once you approve them.");
});

test("a running epic: needs pill, rollup in order, bar by group", () => {
  const v = epicView(entry({ report: "held", agent: "idle", section: "needs", kind: "HOLD" }, live));
  assert.deepEqual(v.pill, { text: "● 1 needs you", tone: "blocked", tint: "40" });
  assert.deepEqual(v.status, { text: "waiting on sessions", tone: null });
  assert.deepEqual(v.rollup.map((p) => p.text), [
    "1/4 done", "1 needs you", "1 running", "1 queued",
  ]);
  assert.deepEqual(v.bar.map((s) => [s.tone, s.n]), [["done", 1], ["blocked", 1], ["working", 1], ["input", 1]]);
});

test("the done part is foreground, the problems blocked, the rest muted", () => {
  const v = epicView(entry({}, live));
  assert.deepEqual(v.rollup[0], { text: "1/4 done", tone: "foreground" });
  assert.equal(v.rollup[1].tone, "blocked");
  assert.equal(v.rollup[2].tone, undefined);
});

test("a gone session leaves the denominator", () => {
  const v = epicView(entry({}, [...live, kid("old", A, "Legacy", "gone", { key: `${A}#2190`, label: "vocdoni-app#2190" })]));
  assert.equal(v.rollup[0].text, "1/4 done");
  assert.equal(v.rollup.at(-1).text, "1 gone");
  assert.equal(v.lines.at(-1).struck, true);
});

test("a finished epic is all done, its ack and its finished status", () => {
  const done = live.map((k) => ({ ...k, state: "merged", tracked: false }));
  const v = epicView(entry({ kind: "READY", section: "needs", report: "ready", agent: "idle" }, done));
  assert.deepEqual(v.pill, { text: "✓ all done", tone: "done" });
  assert.deepEqual(v.status, { text: "epic finished", tone: "done" });
  assert.equal(v.finished, true);
  assert.equal(v.rollup[0].text, "4/4 done");
});

// The engine's stage on the entry, as view.json carries it (no at).
const staged = (stage) => {
  const e = entry({}, live);
  e.epic.stage = { progress: "1/4 merged", next: "1 session needs you", who: "you", text: "", ...stage };
  return e;
};

test("the stage line carries head, progress and next; you is set when it waits on the user", () => {
  const v = epicView(staged({ id: "publishing", head: "Publishing" }));
  assert.deepEqual(v.stage, { head: "Publishing", progress: "1/4 merged", next: "1 session needs you", you: true });
});

test("a stage that waits on the sessions is not you", () => {
  const v = epicView(staged({ id: "building", head: "Building", progress: "2/4 ready", next: "sessions at work", who: "sessions" }));
  assert.deepEqual(v.stage, { head: "Building", progress: "2/4 ready", next: "sessions at work", you: false });
});

test("a stage with no progress or next draws its head alone", () => {
  const v = epicView(staged({ id: "publishing", head: "Publishing", progress: null, next: null, who: "orchestrator" }));
  assert.deepEqual(v.stage, { head: "Publishing", progress: null, next: null, you: false });
});

test("the assessing, planning and plan stages draw no line", () => {
  for (const id of ["assessing", "planning", "plan"]) {
    assert.equal(epicView(staged({ id, head: "Head" })).stage, null, id);
  }
});

test("an entry with no stage field, as from an older backend, draws no line", () => {
  assert.equal(epicView(entry({}, live)).stage, null);
});

test("the Done column keeps no lines and says what it hides", () => {
  const v = epicView(entry({ kind: "DONE", section: "done", agent: "idle" }, live.map((k) => ({ ...k, state: "merged" }))));
  assert.deepEqual(v.lines, []);
  assert.equal(v.more, "4 sessions: 4 merged");
  assert.equal(v.opened, false);
});

test("more than six sessions keep six with the problems first, in record order, and name the rest", () => {
  const many = [
    kid("m1", S, "one", "merged", { key: `${S}#1`, label: "saas-backend#1" }),
    kid("m2", A, "two", "merged", { key: `${A}#2`, label: "vocdoni-app#2" }),
    tracked("n", A, "needs", "needs", `${A}#3`, "vocdoni-app#3", "BLOCKED", "idle", null, { why: "why", note: "n" }),
    tracked("r", A, "run", "running", `${A}#4`, "vocdoni-app#4", "WORKING", "running", null),
    kid("g1", A, "gone", "gone", { key: `${A}#5`, label: "vocdoni-app#5" }),
    kid("p1", A, "p1", "proposed"), kid("p2", A, "p2", "proposed"), kid("p3", A, "p3", "proposed"),
    kid("p4", A, "p4", "proposed"),
  ];
  const v = epicView(entry({ report: "held", agent: "idle" }, many));
  assert.equal(EPIC_LINES, 6);
  assert.deepEqual(v.lines.map((l) => l.title), ["needs", "run", "p1", "p2", "p3", "p4"]);
  assert.equal(v.lines.length, 6);
  assert.ok(v.lines.some((l) => l.title === "needs"));
  assert.equal(v.more, "+3 more: 2 merged, 1 gone");
  assert.equal(v.opened, false);
});

test("the fold opens every line and then offers show fewer", () => {
  const many = Array.from({ length: 8 }, (_, i) => kid(`p${i}`, A, `p${i}`, "proposed"));
  const closed = epicView(entry({ agent: "idle" }, many));
  assert.equal(closed.lines.length, 6);
  const open = epicView(entry({ agent: "idle" }, many), true);
  assert.equal(open.lines.length, 8);
  assert.equal(open.more, "show fewer");
  assert.equal(open.opened, true);
});

test("the repo is drawn only when it differs from the epic's own", () => {
  const v = epicView(entry({}, live));
  const [merged, running, needs, queued] = v.lines;
  assert.deepEqual([merged.rp, merged.rf], ["saas-backend", "#996"]);
  assert.deepEqual([running.rp, running.rf], ["", "#2216 +1"]);
  assert.deepEqual([needs.rp, needs.rf], ["", "#2217"]);
  assert.equal(queued.keyed, true);
  assert.equal(queued.rp, "");
});

test("a child with no key shows its repo name, in the bare form", () => {
  const v = epicView(entry({}, [kid("x", S, "Labels API", "proposed")]));
  assert.deepEqual([v.lines[0].keyed, v.lines[0].rp, v.lines[0].rf], [false, "saas-backend", ""]);
});

test("a needs line carries why and note; a failed line its error and no pill", () => {
  const v = epicView(entry({ agent: "idle" }, [
    tracked("n", A, "CSV", "needs", `${A}#2217`, "vocdoni-app#2217", "BLOCKED", "idle", null, { why: "agent is blocked", note: "pick one" }),
    kid("f", S, "Activity", "failed", { key: `${S}!1002`, error: "no clone" }),
  ]));
  const [need, failed] = v.lines;
  assert.equal(need.problem, true);
  assert.equal(need.lead, "agent is blocked");
  assert.equal(need.detail, "pick one");
  assert.equal(need.word, "needs you");
  assert.equal(failed.problem, true);
  assert.equal(failed.detail, "no clone");
  assert.equal(failed.word, "start failed");
  assert.equal(v.pill.text, "● 1 needs you");
  assert.equal(v.rollup.some((p) => p.text === "1 failed" && p.tone === "blocked"), true);
});

test("the running and starting words come from the queue, else the kind", () => {
  const v = epicView(entry({}, [
    tracked("r", A, "run", "running", `${A}#1`, "vocdoni-app#1", "REVIEW", "running", null),
    kid("s", A, "start", "starting", { key: `${A}!2`, queue: { ahead: 1, label: "waits for a slot, 1 ahead" } }),
  ]));
  assert.equal(v.lines[0].word, "review");
  assert.equal(v.lines[1].word, "waits for a slot, 1 ahead");
});

test("only a tracked child with a session is clickable, and its CI is drawn when it has checks", () => {
  const v = epicView(entry({}, live));
  assert.equal(v.lines[1].click, true);
  assert.equal(v.lines[1].ci[0], "CI ✓");
  assert.equal(v.lines[3].click, false);
  assert.equal(v.lines[3].ci, null);
});

test("a count the engine left out reads as zero", () => {
  const v = epicView({ key: `${A}!1`, kind: "WORKING", section: "running", agent: "idle", epic: { children: [] } });
  assert.equal(v.empty, true);
  assert.equal(v.pill.text, "epic");
});

test("an unknown child state draws as a muted question mark and ranks last", () => {
  const v = epicView(entry({}, [
    kid("odd", A, "Odd state", "waiting-for-a-cat"),
    kid("gone", A, "Gone", "gone", { key: `${A}#9`, label: "vocdoni-app#9" }),
    kid("needs", A, "Needs", "needs", { key: `${A}#10`, label: "vocdoni-app#10", tracked: true, session: "tb1", why: "why" }),
  ]));
  // Lines stay in record order; the rank only decides which ones a full card keeps.
  assert.deepEqual(v.lines.map((l) => [l.mark, l.word, l.tone]), [
    ["?", "waiting-for-a-cat", "muted"],
    ["–", "gone", "muted"],
    ["●", "needs you", "blocked"],
  ]);
  assert.equal(v.more, null);
});

test("an unknown state left out of the lines is named in the more line, last", () => {
  const many = [
    ...Array.from({ length: 6 }, (_, i) => kid(`p${i}`, A, `p${i}`, "proposed")),
    kid("odd", A, "Odd", "mystery"),
  ];
  const v = epicView(entry({ agent: "idle" }, many));
  assert.equal(v.lines.length, 6);
  assert.equal(v.more, "+1 more: 1 mystery");
});

test("a child with a null repo and no label or key draws with no repo name and does not throw", () => {
  const v = epicView(entry({}, [kid("nowhere", null, "Loose", "proposed")]));
  assert.deepEqual([v.lines[0].rp, v.lines[0].rf, v.lines[0].keyed], ["", "", false]);
  assert.equal(v.lines[0].title, "Loose");
});

test("counts that are null or text read as 0, so the rollup and bar never get a nil", () => {
  const v = epicView({
    key: `${A}!1`, kind: "WORKING", section: "running", agent: "idle", report: null, note: "",
    epic: { approved: true, counts: { total: null, proposed: null, merged: "2", running: "x", needs: undefined }, children: [] },
  });
  assert.equal(v.rollup, null);
  assert.equal(v.bar, null);
  assert.equal(v.empty, true);
  assert.equal(v.pill.text, "epic");
});

test("empty is decided by the children, not by the counts", () => {
  const v = epicView({
    key: `${A}!1`, kind: "WORKING", section: "running", agent: "running", report: null, note: "",
    epic: { approved: false, counts: { total: 0 }, children: [kid("x", S, "X", "proposed")] },
  });
  assert.equal(v.empty, false);
});

test("an epic card offers its reset rounds button when grant is among its actions, only then", () => {
  const grant = { id: "grant", key: "R", label: "reset rounds", confirm: "press R again to reset the rounds of api#77 to 0/5 (its agent carries on)" };
  assert.equal(epicGrant(entry({ actions: [grant] }, live)), grant);
  assert.equal(epicGrant(entry({ actions: [] }, live)), null);
  assert.equal(epicGrant({ key: `${A}#1`, actions: [grant] }), null);
});
