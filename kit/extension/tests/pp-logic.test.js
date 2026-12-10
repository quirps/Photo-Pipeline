// Unit tests for kit/extension/pp-logic.js (the pure relay/push decisions).
// Run: node kit/extension/tests/pp-logic.test.js
"use strict";

const assert = require("node:assert");
const path = require("node:path");
const PP = require(path.join(__dirname, "..", "pp-logic.js"));

let pass = 0;
const fails = [];
function test(name, fn) {
  try {
    fn();
    pass += 1;
    console.log("  ok", name);
  } catch (err) {
    fails.push(name);
    console.log("  FAIL", name, "-", err && err.message);
  }
}

function section(name) {
  console.log("\n## " + name);
}

section("pushedKey / isPushed (cross-item frame-id collision)");
test("keys by barcode|frameId", () => {
  assert.strictEqual(PP.pushedKey("AAA", "0001"), "AAA|0001");
  assert.notStrictEqual(PP.pushedKey("AAA", "0001"), PP.pushedKey("BBB", "0001"));
});
test("item A's 0001 does not block item B's 0001", () => {
  const pushed = [PP.pushedKey("AAA", "0001")];
  assert.strictEqual(PP.isPushed(pushed, "AAA", "0001"), true);
  assert.strictEqual(PP.isPushed(pushed, "BBB", "0001"), false);
});
test("legacy bare frameId is still honored", () => {
  assert.strictEqual(PP.isPushed(["0001"], "AAA", "0001"), true);
});
test("accepts a Set as well as an array", () => {
  assert.strictEqual(PP.isPushed(new Set(["AAA|0002"]), "AAA", "0002"), true);
});

section("dedupeByDataUrl");
test("drops duplicate bytes and entries with no dataUrl", () => {
  const out = PP.dedupeByDataUrl([
    { frameId: "1", dataUrl: "data:a" },
    { frameId: "2", dataUrl: "data:a" },
    { frameId: "3", dataUrl: "data:b" },
    { frameId: "4" },
  ]);
  assert.deepStrictEqual(out.map((e) => e.frameId), ["1", "3"]);
});

section("planAdditions (capacity)");
test("respects remaining slots and reports skipped", () => {
  const plan = PP.planAdditions(5, 4, 7);
  assert.deepStrictEqual(plan, { available: 2, toAdd: 2, skipped: 2, full: false });
});
test("full card adds nothing", () => {
  const plan = PP.planAdditions(7, 3, 7);
  assert.strictEqual(plan.toAdd, 0);
  assert.strictEqual(plan.full, true);
  assert.strictEqual(plan.skipped, 3);
});

section("attachCount / attachedEntries (partial attach)");
test("counts the real delta, clamped to requested", () => {
  assert.strictEqual(PP.attachCount(0, 2, 3), 2);
  assert.strictEqual(PP.attachCount(3, 3, 2), 0);
  assert.strictEqual(PP.attachCount(0, 10, 3), 3);
  assert.strictEqual(PP.attachCount(5, 4, 3), 0);
});
test("partial attach marks exactly the frames that landed", () => {
  const plan = PP.attachedEntries([{ frameId: "0001" }, { frameId: "0002" }, { frameId: "0003" }], 2);
  assert.strictEqual(plan.ok, true);
  assert.deepStrictEqual(plan.frameIds, ["0001", "0002"]);
  assert.strictEqual(plan.added, 2);
});
test("zero attach is a failure with no ids", () => {
  const plan = PP.attachedEntries([{ frameId: "0001" }], 0);
  assert.strictEqual(plan.ok, false);
  assert.deepStrictEqual(plan.frameIds, []);
});

section("selectRelayedIds (no fallback)");
test("returns only confirmed ids", () => {
  assert.deepStrictEqual(PP.selectRelayedIds(["0001", null, "0003"]), ["0001", "0003"]);
});
test("confirms nothing when the page confirmed nothing", () => {
  assert.deepStrictEqual(PP.selectRelayedIds([]), []);
  assert.deepStrictEqual(PP.selectRelayedIds(undefined), []);
});

section("wantedFrames (auto-push)");
test("does not re-push already-pushed frames for the same item", () => {
  const staged = [
    { frameId: "0001", receivedMs: 2000 },
    { frameId: "0002", receivedMs: 3000 },
  ];
  const wanted = PP.wantedFrames(staged, ["AAA|0001"], "AAA", 0);
  assert.deepStrictEqual(wanted.map((e) => e.frameId), ["0002"]);
});
test("a different item's pushed set does not hide its frames", () => {
  const staged = [{ frameId: "0001", receivedMs: 2000 }];
  const wanted = PP.wantedFrames(staged, ["AAA|0001"], "BBB", 0);
  assert.deepStrictEqual(wanted.map((e) => e.frameId), ["0001"]);
});
test("respects the since cutoff", () => {
  const staged = [
    { frameId: "0001", receivedMs: 1000 },
    { frameId: "0002", receivedMs: 5000 },
  ];
  const wanted = PP.wantedFrames(staged, [], "AAA", 3000);
  assert.deepStrictEqual(wanted.map((e) => e.frameId), ["0002"]);
});

section("parseNewestParts (do not override the operator)");
test("seeded known parts are not treated as fresh", () => {
  const known = new Set(["a", "b"]);
  const res = PP.parseNewestParts(["A", "B"], known);
  assert.deepStrictEqual(res.fresh, []);
  assert.strictEqual(res.newest, "");
});
test("a genuinely new part becomes the newest", () => {
  const res = PP.parseNewestParts(["A", "B", "C"], new Set(["a", "b"]));
  assert.deepStrictEqual(res.fresh, ["C"]);
  assert.strictEqual(res.newest, "C");
});

console.log("\n" + "=".repeat(50));
console.log(`PASS=${pass} FAIL=${fails.length}`);
if (fails.length) {
  for (const f of fails) console.log("  -", f);
  process.exit(1);
}
console.log("PP_LOGIC_OK");
