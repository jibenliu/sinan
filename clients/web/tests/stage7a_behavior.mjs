/* Stage 7A pure checks: unified diff parser/folding, F7 change navigation,
 * whitespace/mode helpers, in-memory comments/selection/viewed/batch, and
 * pending-approval queue summaries. No DOM/network/storage. */

import assert from "node:assert/strict";
import {
  parseFileDiff, foldHunkRows, foldFileHunks, collectChanges, changeIndexFor,
  stepChangeIndex, visualizeWhitespace, effectiveDiffMode, formatCommentAnchor,
  reviewMemoryKey, createReviewMemory, addReviewComment, updateReviewComment,
  deleteReviewComment, setReviewCommentResolved, unresolvedReviewComments,
  resolvedReviewComments, commentAnchorLabel, commentsForAnchor, normalizeSelection,
  selectRow, extendSelection, selectionContains, selectionAnchorLabel, nextVisibleRow, toggleViewed,
  viewedProgress, isFileViewed, composeReviewBatch, pendingApprovalSummary,
  normalizeReviewCommentText, totalCommentChars, REVIEW_COMMENT_MAX_CHARS,
  REVIEW_COMMENTS_MAX, UNCHANGED_FOLD_THRESHOLD, DIFF_NARROW_MAX,
} from "../console/core/review.js";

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

const RICH = [
  "diff --git a/src/app.js b/src/app.js",
  "index 1111111..2222222 100644",
  "--- a/src/app.js",
  "+++ b/src/app.js",
  "@@ -1,13 +1,14 @@ function setup() {",
  " line 1",
  " line 2",
  " line 3",
  " line 4",
  " line 5",
  " line 6",
  " line 7",
  "-old line 8",
  "+new line 8",
  "+added line 9",
  " line 10",
  " line 11",
  " line 12",
  " line 13",
  " line 14",
  "@@ -30,5 +31,5 @@ function teardown() {",
  " ctx 30",
  "-old 31",
  "\\ No newline at end of file",
  "+new 31",
  " ctx 32",
  " ctx 33",
  " ctx 34",
  "",
].join("\n");

test("unified diff parser: hunks, dual line numbers, add/del/context, no-newline", () => {
  const parsed = parseFileDiff(RICH);
  assert.equal(parsed.hasHunks, true);
  assert.equal(parsed.malformed, false);
  assert.equal(parsed.hunkCount, 2);
  assert.equal(parsed.additions, 3);
  assert.equal(parsed.deletions, 2);
  const h0 = parsed.hunks[0];
  assert.equal(h0.oldStart, 1);
  assert.equal(h0.newStart, 1);
  assert.equal(h0.rows.length, 15);
  const del = h0.rows.find((r) => r.type === "del" && r.text === "old line 8");
  assert.equal(del.oldLine, 8);
  assert.equal(del.newLine, null);
  const add = h0.rows.find((r) => r.type === "add" && r.text === "new line 8");
  assert.equal(add.newLine, 8);
  assert.equal(add.oldLine, null);
  const ctx = h0.rows.find((r) => r.type === "context" && r.text === "line 1");
  assert.equal(ctx.oldLine, 1);
  assert.equal(ctx.newLine, 1);
  const h1 = parsed.hunks[1];
  const delNo = h1.rows.find((r) => r.type === "del");
  assert.equal(delNo.noNewline, true);
  assert.equal(delNo.oldLine, 31);
  assert.equal(h1.rows.find((r) => r.type === "add").newLine, 32);
});

test("unified diff parser: malformed / binary / truncated handling is honest", () => {
  const malformed = parseFileDiff("this is not a diff\n+orphan line");
  assert.equal(malformed.hasHunks, false);
  assert.equal(malformed.malformed, true);
  assert.ok(malformed.unparsed.length >= 1);
  const binary = parseFileDiff("Binary files a/logo.png and b/logo.png differ\n");
  assert.equal(binary.binary, true);
  assert.equal(binary.hasHunks, false);
  assert.equal(binary.malformed, false);
  const truncatedHunk = parseFileDiff("@@ -1,5 +1,5 @@\n line 1\n-old 2\n+new 2\n");
  assert.equal(truncatedHunk.hasHunks, true);
  assert.equal(truncatedHunk.hunks[0].truncated, true);
  const mixed = parseFileDiff("@@ -1,2 +1,2 @@\n-old\n+new\n@@ broken @@\n");
  assert.equal(mixed.hasHunks, true);
  assert.equal(mixed.malformed, true);
  assert.ok(mixed.unparsed.some((u) => u.type === "raw"));
});

