import { test } from "node:test";
import assert from "node:assert/strict";
import { atEnd, settle } from "../follow.js";

test("a gesture that ends at the end resumes following", () => {
  assert.equal(settle({ following: false, fromY: 100, y: 500, end: true }), true);
  assert.equal(settle({ following: true, fromY: 500, y: 500, end: true }), true);
});

test("a gesture that moved toward the start stops following", () => {
  assert.equal(settle({ following: true, fromY: 500, y: 480, end: false }), false);
});

test("a gesture that did not move keeps either value", () => {
  assert.equal(settle({ following: true, fromY: 500, y: 500, end: false }), true);
  assert.equal(settle({ following: false, fromY: 300, y: 300, end: false }), false);
  assert.equal(settle({ following: true, fromY: null, y: 480, end: false }), true);
});

test("a move down short of the end keeps the value", () => {
  assert.equal(settle({ following: false, fromY: 100, y: 300, end: false }), false);
  assert.equal(settle({ following: true, fromY: 300, y: 400, end: false }), true);
});

test("a sub-pixel move is no move", () => {
  assert.equal(settle({ following: true, fromY: 500, y: 499.7, end: false }), true);
});

test("atEnd counts the slack on both sides of the boundary", () => {
  const at = (y) => ({ y, viewport: 400, content: 1000 });
  assert.equal(atEnd(at(600), 4), true);
  assert.equal(atEnd(at(596), 4), true);
  assert.equal(atEnd(at(595), 4), false);
  assert.equal(atEnd(at(600), 0), true);
  assert.equal(atEnd(at(599), 0), false);
});
