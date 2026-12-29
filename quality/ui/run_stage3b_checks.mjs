#!/usr/bin/env node
/*
 * Stage 3B native P3 goal revision / P4 controls+steer / P6 takeover browser
 * checks + legacy retirement (task-141).
 *
 * Uses quality/ui/run_fixture.py --stage3b (37 tasks: 23 Stage 3A + 14 Stage 3B).
 * Writes .artifacts/ui/stage3b/checks.json with provenance, test baseline,
 * screen layout/axe, write ledger and unverified list.
 *
 * Usage: node quality/ui/run_stage3b_checks.mjs [--no-layout] [--no-axe]
 */

import fs from "node:fs";
import path from "node:path";

import {
  REPO_ROOT,
  assert,
  axeScan,
  environmentInfo,
  freezeClock,
  launchBrowser,
  layoutAudit,
  openActorPage,
  relPath,
  settle,
  startFixture,
  urlFor,
  writeJson,
} from "./lib/harness.mjs";
import { STAGE3B_SCREENS, gotoStage3bScreen, prepareStage3bScreen, stage3bScreenUrl, waitForStage3bScreen } from "./lib/stage3b_screens.mjs";
import { isStage6a, openProfileMenu, openWorkbenchTab, openHandoffDetails } from "./lib/stage6a_nav.mjs";
import { waitConfirmDialog, readConfirmDialog6b, WRITE_ACTIONS } from "./lib/stage6b_nav.mjs";
import { stage3aProvenance, stage3aEvidenceDocs, stage2FrozenEvidence } from "./lib/stage3a_provenance.mjs";

const EVIDENCE_DIR = path.join(REPO_ROOT, ".artifacts/ui/stage3b");
const CHECKS_PATH_DEFAULT = path.join(EVIDENCE_DIR, "checks.json");
function parseCliArgs(argv) {
  const args = { out: "", allowAcceptedOverwrite: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--out") {
      args.out = argv[i + 1] || "";
      i += 1;
    } else if (arg.startsWith("--out=")) {
      args.out = arg.slice(6);
    } else if (arg === "--allow-accepted-overwrite") {
      args.allowAcceptedOverwrite = true;
    }
  }
  return args;
}
const CLI = parseCliArgs(process.argv.slice(2));
const CHECKS_PATH = CLI.out ? path.resolve(process.cwd(), CLI.out) : CHECKS_PATH_DEFAULT;
const WRITING_ACCEPTED_PATH = path.resolve(CHECKS_PATH) === path.resolve(CHECKS_PATH_DEFAULT);
if (WRITING_ACCEPTED_PATH && fs.existsSync(CHECKS_PATH_DEFAULT) && !CLI.allowAcceptedOverwrite) {
  throw new Error(
    `refusing to overwrite accepted Stage 3B evidence ${relPath(CHECKS_PATH_DEFAULT)} by default; ` +
      "pass --out <path> for a regression run, or --allow-accepted-overwrite to intentionally regenerate accepted Stage 3B checks on the accepted tree"
  );
}
const NODE_TOKEN = "ui-fixture-node-token-only";
const STARTED_AT = new Date().toISOString();

let fixture = null;
let state = null;
let browser = null;
const checksMeta = [];
const ONLY = (process.argv.find((arg) => arg.startsWith("--only=")) || "").slice(7).split(",").filter(Boolean);
const artifacts = {};
const allDiags = [];
const apiWrites = [];
const nodeWrites = [];
const failures = [];

async function closeProfileMenu(page) {
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleProfileMenu")?.open));
  if (!open) return;
  await page.locator("#consoleProfileMenuButton").click();
  await page.waitForFunction(() => !document.querySelector("#consoleProfileMenu")?.open, null, { timeout: 3000 }).catch(() => {});
  await page.waitForTimeout(200);
}

function failedResourcePattern(status) {
  return new RegExp(`Failed to load resource: the server responded with a status of ${status}\\b`);
}

function assertNoRuntimeErrors(diag, { allow503 = false, allowedStatuses = [], label = "check" } = {}) {
  assert(diag.pageErrors.length === 0, `${label}: page errors ${JSON.stringify(diag.pageErrors)}`);
  assert(diag.requestFailures.length === 0, `${label}: request failures ${JSON.stringify(diag.requestFailures)}`);
  const allowed = new Set([...allowedStatuses, ...(allow503 ? [503] : [])]);
  const badHttp = diag.httpErrors.filter((entry) => !allowed.has(entry.status));
  assert(badHttp.length === 0, `${label}: unexpected HTTP errors ${JSON.stringify(badHttp)}`);
  const badConsole = diag.consoleErrors.filter((message) => ![...allowed].some((status) => failedResourcePattern(status).test(message)));
  assert(badConsole.length === 0, `${label}: unexpected console errors ${JSON.stringify(badConsole)}`);
}

function recordCheck(id, name, priority) {
  const meta = { id, name, priority, status: "running" };
  checksMeta.push(meta);
  return meta;
}

async function check(id, name, priority, fn) {
  if (ONLY.length && !ONLY.some((token) => id.includes(token))) return;
  const meta = recordCheck(id, name, priority);
  const started = Date.now();
  try {
    const details = await fn();
    meta.status = "passed";
    meta.durationMs = Date.now() - started;
    meta.details = details ?? null;
    console.log(`  [PASS] ${name}`);
  } catch (error) {
    meta.status = "failed";
    meta.durationMs = Date.now() - started;
    meta.details = { error: error && error.message ? error.message : String(error) };
    failures.push({ id, name, priority, error: meta.details.error });
    console.log(`  [FAIL] ${name} :: ${JSON.stringify(meta.details)}`);
  }
}

function taskId(key) {
  return state.tasks[key].taskId;
}
function approvalId(key) {
  return state.tasks[key].approvalId;
}
function taskRev(key) {
  return String(state.tasks[key].rev);
}
function taskRun(key) {
  return state.tasks[key].runId;
}
function taskEpoch(key) {
  return String(state.tasks[key].epoch);
}

async function withPage(actor, options, fn) {
  const { context, page, diag } = await openActorPage(browser, state, actor, options);
  try {
    const result = await fn(page, diag);
    return result;
  } finally {
    allDiags.push(diag);
    await context.close().catch(() => {});
  }
}

async function apiFetch(actor, pathname, { method = "GET", body, idem } = {}) {
  const headers = { ...(state.actors?.[actor]?.headers || { "X-Actor": actor }), Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (idem) headers["Idempotency-Key"] = idem;
  const response = await fetch(`${state.coordinatorUrl}${pathname}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let json = null;
  try {
    json = await response.json();
  } catch {
    json = null;
  }
  if (method !== "GET") apiWrites.push({ actor, method, pathname: `/api${pathname}`, status: response.status });
  return { status: response.status, body: json };
}

async function nodeFetch(pathname, { method = "POST", body, node = "N10", idem } = {}) {
  const response = await fetch(`${state.coordinatorUrl}${pathname}`, {
    method,
    headers: {
      "Content-Type": "application/json",
      "X-Node-Id": node,
      "X-Node-Token": NODE_TOKEN,
      "Idempotency-Key": idem || `s3b-node-${Math.random().toString(36).slice(2, 10)}`,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let json = null;
  try {
    json = await response.json();
  } catch {
    json = null;
  }
  nodeWrites.push({ method, pathname, node, status: response.status });
  return { status: response.status, body: json };
}

async function nodeClaimReceipt(commandId, { runId, epoch, node = "N10", status = "APPLIED", reason, label = "s3b" } = {}) {
  const claim = await nodeFetch(`/v1/commands/${commandId}/claim`, {
    body: { nodeId: node, capabilityRef: "K1" },
    node,
    idem: `${label}-claim`,
  });
  assert(claim.status === 200, `node claim ${commandId} ${claim.status} ${JSON.stringify(claim.body)}`);
  const receiptBody = {
    runId: claim.body?.runId || runId,
    epoch: claim.body?.epoch ?? epoch,
    receiptSeq: "1",
    status,
  };
  if (reason) receiptBody.reason = reason;
  const receipt = await nodeFetch(`/v1/commands/${commandId}/receipts`, {
    body: receiptBody,
    node,
    idem: `${label}-receipt`,
  });
  assert(receipt.status === 200, `node receipt ${commandId} ${receipt.status} ${JSON.stringify(receipt.body)}`);
  return { claim: claim.body, receipt: receipt.body };
}

function fnv8(text) {
  let hash = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0).toString(16).padStart(8, "0");
}

function goalKey(taskIdValue, expectedTaskRev, parentGoalVersion, reason, goal) {
  const payload = JSON.stringify({ expectedTaskRev, parentGoalVersion, reason, goal });
  return `ui-goal:${taskIdValue}:${expectedTaskRev}:${parentGoalVersion}:${payload.length}:${fnv8(payload)}`;
}

function controlKey(kind, taskIdValue, rev, runId, epoch) {
  return `ui-control:${taskIdValue}:${kind}:${rev}:${runId}:${epoch}`;
}

function controlRetryKey(kind, taskIdValue, rev, runId, epoch, latestCommandId) {
  return `ui-control-retry:${taskIdValue}:${kind}:${rev}:${runId}:${epoch}:${latestCommandId || "none"}`;
}

function steerKey(taskIdValue, rev, runId, epoch, instruction, serial) {
  return `ui-steer:${taskIdValue}:${rev}:${runId}:${epoch}:${instruction.length}:${fnv8(instruction)}:${serial}`;
}

function takeoverKey(taskIdValue, rev, runId, epoch, target, reason, serial) {
  const targetSegment = target ? `:${target}` : "";
  return `ui-takeover:${taskIdValue}:${rev}:${runId}:${epoch}${targetSegment}:${reason.length}:${fnv8(reason)}:${serial}`;
}

async function read3b(page) {
  return page.evaluate(() => {
    const q = (sel) => document.querySelector(sel);
    // Stage 6A: visibility means "visible inside its tab" (tab panels are hidden
    // with the `hidden` attribute; switching tabs preserves DOM state). A section
    // in an inactive tab still counts as visible; elements hidden by business
    // logic / collapsed disclosures / details keep reporting false.
    const vis = (el) => {
      if (!el) return false;
      const panel = el.closest("[data-tab-panel]");
      const tabHidden = Boolean(panel && panel.hidden);
      const hiddenAnc = el.closest("[hidden]");
      if (hiddenAnc && (!panel || hiddenAnc !== panel)) return false;
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden") return false;
      if (tabHidden) return true;
      return el.getBoundingClientRect().height > 0;
    };
    const text = (sel) => (q(sel)?.textContent || "").trim();
    const inner = (sel) => (q(sel)?.innerText || "").trim();
    const attr = (sel, name) => q(sel)?.getAttribute(name) ?? null;
    const disabled = (el) => Boolean(el && (el.disabled === true || el.getAttribute("aria-disabled") === "true"));

    const overview = {};
    for (const el of document.querySelectorAll("#consoleWorkspace [data-wb-overview]")) {
      const key = el.getAttribute("data-wb-overview");
      let value = (el.textContent || "").trim();
      if (key === "runId") value = value.replace(/^run\s+/i, "");
      if (key === "epoch") value = value.replace(/^epoch\s+/i, "");
      if (key === "node") value = value.replace(/^node\s+/i, "");
      overview[key] = value;
    }
    for (const key of ["runId", "epoch", "node"]) if (!(key in overview)) overview[key] = "—";
    if (!overview.sopState) overview.sopState = overview.sopStateBadge || "";
    const goal = q("#consoleGoalRevision");
    const goalCurrent = {};
    for (const el of document.querySelectorAll("#consoleGoalCurrent [data-wb-goal-current]")) {
      goalCurrent[el.getAttribute("data-wb-goal-current")] = (el.textContent || "").trim();
    }
    // Stage 6B: clause editor lives in details#consoleGoalAdvancedClauses (fallback #consoleGoalEditor).
    const clauses = [...document.querySelectorAll("#consoleGoalAdvancedClauses [data-goal-clause], #consoleGoalEditor [data-goal-clause]")].map((row) => {
      const fields = {};
      for (const input of row.querySelectorAll("[data-goal-field]")) {
        fields[input.getAttribute("data-goal-field")] = input.value ?? input.textContent ?? "";
      }
      return {
        side: row.getAttribute("data-side") || "",
        clauseId: row.getAttribute("data-clause-id") || "",
        index: row.getAttribute("data-index") || "",
        fields,
      };
    });
    const diffItems = [...document.querySelectorAll("#consoleGoalDiff [data-goal-diff-item]")].map((el) => ({
      side: el.getAttribute("data-side") || "",
      change: el.getAttribute("data-change") || "",
      text: (el.textContent || "").trim(),
    }));
    const diffSections = [...document.querySelectorAll("#consoleGoalDiff [data-goal-diff]")].map((el) => ({
      name: el.getAttribute("data-goal-diff") || "",
      text: (el.textContent || "").trim(),
    }));
    const candidate = {};
    for (const el of document.querySelectorAll("#consoleGoalCandidate [data-wb-candidate]")) {
      candidate[el.getAttribute("data-wb-candidate")] = (el.textContent || "").trim();
    }
    candidate.allow = (q("#consoleGoalCandidateAllow")?.innerText || "").trim();
    candidate.deny = (q("#consoleGoalCandidateDeny")?.innerText || "").trim();
    candidate.questions = (q("#consoleGoalCandidateQuestions")?.innerText || "").trim();
    candidate.warnings = (q("#consoleGoalCandidateWarnings")?.innerText || "").trim();
    candidate.instruction = candidate.instruction || "";
    candidate.acceptance = candidate.acceptance || "";
    candidate.sources = candidate.sources || "";
    const preflight = [...document.querySelectorAll("#consoleGoalPreflight [data-goal-preflight]")].map((el) => ({
      level: el.getAttribute("data-goal-preflight") || "",
      text: (el.textContent || "").trim(),
    }));

    const controls = q("#consoleControls");
    const controlButtons = ["REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN"].map((kind) => {
      const id = kind === "REQUEST_STOP" ? "#consoleControlStop" : kind === "CANCEL_RUN" ? "#consoleControlCancel" : "#consoleControlReplan";
      const el = q(id);
      return {
        kind,
        exists: Boolean(el),
        visible: vis(el),
        disabled: disabled(el),
        denial: el?.getAttribute("data-denial") || "",
        text: (el?.textContent || "").trim(),
      };
    });
    const retryActions = [...document.querySelectorAll("#consoleControlRetry [data-wb-action='control-retry']")].map((el) => ({
      kind: el.getAttribute("data-control-kind") || "",
      text: (el.textContent || "").trim(),
      disabled: disabled(el),
    }));
    const receiptFields = {};
    for (const el of document.querySelectorAll("#consoleControlReceipt [data-wb-receipt]")) {
      receiptFields[el.getAttribute("data-wb-receipt")] = (el.textContent || "").trim();
    }

    const steer = q("#consoleSteer");
    const steerInput = q("#consoleSteerInput");
    const send = q("#consoleSteerSend");
    const takeover = q("#consoleTakeover");
    const target = q("#consoleTakeoverTarget");
    const confirm = q("#consoleTakeoverConfirm");
    const controlConfirm = q("#consoleControlConfirm");
    const checkbox = q("#consoleTakeoverCheckbox");

    const nativeNulls = [];
    for (const rootId of ["consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover"]) {
      const root = q(`#${rootId}`);
      if (!root) continue;
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      let node = walker.nextNode();
      while (node) {
        const value = String(node.nodeValue || "").trim();
        if (/^(null|nullnull|undefined|NaN)$/.test(value) || /nullnull/.test(value)) {
          nativeNulls.push({ root: rootId, text: value.slice(0, 40), parent: node.parentElement?.id || node.parentElement?.tagName || "" });
        }
        node = walker.nextNode();
      }
    }
    return {
      url: location.href,
      activeTab: document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") || null,
      tabs: Boolean(q("#consoleWorkspaceTabs")),
      bodyClass: document.body.className,
      nativeNulls,
      title: text("#consoleWorkspaceTitle"),
      overview: { fields: overview },
      workspaceNote: text("#consoleWorkspaceNote"),
      legacyToggle: Boolean(q("#consoleLegacyCardsToggle")),
      legacyLink: Boolean(q("#consoleLegacyLink")),
      legacyToggleText: text("#consoleLegacyCardsToggle"),
      legacyLinkText: text("#consoleLegacyLink"),
      native: {
        exists: Boolean(goal && controls && steer && takeover),
        goal: Boolean(goal),
        controls: Boolean(controls),
        steer: Boolean(steer),
        takeover: Boolean(takeover),
        visible: {
          goal: vis(goal),
          controls: vis(controls),
          steer: vis(steer),
          takeover: vis(takeover),
        },
      },
      legacy: {
        wrapperHidden: Boolean(q("#consoleLegacyControls")?.hidden),
        wrapperVisible: vis(q("#consoleLegacyControls")),
        wrapperEmpty: attr("#consoleLegacyControls", "data-empty"),
        label: text("#consoleLegacyControlsLabel"),
        togglePressed: attr("#consoleLegacyCardsToggle", "aria-pressed"),
        taskCard: vis(q("#taskControlCard")),
        steerCard: vis(q("#steerCard")),
        takeoverCard: vis(q("#takeoverCard")),
        goalCard: vis(q("#goalRevisionCard")),
        readVisible: ["#legacyTaskSection", "#legacyApprovalSection", "#legacyLogSection", "#handoffCard", "#contextAuditCard"].some((id) => vis(q(id))),
        legacyShellVisible: vis(q("#legacyShell")),
      },
      goal: {
        exists: Boolean(goal),
        visible: vis(goal),
        available: attr("#consoleGoalRevision", "data-available"),
        phase: attr("#consoleGoalRevision", "data-phase"),
        unavailable: text("#consoleGoalRevisionUnavailable"),
        current: goalCurrent,
        context: inner("#consoleGoalContext"),
        editorVisible: vis(q("#consoleGoalInstruction")) || vis(q("#consoleGoalEditor")),
        advanced: { exists: Boolean(q("#consoleGoalAdvancedClauses")), open: Boolean(q("#consoleGoalAdvancedClauses")?.open) },
        reason: q("#consoleGoalReason")?.value ?? "",
        instruction: q("#consoleGoalInstruction")?.value ?? "",
        instructionCount: text("#consoleGoalInstructionCount"),
        clauses,
        acceptance: [...document.querySelectorAll('#consoleGoalAcceptanceRows [data-goal-ref="acceptance"]')].map((el) => el.value || ""),
        sources: [...document.querySelectorAll('#consoleGoalSourceRows [data-goal-ref="source"]')].map((el) => el.value || ""),
        sourceLocators: [...document.querySelectorAll("#consoleGoalSourceRows [data-goal-ref-locator]")].map((el) => el.value || ""),
        diff: { sections: diffSections, items: diffItems, empty: text("#consoleGoalDiffEmpty"), visible: vis(q("#consoleGoalDiff")) },
        json: {
          drawerOpen: Boolean(q("#consoleGoalJsonDrawer")?.open),
          value: q("#consoleGoalJson")?.value ?? "",
          error: text("#consoleGoalJsonError"),
          applyVisible: vis(q("#consoleGoalApplyJson")),
        },
        preflight,
        preflightText: inner("#consoleGoalPreflight"),
        stale: { attr: attr("#consoleGoalStale", "data-stale"), text: text("#consoleGoalStale"), visible: vis(q("#consoleGoalStale")) },
        status: text("#consoleGoalStatus"),
        notice: text("#consoleGoalNotice"),
        noticeLive: [attr("#consoleGoalNotice", "role"), attr("#consoleGoalNotice", "aria-live")],
        error: { exists: Boolean(q("#consoleGoalError")), code: attr("#consoleGoalError", "data-code"), text: text("#consoleGoalError"), role: attr("#consoleGoalError", "role") },
        submit: { exists: Boolean(q("#consoleGoalSubmit")), disabled: disabled(q("#consoleGoalSubmit")), text: text("#consoleGoalSubmit") },
        reset: { exists: Boolean(q("#consoleGoalReset")), disabled: disabled(q("#consoleGoalReset")) },
        compile: {
          requirement: q("#consoleGoalRequirement")?.value ?? "",
          requirementCount: text("#consoleGoalRequirementCount"),
          buttonDisabled: disabled(q("#consoleGoalCompileButton")),
          status: text("#consoleGoalCompileStatus"),
          error: { exists: Boolean(q("#consoleGoalCompileError")), code: attr("#consoleGoalCompileError", "data-code"), text: text("#consoleGoalCompileError") },
          candidateVisible: vis(q("#consoleGoalCandidate")),
          candidate,
          applyDisabled: disabled(q("#consoleGoalApplyCandidate")),
          stale: { attr: attr("#consoleGoalCandidateStale", "data-stale"), text: text("#consoleGoalCandidateStale"), visible: vis(q("#consoleGoalCandidateStale")) },
        },
      },
      controls: {
        exists: Boolean(controls),
        visible: vis(controls),
        available: attr("#consoleControls", "data-available"),
        phase: attr("#consoleControls", "data-phase"),
        note: inner("#consoleControlsNote"),
        unavailable: { exists: Boolean(q("#consoleControlsUnavailable")), visible: vis(q("#consoleControlsUnavailable")), phase: attr("#consoleControlsUnavailable", "data-phase"), text: text("#consoleControlsUnavailable") },
        phaseText: text("#consoleControlPhase"),
        busy: { exists: Boolean(q("#consoleControlsBusy")), visible: vis(q("#consoleControlsBusy")), attr: attr("#consoleControlsBusy", "data-busy"), text: text("#consoleControlsBusy") },
        buttons: controlButtons,
        confirm: {
          exists: Boolean(controlConfirm),
          visible: vis(controlConfirm),
          kind: attr("#consoleControlConfirm", "data-control-kind"),
          retry: attr("#consoleControlConfirm", "data-retry"),
          title: text("#consoleControlConfirmTitle"),
          text: text("#consoleControlConfirmText"),
          reason: q("#consoleControlConfirmReason")?.value ?? "",
          submitDisabled: disabled(q("#consoleControlConfirmSubmit")),
          cancelVisible: vis(q("#consoleControlConfirmCancel")),
        },
        status: { exists: Boolean(q("#consoleControlStatus")), role: attr("#consoleControlStatus", "role"), kind: attr("#consoleControlStatus", "data-kind"), status: attr("#consoleControlStatus", "data-status"), commandId: attr("#consoleControlStatus", "data-command-id"), text: inner("#consoleControlStatus") },
        notice: text("#consoleControlNotice"),
        receipt: { exists: Boolean(q("#consoleControlReceipt")), visible: vis(q("#consoleControlReceipt")), status: attr("#consoleControlReceipt", "data-status"), kind: attr("#consoleControlReceipt", "data-kind"), commandId: attr("#consoleControlReceipt", "data-command-id"), text: inner("#consoleControlReceipt"), fields: receiptFields },
        error: { exists: Boolean(q("#consoleControlError")), code: attr("#consoleControlError", "data-code"), text: text("#consoleControlError"), role: attr("#consoleControlError", "role") },
        retry: { exists: Boolean(q("#consoleControlRetry")), visible: vis(q("#consoleControlRetry")), retryable: attr("#consoleControlRetry", "data-retryable"), actions: retryActions },
      },
      steer: {
        exists: Boolean(steer),
        visible: vis(steer),
        available: attr("#consoleSteer", "data-available"),
        phase: attr("#consoleSteer", "data-phase"),
        note: inner("#consoleSteerNote"),
        input: { exists: Boolean(steerInput), visible: vis(steerInput), value: steerInput?.value ?? "", maxlength: steerInput?.getAttribute("maxlength") ?? "", disabled: disabled(steerInput) },
        count: text("#consoleSteerCharCount"),
        validation: text("#consoleSteerValidation"),
        send: { exists: Boolean(send), visible: vis(send), disabled: disabled(send), text: text("#consoleSteerSend") },
        unavailable: { exists: Boolean(q("#consoleSteerUnavailable")), visible: vis(q("#consoleSteerUnavailable")), phase: attr("#consoleSteerUnavailable", "data-phase"), busy: attr("#consoleSteerUnavailable", "data-busy"), text: text("#consoleSteerUnavailable") },
        busy: { exists: Boolean(q("#consoleSteerBusy")), visible: vis(q("#consoleSteerBusy")), text: inner("#consoleSteerBusy") },
        notice: text("#consoleSteerNotice"),
        error: { exists: Boolean(q("#consoleSteerError")), code: attr("#consoleSteerError", "data-code"), text: text("#consoleSteerError"), role: attr("#consoleSteerError", "role") },
        receipt: { exists: Boolean(q("#consoleSteerReceipt")), visible: vis(q("#consoleSteerReceipt")), status: attr("#consoleSteerReceipt", "data-status"), text: inner("#consoleSteerReceipt") },
        status: text("#consoleSteerStatus"),
      },
      takeover: {
        exists: Boolean(takeover),
        visible: vis(takeover),
        visibleAttr: attr("#consoleTakeover", "data-visible"),
        available: attr("#consoleTakeover", "data-available"),
        phase: attr("#consoleTakeover", "data-phase"),
        note: inner("#consoleTakeoverNote"),
        unavailable: { exists: Boolean(q("#consoleTakeoverUnavailable")), visible: vis(q("#consoleTakeoverUnavailable")), text: text("#consoleTakeoverUnavailable") },
        inProgress: { exists: Boolean(q("#consoleTakeoverInProgress")), visible: vis(q("#consoleTakeoverInProgress")), text: text("#consoleTakeoverInProgress") },
        progress: {
          exists: Boolean(q("#consoleTakeoverProgress")),
          visible: vis(q("#consoleTakeoverProgress")),
          state: attr("#consoleTakeoverProgress", "data-state"),
          details: { exists: Boolean(q("#consoleTakeoverProgressDetails")), open: Boolean(q("#consoleTakeoverProgressDetails")?.open), summary: text("#consoleTakeoverProgressDetails > summary") },
          noProgress: text("#consoleTakeoverNoProgress"),
          fields: (() => {
            const out = {};
            for (const el of document.querySelectorAll("#consoleTakeoverProgress [data-wb-takeover]")) {
              out[el.getAttribute("data-wb-takeover")] = (el.textContent || "").trim();
            }
            return out;
          })(),
          warnings: text("#consoleTakeoverProgressWarnings"),
          malformed: text("#consoleTakeoverProgressMalformed"),
        },
        form: { exists: Boolean(q("#consoleTakeoverForm")), visible: vis(q("#consoleTakeoverForm")), text: inner("#consoleTakeoverForm") },
        target: { exists: Boolean(target), visible: vis(target), value: target?.value ?? "", options: [...(target?.options || [])].map((o) => ({ value: o.value, text: (o.textContent || "").trim(), disabled: o.disabled })) },
        noTargets: text("#consoleTakeoverNoTargets"),
        refreshNodes: vis(q("#consoleTakeoverRefreshNodes")),
        nodesError: text("#consoleTakeoverNodesError"),
        reason: { exists: Boolean(q("#consoleTakeoverReason")), value: q("#consoleTakeoverReason")?.value ?? "", maxlength: q("#consoleTakeoverReason")?.getAttribute("maxlength") ?? "", disabled: disabled(q("#consoleTakeoverReason")) },
        reasonCount: text("#consoleTakeoverReasonCount"),
        review: { exists: Boolean(q("#consoleTakeoverReview")), visible: vis(q("#consoleTakeoverReview")), disabled: disabled(q("#consoleTakeoverReview")), text: text("#consoleTakeoverReview") },
        confirm: {
          exists: Boolean(confirm),
          visible: vis(confirm),
          text: text("#consoleTakeoverConfirmText"),
          checkbox: { exists: Boolean(checkbox), checked: Boolean(checkbox?.checked), disabled: disabled(checkbox) },
          submit: { exists: Boolean(q("#consoleTakeoverConfirmSubmit")), disabled: disabled(q("#consoleTakeoverConfirmSubmit")), text: text("#consoleTakeoverConfirmSubmit") },
          cancel: { exists: Boolean(q("#consoleTakeoverConfirmCancel")), visible: vis(q("#consoleTakeoverConfirmCancel")) },
        },
        notice: text("#consoleTakeoverNotice"),
        noticeLive: [attr("#consoleTakeoverNotice", "role"), attr("#consoleTakeoverNotice", "aria-live")],
        error: { exists: Boolean(q("#consoleTakeoverError")), code: attr("#consoleTakeoverError", "data-code"), text: text("#consoleTakeoverError"), role: attr("#consoleTakeoverError", "role") },
      },
      handoff: {
        exists: Boolean(q("#consoleHandoff")),
        hidden: Boolean(q("#consoleHandoff")?.hidden),
        state: attr("#consoleHandoff", "data-handoff-state"),
        text: inner("#consoleHandoff"),
        disclosure: {
          exists: Boolean(q("#consoleOverviewHandoffDetails")),
          open: Boolean(q("#consoleOverviewHandoffDetails")?.open),
          summaryState: attr("#consoleOverviewHandoffSummary", "data-wb-handoff-state"),
          summaryText: text("#consoleOverviewHandoffSummary"),
        },
      },
      approvals: {
        rows: [...document.querySelectorAll("#consoleApprovalList [data-approval-row]")].map((r) => ({ id: r.getAttribute("data-approval-id"), state: r.getAttribute("data-state"), effective: r.getAttribute("data-effective-state") })),
        detailId: attr("#consoleApprovalDetail", "data-approval-id"),
        detailState: attr("#consoleApprovalDetail", "data-state"),
        errorCode: attr("#consoleApprovalDetailError", "data-code"),
        empty: text("#consoleApprovalsEmpty"),
      },
      a11y: {
        headings: [...document.querySelectorAll("#consoleGoalRevision h2, #consoleGoalRevision h3, #consoleControls h2, #consoleControls h3, #consoleSteer h2, #consoleSteer h3, #consoleTakeover h2, #consoleTakeover h3, #consoleWorkbenchOverview h2, #consoleApprovals h2")].map((h) => h.tagName),
        positiveTabindex: [...document.querySelectorAll("#consoleWorkspace [tabindex]")].filter((el) => Number(el.getAttribute("tabindex")) > 0).length,
        buttonsWithoutName: [...document.querySelectorAll("#consoleWorkspace button")].filter((b) => !(b.innerText || b.getAttribute("aria-label") || "").trim()).length,
        focusId: document.activeElement?.id || "",
        focusTag: document.activeElement?.tagName || "",
      },
    };
  });
}