test("unchanged context folding keeps boundary rows and never folds changes", () => {
  const parsed = parseFileDiff(RICH);
  const folded = foldHunkRows(parsed.hunks[0]);
  const foldRows = folded.rows.filter((r) => r.type === "fold");
  assert.equal(foldRows.length, 2);
  assert.equal(foldRows[0].count, 5); // lines 2..6 hidden; boundary line1 + line7 kept
  assert.equal(foldRows[0].hiddenRows.length, 5);
  assert.equal(foldRows[1].count, 3); // lines 11..13 hidden after the second context run
  assert.equal(foldRows[1].hiddenRows.length, 3);
  assert.equal(folded.rows[0].text, "line 1");
  assert.ok(folded.rows.some((r) => r.type === "add" && r.text === "new line 8"));
  // Expanded folds show every context row again.
  const expanded = foldHunkRows(parsed.hunks[0], { expanded: foldRows.map((r) => r.foldKey) });
  assert.equal(expanded.rows.length, parsed.hunks[0].rows.length);
  assert.equal(expanded.rows.some((r) => r.type === "fold"), false);
  // Threshold boundary: run of exactly threshold is not folded.
  const short = parseFileDiff("@@ -1,5 +1,5 @@\n a\n b\n c\n d\n-old\n+new\n");
  const f2 = foldHunkRows(short.hunks[0]);
  assert.equal(f2.rows.filter((r) => r.type === "fold").length, 0);
  const all = foldFileHunks(parsed);
  assert.equal(all.length, 2);
  assert.equal(all[0].rows.filter((r) => r.type === "fold").length, 2);
});

test("F7 change navigation: collect changes across files and wrap around", () => {
  const parsedFiles = [
    { fileIndex: 0, path: "a.js", parsed: parseFileDiff("@@ -1,2 +1,2 @@\n-a\n+b\n c\n") },
    { fileIndex: 1, path: "b.js", parsed: parseFileDiff("@@ -1,1 +1,2 @@\n x\n+y\n") },
  ];
  const changes = collectChanges(parsedFiles);
  assert.equal(changes.length, 3);
  assert.deepEqual(changes.map((c) => c.path), ["a.js", "a.js", "b.js"]);
  assert.equal(changeIndexFor(changes[0], changes), 0);
  assert.equal(changeIndexFor({ key: "missing" }, changes), -1);
  assert.equal(stepChangeIndex(-1, changes.length, 1), 0);
  assert.equal(stepChangeIndex(0, changes.length, 1), 1);
  assert.equal(stepChangeIndex(2, changes.length, 1), 0);
  assert.equal(stepChangeIndex(0, changes.length, -1), 2);
  assert.equal(stepChangeIndex(-1, changes.length, -1), 2);
  assert.equal(stepChangeIndex(0, 0, 1), -1);
});

test("whitespace markers and narrow-force-unified helpers", () => {
  assert.equal(visualizeWhitespace("a b\tc"), "a·b→c");
  assert.equal(visualizeWhitespace(""), "");
  assert.equal(effectiveDiffMode("split", 1440), "split");
  assert.equal(effectiveDiffMode("split", 1024), "split");
  assert.equal(effectiveDiffMode("split", 700), "unified");
  assert.equal(effectiveDiffMode("split", 390), "unified");
  assert.equal(effectiveDiffMode("unified", 1440), "unified");
  assert.equal(DIFF_NARROW_MAX, 700);
});

test("anchor labels: path:Lx, path:Lx-Ly, file-level", () => {
  assert.equal(formatCommentAnchor("src/a.js", 12, 12), "src/a.js:L12");
  assert.equal(formatCommentAnchor("src/a.js", 12, 14), "src/a.js:L12-L14");
  assert.equal(formatCommentAnchor("src/a.js", 14, 12), "src/a.js:L12-L14");
  assert.equal(formatCommentAnchor("src/a.js", 0, 0), "src/a.js");
  assert.equal(commentAnchorLabel({ kind: "file", path: "README.md" }), "README.md");
  assert.equal(commentAnchorLabel({ kind: "line", path: "src/a.js", startLine: 5, endLine: 7 }), "src/a.js:L5-L7");
});

