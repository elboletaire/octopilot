import { test } from "node:test";
import assert from "node:assert/strict";
import { queueBadge, cardBadge, slotsLabel } from "../model.js";

test("a queued card reads its wait in the queue's label", () => {
  assert.equal(queueBadge({ queue: { ahead: 2, label: "waits for a slot, 2 ahead" } }), "⏳ waits for a slot, 2 ahead");
  assert.equal(queueBadge({ queue: { ahead: 0, label: "waits for a slot, next" } }), "⏳ waits for a slot, next");
  assert.equal(queueBadge({ queue: { ahead: 0, label: "queued (paused)" } }), "⏳ queued (paused)");
});

test("a card that is not queued has no queue badge", () => {
  assert.equal(queueBadge({ queue: null }), null);
  assert.equal(queueBadge({}), null);
});

test("a queued card shows the queue badge, not the engine badge", () => {
  const e = { queue: { ahead: 1, label: "waits for a slot, 1 ahead" }, engine: { action: "send", label: "rebase" } };
  assert.equal(cardBadge(e), "⏳ waits for a slot, 1 ahead");
});

test("an unqueued card keeps the engine badge", () => {
  assert.equal(cardBadge({ queue: null, engine: { action: "send", label: "rebase" } }), "⏭ rebase");
  assert.equal(cardBadge({ queue: null, engine: null }), null);
});

test("the header counts slots out of max, with the queue behind them", () => {
  assert.equal(slotsLabel({ slots: 3, max_active: 6, queued: 2 }), "3/6 active · 2 queued");
  assert.equal(slotsLabel({ slots: 6, max_active: 6, queued: 0 }), "6/6 active");
});

test("the header names the slots the epics' sessions take", () => {
  assert.equal(slotsLabel({ slots: 6, max_active: 6, queued: 0, slots_epics: 4 }), "6/6 active (4 in epics)");
  assert.equal(slotsLabel({ slots: 6, max_active: 6, queued: 0, slots_epics: 0 }), "6/6 active");
  assert.equal(slotsLabel({ slots: 6, max_active: 6, untracked: 1, queued: 2, slots_epics: 4 }),
    "6/6 active (4 in epics) (+1 untracked) · 2 queued");
});

test("the slot count is not the Running column's count", () => {
  assert.equal(slotsLabel({ running: 5, slots: 2, max_active: 6, queued: 0 }), "2/6 active");
});

test("the header shows untracked sessions beside the count", () => {
  assert.equal(slotsLabel({ slots: 2, max_active: 6, untracked: 1, queued: 0 }),
    "2/6 active (+1 untracked)");
});

test("a header without slots counts active, never running", () => {
  assert.equal(slotsLabel({ active: 4, max_active: 6 }), "4/6 active");
  assert.equal(slotsLabel({ running: 5, active: 4, max_active: 6 }), "4/6 active");
});

test("a header with neither slots nor active shows no slot count", () => {
  assert.equal(slotsLabel({ running: 5, max_active: 6 }), null);
});
