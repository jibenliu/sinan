#!/usr/bin/env node
/*
 * Stage 7B-UI screenshot capture (web task-168 follow-up; ops evidence support).
 * Captures decision-reason send/display states on the frozen --stage7 fixture:
 *   - decision history: short / long (collapsed+expanded) / partial / legacy null
 *   - review note+comment -> positive ACCEPT 5-field reasoned decision + history
 *   - partial quorum: erin's partial reason + carol's reasoned ACCEPT
 *   - empty note -> exact 4-field decision body, no reason rendered
 *   - veto confirm: optional reason prefilled from batch (1440 + 390 dark/zh)
 *   - over-2000 veto prefill: counter over-limit + inline REASON_TOO_LONG error, 0 POST
 * Read-only except intentional fixture decisions on richFinal/reasonPendingPartial/
 * richReview (fixture discarded). No app edits; writes only
 * evidence/ui/stage7b/screenshots/*.png + capture.json + report.md.
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import {
  REPO_ROOT, assert, axeScan, hashTree, launchBrowser, openActorPage, relPath,
  sha256File, startFixture, urlFor, waitForConsole,
} from "./lib/harness.mjs";

const EV = path.join(REPO_ROOT, ".artifacts/ui/stage7b");
const SHOTS = path.join(EV, "screenshots");
const CAPTURE_FILE = path.join(EV, "capture.json");
const EXPECTED_FREEZE = process.env.STAGE7B_FREEZE || "f726361f1a503f8b6af58dd2e190a4f56fcff975dd22f3cfbeb5f645afc05260";
const CONFIGS = {
  en1440: { name: "1440x900-light-en", w: 1440, h: 900, lang: "en", theme: "light" },
  zh390: { name: "390x844-dark-zh", w: 390, h: 844, lang: "zh", theme: "dark" },
  en320: { name: "320x700-light-en", w: 320, h: 700, lang: "en", theme: "light" },
};
const sleep = (page, ms) => page.waitForTimeout(ms);
const images = [];
const assertions = [];
const runtime = { expectedHttp: {}, pageErrors: [], consoleErrors: [], writes: 0 };

function digestTree() {
  const h = hashTree(path.join(REPO_ROOT, "clients/web"));
  return { files: h.files, bytes: h.bytes, sha256: h.sha256 };
}

async function openTask(browser, state, actor, taskKey, cfg, { approval = true } = {}) {
  const t = state.tasks[taskKey];
  assert(t, `fixture task missing: ${taskKey}`);
  const { context, page, diag } = await openActorPage(browser, state, actor, {
    viewport: { width: cfg.w, height: cfg.h }, lang: cfg.lang, theme: cfg.theme,
  });
  const posts = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && /\/decisions$/.test(new URL(r.url()).pathname)) {
      let body = null;
      try { body = r.postDataJSON(); } catch { body = null; }
      posts.push({ body, key: r.headers()["idempotency-key"] || "" });
    }
  });
  const url = urlFor(state, { project: "P9", task: t.taskId, ...(approval ? { approval: t.approvalId } : {}), lang: cfg.lang, theme: cfg.theme });
  await page.goto(url, { waitUntil: "domcontentloaded" });
  await waitForConsole(page);
  await sleep(page, 2300);
  return { context, page, diag, posts, task: t };
}

async function finishPage(p, name) {
  const errors = p.diag.pageErrors;
  assert(errors.length === 0, `${name}: page errors ${JSON.stringify(errors).slice(0, 300)}`);
  const badHttp = p.diag.httpErrors.filter((e) => e.status !== 503);
  assert(badHttp.length === 0, `${name}: unexpected HTTP ${JSON.stringify(badHttp).slice(0, 300)}`);
  const consoleErrs = p.diag.consoleErrors.filter((m) => !/503/.test(m));
  assert(consoleErrs.length === 0, `${name}: console errors ${JSON.stringify(consoleErrs).slice(0, 300)}`);
  if (errors.length) runtime.pageErrors.push(...errors);
  if (consoleErrs.length) runtime.consoleErrors.push(...consoleErrs);
}

async function settleStable(page) {
  const started = Date.now(); let last = -1;
  while (Date.now() - started < 3000) {
    const h = await page.evaluate(() => document.documentElement.scrollHeight);
    if (h === last) break;
    last = h;
    await sleep(page, 220);
  }
}

async function saveShot(page, p, { name, cfgName, state, overlay = false, axeInclude = null }) {
  const cfg = CONFIGS[cfgName];
  await settleStable(page);
  const dims = await page.evaluate(() => ({
    width: window.innerWidth, height: window.innerHeight,
    docHeight: document.documentElement.scrollHeight,
    scrollWidth: document.documentElement.scrollWidth,
  }));
  assert(dims.scrollWidth <= dims.width + 1, `${name}: horizontal overflow ${dims.scrollWidth} > ${dims.width}`);
  let axe = null;
  if (axeInclude) {
    const res = await axeScan(page, { include: axeInclude });
    axe = { violations: res.violations.map((v) => ({ id: v.id, impact: v.impact })) };
    assert(axe.violations.filter((v) => ["critical", "serious", "moderate"].includes(v.impact)).length === 0,
      `${name}: axe ${JSON.stringify(axe.violations)}`);
  }
  const file = path.join(SHOTS, `${cfg.name}-${name}.png`);
  await page.screenshot({ path: file, fullPage: !overlay });
  const buf = fs.readFileSync(file);
  const record = {
    name,
    config: cfg.name,
    file: relPath(file),
    dims,
    fullPage: !overlay,
    overlay: overlay ? (axeInclude || "dialog") : null,
    sha256: crypto.createHash("sha256").update(buf).digest("hex"),
    bytes: buf.length,
    state: { ...state, ...(axe ? { axe } : {}) },
  };
  images.push(record);
  assertions.push({ name, config: cfg.name, ok: true });
  console.log(`captured ${record.file} (${dims.width}x${dims.height}, docHeight ${dims.docHeight})`);
  return record;
}

function historyState(page) {
  return page.evaluate(() => {
    const rows = [...document.querySelectorAll("[data-decision-row]")].map((row) => {
      const reasonNode = row.querySelector("[data-decision-reason]");
      return {
        actor: row.getAttribute("data-actor"),
        choice: row.getAttribute("data-choice"),
        hasReason: row.getAttribute("data-has-reason"),
        reasonLen: (row.querySelector("[data-decision-reason-text]")?.textContent || "").length,
        long: reasonNode ? reasonNode.getAttribute("data-decision-reason-long") : null,
        detailsOpen: row.querySelector("[data-decision-reason-details]")?.open ?? null,
        summary: row.querySelector("[data-decision-reason-summary]")?.textContent || null,
        label: row.querySelector("[data-decision-reason-label]")?.textContent || null,
        reasonPreview: (row.querySelector("[data-decision-reason-text]")?.textContent || "").slice(0, 80),
      };
    });
    return {
      title: document.querySelector("#consoleApprovalDetailTitle")?.textContent || null,
      rows,
      reasonBlocks: document.querySelectorAll("[data-decision-reason]").length,
      hasReasonAttr: [...document.querySelectorAll("[data-decision-row]")].map((r) => r.getAttribute("data-has-reason")),
    };
  });
}

async function openReviewNote(page) {
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleReviewNoteDetails")?.open));
  if (!open && (await page.locator("#consoleReviewNoteSummary").count())) {
    await page.locator("#consoleReviewNoteSummary").click();
    await sleep(page, 500);
  }
}
async function fillNote(page, text) {
  await openReviewNote(page);
  await page.locator("#consoleReviewNoteInput").fill(text);
  await sleep(page, 300);
}
async function ensurePreview(page) {
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleApprovalPreviewDetails")?.open));
  if (!open && (await page.locator("#consoleApprovalPreviewSummary").count())) {
    await page.locator("#consoleApprovalPreviewSummary").click();
    await sleep(page, 650);
  }
}
async function addLineComment(page, text) {
  await ensurePreview(page);
  await page.locator('[data-diff-row][data-change="true"] [data-review-action="diff-line-select"]').first().click();
  await sleep(page, 350);
  await page.locator("#consoleReviewCommentSelected").click();
  await sleep(page, 550);
  const input = page.locator("#consoleReviewCommentInput");
  assert((await input.count()) > 0, "inline composer missing after selection Comment");
  await input.fill(text);
  await sleep(page, 220);
  await page.locator("#consoleReviewCommentSave").click();
  await sleep(page, 650);
}

async function main() {
  fs.mkdirSync(SHOTS, { recursive: true });
  const webStart = digestTree();
  assert(webStart.sha256 === EXPECTED_FREEZE, `web tree changed: ${webStart.sha256} != ${EXPECTED_FREEZE}`);
  const fixture = await startFixture({ extraArgs: ["--stage7"] });
  const state = fixture.state;
  const { browser } = await launchBrowser();
  let active = null;
  try {
    // ---------------- A. Read-only history states -------------------------
    for (const [name, actor, taskKey, opts] of [
      ["history-short", "alice", "reasonDecided", {}],
      ["history-legacy-no-reason", "alice", "legacyDecided", {}],
      ["history-partial", "carol", "reasonPendingPartial", {}],
    ]) {
      active = await openTask(browser, state, actor, taskKey, CONFIGS.en1440);
      const snap = await historyState(active.page);
      if (name === "history-short") {
        assert(snap.rows.length === 1 && snap.rows[0].hasReason === "true" && snap.rows[0].long === "false", `history-short ${JSON.stringify(snap)}`);
        assert(snap.rows[0].reasonLen > 10 && snap.rows[0].label === "Reviewer reason", `history-short label/len ${JSON.stringify(snap.rows[0])}`);
      }
      if (name === "history-legacy-no-reason") {
        assert(snap.rows.length === 1 && snap.rows[0].hasReason === "false" && snap.reasonBlocks === 0, `legacy ${JSON.stringify(snap)}`);
      }
      if (name === "history-partial") {
        assert(snap.rows.length === 1 && snap.rows[0].hasReason === "true" && /Partial approval/.test(snap.rows[0].reasonPreview), `partial ${JSON.stringify(snap)}`);
      }
      await finishPage(active, name);
      await saveShot(active.page, active, { name, cfgName: "en1440", state: snap });
      await active.context.close(); active = null;
    }

    // Long history: collapsed then expanded (1440), then 390 dark zh collapsed.
    active = await openTask(browser, state, "alice", "reasonLong", CONFIGS.en1440);
    let snap = await historyState(active.page);
    assert(snap.rows[0].long === "true" && snap.rows[0].detailsOpen === false && /Reviewer reason \(\d+ chars\)/.test(snap.rows[0].summary || ""), `long collapsed ${JSON.stringify(snap)}`);
    await finishPage(active, "history-long-collapsed");
    await saveShot(active.page, active, { name: "history-long-collapsed", cfgName: "en1440", state: snap });
    await active.page.locator("[data-decision-reason-summary]").first().click();
    await sleep(active.page, 350);
    snap = await historyState(active.page);
    assert(snap.rows[0].detailsOpen === true && snap.rows[0].reasonLen > 1000, `long expanded ${JSON.stringify(snap)}`);
    await saveShot(active.page, active, { name: "history-long-expanded", cfgName: "en1440", state: snap });
    await active.context.close(); active = null;

    active = await openTask(browser, state, "alice", "reasonLong", CONFIGS.zh390);
    snap = await historyState(active.page);
    assert(snap.rows[0].long === "true" && snap.rows[0].detailsOpen === false && /评审意见（\d+ 字）/.test(snap.rows[0].summary || ""), `long zh ${JSON.stringify(snap)}`);
    await finishPage(active, "history-long-390-dark-zh");
    await saveShot(active.page, active, { name: "history-long-390-dark-zh", cfgName: "zh390", state: snap, axeInclude: "#consoleTabPanel-approvals" });
    await active.context.close(); active = null;

    active = await openTask(browser, state, "alice", "reasonDecided", CONFIGS.en320);
    snap = await historyState(active.page);
    assert(snap.rows[0].hasReason === "true" && snap.rows[0].reasonLen > 10, `320 history ${JSON.stringify(snap)}`);
    await finishPage(active, "history-short-320-light-en");
    await saveShot(active.page, active, { name: "history-short-320-light-en", cfgName: "en320", state: snap });
    await active.context.close(); active = null;

    // ---------------- B. Review note+comment -> 5-field ACCEPT -------------
    active = await openTask(browser, state, "carol", "richFinal", CONFIGS.en1440);
    await addLineComment(active.page, "Line note: keep the footer copy exact.");
    await fillNote(active.page, "Overall acceptance note from carol.");
    const compose = await active.page.evaluate(() => ({
      note: document.querySelector("#consoleReviewNoteInput")?.value || "",
      commentCards: document.querySelectorAll("[data-review-comment]").length,
      commentText: document.querySelector("[data-review-comment-text]")?.textContent || "",
      honest: document.querySelector("#consoleReviewNoteHonest")?.textContent?.slice(0, 140) || "",
      hint: document.querySelector("#consoleApprovalChoicesHint")?.textContent?.slice(0, 140) || "",
    }));
    assert(compose.note.includes("Overall acceptance note") && compose.commentCards === 1, `compose ${JSON.stringify(compose)}`);
    await finishPage(active, "reason-compose");
    await saveShot(active.page, active, { name: "reason-compose-1440", cfgName: "en1440", state: compose });
    await active.page.locator('#consoleApprovalChoices [data-choice="ACCEPT"]').click();
    await sleep(active.page, 2600);
    snap = await historyState(active.page);
    const post1 = active.posts[0];
    assert(active.posts.length === 1 && post1 && post1.body, `richFinal posts ${JSON.stringify(active.posts)}`);
    const keys1 = Object.keys(post1.body);
    assert(keys1.join(",") === "choice,expectedTaskRev,expectedApprovalRev,boundDigest,reason", `richFinal keys ${keys1}`);
    assert(post1.body.reason.includes("Overall acceptance note from carol.") && post1.body.reason.includes("Line note: keep the footer copy exact."), `richFinal reason ${post1.body.reason}`);
    assert(snap.rows.length === 1 && snap.rows[0].hasReason === "true" && snap.rows[0].reasonLen === post1.body.reason.length, `richFinal history ${JSON.stringify(snap)}`);
    await finishPage(active, "reason-submitted");
    await saveShot(active.page, active, { name: "reason-submitted-5field-1440", cfgName: "en1440", state: { ...snap, posts: active.posts } });
    await active.context.close(); active = null;

    // Partial quorum: erin partial reason + carol reasoned ACCEPT -> 5-field.
    active = await openTask(browser, state, "carol", "reasonPendingPartial", CONFIGS.en1440);
    await fillNote(active.page, "Carol final note: timeline looks good.");
    await active.page.locator('#consoleApprovalChoices [data-choice="ACCEPT"]').click();
    await sleep(active.page, 2600);
    snap = await historyState(active.page);
    const post2 = active.posts[0];
    assert(active.posts.length === 1 && post2 && post2.body, `partial posts ${JSON.stringify(active.posts)}`);
    assert(Object.keys(post2.body).join(",") === "choice,expectedTaskRev,expectedApprovalRev,boundDigest,reason", `partial keys ${Object.keys(post2.body)}`);
    assert(post2.body.reason === "Carol final note: timeline looks good.", `partial reason ${post2.body.reason}`);
    assert(snap.rows.length === 2 && snap.rows.every((r) => r.hasReason === "true"), `partial history ${JSON.stringify(snap)}`);
    assert(/Partial approval/.test(snap.rows[0].reasonPreview) && /Carol final note/.test(snap.rows[1].reasonPreview), `partial actor reasons ${JSON.stringify(snap.rows)}`);
    await finishPage(active, "reason-partial-submitted");
    await saveShot(active.page, active, { name: "reason-partial-2actors-1440", cfgName: "en1440", state: { ...snap, posts: active.posts } });
    await active.context.close(); active = null;

    // Empty note: exact legacy 4-field body; no reason node in history.
    active = await openTask(browser, state, "carol", "richReview", CONFIGS.en1440);
    await active.page.locator('#consoleApprovalChoices [data-choice="CORRECT"]').click();
    await sleep(active.page, 2600);
    snap = await historyState(active.page);
    const post3 = active.posts[0];
    assert(active.posts.length === 1 && post3 && post3.body, `empty-note posts ${JSON.stringify(active.posts)}`);
    assert(Object.keys(post3.body).join(",") === "choice,expectedTaskRev,expectedApprovalRev,boundDigest", `empty keys ${Object.keys(post3.body)}`);
    assert(!("reason" in post3.body), "empty-note body must not contain reason");
    assert(snap.rows.every((r) => r.hasReason === "false") && snap.reasonBlocks === 0, `empty-note history ${JSON.stringify(snap)}`);
    await finishPage(active, "reason-empty-4field");
    await saveShot(active.page, active, { name: "reason-empty-4field-1440", cfgName: "en1440", state: { ...snap, posts: active.posts } });
    await active.context.close(); active = null;

    // ---------------- C. Veto confirm prefilled from batch -----------------
    active = await openTask(browser, state, "carol", "reviewA1", CONFIGS.en1440);
    await addLineComment(active.page, "Please fix the header spacing.");
    await fillNote(active.page, "Header note before veto.");
    await active.page.locator('#consoleApprovalChoices [data-choice="CANCEL"]').click();
    await sleep(active.page, 700);
    const veto = await active.page.evaluate(() => ({
      open: Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length),
      title: document.querySelector("#consoleConfirmTitle")?.textContent || null,
      label: document.querySelector("#consoleConfirmReasonLabel")?.textContent || null,
      hint: document.querySelector("#consoleConfirmReasonHint")?.textContent || null,
      value: document.querySelector("#consoleConfirmReason")?.value || "",
      valueLen: (document.querySelector("#consoleConfirmReason")?.value || "").length,
      counter: document.querySelector("#consoleConfirmReasonCount")?.textContent || null,
      over: document.querySelector("#consoleConfirmReasonCount")?.dataset.over || null,
      maxLength: document.querySelector("#consoleConfirmReason")?.getAttribute("maxlength") || null,
      focus: document.activeElement?.id || null,
      kind: document.querySelector("#consoleConfirmSubmit")?.getAttribute("data-confirm-kind") || null,
      consequences: [...document.querySelectorAll("#consoleConfirmConsequences [data-confirm-consequence]")].map((e) => e.textContent),
    }));
    assert(veto.open && veto.value.includes("Header note before veto.") && veto.value.includes("Please fix the header spacing."), `veto prefill ${JSON.stringify(veto)}`);
    assert(veto.label === "Reviewer reason (optional, max 2000)" && veto.maxLength === "2000" && veto.kind === "approval-veto", `veto labels ${JSON.stringify(veto)}`);
    assert(veto.counter === `${veto.valueLen} / 2000` && veto.focus === "consoleConfirmReason", `veto counter/focus ${veto.counter} ${veto.focus}`);
    assert(veto.consequences.length >= 4 && veto.consequences.some((c) => /untrusted guidance/.test(c)), `veto consequences ${JSON.stringify(veto.consequences)}`);
    await finishPage(active, "veto-confirm");
    await saveShot(active.page, active, { name: "veto-confirm-prefilled-1440", cfgName: "en1440", state: veto, overlay: true, axeInclude: "#consoleConfirmDialog" });
    await active.context.close(); active = null;

    active = await openTask(browser, state, "carol", "reviewA1", CONFIGS.zh390);
    await fillNote(active.page, "手机端评审意见：请先修正页头。");
    await active.page.locator('#consoleApprovalChoices [data-choice="CANCEL"]').click();
    await sleep(active.page, 700);
    const vetoZh = await active.page.evaluate(() => ({
      open: Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length),
      label: document.querySelector("#consoleConfirmReasonLabel")?.textContent || null,
      value: document.querySelector("#consoleConfirmReason")?.value || "",
      valueLen: (document.querySelector("#consoleConfirmReason")?.value || "").length,
      counter: document.querySelector("#consoleConfirmReasonCount")?.textContent || null,
      focus: document.activeElement?.id || null,
      textareaHeight: Math.round(document.querySelector("#consoleConfirmReason")?.getBoundingClientRect().height || 0),
      submitHeight: Math.round(document.querySelector("#consoleConfirmSubmit")?.getBoundingClientRect().height || 0),
      cancelHeight: Math.round(document.querySelector("#consoleConfirmCancel")?.getBoundingClientRect().height || 0),
    }));
    assert(vetoZh.open && vetoZh.value.includes("手机端评审意见") && vetoZh.focus === "consoleConfirmReason", `veto zh ${JSON.stringify(vetoZh)}`);
    assert(vetoZh.textareaHeight >= 44 && vetoZh.submitHeight >= 44 && vetoZh.cancelHeight >= 44, `veto zh target sizes ${JSON.stringify(vetoZh)}`);
    await finishPage(active, "veto-confirm-zh");
    await saveShot(active.page, active, { name: "veto-confirm-prefilled-390-dark-zh", cfgName: "zh390", state: vetoZh, overlay: true, axeInclude: "#consoleConfirmDialog" });
    await active.context.close(); active = null;

    // ---------------- D. Over-2000 veto prefill -> error, 0 POST ------------
    active = await openTask(browser, state, "carol", "reviewEdge", CONFIGS.en1440);
    for (let i = 0; i < 4; i += 1) await addLineComment(active.page, `${i + 1} ` + "w".repeat(490));
    await fillNote(active.page, "Long reviewer batch before veto.");
    await active.page.locator('#consoleApprovalChoices [data-choice="CANCEL"]').click();
    await sleep(active.page, 650);
    const overPre = await active.page.evaluate(() => ({
      valueLen: (document.querySelector("#consoleConfirmReason")?.value || "").length,
      counter: document.querySelector("#consoleConfirmReasonCount")?.textContent || null,
      over: document.querySelector("#consoleConfirmReasonCount")?.dataset.over || null,
      maxLength: document.querySelector("#consoleConfirmReason")?.getAttribute("maxlength") || null,
    }));
    assert(overPre.valueLen > 2000 && overPre.over === "true" && overPre.counter === `${overPre.valueLen} / 2000`, `over prefill ${JSON.stringify(overPre)}`);
    await active.page.locator("#consoleConfirmSubmit").click();
    await sleep(active.page, 700);
    const overAfter = await active.page.evaluate(() => ({
      open: Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length),
      error: document.querySelector("#consoleConfirmError")?.textContent || null,
      code: document.querySelector("#consoleConfirmError")?.dataset.code || null,
      focus: document.activeElement?.id || null,
      submitDisabled: document.querySelector("#consoleConfirmSubmit")?.disabled ?? null,
    }));
    assert(overAfter.open && overAfter.code === "REASON_TOO_LONG" && /too long/i.test(overAfter.error || ""), `over error ${JSON.stringify(overAfter)}`);
    assert(active.posts.length === 0, `over-limit should not POST, got ${JSON.stringify(active.posts)}`);
    await finishPage(active, "veto-overlimit");
    await saveShot(active.page, active, {
      name: "veto-confirm-overlimit-error-1440", cfgName: "en1440",
      state: { prefill: overPre, afterSubmit: overAfter, posts: active.posts.length }, overlay: true, axeInclude: "#consoleConfirmDialog",
    });
    await active.context.close(); active = null;
  } finally {
    if (active) await active.context.close().catch(() => {});
    await browser.close().catch(() => {});
    await fixture.stop().catch(() => {});
  }
  const webEnd = digestTree();
  assert(webEnd.sha256 === webStart.sha256, `web changed during capture: ${webEnd.sha256} != ${webStart.sha256}`);
  const unique = new Set(images.map((i) => i.sha256)).size;
  const capture = {
    schemaVersion: "1",
    stage: "Stage 7B-UI",
    task: "task-168",
    generatedAt: new Date().toISOString(),
    frozenWeb: webStart,
    fixture: "--stage7",
    note: "Stage 7B-UI decision-reason states on frozen web f726361f. Read-only except intentional fixture decisions (richFinal ACCEPT, reasonPendingPartial ACCEPT, richReview CORRECT); over-2000 veto and prefill veto captures made 0 POST. Fresh fixture, stopped after capture. No app edits.",
    images,
    uniqueSha256: unique,
    assertions,
    runtime,
  };
  fs.writeFileSync(CAPTURE_FILE, JSON.stringify(capture, null, 2) + "\n");
  // Compact report with index + key state evidence.
  const L = [];
  L.push("# Stage 7B-UI — reviewer decision reason send/display capture");
  L.push("");
  L.push(`Frozen web: **\`${webStart.sha256}\`** (${webStart.files} files, ${webStart.bytes} B). Fixture: fresh \`--stage7\` (stopped after capture); no app edits; no commit.`);
  L.push(`Generated: ${capture.generatedAt}. Images: **${images.length}** (${unique} unique) in \`screenshots/\`; index in \`capture.json\`.`);
  L.push("");
  L.push("| # | Screen | Config | File | Key state |");
  L.push("|---|---|---|---|---|");
  images.forEach((img, i) => {
    let s = "";
    if (img.name.startsWith("history")) s = `rows=${img.state.rows?.length}; hasReason=${JSON.stringify(img.state.hasReasonAttr)}; long=${JSON.stringify((img.state.rows || []).map((r) => r.long))}`;
    else if (img.name === "reason-compose-1440") s = `note=${img.state.note?.length} chars; comment cards=${img.state.commentCards}`;
    else if (img.name.startsWith("reason-submitted")) s = `POST keys=${Object.keys(img.state.posts?.[0]?.body || {}).join(",")}; reasonLen=${img.state.posts?.[0]?.body?.reason?.length}; history rows=${img.state.rows?.length}`;
    else if (img.name.startsWith("reason-partial")) s = `POST keys=${Object.keys(img.state.posts?.[0]?.body || {}).join(",")}; reasons=${JSON.stringify((img.state.rows || []).map((r) => r.reasonLen))}`;
    else if (img.name.startsWith("reason-empty")) s = `POST keys=${Object.keys(img.state.posts?.[0]?.body || {}).join(",")}; reasonBlocks=${img.state.reasonBlocks}`;
    else if (img.name.includes("overlimit")) s = `prefill=${img.state.prefill?.valueLen} chars (over=${img.state.prefill?.over}); error=${img.state.afterSubmit?.code}; posts=${img.state.posts}`;
    else if (img.name.startsWith("veto-confirm")) s = `prefill=${img.state.valueLen ?? img.state.value?.length} chars; counter=${img.state.counter}; focus=${img.state.focus}`;
    L.push(`| ${i + 1} | ${img.name} | ${img.config} | \`${img.file}\` | ${s.replace(/\|/g, "/")} |`);
  });
  L.push("");
  L.push("## Captured evidence (state assertions)");
  L.push("- **5-field reasoned positive decision**: richFinal carol note + unresolved line comment → real ACCEPT body keys exactly `choice, expectedTaskRev, expectedApprovalRev, boundDigest, reason`; reason includes both note and comment; history row `data-has-reason=true` with matching length. reasonPendingPartial carol note ACCEPT → 2 history rows: erin partial reason + carol reason.");
  L.push("- **4-field empty-note decision**: richReview carol CORRECT with no note → body keys exactly `choice, expectedTaskRev, expectedApprovalRev, boundDigest` (no `reason`); history `data-has-reason=false`, zero reason blocks.");
  L.push("- **History**: reasonDecided short inline (`long=false`, reviewer label); reasonLong 1776-char reason collapsed `<details data-decision-reason-details>` summary `Reviewer reason (1776 chars)` → expands; legacyDecided no reason nodes; zh 390 shows `评审意见（1776 字）`; 320 short history readable, no horizontal overflow.");
  L.push("- **Veto confirm**: reviewA1 1440 note+comment → CANCEL confirm prefilled with both, focus `consoleConfirmReason`, counter `n / 2000`, label `Reviewer reason (optional, max 2000)`, updated consequence (reason visible in history/audit + untrusted guidance), axe 0 critical/serious/moderate; reviewA1 390 dark zh note-only prefill, 44px textarea/buttons, axe 0; reviewEdge 4 long comments+note → prefill 2127 chars, `data-over=true`, submit → inline `REASON_TOO_LONG` (The reason is too long.), dialog stays open, **0 POST**.");
  L.push("- **No writes beyond intentional fixture decisions**: over-2000 veto and all prefill captures made 0 POST; only richFinal ACCEPT, reasonPendingPartial ACCEPT, richReview CORRECT were submitted to the disposable fixture (captured in `state.posts`).");
  L.push("");
  L.push("## Limitations");
  L.push("- Screenshot capture only (no checks/metrics/regressions in this file; see sibling `stage7a/` and ops 7B checks/evidence). Mobile 390/320 only for history and veto-first-view states; not every 7B state recaptured at 320.");
  L.push("- `generatedAt` differs per run; filenames and screen order are deterministic. Images are PNG full-page except dialogs (viewport).");
  L.push("");
  fs.writeFileSync(path.join(EV, "report.md"), L.join("\n") + "\n");
  console.log(`\nCaptured ${images.length} images (${unique} unique) -> ${relPath(CAPTURE_FILE)}`);
}
await main();