test("comment normalization: plain text, CRLF, controls, ≤500, no HTML/script handling", () => {
  const ok = normalizeReviewCommentText("  hello\r\nworld\u0000  ");
  assert.equal(ok.error, "");
  assert.equal(ok.text, "hello\nworld");
  const tooLong = normalizeReviewCommentText("x".repeat(501));
  assert.equal(tooLong.error, "TOO_LONG");
  assert.equal(tooLong.length, REVIEW_COMMENT_MAX_CHARS);
  assert.equal(normalizeReviewCommentText("   \n ").error, "EMPTY");
  const html = normalizeReviewCommentText("<script>alert(1)</script>");
  assert.equal(html.text, "<script>alert(1)</script>"); // stored literally; UI must use textContent
});

test("comments: add line range, file-level, edit, resolve, delete, max 12 and bounds", () => {
  const mem = createReviewMemory("k");
  const r1 = addReviewComment(mem, { kind: "line", path: "src/a.js", startLine: 8, endLine: 9, startRow: 7, endRow: 9, hunkIndex: 0, text: "Please split this change." });
  assert.equal(r1.ok, true);
  assert.equal(r1.comment.id, "c1");
  assert.equal(commentAnchorLabel(r1.comment), "src/a.js:L8-L9");
  assert.equal(r1.comment.resolved, false);
  const fileCom = addReviewComment(mem, { kind: "file", path: "README.md", text: "File-level note." });
  assert.equal(fileCom.ok, true);
  assert.equal(fileCom.comment.kind, "file");
  assert.equal(mem.comments.length, 2);
  // Empty / too long / missing path / invalid range.
  assert.equal(addReviewComment(mem, { kind: "line", path: "src/a.js", startLine: 1, endLine: 1, text: "   " }).error, "EMPTY");
  assert.equal(addReviewComment(mem, { kind: "line", path: "src/a.js", startLine: 1, endLine: 1, text: "y".repeat(501) }).error, "TOO_LONG");
  assert.equal(addReviewComment(mem, { kind: "file", path: "", text: "x" }).error, "PATH_EMPTY");
  assert.equal(addReviewComment(mem, { kind: "line", path: "src/a.js", text: "x" }).error, "RANGE_INVALID");
  // Edit + resolve + reopen.
  const upd = updateReviewComment(mem, "c1", "Updated <b>plain</b> note");
  assert.equal(upd.ok, true);
  assert.equal(upd.comment.text, "Updated <b>plain</b> note");
  assert.ok(upd.comment.editedAt > 0);
  assert.equal(updateReviewComment(mem, "missing", "x").error, "NOT_FOUND");
  setReviewCommentResolved(mem, "c1", true);
  assert.equal(unresolvedReviewComments(mem).length, 1);
  assert.equal(resolvedReviewComments(mem).length, 1);
  setReviewCommentResolved(mem, "c1", false);
  assert.equal(unresolvedReviewComments(mem).length, 2);
  // Anchoring lookup.
  assert.equal(commentsForAnchor(mem, { path: "src/a.js", kind: "line", hunkIndex: 0, endRow: 9 }).length, 1);
  assert.equal(commentsForAnchor(mem, { path: "src/a.js", kind: "line", hunkIndex: 0, endRow: 8 }).length, 0);
  assert.equal(commentsForAnchor(mem, { path: "README.md", kind: "file" }).length, 1);
  // Max 12.
  const cap = createReviewMemory("cap");
  for (let i = 0; i < REVIEW_COMMENTS_MAX; i += 1) {
    assert.equal(addReviewComment(cap, { kind: "file", path: `f${i}.js`, text: `note ${i}` }).ok, true);
  }
  const over = addReviewComment(cap, { kind: "file", path: "extra.js", text: "one too many" });
  assert.equal(over.ok, false);
  assert.equal(over.error, "TOO_MANY");
  // Delete.
  assert.equal(deleteReviewComment(cap, "c1"), true);
  assert.equal(cap.comments.length, REVIEW_COMMENTS_MAX - 1);
  assert.equal(addReviewComment(cap, { kind: "file", path: "extra.js", text: "now fits" }).ok, true);
  // Total chars bounded.
  const big = createReviewMemory("big");
  for (let i = 0; i < 12; i += 1) {
    const adds = addReviewComment(big, { kind: "file", path: `g${i}.js`, text: "x".repeat(500) });
    if (i < 12) assert.equal(adds.ok, i < 12);
  }
  assert.equal(totalCommentChars(big.comments), 6000);
  assert.equal(addReviewComment(big, { kind: "file", path: "h.js", text: "x" }).error, "TOO_MANY");
});

