/* Stage 15 / 5B v0 pure checks: 7A comment → annotations[] mapping (side/line/
 * hunk/previewDigest, resolved/file-level/empty exclusion, limits), canonical
 * 16KB preflight, 4/5/6-field decision body parity, and persisted read-only
 * annotation view models from server-confirmed decisions. No DOM/network. */

import assert from "node:assert/strict";
import {
  REVIEW_ANNOTATION_MAX_COUNT,
  REVIEW_ANNOTATION_TOTAL_MAX_BYTES,
  annotationHunkLocator,
  annotationPathIsValid,
  annotationsFromReviewComments,
  canonicalAnnotationBytes,
  clearSubmittedReviewComments,
  parseFileDiff,
  persistedAnnotationAnchor,
  persistedAnnotationEntries,
} from "../console/core/review.js";
import {
  approvalQuorum,
  decisionIdempotencyKey,
  decisionRequestBody,
  normalizeDecisionAnnotations,
} from "../console/core/workbench.js";

const tests = [];
let failures = 0;
function test(name, fn) {
  tests.push(name);
  try {
    fn();
  } catch (e) {
    failures += 1;
    process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`);
  }
}

const DIGEST = "sha256:" + "b".repeat(64);
const DIFF = [
  "diff --git a/src/app.js b/src/app.js",
  "index 1111111..2222222 100644",
  "--- a/src/app.js",
  "+++ b/src/app.js",
  "@@ -1,4 +1,5 @@ function demo() {",
  " context one",
  "-old line two",
  "+new line two",
  "+added line three",
  " context four",
  " context five",
  "",
].join("\n");
const PARSED = [{ path: "src/app.js", parsed: parseFileDiff(DIFF) }];
const HUNK = "@@ -1,4 +1,5 @@";

function comment(over = {}) {
  return {
    id: "c1",
    kind: "line",
    path: "src/app.js",
    hunkIndex: 0,
    startRow: 2,
    endRow: 3,
    startLine: 2,
    endLine: 3,
    text: "new-side note",
    resolved: false,
    ...over,
  };
}

test("hunk locator: only the truthful @@ prefix; missing → empty", () => {
  assert.equal(annotationHunkLocator("@@ -1,4 +1,5 @@ function demo() {"), HUNK);
  assert.equal(annotationHunkLocator("@@ -10 +10 @@"), "@@ -10 +10 @@");
  assert.equal(annotationHunkLocator("not a hunk"), "");
  assert.equal(annotationHunkLocator({ header: "@@ -2,2 +2,3 @@ x" }), "@@ -2,2 +2,3 @@");
  assert.equal(annotationHunkLocator(null), "");
});

test("path validation matches pinned repo-relative rules", () => {
  for (const ok of ["web/index.html", "src/a b.js", "a/b/c.txt", "file.md"]) assert.equal(annotationPathIsValid(ok), true, ok);
  for (const bad of ["", "/abs/path", "a\\b.js", "./a.js", "a/../b.js", "a//b.js", "a/", "bad\u0000name", "x".repeat(513)]) {
    assert.equal(annotationPathIsValid(bad), false, JSON.stringify(bad));
  }
});

test("new-side range: inclusive line/endLine from new lines, order + pinned 7 fields", () => {
  const out = annotationsFromReviewComments(
    [comment({ text: "first new" }), comment({ id: "c2", startRow: 3, endRow: 5, startLine: 3, endLine: 5, text: "second new" })],
    PARSED,
    { previewDigest: DIGEST }
  );
  assert.equal(out.ok, true);
  assert.equal(out.count, 2);
  assert.deepEqual(out.annotations.map((a) => [a.side, a.line, a.endLine, a.body]), [
    ["new", 2, 3, "first new"],
    ["new", 3, 5, "second new"],
  ]);
  assert.deepEqual(Object.keys(out.annotations[0]).sort(), ["body", "endLine", "hunk", "line", "path", "previewDigest", "side"]);
  assert.equal(out.annotations[0].hunk, HUNK);
  assert.equal(out.annotations[0].previewDigest, DIGEST);
  assert.equal(out.annotations[0].path, "src/app.js");
  assert.deepEqual(out.skipped, { fileLevel: 0, resolved: 0, empty: 0 });
});

test("old-only selection → side old with old-line range", () => {
  const out = annotationsFromReviewComments(
    [comment({ startRow: 1, endRow: 1, startLine: 2, endLine: 2, text: "removed line comment" })],
    PARSED
  );
  assert.equal(out.ok, true);
  assert.deepEqual(out.annotations.map((a) => [a.side, a.line, a.endLine]), [["old", 2, 2]]);
  assert.equal(out.annotations[0].previewDigest, null);
});

test("mixed old+new selection uses new-side range (never a fake old/new mix)", () => {
  const out = annotationsFromReviewComments(
    [comment({ startRow: 1, endRow: 2, startLine: 2, endLine: 2, text: "replacement note" })],
    PARSED
  );
  assert.equal(out.ok, true);
  assert.deepEqual(out.annotations.map((a) => [a.side, a.line, a.endLine]), [["new", 2, 2]]);
});

test("context row anchors on new side; single line endLine equals line", () => {
  const out = annotationsFromReviewComments(
    [comment({ startRow: 4, endRow: 4, startLine: 4, endLine: 4, text: "context note" })],
    PARSED
  );
  assert.equal(out.annotations[0].side, "new");
  assert.equal(out.annotations[0].line, 4);
  assert.equal(out.annotations[0].endLine, 4);
});

test("exclude file-level, resolved, empty; preserve unresolved comment order", () => {
  const comments = [
    comment({ id: "a", text: "first unresolved" }),
    comment({ id: "b", kind: "file", startRow: -1, endRow: -1, startLine: 0, endLine: 0, text: "file-level draft" }),
    comment({ id: "c", resolved: true, text: "resolved draft" }),
    comment({ id: "d", text: "   \n\t " }),
    comment({ id: "e", startRow: 4, endRow: 4, startLine: 4, endLine: 4, text: "last unresolved" }),
  ];
  const out = annotationsFromReviewComments(comments, PARSED);
  assert.equal(out.ok, true);
  assert.deepEqual(out.annotations.map((a) => a.body), ["first unresolved", "last unresolved"]);
  assert.deepEqual(out.skipped, { fileLevel: 1, resolved: 1, empty: 1 });
  assert.equal(out.count, 2);
  assert.deepEqual(out.commentIds, ["a", "e"]);
});

test("post-success reconciliation: clear only submitted comments; drafts stay; failure keeps drafts", () => {
  const memory = { comments: [] };
  const draft = (id, over = {}) => ({
    id, kind: "line", path: "src/app.js", hunkIndex: 0, startRow: 2, endRow: 2, startLine: 2, endLine: 2,
    text: `note ${id}`, resolved: false, ...over,
  });
  memory.comments = [
    draft("c1"),
    draft("c2", { kind: "file", text: "file draft" }),
    draft("c3", { resolved: true, text: "resolved draft" }),
    draft("c4"),
  ];
  const plan = annotationsFromReviewComments(memory.comments, PARSED);
  assert.equal(plan.ok, true);
  assert.deepEqual(plan.commentIds, ["c1", "c4"]);
  // Pending/failed decision: nothing cleared, drafts still all present (no saved UI data).
  assert.equal(memory.comments.length, 4);
  // Confirmed success: exactly the submitted comments leave session memory.
  const cleared = clearSubmittedReviewComments(memory, plan.commentIds);
  assert.equal(cleared, 2);
  assert.deepEqual(memory.comments.map((c) => c.id), ["c2", "c3"]);
  assert.equal(memory.comments[0].kind, "file");
  assert.equal(memory.comments[1].resolved, true);
  // Idempotent / no-op when nothing was submitted.
  assert.equal(clearSubmittedReviewComments(memory, plan.commentIds), 0);
  assert.equal(clearSubmittedReviewComments(memory, []), 0);
  assert.equal(memory.comments.length, 2);
  // A second decision only sees remaining drafts (file-level excluded → empty payload).
  const second = annotationsFromReviewComments(memory.comments, PARSED);
  assert.equal(second.ok, true);
  assert.equal(second.count, 0);
  assert.deepEqual(second.commentIds, []);
});

test("missing/unknown anchor or invalid path/body blocks (no fake line)", () => {
  assert.equal(annotationsFromReviewComments([comment({ hunkIndex: 9 })], PARSED).code, "INVALID_ANCHOR");
  assert.equal(annotationsFromReviewComments([comment({ startRow: 99, endRow: 99 })], PARSED).code, "INVALID_ANCHOR");
  assert.equal(annotationsFromReviewComments([comment({ path: "../escape" })], PARSED).code, "INVALID_PATH");
  assert.equal(annotationsFromReviewComments([comment({ text: "x".repeat(501) })], PARSED).code, "BODY_TOO_LONG");
  assert.equal(annotationsFromReviewComments([comment()], []).code, "INVALID_ANCHOR");
});

test("limits: UI 12×500 CJK can exceed 16KB and is blocked without silent drop", () => {
  const many = Array.from({ length: 12 }, (_, i) =>
    comment({ id: `c${i}`, startRow: 2, endRow: 2, startLine: 2, endLine: 2, text: "批".repeat(500) })
  );
  const out = annotationsFromReviewComments(many, PARSED, { previewDigest: DIGEST });
  assert.equal(out.ok, false);
  assert.equal(out.code, "TOO_LARGE");
  assert.ok(out.bytes > REVIEW_ANNOTATION_TOTAL_MAX_BYTES);
  assert.equal(out.count, 12);
});

test("too many annotations (>20 server cap) blocked; canonical byte rule matches JSON sort_keys/separators", () => {
  const over = Array.from({ length: 21 }, (_, i) =>
    comment({ id: `c${i}`, startRow: 2, endRow: 2, startLine: 2, endLine: 2, text: "x" })
  );
  assert.equal(annotationsFromReviewComments(over, PARSED).code, "TOO_MANY");
  assert.equal(REVIEW_ANNOTATION_MAX_COUNT, 20);
  const one = annotationsFromReviewComments([comment({ text: "a\nb" })], PARSED, { previewDigest: DIGEST });
  const canonical = JSON.stringify([
    { body: "a\nb", endLine: 3, hunk: HUNK, line: 2, path: "src/app.js", previewDigest: DIGEST, side: "new" },
  ]);
  assert.equal(canonicalAnnotationBytes(one.annotations), new TextEncoder().encode(canonical).length);
  assert.equal(canonicalAnnotationBytes([]), 2);
});

test("previewDigest: valid included, absent/invalid omitted (null)", () => {
  assert.equal(annotationsFromReviewComments([comment()], PARSED).annotations[0].previewDigest, null);
  assert.equal(annotationsFromReviewComments([comment()], PARSED, { previewDigest: "not-a-digest" }).annotations[0].previewDigest, null);
  assert.equal(annotationsFromReviewComments([comment()], PARSED, { previewDigest: DIGEST }).annotations[0].previewDigest, DIGEST);
});

test("decision body parity: 4 fields when empty; reason/annotations add only their field", () => {
  const approval = {
    approvalId: "approval-27",
    taskId: "task-232",
    kind: "FINAL",
    approvalRev: "3",
    taskRev: "7",
    boundDigest: "sha256:" + "a".repeat(64),
    choices: ["ACCEPT", "RETURN"],
  };
  const annotations = annotationsFromReviewComments([comment()], PARSED, { previewDigest: DIGEST }).annotations;
  const plain = decisionRequestBody(approval, "ACCEPT");
  assert.deepEqual(Object.keys(plain).sort(), ["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev"]);
  assert.equal(JSON.stringify(plain).includes("annotation"), false);
  assert.deepEqual(decisionRequestBody(approval, "ACCEPT", "", []), plain);
  assert.deepEqual(decisionRequestBody(approval, "ACCEPT", "", null), plain);
  const reasonOnly = decisionRequestBody(approval, "ACCEPT", "reviewed");
  assert.deepEqual(Object.keys(reasonOnly).sort(), ["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev", "reason"]);
  const annOnly = decisionRequestBody(approval, "ACCEPT", "", annotations);
  assert.deepEqual(Object.keys(annOnly).sort(), ["annotations", "boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev"]);
  assert.deepEqual(annOnly.annotations, annotations);
  const both = decisionRequestBody(approval, "ACCEPT", "reviewed", annotations);
  assert.deepEqual(Object.keys(both).sort(), ["annotations", "boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev", "reason"]);
  assert.equal(both.annotations.length, 1);
  assert.equal(JSON.stringify(decisionRequestBody(approval, "ACCEPT", "reviewed")).includes("annotation"), false);
});

test("idempotency key is unchanged by annotations (server digest owns conflict semantics)", () => {
  const approval = { approvalId: "approval-27", taskId: "task-1", approvalRev: "3", taskRev: "7", boundDigest: "sha256:" + "a".repeat(64), choices: ["ACCEPT"] };
  const annotations = annotationsFromReviewComments([comment()], PARSED).annotations;
  assert.equal(decisionIdempotencyKey(approval, "ACCEPT"), "ui-decision:approval-27:ACCEPT:3:7");
  assert.equal(decisionIdempotencyKey(approval, "ACCEPT"), decisionIdempotencyKey({ ...approval, annotations }, "ACCEPT"));
});

test("normalizeDecisionAnnotations: all 7 fields; null/legacy → []; missing anchor kept honest", () => {
  assert.deepEqual(normalizeDecisionAnnotations(undefined), []);
  assert.deepEqual(normalizeDecisionAnnotations(null), []);
  assert.deepEqual(normalizeDecisionAnnotations("bad"), []);
  const raw = [
    { path: " src/app.js ", side: "old", line: 2, endLine: 3, hunk: HUNK, body: "old note", previewDigest: DIGEST, actor: "ignored" },
    { path: "src/app.js", side: "new", line: 4, endLine: 4, hunk: null, body: "new note", previewDigest: null },
    { path: "src/app.js", line: 9, body: "missing side/end", side: "weird" },
    { body: "no path, no line" },
  ];
  const out = normalizeDecisionAnnotations(raw);
  assert.equal(out.length, 4);
  assert.deepEqual(out[0], { path: "src/app.js", side: "old", line: 2, endLine: 3, hunk: HUNK, body: "old note", previewDigest: DIGEST });
  assert.equal("actor" in out[0], false);
  assert.deepEqual(out[1], { path: "src/app.js", side: "new", line: 4, endLine: 4, hunk: null, body: "new note", previewDigest: null });
  assert.equal(out[2].side, "");
  assert.equal(out[2].line, 9);
  assert.equal(out[2].endLine, 9);
  assert.equal(out[3].path, "");
  assert.equal(out[3].line, 0);
});

test("approvalQuorum passes annotations for all decisions; old/synthetic → []", () => {
  const ann = { path: "web/index.html", side: "new", line: 12, endLine: 14, hunk: HUNK, body: "first approver note", previewDigest: DIGEST };
  const approval = {
    approvalId: "approval-1",
    requiredApprovals: 2,
    state: "PENDING",
    decisions: [
      { decisionId: "approval-1:decision:1", actor: "erin@example.com", choice: "CORRECT", decidedAt: "2026-12-24T10:00:00Z", annotations: [ann] },
      { decisionId: "approval-1:decision:2", actor: "carol@example.com", choice: "CORRECT", decidedAt: "2026-12-24T10:01:00Z", reason: "ok" },
    ],
  };
  const q = approvalQuorum(approval);
  assert.equal(q.decisions.length, 2);
  assert.equal(q.decisions[0].actor, "erin@example.com");
  assert.deepEqual(q.decisions[0].annotations, [ann]);
  assert.deepEqual(q.decisions[1].annotations, []);
  assert.equal(q.decisions[1].reason, "ok");
  const legacy = approvalQuorum({ approvalId: "approval-2", requiredApprovals: 1, state: "DECIDED", actor: "erin@example.com", choice: "ACCEPT", decidedAt: "2026-12-24T10:00:00Z" });
  assert.equal(legacy.decisions.length, 1);
  assert.deepEqual(legacy.decisions[0].annotations, []);
});

test("persisted annotations view model spans ALL decisions with actor/anchor/body, read-only order", () => {
  const decisions = [
    {
      decisionId: "approval-1:decision:1",
      actor: "erin@example.com",
      choice: "CORRECT",
      annotations: [
        { path: "web/index.html", side: "new", line: 12, endLine: 14, hunk: HUNK, body: "first note", previewDigest: DIGEST },
        { path: "web/index.html", side: "old", line: 8, endLine: 8, hunk: HUNK, body: "old-side note", previewDigest: null },
      ],
    },
    {
      decisionId: "approval-1:decision:2",
      actor: "carol@example.com",
      choice: "CORRECT",
      annotations: [{ path: "ac/store.py", side: "new", line: 3, endLine: 4, hunk: null, body: "second approver note", previewDigest: null }],
    },
    { decisionId: "approval-1:decision:3", actor: "dave@example.com", choice: "ACCEPT", annotations: [] },
  ];
  const entries = persistedAnnotationEntries(decisions);
  assert.equal(entries.length, 3);
  assert.deepEqual(entries.map((e) => [e.actor, e.anchorText, e.side, e.body, e.decisionId]), [
    ["erin@example.com", "web/index.html:L12-L14", "new", "first note", "approval-1:decision:1"],
    ["erin@example.com", "web/index.html:L8", "old", "old-side note", "approval-1:decision:1"],
    ["carol@example.com", "ac/store.py:L3-L4", "new", "second approver note", "approval-1:decision:2"],
  ]);
  assert.equal(entries[0].decisionIndex, 0);
  assert.equal(entries[2].decisionIndex, 1);
  assert.equal(entries[0].anchorMissing, false);
  assert.equal(entries[2].hunk, "");
  // No drafts/annotations in non-decision inputs; old decisions simply produce none.
  assert.deepEqual(persistedAnnotationEntries([]), []);
  assert.deepEqual(persistedAnnotationEntries([{ actor: "old", choice: "ACCEPT" }]), []);
  assert.deepEqual(persistedAnnotationEntries([{ actor: "old", annotations: null }]), []);
});

test("persisted anchor falls back honestly when line or path is missing (no fake Lx)", () => {
  const noLine = persistedAnnotationAnchor({ path: "web/index.html", side: "new", body: "x" });
  assert.equal(noLine.missing, true);
  assert.equal(noLine.text, "web/index.html");
  assert.equal(noLine.text.includes(":L"), false);
  const noPath = persistedAnnotationAnchor({ line: 12, endLine: 12, body: "x" });
  assert.equal(noPath.missing, true);
  assert.equal(noPath.text, "");
  const empty = persistedAnnotationAnchor(null);
  assert.equal(empty.missing, true);
  assert.equal(empty.text, "");
  const entries = persistedAnnotationEntries([{ actor: "a", annotations: [{ side: "new", body: "x" }] }]);
  assert.equal(entries.length, 1);
  assert.equal(entries[0].anchorMissing, true);
  assert.equal(entries[0].anchorText, "");
  assert.equal(entries[0].actor, "a");
});

console.log(`Stage 15 behaviour checks: ${tests.length - failures}/${tests.length} passed`);
if (failures) process.exit(1);
console.log("Stage 15 behaviour checks passed");
