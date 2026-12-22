import assert from "node:assert/strict";

type Comparison = "equal" | "strictEqual" | "notEqual" | "notStrictEqual";

function isDomNode(value: unknown): value is Node {
  return typeof value === "object" && value !== null && "nodeType" in value && "nodeName" in value;
}

function describe(value: unknown): string {
  if (!isDomNode(value)) return String(value);
  return "outerHTML" in value ? String(value.outerHTML).slice(0, 300) : value.nodeName;
}

/**
 * Makes comparing DOM nodes safe. For its error message, Node prints a node with everything it refers to, which is the
 * whole window and React's internals: a single failed assertion took more than 3 GB of memory until something stopped it.
 */
function describeDomNodesBriefly(name: Comparison, holds: (same: boolean) => boolean, problem: string): void {
  const original = assert[name] as (...args: unknown[]) => void;
  function compare(actual: unknown, expected: unknown, ...message: unknown[]): void {
    if (!isDomNode(actual) && !isDomNode(expected)) return original(actual, expected, ...message);
    if (holds(Object.is(actual, expected))) return;
    const lines = [...message, problem, `  actual: ${describe(actual)}`, `  expected: ${describe(expected)}`];
    throw new assert.AssertionError({ message: lines.join("\n"), stackStartFn: compare });
  }
  Object.assign(assert, { [name]: compare });
}

for (const name of ["equal", "strictEqual"] as const) describeDomNodesBriefly(name, (same) => same, "Not the same node");
for (const name of ["notEqual", "notStrictEqual"] as const) describeDomNodesBriefly(name, (same) => !same, "Expected another node");