test("line selection: click, shift range in same hunk, extend, contains, labels", () => {
  assert.equal(normalizeSelection(null), null);
  const base = { path: "src/a.js", hunkIndex: 0, rowIndex: 6, startLine: 7, endLine: 7 };
  const single = selectRow(null, base);
  assert.equal(single.endRow, 6);
  assert.equal(selectionAnchorLabel(single), "src/a.js:L7");
  const range = selectRow(single, { path: "src/a.js", hunkIndex: 0, rowIndex: 9, startLine: 10, endLine: 10 }, { shift: true });
  assert.equal(range.startRow, 6);
  assert.equal(range.endRow, 9);
  assert.equal(selectionAnchorLabel(range), "src/a.js:L7-L10");
  assert.equal(selectionContains(range, { path: "src/a.js", hunkIndex: 0, rowIndex: 8 }), true);
  assert.equal(selectionContains(range, { path: "src/a.js", hunkIndex: 1, rowIndex: 8 }), false);
  // Shift-click in a different hunk/path starts a new single selection.
  const otherHunk = selectRow(range, { path: "src/a.js", hunkIndex: 1, rowIndex: 2, startLine: 31, endLine: 31 }, { shift: true });
  assert.equal(otherHunk.startRow, 2);
  assert.equal(otherHunk.endRow, 2);
  const otherPath = selectRow(range, { path: "b.js", hunkIndex: 0, rowIndex: 1, startLine: 1, endLine: 1 }, { shift: true });
  assert.equal(otherPath.path, "b.js");
  // Shift-click UPWARD from an anchor must yield the full range (L8–L21), not
  // collapse to the anchor row. Clicking the anchor again collapses to single.
  const anchor21 = selectRow(null, { path: "web/index.html", hunkIndex: 0, rowIndex: 20, startLine: 21, endLine: 21 });
  assert.equal(selectionAnchorLabel(anchor21), "web/index.html:L21");
  const upShift = selectRow(anchor21, { path: "web/index.html", hunkIndex: 0, rowIndex: 7, startLine: 8, endLine: 8 }, { shift: true });
  assert.equal(upShift.startRow, 7);
  assert.equal(upShift.endRow, 20);
  assert.equal(selectionAnchorLabel(upShift), "web/index.html:L8-L21");
  // Downward shift from the same anchor yields the same range (anchor → clicked).
  const downShift = selectRow(anchor21, { path: "web/index.html", hunkIndex: 0, rowIndex: 25, startLine: 26, endLine: 26 }, { shift: true });
  assert.equal(selectionAnchorLabel(downShift), "web/index.html:L21-L26");
  // Shift-click from an existing range keeps the original anchor: upward moves
  // the start, downward moves the end; clicking the anchor collapses to single.
  const upFromRange = selectRow(downShift, { path: "web/index.html", hunkIndex: 0, rowIndex: 7, startLine: 8, endLine: 8 }, { shift: true });
  assert.equal(selectionAnchorLabel(upFromRange), "web/index.html:L8-L21");
  const downFromRange = selectRow(upFromRange, { path: "web/index.html", hunkIndex: 0, rowIndex: 25, startLine: 26, endLine: 26 }, { shift: true });
  assert.equal(selectionAnchorLabel(downFromRange), "web/index.html:L21-L26");
  const collapsed = selectRow(downFromRange, { path: "web/index.html", hunkIndex: 0, rowIndex: 20, startLine: 21, endLine: 21 }, { shift: true });
  assert.equal(collapsed.startRow, 20);
  assert.equal(collapsed.endRow, 20);
  assert.equal(selectionAnchorLabel(collapsed), "web/index.html:L21");
  // Extend down/up (keyboard/touch range).
  const down = extendSelection(single, { rowIndex: 7, line: 8 }, 1, 12);
  assert.equal(down.startRow, 6);
  assert.equal(down.endRow, 7);
  assert.equal(selectionAnchorLabel(down), "src/a.js:L7-L8");
  const down2 = extendSelection(down, { rowIndex: 8, line: 9 }, 1, 12);
  assert.equal(selectionAnchorLabel(down2), "src/a.js:L7-L9");
  const up = extendSelection(down2, { rowIndex: 5, line: 6 }, -1, 12);
  assert.equal(up.startRow, 5);
  assert.equal(up.endRow, 8);
  assert.equal(selectionAnchorLabel(up), "src/a.js:L6-L9");
  assert.equal(extendSelection({ ...single, endRow: 12 }, { rowIndex: 13, line: 14 }, 1, 12).endRow, 12);
});

