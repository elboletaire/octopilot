import { test } from "node:test";
import assert from "node:assert/strict";
import {
  arrange, resolveSel, engineBadge, holdLabel, capView, closedView, noteBelowCap, githubText, staleMark,
} from "../model.js";

const card = (key, extra = {}) => ({ key, open: true, ...extra });
const view = {
  columns: [
    { id: "done", entries: [card("d1", { open: false }), card("d2", { open: false })], hidden: 2 },
    { id: "orch", entries: [card("o1")] },
    { id: "hold", entries: [card("h1")] },
    { id: "needs", entries: [card("n1")] },
    { id: "running", entries: [card("r1")] },
  ],
  pick: [],
};
const none = { showDone: false, expanded: new Set() };

test("the board shows running, needs, hold and done in that order, whatever order view.json lists them", () => {
  const arr = arrange(view, { showDone: true, expanded: new Set() });
  assert.deepEqual(arr.columns.map((c) => c.id), ["running", "needs", "hold", "done"]);
});

test("a column with an unknown id is skipped, its cards are not selectable", () => {
  const arr = arrange(view, none);
  assert.ok(!arr.columns.some((c) => c.id === "orch"));
  assert.ok(!arr.selectable.includes("o1"));
  assert.deepEqual(arr.selectable, ["r1", "n1", "h1"]);
});

test("a view with no hold column still draws the other columns", () => {
  const arr = arrange({ ...view, columns: view.columns.filter((c) => c.id !== "hold") }, { showDone: true, expanded: new Set() });
  assert.deepEqual(arr.columns.map((c) => c.id), ["running", "needs", "done"]);
});

test("while Done is hidden its column is not in the board, so the others take its width", () => {
  const arr = arrange(view, none);
  assert.deepEqual(arr.columns.map((c) => c.id), ["running", "needs", "hold"]);
  assert.ok(!arr.selectable.includes("d1"));
});

test("D shows Done as a fourth column with its entries", () => {
  const arr = arrange(view, { showDone: true, expanded: new Set() });
  assert.deepEqual(arr.columns.map((c) => c.id), ["running", "needs", "hold", "done"]);
  const done = arr.columns.find((c) => c.id === "done");
  assert.deepEqual(done.shown.map((e) => e.key), ["d1", "d2"]);
});

test("a hidden Done card is never the cursor's row", () => {
  const arr = arrange(view, none);
  assert.equal(resolveSel("d1", arr), "r1");
});

test("the engine badge is the engine's label: a pause holds no engine action", () => {
  assert.equal(engineBadge({ action: "cleanup", label: "cleaning up" }), "⏭ cleaning up");
  assert.equal(engineBadge({ action: "review", label: "starting review" }), "⏭ starting review");
  assert.equal(engineBadge(null), null);
  assert.equal(engineBadge(undefined), null);
});

test("a hold reads as who holds the card and why", () => {
  assert.equal(holdLabel({ by: "you", reason: "waiting on the schema" }), "on hold: you — waiting on the schema");
  assert.equal(holdLabel({ by: "reviewer", reason: "" }), "on hold: reviewer");
  assert.equal(holdLabel({ by: "agent", reason: "waiting on infra" }), "on hold: agent — waiting on infra");
  assert.equal(holdLabel({ by: "author", reason: "new commits acknowledged -> waiting on re-request" }),
    "on hold: author — new commits acknowledged -> waiting on re-request");
  assert.equal(holdLabel(null), null);
});

test("a capped card's limit names its reason and the action that clears it", () => {
  const grant = { id: "grant", key: "R", label: "reset rounds", confirm: "press R again" };
  const e = { key: "o/r#1", actions: [grant], cap: { label: "Round limit reached (3/3)", reason: "re-review requested at 14:00", action: "grant" } };
  assert.deepEqual(capView(e), { label: "Round limit reached (3/3)", reason: "re-review requested at 14:00", action: grant });
  assert.equal(capView({ ...e, actions: [] }).action, null);
  assert.equal(capView({ key: "o/r#2", actions: [grant], cap: null }), null);
});

test("a closed card's marker strikes its PR, but not a closed stack layer", () => {
  const remove = { id: "remove", key: "del", label: "remove", confirm: "press del again" };
  const e = { key: "o/r#1", actions: [remove],
    closed: { pr: 1, layer: false, label: "closed", reason: "closed without merging", action: "remove" } };
  assert.deepEqual(closedView(e), { text: "✕ closed", reason: "closed without merging", struck: true, action: remove });
  assert.equal(closedView({ ...e, actions: [] }).action, null);
  const layer = { ...e, closed: { pr: 992, layer: true, label: "#992 closed", reason: "closed without merging", action: "remove" } };
  assert.equal(closedView(layer).text, "✕ #992 closed");
  assert.equal(closedView(layer).struck, false);
  assert.equal(closedView({ key: "o/r#2", actions: [remove], closed: null }), null);
});

test("the note under a capped card is left out when it only repeats the reason", () => {
  const cap = { label: "Round limit reached (3/3)", reason: "review rounds used up", action: null };
  assert.equal(noteBelowCap({ note: "review rounds used up", cap }), null);
  assert.equal(noteBelowCap({ note: "capped: the agent is done", cap }), "capped: the agent is done");
  assert.equal(noteBelowCap({ note: "a note", cap: null }), "a note");
});

test("the header says a refusal in words, whatever the snapshot's age", () => {
  const refused = { label: "GitHub refuses reads (rate limit) until 10:35 · 1 card shows its last state" };
  assert.deepEqual(githubText({ state: "old", age_s: 1260, refused }, 0),
    { head: "GitHub refuses reads (rate limit) until 10:35", rest: " · 1 card shows its last state" });
  assert.equal(githubText({ state: "ok", age_s: 5, refused: { label: "GitHub reads fail" } }, 0).rest, null);
  assert.equal(githubText({ state: "ok", age_s: 5, refused: null }, 0).head, "GitHub 5s ago");
});

test("a header from an older backend, with no refusal field, reads its age as before", () => {
  assert.equal(githubText({ state: "ok", age_s: 5, error: null }, 2).head, "GitHub 7s ago");
  assert.equal(githubText({ state: "none", age_s: null }, 0).head, "GitHub: no snapshot yet");
});

test("a card kept from an unread GitHub shows its age, or that it was never read", () => {
  const view = { generated_at: 1000 };
  const now = 1060 * 1000;
  assert.equal(staleMark({ stale: true, stale_s: 720 }, view, now), "◌ 13m old");
  assert.equal(staleMark({ stale: true, stale_s: null }, view, now), "◌ not read yet");
  assert.equal(staleMark({ stale: false, stale_s: null }, view, now), null);
  assert.equal(staleMark({ key: "o/r#1" }, view, now), null);
});