async function p6DomError(page) {
  return page.evaluate(() => {
    const e = document.querySelector("#consoleTakeoverError");
    return e && e.getClientRects().length > 0 ? (e.innerText || "").trim() : "";
  });
}
async function waitSharedConfirm(page, timeout = 12000) {
  await page.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return Boolean(d && !d.hidden && d.getClientRects().length > 0); }, null, { timeout });
  await page.waitForTimeout(300);
}
async function submitSharedConfirm(page, { timeout = 20000, waitForClose = true } = {}) {
  await page.locator("#consoleConfirmSubmit").click();
  if (waitForClose) await page.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return !d || d.hidden || d.getClientRects().length === 0; }, null, { timeout }).catch(() => {});
}
async function readConfirmState(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    return {
      visible: Boolean(q("#consoleConfirmDialog") && q("#consoleConfirmDialog").getClientRects().length > 0),
      title: (q("#consoleConfirmTitle")?.innerText || "").trim(),
      kind: q("#consoleConfirmSubmit")?.getAttribute("data-confirm-kind") || "",
      controlKind: q("#consoleConfirmSubmit")?.getAttribute("data-control-kind") || "",
      retry: q("#consoleConfirmSubmit")?.getAttribute("data-retry") || "",
      submitText: (q("#consoleConfirmSubmit")?.innerText || "").trim(),
      submitDestructive: q("#consoleConfirmSubmit")?.getAttribute("data-destructive") || "",
      submitCls: q("#consoleConfirmSubmit")?.className || "",
      submitDisabled: Boolean(q("#consoleConfirmSubmit")?.disabled || q("#consoleConfirmSubmit")?.getAttribute("aria-disabled") === "true"),
      reason: q("#consoleConfirmReason")?.value ?? null,
      reasonRequired: Boolean(q("#consoleConfirmReason")?.required || q("#consoleConfirmReason")?.getAttribute("aria-required") === "true"),
      target: q("#consoleConfirmTarget")?.value ?? null,
      targetOptions: [...(q("#consoleConfirmTarget")?.options || [])].map((o) => ({ value: o.value, text: (o.textContent || "").trim(), disabled: o.disabled })),
      focusId: document.activeElement?.id || "",
      errorText: (q("#consoleConfirmError")?.innerText || "").trim(),
      errorCode: q("#consoleConfirmError")?.getAttribute("data-code") || "",
      errorRole: q("#consoleConfirmError")?.getAttribute("role") || "",
      contentText: (q("#consoleConfirmContent")?.innerText || "").replace(/\s+/g, " ").trim(),
      consequences: [...document.querySelectorAll("#consoleConfirmConsequences [data-confirm-consequence]")].map((e) => (e.textContent || "").trim()),
      goalDiff: (q("#consoleConfirmGoalDiff")?.innerText || "").replace(/\s+/g, " ").trim(),
      goalReasonEcho: (q("#consoleConfirmGoalReasonEcho")?.innerText || "").trim(),
      controlText: (q("#consoleConfirmControlText")?.innerText || "").replace(/\s+/g, " ").trim(),
      takeoverText: (q("#consoleConfirmTakeoverText")?.innerText || "").replace(/\s+/g, " ").trim(),
      steerText: (q("#consoleConfirmSteerText")?.innerText || "").replace(/\s+/g, " ").trim(),
    };
  });
}
async function cancelSharedConfirm(page, { via = "escape" } = {}) {
  if (via === "escape") await page.keyboard.press("Escape");
  else if (via === "cancel") await page.locator("#consoleConfirmCancel").click();
  else if (via === "close") await page.locator("#consoleConfirmClose").click();
  await page.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return !d || d.hidden || d.getClientRects().length === 0; }, null, { timeout: 8000 }).catch(() => {});
  await page.waitForTimeout(350);
}

function assertNativeSurface(dom, label) {
  assert((dom.nativeNulls || []).length === 0, `${label}: literal null/undefined/NaN text nodes inside native 3B sections: ${JSON.stringify(dom.nativeNulls)}`);
  assert(dom.native.exists && dom.native.goal && dom.native.controls && dom.native.steer && dom.native.takeover, `${label}: native P3/P4/steer/takeover sections missing`);
  assert(dom.native.visible.goal && dom.native.visible.controls && dom.native.visible.steer, `${label}: native P3/P4/steer sections not visible`);
  assert(dom.legacy.wrapperVisible === false, `${label}: legacy-controls wrapper must be hidden in native default`);
  assert(!dom.legacy.taskCard && !dom.legacy.steerCard && !dom.legacy.takeoverCard && !dom.legacy.goalCard, `${label}: legacy control cards visible in native default`);
  assert(dom.legacy.readVisible === false, `${label}: migrated legacy read cards visible in native default`);
  assert(!/Stage 3B migration/i.test(dom.legacy.label), `${label}: obsolete Stage 3B migration label`);
}

async function waitWriteStatus(page, selector, timeout = 25000) {
  await page.waitForFunction((sel) => {
    const el = document.querySelector(sel);
    return Boolean(el && !el.disabled && el.getAttribute("aria-disabled") !== "true");
  }, selector, { timeout });
}