test("folded context: visible-row stepping skips hidden rows in both directions", () => {
  // Visible rows around a folded run (e.g. raw rows 0, 7, 15, 16 visible;
  // rows 1..6 hidden in a fold). Extend/step must never land on hidden rows.
  const visible = [0, 7, 15, 16];
  assert.equal(nextVisibleRow(visible, 0, 1), 7);
  assert.equal(nextVisibleRow(visible, 7, 1), 15);
  assert.equal(nextVisibleRow(visible, 16, 1), -1);
  assert.equal(nextVisibleRow(visible, 15, -1), 7);
  assert.equal(nextVisibleRow(visible, 0, -1), -1);
  assert.equal(nextVisibleRow(visible, 3, 1), 7); // hidden current → next visible
  assert.equal(nextVisibleRow(visible, 3, -1), 0);
  assert.equal(nextVisibleRow([], 0, 1), -1);
  assert.equal(nextVisibleRow([2, 2, 1, 5], 2, 1), 5);
  assert.equal(nextVisibleRow([2, 2, 1, 5], 2, -1), 1);
});

test("viewed progress: toggle, x/y, next unviewed, reset semantics", () => {
  const files = [{ path: "a.js" }, { path: "b.js" }, { path: "c.js" }];
  let mem = createReviewMemory("k");
  assert.deepEqual(viewedProgress(files, mem.viewed), { total: 3, viewed: 0, nextPath: "a.js" });
  assert.equal(toggleViewed(mem, "a.js"), true);
  assert.equal(isFileViewed(mem.viewed, "a.js"), true);
  assert.deepEqual(viewedProgress(files, mem.viewed), { total: 3, viewed: 1, nextPath: "b.js" });
  assert.equal(toggleViewed(mem, "b.js"), true);
  assert.equal(toggleViewed(mem, "a.js"), false); // unview
  assert.equal(viewedProgress(files, mem.viewed).nextPath, "a.js");
  assert.equal(viewedProgress([...files, { path: "a.js" }], mem.viewed).total, 3); // dedupe
  assert.equal(viewedProgress([], ["a.js"]).viewed, 0);
  assert.equal(toggleViewed(mem, ""), false);
});

test("memory key: task + approval + boundDigest + previewDigest/paths", () => {
  const k1 = reviewMemoryKey("task-1", "approval-1", "sha256:aa", "sha256:pp", ["a.js"]);
  const k2 = reviewMemoryKey("task-1", "approval-1", "sha256:aa", "sha256:pp", ["b.js"]);
  const k3 = reviewMemoryKey("task-1", "approval-1", "sha256:bb", "sha256:pp", ["a.js"]);
  const k4 = reviewMemoryKey("task-2", "approval-1", "sha256:aa", "sha256:pp", ["a.js"]);
  assert.equal(k1, k2);
  assert.notEqual(k1, k3);
  assert.notEqual(k1, k4);
  assert.notEqual(k1, reviewMemoryKey("task-1", "approval-1", "sha256:aa", "", ["a.js"]));
  assert.equal(reviewMemoryKey("t", "a", "b", "", ["x", "y"]), "t::a::b::paths:x|y");
});

