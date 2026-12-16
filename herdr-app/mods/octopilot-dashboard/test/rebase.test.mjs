import { test } from "node:test";
import assert from "node:assert/strict";
import { ROW_KEYS, rebaseBadge, rebasePill } from "../model.js";

test("no rebase, no badge", () => {
  assert.equal(rebaseBadge(null), null);
  assert.equal(rebaseBadge(undefined), null);
});

test("a needed rebase reads as needs rebase in the working tone", () => {
  assert.deepEqual(rebaseBadge({ state: "needed", why: "conflict", label: "needs rebase" }),
    { text: "needs rebase", tone: "working" });
});

test("a running rebase reads as rebasing in the accent tone", () => {
  assert.deepEqual(rebaseBadge({ state: "running", why: null, label: "rebasing" }),
    { text: "rebasing", tone: "accent" });
});

test("a rebase engine badge hides the rebasing pill, other badges keep it", () => {
  const running = { state: "running", why: null, label: "rebasing" };
  assert.equal(rebasePill({ rebase: running, engine: { action: "rebase", label: "rebasing" } }), null);
  assert.deepEqual(rebasePill({ rebase: running, engine: { action: "send", label: "rebase" } }),
    { text: "rebasing", tone: "accent" });
  assert.equal(rebasePill({ rebase: null, engine: null }), null);
});

test("b is a row key, so it works with a card selected", () => {
  assert.ok(ROW_KEYS.includes("b"));
});
