import assert from "node:assert/strict";
import test from "node:test";

import "./dom-assertions.ts";

// Not real nodes: if this ever broke, comparing those would use up the memory.
const dialog = { nodeType: 1, nodeName: "DIALOG", outerHTML: `<dialog open="">${"x".repeat(1000)}</dialog>`, window: { secret: "internals" } };
const input = { nodeType: 1, nodeName: "INPUT", outerHTML: "<input>" };

test("a failed comparison of a DOM node shows the start of its HTML and nothing it refers to", () => {
  assert.throws(() => assert.equal(dialog, null), (error) => {
    assert.ok(error instanceof assert.AssertionError);
    assert.match(error.message, /^Not the same node\n {2}actual: <dialog open="">x+\n {2}expected: null$/);
    assert.ok(error.message.length < 400);
    return true;
  });
  assert.throws(() => assert.strictEqual(dialog, input, "focus"), /^AssertionError.*: focus\nNot the same node\n.*\n {2}expected: <input>$/s);
  assert.throws(() => assert.notEqual(input, input), /Expected another node/);
});

test("comparisons that hold and those without a DOM node work as before", () => {
  assert.equal(input, input);
  assert.notEqual(input, null);
  assert.throws(() => assert.equal(1, 2), /1 !== 2/);
  assert.throws(() => assert.equal("a", "b", "own message"), /own message/);
});
