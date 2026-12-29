/* Stage 23 B9 checks: frozen selector registry, unique real DOM ids, and
 * module wiring for the Stage 19/21 render helpers (no behavior). */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { SELECTORS, SELECTOR_KEYS } from "../console/core/selectors.js";

const tests = [];
let failures = 0;
function test(name, fn) { tests.push(name); try { fn(); } catch (e) { failures += 1; process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`); } }

const here = path.dirname(fileURLToPath(import.meta.url));
const webDir = path.resolve(here, "..");
const consoleDir = path.join(webDir, "console");
const scripts = ["main.js"];
for (const dir of ["app", "actions", "panels", "review", "shell"]) {
  for (const file of fs.readdirSync(path.join(consoleDir, dir), { recursive: true })) {
    if (file.endsWith(".js")) scripts.push(path.join(dir, file));
  }
}
const mainJs = scripts.map((name) => fs.readFileSync(path.join(consoleDir, name), "utf8")).join("\n");
const delivery = fs.readFileSync(path.join(consoleDir, "panels", "delivery.js"), "utf8");
const selectorsJs = fs.readFileSync(path.join(webDir, "console", "core", "selectors.js"), "utf8");

test("SELECTORS is frozen and exposes 15–40 unique semantic key → DOM id entries", () => {
  assert.equal(Object.isFrozen(SELECTORS), true);
  assert.equal(Object.isFrozen(SELECTOR_KEYS), true);
  assert.deepEqual([...SELECTOR_KEYS], Object.keys(SELECTORS));
  const keys = Object.keys(SELECTORS);
  assert.ok(keys.length >= 15 && keys.length <= 40, `count=${keys.length}`);
  assert.equal(keys.length, 40);
  const values = Object.values(SELECTORS);
  assert.equal(new Set(values).size, values.length, "selector values must be unique");
  for (const key of keys) {
    assert.match(key, /^[a-z][A-Za-z0-9]*$/, `key ${key}`);
    assert.match(SELECTORS[key], /^[A-Za-z][A-Za-z0-9_-]*$/, `value ${SELECTORS[key]}`);
    assert.ok(SELECTORS[key].startsWith("console"), `console* id ${SELECTORS[key]}`);
  }
  assert.throws(() => { SELECTORS.deliveryGuidance = "mutated"; }, TypeError);
  assert.equal(SELECTORS.deliveryGuidance, "consoleDeliveryGuidance");
  assert.equal(selectorsJs.includes("document."), false);
  assert.equal(selectorsJs.includes("window."), false);
  assert.equal(selectorsJs.includes("fetch("), false);
});

test("every selector id has exactly one DOM id definition (literal or SELECTORS key), no duplicate conflict", () => {
  const byValue = new Map();
  for (const [key, value] of Object.entries(SELECTORS)) {
    const literal = (mainJs.match(new RegExp(`\\bid:\\s*"${value}"`, "g")) || []).length;
    const viaRegistry = (mainJs.match(new RegExp(`\\bid:\\s*SELECTORS\\.${key}\\b`, "g")) || []).length;
    const total = literal + viaRegistry;
    assert.equal(total, 1, `${key}/${value}: literal=${literal} viaRegistry=${viaRegistry}`);
    assert.equal(byValue.has(value), false, `duplicate value ${value}`);
    byValue.set(value, key);
  }
  // Literal id definitions in the shell for registry values must not collide with
  // another literal definition of the same id.
  const literalDefs = new Map();
  for (const match of mainJs.matchAll(/\bid:\s*"([A-Za-z][A-Za-z0-9_-]*)"/g)) {
    literalDefs.set(match[1], (literalDefs.get(match[1]) || 0) + 1);
  }
  for (const value of Object.values(SELECTORS)) {
    // A Stage19/21 registry id is now emitted via SELECTORS, so 0 literal defs
    // are fine; if a literal def remains it must be the only definition.
    assert.ok((literalDefs.get(value) || 0) <= 1, `duplicate literal DOM id ${value}`);
  }
});

test("Stage19 delivery render + copy handler use the registry (no behavior change)", () => {
  const start = delivery.indexOf("function renderDeliveryGuidance(task)");
  const end = delivery.indexOf("\n}", start);
  assert.ok(start >= 0 && end > start);
  const fn = delivery.slice(start, end);
  for (const key of ["deliveryGuidance", "deliveryGuidanceTitle", "deliveryCommand", "deliveryCommandCopy", "deliveryCommandCopyStatus", "deliveryGuidanceLimits", "deliveryGuidanceDocs"]) {
    assert.ok(fn.includes(`id: SELECTORS.${key}`), `render uses SELECTORS.${key}`);
  }
  assert.ok(mainJs.includes('if (action === "copy-delivery-command") {'));
  assert.ok(mainJs.includes("byId(SELECTORS.deliveryCommand)"));
  assert.ok(mainJs.includes("byId(SELECTORS.deliveryCommandCopyStatus)"));
  // still the real behavior tokens
  for (const token of ["deliveryCommandCopied", "deliveryCommandCopyFailed", "copyReviewNoteText(text)", "consoleDeliveryGuidanceIntro"]) {
    assert.ok(mainJs.includes(token), token);
  }
});

test("Stage21 takeover-blocked render + copy handler use the registry", () => {
  const start = delivery.indexOf("function renderTakeoverBlockedGuidance(task)");
  const end = delivery.indexOf("\n}", start);
  assert.ok(start >= 0 && end > start);
  const fn = delivery.slice(start, end);
  for (const key of ["takeoverBlockedGuidance", "takeoverBlockedGuidanceTitle", "takeoverBlockedError", "takeoverBlockedSource", "takeoverBlockedTarget", "takeoverBlockedNoRetry", "takeoverBlockedNextSteps", "takeoverBlockedDocs", "takeoverBlockedOperatorNote", "takeoverBlockedCopy", "takeoverBlockedCopyStatus"]) {
    assert.ok(fn.includes(`id: SELECTORS.${key}`), `render uses SELECTORS.${key}`);
  }
  assert.ok(mainJs.includes('if (action === "copy-takeover-blocked-note") {'));
  assert.ok(mainJs.includes("byId(SELECTORS.takeoverBlockedOperatorNote)"));
  assert.ok(mainJs.includes("byId(SELECTORS.takeoverBlockedCopyStatus)"));
  for (const token of ["takeoverBlockedCopied", "takeoverBlockedCopyFailed", "copyReviewNoteText(text)", "consoleTakeoverBlockedGuidanceIntro"]) {
    assert.ok(mainJs.includes(token), token);
  }
});

test("registry covers existing stable overview/Stage15/16 IDs still rendered literally", () => {
  for (const key of ["overviewHero", "overviewTechnicalDetails", "overviewTechnicalDetailsSummary", "overviewTechnicalJson", "overviewPrimary", "overviewAdvisory", "workbenchOverview", "needsCount", "topbarNeeds", "needsQueueGap", "palette", "paletteInput", "paletteResults", "paletteTabs", "paletteNote", "paletteSeeMore", "paletteNewTaskFallback", "reviewNoteTitle", "reviewNoteInput", "reviewNoteFiles", "reviewPersistedAnnotations", "reviewBatchTitle"]) {
    const value = SELECTORS[key];
    assert.ok(value, `key ${key}`);
    assert.ok(mainJs.includes(`id: "${value}"`), `literal definition exists for ${key} → ${value}`);
  }
});

console.log(`Stage 23 behaviour checks: ${tests.length - failures}/${tests.length} passed`);
if (failures) process.exit(1);
console.log("Stage 23 behaviour checks passed");