test("batch composition: note + refs + unresolved comments only; file/line anchors; plain text", () => {
  const mem = createReviewMemory("k");
  addReviewComment(mem, { kind: "line", path: "src/app.js", startLine: 8, endLine: 9, startRow: 7, endRow: 9, hunkIndex: 0, text: "Split this change." });
  addReviewComment(mem, { kind: "file", path: "README.md", text: "Fix typo." });
  const resolved = addReviewComment(mem, { kind: "line", path: "src/app.js", startLine: 20, endLine: 20, text: "Already handled." });
  setReviewCommentResolved(mem, resolved.comment.id, true);
  assert.equal(unresolvedReviewComments(mem).length, 2);
  const batch = composeReviewBatch({
    text: "Overall looks good.",
    refs: ["src/app.js", "src/app.js:L8"],
    comments: mem.comments,
    refsHeading: "References",
    commentsHeading: "Comments",
    commentsNote: "in-session; not persisted",
  });
  assert.match(batch, /Overall looks good\./);
  assert.match(batch, /References:\n- src\/app\.js\n- src\/app\.js:L8/);
  assert.match(batch, /Comments \(in-session; not persisted\):/);
  assert.match(batch, /- src\/app\.js:L8-L9: Split this change\./);
  assert.match(batch, /- README\.md: Fix typo\./);
  assert.equal(batch.includes("Already handled."), false);
  // No note/refs → comments block only; no comments → note/refs only (Stage 5A parity).
  const onlyComments = composeReviewBatch({ comments: mem.comments, commentsHeading: "Comments" });
  assert.match(onlyComments, /^- src\/app\.js:L8-L9/m);
  assert.equal(onlyComments.startsWith("Comments:"), true);
  const noteOnly = composeReviewBatch({ text: "Just a note", refs: ["a.js"], refsHeading: "References" });
  assert.equal(noteOnly, "Just a note\n\nReferences:\n- a.js");
  assert.equal(composeReviewBatch({}), "");
  // Multi-line comments stay plain and readable; HTML is literal text.
  const multi = createReviewMemory("m");
  addReviewComment(multi, { kind: "file", path: "x.html", text: "<b>not html</b>\nsecond line" });
  const b2 = composeReviewBatch({ comments: multi.comments, commentsHeading: "Comments" });
  assert.match(b2, /- x\.html: <b>not html<\/b>\n  second line/);
});

test("pending queue summary: counts, kinds, earliest deadline, next-pending cycling", () => {
  const now = 1_000_000;
  const entries = [
    { approvalId: "ap-1", kind: "CORRECTION", effectiveState: "PENDING", deadlineMs: now + 60_000 },
    { approvalId: "ap-2", kind: "FINAL", effectiveState: "PENDING", deadlineMs: now + 30_000 },
    { approvalId: "ap-3", kind: "CORRECTION", effectiveState: "DECIDED", deadlineMs: now + 10_000 },
    { approvalId: "ap-4", kind: "CORRECTION", effectiveState: "PENDING", deadlineMs: now + 90_000 },
  ];
  const s = pendingApprovalSummary(entries, { now, selectedId: "ap-1" });
  assert.equal(s.pendingCount, 3);
  assert.deepEqual(s.kinds, ["CORRECTION", "FINAL"]);
  assert.equal(s.earliestDeadlineMs, now + 30_000);
  assert.equal(s.remainingMs, 30_000);
  assert.equal(s.nextId, "ap-2");
  const s2 = pendingApprovalSummary(entries, { now, selectedId: "ap-2" });
  assert.equal(s2.nextId, "ap-4");
  const s3 = pendingApprovalSummary(entries, { now, selectedId: "ap-4" });
  assert.equal(s3.nextId, "ap-1");
  const s4 = pendingApprovalSummary(entries, { now, selectedId: "ap-3" });
  assert.equal(s4.nextId, "ap-1");
  const single = pendingApprovalSummary([entries[0]], { now, selectedId: "ap-1" });
  assert.equal(single.pendingCount, 1);
  assert.equal(single.nextId, "");
  const none = pendingApprovalSummary([entries[2]], { now });
  assert.equal(none.pendingCount, 0);
  assert.equal(none.nextId, "");
});

if (failures) {
  process.stderr.write(`${failures} Stage 7A behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length} Stage 7A behaviour checks passed\n`);
}
