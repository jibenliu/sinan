/* Stage 5A pure checks: review-note normalization/bounds, file/line refs,
 * composition, bounded append to goal reason (512) and steer (4000), and
 * unchanged decision body/key semantics. */

import assert from "node:assert/strict";
import {
  REVIEW_GOAL_REASON_MAX,
  flattenReviewNote,
  REVIEW_NOTE_MAX_CHARS,
  REVIEW_NOTE_MAX_REFS,
  REVIEW_NOTE_REF_MAX,
  REVIEW_STEER_MAX,
  addReviewRef,
  appendReviewNote,
  composeReviewNote,
  formatReviewFileRef,
  normalizeReviewNoteText,
  normalizeReviewRefPath,
  removeReviewRef,
  reviewFileRefs,
} from "../console/core/control.js";
import { decisionIdempotencyKey, decisionRequestBody } from "../console/core/workbench.js";

const tests = [];
let failures = 0;
function test(name, fn) {
  tests.push(name);
  try { fn(); } catch (e) { failures += 1; process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`); }
}

test("note normalization strips control chars, normalizes newlines and bounds to 500", () => {
  const clean = normalizeReviewNoteText("  First line\r\nSecond\tline  \r\n\u0000\u0007\u007f  ");
  assert.equal(clean.error, "");
  assert.equal(clean.text, "First line\nSecond\tline");
  assert.equal(clean.length, clean.text.length);
  // Collapses excessive blank lines / leading/trailing newlines.
  assert.equal(normalizeReviewNoteText("\n\nA\n\n\n\nB\n\n").text, "A\n\nB");
  // >500 is flagged and bounded.
  const tooLong = normalizeReviewNoteText("x".repeat(REVIEW_NOTE_MAX_CHARS + 25));
  assert.equal(tooLong.error, "TOO_LONG");
  assert.equal(tooLong.text.length, REVIEW_NOTE_MAX_CHARS);
  assert.equal(tooLong.inputLength, REVIEW_NOTE_MAX_CHARS + 25);
  // Empty / null / undefined are safe.
  assert.equal(normalizeReviewNoteText(null).text, "");
  assert.equal(normalizeReviewNoteText(undefined).error, "");
  assert.equal(normalizeReviewNoteText("   ").text, "");
});

test("file refs: paths are single-line, control-free, bounded; plain path formatting", () => {
  const p = normalizeReviewRefPath("  src/app\ncomponents/File.js  ");
  assert.equal(p.path, "src/app components/File.js");
  assert.equal(p.truncated, false);
  const longPath = normalizeReviewRefPath("a".repeat(REVIEW_NOTE_REF_MAX + 40));
  assert.equal(longPath.path.length, REVIEW_NOTE_REF_MAX);
  assert.equal(longPath.truncated, true);
  // Plain path refs are formatted separately; formatReviewFileRef requires a line.
  assert.equal(normalizeReviewRefPath("src/app.js").path, "src/app.js");
  const missingLine = formatReviewFileRef("src/app.js", "");
  assert.equal(missingLine.error, "LINE_INVALID");
  assert.equal(missingLine.ref, "");
  const trimmed = formatReviewFileRef("  src/app.js  ", "  12 ");
  assert.equal(trimmed.ref, "src/app.js:L12");
  assert.equal(trimmed.line, 12);
  // Empty path is rejected.
  assert.equal(formatReviewFileRef("", 12).error, "REF_EMPTY");
});

test("line refs validate integer 1..999999 and format path:Lx", () => {
  assert.equal(formatReviewFileRef("a.js", "1").ref, "a.js:L1");
  assert.equal(formatReviewFileRef("a.js", "999999").ref, "a.js:L999999");
  for (const bad of ["0", "1000000", "-1", "1.5", "abc", "12x", " 1 2 ", "0000000", "1e3"]) {
    const out = formatReviewFileRef("a.js", bad);
    assert.equal(out.error, "LINE_INVALID", `${bad} → ${JSON.stringify(out)}`);
    assert.equal(out.ref, "");
  }
  // Empty/missing line is invalid for the Add path:Lx ref action.
  assert.equal(formatReviewFileRef("a.js", "").error, "LINE_INVALID");
  assert.equal(formatReviewFileRef("a.js", null).error, "LINE_INVALID");
  assert.equal(formatReviewFileRef("a.js", "   ").error, "LINE_INVALID");
});

test("refs dedupe, remove, and are bounded to 12", () => {
  let list = [];
  let added = addReviewRef(list, "a.js");
  assert.equal(added.added, true);
  list = added.refs;
  added = addReviewRef(list, "a.js");
  assert.equal(added.added, false);
  assert.equal(added.error, "");
  assert.deepEqual(added.refs, ["a.js"]);
  added = addReviewRef(list, "b.js:L3");
  list = added.refs;
  assert.deepEqual(list, ["a.js", "b.js:L3"]);
  const removed = removeReviewRef(list, "a.js");
  assert.deepEqual(removed, ["b.js:L3"]);
  assert.deepEqual(removeReviewRef(list, "missing"), list);
  list = [];
  for (let i = 0; i < REVIEW_NOTE_MAX_REFS; i += 1) list = addReviewRef(list, `f${i}.js`).refs;
  assert.equal(list.length, REVIEW_NOTE_MAX_REFS);
  const over = addReviewRef(list, "overflow.js");
  assert.equal(over.added, false);
  assert.equal(over.error, "TOO_MANY_REFS");
  assert.equal(over.refs.length, REVIEW_NOTE_MAX_REFS);
  // Empty ref rejected.
  assert.equal(addReviewRef(list, "  ").error, "REF_EMPTY");
});

test("preview files yield bounded/deduped path refs (truncated/redacted files included)", () => {
  const files = [
    { path: "src/a.js", truncated: true },
    { path: "src/b.js", binary: true, redacted: true },
    { path: "src/a.js" },
    { path: "" },
    null,
    { path: "src/c.js", status: "DELETED" },
  ];
  assert.deepEqual(reviewFileRefs(files), ["src/a.js", "src/b.js", "src/c.js"]);
  const many = Array.from({ length: 40 }, (_, i) => ({ path: `f${i}.js` }));
  assert.equal(reviewFileRefs(many).length, 24);
  assert.equal(reviewFileRefs(many, 5).length, 5);
});

test("compose note joins text + references heading and handles empty", () => {
  assert.equal(composeReviewNote({ text: "", refs: [] }), "");
  assert.equal(composeReviewNote({ text: "  Look at this  ", refs: [] }), "Look at this");
  assert.equal(
    composeReviewNote({ text: "Needs work", refs: ["src/a.js", "src/a.js:L7"] }),
    "Needs work\n\nReferences:\n- src/a.js\n- src/a.js:L7"
  );
  assert.equal(
    composeReviewNote({ text: "", refs: ["src/a.js"], refsHeading: "引用" }),
    "引用:\n- src/a.js"
  );
  // Composed refs are deduped/bounded and control chars stripped.
  assert.equal(
    composeReviewNote({ refs: ["a.js", "a.js", "b.js:L2"] }),
    "References:\n- a.js\n- b.js:L2"
  );
  assert.equal(composeReviewNote({ text: "a\u0007b" }), "ab");
});

test("append to goal reason respects 512 bound, single-line, keeps base and clips with ellipsis", () => {
  const note = "Review note\n\nReferences:\n- src/a.js:L12";
  // Default multi-line append (used for steer) keeps newlines.
  assert.equal(appendReviewNote("Existing reason", note, { max: 200 }), `Existing reason\n\n${note}`);
  // Goal reason is a single-line input: flatten note + bullets.
  assert.equal(flattenReviewNote(note), "Review note · References: src/a.js:L12");
  const out = appendReviewNote("Existing reason", note, { max: REVIEW_GOAL_REASON_MAX, singleLine: true });
  assert.equal(out, "Existing reason · Review note · References: src/a.js:L12");
  assert.ok(out.length <= REVIEW_GOAL_REASON_MAX);
  assert.equal(out.includes("\n"), false);
  assert.equal(
    appendReviewNote("", "A\n\nReferences:\n- p1\n- p2:L3", { max: 512, singleLine: true }),
    "A · References: p1; p2:L3"
  );
  // Empty note/empty base; empty base clips long notes with an ellipsis.
  assert.equal(appendReviewNote("Base", "", { max: 512 }), "Base");
  assert.equal(appendReviewNote("", note, { max: 512 }), note);
  assert.equal(appendReviewNote("", "", { max: 512 }), "");
  const emptyBaseLong = appendReviewNote("", "N".repeat(700), { max: 512 });
  assert.equal(emptyBaseLong.length, 512);
  assert.ok(emptyBaseLong.endsWith("…"));
  const emptyBaseSmall = appendReviewNote("", "abcdef", { max: 4 });
  assert.equal(emptyBaseSmall, "abc…");
  // Base preserved; note clipped with ellipsis; never exceeds max.
  const longNote = "N".repeat(700);
  const clipped = appendReviewNote("Base reason", longNote, { max: REVIEW_GOAL_REASON_MAX, singleLine: true });
  assert.ok(clipped.startsWith("Base reason · "));
  assert.equal(clipped.includes("\n"), false);
  assert.ok(clipped.length <= REVIEW_GOAL_REASON_MAX);
  assert.ok(clipped.endsWith("…"));
  assert.ok(clipped.length >= REVIEW_GOAL_REASON_MAX - 1);
  // Base longer than bound is itself bounded, note dropped.
  const longBase = "B".repeat(600);
  assert.equal(appendReviewNote(longBase, longNote, { max: REVIEW_GOAL_REASON_MAX, singleLine: true }).length, REVIEW_GOAL_REASON_MAX);
  assert.ok(appendReviewNote(longBase, longNote, { max: REVIEW_GOAL_REASON_MAX, singleLine: true }).startsWith("B"));
  // Base trailing newlines are trimmed before appending (multi-line default).
  assert.equal(appendReviewNote("Line\n", "Note", { max: 512 }), "Line\n\nNote");
});

test("append to steer instruction respects 4000 bound and preserves base", () => {
  const note = composeReviewNote({ text: "Please narrow the scope", refs: ["src/a.js:L9"] });
  const out = appendReviewNote("Current steer", note, { max: REVIEW_STEER_MAX });
  assert.equal(out, `Current steer\n\n${note}`);
  assert.ok(out.length <= REVIEW_STEER_MAX);
  const full = "S".repeat(REVIEW_STEER_MAX - 10);
  const bounded = appendReviewNote(full, "x".repeat(500), { max: REVIEW_STEER_MAX });
  assert.equal(bounded.length, REVIEW_STEER_MAX);
  assert.ok(bounded.startsWith(full));
  assert.ok(bounded.endsWith("…"));
  // A huge composed note (500 + 12 long refs) is still bounded for steer.
  const hugeRefs = Array.from({ length: 12 }, (_, i) => `very/long/path/${i}/` + "p".repeat(500));
  const hugeNote = composeReviewNote({ text: "T".repeat(500), refs: hugeRefs });
  const huge = appendReviewNote("base", hugeNote, { max: REVIEW_STEER_MAX });
  assert.ok(huge.length <= REVIEW_STEER_MAX);
  assert.ok(huge.startsWith("base\n\n"));
});

test("review helpers never mutate inputs and are deterministic", () => {
  const refs = ["a.js"];
  addReviewRef(refs, "b.js");
  removeReviewRef(refs, "a.js");
  assert.deepEqual(refs, ["a.js"]);
  const text = "  unchanged  ";
  normalizeReviewNoteText(text);
  composeReviewNote({ text, refs });
  assert.equal(text, "  unchanged  ");
  assert.equal(appendReviewNote("a", "b", { max: 10 }), "a\n\nb");
  assert.equal(appendReviewNote("a", "b", { max: 10 }), appendReviewNote("a", "b", { max: 10 }));
  // Very small / invalid bounds fall back safely without exceeding.
  assert.ok(appendReviewNote("abc", "def", { max: 2 }).length <= 2);
  assert.ok(appendReviewNote("abc", "def", { max: 0 }).length <= REVIEW_GOAL_REASON_MAX);
});

test("decision POST body and idempotency key are unchanged by review-note helpers", () => {
  const approval = {
    approvalId: "approval-27",
    taskId: "task-232",
    kind: "FINAL",
    approvalRev: "3",
    taskRev: "7",
    boundDigest: "sha256:" + "a".repeat(64),
    choices: ["ACCEPT", "RETURN"],
  };
  const beforeBody = JSON.stringify(decisionRequestBody(approval, "ACCEPT"));
  const beforeKey = decisionIdempotencyKey(approval, "ACCEPT");
  // Review-note helpers must not touch decision inputs; compute note and append.
  const note = composeReviewNote({ text: "Review note", refs: ["src/a.js:L12"] });
  appendReviewNote("reason", note, { max: REVIEW_GOAL_REASON_MAX, singleLine: true });
  appendReviewNote("steer", note, { max: REVIEW_STEER_MAX });
  assert.equal(JSON.stringify(decisionRequestBody(approval, "ACCEPT")), beforeBody);
  assert.equal(decisionIdempotencyKey(approval, "ACCEPT"), beforeKey);
  // Decision body keeps exactly the existing shape/fields (no reason/annotations).
  const body = decisionRequestBody(approval, "ACCEPT");
  assert.deepEqual(Object.keys(body).sort(), ["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev"]);
  assert.equal(body.choice, "ACCEPT");
  assert.equal(body.expectedTaskRev, "7");
  assert.equal(body.expectedApprovalRev, "3");
  assert.equal(JSON.stringify(body).includes("reason"), false);
  assert.equal(JSON.stringify(body).includes("annotation"), false);
  assert.match(beforeKey, /^ui-decision:approval-27:ACCEPT:3:7$/);
});

test("review-note limits and line bounds are stable for static guards", () => {
  assert.equal(REVIEW_NOTE_MAX_CHARS, 500);
  assert.equal(REVIEW_NOTE_MAX_REFS, 12);
  assert.equal(REVIEW_NOTE_REF_MAX, 512);
  assert.equal(REVIEW_STEER_MAX, 4000);
  assert.equal(REVIEW_GOAL_REASON_MAX, 512);
});

if (failures) {
  process.stderr.write(`${failures} Stage 5A review behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length} Stage 5A review behaviour checks passed\n`);
}
