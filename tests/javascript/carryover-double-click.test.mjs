import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { it } from "node:test";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const SOURCE = fs.readFileSync(
  path.join(ROOT, "psynet/resources/scripts/psynet.js"),
  "utf8"
);
const SNIPPET = SOURCE.match(
  /const CARRYOVER_DOUBLE_CLICK_MS[\s\S]*?psynet\.isCarryoverDoubleClick = function[\s\S]*?\n    \};/
)[0];

function makeHelper(now) {
  const psynet = { pageShownAt: 1000 };
  new Function("psynet", "performance", SNIPPET)(psynet, { now });
  return psynet;
}

it("ignores the second click of a double-click right after a page swap", () => {
  let t = 1050;
  const psynet = makeHelper(() => t);

  assert.equal(psynet.isCarryoverDoubleClick({ detail: 2 }), true);
  assert.equal(psynet.isCarryoverDoubleClick({ detail: 3 }), true);
  assert.equal(psynet.isCarryoverDoubleClick({ detail: 1 }), false);
  assert.equal(psynet.isCarryoverDoubleClick({ detail: 0 }), false);
  assert.equal(psynet.isCarryoverDoubleClick(null), false);

  t = 1350;
  assert.equal(psynet.isCarryoverDoubleClick({ detail: 2 }), false);
});
