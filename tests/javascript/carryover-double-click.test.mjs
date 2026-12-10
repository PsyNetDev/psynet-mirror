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
  /let clickSequencePageUuid;[\s\S]*?psynet\.isCarryoverDoubleClick = function[\s\S]*?\n    \};/
)[0];

function makeHelper() {
  const psynet = {};
  const window = new EventTarget();
  window.pageUuid = "first";
  new Function("psynet", "window", SNIPPET)(psynet, window);
  const click = (detail) => {
    const event = Object.assign(new Event("click"), { detail });
    window.dispatchEvent(event);
    return psynet.isCarryoverDoubleClick(event);
  };
  return { window, click };
}

it("ignores repeated clicks only if the sequence started on another page", () => {
  const { window, click } = makeHelper();

  assert.equal(click(2), false);
  assert.equal(click(1), false);
  assert.equal(click(2), false);

  window.pageUuid = "second";
  assert.equal(click(2), true);
  assert.equal(click(0), false);
  assert.equal(click(3), true);

  assert.equal(click(1), false);
  assert.equal(click(2), false);
});
