import { test } from "node:test";
import assert from "node:assert/strict";
import { reviewView, pickMark, canPublish, DRAFT_GRACE_MS } from "../model.js";

const draft = { id: "draft", key: "p", label: "read & publish", confirm: null };
const plain = {
  key: "o/saas#992", actions: [draft],
  review: {
    state: "ready", verdict: "approve", label: "review ready", comments: 3, at: 1000,
    layers: [{ pr: 992, event: "APPROVE", comments: 3, head: "64f1477", stale: false }],
    note: "", action: "draft",
  },
};
const stack = {
  key: "o/app#2031", actions: [draft],
  review: {
    state: "stale", verdict: "mixed", label: "PR moved since the draft", comments: 4, at: 1000,
    layers: [
      { pr: 2031, event: "APPROVE", comments: 0, head: "a41c0de", stale: false },
      { pr: 2032, event: "REQUEST_CHANGES", comments: 3, head: "9893d13", stale: true },
      { pr: 2033, event: "APPROVE", comments: 1, head: "c0ffee1", stale: false },
    ],
    note: "", action: "draft",
  },
};

test("a card without a draft has no review view, and an older view without the field still draws", () => {
  assert.equal(reviewView({ key: "o/r#1", actions: [draft] }), null);
  assert.equal(reviewView({ key: "o/r#1", actions: [draft], review: null }), null);
});

test("a ready plain PR reads its verdict, its comments and the read & publish button", () => {
  const rv = reviewView(plain);
  assert.deepEqual(rv.pill, { text: "✓ approve", tone: "done" });
  assert.equal(rv.statusTone, "foreground");
  assert.equal(rv.comments, "3 comments");
  assert.equal(rv.button, "read & publish");
  assert.equal(rv.action, draft);
  assert.deepEqual(rv.layers, []);
  assert.equal(rv.more, null);
});

test("request changes is red, the mixed verdict is working", () => {
  const changes = reviewView({ ...plain, review: { ...plain.review, verdict: "changes", comments: 1 } });
  assert.deepEqual(changes.pill, { text: "± changes", tone: "blocked" });
  assert.equal(changes.comments, "1 comment");
  const mixed = reviewView(stack);
  assert.deepEqual(mixed.pill, { text: "± mixed", tone: "working" });
});

test("no comments reads as nothing, not as zero comments", () => {
  assert.equal(reviewView({ ...plain, review: { ...plain.review, comments: 0 } }).comments, "");
});

test("a stale stack reads read & update, marks the moved layer and tones the status as working", () => {
  const rv = reviewView(stack);
  assert.equal(rv.statusTone, "working");
  assert.equal(rv.button, "read & update");
  assert.deepEqual(rv.layers.map((l) => [l.pr, l.verdict, l.comments, l.moved]), [
    ["#2031", "✓ approve", "", false],
    ["#2032", "± changes", "3 comments", true],
    ["#2033", "✓ approve", "1 comment", false],
  ]);
  assert.equal(rv.more, null);
});

test("a stack shows three layer lines, then how many more", () => {
  const layers = Array.from({ length: 7 }, (_, i) => ({ pr: 2022 + i, event: "APPROVE", comments: 0, stale: false }));
  const rv = reviewView({ ...stack, review: { ...stack.review, state: "ready", layers } });
  assert.equal(rv.layers.length, 3);
  assert.equal(rv.more, "+4 more layers");
});

test("publishing has no button, and a card without the allowed draft action has none either", () => {
  const publishing = reviewView({ ...plain, review: { ...plain.review, state: "publishing", label: "publishing" } });
  assert.equal(publishing.button, null);
  assert.equal(publishing.statusTone, "accent");
  assert.equal(reviewView({ ...plain, actions: [] }).action, null);
});

test("a pick row shows its queue badge while the go waits, else its auto state", () => {
  assert.deepEqual(pickMark({ queue: { ahead: 0, label: "waits for a slot, next" }, auto: { state: "on", label: "auto" } }),
    { text: "⏳ waits for a slot, next", tone: "working" });
  assert.deepEqual(pickMark({ queue: null, auto: { state: "on", label: "auto" } }), { text: "⏭ auto", tone: "working" });
  assert.deepEqual(pickMark({ queue: null, auto: { state: "held", label: "auto: paused" } }),
    { text: "⏸ auto: paused", tone: "muted" });
  assert.deepEqual(pickMark({ queue: null, auto: { state: "held", label: "auto: past 21:00" } }),
    { text: "⏸ auto: past 21:00", tone: "muted" });
});

test("a pick row without auto or queue has no mark, as in an older view", () => {
  assert.equal(pickMark({ queue: null }), null);
  assert.equal(pickMark({}), null);
  assert.equal(pickMark({ auto: null }), null);
});

test("the reader publishes a loaded draft only after the grace period, and never while publishing or busy", () => {
  const open = { review: plain.review, loaded: true, busy: false, openedAt: 10_000 };
  assert.equal(canPublish({ ...open, now: 10_000 + DRAFT_GRACE_MS - 1 }), false);
  assert.equal(canPublish({ ...open, now: 10_000 + DRAFT_GRACE_MS }), true);
  assert.equal(canPublish({ ...open, now: 20_000, loaded: false }), false);
  assert.equal(canPublish({ ...open, now: 20_000, busy: true }), false);
  assert.equal(canPublish({ ...open, now: 20_000, review: null }), false);
  assert.equal(canPublish({ ...open, now: 20_000, review: { ...plain.review, state: "publishing" } }), false);
  assert.equal(canPublish({ ...open, now: 20_000, review: stack.review }), true);
});
