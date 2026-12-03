import assert from "node:assert/strict";
import test from "node:test";

import { pickHomeTortoisePose, type HomeTortoisePose } from "./home-tortoise";

/** How often each pose comes up at *hour*, over evenly spread random draws. */
function shares(hour: number): Map<HomeTortoisePose, number> {
  const counts = new Map<HomeTortoisePose, number>();
  const draws = 1000;
  for (let i = 0; i < draws; i++) {
    const pose = pickHomeTortoisePose(hour, i / draws);
    counts.set(pose, (counts.get(pose) ?? 0) + 1 / draws);
  }
  return counts;
}

const mostLikely = (hour: number) => [...shares(hour)].sort(([, a], [, b]) => b - a)[0][0];

test("the time of day tilts the odds: coffee in the morning, a nap at night", () => {
  assert.equal(mostLikely(8), "coffee");
  assert.equal(mostLikely(2), "napping");
  assert.equal(mostLikely(23), "napping");
  assert.ok(shares(20).get("reading")! > shares(14).get("reading")!);
});

test("every pose stays possible at every hour", () => {
  for (let hour = 0; hour < 24; hour++) {
    assert.equal(shares(hour).size, 4, `hour ${hour}`);
  }
});