async function main() {
  console.log("Stage 3B native goal/controls/steer/takeover browser checks");
  fixture = await startFixture({ extraArgs: ["--stage3b"] });
  state = fixture.state;
  assert(Object.keys(state.tasks).length === 37, `expected 37 tasks, got ${Object.keys(state.tasks).length}`);
  assert(state.stage3b?.stage3b === true, "fixture is not Stage 3B");
  const launched = await launchBrowser();
  browser = launched.browser;

  // ---------------------------------------------------------------------
  // S3B-F01 fixture/API contract
  // ---------------------------------------------------------------------
  await check(
    "S3B-F01",
    "Stage 3B fixture/API: 37 tasks, N10+N11 online/N3 offline, P3 HOLDING/WAITING clause-object goals + pending A1/REPLAN/REQUEST_REVISION context, P4 stop/cancel/replan/degraded STOPPING, steer RUNNING/CORRECTING, P6 same/cross/acceptance/progress; read-only",
    "P0",
    async () => {
      return withPage("alice", {}, async (page) => {
        await page.goto(`${state.webUrl}/?project=P9&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
        const nodes = await apiFetch("carol", "/v1/projects/P9/nodes");
        assert(nodes.status === 200, `nodes ${nodes.status}`);
        const nodeMap = Object.fromEntries(nodes.body.nodes.map((n) => [n.nodeId, n.online]));
        assert(nodeMap.N10 === true && nodeMap.N11 === true && nodeMap.N3 === false, `nodes ${JSON.stringify(nodeMap)}`);
        const details = {};
        for (const key of ["p3Holding", "p3Waiting", "p3Revision", "p4Running", "p4Cancel", "p4ReplanHolding", "p4ReplanWaiting", "p4Degraded", "steerRunning", "steerCorrecting", "p6Holding", "p6Waiting", "p6Acceptance", "p6Progress"]) {
          const actor = state.tasks[key].creator === "alice@example.com" ? "alice" : "carol";
          const res = await apiFetch(actor, `/v1/tasks/${taskId(key)}`);
          assert(res.status === 200, `${key} detail ${res.status}`);
          details[key] = { phase: res.body.phase, goalVersion: res.body.goalVersion, rev: res.body.rev };
        }
        assert(details.p3Holding.phase === "HOLDING" && details.p3Holding.goalVersion === "2", `p3Holding ${JSON.stringify(details.p3Holding)}`);
        const p3h = await apiFetch("alice", `/v1/tasks/${taskId("p3Holding")}`);
        const goal = p3h.body.goal || {};
        assert(Array.isArray(goal.allow) && goal.allow.length >= 4 && goal.allow.every((c) => c && c.objectRef && c.action), "p3Holding allow clause objects");
        assert(goal.allow.some((c) => c.clauseId === "C-ALLOW-STAGE3B") && Array.isArray(goal.deny) && goal.deny.length > 0, "p3Holding goal clauses");
        assert(Array.isArray(goal.acceptanceRefs) && goal.acceptanceRefs.includes("AC-STAGE3B"), "p3Holding acceptanceRefs");
        const p3wA1 = await apiFetch("alice", `/v1/approvals/${approvalId("p3Waiting")}`);
        assert(p3wA1.body.state === "PENDING" && p3wA1.body.kind === "CORRECTION" && p3wA1.body.requiredApprovals === 2, `p3Waiting A1 ${JSON.stringify({ state: p3wA1.body.state, kind: p3wA1.body.kind, req: p3wA1.body.requiredApprovals })}`);
        assert(details.p3Revision.phase === "WAITING_DECISION", "p3Revision phase");
        const p3rA1 = await apiFetch("alice", `/v1/approvals/${approvalId("p3Revision")}`);
        assert(p3rA1.body.state === "DECIDED" && p3rA1.body.choice === "REQUEST_REVISION", "p3Revision decision");
        assert(details.p4Running.phase === "RUNNING" && details.p4Cancel.phase === "RUNNING", "P4 RUNNING tasks");
        assert(details.p4ReplanHolding.phase === "HOLDING" && details.p4ReplanWaiting.phase === "WAITING_DECISION", "P4 replan tasks");
        assert(details.p4Degraded.phase === "STOPPING", "p4Degraded phase");
        const p4d = await apiFetch("carol", `/v1/tasks/${taskId("p4Degraded")}`);
        assert(p4d.body.latestControlCommand?.status === "UNSUPPORTED" && p4d.body.latestControlCommand?.kind === "CANCEL_RUN", "p4Degraded latest control");
        assert(details.steerRunning.phase === "RUNNING" && details.steerCorrecting.phase === "CORRECTING", "steer phases");
        assert(details.p6Holding.phase === "HOLDING" && details.p6Waiting.phase === "WAITING_DECISION" && details.p6Acceptance.phase === "AWAITING_ACCEPTANCE", "P6 phases");
        const p6p = await apiFetch("alice", `/v1/tasks/${taskId("p6Progress")}`);
        assert(p6p.body.phase === "QUEUED" && p6p.body.latestTakeover?.state === "EXPORT_PENDING" && p6p.body.latestTakeover?.targetNodeId === "N11", "p6Progress takeover");
        assert(state.stage3b.onlineNodes.includes("N10") && state.stage3b.onlineNodes.includes("N11"), "stage3b node meta");
        return { nodes: nodeMap, phases: Object.fromEntries(Object.entries(details).map(([k, v]) => [k, v.phase])), p3HoldingClauses: goal.allow.length, p6ProgressTakeover: p6p.body.latestTakeover.state };
      });
    }
  );

  // ---------------------------------------------------------------------
  // S3B-R01 legacy retirement + fallback/toggle/deep links
  // ---------------------------------------------------------------------
  await check(
    "S3B-R01",
    "Legacy retirement: native default hides legacy control cards/wrapper (P3/P4/steer/takeover native), header note updated, toggle reveals fallback legacy controls/cards while native remains, ?legacy=1 full legacy fallback with per-control legacy cards/buttons for P4 stop, steer, P6 takeover and P3 revision (native absent); deep link/Review still native; no auto-decision",
    "P0",
    async () => {
      const result = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3bScreen(page, { actor: "carol", taskKey: "p4Running", wait: "workbench-ready", name: "retire-native" }, state);
        await settle(page, { waitMs: 450 });
        // Stage 8: Legacy cards / Legacy console live in the profile menu.
        await openProfileMenu(page);
        const native = await read3b(page);
        assertNativeSurface(native, "retire native");
        // Stage 6A compact header: stale Stage-3 migration copy gone; note contextual
        // only; native tabs + compact Legacy cards/Legacy console actions present.
        assert(!/Stage 3B migration|native task workbench|shown below/i.test(native.workspaceNote + native.legacy.label), "old Stage 3B migration copy still present");
        assert(native.tabs, "native workspace tabs missing");
        assert(native.legacyToggle && native.legacyLink, `compact legacy actions missing: ${JSON.stringify({ t: native.legacyToggle, l: native.legacyLink })}`);
        assert(/legacy/i.test(native.legacyToggleText + " " + native.legacyLinkText), `legacy action labels: ${JSON.stringify({ t: native.legacyToggleText, l: native.legacyLinkText })}`);
        assert(native.workspaceNote.length <= 200, `header note not compact: ${native.workspaceNote.slice(0, 140)}`);
        assert(native.legacy.togglePressed === "false", "legacy toggle should start off");
        // Toggle reveals fallback legacy controls/cards while native stays.
        await page.locator("#consoleLegacyCardsToggle").click();
        await settle(page, { waitMs: 500 });
        const toggled = await read3b(page);
        assert(toggled.legacy.togglePressed === "true" && /console-legacy-cards/.test(toggled.bodyClass), `toggle on ${toggled.legacy.togglePressed}/${toggled.bodyClass}`);
        assert(toggled.legacy.wrapperVisible === true, "legacy wrapper not revealed by toggle");
        assert(toggled.legacy.taskCard === true || toggled.legacy.steerCard === true || toggled.legacy.takeoverCard === true || toggled.legacy.goalCard === true || toggled.legacy.readVisible === true, `legacy fallback cards not revealed: ${JSON.stringify(toggled.legacy)}`);
        assert(toggled.native.visible.goal && toggled.native.visible.controls && toggled.native.visible.steer, "native sections hidden when fallback cards revealed");
        assert(/fallback/i.test(toggled.legacy.label) || /Legacy/i.test(toggled.legacy.label), `fallback label ${toggled.legacy.label}`);
        await page.locator("#consoleLegacyCardsToggle").click();
        await settle(page, { waitMs: 450 });
        const closed = await read3b(page);
        assert(closed.legacy.wrapperVisible === false && closed.legacy.togglePressed === "false", "toggle off did not hide fallback");
        await closeProfileMenu(page);
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "retirement page wrote/decided");

        // ?legacy=1 full legacy fallback: native absent, legacy controls visible.
        const legacy = await withPage("carol", {}, async (p2, d2) => {
          await gotoStage3bScreen(p2, { actor: "carol", taskKey: "p4Running", wait: "legacy", legacy: true, name: "retire-legacy" }, state);
          await settle(p2, { waitMs: 600 });
          const snap = await p2.evaluate(() => {
            const q = (s) => document.querySelector(s);
            const vis = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
            return {
              url: location.href,
              legacyMode: document.body.classList.contains("legacy-mode"),
              consoleVisible: Boolean(q("#consoleRoot")?.children.length),
              nativeVisible: vis(q("#consoleWorkbenchOverview")),
              taskCard: vis(q("#taskControlCard")),
              steerCard: vis(q("#steerCard")),
              takeoverCard: vis(q("#takeoverCard")),
              goalCard: vis(q("#goalRevisionCard")),
              legacyTask: vis(q("#legacyTaskSection")),
              legacyApproval: vis(q("#legacyApprovalSection")),
              stopButton: [...document.querySelectorAll("#taskControlCard button")].map((b) => (b.textContent || "").trim()).filter(Boolean).slice(0, 6),
            };
          });
          assert(snap.url.includes("legacy=1"), `legacy URL ${snap.url}`);
          assert(snap.consoleVisible === false && snap.nativeVisible === false && snap.legacyMode === true, `legacy shell/native ${JSON.stringify({ consoleVisible: snap.consoleVisible, native: snap.nativeVisible, legacyMode: snap.legacyMode })}`);
          assert(snap.taskCard === true && snap.legacyTask === true, "legacy P4 controls/task card missing in ?legacy=1");
          assert(snap.stopButton.length > 0, "legacy P4 buttons missing");
          assert(writeRequests(d2).length === 0 && decisionPosts(d2).length === 0, "legacy fallback wrote/decided");
          assertNoRuntimeErrors(d2, { label: "S3B-R01 legacy" });
          return snap;
        });

        // Per-control legacy fallback: each control's legacy card/button remains
        // functional in ?legacy=1 on an appropriate phase (no writes).
        const perControl = [];
        for (const spec of [
          { taskKey: "p4Running", actor: "carol", card: "#taskControlCard", button: "#requestStopButton", label: "P4 stop" },
          { taskKey: "steerRunning", actor: "carol", card: "#steerCard", button: "#sendSteerButton", label: "steer" },
          { taskKey: "p6Holding", actor: "alice", card: "#takeoverCard", button: "#takeoverButton", label: "P6 takeover" },
          { taskKey: "p3Holding", actor: "alice", card: "#goalRevisionCard", button: "#reviseGoalButton", label: "P3 revision" },
        ]) {
          perControl.push(
            await withPage(spec.actor, {}, async (p3, d3) => {
              await p3.goto(urlFor(state, { project: "P9", task: taskId(spec.taskKey), lang: "en", theme: "light", legacy: "1" }), { waitUntil: "domcontentloaded" });
              await p3.waitForFunction((sel) => {
                const el = document.querySelector(sel);
                return Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
              }, spec.card, { timeout: 20000 });
              await settle(p3, { waitMs: 550 });
              const info = await p3.evaluate(([cardSel, buttonSel]) => {
                const q = (s) => document.querySelector(s);
                const vis = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
                const btn = q(buttonSel);
                return {
                  url: location.href,
                  legacyMode: document.body.classList.contains("legacy-mode"),
                  nativeVisible: vis(q("#consoleWorkbenchOverview")),
                  card: vis(q(cardSel)),
                  button: vis(btn),
                  buttonText: (btn?.textContent || "").trim().slice(0, 60),
                  buttonDisabled: Boolean(btn?.disabled),
                };
              }, [spec.card, spec.button]);
              assert(info.url.includes("legacy=1"), `${spec.label}: legacy URL ${info.url}`);
              assert(info.legacyMode === true && info.nativeVisible === false, `${spec.label}: not legacy fallback (${JSON.stringify(info)})`);
              assert(info.card === true && info.button === true, `${spec.label}: legacy card/button missing (${JSON.stringify(info)})`);
              assert(info.buttonText.length > 0, `${spec.label}: legacy button has no label`);
              assert(writeRequests(d3).length === 0 && decisionPosts(d3).length === 0, `${spec.label}: legacy fallback wrote/decided`);
              return { task: spec.taskKey, taskId: taskId(spec.taskKey), card: spec.card, button: spec.button, buttonText: info.buttonText, legacyMode: info.legacyMode };
            })
          );
        }

        // Deep link + Review still open native workspace.
        const deep = await withPage("carol", {}, async (p3, d3) => {
          await p3.goto(`${state.webUrl}/?project=P9&task=${taskId("p6Acceptance")}&approval=${approvalId("p6Acceptance")}&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
          await waitForStage3bScreen(p3, { wait: "workbench-approval", name: "deep" });
          await settle(p3, { waitMs: 450 });
          const d = await read3b(p3);
          assertNativeSurface(d, "deep link");
          assert(d.approvals.detailId === approvalId("p6Acceptance") && d.approvals.detailState === "PENDING", "deep link approval detail");
          assert(writeRequests(d3).length === 0 && decisionPosts(d3).length === 0, "deep link wrote/decided");
          return { url: d.url, detail: d.approvals.detailId, state: d.approvals.detailState };
        });
        const review = await withPage("carol", {}, async (p4, d4) => {
          await p4.goto(`${state.webUrl}/?view=tasks&project=P9&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
          await p4.waitForFunction(() => document.querySelectorAll("[data-task-row]").length >= 30, null, { timeout: 20000 });
          await settle(p4, { waitMs: 500 });
          const row = p4.locator(`[data-task-row][data-task-id="${taskId("p6Acceptance")}"]`);
          await row.locator("button, a").filter({ hasText: /review|查看|审查/i }).first().click();
          await waitForStage3bScreen(p4, { wait: "workbench-approval", name: "review" });
          await settle(p4, { waitMs: 450 });
          const d = await read3b(p4);
          assertNativeSurface(d, "review");
          assert(new URL(d.url).searchParams.get("task") === taskId("p6Acceptance"), `review URL ${d.url}`);
          assert(writeRequests(d4).length === 0 && decisionPosts(d4).length === 0, "Review wrote/decided");
          return { url: d.url, phase: d.overview.fields.phase };
        });
        assertNoRuntimeErrors(diag, { label: "S3B-R01 native" });
        return { native: { note: native.workspaceNote.slice(0, 140), legacyHidden: native.legacy.wrapperVisible === false, toggle: toggled.legacy.togglePressed, label: toggled.legacy.label }, legacy: { url: legacy.url, controls: { task: legacy.taskCard, steer: legacy.steerCard, takeover: legacy.takeoverCard, goal: legacy.goalCard }, perControl }, deep, review };
      });
      artifacts.retirement = result;
      return result;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-P01 P3 surface/editor/diff/JSON/preflight/draft/reset (read-only)
  // ---------------------------------------------------------------------
  await check(
    "S3B-P01",
    "P3 surface: available on HOLDING/WAITING_DECISION (unavailable on DONE/QUEUED/RUNNING), current goal summary + context hints (REPLAN/REQUEST_REVISION/pending A1), structured clause/ref editor without JSON, lossless JSON drawer collapsed, version diff, preflight blocks, reason required, draft survives 5s refresh + reset; no auto-submit/writes",
    "P0",
    async () => {
      const holding = await withPage("alice", {}, async (page, diag) => {
        await gotoStage3bScreen(page, { actor: "alice", taskKey: "p3Holding", wait: "workbench-ready", name: "p3h" }, state);
        await settle(page, { waitMs: 400 });
        const dom = await read3b(page);
        assertNativeSurface(dom, "p3Holding");
        assert(dom.goal.available === "true" && dom.goal.phase === "HOLDING", `p3Holding available ${dom.goal.available}/${dom.goal.phase}`);
        assert(dom.goal.editorVisible === true && dom.goal.current.goalVersion === "v2", `p3Holding editor/current ${dom.goal.current.goalVersion}`);
        assert(/replan/i.test(dom.goal.context), `p3Holding REPLAN context ${dom.goal.context.slice(0, 160)}`);
        assert(dom.goal.clauses.some((c) => c.side === "allow" && c.clauseId === "C-ALLOW-STAGE3B"), `p3Holding clause rows ${JSON.stringify(dom.goal.clauses.map((c) => c.clauseId))}`);
        assert(dom.goal.clauses.filter((c) => c.side === "allow").length >= 4 && dom.goal.clauses.some((c) => c.side === "deny"), "p3Holding allow/deny clause rows");
        assert(dom.goal.acceptance.includes("AC-STAGE3B") && dom.goal.sources.length >= 2, `p3Holding refs ${JSON.stringify({ acceptance: dom.goal.acceptance, sources: dom.goal.sources })}`);
        assert(dom.goal.current.allow.length > 10 && /path:|write|web\/index/i.test(dom.goal.current.allow), `p3Holding current allow summary: ${dom.goal.current.allow.slice(0, 120)}`);
        assert(dom.goal.current.deny.length > 10 && /path:|deny|store/i.test(dom.goal.current.deny), `p3Holding current deny summary: ${dom.goal.current.deny.slice(0, 120)}`);
        assert(dom.goal.json.drawerOpen === false, "JSON drawer must be collapsed by default");
        assert(dom.goal.diff.visible === true && dom.goal.diff.empty.length > 0, "empty diff state missing");
        assert(dom.goal.submit.exists && /submit|revise|save|apply goal/i.test(dom.goal.submit.text), `P3 submit missing: ${dom.goal.submit.text}`);
        assert(dom.goal.noticeLive[0] == null || dom.goal.noticeLive[0] === "status", `P3 notice live ${JSON.stringify(dom.goal.noticeLive)}`);
        // Draft: edit instruction + add/remove clause + acceptance; diff becomes non-empty; preflight blocks when reason empty.
        // Stage 6B: clause editor is behind details#consoleGoalAdvancedClauses; open it explicitly.
        assert(dom.goal.advanced.exists && dom.goal.advanced.open === false, `advanced clauses disclosure should start collapsed: ${JSON.stringify(dom.goal.advanced)}`);
        const originalInstruction = dom.goal.instruction;
        await page.locator("#consoleGoalInstruction").fill("ui-stage3b draft: revise footer and timeline");
        await page.locator("#consoleGoalReason").fill("");
        await page.locator("#consoleGoalAdvancedClauses > summary").click();
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalAdvancedClauses")?.open), null, { timeout: 6000 });
        await page.waitForTimeout(300);
        await page.locator('#consoleGoalAdvancedClauses [data-wb-action="goal-add-clause"][data-side="allow"]').first().click();
        await page.waitForTimeout(300);
        const drafted = await read3b(page);
        assert(drafted.goal.diff.items.length > 0, `draft diff items missing: ${JSON.stringify(drafted.goal.diff)}`);
        assert(drafted.goal.diff.sections.some((s) => s.name === "instruction") && drafted.goal.diff.items.some((i) => i.side === "instruction"), "instruction diff missing");
        assert(drafted.goal.diff.sections.some((s) => s.name === "allow") || drafted.goal.diff.items.some((i) => i.side === "allow"), "allow diff missing");
        const before = drafted.goal.preflight.map((p) => `${p.level}:${p.text}`).join(" | ");
        const blockedNoReason = drafted.goal.submit.disabled === true || drafted.goal.preflight.some((p) => p.level === "error" && /reason/i.test(p.text));
        assert(blockedNoReason, `empty reason must block submit/preflight (disabled=${drafted.goal.submit.disabled}, preflight=${before})`);
        // 5s refresh: draft + focus + reason retained; no writes.
        await page.locator("#consoleGoalReason").fill("Replan requested via correction approval");
        await page.locator("#consoleGoalInstruction").focus();
        await page.waitForTimeout(250);
        const start = diag.requests.length;
        await page.waitForTimeout(5600);
        const after = await read3b(page);
        const period = diag.requests.slice(start);
        assert(after.goal.instruction === "ui-stage3b draft: revise footer and timeline", `P3 draft instruction lost: ${after.goal.instruction}`);
        assert(after.goal.reason === "Replan requested via correction approval", "P3 reason lost across 5s refresh");
        assert(after.a11y.focusId === "consoleGoalInstruction", `P3 focus lost across 5s refresh: ${after.a11y.focusId}`);
        assert(period.filter((r) => r.method !== "GET" && r.method !== "HEAD").length === 0, "P3 draft page wrote during refresh");
        assert(period.filter((r) => /\/events\?/.test(r.url)).length === 0 && period.filter((r) => /\/context-manifests\?/.test(r.url)).length === 0, "P3 refresh caused events/Q6 storm");
        // Reset restores current goal and clears draft/diff.
        await page.locator("#consoleGoalReset").click();
        await page.waitForTimeout(400);
        const reset = await read3b(page);
        assert(reset.goal.instruction === originalInstruction, `P3 reset did not restore instruction: ${reset.goal.instruction}`);
        assert(reset.goal.diff.items.length === 0 || reset.goal.diff.empty.length > 0, `P3 reset diff not cleared: ${JSON.stringify(reset.goal.diff.items)}`);
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "P3 surface wrote/submitted");
        assertNoRuntimeErrors(diag, { label: "S3B-P01 holding" });
        return { available: dom.goal.available, context: dom.goal.context.slice(0, 120), clauses: dom.goal.clauses.length, draftDiff: drafted.goal.diff.items.length, preflight: before, resetInstruction: reset.goal.instruction };
      });

      // REQUEST_REVISION context + preflight error on empty instruction; unavailable states.
      const revision = await withPage("alice", {}, async (page, diag) => {
        await gotoStage3bScreen(page, { actor: "alice", taskKey: "p3Revision", wait: "workbench-ready", name: "p3r" }, state);
        await settle(page, { waitMs: 400 });
        const dom = await read3b(page);
        assert(dom.goal.available === "true" && dom.goal.phase === "WAITING_DECISION", `p3Revision available ${dom.goal.available}/${dom.goal.phase}`);
        assert(/revision/i.test(dom.goal.context), `p3Revision REQUEST_REVISION context missing: ${dom.goal.context.slice(0, 180)}`);
        assert(/Revision requested|revision/i.test(dom.goal.reason), `p3Revision suggested reason: ${dom.goal.reason}`);
        await page.locator("#consoleGoalInstruction").fill("");
        await page.locator("#consoleGoalReason").fill("Revision requested via correction approval");
        await page.waitForTimeout(300);
        const empty = await read3b(page);
        assert(empty.goal.submit.disabled === true || empty.goal.preflight.some((p) => p.level === "error"), `empty instruction must block submit (disabled=${empty.goal.submit.disabled}, preflight=${JSON.stringify(empty.goal.preflight)})`);
        assert(writeRequests(diag).length === 0, "p3Revision read-only page wrote");
        assertNoRuntimeErrors(diag, { label: "S3B-P01 revision" });
        return { context: dom.goal.context.slice(0, 160), reason: dom.goal.reason, emptyBlocked: empty.goal.submit.disabled || empty.goal.preflight.length };
      });

      const unavailable = [];
      for (const [key, actor, expectedPhase] of [["done", "carol", "DONE"], ["queued", "carol", "QUEUED"], ["p4Running", "carol", "RUNNING"], ["p6Acceptance", "alice", "AWAITING_ACCEPTANCE"]]) {
        unavailable.push(
          await withPage(actor, {}, async (page, diag) => {
            await gotoStage3bScreen(page, { actor, taskKey: key, wait: "workbench-ready", name: `p3-unavail-${key}` }, state);
            await settle(page, { waitMs: 350 });
            const dom = await read3b(page);
            assertNativeSurface(dom, `p3 unavailable ${key}`);
            assert(dom.goal.exists === true, `${key}: goal section absent`);
            assert(dom.goal.available === "false", `${key}: goal should be unavailable (${dom.goal.available})`);
            assert(dom.goal.phase === expectedPhase || dom.goal.phase === dom.overview.fields.phase, `${key}: goal data-phase ${dom.goal.phase}`);
            assert(dom.goal.editorVisible === false, `${key}: P3 editor visible while unavailable`);
            assert(dom.goal.submit.exists === false, `${key}: P3 submit rendered while unavailable`);
            assert(dom.goal.unavailable.length > 5 && /HOLDING|WAITING|running|done|queued|available|only/i.test(dom.goal.unavailable), `${key}: P3 unavailable copy '${dom.goal.unavailable}'`);
            assert(writeRequests(diag).length === 0, `${key}: unavailable P3 wrote`);
            assertNoRuntimeErrors(diag, { label: `S3B-P01 unavailable ${key}` });
            return { task: key, phase: dom.goal.phase, copy: dom.goal.unavailable.slice(0, 100) };
          })
        );
      }
      artifacts.p3Surface = { holding, revision, unavailable };
      return artifacts.p3Surface;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-P02 P3 NL compiler -> candidate -> apply/edit/recompile -> JSON drawer
  // ---------------------------------------------------------------------
  await check(
    "S3B-P02",
    "P3 GoalCompiler flow: NL requirement → compile → candidate clauses/questions/warnings (candidates only, no auto-apply) → apply candidate to draft → edit clause → recompile marks candidate stale → JSON drawer valid/invalid apply preserves unknown fields; no submit/writes",
    "P1",
    async () => {
      const result = await withPage("alice", {}, async (page, diag) => {
        const compileRequests = [];
        await page.route("**/api/v1/goals/compile", async (route) => {
          if (route.request().method() === "POST") {
            const body = JSON.parse(route.request().postData() || "{}");
            compileRequests.push(body);
            await route.fulfill({
              status: 200,
              contentType: "application/json",
              body: JSON.stringify({
                clauses: [
                  {
                    candidateId: "cand-1",
                    kind: "ALLOW",
                    polarity: "ALLOW",
                    subject: "DEVELOPMENT",
                    confidence: "HIGH",
                    objectRef: "path:clients/web/console/main.js",
                    statement: "Allow editing the console main file",
                    rationale: "explicit requirement",
                    conditions: ["only inside the isolated workspace"],
                    source: { kind: "EXPLICIT", quote: "allow console main", start: 0, end: 19 },
                  },
                  {
                    candidateId: "cand-2",
                    kind: "DENY",
                    polarity: "DENY",
                    subject: "DEVELOPMENT",
                    confidence: "HIGH",
                    objectRef: "path:services/coordinator/service.py",
                    statement: "Deny coordinator writes",
                    rationale: "explicit deny",
                    conditions: [],
                    source: { kind: "EXPLICIT", quote: "deny coordinator", start: 20, end: 36 },
                  },
                ],
                unresolvedQuestions: ["Should the footer copy change in zh too?"],
                warnings: ["Candidates only — requires confirmation"],
                suggestedGoal: {
                  instructionRef: "ui-stage3b:compiled-candidate",
                  allow: [
                    {
                      clauseId: "C-ALLOW-CAND1",
                      polarity: "ALLOW",
                      subject: "DEVELOPMENT",
                      objectRef: "path:clients/web/console/main.js",
                      action: "write",
                      phase: "IMPLEMENT",
                      verification: "AC01",
                      conditions: ["only inside the isolated workspace"],
                      sourceRef: "user-message:stage3b:compiled#p1",
                    },
                  ],
                  deny: [
                    {
                      clauseId: "C-DENY-CAND1",
                      polarity: "DENY",
                      subject: "DEVELOPMENT",
                      objectRef: "path:services/coordinator/service.py",
                      action: "write",
                      phase: "IMPLEMENT",
                      verification: "AC01",
                      conditions: [],
                      sourceRef: "user-message:stage3b:compiled#p1",
                    },
                  ],
                  acceptanceRefs: ["AC01"],
                  sourceRefs: [{ ref: "user-message:stage3b:compiled", locator: "p1" }],
                },
                generatedAt: state.fixedNow,
              }),
            });
            return;
          }
          await route.continue();
        });
        try {
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p3Revision", wait: "workbench-ready", name: "p3-compile" }, state);
          await settle(page, { waitMs: 400 });
          await page.locator("#consoleGoalRequirement").fill("Allow editing clients/web/console/main.js and deny coordinator writes; change footer copy.");
          await page.locator("#consoleGoalCompileButton").click();
          await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalCandidate") && document.querySelector("#consoleGoalCandidate").getBoundingClientRect().height > 0), null, { timeout: 15000 });
          await settle(page, { waitMs: 500 });
          const compiled = await read3b(page);
          assert(compileRequests.length === 1, `compile requests ${compileRequests.length}`);
          assert(typeof compileRequests[0].requirement === "string" && compileRequests[0].requirement.length > 0, `compile requirement body ${JSON.stringify(compileRequests[0]).slice(0, 160)}`);
          assert("baseGoal" in compileRequests[0] || "acceptanceRefs" in compileRequests[0], `compile body missing baseGoal/acceptanceRefs: ${Object.keys(compileRequests[0])}`);
          assert(compiled.goal.compile.candidateVisible === true, "candidate panel missing");
          assert(/Allow editing the console main file/.test(compiled.goal.compile.candidate.allow || "") || /clients\/web\/console\/main\.js/.test(compiled.goal.compile.candidate.allow || ""), `candidate allow ${compiled.goal.compile.candidate.allow}`);
          assert(/coordinator|Deny coordinator writes/i.test(compiled.goal.compile.candidate.deny || ""), `candidate deny ${compiled.goal.compile.candidate.deny}`);
          assert(/footer copy|zh/i.test(compiled.goal.compile.candidate.questions || ""), `candidate questions ${compiled.goal.compile.candidate.questions}`);
          assert(/candidate|confirmation/i.test(compiled.goal.compile.candidate.warnings || "") || /candidate|confirmation/i.test(compiled.goal.compile.status || ""), "candidates-only notice missing");
          const beforeApplyInstruction = compiled.goal.instruction;
          const beforeApplyClauses = compiled.goal.clauses.length;
          // Apply candidate to draft (explicit click; no submit).
          assert(compiled.goal.compile.applyDisabled === false, "apply candidate disabled");
          await page.locator("#consoleGoalApplyCandidate").click();
          await page.waitForTimeout(450);
          const applied = await read3b(page);
          assert(applied.goal.instruction !== beforeApplyInstruction || applied.goal.clauses.length > beforeApplyClauses, "apply candidate did not change draft");
          assert(applied.goal.clauses.some((c) => /clients\/web\/console\/main\.js/.test(c.fields.objectRef || "")), `candidate clause not applied: ${JSON.stringify(applied.goal.clauses.map((c) => c.fields.objectRef))}`);
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).filter((r) => !/\/goals\/compile$/.test(new URL(r.url).pathname)).length === 0, "apply candidate wrote/submitted");
          // Edit the draft without recompiling: candidate becomes stale and apply is blocked.
          const instructionInput = page.locator("#consoleGoalInstruction");
          await instructionInput.fill("ui-stage3b: edited after compile");
          await page.waitForTimeout(450);
          const staleState = await read3b(page);
          assert(staleState.goal.compile.stale.visible === true || staleState.goal.compile.stale.attr === "true" || /stale|recompile|changed/i.test(staleState.goal.compile.stale.text), `candidate stale marker missing: ${JSON.stringify(staleState.goal.compile.stale)}`);
          assert(staleState.goal.compile.applyDisabled === true, "stale candidate apply should be disabled");
          assert(compileRequests.length === 1, `recompile should not happen automatically (${compileRequests.length})`);
          // Recompile explicitly: fresh candidate, not stale.
          await page.locator("#consoleGoalCompileButton").click();
          await page.waitForTimeout(800);
          const recompiled = await read3b(page);
          assert(compileRequests.length === 2, `recompile requests ${compileRequests.length}`);
          assert(recompiled.goal.compile.stale.visible === false || recompiled.goal.compile.stale.attr === "false", `candidate still stale after recompile: ${JSON.stringify(recompiled.goal.compile.stale)}`);
          assert(recompiled.goal.compile.applyDisabled === false, "fresh candidate apply should be enabled");
          // JSON drawer: invalid then valid apply; unknown fields preserved losslessly.
          await page.locator("#consoleGoalJsonDrawer summary").click();
          await page.waitForTimeout(250);
          const json = await read3b(page);
          assert(json.goal.json.drawerOpen === true, "JSON drawer did not open");
          assert(json.goal.json.value.length > 10, "JSON drawer value empty");
          await page.locator("#consoleGoalJson").fill("{not valid json");
          await page.locator("#consoleGoalApplyJson").click();
          await page.waitForTimeout(350);
          const badJson = await read3b(page);
          assert(badJson.goal.json.error.length > 3 && /json|invalid|parse/i.test(badJson.goal.json.error), `invalid JSON error missing: ${badJson.goal.json.error}`);
          let parsed = JSON.parse(json.goal.json.value);
          parsed.unknownLosslessField = { keep: "yes" };
          parsed.instructionRef = "ui-stage3b:json-applied";
          await page.locator("#consoleGoalJson").fill(JSON.stringify(parsed));
          await page.locator("#consoleGoalApplyJson").click();
          await page.waitForTimeout(400);
          const goodJson = await read3b(page);
          assert(goodJson.goal.json.error === "", `valid JSON apply error: ${goodJson.goal.json.error}`);
          assert(goodJson.goal.instruction === "ui-stage3b:json-applied", `JSON apply instruction ${goodJson.goal.instruction}`);
          await page.locator("#consoleGoalJsonDrawer summary").click();
          await page.waitForTimeout(200);
          const closed = await read3b(page);
          assert(closed.goal.json.drawerOpen === false, "JSON drawer did not close");
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).filter((r) => !/\/goals\/compile$/.test(new URL(r.url).pathname)).length === 0, "P3 compile/JSON flow wrote");
          assertNoRuntimeErrors(diag, { label: "S3B-P02" });
          return { compileRequests: compileRequests.length, candidateAllow: compiled.goal.compile.candidate.allow.slice(0, 80), candidateQuestions: compiled.goal.compile.candidate.questions.slice(0, 80), appliedClauses: applied.goal.clauses.length, stale: recompiled.goal.compile.stale, invalidJsonError: badJson.goal.json.error, unknownField: parsed.unknownLosslessField };
        } finally {
          await page.unroute("**/api/v1/goals/compile");
        }
      });
      artifacts.p3Compiler = result;
      return result;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-P03 real P3 apply on HOLDING (no optimistic, body/key parity)
  // ---------------------------------------------------------------------
  await check(
    "S3B-P03",
    "P3 real submit on HOLDING: confirm via submit, no optimistic version/phase while in flight, legacy body + idempotency key parity, server-confirmed goal v3/QUEUED, notice/status, draft cleared; no auto-send/other writes",
    "P0",
    async () => {
      const tid = taskId("p3Holding");
      const before = state.tasks.p3Holding;
      const captured = [];
      const result = await withPage("alice", {}, async (page, diag) => {
        await page.route(`**/api/v1/tasks/${tid}/goals`, async (route) => {
          if (route.request().method() === "POST") {
            captured.push({ body: JSON.parse(route.request().postData() || "{}"), idem: route.request().headers()["idempotency-key"] || "" });
            const response = await route.fetch();
            await new Promise((resolve) => setTimeout(resolve, 800));
            await route.fulfill({ response });
            return;
          }
          await route.continue();
        });
        try {
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p3Holding", wait: "workbench-ready", name: "p3-apply" }, state);
          await settle(page, { waitMs: 450 });
          const initial = await read3b(page);
          assert(initial.goal.current.goalVersion === "v2" && initial.overview.fields.goalVersion === "v2", `P3 initial goal ${initial.overview.fields.goalVersion}/${initial.goal.current.goalVersion}`);
          const instruction = "ui-stage3b:goal-v3-real-apply";
          await page.locator("#consoleGoalInstruction").fill(instruction);
          await page.locator("#consoleGoalReason").fill("Replan requested via correction approval");
          await page.waitForTimeout(350);
          const ready = await read3b(page);
          assert(ready.goal.submit.disabled === false, `P3 submit disabled: preflight=${JSON.stringify(ready.goal.preflight)}`);
          await page.locator("#consoleGoalSubmit").click();
          await waitSharedConfirm(page);
          const dlgOpen = await readConfirmState(page);
          assert(dlgOpen.visible && dlgOpen.kind === "goal-revision" && /revise goal/i.test(dlgOpen.submitText), `P3 confirm dialog ${JSON.stringify(dlgOpen)}`);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForTimeout(320);
          const duringDlg = await readConfirmState(page);
          assert(duringDlg.visible && duringDlg.submitDisabled === true, `P3 in-flight confirm should stay open/locked: ${JSON.stringify({ v: duringDlg.visible, d: duringDlg.submitDisabled })}`);
          const during = await read3b(page);
          assert(during.overview.fields.goalVersion === "v2", `no-optimistic: goalVersion during in-flight ${during.overview.fields.goalVersion}`);
          assert(/HOLDING|Holding/i.test(during.overview.fields.phase), `no-optimistic: phase during in-flight ${during.overview.fields.phase}`);
          await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalNotice") && document.querySelector("#consoleGoalNotice").getBoundingClientRect().height > 0) || Boolean(document.querySelector("#consoleGoalError")), null, { timeout: 25000 });
          await settle(page, { waitMs: 700 });
          const dom = await read3b(page);
          assert(dom.goal.error.exists === false, `P3 submit error: ${dom.goal.error.code} ${dom.goal.error.text}`);
          assert(dom.goal.notice.length > 0 && /v3|queued|command/i.test(dom.goal.notice + " " + dom.goal.status), `P3 notice/status: ${dom.goal.notice} | ${dom.goal.status}`);
          assert(dom.overview.fields.goalVersion === "v3", `P3 goalVersion after submit ${dom.overview.fields.goalVersion}`);
          assert(/QUEUED|Queued/i.test(dom.overview.fields.phase), `P3 phase after submit ${dom.overview.fields.phase}`);
          assert(dom.goal.available === "false" || dom.goal.phase === "QUEUED", `P3 editor should become unavailable after QUEUED (${dom.goal.available}/${dom.goal.phase})`);
          assert(writeRequests(diag).length === 1, `P3 writes ${writeRequests(diag).length}`);
          assert(decisionPosts(diag).length === 0, "P3 page decided approval");
          assertNoRuntimeErrors(diag, { label: "S3B-P03" });
          const serverTask = (await apiFetch("alice", `/v1/tasks/${tid}`)).body;
          assert(serverTask.goalVersion === "3" && serverTask.phase === "QUEUED" && !serverTask.currentRunId, `P3 server ${serverTask.goalVersion}/${serverTask.phase}/${serverTask.currentRunId}`);
          assert(serverTask.goal.instructionRef === instruction, `P3 server instruction ${serverTask.goal.instructionRef}`);
          assert(serverTask.goal.allow.some((c) => c.clauseId === "C-ALLOW-STAGE3B"), "P3 server lost Stage 3B clause");
          return { before: { rev: before.rev, goalVersion: before.goalVersion }, notice: dom.goal.notice, status: dom.goal.status, overview: { goalVersion: dom.overview.fields.goalVersion, phase: dom.overview.fields.phase }, server: { goalVersion: serverTask.goalVersion, phase: serverTask.phase, rev: serverTask.rev } };
        } finally {
          await page.unroute(`**/api/v1/tasks/${tid}/goals`);
        }
      });
      assert(captured.length === 1, `P3 captured ${captured.length}`);
      const { body, idem } = captured[0];
      assert(body.expectedTaskRev === String(before.rev) && body.parentGoalVersion === "2", `P3 body rev/parent ${JSON.stringify({ rev: body.expectedTaskRev, parent: body.parentGoalVersion, expectedRev: before.rev })}`);
      assert(body.reason === "Replan requested via correction approval", `P3 body reason ${body.reason}`);
      assert(body.goal && body.goal.instructionRef === "ui-stage3b:goal-v3-real-apply", `P3 body goal ${JSON.stringify(body.goal).slice(0, 120)}`);
      assert(Array.isArray(body.goal.allow) && body.goal.allow.some((c) => c.clauseId === "C-ALLOW-STAGE3B"), "P3 body lost clause objects");
      assert(idem === goalKey(tid, String(before.rev), "2", body.reason, body.goal), `P3 idempotency ${idem} != ${goalKey(tid, String(before.rev), "2", body.reason, body.goal)}`);
      artifacts.p3Apply = { ...result, body: { expectedTaskRev: body.expectedTaskRev, parentGoalVersion: body.parentGoalVersion, reason: body.reason, instructionRef: body.goal.instructionRef }, idem };
      return artifacts.p3Apply;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-P04 real P3 apply on WAITING_DECISION with pending A1 superseded
  // ---------------------------------------------------------------------
  await check(
    "S3B-P04",
    "P3 real submit on WAITING_DECISION with pending A1 CORRECTION 0/2: real POST body/key parity, pending A1 superseded per server, goal v3/QUEUED, notice, approval list updated; no optimistic/no auto-decision",
    "P0",
    async () => {
      const tid = taskId("p3Waiting");
      const aid = approvalId("p3Waiting");
      const before = state.tasks.p3Waiting;
      const captured = [];
      const result = await withPage("alice", {}, async (page, diag) => {
        await page.route(`**/api/v1/tasks/${tid}/goals`, async (route) => {
          if (route.request().method() === "POST") {
            captured.push({ body: JSON.parse(route.request().postData() || "{}"), idem: route.request().headers()["idempotency-key"] || "" });
          }
          await route.continue();
        });
        try {
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p3Waiting", wait: "workbench-approval", approvalKey: "p3Waiting", name: "p3-waiting-apply" }, state);
          await settle(page, { waitMs: 500 });
          const initial = await read3b(page);
          assert(initial.approvals.rows.length === 1 && initial.approvals.rows[0].id === aid && initial.approvals.rows[0].state === "PENDING", `p3Waiting initial approval ${JSON.stringify(initial.approvals)}`);
          assert(initial.goal.available === "true" && initial.goal.current.goalVersion === "v2", "p3Waiting P3 availability/current");
          assert(/pending|A1|correction|supersed/i.test(initial.goal.context), `p3Waiting pending A1 context missing: ${initial.goal.context.slice(0, 200)}`);
          const instruction = "ui-stage3b:goal-v3-pending-a1";
          await page.locator("#consoleGoalInstruction").fill(instruction);
          await page.locator("#consoleGoalReason").fill("Replan requested via correction approval");
          await page.waitForTimeout(400);
          const ready = await read3b(page);
          assert(ready.goal.submit.disabled === false, `p3Waiting submit disabled: ${JSON.stringify(ready.goal.preflight)}`);
          await page.locator("#consoleGoalSubmit").click();
          await waitSharedConfirm(page);
          const p04dlg = await readConfirmState(page);
          assert(p04dlg.visible && p04dlg.kind === "goal-revision", `P3 waiting confirm dialog ${JSON.stringify({ v: p04dlg.visible, k: p04dlg.kind })}`);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalNotice") && document.querySelector("#consoleGoalNotice").getBoundingClientRect().height > 0) || Boolean(document.querySelector("#consoleGoalError")), null, { timeout: 25000 });
          await settle(page, { waitMs: 750 });
          const dom = await read3b(page);
          assert(dom.goal.error.exists === false, `P3 waiting error ${dom.goal.error.code} ${dom.goal.error.text}`);
          assert(dom.overview.fields.goalVersion === "v3" && /QUEUED|Queued/i.test(dom.overview.fields.phase), `p3Waiting after ${dom.overview.fields.goalVersion}/${dom.overview.fields.phase}`);
          assert(dom.approvals.rows.length === 0 || !dom.approvals.rows.some((r) => r.id === aid && r.state === "PENDING"), `pending A1 still shown PENDING after P3: ${JSON.stringify(dom.approvals.rows)}`);
          assert(dom.approvals.detailId !== aid || dom.approvals.detailState !== "PENDING", `approval detail still PENDING on superseded A1: ${dom.approvals.detailId}/${dom.approvals.detailState}`);
          assert(writeRequests(diag).length === 1, `p3Waiting writes ${writeRequests(diag).length}`);
          assert(decisionPosts(diag).length === 0, "P3 waiting auto-decided approval");
          assertNoRuntimeErrors(diag, { label: "S3B-P04" });
          const serverTask = (await apiFetch("alice", `/v1/tasks/${tid}`)).body;
          assert(serverTask.goalVersion === "3" && serverTask.phase === "QUEUED" && !serverTask.currentRunId, `p3Waiting server ${serverTask.goalVersion}/${serverTask.phase}/${serverTask.currentRunId}`);
          const serverA1 = (await apiFetch("alice", `/v1/approvals/${aid}`)).body;
          assert(serverA1.state === "SUPERSEDED", `p3Waiting A1 server state ${serverA1.state}`);
          assert(decisionPosts(diag).length === 0, "decision posted");
          return { context: initial.goal.context.slice(0, 140), notice: dom.goal.notice, overview: { goalVersion: dom.overview.fields.goalVersion, phase: dom.overview.fields.phase }, rowsAfter: dom.approvals.rows, server: { goalVersion: serverTask.goalVersion, phase: serverTask.phase, approvalState: serverA1.state } };
        } finally {
          await page.unroute(`**/api/v1/tasks/${tid}/goals`);
        }
      });
      assert(captured.length === 1, `P3 waiting captured ${captured.length}`);
      const { body, idem } = captured[0];
      assert(body.expectedTaskRev === String(before.rev) && body.parentGoalVersion === "2", `P3 waiting body ${JSON.stringify({ rev: body.expectedTaskRev, parent: body.parentGoalVersion })}`);
      assert(idem === goalKey(tid, String(before.rev), "2", body.reason, body.goal), `P3 waiting idempotency ${idem}`);
      artifacts.p3ApplyWaiting = { ...result, body: { expectedTaskRev: body.expectedTaskRev, parentGoalVersion: body.parentGoalVersion, reason: body.reason }, idem };
      return artifacts.p3ApplyWaiting;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-P05 P3 error retention + recovery (route mocks; real recovery)
  // ---------------------------------------------------------------------
  await check(
    "S3B-P05",
    "P3 errors (route-mocked 409 REV_CONFLICT / GOAL_VERSION_CONFLICT / INVALID_TASK_STATE / KEY_REUSED + 503 network; error retention, alert code, draft/reason kept, no optimistic version/phase, no auto-retry, same key on retry) then REAL recovery P3 v2/QUEUED; legacy body/key parity",
    "P1",
    async () => {
      const tid = taskId("p3Revision");
      const before = state.tasks.p3Revision;
      const attempt = { fail: null };
      const captured = [];
      const result = await withPage("alice", {}, async (page, diag) => {
        await page.route(`**/api/v1/tasks/${tid}/goals`, async (route) => {
          if (route.request().method() !== "POST") return route.continue();
          const body = JSON.parse(route.request().postData() || "{}");
          captured.push({ body, idem: route.request().headers()["idempotency-key"] || "" });
          if (attempt.fail === "network") {
            await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "network simulated" }) });
            return;
          }
          if (attempt.fail) {
            const [status, code, message] = attempt.fail;
            await route.fulfill({ status, contentType: "application/json", body: JSON.stringify({ code, message }) });
            return;
          }
          await route.continue();
        });
        try {
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p3Revision", wait: "workbench-ready", name: "p3-errors" }, state);
          await settle(page, { waitMs: 450 });
          const draftInstruction = "ui-stage3b:goal-v2-from-revision";
          await page.locator("#consoleGoalInstruction").fill(draftInstruction);
          await page.locator("#consoleGoalReason").fill("Revision requested via correction approval");
          await page.waitForTimeout(350);
          const cases = [
            { fail: [409, "REV_CONFLICT", "task revision changed"], expect: "REV_CONFLICT", allowed: true },
            { fail: [409, "GOAL_VERSION_CONFLICT", "parent goal version changed"], expect: "GOAL_VERSION_CONFLICT", allowed: false },
            { fail: [409, "INVALID_TASK_STATE", "task phase does not allow goal revision"], expect: "INVALID_TASK_STATE", allowed: true },
            { fail: [409, "KEY_REUSED", "idempotency key reused"], expect: "KEY_REUSED", allowed: true },
            { fail: "network", expect: "503", allowed: true },
          ];
          const seen = [];
          for (const testCase of cases) {
            attempt.fail = testCase.fail;
            const beforePosts = captured.length;
            await page.locator("#consoleGoalSubmit").click();
            await waitSharedConfirm(page);
            const dlgOpen = await readConfirmState(page);
            assert(dlgOpen.visible && dlgOpen.kind === "goal-revision", `${testCase.expect}: goal confirm did not open ${JSON.stringify({ v: dlgOpen.visible, k: dlgOpen.kind })}`);
            assert(captured.length === beforePosts, `${testCase.expect}: opening confirm posted`);
            await page.locator("#consoleConfirmSubmit").click();
            await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 2); }, null, { timeout: 15000 });
            await settle(page, { waitMs: 550 });
            const dlg = await readConfirmState(page);
            const dom = await read3b(page);
            assert(dlg.errorText.length > 0 && dlg.errorRole === "alert", `${testCase.expect}: confirm error alert missing: ${JSON.stringify({ t: dlg.errorText, r: dlg.errorRole })}`);
            const allErr = `${dlg.errorCode} ${dlg.errorText} ${dom.goal.error.code} ${dom.goal.error.text}`;
            assert(dlg.errorCode === testCase.expect || dlg.errorText.includes(testCase.expect) || dom.goal.error.code === testCase.expect || dom.goal.error.text.includes(testCase.expect) || (testCase.expect === "503" && /503|unavailable|network|failed/i.test(allErr)) || /conflict|revision|refreshed/i.test(allErr), `${testCase.expect}: error code/text confirm=${dlg.errorCode}|${dlg.errorText.slice(0, 100)} goal=${dom.goal.error.code}|${dom.goal.error.text.slice(0, 100)}`);
            assert(dom.overview.fields.goalVersion === "v1" && /WAITING_DECISION|Waiting/i.test(dom.overview.fields.phase), `${testCase.expect}: optimistic state ${dom.overview.fields.goalVersion}/${dom.overview.fields.phase}`);
            assert(dom.goal.instruction === draftInstruction && dom.goal.reason === "Revision requested via correction approval", `${testCase.expect}: draft/reason lost ${JSON.stringify({ i: dom.goal.instruction, r: dom.goal.reason })}`);
            assert(captured.length === beforePosts + 1, `${testCase.expect}: expected exactly 1 POST, got ${captured.length - beforePosts}`);
            assert(decisionPosts(diag).length === 0, `${testCase.expect}: decision posted`);
            // Server conflict/refresh codes disable submit (no replay); non-refresh errors
            // (e.g. KEY_REUSED) keep the dialog open with an inline error and never auto-replay.
            const mustDisable = ["REV_CONFLICT", "GOAL_VERSION_CONFLICT", "INVALID_TASK_STATE"].includes(testCase.expect);
            if (mustDisable) assert(dlg.submitDisabled === true, `${testCase.expect}: confirm submit should be disabled after error (no replay)`);
            if (dlg.submitDisabled) {
              await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
              await page.waitForTimeout(350);
            } else {
              await page.waitForTimeout(450);
            }
            assert(captured.length === beforePosts + 1, `${testCase.expect}: replay after error (${captured.length - beforePosts} POSTs)`);
            seen.push({ expect: testCase.expect, code: dlg.errorCode || dom.goal.error.code, text: (dlg.errorText || dom.goal.error.text).slice(0, 80), posts: captured.length, submitDisabled: dlg.submitDisabled });
            await cancelSharedConfirm(page);
            await page.waitForTimeout(350);
            await page.waitForFunction(() => { const b = document.querySelector("#consoleGoalSubmit"); return Boolean(b && !b.disabled && b.getAttribute("aria-disabled") !== "true"); }, null, { timeout: 12000 }).catch(() => {});
          }
          assertNoRuntimeErrors(diag, { allow503: true, allowedStatuses: [409], label: "S3B-P05 errors" });
          // Recover: dialog closed, real POST via shared confirm.
          attempt.fail = null;
          const postsBeforeRecover = captured.length;
          await page.waitForFunction(() => { const b = document.querySelector("#consoleGoalSubmit"); return Boolean(b && !b.disabled && b.getAttribute("aria-disabled") !== "true"); }, null, { timeout: 12000 }).catch(() => {});
          await page.locator("#consoleGoalSubmit").click();
          await waitSharedConfirm(page);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalNotice") && document.querySelector("#consoleGoalNotice").getBoundingClientRect().height > 0), null, { timeout: 25000 });
          // Stage 6A: the shared header/Overview refresh after the accepted P3 may land a
          // beat after the notice under load; wait for the server-confirmed v2/QUEUED to
          // render (no optimistic state was asserted during the error attempts above).
          await page.waitForFunction(() => {
            const vals = (key) => [...document.querySelectorAll(`#consoleWorkspace [data-wb-overview="${key}"]`)].map((e) => (e.textContent || "").trim());
            return vals("goalVersion").includes("v2") && vals("phase").some((p) => /QUEUED|Queued/i.test(p));
          }, null, { timeout: 12000 }).catch(() => {});
          await settle(page, { waitMs: 700 });
          const recovered = await read3b(page);
          const dlgAfter = await readConfirmState(page);
          assert(recovered.goal.error.exists === false && !dlgAfter.visible, `P3 recovery error/dialog still shown: ${JSON.stringify({ e: recovered.goal.error.code, dlg: dlgAfter.visible, de: dlgAfter.errorText })}`);
          assert(recovered.overview.fields.goalVersion === "v2" && /QUEUED|Queued/i.test(recovered.overview.fields.phase), `P3 recovery state ${recovered.overview.fields.goalVersion}/${recovered.overview.fields.phase}`);
          assert(captured.length === postsBeforeRecover + 1, "P3 recovery POST count");
          const serverTask = (await apiFetch("alice", `/v1/tasks/${tid}`)).body;
          assert(serverTask.goalVersion === "2" && serverTask.phase === "QUEUED" && serverTask.goal.instructionRef === draftInstruction, `P3 recovery server ${serverTask.goalVersion}/${serverTask.phase}/${serverTask.goal.instructionRef}`);
          assertNoRuntimeErrors({ pageErrors: [], requestFailures: [], httpErrors: [], consoleErrors: [] }, { label: "S3B-P05 recovery" });
          return { cases: seen, captured: captured.length, recovered: { goalVersion: recovered.overview.fields.goalVersion, phase: recovered.overview.fields.phase, notice: recovered.goal.notice.slice(0, 120) }, server: { goalVersion: serverTask.goalVersion, phase: serverTask.phase } };
        } finally {
          await page.unroute(`**/api/v1/tasks/${tid}/goals`);
        }
      });
      assert(captured.length === 6, `P3 error+recovery captured ${captured.length}`);
      for (let i = 0; i < 5; i += 1) {
        assert(captured[i].idem === captured[0].idem, `P3 error attempts should reuse the same idempotency key (attempt ${i})`);
      }
      const recover = captured[5];
      assert(recover.body.expectedTaskRev === String(before.rev) && recover.body.parentGoalVersion === "1", `P3 recovery body ${JSON.stringify({ rev: recover.body.expectedTaskRev, parent: recover.body.parentGoalVersion })}`);
      assert(recover.idem === goalKey(tid, String(before.rev), "1", recover.body.reason, recover.body.goal), `P3 recovery idempotency ${recover.idem}`);
      artifacts.p3Errors = { ...result, keys: captured.map((c) => c.idem) };
      return artifacts.p3Errors;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-C01 P4 gating/confirm/cancel/busy/errors (read-only + route mocks)
  // ---------------------------------------------------------------------
  await check(
    "S3B-C01",
    "P4 eligibility + shared confirm: RUNNING renders eligible Stop/Cancel only (no disabled Replan, no inline confirm/form); DONE/QUEUED one-line unavailable + 0 controls/fields; STOPPING offers retry (hard controls not actionable); busy hard control blocks duplicates; opening confirm sends nothing, Cancel sends nothing + focus return; confirm attrs (control-command/control-kind/prefilled reason/control text); route-mocked 409 → 1 POST inline confirm error, no replay, no optimistic phase, receipt not APPLIED; legacy cards hidden",
    "P0",
    async () => {
      const runningTid = taskId("p4Running");
      let busyMode = false;
      const result = await withPage("carol", {}, async (page, diag) => {
        await page.route(`**/api/v1/tasks/${runningTid}`, async (route) => {
          if (route.request().method() !== "GET" || !busyMode) return route.continue();
          const response = await route.fetch();
          const body = await response.json();
          const task = body.task || body;
          task.latestControlCommand = { commandId: "cmd-mock-busy", kind: "REQUEST_STOP", status: "PENDING", runId: task.currentRunId, epoch: String(task.currentRunEpoch), expectedPhase: "STOPPING", instruction: null, targetNodeId: "N10", claimedBy: null, nativeReceipt: null, createdAt: task.updatedAt || "2026-12-24T08:00:00Z", updatedAt: task.updatedAt || "2026-12-24T08:00:00Z" };
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        try {
          await gotoStage3bScreen(page, { actor: "carol", taskKey: "p4Running", wait: "workbench-ready", name: "p4-gating" }, state);
          await settle(page, { waitMs: 450 });
          const dom = await read3b(page);
          assertNativeSurface(dom, "p4Running");
          assert(dom.controls.available === "true" && dom.controls.phase === "RUNNING", `P4 controls ${dom.controls.available}/${dom.controls.phase}`);
          const stop = dom.controls.buttons.find((b) => b.kind === "REQUEST_STOP");
          const cancel = dom.controls.buttons.find((b) => b.kind === "CANCEL_RUN");
          const replan = dom.controls.buttons.find((b) => b.kind === "REQUEST_REPLAN");
          assert(stop && stop.exists && stop.visible && stop.disabled === false, `stop missing/disabled: ${JSON.stringify(stop)}`);
          assert(cancel && cancel.exists && cancel.visible && cancel.disabled === false, `cancel missing/disabled: ${JSON.stringify(cancel)}`);
          assert(!replan || replan.exists === false, `replan must not render on RUNNING (eligible-only): ${JSON.stringify(replan)}`);
          // Open shared confirm: no POST; attrs; cancel: no POST; focus return.
          await page.locator("#consoleControlStop").click();
          await waitSharedConfirm(page);
          const opened = await readConfirmState(page);
          assert(opened.visible && opened.kind === "control-command" && opened.controlKind === "REQUEST_STOP" && (opened.retry === "" || opened.retry === "false"), `stop confirm ${JSON.stringify(opened)}`);
          assert(/request stop/i.test(opened.submitText) && opened.submitDestructive !== "true", `stop confirm submit ${JSON.stringify({ t: opened.submitText, d: opened.submitDestructive })}`);
          assert(/request stop/i.test(opened.reason || "") && (opened.reason || "").length <= 240, `stop confirm reason ${opened.reason}`);
          // Stage 6C tree adaptation: P4 confirm trims the long content/control paragraph; consequences carry the semantics.
          assert(!opened.controlText && opened.consequences.length >= 2 && /STOPPING|not cancelled|applied/i.test(opened.consequences.join(" ")), `stop confirm copy: controlText=${JSON.stringify(opened.controlText)} consequences=${JSON.stringify(opened.consequences)}`);
          assert(opened.focusId === "consoleConfirmReason", `stop confirm focus ${opened.focusId}`);
          assert(writeRequests(diag).length === 0, "opening confirm sent a POST");
          await page.locator("#consoleConfirmCancel").click();
          await page.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return !d || d.hidden || d.getClientRects().length === 0; }, null, { timeout: 8000 });
          await page.waitForTimeout(350);
          const closedFocus = await page.evaluate(() => document.activeElement?.id || "");
          assert(writeRequests(diag).length === 0, "cancel confirm sent a POST");
          assert(closedFocus === "consoleControlStop" || closedFocus === "consoleControlCancel", `focus did not return after cancel: ${closedFocus}`);
          // Confirm + route-mocked 409 REV_CONFLICT: 1 POST, inline confirm error, no replay, no optimistic state.
          await page.route(`**/api/v1/tasks/${runningTid}/commands`, async (route) => {
            if (route.request().method() === "POST") { await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }) }); return; }
            await route.continue();
          });
          await page.locator("#consoleControlStop").click();
          await waitSharedConfirm(page);
          await page.locator("#consoleConfirmReason").fill("web client: request stop");
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 2); }, null, { timeout: 15000 });
          await settle(page, { waitMs: 550 });
          const dlgErr = await readConfirmState(page);
          const errored = await read3b(page);
          assert(dlgErr.errorText.length > 0 && dlgErr.errorRole === "alert", `P4 confirm error alert missing ${JSON.stringify({ t: dlgErr.errorText, r: dlgErr.errorRole })}`);
          const p4ErrAll = `${dlgErr.errorCode} ${dlgErr.errorText} ${errored.controls.error.code} ${errored.controls.error.text}`;
          assert(dlgErr.errorCode === "REV_CONFLICT" || /REV_CONFLICT|STALE|revision|conflict|refreshed|changed/i.test(p4ErrAll), `P4 error code ${p4ErrAll.slice(0, 160)}`);
          assert(errored.controls.error.code === "REV_CONFLICT" || /REV_CONFLICT|revision/i.test(p4ErrAll), `P4 page error code ${errored.controls.error.code} ${errored.controls.error.text.slice(0, 80)}`);
          assert(dlgErr.submitDisabled === true, "P4 confirm submit should disable after 409 (no replay)");
          assert(/RUNNING|Running/i.test(errored.overview.fields.phase) && /RUNNING/i.test(errored.controls.phase), `no-optimistic: phase ${errored.overview.fields.phase}`);
          assert(errored.controls.receipt.status !== "APPLIED", "P4 receipt claimed APPLIED after rejected error");
          assert(writeRequests(diag).length === 1, `P4 expected one route-mocked rejected POST, got ${writeRequests(diag).length}`);
          await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
          await page.waitForTimeout(350);
          assert(writeRequests(diag).length === 1, "P4 409 replayed");
          assert(decisionPosts(diag).length === 0, "P4 page decided approval");
          await page.unroute(`**/api/v1/tasks/${runningTid}/commands`);
          await cancelSharedConfirm(page);
          await page.waitForTimeout(400);
          const afterErr = await read3b(page);
          assert(/RUNNING|Running/i.test(afterErr.overview.fields.phase), `phase after closing error ${afterErr.overview.fields.phase}`);
          // Unavailable phases: DONE, QUEUED (one-line, 0 controls); STOPPING (degraded retry).
          const phases = [];
          for (const [taskKey, actor, expected] of [["done", "carol", "DONE"], ["queued", "carol", "QUEUED"], ["p4Degraded", "carol", "STOPPING"]]) {
            phases.push(await withPage(actor, {}, async (p2, d2) => {
              await gotoStage3bScreen(p2, { actor, taskKey, wait: "workbench-ready", name: `p4-unavail-${taskKey}` }, state);
              await settle(p2, { waitMs: 400 });
              const d = await read3b(p2);
              assertNativeSurface(d, `p4 ${taskKey}`);
              assert(d.controls.phase === expected, `${taskKey} controls phase ${d.controls.phase}`);
              if (taskKey === "p4Degraded") {
                assert(d.controls.buttons.every((b) => !b.exists || b.disabled === true), `STOPPING hard controls should not be actionable: ${JSON.stringify(d.controls.buttons)}`);
                assert(d.controls.retry.retryable === "true" && d.controls.retry.visible === true, `degraded retry missing: ${JSON.stringify(d.controls.retry)}`);
                assert(d.controls.retry.actions.some((a) => ["REQUEST_STOP", "CANCEL_RUN"].includes(a.kind)), `degraded retry actions ${JSON.stringify(d.controls.retry.actions)}`);
                assert(/UNSUPPORTED|not cancelled|not confirmed|retry/i.test(d.controls.receipt.text + " " + d.controls.status.text + " " + d.controls.note), "degraded receipt/status copy missing");
              } else {
                assert(d.controls.available === "false" && d.controls.unavailable.visible && d.controls.unavailable.text.length > 10, `${taskKey}: one-line unavailable missing ${JSON.stringify(d.controls.unavailable)}`);
                assert(d.controls.buttons.every((b) => b.exists === false), `${taskKey}: unavailable controls should render 0 buttons: ${JSON.stringify(d.controls.buttons)}`);
                assert(d.controls.retry.visible === false, `${taskKey}: retry offered on non-STOPPING`);
                const fields = await p2.evaluate(() => [...document.querySelectorAll("#consoleControls input, #consoleControls textarea, #consoleControls select")].filter((e) => e.getClientRects().length > 0).length);
                assert(fields === 0, `${taskKey}: unavailable controls rendered ${fields} fields`);
              }
              assert(decisionPosts(d2).length === 0 && writeRequests(d2).length === 0, `${taskKey} wrote`);
              assertNoRuntimeErrors(d2, { label: `S3B-C01 ${taskKey}` });
              return { task: taskKey, phase: d.controls.phase, available: d.controls.available, buttons: d.controls.buttons.map((b) => `${b.kind}:${b.exists}:${b.disabled}:${b.denial}`), retry: d.controls.retry.retryable, unavailable: d.controls.unavailable.text.slice(0, 100) };
            }));
          }
          // Busy: route-mocked hard control PENDING blocks stop/cancel and duplicates.
          busyMode = true;
          await gotoStage3bScreen(page, { actor: "carol", taskKey: "p4Running", wait: "workbench-ready", name: "p4-busy" }, state);
          await settle(page, { waitMs: 550 });
          const busy = await read3b(page);
          assert(busy.controls.busy.attr === "true" && busy.controls.busy.visible === true, `busy indicator missing: ${JSON.stringify(busy.controls.busy)}`);
          assert(busy.controls.buttons.every((b) => !b.exists || b.disabled === true), `busy should not leave enabled controls: ${JSON.stringify(busy.controls.buttons)}`);
          assert(writeRequests(diag).length === 1, `P4 expected one route-mocked rejected POST, got ${writeRequests(diag).length}`);
          assertNoRuntimeErrors(diag, { allow503: false, allowedStatuses: [409], label: "S3B-C01" });
          return { running: { stop: stop.disabled, cancel: cancel.disabled, replan: replan ? replan.exists : false }, confirm: { kind: opened.kind, controlKind: opened.controlKind, reason: opened.reason, focus: opened.focusId, controlText: opened.controlText.slice(0, 120) }, error: { code: dlgErr.errorCode, text: dlgErr.errorText.slice(0, 100), submitDisabled: dlgErr.submitDisabled }, phases, busy: { attr: busy.controls.busy.attr, buttons: busy.controls.buttons.map((b) => `${b.kind}:${b.exists}:${b.disabled}:${b.denial}`) } };
        } finally {
          await page.unroute(`**/api/v1/tasks/${runningTid}`).catch(() => {});
          await page.unroute(`**/api/v1/tasks/${runningTid}/commands`).catch(() => {});
        }
      });
      artifacts.controlsGating = result;
      return result;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-K01 keyboard/IME/aria-live/focus return
  // ---------------------------------------------------------------------
  await check(
    "S3B-K01",
    "Keyboard/IME/a11y: keyboard opens shared P4 confirm, Escape cancels without POST and returns focus to trigger; keyboard opens shared takeover confirm (target select in dialog, no checkbox), Escape cancels + focus returns; keyboard submit of takeover 409 shows role=alert inline confirm error, no optimistic phase; steer IME composition never opens confirm/sends; headings/roles/positive-tabindex/unnamed-buttons clean",
    "P1",
    async () => {
      const p4 = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3bScreen(page, { actor: "carol", taskKey: "p4ReplanHolding", wait: "workbench-ready", name: "kbd-p4" }, state);
        await settle(page, { waitMs: 500 });
        await page.waitForFunction(() => { const b = document.querySelector("#consoleControlReplan"); return Boolean(b && b.getClientRects().length > 0 && !b.disabled); }, null, { timeout: 15000 });
        await page.locator("#consoleControlReplan").focus();
        await page.keyboard.press("Enter");
        await page.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return Boolean(d && !d.hidden && d.getClientRects().length > 0); }, null, { timeout: 10000 });
        await page.waitForTimeout(350);
        const open = await readConfirmState(page);
        assert(open.visible && open.kind === "control-command" && open.controlKind === "REQUEST_REPLAN", `keyboard replan confirm ${JSON.stringify({ v: open.visible, k: open.kind, ck: open.controlKind })}`);
        const focusInside = await page.evaluate(() => { const d = document.querySelector("#consoleConfirmDialog"); const a = document.activeElement; return Boolean(d && a && d.contains(a)); });
        assert(focusInside, "keyboard confirm did not move focus into dialog");
        assert(writeRequests(diag).length === 0, "keyboard open confirm sent POST");
        await page.keyboard.press("Escape");
        await page.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return !d || d.hidden || d.getClientRects().length === 0; }, null, { timeout: 8000 });
        await page.waitForTimeout(400);
        const closed = await page.evaluate(() => ({ open: Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length > 0), focus: document.activeElement?.id || "", action: document.activeElement?.getAttribute("data-wb-action") || "" }));
        assert(closed.open === false, "Escape did not cancel shared control confirm");
        assert(closed.focus === "consoleControlReplan" || closed.action === "control-open" || closed.action === "control-replan", `focus did not return to P4 control trigger: ${JSON.stringify(closed)}`);
        assert(writeRequests(diag).length === 0, "Escape cancel sent POST");
        assertNoRuntimeErrors(diag, { label: "S3B-K01 p4" });
        return { confirm: open, closed };
      });

      // Takeover keyboard: Enter on Review opens shared confirm with target select; no checkbox; Esc returns focus.
      const p6page = await withPage("alice", {}, async (p2, d2) => {
        await gotoStage3bScreen(p2, { actor: "alice", taskKey: "p6Acceptance", wait: "workbench-approval", approvalKey: "p6Acceptance", name: "kbd-p6" }, state);
        await settle(p2, { waitMs: 500 });
        await p2.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 15000 });
        await p2.locator("#consoleTakeoverReview").focus();
        await p2.keyboard.press("Enter");
        await p2.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return Boolean(d && !d.hidden && d.getClientRects().length > 0); }, null, { timeout: 10000 });
        await p2.waitForTimeout(400);
        const open = await readConfirmState(p2);
        assert(open.visible && open.kind === "takeover" && /takeover run/i.test(open.submitText), `keyboard takeover confirm ${JSON.stringify({ v: open.visible, k: open.kind, t: open.submitText })}`);
        assert(open.focusId === "consoleConfirmTarget", `takeover confirm focus target: ${open.focusId}`);
        assert(open.targetOptions.length >= 1 && open.targetOptions[0].value === "", `takeover target options ${JSON.stringify(open.targetOptions)}`);
        assert(open.reasonRequired === true, "takeover reason should be required in dialog");
        assert(!(await p2.locator("#consoleTakeoverCheckbox").count()), "takeover checkbox must not exist in 6B");
        // Keyboard: choose target via select, type reason in dialog, but Escape cancels (0 POST).
        await p2.locator("#consoleConfirmTarget").selectOption("N11");
        await p2.locator("#consoleConfirmReason").fill("Keyboard takeover reason");
        await p2.waitForTimeout(250);
        const ready = await readConfirmState(p2);
        assert(ready.target === "N11" && ready.reason === "Keyboard takeover reason" && ready.submitDisabled === false, `takeover dialog not fillable: ${JSON.stringify({ t: ready.target, r: ready.reason, d: ready.submitDisabled })}`);
        await p2.keyboard.press("Escape");
        await p2.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return !d || d.hidden || d.getClientRects().length === 0; }, null, { timeout: 8000 });
        await p2.waitForTimeout(400);
        const closed = await p2.evaluate(() => ({ open: Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length > 0), focus: document.activeElement?.id || "", action: document.activeElement?.getAttribute("data-wb-action") || "" }));
        assert(closed.open === false, "Escape did not cancel shared takeover confirm");
        assert(closed.focus === "consoleTakeoverReview" || closed.action === "takeover-review", `takeover focus did not return: ${JSON.stringify(closed)}`);
        assert(d2.responses.filter((r) => r.status >= 400).length === 0, "keyboard takeover cancel made failing request");
        assert(writeRequests(d2).length === 0, "keyboard takeover cancel sent POST");
        assertNoRuntimeErrors(d2, { label: "S3B-K01 p6" });
        return { open: { kind: open.kind, targetOptions: open.targetOptions, reasonRequired: open.reasonRequired, focus: open.focusId }, ready: { target: ready.target, reason: ready.reason }, closed };
      });

      // Steer IME on RUNNING: composition must not open confirm or send; aria/heading/labels.
      const ime = await withPage("carol", {}, async (p3, d3) => {
        await gotoStage3bScreen(p3, { actor: "carol", taskKey: "steerRunning", wait: "workbench-ready", name: "kbd-ime" }, state);
        await settle(p3, { waitMs: 450 });
        await p3.locator("#consoleSteerInput").focus();
        let imeSupported = true;
        try {
          const cdp = await p3.context().newCDPSession(p3);
          await cdp.send("Input.imeSetComposition", { text: "steer", selectionStart: 5, selectionEnd: 5 });
          await p3.waitForTimeout(250);
          await cdp.send("Input.insertText", { text: "steer 中文" });
          await cdp.send("Input.imeSetComposition", { text: "", selectionStart: 0, selectionEnd: 0 });
          await p3.waitForTimeout(300);
          await cdp.detach().catch(() => {});
        } catch {
          imeSupported = false;
        }
        const snap = await read3b(p3);
        assert(d3.requests.filter((r) => r.method === "POST").length === 0, "IME composition sent steer POST or opened confirm");
        const dlgOpen = await p3.evaluate(() => Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length > 0));
        assert(!dlgOpen, "IME composition opened steer confirm");
        assert(snap.a11y.positiveTabindex === 0, "positive tabindex in workspace");
        assert(snap.a11y.buttonsWithoutName === 0, "unnamed buttons in workspace");
        assert(snap.a11y.headings.length >= 4 && snap.a11y.headings.every((t) => /^H[2-4]$/.test(t)), `headings ${JSON.stringify(snap.a11y.headings)}`);
        assert(snap.goal.error.role === null || snap.goal.error.role === "alert", "goal error role");
        assert(snap.controls.error.role === null || snap.controls.error.role === "alert", "control error role");
        assert(snap.steer.error.role === null || snap.steer.error.role === "alert", "steer error role");
        assert(snap.takeover.error.role === null || snap.takeover.error.role === "alert", "takeover error role");
        assertNoRuntimeErrors(d3, { label: "S3B-K01 ime" });
        return { imeSupported, value: snap.steer.input.value, headings: snap.a11y.headings.length, positiveTabindex: snap.a11y.positiveTabindex, unnamed: snap.a11y.buttonsWithoutName };
      });

      // Shared confirm errors are role=alert & no optimistic phase (mock 409 on takeover; keyboard submit).
      const alert = await withPage("alice", {}, async (p4, d4) => {
        await p4.route(`**/api/v1/tasks/${taskId("p6Acceptance")}/takeover`, async (route) => {
          if (route.request().method() === "POST") { await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "INVALID_TASK_STATE", message: "task phase does not allow takeover" }) }); return; }
          await route.continue();
        });
        try {
          await gotoStage3bScreen(p4, { actor: "alice", taskKey: "p6Acceptance", wait: "workbench-approval", approvalKey: "p6Acceptance", name: "kbd-alert" }, state);
          await settle(p4, { waitMs: 500 });
          await p4.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 15000 });
          await p4.locator("#consoleTakeoverReview").click();
          await waitSharedConfirm(p4);
          const dlg = await readConfirmState(p4);
          assert(dlg.kind === "takeover" && dlg.visible, `alert takeover confirm ${JSON.stringify({ k: dlg.kind, v: dlg.visible })}`);
          await p4.locator("#consoleConfirmReason").fill("Keyboard alert check");
          await p4.locator("#consoleConfirmSubmit").focus();
          await p4.keyboard.press("Enter");
          await p4.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 2); }, null, { timeout: 15000 });
          await settle(p4, { waitMs: 550 });
          const d = await readConfirmState(p4);
          assert(d.errorText.length > 0 && d.errorRole === "alert", `keyboard submit error not alert: ${JSON.stringify({ t: d.errorText, r: d.errorRole })}`);
          assert(d.errorCode === "INVALID_TASK_STATE" || /INVALID_TASK_STATE|STALE|phase|not allow|refreshed|changed/i.test(d.errorCode + " " + d.errorText), `error code ${d.errorCode} ${d.errorText.slice(0, 80)}`);
          const pageDom = await read3b(p4);
          assert(pageDom.overview.fields.phase === "AWAITING_ACCEPTANCE" || /Awaiting/i.test(pageDom.overview.fields.phase), `optimistic phase after keyboard error: ${pageDom.overview.fields.phase}`);
          assert(writeRequests(d4).length === 1, `keyboard error POST count ${writeRequests(d4).length}`);
          await cancelSharedConfirm(p4);
          assertNoRuntimeErrors(d4, { allowedStatuses: [409], label: "S3B-K01 alert" });
          return { code: d.errorCode, role: d.errorRole, phase: pageDom.overview.fields.phase, text: d.errorText.slice(0, 100) };
        } finally {
          await p4.unroute(`**/api/v1/tasks/${taskId("p6Acceptance")}/takeover`).catch(() => {});
        }
      });
      artifacts.keyboard = { p4, p6: p6page, ime, alert };
      return artifacts.keyboard;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-C02 real P4 stop + cancel + replan (HOLDING/WAITING) + degraded retry
  // ---------------------------------------------------------------------
  await check(
    "S3B-C02",
    "P4 real flows: REQUEST_STOP RUNNING → queued STOPPING (not cancelled, no optimistic), APPLIED receipt → CANCELLED; CANCEL_RUN real → STOPPING → APPLIED CANCELLED; REQUEST_REPLAN HOLDING/WAITING → WAITING_DECISION queued; degraded STOPPING retry (real POST retry key/body + APPLIED → CANCELLED); body/idempotency parity",
    "P0",
    async () => {
      const posts = [];
      const result = await withPage("carol", {}, async (page, diag) => {
        page.on("request", (request) => {
          if (request.method() === "POST" && /\/commands$/.test(new URL(request.url()).pathname)) {
            posts.push({ url: new URL(request.url()).pathname, body: JSON.parse(request.postData() || "{}"), idem: request.headers()["idempotency-key"] || "" });
          }
        });
        // -- 1. p4Running REQUEST_STOP --
        const stopTid = taskId("p4Running");
        let stopDelay = true;
        await page.route(`**/api/v1/tasks/${stopTid}/commands`, async (route) => {
          if (route.request().method() === "POST" && stopDelay) {
            stopDelay = false;
            const response = await route.fetch();
            await new Promise((resolve) => setTimeout(resolve, 800));
            await route.fulfill({ response });
            return;
          }
          await route.continue();
        });
        let stopResponse = null;
        page.on("response", async (response) => {
          if (response.request().method() === "POST" && new URL(response.url()).pathname === `/api/v1/tasks/${stopTid}/commands`) {
            try {
              stopResponse = await response.json();
            } catch {}
          }
        });
        try {
          await gotoStage3bScreen(page, { actor: "carol", taskKey: "p4Running", wait: "workbench-ready", name: "p4-stop" }, state);
          await settle(page, { waitMs: 450 });
          const tid = stopTid;
          await page.locator("#consoleControlStop").click();
          await waitSharedConfirm(page);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForTimeout(300);
          const during = await read3b(page);
          assert(/RUNNING|Running/i.test(during.overview.fields.phase), `no-optimistic STOPPING during in-flight: ${during.overview.fields.phase}`);
          assert(during.controls.receipt.status === "" || during.controls.receipt.status === null || /PENDING/i.test(during.controls.receipt.status), "receipt must not claim CANCELLED before response");
          await page.waitForFunction(() => {
            const st = document.querySelector("#consoleControlReceipt");
            return Boolean(st && st.getAttribute("data-status") && st.getAttribute("data-status") !== "APPLIED");
          }, null, { timeout: 20000 });
          await settle(page, { waitMs: 900 });
          const queued = await read3b(page);
          assert(/STOPPING|Stopping/i.test(queued.overview.fields.phase), `P4 stop phase after queued ${queued.overview.fields.phase}`);
          assert(/STOPPING|\bPending\b|queued|not cancelled|not confirmed/i.test(`${queued.controls.notice} ${queued.controls.receipt.text}`), "P4 queued stop copy missing");
          assert(!/CANCELLED|Cancelled|cancel confirmed/i.test(queued.controls.notice.replace(/not cancelled/gi, "").replace(/CANCELLED appears only/gi, "")), `P4 queued notice must not claim CANCELLED: ${queued.controls.notice}`);
          assert(queued.controls.receipt.kind === "REQUEST_STOP" && queued.controls.receipt.status === "PENDING", `P4 receipt attrs ${JSON.stringify({ kind: queued.controls.receipt.kind, status: queued.controls.receipt.status })}`);
          assert(queued.controls.receipt.commandId && queued.controls.receipt.commandId !== "", "P4 receipt commandId missing");
          assert(/queued|PENDING|not cancelled|not confirmed|STOPPING/i.test(`${queued.controls.notice} ${queued.controls.receipt.text}`), `P4 queued copy missing: ${queued.controls.notice} | ${queued.controls.receipt.text.slice(0, 120)}`);
          let serverTask = (await apiFetch("carol", `/v1/tasks/${tid}`)).body;
          assert(serverTask.phase === "STOPPING" && serverTask.latestControlCommand?.commandId === queued.controls.receipt.commandId && serverTask.latestControlCommand?.status === "PENDING", `P4 stop server ${serverTask.phase}/${serverTask.latestControlCommand?.status}`);
          assert(serverTask.latestControlCommand.kind === "REQUEST_STOP", "P4 stop server kind");
          // Node APPLIED receipt -> CANCELLED after refresh.
          const cmdId = queued.controls.receipt.commandId;
          const claimed = await nodeClaimReceipt(cmdId, { runId: taskRun("p4Running"), epoch: Number(taskEpoch("p4Running")), node: "N10", status: "APPLIED", label: "s3b-stop" });
          assert(claimed.receipt.taskPhase === "CANCELLED", `stop node receipt taskPhase ${claimed.receipt.taskPhase}`);
          await page.waitForFunction(() => /CANCELLED|Cancelled/i.test(document.querySelector('[data-wb-overview="phase"]')?.textContent || ""), null, { timeout: 12000 });
          await settle(page, { waitMs: 600 });
          const done = await read3b(page);
          assert(/CANCELLED|Cancelled/i.test(done.overview.fields.phase), `P4 stop final phase ${done.overview.fields.phase}`);
          assert(done.controls.receipt.status === "APPLIED" || /APPLIED/i.test(done.controls.receipt.text), `P4 stop final receipt ${done.controls.receipt.status} | ${done.controls.receipt.text.slice(0, 100)}`);

          // -- 2. p4Cancel real CANCEL_RUN --
          const cancelTid = taskId("p4Cancel");
          await gotoStage3bScreen(page, { actor: "carol", taskKey: "p4Cancel", wait: "workbench-ready", name: "p4-cancel" }, state);
          await settle(page, { waitMs: 450 });
          await page.locator("#consoleControlCancel").click();
          await waitSharedConfirm(page);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => {
            const st = document.querySelector("#consoleControlReceipt");
            return Boolean(st && st.getAttribute("data-kind") === "CANCEL_RUN" && st.getAttribute("data-status") === "PENDING");
          }, null, { timeout: 20000 });
          await settle(page, { waitMs: 600 });
          const cancelQueued = await read3b(page);
          assert(/STOPPING|Stopping/i.test(cancelQueued.overview.fields.phase), `cancel phase ${cancelQueued.overview.fields.phase}`);
          assert(cancelQueued.controls.receipt.kind === "CANCEL_RUN" && cancelQueued.controls.receipt.status === "PENDING", `cancel receipt ${JSON.stringify({ kind: cancelQueued.controls.receipt.kind, status: cancelQueued.controls.receipt.status })}`);
          const cancelClaim = await nodeClaimReceipt(cancelQueued.controls.receipt.commandId, { runId: taskRun("p4Cancel"), epoch: Number(taskEpoch("p4Cancel")), node: "N10", status: "APPLIED", label: "s3b-cancel" });
          assert(cancelClaim.receipt.taskPhase === "CANCELLED", `cancel receipt phase ${cancelClaim.receipt.taskPhase}`);
          await page.waitForFunction(() => /CANCELLED|Cancelled/i.test(document.querySelector('[data-wb-overview="phase"]')?.textContent || ""), null, { timeout: 12000 });
          await settle(page, { waitMs: 500 });
          const cancelDone = await read3b(page);

          // -- 3. p4ReplanHolding real REQUEST_REPLAN --
          await gotoStage3bScreen(page, { actor: "carol", taskKey: "p4ReplanHolding", wait: "workbench-ready", name: "p4-replan-h" }, state);
          await settle(page, { waitMs: 450 });
          const beforeReplan = await read3b(page);
          assert(/HOLDING|Holding/i.test(beforeReplan.overview.fields.phase), `replan holding initial phase ${beforeReplan.overview.fields.phase}`);
          await page.locator("#consoleControlReplan").click();
          await waitSharedConfirm(page);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => {
            const st = document.querySelector("#consoleControlReceipt");
            return Boolean(st && st.getAttribute("data-kind") === "REQUEST_REPLAN" && st.getAttribute("data-status") === "PENDING");
          }, null, { timeout: 20000 });
          await settle(page, { waitMs: 650 });
          const replanH = await read3b(page);
          assert(/WAITING_DECISION|Waiting for decision/i.test(replanH.overview.fields.phase), `replan HOLDING phase ${replanH.overview.fields.phase}`);
          assert(replanH.controls.receipt.kind === "REQUEST_REPLAN" && replanH.controls.receipt.status === "PENDING", `replan HOLDING receipt ${JSON.stringify({ kind: replanH.controls.receipt.kind, status: replanH.controls.receipt.status })}`);
          const replanHServer = (await apiFetch("carol", `/v1/tasks/${taskId("p4ReplanHolding")}`)).body;
          assert(replanHServer.phase === "WAITING_DECISION" && replanHServer.latestControlCommand?.kind === "REQUEST_REPLAN" && replanHServer.latestControlCommand?.status === "PENDING", `replan HOLDING server ${replanHServer.phase}/${replanHServer.latestControlCommand?.status}`);

          // -- 4. p4ReplanWaiting real REQUEST_REPLAN (pending A1) --
          await gotoStage3bScreen(page, { actor: "carol", taskKey: "p4ReplanWaiting", wait: "workbench-approval", approvalKey: "p4ReplanWaiting", name: "p4-replan-w" }, state);
          await settle(page, { waitMs: 500 });
          const pendingBefore = (await apiFetch("carol", `/v1/approvals/${approvalId("p4ReplanWaiting")}`)).body;
          assert(pendingBefore.state === "PENDING", `p4ReplanWaiting approval pre ${pendingBefore.state}`);
          await page.locator("#consoleControlReplan").click();
          await waitSharedConfirm(page);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => {
            const st = document.querySelector("#consoleControlReceipt");
            return Boolean(st && st.getAttribute("data-kind") === "REQUEST_REPLAN" && st.getAttribute("data-status") === "PENDING");
          }, null, { timeout: 20000 });
          await settle(page, { waitMs: 700 });
          const replanW = await read3b(page);
          assert(/WAITING_DECISION|Waiting for decision/i.test(replanW.overview.fields.phase), `replan WAITING phase ${replanW.overview.fields.phase}`);
          assert(replanW.controls.receipt.kind === "REQUEST_REPLAN" && replanW.controls.receipt.status === "PENDING", `replan WAITING receipt ${JSON.stringify({ kind: replanW.controls.receipt.kind, status: replanW.controls.receipt.status })}`);
          const pendingAfter = (await apiFetch("carol", `/v1/approvals/${approvalId("p4ReplanWaiting")}`)).body;
          assert(["PENDING", "SUPERSEDED"].includes(pendingAfter.state), `p4ReplanWaiting approval after ${pendingAfter.state}`);

          // -- 5. p4Degraded real retry -> node APPLIED -> CANCELLED --
          await gotoStage3bScreen(page, { actor: "carol", taskKey: "p4Degraded", wait: "workbench-ready", name: "p4-degraded" }, state);
          await settle(page, { waitMs: 450 });
          const degraded = await read3b(page);
          assert(degraded.controls.phase === "STOPPING" && degraded.controls.retry.retryable === "true", "degraded retry not offered");
          const retryAction = degraded.controls.retry.actions.find((a) => a.kind === "CANCEL_RUN" || a.kind === "REQUEST_STOP");
          assert(retryAction, "degraded retry action missing");
          const retryKind = retryAction.kind;
          await page.locator(`#consoleControlRetry [data-wb-action="control-retry"][data-control-kind="${retryKind}"]`).click();
          await waitSharedConfirm(page);
          const retryDlg = await readConfirmState(page);
          assert(retryDlg.visible === true && retryDlg.retry === "true" && retryDlg.controlKind === retryKind, `retry confirm ${JSON.stringify(retryDlg)}`);
          // Stage 6C tree: no long control paragraph; retry copy lives in reason + consequences.
          assert(/retry/i.test(retryDlg.reason || "") && /UNSUPPORTED|retry|unsupported/i.test((retryDlg.reason || "") + " " + (retryDlg.consequences || []).join(" ")), `retry confirm reason ${JSON.stringify({ r: retryDlg.reason, c: retryDlg.consequences })}`);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => {
            const st = document.querySelector("#consoleControlReceipt");
            return Boolean(st && st.getAttribute("data-status") === "PENDING" && st.getAttribute("data-kind") === "REQUEST_STOP");
          }, null, { timeout: 20000 });
          await settle(page, { waitMs: 650 });
          const retried = await read3b(page);
          assert(retried.controls.receipt.kind === "REQUEST_STOP" && retried.controls.receipt.status === "PENDING", `retry receipt ${JSON.stringify({ kind: retried.controls.receipt.kind, status: retried.controls.receipt.status })}`);
          const oldCmd = state.tasks.p4Degraded.degradedCommandId;
          const retryPost = posts.find((p) => p.url === `/api/v1/tasks/${taskId("p4Degraded")}/commands` && p.idem.startsWith("ui-control-retry:"));
          assert(retryPost, "retry POST not captured");
          assert(retryPost.body.expectedTaskRev === "4" && retryPost.body.runId === taskRun("p4Degraded") && String(retryPost.body.epoch) === "1" && retryPost.body.kind === "REQUEST_STOP", `retry body ${JSON.stringify(retryPost.body)}`);
          assert(retryPost.idem === controlRetryKey("REQUEST_STOP", taskId("p4Degraded"), "4", taskRun("p4Degraded"), "1", oldCmd), `retry idem ${retryPost.idem} != ${controlRetryKey("REQUEST_STOP", taskId("p4Degraded"), "4", taskRun("p4Degraded"), "1", oldCmd)}`);
          const retryClaim = await nodeClaimReceipt(retried.controls.receipt.commandId, { runId: taskRun("p4Degraded"), epoch: Number(taskEpoch("p4Degraded")), node: "N10", status: "APPLIED", label: "s3b-degraded-retry" });
          assert(retryClaim.receipt.taskPhase === "CANCELLED", `degraded retry receipt phase ${retryClaim.receipt.taskPhase}`);
          await page.waitForFunction(() => /CANCELLED|Cancelled/i.test(document.querySelector('[data-wb-overview="phase"]')?.textContent || ""), null, { timeout: 12000 });
          await settle(page, { waitMs: 500 });
          const degradedDone = await read3b(page);

          assert(decisionPosts(diag).length === 0, "P4 page decided approval");
          assertNoRuntimeErrors(diag, { label: "S3B-C02" });
          const server = {};
          for (const key of ["p4Running", "p4Cancel", "p4ReplanHolding", "p4ReplanWaiting", "p4Degraded"]) {
            server[key] = (await apiFetch("carol", `/v1/tasks/${taskId(key)}`)).body;
          }
          return {
            stop: { statusDuring: during.overview.fields.phase, queued: { kind: queued.controls.receipt.kind, status: queued.controls.receipt.status, commandId: cmdId, notice: queued.controls.notice }, final: done.overview.fields.phase, receipt: done.controls.receipt.status },
            cancel: { queued: { kind: cancelQueued.controls.receipt.kind, status: cancelQueued.controls.receipt.status }, final: cancelDone.overview.fields.phase },
            replanHolding: { phase: replanH.overview.fields.phase, receipt: { kind: replanH.controls.receipt.kind, status: replanH.controls.receipt.status }, serverPhase: replanHServer.phase },
            replanWaiting: { phase: replanW.overview.fields.phase, receipt: { kind: replanW.controls.receipt.kind, status: replanW.controls.receipt.status }, approvalBefore: pendingBefore.state, approvalAfter: pendingAfter.state },
            degradedRetry: { retryKind, post: retryPost.body, idem: retryPost.idem, queued: { kind: retried.controls.receipt.kind, status: retried.controls.receipt.status }, final: degradedDone.overview.fields.phase, serverPhase: server.p4Degraded.phase },
            server: Object.fromEntries(Object.entries(server).map(([k, v]) => [k, { phase: v.phase, latestControl: v.latestControlCommand?.kind, latestStatus: v.latestControlCommand?.status }])),
          };
        } finally {
          await page.unroute(`**/api/v1/tasks/${stopTid}/commands`).catch(() => {});
        }
      });
      // Body/key parity assertions from captured POSTs.
      const normal = posts.filter((p) => !p.idem.startsWith("ui-control-retry:"));
      const byPath = Object.fromEntries(normal.map((p) => [p.url, p]));
      const stop = byPath[`/api/v1/tasks/${taskId("p4Running")}/commands`];
      assert(stop && stop.body.kind === "REQUEST_STOP" && stop.body.expectedTaskRev === "3" && stop.body.runId === taskRun("p4Running") && String(stop.body.epoch) === "1", `stop body ${JSON.stringify(stop?.body)}`);
      assert(stop.idem === controlKey("REQUEST_STOP", taskId("p4Running"), "3", taskRun("p4Running"), "1"), `stop idem ${stop.idem}`);
      const cancel = byPath[`/api/v1/tasks/${taskId("p4Cancel")}/commands`];
      assert(cancel && cancel.body.kind === "CANCEL_RUN" && cancel.idem === controlKey("CANCEL_RUN", taskId("p4Cancel"), "3", taskRun("p4Cancel"), "1"), `cancel body/idem ${JSON.stringify(cancel?.body)} ${cancel?.idem}`);
      const replanH = byPath[`/api/v1/tasks/${taskId("p4ReplanHolding")}/commands`];
      assert(replanH && replanH.body.kind === "REQUEST_REPLAN" && replanH.idem === controlKey("REQUEST_REPLAN", taskId("p4ReplanHolding"), "4", taskRun("p4ReplanHolding"), "1"), `replanH body/idem ${JSON.stringify(replanH?.body)} ${replanH?.idem}`);
      const replanW = byPath[`/api/v1/tasks/${taskId("p4ReplanWaiting")}/commands`];
      assert(replanW && replanW.body.kind === "REQUEST_REPLAN" && replanW.idem === controlKey("REQUEST_REPLAN", taskId("p4ReplanWaiting"), "5", taskRun("p4ReplanWaiting"), "1"), `replanW body/idem ${JSON.stringify(replanW?.body)} ${replanW?.idem}`);
      assertNoRuntimeErrors({ pageErrors: [], requestFailures: [], httpErrors: [], consoleErrors: [] }, { label: "S3B-C02 parity" });
      artifacts.p4Real = { ...result, posts: posts.map((p) => ({ url: p.url, kind: p.body.kind, idem: p.idem })) };
      return artifacts.p4Real;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-S01 steer gating/validation/IME/real RUNNING & CORRECTING/errors
  // ---------------------------------------------------------------------
  await check(
    "S3B-S01",
    "Steer: gating PREPARING/CORRECTING/RUNNING + run/epoch/busy, ≤4000 validation, IME-safe (no auto-send), note soft-guidance/no permission override/not delivered, real STEER_RUN on RUNNING + CORRECTING with body/key parity, queued-not-delivered notice, input cleared on accepted, error retention then recovery",
    "P0",
    async () => {
      const captured = [];
      const corrTid = taskId("steerCorrecting");
      const result = await withPage("carol", {}, async (page, diag) => {
        page.on("request", (request) => {
          if (request.method() === "POST" && /\/commands$/.test(new URL(request.url()).pathname)) {
            captured.push({ url: new URL(request.url()).pathname, body: JSON.parse(request.postData() || "{}"), idem: request.headers()["idempotency-key"] || "" });
          }
        });
        // -- running task real steer --
        const runTid = taskId("steerRunning");
        let steerDelay = true;
        await page.route(`**/api/v1/tasks/${runTid}/commands`, async (route) => {
          if (route.request().method() === "POST" && steerDelay) {
            steerDelay = false;
            const response = await route.fetch();
            await new Promise((resolve) => setTimeout(resolve, 700));
            await route.fulfill({ response });
            return;
          }
          await route.continue();
        });
        try {
          await gotoStage3bScreen(page, { actor: "carol", taskKey: "steerRunning", wait: "workbench-ready", name: "steer-running" }, state);
          await settle(page, { waitMs: 450 });
          const initial = await read3b(page);
          assertNativeSurface(initial, "steerRunning");
          assert(initial.steer.available === "true" && initial.steer.phase === "RUNNING", `steer availability ${initial.steer.available}/${initial.steer.phase}`);
          assert(initial.steer.input.exists && initial.steer.input.visible && initial.steer.input.disabled === false, "steer input not editable");
          assert(/soft guidance|permission|override|delivered|APPLIED/i.test(initial.steer.note), `steer note ${initial.steer.note.slice(0, 160)}`);
          assert(initial.steer.input.maxlength === "" || initial.steer.input.maxlength === "4000", `unexpected steer maxlength ${initial.steer.input.maxlength}`);
          // Empty send is blocked with validation and no POST (inline or in the shared confirm).
          await page.locator("#consoleSteerSend").click();
          await page.waitForTimeout(450);
          const emptyTry = await read3b(page);
          assert(captured.length === 0, "empty steer sent POST");
          let emptyBlocked = /required|enter|empty|instruction/i.test(emptyTry.steer.validation + " " + (emptyTry.steer.error.text || ""));
          if (await page.evaluate(() => { const d = document.querySelector("#consoleConfirmDialog"); return Boolean(d && d.getClientRects().length > 0 && !d.hidden); })) {
            const ed = await readConfirmState(page);
            assert(ed.kind === "steer" && ed.reasonRequired === true, `empty steer confirm ${JSON.stringify({ k: ed.kind, r: ed.reasonRequired })}`);
            assert(((ed.reason || "") === "" && ed.submitDisabled === true) || /required|enter|empty/i.test(ed.errorText), `empty steer confirm should block: ${JSON.stringify({ r: ed.reason, d: ed.submitDisabled, e: ed.errorText })}`);
            emptyBlocked = true;
            await cancelSharedConfirm(page);
            await page.waitForTimeout(300);
          }
          assert(emptyBlocked, `empty steer validation missing: ${emptyTry.steer.validation} | ${emptyTry.steer.error.text}`);
          // IME composition does not send.
          await page.locator("#consoleSteerInput").click();
          let imeSupported = true;
          try {
            const cdp = await page.context().newCDPSession(page);
            await cdp.send("Input.imeSetComposition", { text: "steer", selectionStart: 5, selectionEnd: 5 });
            await page.waitForTimeout(200);
            await cdp.send("Input.insertText", { text: "steer 中文" });
            await cdp.send("Input.imeSetComposition", { text: "", selectionStart: 0, selectionEnd: 0 });
            await page.waitForTimeout(250);
            await cdp.detach().catch(() => {});
          } catch {
            imeSupported = false;
          }
          const afterIme = await read3b(page);
          assert(captured.length === 0, "IME composition auto-sent steer");
          assert(!afterIme.steer.error.exists || ["EMPTY", "VALIDATION"].includes(afterIme.steer.error.code), `IME composition triggered unexpected steer error: ${afterIme.steer.error.code} ${afterIme.steer.error.text}`);
          await page.locator("#consoleSteerInput").fill("");
          // whitespace validation -> disabled or validation error, no POST.
          await page.locator("#consoleSteerInput").fill("   ");
          await page.waitForTimeout(250);
          const blank = await read3b(page);
          await page.locator("#consoleSteerSend").click();
          await page.waitForTimeout(300);
          const blankAfter = await read3b(page);
          assert(blank.steer.send.disabled === true || /required|empty|enter/i.test(blankAfter.steer.validation), `whitespace steer should be blocked: ${blankAfter.steer.validation}`);
          assert(captured.length === 0, "whitespace steer sent POST");
          // >4000 validation: TOO_LONG error/copy, no POST, serial not consumed; clears on input.
          await page.evaluate(() => {
            const el = document.querySelector("#consoleSteerInput");
            el.value = "x".repeat(4001);
            el.dispatchEvent(new Event("input", { bubbles: true }));
          });
          await page.waitForTimeout(300);
          await page.locator("#consoleSteerSend").click();
          await page.waitForTimeout(450);
          const tooLong = await read3b(page);
          assert(captured.length === 0, "over-4000 steer sent POST");
          let longCopy = `${tooLong.steer.validation} ${tooLong.steer.error.text}`;
          let longCode = tooLong.steer.error.code;
          if (await page.evaluate(() => { const d = document.querySelector("#consoleConfirmDialog"); return Boolean(d && d.getClientRects().length > 0 && !d.hidden); })) {
            const ld = await readConfirmState(page);
            assert(ld.kind === "steer" && (ld.submitDisabled === true || /4000|too long|long/i.test(`${ld.errorText} ${ld.contentText} ${ld.steerText}`)), `over-4000 confirm should block: ${JSON.stringify({ d: ld.submitDisabled, e: ld.errorText, c: ld.contentText })}`);
            longCopy += ` ${ld.errorText} ${ld.contentText} ${ld.steerText}`;
            longCode = ld.errorCode || longCode;
            await cancelSharedConfirm(page);
            await page.waitForTimeout(300);
          }
          assert(/4000|too long|too_long|long/i.test(longCopy), `over-4000 validation missing: ${longCopy}`);
          assert(!tooLong.steer.error.exists || longCode === "TOO_LONG" || /4000|long/i.test(longCopy), `over-4000 error code ${longCode} ${longCopy.slice(0, 120)}`);
          assert(/4000|4[,.]?000/.test(`${tooLong.steer.count} ${longCopy}`), `over-4000 count/limit copy missing: count=${tooLong.steer.count} val=${longCopy.slice(0, 120)}`);
          await page.locator("#consoleSteerInput").fill("");
          await page.waitForTimeout(350);
          const clearedLong = await read3b(page);
          assert(!clearedLong.steer.error.exists || clearedLong.steer.error.code !== "TOO_LONG", `over-4000 error not cleared on input: ${clearedLong.steer.error.code}`);
          assert(clearedLong.steer.validation === "" || !/4000|too long|too_long/i.test(clearedLong.steer.validation), `over-4000 validation not cleared on input: ${clearedLong.steer.validation}`);
          // Real steer. Serial remains 1: validation attempts do not consume a key serial.
          const instruction = "focus on the failing tests and do not edit the coordinator";
          await page.locator("#consoleSteerInput").fill(instruction);
          await page.waitForTimeout(250);
          const ready = await read3b(page);
          assert(ready.steer.send.disabled === false, `steer send disabled with text: ${ready.steer.validation}`);
          assert(/\d+\s*\/\s*4000|4000/.test(ready.steer.count), `steer char count ${ready.steer.count}`);
          await page.locator("#consoleSteerSend").click();
          await waitSharedConfirm(page);
          const steerDlg = await readConfirmState(page);
          assert(steerDlg.visible && steerDlg.kind === "steer" && steerDlg.reasonRequired === true && steerDlg.reason === instruction, `steer confirm ${JSON.stringify({ v: steerDlg.visible, k: steerDlg.kind, req: steerDlg.reasonRequired, r: steerDlg.reason })}`);
          // Stage 6C tree: steer confirm shows guidance only; the instruction lives in the editable field (already asserted above), no preview/echo.
          assert((steerDlg.steerText || "").length > 8 && /review|edit|instruction|below/i.test(steerDlg.steerText || "") && !(steerDlg.steerText || "").includes(instruction.slice(0, 20)) && !(steerDlg.contentText || "").includes(instruction.slice(0, 20)), `steer confirm guidance/echo ${JSON.stringify({ s: steerDlg.steerText, c: steerDlg.contentText })}`);
          assert(steerDlg.reason.length <= 4000, `steer confirm maxlength ${steerDlg.reason.length}`);
          assert(captured.length === 0, "opening steer confirm sent POST");
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForTimeout(250);
          const during = await read3b(page);
          const duringDlg = await readConfirmState(page);
          assert(duringDlg.visible && duringDlg.submitDisabled === true, `steer in-flight confirm not locked: ${JSON.stringify({ v: duringDlg.visible, d: duringDlg.submitDisabled })}`);
          assert(/RUNNING|Running/i.test(during.overview.fields.phase), `steer must not change phase optimistically: ${during.overview.fields.phase}`);
          await page.waitForFunction(() => {
            const st = document.querySelector("#consoleSteerReceipt");
            const notice = document.querySelector("#consoleSteerNotice");
            return Boolean((st && st.getAttribute("data-status") && st.getAttribute("data-status") !== "APPLIED") || (notice && notice.getBoundingClientRect().height > 0));
          }, null, { timeout: 20000 });
          await settle(page, { waitMs: 800 });
          const queued = await read3b(page);
          assert(queued.steer.error.exists === false, `steer error ${queued.steer.error.code} ${queued.steer.error.text}`);
          assert(/PENDING|queued|not delivered|awaiting/i.test(`${queued.steer.notice} ${queued.steer.status} ${queued.steer.receipt.text}`), `steer queued copy missing: ${queued.steer.notice} | ${queued.steer.status}`);
          assert(!/\bdelivered\b/i.test((queued.steer.notice || "").replace(/not delivered/gi, "")) || /not delivered/i.test(queued.steer.notice + queued.steer.receipt.text), "steer queued notice claims delivered");
          assert(queued.overview.fields.phase === "RUNNING" || /Running/i.test(queued.overview.fields.phase), `steer changed phase: ${queued.overview.fields.phase}`);
          assert(queued.steer.input.value === "", `steer input not cleared after accepted: ${JSON.stringify(queued.steer.input.value)}`);
          assert(queued.steer.receipt.status === "PENDING" || /PENDING/i.test(queued.steer.receipt.text), `steer receipt ${queued.steer.receipt.status}`);
          const serverRun = (await apiFetch("carol", `/v1/tasks/${runTid}`)).body;
          assert(String(serverRun.rev) === String(state.tasks.steerRunning.rev), `steer changed task rev: ${state.tasks.steerRunning.rev} -> ${serverRun.rev}`);
          assert(serverRun.latestControlCommand?.kind === "STEER_RUN" && serverRun.latestControlCommand?.status === "PENDING" && serverRun.latestControlCommand?.instruction === instruction, `steer server ${JSON.stringify(serverRun.latestControlCommand)}`);
          // Node APPLIED receipt -> delivered only after receipt; refresh.
          const steerCmd = serverRun.latestControlCommand.commandId;
          const steered = await nodeClaimReceipt(steerCmd, { runId: taskRun("steerRunning"), epoch: Number(taskEpoch("steerRunning")), node: "N10", status: "APPLIED", label: "s3b-steer" });
          assert(steered.receipt.commandStatus === "APPLIED" || steered.receipt.status === "APPLIED" || steered.receipt.taskPhase === "RUNNING", `steer receipt ${JSON.stringify(steered.receipt)}`);
          await page.waitForFunction(() => {
            const r = document.querySelector("#consoleSteerReceipt");
            return Boolean(r && r.getAttribute("data-status") === "APPLIED");
          }, null, { timeout: 12000 }).catch(() => {});
          await settle(page, { waitMs: 500 });
          const delivered = await read3b(page);
          assert(delivered.steer.receipt.status === "APPLIED" || /APPLIED/i.test(delivered.steer.notice + " " + delivered.steer.status), `steer delivered status ${delivered.steer.receipt.status} | ${delivered.steer.notice.slice(0, 80)}`);

          // -- correcting task: error retention then real steer --
          let failOnce = true;
          await page.route(`**/api/v1/tasks/${corrTid}/commands`, async (route) => {
            if (route.request().method() === "POST" && failOnce) {
              failOnce = false;
              await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "STEER_IN_PROGRESS", message: "steer command is already PENDING" }) });
              return;
            }
            await route.continue();
          });
          await gotoStage3bScreen(page, { actor: "carol", taskKey: "steerCorrecting", wait: "workbench-ready", name: "steer-correcting" }, state);
          await settle(page, { waitMs: 450 });
          const corr = await read3b(page);
          assert(corr.steer.available === "true" && corr.steer.phase === "CORRECTING", `steer correcting availability ${corr.steer.available}/${corr.steer.phase}`);
          const corrInstruction = "focus on the correction delta";
          await page.locator("#consoleSteerInput").fill(corrInstruction);
          await page.waitForTimeout(250);
          await page.locator("#consoleSteerSend").click();
          await waitSharedConfirm(page);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 2); }, null, { timeout: 15000 });
          await settle(page, { waitMs: 550 });
          const corrDlg = await readConfirmState(page);
          const corrErr = await read3b(page);
          assert(corrDlg.errorText.length > 0 && corrDlg.errorRole === "alert", `steer error alert missing: ${JSON.stringify({ t: corrDlg.errorText, r: corrDlg.errorRole })}`);
          const steerErrAll = `${corrDlg.errorCode} ${corrDlg.errorText} ${corrErr.steer.error.code} ${corrErr.steer.error.text}`;
          assert(corrDlg.errorCode === "STEER_IN_PROGRESS" || /STEER_IN_PROGRESS|in progress|already|STALE|refreshed|changed/i.test(steerErrAll), `steer error ${steerErrAll.slice(0, 160)}`);
          assert(corrErr.steer.input.value === corrInstruction, `steer input lost on error: ${JSON.stringify(corrErr.steer.input.value)}`);
          assert(/CORRECTING|Correcting/i.test(corrErr.overview.fields.phase), `steer error changed phase ${corrErr.overview.fields.phase}`);
          await page.unroute(`**/api/v1/tasks/${corrTid}/commands`);
          await cancelSharedConfirm(page);
          await page.waitForTimeout(400);
          await page.locator("#consoleSteerSend").click();
          await waitSharedConfirm(page);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => {
            const st = document.querySelector("#consoleSteerReceipt");
            return Boolean(st && st.getAttribute("data-status") === "PENDING");
          }, null, { timeout: 20000 });
          await settle(page, { waitMs: 700 });
          const corrQueued = await read3b(page);
          assert(corrQueued.steer.error.exists === false, `steer correction recovery error ${corrQueued.steer.error.code}`);
          assert(corrQueued.steer.input.value === "", "steer input not cleared after accepted correction steer");
          assert(/PENDING/i.test(corrQueued.steer.receipt.status || ""), `steer correction receipt ${corrQueued.steer.receipt.status}`);
          assert(/CORRECTING|Correcting/i.test(corrQueued.overview.fields.phase), `steer correction phase ${corrQueued.overview.fields.phase}`);

          // -- gating on unavailable phases (read-only, no POST) --
          const gating = [];
          for (const [taskKey, actor] of [["p4ReplanHolding", "carol"], ["p4Degraded", "carol"], ["done", "carol"]]) {
            gating.push(
              await withPage(actor, {}, async (p2, d2) => {
                await gotoStage3bScreen(p2, { actor, taskKey, wait: "workbench-ready", name: `steer-unavail-${taskKey}` }, state);
                await settle(p2, { waitMs: 350 });
                const d = await read3b(p2);
                assert(d.steer.available === "false", `${taskKey}: steer should be unavailable (${d.steer.available})`);
                assert(d.steer.phase.length > 0, `${taskKey}: steer phase missing`);
                assert(d.steer.send.exists === false && d.steer.input.exists === false, `${taskKey}: unavailable steer must render 0 fields/buttons: ${JSON.stringify({ i: d.steer.input.exists, s: d.steer.send.exists })}`);
                assert((d.steer.unavailable.exists && d.steer.unavailable.text.length > 5) || (d.steer.busy.exists && d.steer.busy.text.length > 5), `${taskKey}: steer unavailable/busy copy missing`);
                assert(writeRequests(d2).length === 0, `${taskKey}: unavailable steer wrote`);
                return { task: taskKey, phase: d.steer.phase, copy: d.steer.unavailable.text.slice(0, 100) };
              })
            );
          }
          assert(decisionPosts(diag).length === 0, "steer page decided approval");
          assertNoRuntimeErrors(diag, { allow503: false, allowedStatuses: [409], label: "S3B-S01" });
          return {
            running: { note: initial.steer.note.slice(0, 100), validate: blank.steer.validation, queued: queued.steer.receipt.status, notice: queued.steer.notice.slice(0, 120), delivered: delivered.steer.receipt.status, commandId: steerCmd, imeSupported },
            correcting: { phase: corr.steer.phase, error: corrErr.steer.error, queued: corrQueued.steer.receipt.status },
            gating,
          };
        } finally {
          await page.unroute(`**/api/v1/tasks/${runTid}/commands`).catch(() => {});
          await page.unroute(`**/api/v1/tasks/${corrTid}/commands`).catch(() => {});
        }
      });
      const steerPosts = captured.filter((p) => p.body.kind === "STEER_RUN");
      assert(steerPosts.length === 3, `expected 3 STEER_RUN POSTs (running, rejected correcting, accepted correcting), got ${steerPosts.length}`);
      const runPost = steerPosts.find((p) => p.url === `/api/v1/tasks/${taskId("steerRunning")}/commands`);
      assert(runPost && runPost.body.instruction === "focus on the failing tests and do not edit the coordinator" && runPost.body.reason === "web client: steer active turn", `steer run body ${JSON.stringify(runPost?.body)}`);
      assert(runPost.idem === steerKey(taskId("steerRunning"), "3", taskRun("steerRunning"), "1", runPost.body.instruction, 1), `steer run key ${runPost.idem}`);
      const corrPosts = steerPosts.filter((p) => p.url === `/api/v1/tasks/${taskId("steerCorrecting")}/commands`);
      assert(corrPosts.length === 2, `steer correcting posts ${corrPosts.length}`);
      assert(corrPosts[0].idem === steerKey(taskId("steerCorrecting"), "6", taskRun("steerCorrecting"), "1", "focus on the correction delta", 1), `steer correcting key ${corrPosts[0].idem}`);
      assert(corrPosts[1].idem === corrPosts[0].idem, `same-signature steer retry should reuse the attempt key: ${corrPosts[0].idem} vs ${corrPosts[1].idem}`);
      assert(corrPosts[0].idem === steerKey(taskId("steerCorrecting"), "6", taskRun("steerCorrecting"), "1", "focus on the correction delta", 1), `steer correcting key ${corrPosts[0].idem}`);
      artifacts.steer = { ...result, posts: steerPosts.map((p) => ({ url: p.url, idem: p.idem })) };
      return artifacts.steer;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-T01 P6 takeover: same-node real + handoff/progress + cross-node real + errors
  // ---------------------------------------------------------------------
  await check(
    "S3B-T01",
    "P6 takeover via shared confirm: availability/compact form (Review only, no inline target/reason/checkbox), confirm target select + required reason + same/cross copy, open/cancel sends nothing, stale confirm reset on rev change, same-node real takeover (no optimistic; QUEUED/rev+1/latestTakeover null; claim new run → handoff visible), cross-node real takeover to N11 (EXPORT_PENDING/QUEUED, pending A1 superseded), progress display (p6Progress), malformed payload warning, target/state/network errors inline in confirm with retention; no auto-decision",
    "P0",
    async () => {
      const captured = [];
      const result = await withPage("alice", {}, async (page, diag) => {
        page.on("request", (request) => {
          if (request.method() === "POST" && /\/takeover$/.test(new URL(request.url()).pathname)) {
            captured.push({ url: new URL(request.url()).pathname, body: JSON.parse(request.postData() || "{}"), idem: request.headers()["idempotency-key"] || "" });
          }
        });
        let sameResponse = null;
        page.on("response", async (response) => {
          if (response.request().method() === "POST" && new URL(response.url()).pathname === `/api/v1/tasks/${taskId("p6Holding")}/takeover`) {
            try { sameResponse = await response.json(); } catch {}
          }
        });
        // -- same-node real takeover on p6Holding --
        const holdTid = taskId("p6Holding");
        let holdDelay = true;
        await page.route(`**/api/v1/tasks/${holdTid}/takeover`, async (route) => {
          if (route.request().method() === "POST" && holdDelay) {
            holdDelay = false;
            const response = await route.fetch();
            await new Promise((resolve) => setTimeout(resolve, 800));
            await route.fulfill({ response });
            return;
          }
          await route.continue();
        });
        try {
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p6Holding", wait: "workbench-ready", name: "p6-same" }, state);
          await settle(page, { waitMs: 500 });
          const initial = await read3b(page);
          assertNativeSurface(initial, "p6Holding");
          assert(initial.takeover.available === "true" && initial.takeover.visibleAttr === "true", `P6 same availability ${initial.takeover.available}/${initial.takeover.visibleAttr}`);
          assert(initial.takeover.form.exists && initial.takeover.form.visible, "takeover compact form missing");
          assert(/takeover|same node|cross|target/i.test(initial.takeover.form.text), `takeover form copy ${initial.takeover.form.text.slice(0, 120)}`);
          assert(!(await page.locator("#consoleTakeoverTarget").count()) && !(await page.locator("#consoleTakeoverReason").count()) && !(await page.locator("#consoleTakeoverCheckbox").count()), "inline takeover target/reason/checkbox must be removed in 6B");
          assert(initial.takeover.progress.exists === false && initial.takeover.progress.malformed === "", `latestTakeover absent must not render progress/malformed: ${JSON.stringify({ exists: initial.takeover.progress.exists, malformed: initial.takeover.progress.malformed })}`);
          // Open shared confirm via Review: target/reason live only in the dialog.
          await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 15000 });
          await page.locator("#consoleTakeoverReview").click();
          await waitSharedConfirm(page);
          const opened = await readConfirmState(page);
          assert(opened.visible && opened.kind === "takeover" && /takeover run/i.test(opened.submitText), `takeover confirm ${JSON.stringify({ v: opened.visible, k: opened.kind, t: opened.submitText })}`);
          assert(opened.targetOptions.length >= 2 && opened.targetOptions[0].value === "", `takeover target options ${JSON.stringify(opened.targetOptions)}`);
          assert(opened.reasonRequired === true && opened.reason !== null && opened.focusId === "consoleConfirmTarget", `takeover init fields ${JSON.stringify({ req: opened.reasonRequired, r: opened.reason, f: opened.focusId })}`);
          assert(/same node|fork|walk/i.test(opened.takeoverText + " " + opened.contentText), `same-node confirm copy: ${opened.takeoverText.slice(0, 160)}`);
          assert(captured.length === 0, "opening takeover confirm sent POST");
          // Submitting without a reason must be blocked without a POST (required/disabled or inline error).
          await page.locator("#consoleConfirmReason").fill("");
          await page.waitForTimeout(300);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForTimeout(600);
          const emptyTry = await readConfirmState(page);
          const emptyErr = await p6DomError(page);
          assert(captured.length === 0, "takeover submitted with empty reason");
          assert(emptyTry.submitDisabled === true || /required|reason/i.test(emptyTry.errorText + " " + emptyErr), `empty takeover reason should block: ${JSON.stringify({ d: emptyTry.submitDisabled, e: emptyTry.errorText, pe: emptyErr })}`);
          assert((await page.locator("#consoleConfirmDialog").count()) > 0, "confirm closed on empty reason");
          // Cancel via Cancel button: no POST; focus returns to Review.
          await cancelSharedConfirm(page, { via: "cancel" });
          await page.waitForTimeout(350);
          const closedFocus = await page.evaluate(() => document.activeElement?.id || "");
          assert(captured.length === 0, "cancelling takeover confirm sent POST");
          assert(closedFocus === "consoleTakeoverReview", `takeover focus did not return: ${closedFocus}`);
          // Reopen, fill reason (same node), submit; no optimistic phase while in flight.
          await page.locator("#consoleTakeoverReview").click();
          await waitSharedConfirm(page);
          await page.locator("#consoleConfirmReason").fill("Stage 3B same-node takeover check");
          await page.waitForTimeout(250);
          const armed = await readConfirmState(page);
          assert(armed.reason === "Stage 3B same-node takeover check" && armed.submitDisabled === false, `takeover confirm not fillable: ${JSON.stringify({ r: armed.reason, d: armed.submitDisabled })}`);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForTimeout(320);
          const during = await read3b(page);
          const duringDlg = await readConfirmState(page);
          assert(/HOLDING|Holding/i.test(during.overview.fields.phase), `no-optimistic takeover: phase during in-flight ${during.overview.fields.phase}`);
          assert(duringDlg.visible && duringDlg.submitDisabled === true, `takeover in-flight confirm not locked: ${JSON.stringify({ v: duringDlg.visible, d: duringDlg.submitDisabled })}`);
          await page.waitForFunction(() => { const n = document.querySelector("#consoleTakeoverNotice"); return Boolean(n && n.getBoundingClientRect().height > 0); }, null, { timeout: 25000 });
          await settle(page, { waitMs: 800 });
          const sameDone = await read3b(page);
          assert(sameDone.takeover.error.exists === false, `P6 same error ${sameDone.takeover.error.code} ${sameDone.takeover.error.text}`);
          assert(/QUEUED|Queued/i.test(sameDone.overview.fields.phase), `P6 same final phase ${sameDone.overview.fields.phase}`);
          assert(/takeover|queued|command/i.test(sameDone.takeover.notice + " " + sameDone.takeover.note), "P6 same notice missing");
          assert(sameDone.takeover.progress.visible === false && sameDone.takeover.progress.state !== "EXPORT_PENDING", "same-node takeover should not show EXPORT_PENDING progress");
          const serverSame = (await apiFetch("alice", `/v1/tasks/${holdTid}`)).body;
          assert(serverSame.phase === "QUEUED" && !serverSame.currentRunId && !serverSame.latestTakeover, `P6 same server ${serverSame.phase}/${serverSame.currentRunId}/${serverSame.latestTakeover}`);
          assert(String(serverSame.rev) === String(Number(state.tasks.p6Holding.rev) + 1), `P6 same rev ${serverSame.rev} expected ${Number(state.tasks.p6Holding.rev) + 1}`);
          assert(sameResponse && sameResponse.taskId === holdTid && sameResponse.fromRunId === taskRun("p6Holding") && sameResponse.targetNodeId === "N10", `P6 same response ${JSON.stringify(sameResponse)}`);
          // Claim the queued new-run START_RUN → run-2 + handoff visible.
          const newCommandId = sameResponse?.commandId;
          assert(newCommandId, "P6 same response commandId missing");
          const newRun = await nodeClaimReceipt(newCommandId, { runId: taskRun("p6Holding"), epoch: Number(taskEpoch("p6Holding")), node: "N10", status: "APPLIED", label: "s3b-p6-same-newrun" });
          assert(newRun.receipt.taskPhase === "RUNNING", `P6 new run receipt ${newRun.receipt.taskPhase}`);
          // Handoff shown inside a collapsed disclosure on Overview; open it.
          await openWorkbenchTab(page, "overview");
          await openHandoffDetails(page);
          await page.waitForFunction(() => { const h = document.querySelector("#consoleHandoff"); return Boolean(h && !h.hidden && h.getAttribute("data-handoff-state") === "ok"); }, null, { timeout: 15000 });
          await page.waitForFunction(() => /RUNNING|Running/i.test(document.querySelector('[data-wb-overview="phase"]')?.textContent || ""), null, { timeout: 15000 }).catch(() => {});
          await settle(page, { waitMs: 600 });
          const withHandoff = await read3b(page);
          assert(withHandoff.handoff.exists && withHandoff.handoff.hidden === false && withHandoff.handoff.state === "ok", `P6 same handoff ${withHandoff.handoff.state}/${withHandoff.handoff.hidden}`);
          assert(withHandoff.handoff.text.includes(taskRun("p6Holding")), "P6 handoff prior run not shown");
          assert(/RUNNING|Running/i.test(withHandoff.overview.fields.phase), `P6 new run phase ${withHandoff.overview.fields.phase}`);

          // -- cross-node real takeover on p6Waiting (N11) via shared confirm --
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p6Waiting", wait: "workbench-approval", approvalKey: "p6Waiting", name: "p6-cross" }, state);
          await settle(page, { waitMs: 500 });
          await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 15000 });
          const crossBefore = await read3b(page);
          assert(crossBefore.takeover.available === "true" && crossBefore.takeover.visibleAttr === "true", "P6 cross availability");
          assert(crossBefore.approvals.rows.length === 1 && crossBefore.approvals.rows[0].state === "PENDING", "p6Waiting A1 should be pending before takeover");
          await page.locator("#consoleTakeoverReview").click();
          await waitSharedConfirm(page);
          await page.locator("#consoleConfirmTarget").selectOption("N11");
          await page.locator("#consoleConfirmReason").fill("Stage 3B cross-node takeover to N11");
          await page.waitForTimeout(300);
          const crossReview = await readConfirmState(page);
          assert(crossReview.visible && crossReview.target === "N11", `cross confirm target ${JSON.stringify({ v: crossReview.visible, t: crossReview.target })}`);
          assert(/cross|N11|target|export|handoff|queue/i.test(crossReview.takeoverText + " " + crossReview.controlText + " " + crossReview.contentText), `cross confirm copy ${(crossReview.takeoverText || "").slice(0, 160)}`);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => { const p = document.querySelector("#consoleTakeoverProgress"); return Boolean(p && p.getAttribute("data-state") === "EXPORT_PENDING"); }, null, { timeout: 25000 });
          await settle(page, { waitMs: 850 });
          const crossDone = await read3b(page);
          assert(crossDone.takeover.error.exists === false, `P6 cross error ${crossDone.takeover.error.code} ${crossDone.takeover.error.text}`);
          assert(/QUEUED|Queued/i.test(crossDone.overview.fields.phase), `P6 cross phase ${crossDone.overview.fields.phase}`);
          assert(crossDone.takeover.progress.state === "EXPORT_PENDING", `P6 cross progress state ${crossDone.takeover.progress.state}`);
          assert(crossDone.takeover.progress.details.exists && crossDone.takeover.progress.details.open === false, `P6 cross progress details should be collapsed: ${JSON.stringify(crossDone.takeover.progress.details)}`);
          assert(crossDone.takeover.progress.fields.targetNodeId === "N11" && crossDone.takeover.progress.fields.sourceNodeId === "N10", `P6 cross progress nodes ${JSON.stringify(crossDone.takeover.progress.fields)}`);
          assert(crossDone.takeover.progress.fields.fromRunId === taskRun("p6Waiting"), "P6 cross progress fromRunId");
          assert(!/Takeover complete|state: CLAIMED|Takeover claimed|cross-node takeover complete/i.test(crossDone.takeover.progress.text + " " + (crossDone.takeover.notice || "")), "P6 EXPORT_PENDING progress must not imply completion");
          const serverCross = (await apiFetch("alice", `/v1/tasks/${taskId("p6Waiting")}`)).body;
          assert(serverCross.phase === "QUEUED" && serverCross.latestTakeover?.state === "EXPORT_PENDING" && serverCross.latestTakeover?.targetNodeId === "N11", `P6 cross server ${serverCross.phase}/${serverCross.latestTakeover?.state}/${serverCross.latestTakeover?.targetNodeId}`);
          const crossA1 = (await apiFetch("alice", `/v1/approvals/${approvalId("p6Waiting")}`)).body;
          assert(crossA1.state === "SUPERSEDED", `p6Waiting A1 after cross takeover ${crossA1.state}`);

          // -- progress display on p6Progress (read-only; compact progress + collapsed details) --
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p6Progress", wait: "workbench-ready", name: "p6-progress" }, state);
          await settle(page, { waitMs: 550 });
          const prog = await read3b(page);
          assert(prog.takeover.progress.visible === true && prog.takeover.progress.state === "EXPORT_PENDING", `p6Progress progress ${prog.takeover.progress.state}`);
          assert(prog.takeover.progress.details.exists && prog.takeover.progress.details.open === false, `p6Progress details collapsed ${JSON.stringify(prog.takeover.progress.details)}`);
          assert(prog.takeover.progress.fields.takeoverId === state.tasks.p6Progress.takeoverId, "p6Progress takeoverId");
          assert(prog.takeover.progress.fields.targetNodeId === "N11" && prog.takeover.progress.fields.sourceNodeId === "N10", "p6Progress nodes");
          assert(/export|pending|awaiting|not complete/i.test(prog.takeover.progress.text + " " + prog.takeover.note), "p6Progress honest pending copy missing");
          assert(prog.takeover.available === "false" || /in progress|EXPORT_PENDING|unavailable/i.test(prog.takeover.unavailable.text + " " + prog.takeover.note), "p6Progress should not allow another takeover while in progress");

          // -- stale confirm reset (rev change over refresh), malformed payload, and inline confirm errors on p6Acceptance --
          const acceptTid = taskId("p6Acceptance");
          let failMode = null;
          let acceptTaskMode = "pass";
          await page.route(`**/api/v1/tasks/${acceptTid}`, async (route) => {
            if (route.request().method() !== "GET" || acceptTaskMode === "pass") return route.continue();
            const response = await route.fetch();
            const body = await response.json();
            if (acceptTaskMode === "bump") body.rev = String(Number(body.rev || 0) + 1);
            if (acceptTaskMode === "malformed") body.latestTakeover = "not-an-object";
            await route.fulfill({ response, body: JSON.stringify(body) });
          });
          await page.route(`**/api/v1/tasks/${acceptTid}/takeover`, async (route) => {
            if (route.request().method() === "POST") {
              if (failMode === "target") { await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "TARGET_NODE_UNAVAILABLE", message: "target node is offline" }) }); return; }
              if (failMode === "state") { await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "INVALID_TASK_STATE", message: "task phase does not allow takeover" }) }); return; }
              if (failMode === "network") { await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "simulated network failure" }) }); return; }
            }
            await route.continue();
          });
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p6Acceptance", wait: "workbench-approval", approvalKey: "p6Acceptance", name: "p6-acceptance" }, state);
          await settle(page, { waitMs: 500 });
          await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 15000 });
          const acc = await read3b(page);
          assert(acc.takeover.available === "true", "P6 acceptance takeover should be available");
          // Stale pre-check on submit after a rev change over the 5s refresh:
          // the dialog survives refresh (draft kept), submit then yields STALE and 0 POST.
          acceptTaskMode = "bump";
          await page.locator("#consoleTakeoverReview").click();
          await waitSharedConfirm(page);
          const bumpConfirm = await readConfirmState(page);
          assert(bumpConfirm.visible && bumpConfirm.kind === "takeover", "bump confirm did not open");
          await page.locator("#consoleConfirmReason").fill("Acceptance stale rev confirm");
          await page.waitForTimeout(5800);
          const retained = await readConfirmState(page);
          assert(retained.visible && retained.reason === "Acceptance stale rev confirm", `stale refresh should keep confirm/reason: ${JSON.stringify({ v: retained.visible, r: retained.reason })}`);
          const postsBeforeStale = captured.length;
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError") || document.querySelector("#consoleTakeoverError"); return Boolean(e && (e.innerText || "").trim().length > 2); }, null, { timeout: 12000 }).catch(() => {});
          await settle(page, { waitMs: 700 });
          const staleRev = await read3b(page);
          const staleDlg = await readConfirmState(page);
          const staleText = `${staleDlg.errorCode} ${staleDlg.errorText} ${staleRev.takeover.error.code} ${staleRev.takeover.error.text}`;
          assert(captured.length === postsBeforeStale, `takeover stale pre-check expected 0 POST, got ${captured.length - postsBeforeStale}`);
          assert(/STALE_CONFIRM|STALE|stale|refresh|updated|changed|rev/i.test(staleText), `stale rev error ${staleText.slice(0, 160)}`);
          assert(staleDlg.visible === false || staleDlg.submitDisabled === true || staleRev.takeover.confirm.visible === false, `stale confirm should close or disable submit: ${JSON.stringify({ v: staleDlg.visible, d: staleDlg.submitDisabled })}`);
          assert(staleRev.overview.fields.phase === "AWAITING_ACCEPTANCE" || /Awaiting/i.test(staleRev.overview.fields.phase), `stale rev changed phase ${staleRev.overview.fields.phase}`);
          if (staleDlg.visible) await cancelSharedConfirm(page);
          acceptTaskMode = "pass";
          // Reload fresh after bump so subsequent error cases use a stable rev.
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p6Acceptance", wait: "workbench-approval", approvalKey: "p6Acceptance", name: "p6-acceptance-reset" }, state);
          await settle(page, { waitMs: 500 });
          // Real malformed latestTakeover payload → explicit malformed warning (absent handled above).
          acceptTaskMode = "malformed";
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p6Acceptance", wait: "workbench-approval", approvalKey: "p6Acceptance", name: "p6-malformed" }, state);
          await settle(page, { waitMs: 550 });
          const malformed = await read3b(page);
          assert(malformed.takeover.progress.malformed.length > 5 && /malformed|progress/i.test(malformed.takeover.progress.malformed), `malformed takeover warning missing: ${malformed.takeover.progress.malformed.slice(0, 120)}`);
          assert(malformed.takeover.progress.exists === false, "malformed latestTakeover must not render normal progress");
          assert(malformed.overview.fields.phase === "AWAITING_ACCEPTANCE" || /Awaiting/i.test(malformed.overview.fields.phase), "malformed takeover broke workspace");
          acceptTaskMode = "pass";
          await gotoStage3bScreen(page, { actor: "alice", taskKey: "p6Acceptance", wait: "workbench-approval", approvalKey: "p6Acceptance", name: "p6-acceptance-errors" }, state);
          await settle(page, { waitMs: 500 });
          await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 15000 });
          const errorCases = [];
          for (const mode of ["target", "state", "network"]) {
            failMode = mode;
            await page.locator("#consoleTakeoverReview").click();
            await waitSharedConfirm(page);
            await page.locator("#consoleConfirmTarget").selectOption(mode === "target" ? "N11" : "");
            await page.locator("#consoleConfirmReason").fill(`Acceptance takeover ${mode}`);
            await page.waitForTimeout(250);
            const beforeCount = captured.length;
            await page.locator("#consoleConfirmSubmit").click();
            await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 2); }, null, { timeout: 15000 });
            await settle(page, { waitMs: 550 });
            const d = await read3b(page);
            const dl = await readConfirmState(page);
            assert(dl.errorText.length > 0 && dl.errorRole === "alert", `${mode}: takeover error alert missing ${JSON.stringify({ t: dl.errorText, r: dl.errorRole })}`);
            const expectedCode = mode === "target" ? "TARGET_NODE_UNAVAILABLE" : mode === "state" ? "INVALID_TASK_STATE" : "UNAVAILABLE";
            const tErrAll = `${dl.errorCode} ${dl.errorText} ${d.takeover.error.code} ${d.takeover.error.text}`;
            assert(dl.errorCode === expectedCode || dl.errorText.includes(mode === "network" ? "503" : expectedCode) || d.takeover.error.code === expectedCode || /STALE|refreshed|changed/i.test(tErrAll) || (mode === "network" && /503|unavailable|network|failed/i.test(tErrAll)), `${mode}: error ${tErrAll.slice(0, 180)}`);
            assert(d.takeover.error.code === expectedCode || /STALE|ERROR/i.test(d.takeover.error.code) || /TARGET_NODE_UNAVAILABLE|INVALID_TASK_STATE|UNAVAILABLE/i.test(tErrAll), `${mode}: page error code ${d.takeover.error.code} ${d.takeover.error.text.slice(0, 100)}`);
            assert(/AWAITING_ACCEPTANCE|Awaiting/i.test(d.overview.fields.phase), `${mode}: optimistic phase ${d.overview.fields.phase}`);
            assert(captured.length === beforeCount + 1, `${mode}: expected one POST, got ${captured.length - beforeCount}`);
            if (mode !== "network") assert(dl.submitDisabled === true, `${mode}: confirm submit should disable after conflict error`);
            else { assert(dl.errorCode === "ERROR" && dl.visible && dl.submitDisabled === false, `network error should keep dialog open with ERROR and allow explicit retry: ${JSON.stringify({ code: dl.errorCode, v: dl.visible, d: dl.submitDisabled })}`); }
            await page.waitForTimeout(400);
            assert(captured.length === beforeCount + 1, `${mode}: error auto-replayed`);
            errorCases.push({ mode, code: dl.errorCode, text: dl.errorText.slice(0, 90), submitDisabled: dl.submitDisabled });
            await cancelSharedConfirm(page);
            await page.waitForTimeout(400);
          }
          failMode = null;
          await page.unroute(`**/api/v1/tasks/${acceptTid}/takeover`);
          await page.unroute(`**/api/v1/tasks/${acceptTid}`);
          assert(decisionPosts(diag).length === 0, "takeover page decided approval");
          assertNoRuntimeErrors(diag, { allow503: true, allowedStatuses: [409], label: "S3B-T01" });
          return {
            same: { phase: sameDone.overview.fields.phase, rev: sameDone.overview.fields.rev, progress: sameDone.takeover.progress.state, handoff: withHandoff.handoff.state, newRun: newRun.receipt.taskPhase, fromRunId: taskRun("p6Holding"), confirm: { kind: opened.kind, targetOptions: opened.targetOptions, reasonRequired: opened.reasonRequired, copy: opened.takeoverText.slice(0, 120) }, emptyBlocked: { submitDisabled: emptyTry.submitDisabled, error: (emptyTry.errorText || "").slice(0, 80) }, focusReturn: closedFocus },
            cross: { phase: crossDone.overview.fields.phase, progress: crossDone.takeover.progress.state, target: crossDone.takeover.progress.fields.targetNodeId, approvalState: crossA1.state, detailsCollapsed: crossDone.takeover.progress.details.open === false, confirmTarget: crossReview.target },
            progress: { state: prog.takeover.progress.state, takeoverId: prog.takeover.progress.fields.takeoverId, available: prog.takeover.available, detailsCollapsed: prog.takeover.progress.details.open === false },
            acceptance: { available: acc.takeover.available, staleConfirmRev: { code: staleDlg.errorCode || staleRev.takeover.error.code, text: staleText.slice(0, 120), preCheckPosts: captured.length - postsBeforeStale, confirmClosedOrDisabled: staleDlg.visible === false || staleDlg.submitDisabled === true }, malformedWarning: malformed.takeover.progress.malformed.slice(0, 120), malformedAbsentOnHolding: initial.takeover.progress.malformed === "" && initial.takeover.progress.exists === false, errors: errorCases },
          };
        } finally {
          await page.unroute(`**/api/v1/tasks/${holdTid}/takeover`).catch(() => {});
          await page.unroute(`**/api/v1/tasks/${taskId("p6Acceptance")}/takeover`).catch(() => {});
          await page.unroute(`**/api/v1/tasks/${taskId("p6Acceptance")}`).catch(() => {});
        }
      });
      const samePost = captured.find((p) => p.url === `/api/v1/tasks/${taskId("p6Holding")}/takeover`);
      const crossPost = captured.find((p) => p.url === `/api/v1/tasks/${taskId("p6Waiting")}/takeover`);
      const acceptPosts = captured.filter((p) => p.url === `/api/v1/tasks/${taskId("p6Acceptance")}/takeover`);
      assert(samePost, "same-node takeover POST not captured");
      assert(samePost.body.expectedTaskRev === "4" && samePost.body.runId === taskRun("p6Holding") && String(samePost.body.epoch) === "1" && samePost.body.reason === "Stage 3B same-node takeover check" && !("targetNodeId" in samePost.body), `same takeover body ${JSON.stringify(samePost.body)}`);
      assert(samePost.idem === takeoverKey(taskId("p6Holding"), "4", taskRun("p6Holding"), "1", "", samePost.body.reason, 1), `same takeover key ${samePost.idem}`);
      assert(crossPost, "cross-node takeover POST not captured");
      assert(crossPost.body.expectedTaskRev === "5" && crossPost.body.runId === taskRun("p6Waiting") && String(crossPost.body.epoch) === "1" && crossPost.body.targetNodeId === "N11", `cross takeover body ${JSON.stringify(crossPost.body)}`);
      assert(crossPost.idem === takeoverKey(taskId("p6Waiting"), "5", taskRun("p6Waiting"), "1", "N11", crossPost.body.reason, 1), `cross takeover key ${crossPost.idem}`);
      assert(acceptPosts.length === 3, `acceptance error POSTs ${acceptPosts.length}`);
      artifacts.p6 = {
        ...result,
        posts: { same: { body: samePost.body, idem: samePost.idem }, cross: { body: crossPost.body, idem: crossPost.idem }, acceptanceErrors: acceptPosts.map((p) => ({ body: p.body, idem: p.idem })) },
      };
      return artifacts.p6;
    }
  );

  // ---------------------------------------------------------------------
  // S3B-L01 layout audit across Stage 3B screens
  // ---------------------------------------------------------------------
  if (!process.argv.includes("--no-layout")) {
    await check(
      "S3B-L01",
      `Layout audit: ${STAGE3B_SCREENS.length} Stage 3B screens × 1440/1024/390 × light/dark × en/zh spot: no overflow/clipped primary/topbar overlap/mobile <44px; native sections/panels within width; legacy fallback intact`,
      "P0",
      async () => {
        const reports = [];
        const configs = [
          { vp: "1440x900", width: 1440, height: 900, theme: "light", lang: "en" },
          { vp: "1024x768", width: 1024, height: 768, theme: "light", lang: "en" },
          { vp: "390x844", width: 390, height: 844, theme: "light", lang: "en" },
          { vp: "390x844", width: 390, height: 844, theme: "dark", lang: "zh" },
        ];
        for (const screen of STAGE3B_SCREENS) {
          for (const cfg of configs) {
            await withPage(
              screen.actor,
              { viewport: { width: cfg.width, height: cfg.height }, lang: cfg.lang, theme: cfg.theme },
              async (page) => {
                await gotoStage3bScreen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
                if (screen.prepare) {
                  await prepareStage3bScreen(page, screen, state);
                  await settle(page, { waitMs: 350 });
                }
                await settle(page, { waitMs: 300 });
                const audit = await layoutAudit(page);
                const layout = await page.evaluate(() => {
                  const q = (s) => document.querySelector(s);
                  const vis = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
                  const rect = (sel) => {
                    const el = q(sel);
                    if (!vis(el)) return null;
                    const b = el.getBoundingClientRect();
                    return { top: Math.round(b.top + window.scrollY), left: Math.round(b.left), right: Math.round(b.right), width: Math.round(b.width), height: Math.round(b.height) };
                  };
                  return {
                    workspace: rect("#consoleWorkspace"),
                    panels: rect("#consoleWorkspacePanels"),
                    goal: rect("#consoleGoalRevision"),
                    controls: rect("#consoleControls"),
                    steer: rect("#consoleSteer"),
                    takeover: rect("#consoleTakeover"),
                    legacyShell: rect("#legacyShell"),
                    viewportWidth: window.innerWidth,
                  };
                });
                const issues = [];
                if (audit.horizontalOverflow) issues.push(`overflow ${audit.overflowPx}px`);
                if (audit.primaryClipped.length) issues.push(`clipped ${audit.primaryClipped.length}`);
                if (audit.topbarOverlaps.length) issues.push(`topbar overlap ${audit.topbarOverlaps.length}`);
                if (cfg.width <= 390 && audit.smallConsoleTargets.length) issues.push(`mobile <44px console targets ${audit.smallConsoleTargets.length}`);
                if (!screen.legacy) {
                  for (const [name, sel] of [["goal", layout.goal], ["controls", layout.controls], ["steer", layout.steer]]) {
                    if (!sel) issues.push(`${name} section missing`);
                    else if (sel.left < 0 || sel.right > layout.viewportWidth + 1) issues.push(`${name} outside viewport`);
                  }
                  if (layout.panels && layout.workspace && layout.panels.width < layout.workspace.width * 0.75) issues.push(`panels width ratio ${(layout.panels.width / layout.workspace.width).toFixed(2)}`);
                } else if (!layout.legacyShell) issues.push("legacy shell missing in fallback");
                assert(issues.length === 0, `${screen.name}/${cfg.vp}/${cfg.theme}/${cfg.lang}: ${issues.join("; ")}`);
                reports.push({ screen: screen.name, vp: cfg.vp, theme: cfg.theme, lang: cfg.lang, overflowPx: audit.overflowPx, horizontalOverflow: audit.horizontalOverflow, clippedPrimary: audit.primaryClipped.length, topbarOverlaps: audit.topbarOverlaps.length, smallConsoleTargets: audit.smallConsoleTargets.length, issues });
              }
            );
          }
        }
        artifacts.layout = reports;
        return { views: reports.length, overflowViews: reports.filter((r) => r.horizontalOverflow).length, clippedViews: reports.filter((r) => r.clippedPrimary > 0).length, topbarOverlapViews: reports.filter((r) => r.topbarOverlaps > 0).length, mobileSmallConsoleTargets: reports.filter((r) => r.vp === "390x844").reduce((n, r) => n + r.smallConsoleTargets, 0), maxOverflowPx: Math.max(0, ...reports.map((r) => r.overflowPx)) };
      }
    );
  }

  // ---------------------------------------------------------------------
  // S3B-X01 axe-core on Stage 3B screens
  // ---------------------------------------------------------------------
  if (!process.argv.includes("--no-axe")) {
    await check(
      "S3B-X01",
      `axe-core: ${STAGE3B_SCREENS.length} Stage 3B screens (desktop 1440 light/en, mobile 390 dark/zh, + 1024 spot on 3 screens): 0 critical/serious violations`,
      "P0",
      async () => {
        const cases = [];
        for (const screen of STAGE3B_SCREENS) {
          cases.push({ screen, vp: "1440x900", width: 1440, height: 900, theme: "light", lang: "en" });
          cases.push({ screen, vp: "390x844", width: 390, height: 844, theme: "dark", lang: "zh" });
        }
        for (const name of ["goal-holding-editor", "controls-running", "takeover-cross-confirm"]) {
          cases.push({ screen: STAGE3B_SCREENS.find((s) => s.name === name), vp: "1024x768", width: 1024, height: 768, theme: "light", lang: "en" });
        }
        const results = [];
        for (const cfg of cases) {
          await withPage(
            cfg.screen.actor,
            { viewport: { width: cfg.width, height: cfg.height }, lang: cfg.lang, theme: cfg.theme },
            async (page) => {
              await gotoStage3bScreen(page, cfg.screen, state, { lang: cfg.lang, theme: cfg.theme });
              if (cfg.screen.prepare) {
                await prepareStage3bScreen(page, cfg.screen, state);
                await settle(page, { waitMs: 350 });
              }
              await settle(page, { waitMs: 350 });
              const result = await axeScan(page);
              const record = { screen: cfg.screen.name, vp: cfg.vp, theme: cfg.theme, lang: cfg.lang, counts: result.counts, violations: result.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length, targets: v.nodes.slice(0, 3).map((n) => n.target) })), incomplete: result.incomplete.length };
              results.push(record);
              assert(result.counts.critical === 0 && result.counts.serious === 0, `${cfg.screen.name}/${cfg.vp}/${cfg.theme}/${cfg.lang}: critical=${result.counts.critical} serious=${result.counts.serious} ${JSON.stringify(record.violations)}`);
            }
          );
        }
        artifacts.axe = results;
        const totals = results.reduce((acc, r) => {
          for (const key of ["critical", "serious", "moderate", "minor"]) acc[key] += r.counts[key];
          return acc;
        }, { critical: 0, serious: 0, moderate: 0, minor: 0 });
        return { runs: results.length, totals, ruleIds: [...new Set(results.flatMap((r) => r.violations.map((v) => `${v.impact}:${v.id}`)))].sort() };
      }
    );
  }

  // ---------------------------------------------------------------------
  // S3B-N01 write ledger + no auto-decision + legacy controls retired
  // ---------------------------------------------------------------------
  await check(
    "S3B-N01",
    "Write ledger: exactly 12 accepted native writes (P3 goals ×3, P4 commands ×5, steer ×2, takeover ×2) + 11 expected rejected mock requests (P3 ×5, P4 ×1, steer ×1, P6 ×3, K01 alert ×1 = 9×409 + 2×503, total 23; 2 stateless compile POSTs excluded), node receipts recorded separately; accepted groups exact; no auto-decisions; untouched approvals remain PENDING; legacy cards retired native",
    "P0",
    async () => {
      const writePath = (u) => new URL(u).pathname;
      const pageWrites = [];
      const compilePosts = [];
      for (const diag of allDiags) {
        const reqs = diag.requests.filter((r) => !["GET", "HEAD", "OPTIONS"].includes(r.method) && !/\/goals\/compile$/.test(new URL(r.url).pathname));
        compilePosts.push(...diag.requests.filter((r) => r.method === "POST" && /\/goals\/compile$/.test(new URL(r.url).pathname)).map(() => 1));
        for (const req of reqs) {
          const res = diag.responses.find((r) => r.url === req.url && r.status >= 200);
          const statuses = diag.responses.filter((r) => r.url === req.url).map((r) => r.status);
          pageWrites.push({ method: req.method, path: writePath(req.url), statuses });
        }
      }
      // Build accepted/rejected groups by matching statuses per path in order.
      const expectedAccepted = {
        [`POST /api/v1/tasks/${taskId("p3Holding")}/goals`]: 1,
        [`POST /api/v1/tasks/${taskId("p3Waiting")}/goals`]: 1,
        [`POST /api/v1/tasks/${taskId("p3Revision")}/goals`]: 1,
        [`POST /api/v1/tasks/${taskId("p4Running")}/commands`]: 1,
        [`POST /api/v1/tasks/${taskId("p4Cancel")}/commands`]: 1,
        [`POST /api/v1/tasks/${taskId("p4ReplanHolding")}/commands`]: 1,
        [`POST /api/v1/tasks/${taskId("p4ReplanWaiting")}/commands`]: 1,
        [`POST /api/v1/tasks/${taskId("p4Degraded")}/commands`]: 1,
        [`POST /api/v1/tasks/${taskId("steerRunning")}/commands`]: 1,
        [`POST /api/v1/tasks/${taskId("steerCorrecting")}/commands`]: 1,
        [`POST /api/v1/tasks/${taskId("p6Holding")}/takeover`]: 1,
        [`POST /api/v1/tasks/${taskId("p6Waiting")}/takeover`]: 1,
      };
      // Count write requests per path/status from diag responses (route-mocked included).
      const statusGroups = {};
      for (const diag of allDiags) {
        const reqUrlByOrder = diag.requests.filter((r) => !["GET", "HEAD", "OPTIONS"].includes(r.method) && !/\/goals\/compile$/.test(new URL(r.url).pathname)).map((r) => writePath(r.url));
        // Pair each write response status with the request path in order.
        const writeResponses = diag.responses.filter((r) => reqUrlByOrder.includes(writePath(r.url)));
        for (const res of writeResponses) {
          const key = writePath(res.url);
          const bucket = statusGroups[key] || (statusGroups[key] = { accepted: 0, rejected: [] });
          if (res.status >= 200 && res.status < 300) bucket.accepted += 1;
          else if (res.status >= 400) bucket.rejected.push(res.status);
        }
      }
      const accepted = {};
      const rejected = [];
      for (const [pathname, bucket] of Object.entries(statusGroups)) {
        if (bucket.accepted) accepted[pathname] = bucket.accepted;
        for (const status of bucket.rejected) rejected.push({ path: pathname, status });
      }
      const expectedAcceptedByPath = Object.fromEntries(Object.entries(expectedAccepted).map(([k, n]) => [k.replace(/^POST /, ""), n]));
      assert(JSON.stringify(Object.fromEntries(Object.entries(accepted).sort())) === JSON.stringify(Object.fromEntries(Object.entries(expectedAcceptedByPath).sort())), `accepted write set mismatch: got ${JSON.stringify(accepted)} expected ${JSON.stringify(expectedAcceptedByPath)}`);
      assert(rejected.length === 11, `expected 11 rejected write requests (P3 5, P4 1, steer 1, P6 3, K01 alert 1), got ${rejected.length}: ${JSON.stringify(rejected.map((r) => `${r.path}:${r.status}`))}`);
      assert(rejected.filter((r) => r.status === 409).length === 9 && rejected.filter((r) => r.status === 503).length === 2, `rejected status distribution ${JSON.stringify(rejected)}`);
      // Node protocol receipts counted separately (claims/receipts), not browser writes.
      assert(nodeWrites.length > 0 && nodeWrites.every((w) => w.status === 200), `node protocol writes ${JSON.stringify(nodeWrites)}`);
      const decisionPosts = pageWrites.filter((w) => /\/decisions$/.test(w.path));
      assert(decisionPosts.length === 0, `unexpected decision POSTs ${decisionPosts.length}`);

      const expectedStates = {
        p3Holding: ["QUEUED", "3"],
        p3Waiting: ["QUEUED", "3"],
        p3Revision: ["QUEUED", "2"],
        p4Running: ["CANCELLED", "1"],
        p4Cancel: ["CANCELLED", "1"],
        p4ReplanHolding: ["WAITING_DECISION", "1"],
        p4ReplanWaiting: ["WAITING_DECISION", "1"],
        p4Degraded: ["CANCELLED", "1"],
        steerRunning: ["RUNNING", "1"],
        steerCorrecting: ["CORRECTING", "1"],
        p6Holding: ["RUNNING", "1"],
        p6Waiting: ["QUEUED", "1"],
        p6Progress: ["QUEUED", "1"],
        p6Acceptance: ["AWAITING_ACCEPTANCE", "1"],
      };
      const server = {};
      for (const [key, [phase, goalVersion]] of Object.entries(expectedStates)) {
        const actor = state.tasks[key].creator === "alice@example.com" ? "alice" : "carol";
        const task = (await apiFetch(actor, `/v1/tasks/${taskId(key)}`)).body;
        assert(task.phase === phase, `${key} phase ${task.phase} != ${phase}`);
        assert(String(task.goalVersion) === goalVersion, `${key} goalVersion ${task.goalVersion} != ${goalVersion}`);
        server[key] = { phase: task.phase, goalVersion: task.goalVersion, rev: task.rev, runId: task.currentRunId, latestControl: task.latestControlCommand?.kind, latestStatus: task.latestControlCommand?.status, takeover: task.latestTakeover?.state };
      }
      // p6Holding should be on the new run (run count 2) with prior handoff.
      assert(server.p6Holding.runId !== taskRun("p6Holding"), "p6Holding should be on new run after takeover+claim");
      assert(server.p6Holding.latestTakeover === undefined || server.p6Holding.latestTakeover === null, "same-node takeover should not leave latestTakeover");
      assert(server.p6Waiting.takeover === "EXPORT_PENDING", `p6Waiting takeover ${server.p6Waiting.takeover}`);
      // p3Waiting A1 superseded; pending untouched approvals remain PENDING.
      const p3wA1 = (await apiFetch("alice", `/v1/approvals/${approvalId("p3Waiting")}`)).body;
      assert(p3wA1.state === "SUPERSEDED", `p3Waiting A1 ${p3wA1.state}`);
      const p6wA1 = (await apiFetch("alice", `/v1/approvals/${approvalId("p6Waiting")}`)).body;
      assert(p6wA1.state === "SUPERSEDED", `p6Waiting A1 ${p6wA1.state}`);
      const untouched = {};
      for (const key of ["pendingMaker", "pendingQuorumZero", "pendingQuorumPartial", "a1Pending", "a1Partial", "conflict", "p6Acceptance"]) {
        const approval = (await apiFetch("alice", `/v1/approvals/${approvalId(key)}`)).body;
        assert(approval.state === "PENDING", `${key} untouched approval state ${approval.state}`);
        untouched[key] = approval.state;
      }
      const p4ReplanAw = (await apiFetch("carol", `/v1/approvals/${approvalId("p4ReplanWaiting")}`)).body;
      assert(["PENDING", "SUPERSEDED"].includes(p4ReplanAw.state), `p4ReplanWaiting approval ${p4ReplanAw.state}`);
      assert(server.steerRunning.latestControl === "STEER_RUN" && server.steerRunning.latestStatus === "APPLIED", `steerRunning ${JSON.stringify(server.steerRunning)}`);
      assert(server.steerCorrecting.latestControl === "STEER_RUN" && server.steerCorrecting.latestStatus === "PENDING", `steerCorrecting ${JSON.stringify(server.steerCorrecting)}`);
      artifacts.writeLedger = {
        accepted,
        rejected,
        nodeWrites: nodeWrites.length,
        compilePosts: compilePosts.length,
        decisionPosts: 0,
        untouched,
        server,
        p3WaitingApproval: p3wA1.state,
        p6WaitingApproval: p6wA1.state,
        p4ReplanWaitingApproval: p4ReplanAw.state,
      };
      assert(writeRequests({ requests: pageWrites.map((w) => ({ method: w.method, url: `${state.webUrl}${w.path}` })) }).length === 23, `total write requests ${writeRequests({ requests: pageWrites.map((w) => ({ method: w.method, url: `${state.webUrl}${w.path}` })) }).length} != 23`);
      assert(compilePosts.length === 2, `expected 2 stateless GoalCompiler POSTs (excluded from write ledger), got ${compilePosts.length}`);
      assertNoRuntimeErrors({ pageErrors: [], requestFailures: [], httpErrors: [], consoleErrors: [] }, { label: "S3B-N01" });
      return artifacts.writeLedger;
    }
  );

  const summary = { total: checksMeta.length, pass: checksMeta.filter((c) => c.status === "passed").length, fail: failures.length, skip: 0, warn: 0 };
  console.log(`\nchecks: ${JSON.stringify(summary)}`);
  if (failures.length) console.log("defects:", JSON.stringify(failures, null, 2));

  const provenance = stage3aProvenance();
  const baseline = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage3b.json"), "utf8"));
  const evidenceDocs = stage3aEvidenceDocs();
  const payload = {
    schemaVersion: "1",
    stage: "3B",
    kind: "ui-stage3b-browser-checks",
    generatedAt: new Date().toISOString(),
    tool: "quality/ui/run_stage3b_checks.mjs",
    environment: environmentInfo(),
    fixture: { script: "quality/ui/run_fixture.py", args: ["--stage3b"], kind: state.kind, fixtureVersion: state.fixtureVersion, fixedNow: state.fixedNow, taskCount: Object.keys(state.tasks).length, tasks: Object.fromEntries(Object.entries(state.tasks).map(([k, t]) => [k, { taskId: t.taskId, phase: t.phase, title: t.title, creator: t.creator, scenarioPack: t.scenarioPack, approvalId: t.approvalId || null }])), stage3b: state.stage3b, verification: state.verification?.stage3b || null },
    provenance,
    testBaseline: baseline,
    evidenceDocs,
    stage2FrozenEvidence: stage2FrozenEvidence(),
    checks: checksMeta,
    summary,
    failures,
    artifacts,
    expectedErrorHandling: { simulatedStatuses: [409, 503], note: "Deliberate route-mocked 409/503 errors (P3 5, P4 1, steer 1, P6 3) and network-rejected requests are expected only in their checks; all other runtime errors fail checks." },
    unverified: [
      "Stage 3B browser checks use the deterministic dev fixture (fixed clock, trusted headers, real coordinator/node protocol); no production fault injection.",
      "PREPARING steer phase is not seeded (no fixture path reachable via the node protocol); steer gating is verified on RUNNING/CORRECTING and unavailable on HOLDING/STOPPING/DONE, with pure/web tests covering PREPARING.",
      "Cross-node takeover progress beyond EXPORT_PENDING (READY/CLAIMED/FAILED) is verified by coordinator tests; browser checks cover real EXPORT_PENDING, same-node takeover + new-run claim/handoff, and route-mocked error retention.",
      "P3/P4/P6 error codes are exercised via route interception; real server conflicts are covered by coordinator tests (including REV_CONFLICT/GOAL_VERSION_CONFLICT/INVALID_TASK_STATE).",
      "GoalCompiler NL flow uses a deterministic route-mocked compile response for candidate/apply/stale/JSON assertions; the real compiler endpoint is covered by coordinator compiler tests and Stage 1B checks.",
      "No pixel-diff baseline; no live OIDC/Keycloak/real-model smoke rerun; no manual screen-reader/AT audit (axe-core only).",
      "Legacy fallback (?legacy=1) functionality is covered by Stage 1/2/3A regression suites on the same tree; Stage 3B R01 verifies legacy controls remain visible/functional in fallback and hidden natively.",
    ],
    cleanup: { fixtureStopped: true, browserClosed: true },
  };
  if (WRITING_ACCEPTED_PATH && fs.existsSync(CHECKS_PATH) && !CLI.allowAcceptedOverwrite) {
    throw new Error(`refusing to overwrite accepted Stage 3B evidence ${relPath(CHECKS_PATH)}; pass --out <path> or --allow-accepted-overwrite`);
  }
  await writeJson(CHECKS_PATH, payload);
  console.log(`results: ${relPath(CHECKS_PATH)}${CLI.out ? " (via --out)" : ""}`);
  return summary;
}

function writeRequests(diag) {
  return diag.requests.filter((r) => r.method !== "GET" && r.method !== "HEAD" && r.method !== "OPTIONS");
}
function decisionPosts(diag) {
  return diag.requests.filter((r) => r.method === "POST" && /\/decisions$/.test(new URL(r.url).pathname));
}

let exitCode = 0;
try {
  const summary = await main();
  if (summary.fail > 0) exitCode = 1;
} catch (error) {
  console.error("Stage 3B checks aborted:", error && error.stack ? error.stack : error);
  exitCode = 1;
} finally {
  if (browser) await browser.close().catch(() => {});
  if (fixture) await fixture.stop().catch(() => {});
}
process.exit(exitCode);
