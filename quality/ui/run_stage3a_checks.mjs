#!/usr/bin/env node
/*
 * Stage 3A native workbench browser checks (task-136).
 *
 * Fixture: quality/ui/run_fixture.py --stage3a (23 tasks; Stage 1/--stage2
 * fixtures unchanged). Covers native overview/derived/Hold, approvals
 * list/detail/preview/choices/governance, real A1 CORRECT + A2 ACCEPT decisions
 * (partial→final), in-flight double-click/no-optimistic, stale 409 retention,
 * Hold 409→retry, Q2 activity, Q6 context audit, handoff ok/malformed/empty,
 * deep link/Review auto-discovery/toggle/?legacy=1 fallback, 5s refresh
 * retention + task-switch race, legacy P4/steer/P6/P3 controls functional,
 * approval-detail error isolation, keyboard/IME/aria-live, layout/axe, and
 * read-only/no-auto-decision accounting for expected explicit writes.
 *
 * Writes .artifacts/ui/stage3a/checks.json.
 */

import fs from "node:fs";
import path from "node:path";

import {
  REPO_ROOT,
  axeScan,
  environmentInfo,
  layoutAudit,
  launchBrowser,
  makeCheckRecorder,
  openActorPage,
  relPath,
  settle,
  startFixture,
  waitForLegacy,
  writeJson,
  writeRequests,
  decisionPosts,
} from "./lib/harness.mjs";
import { openProfileMenu, openWorkbenchTab } from "./lib/stage6a_nav.mjs";
import {
  STAGE3A_EVIDENCE_DIR,
  loadStage3aTestBaseline,
  stage2FrozenEvidence,
  stage3aEvidenceDocs,
  stage3aProvenance,
} from "./lib/stage3a_provenance.mjs";
import {
  STAGE3A_SCREENS,
  approvalFromApi,
  contextManifestsFromApi,
  eventsFromApi,
  gotoStage3aScreen,
  installStage3aApprovalErrorRoute,
  stage3aApi,
  stage3aScreenQuery,
  taskDetailFromApi,
  waitForStage3aScreen, stage3aTabForScreen } from "./lib/stage3a_screens.mjs";

const CHECKS_PATH_DEFAULT = path.join(STAGE3A_EVIDENCE_DIR, "checks.json");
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
// Optional regression-only filter (same convention as Stage 3B); empty in
// normal runs so all checks/evidence semantics are unchanged.
const ONLY = (process.argv.find((arg) => arg.startsWith("--only=")) || "").slice(7).split(",").filter(Boolean);
const CHECKS_PATH = CLI.out
  ? path.resolve(process.cwd(), CLI.out)
  : CHECKS_PATH_DEFAULT;
const WRITING_ACCEPTED_PATH = path.resolve(CHECKS_PATH) === path.resolve(CHECKS_PATH_DEFAULT);
if (WRITING_ACCEPTED_PATH && fs.existsSync(CHECKS_PATH_DEFAULT) && !CLI.allowAcceptedOverwrite) {
  throw new Error(
    `refusing to overwrite accepted Stage 3A evidence ${relPath(CHECKS_PATH_DEFAULT)} by default; ` +
      "pass --out <path> for a regression run, or --allow-accepted-overwrite to intentionally regenerate accepted Stage 3A checks on the accepted tree"
  );
}
const EXPECTED_ERROR_STATUSES = new Set([503, 409]);
const EXPECTED_CONSOLE_PATTERNS = [
  /Failed to load resource: the server responded with a status of 503/,
  /Failed to load resource: the server responded with a status of 409/,
];

const rec = makeCheckRecorder();
const checksMeta = [];
const failures = [];
const artifacts = {
  workbench: {},
  approvals: {},
  decisions: {},
  inFlight: null,
  hold: null,
  activity: null,
  context: null,
  handoff: null,
  navigation: null,
  refresh: null,
  controls: null,
  errors: null,
  keyboard: null,
  layout: [],
  axe: [],
  readOnly: null,
};
const allDiags = [];
const apiWrites = [];
let browser;
let fixture;
let state;

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

async function withTimeout(promise, ms, label) {
  let timer;
  try {
    return await Promise.race([
      promise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error(`${label} timed out after ${ms}ms`)), ms);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

function relPathSafe(file) {
  try {
    return relPath(file);
  } catch {
    return file;
  }
}

async function check(id, name, priority, fn) {
  if (ONLY.length && !ONLY.some((token) => id.includes(token))) return true;
  const started = Date.now();
  checksMeta.push({ id, name, priority, status: "running" });
  const meta = checksMeta[checksMeta.length - 1];
  const run = (async () => {
    try {
      const details = await fn();
      rec.pass(id, name, details === undefined ? null : details);
      meta.status = "pass";
      meta.details = details === undefined ? null : details;
      meta.durationMs = Date.now() - started;
      console.log(`  [PASS] ${name}`);
      return true;
    } catch (error) {
      const message = String(error && error.message ? error.message : error);
      rec.fail(id, name, { error: message });
      failures.push({ id, name, priority, error: message });
      meta.status = "fail";
      meta.details = { error: message };
      meta.durationMs = Date.now() - started;
      console.log(`  [FAIL] ${name} :: ${JSON.stringify({ error: message })}`);
      return false;
    }
  })();
  return withTimeout(run, 240000, id);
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
  const badConsole = diag.consoleErrors.filter(
    (message) =>
      !(
        [...allowed].some((status) => failedResourcePattern(status).test(message)) ||
        (allow503 && EXPECTED_CONSOLE_PATTERNS.some((pattern) => pattern.test(message)))
      )
  );
  assert(badConsole.length === 0, `${label}: unexpected console errors ${JSON.stringify(badConsole)}`);
}

async function withPage(actor, options, fn) {
  const { blockedWriteProbes = false, ...pageOptions } = options;
  const contextState = await openActorPage(browser, fixture.state, actor, {
    viewport: { width: 1440, height: 900 },
    lang: "en",
    theme: "light",
    ...pageOptions,
  });
  const { context, page, diag } = contextState;
  try {
    return await fn(page, diag);
  } finally {
    allDiags.push({ actor, ...diag, blockedWriteProbes });
    await context.close().catch(() => {});
  }
}

function taskId(key) {
  const task = state.tasks[key];
  assert(task, `unknown fixture task key: ${key}`);
  return task.taskId;
}

function approvalId(key) {
  const task = state.tasks[key];
  assert(task && task.approvalId, `fixture task has no approval: ${key}`);
  return task.approvalId;
}

async function apiFetch(actor, pathname, { method = "GET", body, idem } = {}) {
  const headers = { ...state.actors[actor].headers, Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (idem) headers["Idempotency-Key"] = idem;
  const response = await fetch(`${state.coordinatorUrl}${pathname}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let parsed = null;
  try {
    parsed = await response.json();
  } catch {
    parsed = null;
  }
  if (method !== "GET") {
    apiWrites.push({ actor, method, pathname: `/api${pathname}`, status: response.status });
  }
  return { status: response.status, body: parsed };
}

let scenarioPackNames = null;
async function scenarioNameFor(taskKey) {
  const task = state.tasks[taskKey];
  if (!task || !task.scenarioPack) return "";
  if (scenarioPackNames === null) {
    const catalog = await apiFetch("carol", "/v1/scenario-packs");
    scenarioPackNames = new Map(
      (catalog.body?.packs || [])
        .filter((pack) => pack && pack.id)
        .map((pack) => [pack.id, String(pack.name || pack.id)])
    );
  }
  return scenarioPackNames.get(task.scenarioPack) || "";
}

async function closeProfileMenu(page) {
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleProfileMenu")?.open));
  if (!open) return;
  await page.locator("#consoleProfileMenuButton").click();
  await page.waitForFunction(() => !document.querySelector("#consoleProfileMenu")?.open, null, { timeout: 3000 }).catch(() => {});
  await page.waitForTimeout(200);
}

async function readWorkbench(page) {
  return page.evaluate(() => {
    const q = (selector) => document.querySelector(selector);
    // Stage 6A: tab panels are hidden with the `hidden` attribute; a section in
    // an inactive tab still counts as visible-in-its-tab. Elements hidden by
    // business logic / collapsed disclosures keep reporting false.
    const visible = (el) => {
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
    const text = (selector) => (q(selector)?.textContent || "").trim();
    const attr = (selector, name) => q(selector)?.getAttribute(name) ?? null;
    const field = (selector) => text(selector);
    const overview = {};
    // Stage 6A header compaction moves part of the meta into the shared workspace
    // header (#consoleWorkspaceDetails); collect data-wb-overview from the whole
    // workspace (header + Overview) so the same fields remain available.
    for (const el of document.querySelectorAll("#consoleWorkspace [data-wb-overview]")) {
      const key = el.getAttribute("data-wb-overview");
      let value = (el.textContent || "").trim();
      // Stage 6A meta prefixes run/epoch/node labels ("run run-2", "epoch 1",
      // "node N10"); normalize to the value-only contract used by the checks.
      if (key === "runId") value = value.replace(/^run\s+/i, "");
      if (key === "epoch") value = value.replace(/^epoch\s+/i, "");
      if (key === "node") value = value.replace(/^node\s+/i, "");
      overview[key] = value;
    }
    // Stage 6A omits absent meta items instead of rendering a dash; keep the old
    // dash placeholder for missing run/epoch/node so degraded-state assertions hold.
    for (const key of ["runId", "epoch", "node"]) if (!(key in overview)) overview[key] = "—";
    // Stage 6A exposes `sopStateBadge` (localized badge) instead of a raw sopState
    // attribute; keep the old field available for degraded-SOP assertions.
    if (!overview.sopState) overview.sopState = overview.sopStateBadge || "";
    const rows = [...document.querySelectorAll("#consoleApprovalList [data-approval-row]")].map((row) => ({
      id: row.getAttribute("data-approval-id") || "",
      kind: row.getAttribute("data-kind") || "",
      state: row.getAttribute("data-state") || "",
      effectiveState: row.getAttribute("data-effective-state") || "",
      executable: row.getAttribute("data-executable") || "",
      selected: row.getAttribute("data-selected") || "",
      kindLabel: (row.querySelector('[data-wb-approval="kindLabel"]')?.textContent || "").trim(),
      stateLabel: (row.querySelector('[data-wb-approval="stateLabel"]')?.textContent || "").trim(),
      quorum: (row.querySelector('[data-wb-approval="quorum"]')?.textContent || "").trim(),
      expiry: (row.querySelector('[data-wb-approval="expiry"]')?.textContent || "").trim(),
      text: (row.textContent || "").trim(),
    }));
    const detail = q("#consoleApprovalDetail");
    const detailExists = Boolean(detail && detail.getAttribute("data-approval-id"));
    const detailFields = {};
    for (const el of document.querySelectorAll("#consoleApprovalDetail [data-wb-detail]")) {
      detailFields[el.getAttribute("data-wb-detail")] = (el.textContent || "").trim();
    }
    const choices = [...document.querySelectorAll('#consoleApprovalChoices [data-wb-action="decide"]')].map((button) => ({
      choice: button.getAttribute("data-choice") || "",
      disabled: button.disabled === true || button.getAttribute("aria-disabled") === "true",
      denial: button.getAttribute("data-denial") || "",
      text: (button.textContent || "").trim(),
      ariaLabel: button.getAttribute("aria-label") || "",
    }));
    const decisions = [...document.querySelectorAll("#consoleApprovalDecisions [data-decision-row]")].map((row) => ({
      actor: row.getAttribute("data-actor") || "",
      choice: row.getAttribute("data-choice") || "",
    }));
    const preview = q("#consoleApprovalPreview");
    const previewFields = {};
    if (preview) {
      for (const el of preview.querySelectorAll("[data-wb-preview]")) {
        previewFields[el.getAttribute("data-wb-preview")] = (el.textContent || "").trim();
      }
    }
    const previewFiles = [...document.querySelectorAll("#consoleApprovalPreviewFiles [data-preview-file]")].map((file) => ({
      path: file.getAttribute("data-path") || "",
      status: file.getAttribute("data-status") || "",
      truncated: file.getAttribute("data-truncated") || "",
      protected: file.getAttribute("data-protected") || "",
      outsideAllow: file.getAttribute("data-outside-allow") || "",
      diff: (file.querySelector("[data-wb-diff-text]")?.textContent || "").trim(),
      text: (file.textContent || "").trim(),
    }));
    // Stage 6B: latest 5 inline in #consoleActivityList, remaining rows in #consoleActivityAllList.
    const activityRows = [...document.querySelectorAll("#consoleActivityList [data-activity-row], #consoleActivityAllList [data-activity-row]")].map((row) => {
      const fields = {};
      for (const el of row.querySelectorAll("[data-wb-event]")) {
        fields[el.getAttribute("data-wb-event")] = (el.textContent || "").trim();
      }
      return {
        kind: row.getAttribute("data-kind") || "",
        eventId: row.getAttribute("data-event-id") || "",
        seq: row.getAttribute("data-seq") || "",
        runId: row.getAttribute("data-run-id") || "",
        fields,
        text: (row.textContent || "").trim(),
      };
    });
    // Stage 6B: latest 1 inline in #consoleContextAuditList, remaining in #consoleContextAllList.
    const contextRows = [...document.querySelectorAll("#consoleContextAuditList [data-context-row], #consoleContextAllList [data-context-row]")].map((row) => {
      const fields = {};
      for (const el of row.querySelectorAll("[data-wb-context]")) {
        fields[el.getAttribute("data-wb-context")] = (el.textContent || "").trim();
      }
      return {
        manifestId: row.getAttribute("data-manifest-id") || "",
        runId: row.getAttribute("data-run-id") || "",
        goalVersion: row.getAttribute("data-goal-version") || "",
        fields,
        text: (row.textContent || "").trim(),
      };
    });
    const handoff = q("#consoleHandoff");
    const handoffFields = {};
    const handoffFieldValues = {};
    for (const el of document.querySelectorAll("#consoleHandoff [data-wb-handoff]")) {
      handoffFields[el.getAttribute("data-wb-handoff")] = (el.textContent || "").trim();
      handoffFieldValues[el.getAttribute("data-wb-handoff")] = el.getAttribute("data-value") || "";
    }
    const handoffWarningKeys = [...document.querySelectorAll("#consoleHandoff [data-handoff-warning]")].map((el) => el.getAttribute("data-handoff-warning") || "");
    const handoffApprovals = [...document.querySelectorAll("#consoleHandoff [data-handoff-approval]")].map((row) => ({
      approvalId: row.getAttribute("data-approval-id") || "",
      kind: row.getAttribute("data-kind") || "",
      state: row.getAttribute("data-state") || "",
      choice: row.getAttribute("data-choice") || "",
      text: (row.textContent || "").trim(),
    }));
    const legacyReadVisibleIds = ["#legacyTaskSection", "#legacyApprovalSection", "#legacyLogSection", "#handoffCard", "#contextAuditCard"].filter((id) => visible(q(id)));
    return {
      url: location.href,
      bodyClass: document.body.className,
      title: text("#consoleWorkspaceTitle"),
      rawTitle: attr("#consoleWorkspaceTitle", "data-raw-title"),
      workspaceNote: text("#consoleWorkspaceNote"),
      tabs: Boolean(q("#consoleWorkspaceTabs")),
      legacyToggle: Boolean(q("#consoleLegacyCardsToggle")),
      legacyLink: Boolean(q("#consoleLegacyLink")),
      legacyToggleText: text("#consoleLegacyCardsToggle"),
      legacyLinkText: text("#consoleLegacyLink"),
      workspaceText: (q("#consoleWorkspace")?.innerText || "").trim(),
      legacyReadVisible: legacyReadVisibleIds.length > 0,
      legacyReadVisibleIds,
      legacyControlsVisible: visible(q("#consoleLegacyControlsLabel")) || visible(q("#consoleLegacyControls")),
      legacyControlsArea:
        visible(q("#consoleLegacyControls")) ||
        visible(q("#consoleLegacyControlsLabel")) ||
        visible(q("#consoleLegacyControlsNote")),
      legacyControlsLabel: text("#consoleLegacyControlsLabel"),
      legacyControlsNote: text("#consoleLegacyControlsNote"),
      legacyControlsEmptyAttr: attr("#consoleLegacyControls", "data-empty"),
      legacyControlsWrapperHidden: Boolean(q("#consoleLegacyControls")?.hidden),
      legacyControlCards: {
        taskControl: visible(q("#taskControlCard")),
        takeover: visible(q("#takeoverCard")),
        steer: visible(q("#steerCard")),
        goalRevision: visible(q("#goalRevisionCard")),
      },
      legacyShellVisible: visible(q("#legacyShell")),
      nativeVisible: visible(q("#consoleWorkbenchOverview")),
      legacyToggle: {
        exists: Boolean(q("#consoleLegacyCardsToggle")),
        pressed: attr("#consoleLegacyCardsToggle", "aria-pressed"),
        text: text("#consoleLegacyCardsToggle"),
      },
      overview: {
        visible: visible(q("#consoleWorkbenchOverview")),
        title: text("#consoleWorkbenchOverviewTitle"),
        fields: overview,
        technicalFields: (() => {
          const out = {};
          for (const el of document.querySelectorAll("#consoleOverviewTechnical [data-tech]")) {
            out[el.getAttribute("data-tech")] = (el.textContent || "").trim();
          }
          return out;
        })(),
        derivedNote: text("#consoleWorkbenchDerivedNote"),
        where: text("#consoleWorkbenchWhereNow"),
        waiting: text("#consoleWorkbenchWaitingFor"),
        next: text("#consoleWorkbenchNextStep"),
        whereTone: attr("#consoleWorkbenchWhereNow", "data-tone"),
        waitingTone: (() => {
          const el = q("#consoleWorkbenchWaitingFor");
          return el?.closest("[data-wb-derived]")?.getAttribute("data-tone") || null;
        })(),
        nextTone: (() => {
          const el = q("#consoleWorkbenchNextStep");
          return el?.closest("[data-wb-derived]")?.getAttribute("data-tone") || null;
        })(),
        blocked: {
          exists: Boolean(q("#consoleWorkbenchBlockedReason")),
          code: attr("#consoleWorkbenchBlockedReason", "data-blocked-code"),
          text: text("#consoleWorkbenchBlockedReason"),
        },
        hold: {
          exists: Boolean(q("#consoleHoldArea")),
          areaVisible: visible(q("#consoleHoldArea")),
          available: attr("#consoleHoldArea", "data-hold-available"),
          phase: attr("#consoleHoldArea", "data-hold-phase"),
          // Stage 6B: inline hold form removed; eligible tasks render a Hold button
          // that opens the shared #consoleConfirmDialog (reason lives in the dialog).
          formVisible: visible(q("#consoleHoldButton")),
          inlineForm: Boolean(q("#consoleHoldForm") || q("#consoleHoldReason")),
          dataPrimary: attr("#consoleHoldButton", "data-primary"),
          unavailableExists: Boolean(q("#consoleHoldUnavailable")),
          unavailableVisible: visible(q("#consoleHoldUnavailable")),
          unavailablePhase: attr("#consoleHoldUnavailable", "data-hold-phase"),
          unavailableRole: attr("#consoleHoldUnavailable", "role"),
          unavailableText: text("#consoleHoldUnavailable"),
          holdActionCount: document.querySelectorAll("#consoleWorkbenchOverview [data-wb-action='hold'], #consoleWorkbenchOverview #consoleHoldButton, #consoleGoalRevision [data-wb-action='hold'], #consoleHoldButton").length,
          reason: q("#consoleHoldReason")?.value || "",
          reasonDisabled: Boolean(q("#consoleHoldReason")?.disabled),
          reasonVisible: visible(q("#consoleHoldReason")),
          buttonExists: Boolean(q("#consoleHoldButton")),
          buttonVisible: visible(q("#consoleHoldButton")),
          buttonText: text("#consoleHoldButton"),
          buttonDisabled: Boolean(q("#consoleHoldButton")?.disabled),
          buttonPrimary: (() => {
            const btn = q("#consoleHoldButton");
            if (!btn) return false;
            return /\b(primary|ac-primary)\b/.test(btn.className || "");
          })(),
          notice: text("#consoleHoldNotice"),
          errorExists: Boolean(q("#consoleHoldError")),
          errorCode: attr("#consoleHoldError", "data-code"),
          errorText: text("#consoleHoldError"),
          enabled: Boolean(q("#consoleHoldButton") && visible(q("#consoleHoldButton")) && !q("#consoleHoldButton").disabled && q("#consoleHoldButton").getAttribute("aria-disabled") !== "true"),
          // Stage 6A: Overview may have exactly one sanctioned primary next
          // action (#consoleOverviewPrimaryAction). Any OTHER enabled primary in
          // the overview remains invalid (the old invariant's intent).
          enabledPrimaryButtons: [...document.querySelectorAll("#consoleWorkbenchOverview button, #consoleWorkbenchOverview [role='button']")]
            .filter((b) => visible(b) && b.disabled !== true && b.getAttribute("aria-disabled") !== "true" && !/\b(secondary|ghost|danger|link)\b/.test(b.className || "") && /\b(primary|ac-primary|ac-btn-primary)\b/.test(b.className || "") && b.id !== "consoleOverviewPrimaryAction")
            .map((b) => ({ id: b.id || "", text: (b.textContent || "").trim().slice(0, 40) })),
          overviewPrimaryAction: (() => {
            const b = q("#consoleOverviewPrimaryAction");
            return b && visible(b) ? { id: b.id, action: b.getAttribute("data-overview-action") || "", text: (b.textContent || "").trim().slice(0, 40) } : null;
          })(),
          overviewPrimaryCount: [...document.querySelectorAll("#consoleWorkbenchOverview button, #consoleWorkbenchOverview [role='button']")]
            .filter((b) => visible(b) && b.disabled !== true && b.getAttribute("aria-disabled") !== "true" && !/\b(secondary|ghost|danger|link)\b/.test(b.className || "") && /\b(primary|ac-primary|ac-btn-primary)\b/.test(b.className || "")).length,
        },
        handoffSummary: (() => {
          const el = q("#consoleOverviewHandoffSummary") || q("#consoleWorkbenchHandoffSummary");
          return {
            exists: Boolean(el),
            state: el?.getAttribute("data-wb-handoff-state") ?? el?.getAttribute("data-handoff-state") ?? null,
            truncated: el?.getAttribute("data-wb-handoff-truncated") ?? null,
            text: (el?.textContent || "").trim(),
          };
        })(),
      },
      approvals: {
        visible: visible(q("#consoleApprovals")),
        rows,
        empty: text("#consoleApprovalsEmpty"),
        detail: {
          exists: detailExists,
          id: attr("#consoleApprovalDetail", "data-approval-id"),
          kind: attr("#consoleApprovalDetail", "data-kind"),
          state: attr("#consoleApprovalDetail", "data-state"),
          executable: attr("#consoleApprovalDetail", "data-executable"),
          canDecide: attr("#consoleApprovalDetail", "data-can-decide"),
          title: text("#consoleApprovalDetailTitle"),
          fields: detailFields,
          preflightBoundDigest: (() => {
            const el = q('#consoleApprovalPreflight [data-preflight-item="bound-digest"]');
            const match = (el?.textContent || "").match(/sha256:[^\s]+/);
            return match ? match[0] : "";
          })(),
          preflightBoundDigestFull: attr("#consoleApprovalPreflight", "data-bound-digest"),
          decisions,
          choices,
          choicesEmpty: text("#consoleApprovalChoicesEmpty"),
          blockedReason: {
            exists: Boolean(q("#consoleApprovalBlockedReason")),
            text: text("#consoleApprovalBlockedReason"),
          },
          outcome: text("#consoleApprovalOutcome"),
          loading: visible(q("#consoleApprovalDetailLoading")),
          error: {
            exists: Boolean(q("#consoleApprovalDetailError")),
            role: attr("#consoleApprovalDetailError", "role"),
            code: attr("#consoleApprovalDetailError", "data-code"),
            text: text("#consoleApprovalDetailError"),
            retry: Boolean(q("#consoleApprovalDetailRetry")),
            retryVisible: visible(q("#consoleApprovalDetailRetry")),
            retryApprovalId: attr("#consoleApprovalDetailRetry", "data-approval-id"),
          },
          noDetail: text("#consoleApprovalNoDetail"),
          noDetailExists: Boolean(q("#consoleApprovalNoDetail")),
          loadingVisible: visible(q("#consoleApprovalDetailLoading")),
          selfWarning: {
            exists: Boolean(q("#consoleApprovalSelfWarning")),
            selfBlocked: attr("#consoleApprovalSelfWarning", "data-self-blocked"),
            makerChecker: attr("#consoleApprovalSelfWarning", "data-maker-checker"),
            text: text("#consoleApprovalSelfWarning"),
          },
          alreadyDecided: {
            exists: Boolean(q("#consoleApprovalAlreadyDecided")),
            value: attr("#consoleApprovalAlreadyDecided", "data-already-decided"),
            text: text("#consoleApprovalAlreadyDecided"),
          },
          notExecutable: {
            exists: Boolean(q("#consoleApprovalNotExecutable")),
            value: attr("#consoleApprovalNotExecutable", "data-executable"),
            text: text("#consoleApprovalNotExecutable"),
          },
          makerChecker: {
            exists: Boolean(q("#consoleApprovalMakerCheckerNote")),
            selfBlocked: attr("#consoleApprovalMakerCheckerNote", "data-self-blocked"),
            canDecide: attr("#consoleApprovalMakerCheckerNote", "data-can-decide"),
            text: text("#consoleApprovalMakerCheckerNote"),
          },
          status: {
            exists: Boolean(q("#consoleDecisionStatus")),
            role: attr("#consoleDecisionStatus", "role"),
            live: attr("#consoleDecisionStatus", "aria-live"),
            text: text("#consoleDecisionStatus"),
          },
          notice: {
            exists: Boolean(q("#consoleDecisionNotice")),
            partial: attr("#consoleDecisionNotice", "data-partial"),
            role: attr("#consoleDecisionNotice", "role"),
            live: attr("#consoleDecisionNotice", "aria-live"),
            text: text("#consoleDecisionNotice"),
          },
          decisionError: {
            exists: Boolean(q("#consoleDecisionError")),
            code: attr("#consoleDecisionError", "data-code"),
            role: attr("#consoleDecisionError", "role"),
            text: text("#consoleDecisionError"),
          },
          preview: {
            exists: Boolean(preview),
            state: preview ? preview.getAttribute("data-preview-state") : null,
            note: text("#consoleApprovalPreviewNote"),
            fields: previewFields,
            files: previewFiles,
            warnings: text("#consoleApprovalPreviewWarnings"),
            malformed: text("#consoleApprovalPreviewMalformed"),
            text: preview ? (preview.innerText || "").trim() : "",
          },
          text: detail ? (detail.innerText || "").trim() : "",
          listText: (q("#consoleApprovalList")?.innerText || "").trim(),
        },
      },
      activity: {
        visible: visible(q("#consoleActivity")),
        state: attr("#consoleActivity", "data-state"),
        note: text("#consoleActivityNote"),
        rows: activityRows,
        empty: text("#consoleActivityEmpty"),
        error: {
          exists: Boolean(q("#consoleActivityError")),
          text: text("#consoleActivityError"),
          retry: Boolean(q("#consoleActivityRetry")),
        },
        bounded: text("#consoleActivityBounded"),
        text: (q("#consoleActivity")?.innerText || "").trim(),
      },
      context: {
        visible: visible(q("#consoleContextAudit")),
        state: attr("#consoleContextAudit", "data-state"),
        note: text("#consoleContextAuditNote"),
        rows: contextRows,
        empty: text("#consoleContextAuditEmpty"),
        error: {
          exists: Boolean(q("#consoleContextAuditError")),
          text: text("#consoleContextAuditError"),
          retry: Boolean(q("#consoleContextAuditRetry")),
        },
        bounded: text("#consoleContextAuditBounded"),
        text: (q("#consoleContextAudit")?.innerText || "").trim(),
      },
      handoff: {
        exists: Boolean(handoff),
        hidden: Boolean(handoff?.hidden),
        state: handoff ? handoff.getAttribute("data-handoff-state") : null,
        note: text("#consoleHandoffNote"),
        fields: handoffFields,
        fieldValues: handoffFieldValues,
        warningKeys: handoffWarningKeys,
        approvals: handoffApprovals,
        manifestsText: text("#consoleHandoffManifests"),
        instructionsText: text("#consoleHandoffInstructions"),
        effectsText: text("#consoleHandoffEffects"),
        malformed: {
          exists: Boolean(q("#consoleHandoffMalformed")),
          text: text("#consoleHandoffMalformed"),
        },
        warnings: text("#consoleHandoffWarnings"),
        text: handoff ? (handoff.innerText || "").trim() : "",
        disclosure: {
          exists: Boolean(q("#consoleOverviewHandoffDetails")),
          open: Boolean(q("#consoleOverviewHandoffDetails")?.open),
          hidden: Boolean(q("#consoleOverviewHandoffDetails")?.hidden),
          visible: (() => { const d = q("#consoleOverviewHandoffDetails"); return Boolean(d && !d.hidden && d.getClientRects().length > 0); })(),
          summaryState: attr("#consoleOverviewHandoffSummary", "data-wb-handoff-state"),
        },
      },
      legacy: {
        nativeVisible: visible(q("#consoleWorkbenchOverview")),
        taskCard: visible(q("#legacyTaskSection")),
        approvalCard: visible(q("#legacyApprovalSection")),
        logSection: visible(q("#legacyLogSection")),
        handoffCard: visible(q("#handoffCard")),
        contextAuditCard: visible(q("#contextAuditCard")),
        approvalText: (q("#legacyApprovalSection")?.innerText || "").trim(),
        approvalButtons: [...document.querySelectorAll("#legacyApprovalSection button")].map((b) => (b.textContent || "").trim()),
        controlsLabelVisible: visible(q("#consoleLegacyControlsLabel")),
        legacyControlsVisible: visible(q("#consoleLegacyControlsLabel")) || visible(q("#consoleLegacyControls")),
        legacyControlsArea:
          visible(q("#consoleLegacyControls")) ||
          visible(q("#consoleLegacyControlsLabel")) ||
          visible(q("#consoleLegacyControlsNote")),
        legacyControlsLabel: text("#consoleLegacyControlsLabel"),
        legacyControlsNote: text("#consoleLegacyControlsNote"),
        legacyControlsEmptyAttr: attr("#consoleLegacyControls", "data-empty"),
        legacyControlsWrapperHidden: Boolean(q("#consoleLegacyControls")?.hidden),
        legacyControlCards: {
          taskControl: visible(q("#taskControlCard")),
          takeover: visible(q("#takeoverCard")),
          steer: visible(q("#steerCard")),
          goalRevision: visible(q("#goalRevisionCard")),
        },
      },
    };
  });
}

function assertLegacyControlsInvariant(dom, label) {
  // Stage 3B retires legacy control cards from the native default: the wrapper
  // and all four legacy cards must be hidden; ?legacy=1 / the legacy toggle
  // remain the explicit fallback (covered by B10/B12 and Stage 3B R01).
  const cards = dom.legacy.legacyControlCards || {};
  const visibleCards = Object.entries(cards).filter(([, value]) => value).map(([key]) => key);
  assert(visibleCards.length === 0, `${label}: legacy control cards visible in native default: ${JSON.stringify(visibleCards)}`);
  assert(dom.legacy.legacyControlsArea === false && dom.legacy.legacyControlsVisible === false, `${label}: legacy-controls wrapper/label visible in native default`);
  assert(dom.legacy.legacyControlsEmptyAttr === "true", `${label}: #consoleLegacyControls data-empty=${dom.legacy.legacyControlsEmptyAttr}`);
  assert(dom.legacy.legacyControlsWrapperHidden === true, `${label}: #consoleLegacyControls hidden attribute missing in native default`);
  return { visibleCards, area: dom.legacy.legacyControlsArea, dataEmpty: dom.legacy.legacyControlsEmptyAttr };
}

function assertWorkbenchSurface(dom, label) {
  assert(dom.nativeVisible && dom.overview.visible && dom.overview.title.length > 0, `${label}: native overview missing`);
  assert(dom.approvals.visible, `${label}: native approvals section missing`);
  assert(dom.legacyReadVisible === false, `${label}: migrated legacy read cards visible: ${JSON.stringify(dom.legacyReadVisibleIds)}`);
  assertLegacyControlsInvariant(dom, label);
  assert(/advisory|derived/i.test(dom.overview.derivedNote), `${label}: derived/advisory note missing (${dom.overview.derivedNote})`);
  assert(dom.overview.where.length > 0 && dom.overview.waiting.length > 0 && dom.overview.next.length > 0, `${label}: derived where/waiting/next empty`);
  assert(!/%|\bETA\b|percent|remaining time/i.test([dom.overview.where, dom.overview.waiting, dom.overview.next, dom.overview.fields.currentStage].join(" ")), `${label}: overview shows percentage/ETA`);
}

/**
 * Hold gating contract (task-138): Hold is RUNNING-only, secondary, and
 * non-RUNNING phases show an explanatory unavailable state with no form/button
 * and no enabled primary action in the overview.
 */
function assertHoldGating(dom, label, { available }) {
  const hold = dom.overview.hold;
  assert(hold.areaVisible === true, `${label}: hold area not visible (${JSON.stringify({ available: hold.available, phase: hold.phase })} )`);
  assert(hold.available === (available ? "true" : "false"), `${label}: data-hold-available=${hold.available}, expected ${available}`);
  if (available) {
    assert(hold.phase === "RUNNING", `${label}: hold phase attr ${hold.phase}`);
    assert(hold.formVisible === true && hold.buttonVisible === true, `${label}: hold button missing for RUNNING`);
    assert(hold.inlineForm === false && hold.reasonVisible === false, `${label}: inline hold form/reason rendered in 6B (shared confirm expected)`);
    assert(hold.enabled === true, `${label}: hold button not enabled for RUNNING`);
    assert(hold.dataPrimary !== "true" && hold.buttonPrimary === false, `${label}: hold button should be secondary (data-primary=${hold.dataPrimary}, primaryClass=${hold.buttonPrimary})`);
    assert(hold.unavailableVisible === false, `${label}: unavailable note shown for RUNNING`);
    assert(hold.enabledPrimaryButtons.length === 0, `${label}: RUNNING overview has invalid primary action(s): ${JSON.stringify(hold.enabledPrimaryButtons)}`);
    assert((hold.overviewPrimaryCount || 0) <= 1, `${label}: RUNNING overview has ${hold.overviewPrimaryCount} primary buttons (6A allows at most the single #consoleOverviewPrimaryAction)`);
  } else {
    assert(["DONE", "QUEUED", "AWAITING_ACCEPTANCE", "WAITING_DECISION", "HOLDING", "BLOCKED", "CANCELLED"].includes(hold.phase), `${label}: non-running hold phase attr ${hold.phase}`);
    assert(hold.buttonExists === false && hold.holdActionCount === 0, `${label}: hold button/action present for ${hold.phase}`);
    assert(hold.formVisible === false && hold.reasonVisible === false && hold.inlineForm === false, `${label}: hold form/reason/button present for ${hold.phase}`);
    assert(hold.unavailableExists === true && hold.unavailableVisible === true, `${label}: hold unavailable explanation missing for ${hold.phase}`);
    assert(hold.unavailableRole === "status", `${label}: hold unavailable role ${hold.unavailableRole}`);
    assert(hold.unavailablePhase === hold.phase, `${label}: unavailable data-hold-phase ${hold.unavailablePhase} != ${hold.phase}`);
    assert(hold.unavailableText.length > 10, `${label}: hold unavailable text too short: ${hold.unavailableText}`);
    assert(hold.enabledPrimaryButtons.length === 0, `${label}: ${hold.phase} overview has invalid primary action(s): ${JSON.stringify(hold.enabledPrimaryButtons)}`);
    assert((hold.overviewPrimaryCount || 0) <= 1, `${label}: ${hold.phase} overview has ${hold.overviewPrimaryCount} primary buttons (6A allows at most the single #consoleOverviewPrimaryAction)`);
  }
  return {
    available: hold.available,
    phase: hold.phase,
    buttonPresent: hold.buttonExists,
    buttonEnabled: hold.enabled,
    buttonPrimary: hold.buttonPrimary,
    unavailable: hold.unavailableText,
    enabledPrimaryButtons: hold.enabledPrimaryButtons,
  };
}

function assertApprovalErrorRetained(dom, label, aid) {
  assert(dom.nativeVisible && dom.overview.visible && dom.approvals.visible, `${label}: workspace should stay valid during approval detail error`);
  const row = dom.approvals.rows.find((r) => r.id === aid);
  if (dom.approvals.rows.length) {
    assert(Boolean(row && row.selected === "true"), `${label}: row ${aid} not selected: ${JSON.stringify(dom.approvals.rows.map((r) => ({ id: r.id, selected: r.selected })))}`);
  } else {
    // Stage 8: the decision card error state replaces the whole card; the
    // approval selector lives inside the detail-only Approval details
    // disclosure, so there is no row DOM during the error. Selection is kept
    // by the URL and the Retry target, and the selected row is asserted after
    // recovery in every caller below.
    const url = new URL(dom.url);
    assert(url.searchParams.get("approval") === aid, `${label}: error state lost the selected approval in URL (${dom.url})`);
  }
  const err = dom.approvals.detail.error;
  assert(err.exists === true && err.role === "alert", `${label}: detail error/alert missing (${JSON.stringify(err)})`);
  assert(err.code === "LOAD_FAILED", `${label}: detail error code ${err.code}`);
  assert(err.retry === true && err.retryVisible === true && err.retryApprovalId === aid, `${label}: retry missing/target wrong: ${JSON.stringify({ retry: err.retry, visible: err.retryVisible, target: err.retryApprovalId })}`);
  assert(dom.approvals.detail.id === null && dom.approvals.detail.choices.length === 0, `${label}: error state fabricated detail/choices`);
  assert(dom.approvals.detail.noDetailExists === false, `${label}: NoDetail rendered alongside the error/Retry state`);
  return { error: err, selected: row ? row.selected : null, rows: dom.approvals.rows.map((r) => ({ id: r.id, selected: r.selected })) };
}

async function waitApprovalError(page) {
  await page.waitForFunction(
    () => {
      const err = document.querySelector("#consoleApprovalDetailError");
      const loading = document.querySelector("#consoleApprovalDetailLoading");
      return Boolean(err && err.getBoundingClientRect().height > 0 && !loading);
    },
    null,
    { timeout: 20000 }
  );
}

async function run() {
  console.log("Stage 3A native workbench browser checks");
  fixture = await startFixture({ extraArgs: ["--stage3a"] });
  state = fixture.state;
  assert(state.stage3a && state.stage3a.stage === 3, "fixture is not Stage 3A");
  assert(Object.keys(state.tasks).length === 23, `expected 23 tasks, got ${Object.keys(state.tasks).length}`);
  const launched = await launchBrowser();
  browser = launched.browser;

  // ---------------------------------------------------------------------
  // S3A-F01: fixture/API contract + read-only verification
  // ---------------------------------------------------------------------
  await check(
    "S3A-F01",
    "Stage 3A fixture/API: 23 tasks, dedicated A1/A2/decision/handoff/Q6 states, events, approvals, Q9/Q10, all-table DB row counts and read-only verification",
    "P0",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        await page.goto(`${state.webUrl}/?project=P9&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
        const taskList = await stage3aApi(page, "/api/v1/tasks?projectId=P9&limit=100");
        assert(taskList.status === 200, `task list ${taskList.status}`);
        assert(taskList.body.items.length === 23, `task list count ${taskList.body.items.length}`);
        const a1 = await taskDetailFromApi(page, taskId("a1Decision"), "carol");
        assert(a1.status === 200 && a1.body.phase === "WAITING_DECISION" && a1.body.creator === "alice@example.com", "a1Decision task");
        const a1Approval = await approvalFromApi(page, approvalId("a1Decision"));
        assert(a1Approval.status === 200 && a1Approval.body.state === "PENDING" && a1Approval.body.kind === "CORRECTION", "a1 approval");
        assert(a1Approval.body.requiredApprovals === 2 && a1Approval.body.decisionCount === 0 && a1Approval.body.executable === true, "a1 quorum/exec");
        assert(JSON.stringify(a1Approval.body.choices) === JSON.stringify(["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]), "a1 choices");
        const a2Approval = await approvalFromApi(page, approvalId("a2Decision"));
        assert(a2Approval.body.kind === "FINAL" && a2Approval.body.state === "PENDING" && a2Approval.body.requiredApprovals === 2 && a2Approval.body.decisionCount === 1, "a2 partial quorum");
        assert(a2Approval.body.decisions[0].actor === "erin@example.com", "a2 erin decision");
        assert(a2Approval.body.boundFacts?.preview?.files?.[0]?.path === "web/index.html", "a2 preview");
        const selfApproval = await approvalFromApi(page, approvalId("pendingMaker"));
        assert(selfApproval.body.kind === "FINAL" && selfApproval.body.state === "PENDING" && selfApproval.body.executable === true, "self pendingMaker");
        const expired = await approvalFromApi(page, approvalId("finalExpired"));
        assert(expired.body.state === "EXPIRED" && expired.body.executable === false, "expired approval");
        const decided = await approvalFromApi(page, approvalId("done"));
        assert(decided.body.state === "DECIDED" && decided.body.decisionCount === 1, "decided approval");
        const hqTask = await taskDetailFromApi(page, taskId("handoffQ6"), "alice");
        assert(hqTask.status === 200 && hqTask.body.phase === "RUNNING", "handoffQ6 task");
        const handoff = hqTask.body.latestHandoff;
        assert(handoff && handoff.fromRunId === state.tasks.handoffQ6.oldRunId && handoff.toRunId === state.tasks.handoffQ6.runId, "handoff runs");
        assert(handoff.priorBundleEligible === true && handoff.priorManifestCount === 1 && handoff.priorApprovalCount === 1, "handoff summary");
        const events = await eventsFromApi(page, taskId("handoffQ6"), 100);
        assert(events.status === 200 && events.body.items.length === 18, `events count ${events.body.items?.length}`);
        const manifests = await contextManifestsFromApi(page, taskId("handoffQ6"), "?limit=100");
        assert(manifests.status === 200 && manifests.body.items.length === 1, "Q6 manifest count");
        assert(manifests.body.items[0].manifestId === state.tasks.handoffQ6.manifestId, "Q6 manifest id");
        const q9 = await stage3aApi(page, `/api/v1/tasks/${taskId("a1Decision")}/sop`);
        assert(q9.status === 200 && q9.body.currentStage.stageId === "S50" && q9.body.currentStage.state === "WAITING", "a1 Q9");
        const q10 = await stage3aApi(page, `/api/v1/tasks/${taskId("handoffQ6")}/evidence-bundles?runId=${state.tasks.handoffQ6.oldRunId}`);
        assert(q10.status === 200 && q10.body.bundles.length === 1 && q10.body.bundles[0].acceptanceEligible === true, "handoff old-run Q10");
        const verification = state.verification?.stage3a || {};
        assert(verification.readOnly?.dbRowCountsUnchanged === true, "fixture DB read-only verification");
        assert(verification.readOnly?.dbTables === 24 && verification.readOnly?.dbRows > 0, "fixture DB row counts");
        assert(verification.a1Decision?.state === "PENDING" && verification.handoffQ6?.manifestId === state.tasks.handoffQ6.manifestId, "fixture verification summary");
        artifacts.readOnly = {
          fixtureVerification: verification.readOnly,
          tasks: 23,
          q6Manifests: 1,
          events: events.body.items.length,
        };
        assertNoRuntimeErrors(diag, { label: "S3A-F01" });
        return {
          tasks: taskList.body.items.length,
          a1: { approvalId: approvalId("a1Decision"), quorum: a1Approval.body.requiredApprovals },
          a2: { approvalId: approvalId("a2Decision"), count: a2Approval.body.decisionCount },
          events: events.body.items.length,
          manifests: manifests.body.items.length,
          readOnly: artifacts.readOnly.fixtureVerification,
        };
      });
    }
  );

  // ---------------------------------------------------------------------
  // S3A-A01: proxy allowlist / boundaries for read + write endpoints
  // ---------------------------------------------------------------------
  await check(
    "S3A-A01",
    "Web proxy allowlist: GET events/context-manifests/approvals allowed; writes to events/Q6/other routes, traversal/extra paths blocked; no new routes. Valid decisions/hold are exercised by B03/B04/B06/B12; unauthenticated access is delegated to Stage 2 A01 + deploy/smoke; A01 probes are rejected blocked requests only",
    "P0",
    async () => {
      return withPage("carol", { blockedWriteProbes: true }, async (page, diag) => {
        await page.goto(`${state.webUrl}/?project=P9&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
        const probe = async (method, pathname, { body, actor } = {}) => {
          const result = await page.evaluate(
            async ({ path, method: m, body: b }) => {
              const response = await fetch(path, {
                method: m,
                headers: b ? { "Content-Type": "application/json", Accept: "application/json" } : { Accept: "application/json" },
                body: b ? JSON.stringify(b) : undefined,
                cache: "no-store",
              });
              let json = null;
              try {
                json = await response.json();
              } catch {
                json = null;
              }
              return { status: response.status, body: json };
            },
            { path: pathname, method, body }
          );
          return result;
        };
        const getEvents = await probe("GET", `/api/v1/tasks/${taskId("handoffQ6")}/events?limit=5`);
        assert(getEvents.status === 200 && getEvents.body.items.length === 5, `events GET ${getEvents.status}`);
        const getQ6 = await probe("GET", `/api/v1/tasks/${taskId("handoffQ6")}/context-manifests?limit=5`);
        assert(getQ6.status === 200 && getQ6.body.items.length === 1, `Q6 GET ${getQ6.status}`);
        const getApproval = await probe("GET", `/api/v1/approvals/${approvalId("pendingQuorumPartial")}`);
        assert(getApproval.status === 200, `approval GET ${getApproval.status}`);
        const badQuery = await probe("GET", `/api/v1/tasks/${taskId("handoffQ6")}/events?limit=101`);
        assert([400, 403].includes(badQuery.status), `events limit boundary ${badQuery.status}`);
        const extraEvents = await probe("GET", `/api/v1/tasks/${taskId("handoffQ6")}/events/extra`);
        assert([403, 404].includes(extraEvents.status), `events extra ${extraEvents.status}`);
        const postEvents = await probe("POST", `/api/v1/tasks/${taskId("handoffQ6")}/events`, { body: {} });
        assert([403, 405].includes(postEvents.status), `POST events ${postEvents.status}`);
        const postQ6 = await probe("POST", `/api/v1/tasks/${taskId("handoffQ6")}/context-manifests`, { body: {} });
        assert([403, 405].includes(postQ6.status), `POST context ${postQ6.status}`);
        const delApproval = await probe("DELETE", `/api/v1/approvals/${approvalId("pendingQuorumPartial")}`);
        assert([403, 405, 501].includes(delApproval.status), `DELETE approval ${delApproval.status}`);
        const putHold = await probe("PUT", `/api/v1/tasks/${taskId("holdTask")}/hold`, { body: {} });
        assert([403, 405, 501].includes(putHold.status), `PUT hold ${putHold.status}`);
        // Rejected write probes (must not mutate; counted separately from N01).
        const badDecision = await probe("POST", "/api/v1/approvals/approval-does-not-exist/decisions", {
          body: { choice: "ACCEPT", expectedTaskRev: "1", expectedApprovalRev: "1", boundDigest: "sha256:x" },
        });
        assert([400, 403, 404].includes(badDecision.status), `bad decision ${badDecision.status}`);
        const badHold = await probe("POST", "/api/v1/tasks/task-does-not-exist/hold", {
          body: { expectedTaskRev: "1", reason: "probe" },
        });
        assert([400, 403, 404].includes(badHold.status), `bad hold ${badHold.status}`);
        const runRoute = await probe("GET", "/api/v1/runs/run-1/events");
        assert([403, 404].includes(runRoute.status), `run route ${runRoute.status}`);
        const traversal = await probe("GET", `/api/v1/tasks/..%2F..%2Fhealth/events`);
        assert([400, 403, 404].includes(traversal.status), `traversal ${traversal.status}`);
        const writes = [
          ["POST", postEvents],
          ["POST", postQ6],
          ["DELETE", delApproval],
          ["PUT", putHold],
          ["POST", badDecision],
          ["POST", badHold],
        ];
        assert(writeRequests(diag).length === 6, `A01 expected 6 write probes, got ${writeRequests(diag).length}`);
        // Unauthenticated behavior is covered by Stage 2 A01 / deploy tests / smoke
        // (the browser context always carries trusted actor headers).
        assertNoRuntimeErrors(diag, { allowedStatuses: [400, 403, 404, 405, 501], label: "S3A-A01" });
        return {
          eventsGet: getEvents.status,
          q6Get: getQ6.status,
          approvalGet: getApproval.status,
          blockedProbeRequests: writes.length,
          rejectedBlockedProbes: writes.map(([m, r]) => `${m}:${r.status}`),
          acceptedWrites: 0,
          note: "All 6 write probes were rejected (events/Q6 writes 403, DELETE/PUT 403/501, invalid decision/hold 400); valid decision/hold writes are verified in B03/B04/B06/B12.",
        };
      });
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B01: overview / derived insight / blocked reason / handoff summary
  // ---------------------------------------------------------------------
  await check(
    "S3A-B01",
    "Native overview: server fields, derived where/waiting/next advisory, blockedReason for expired/lease-blocked tasks, degraded unsupported SOP, empty handoff; read-only",
    "P0",
    async () => {
      const running = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "running", name: "running" }, state);
        await settle(page, { waitMs: 400 });
        const dom = await readWorkbench(page);
        assertWorkbenchSurface(dom, "running");
        const runningHumanTitle = await scenarioNameFor("running");
        assert(runningHumanTitle, "running scenario name unavailable");
        assert(dom.title === runningHumanTitle, `running human title ${dom.title} != ${runningHumanTitle}`);
        assert(dom.rawTitle === "Refine timeline filters", `running raw title ${dom.rawTitle}`);
        assert(dom.overview.fields.title === "Refine timeline filters", `overview title field ${dom.overview.fields.title}`);
        assert(/RUNNING|Running/i.test(dom.overview.fields.phase), `overview phase ${dom.overview.fields.phase}`);
        assert(dom.overview.fields.goalVersion === "v1", `goalVersion ${dom.overview.fields.goalVersion}`);
        assert(dom.overview.fields.runId === "run-2", `runId ${dom.overview.fields.runId}`);
        assert(dom.overview.fields.epoch === "1", `epoch ${dom.overview.fields.epoch}`);
        assert(dom.overview.fields.node === "N10", `node ${dom.overview.fields.node}`);
        assert(/frontend/i.test(dom.overview.fields.scenario), `scenario ${dom.overview.fields.scenario}`);
        assert(dom.overview.fields.creator === "carol@example.com", `creator ${dom.overview.fields.creator}`);
        assert(/2026-12-24/.test(dom.overview.fields.updatedAt), `updatedAt ${dom.overview.fields.updatedAt}`);
        // Stage 8: default derived copy is human-only; raw S40 remains in
        // Technical details and the hidden overview compat fields.
        assert(/in progress|node is working/i.test(dom.overview.where), `where ${dom.overview.where}`);
        assert(/node is working|working on this task/i.test(dom.overview.waiting), `waiting ${dom.overview.waiting}`);
        assert(/S40|实施/.test(dom.overview.technicalFields.currentStage || ""), `raw technical currentStage ${dom.overview.technicalFields.currentStage}`);
        assert(/S40|实施/.test(dom.overview.fields.currentStage || ""), `raw compat currentStage ${dom.overview.fields.currentStage}`);
        assert(dom.overview.next.length > 0, "next step empty");
        assert(dom.overview.blocked.exists === false, "blocked reason shown for healthy running task");
        assert(dom.overview.hold.exists && dom.overview.hold.available === "true" && dom.overview.hold.buttonVisible && dom.overview.hold.enabled && dom.overview.hold.inlineForm === false, `hold ready (6B: default reason lives in shared confirm) ${JSON.stringify(dom.overview.hold)}`);
        const holdRunning = assertHoldGating(dom, "running", { available: true });
        assert(dom.legacy.controlsLabelVisible === false, "running legacy controls label should be hidden in native default");
        assert(Object.values(dom.legacy.legacyControlCards).every((v) => v === false), `running legacy control cards should be hidden: ${JSON.stringify(dom.legacy.legacyControlCards)}`);
        assert((dom.overview.handoffSummary.exists && dom.overview.handoffSummary.state === "none") || dom.handoff.disclosure?.visible === false, `running handoff summary should be none/hidden: ${JSON.stringify({ hs: dom.overview.handoffSummary, disc: dom.handoff.disclosure })}`);
        assert(dom.approvals.rows.length === 0 && dom.approvals.empty.length > 0, "running approvals should be empty");
        assert(dom.activity.state === "ok" && dom.activity.rows.length >= 6, `running activity ${dom.activity.state}/${dom.activity.rows.length}`);
        assert(dom.context.state === "empty" && dom.context.empty.length > 0, "running Q6 should be empty");
        assert((dom.handoff.hidden === true || dom.handoff.disclosure?.hidden === true || dom.handoff.disclosure?.visible === false) && dom.handoff.state === "none", `running handoff should be hidden/none: ${JSON.stringify({ h: dom.handoff.hidden, s: dom.handoff.state, d: dom.handoff.disclosure })}`);
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "running overview wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B01 running" });
        return {
          title: dom.title,
          phase: dom.overview.fields.phase,
          where: dom.overview.where,
          waiting: dom.overview.waiting,
          next: dom.overview.next,
          holdReason: dom.overview.hold.reason,
          holdGating: holdRunning,
          legacyControlCards: dom.legacy.legacyControlCards,
          activityRows: dom.activity.rows.length,
        };
      });

      const expired = await withPage("alice", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "finalExpired", approvalKey: "finalExpired", name: "expired" }, state);
        await settle(page, { waitMs: 400 });
        const dom = await readWorkbench(page);
        assertWorkbenchSurface(dom, "finalExpired");
        assert(dom.overview.blocked.exists && dom.overview.blocked.code === "APPROVAL_EXPIRED", `expired blocked ${JSON.stringify(dom.overview.blocked)}`);
        assert(/blocked|expired/i.test(dom.overview.blocked.text), `expired blocked human text ${dom.overview.blocked.text}`);
        assert(/S70|验收/.test(dom.overview.fields.currentStage) && /UNVERIFIED/i.test(dom.overview.fields.currentStage), `expired current stage ${dom.overview.fields.currentStage}`);
        // Stage 8 hero copy is human-only; the blocked code stays on the
        // blocked banner (asserted above) and raw state stays in compat.
        assert(/no approval is waiting|blocked|expired/i.test(dom.overview.waiting), `expired waiting ${dom.overview.waiting}`);
        assert(/waiting for the server|resolve|blocked|expired/i.test(dom.overview.next), `expired next ${dom.overview.next}`);
        assert(dom.approvals.rows.length === 1 && dom.approvals.rows[0].effectiveState === "EXPIRED", "expired row");
        assert(dom.approvals.detail.state === "EXPIRED" && dom.approvals.detail.executable === "false" && dom.approvals.detail.canDecide === "false", "expired detail state");
        assert(dom.approvals.detail.notExecutable.exists && dom.approvals.detail.notExecutable.value === "false", "expired not-executable warning");
        const holdExpired = assertHoldGating(dom, "finalExpired", { available: false });
        assert(dom.legacy.legacyControlsArea === false && dom.legacy.legacyControlsEmptyAttr === "true", "finalExpired legacy-controls wrapper should be hidden in native default");
        assert(dom.approvals.detail.choices.length === 0 && dom.approvals.detail.blockedReason.exists && /expired/i.test(dom.approvals.detail.blockedReason.text), `expired non-decidable surface ${JSON.stringify({ choices: dom.approvals.detail.choices, blocked: dom.approvals.detail.blockedReason })}`);
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "expired overview wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B01 expired" });
        return { blocked: dom.overview.blocked, currentStage: dom.overview.fields.currentStage, waiting: dom.overview.waiting, holdGating: holdExpired, legacyControlCards: dom.legacy.legacyControlCards };
      });

      const blocked = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "blockedLease", name: "blocked" }, state);
        await settle(page, { waitMs: 400 });
        const dom = await readWorkbench(page);
        assertWorkbenchSurface(dom, "blockedLease");
        assert(dom.overview.blocked.exists && dom.overview.blocked.code === "LEASE_EXPIRED", `lease blocked ${JSON.stringify(dom.overview.blocked)}`);
        assert(/S10/.test(dom.overview.fields.currentStage) && /BLOCKED/i.test(dom.overview.fields.currentStage), `lease currentStage ${dom.overview.fields.currentStage}`);
        assert(/blocked|expired/i.test(dom.overview.blocked.text), `lease blocked hero ${dom.overview.blocked.text}`);
        assert(/node is working|blocked|no approval is waiting/i.test(dom.overview.waiting), `lease waiting ${dom.overview.waiting}`);
        const holdBlocked = assertHoldGating(dom, "blockedLease", { available: true });
        assert(dom.approvals.rows.length === 0, "lease-blocked approvals should be empty");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "lease-blocked wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B01 blocked" });
        return { blocked: dom.overview.blocked, currentStage: dom.overview.fields.currentStage, holdGating: holdBlocked };
      });

      const degraded = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "legacyUnsupported", name: "degraded" }, state);
        await settle(page, { waitMs: 400 });
        const dom = await readWorkbench(page);
        assertWorkbenchSurface(dom, "legacyUnsupported");
        assert(/UNSUPPORTED|unavailable|SOP/i.test(dom.overview.fields.sopState), `degraded sopState ${dom.overview.fields.sopState}`);
        assert(dom.overview.fields.currentStage === "—" || /not available|unavailable|—/i.test(dom.overview.fields.currentStage), `degraded currentStage ${dom.overview.fields.currentStage}`);
        assert(dom.overview.fields.runId === "—" && dom.overview.fields.epoch === "—", `degraded run/epoch ${dom.overview.fields.runId}/${dom.overview.fields.epoch}`);
        assert(dom.overview.blocked.exists === false, "degraded task should not fabricate blocked reason");
        const holdDegraded = assertHoldGating(dom, "legacyUnsupported", { available: false });
        assert(dom.legacy.legacyControlsArea === false && dom.legacy.legacyControlsEmptyAttr === "true", "degraded QUEUED task should hide empty legacy-controls wrapper");
        assert(dom.overview.handoffSummary.state === "none", "degraded handoff summary should be none");
        assert(dom.approvals.rows.length === 0 && dom.approvals.empty.length > 0, "degraded approvals empty");
        assert(dom.handoff.hidden === true, "degraded handoff should be hidden");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "degraded wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B01 degraded" });
        return { sopState: dom.overview.fields.sopState, where: dom.overview.where, waiting: dom.overview.waiting, next: dom.overview.next, holdGating: holdDegraded, legacyControlsEmpty: dom.legacy.legacyControlsEmptyAttr };
      });
      artifacts.workbench = { overview: running, expired, blocked, degraded };
      return artifacts.workbench;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B02: approvals list / detail / preview / choices / governance
  // ---------------------------------------------------------------------
  await check(
    "S3A-B02",
    "Approvals native surface: business labels, quorum/expiry/executable, preview ok/none, server choices only, decisions list, self/already-decided/expired/decided governance; no auto-decision/writes",
    "P0",
    async () => {
      const partial = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "pendingQuorumPartial", approvalKey: "pendingQuorumPartial", name: "partial" }, state);
        await settle(page, { waitMs: 400 });
        const dom = await readWorkbench(page);
        assertWorkbenchSurface(dom, "pendingQuorumPartial");
        assert(dom.approvals.rows.length === 1, `partial rows ${dom.approvals.rows.length}`);
        const row = dom.approvals.rows[0];
        assert(row.id === approvalId("pendingQuorumPartial") && row.kind === "FINAL" && row.state === "PENDING" && row.executable === "true" && row.selected === "true", `partial row ${JSON.stringify(row)}`);
        assert(/acceptance|final/i.test(row.kindLabel), `partial kind label ${row.kindLabel}`);
        assert(/2/.test(row.quorum) && /1/.test(row.quorum), `partial quorum ${row.quorum}`);
        assert(row.expiry.length > 0 && /s|min|h|expired/i.test(row.expiry), `partial expiry ${row.expiry}`);
        const detail = dom.approvals.detail;
        assert(detail.exists && detail.id === approvalId("pendingQuorumPartial") && detail.state === "PENDING" && detail.executable === "true" && detail.canDecide === "true", `partial detail ${JSON.stringify({ id: detail.id, state: detail.state, can: detail.canDecide })}`);
        // Stage 8: the default preflight still shows a short bound digest; the
        // full digest now lives in the default-closed Technical details grid.
        assert(detail.preflightBoundDigest && detail.preflightBoundDigest.length <= 40, `short preflight bound digest ${detail.preflightBoundDigest}`);
        assert(detail.preflightBoundDigestFull && /^sha256:[0-9a-f]+$/.test(detail.preflightBoundDigestFull), `full preflight bound digest ${detail.preflightBoundDigestFull}`);
        assert(detail.fields.boundDigest === detail.preflightBoundDigestFull, `technical bound digest ${detail.fields.boundDigest} != ${detail.preflightBoundDigestFull}`);
        // Stage 8: the default detail heading is human ("Final result awaiting
        // acceptance"); the raw approval id lives in Technical details.
        assert(detail.title.length > 0, "detail human title missing");
        assert(detail.fields.approvalId === approvalId("pendingQuorumPartial"), `technical approval id ${detail.fields.approvalId}`);
        assert(detail.decisions.length === 1 && detail.decisions[0].actor === "erin@example.com" && detail.decisions[0].choice === "ACCEPT", `partial decisions ${JSON.stringify(detail.decisions)}`);
        assert(detail.choices.length === 2 && detail.choices.some((c) => c.choice === "ACCEPT" && !c.disabled) && detail.choices.some((c) => c.choice === "RETURN" && !c.disabled), `partial choices ${JSON.stringify(detail.choices)}`);
        assert(detail.selfWarning.exists === false && detail.alreadyDecided.exists === false, "carol should not be self/already-decided");
        assert(detail.makerChecker.canDecide === "true" && /enabled/i.test(detail.makerChecker.text), `carol partial maker-checker note ${JSON.stringify(detail.makerChecker)}`);
        assert(detail.preview.state === "ok" && detail.preview.files.length === 1, `partial preview ${detail.preview.state}/${detail.preview.files.length}`);
        assert(detail.preview.files[0].path === "web/index.html" && detail.preview.files[0].status === "MODIFIED", "partial preview file");
        assert(/Updated footer copy/.test(detail.preview.files[0].diff) && /Old footer copy/.test(detail.preview.files[0].diff), "partial preview diff");
        assert(/advisory/i.test(detail.preview.note), "preview advisory note missing");
        assert(detail.preview.fields.workspaceRev === "W1" && detail.preview.fields.fileCount === "1", `preview summary ${JSON.stringify(detail.preview.fields)}`);
        assert(!/"artifactRef"|"workspacePreview"|"diff":|"manifest":|base64/i.test(detail.text), "raw artifact/manifest/preview JSON rendered");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "approval detail open wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B02 partial" });
        return {
          row: { kind: row.kind, kindLabel: row.kindLabel, quorum: row.quorum, expiry: row.expiry },
          detail: { id: detail.id, state: detail.state, boundDigest: detail.fields.boundDigest, decisions: detail.decisions, choices: detail.choices },
          preview: { state: detail.preview.state, files: detail.preview.files.map((f) => f.path) },
        };
      });

      const a1 = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "a1Pending", approvalKey: "a1Pending", name: "a1" }, state);
        await settle(page, { waitMs: 350 });
        const dom = await readWorkbench(page);
        assertWorkbenchSurface(dom, "a1Pending");
        const row = dom.approvals.rows[0];
        const detail = dom.approvals.detail;
        assert(row.kind === "CORRECTION" && /correct/i.test(row.kindLabel), `A1 row kind ${row.kind}/${row.kindLabel}`);
        assert(/2/.test(row.quorum) && /0/.test(row.quorum), `A1 quorum ${row.quorum}`);
        assert(detail.state === "PENDING" && detail.executable === "true" && detail.canDecide === "true", "A1 detail state");
        assert(JSON.stringify(detail.choices.map((c) => c.choice)) === JSON.stringify(["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]), `A1 choices ${JSON.stringify(detail.choices)}`);
        assert(detail.choices.every((c) => !c.disabled), "A1 choices should be enabled for carol");
        assert(detail.preview.state === "none" && detail.preview.malformed === "", "A1 preview should be none");
        assert(detail.selfWarning.exists === false && detail.alreadyDecided.exists === false, "A1 should not warn for carol");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "A1 wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B02 a1" });
        return { row: { kind: row.kind, kindLabel: row.kindLabel, quorum: row.quorum }, choices: detail.choices.map((c) => c.choice), preview: detail.preview.state };
      });

      const self = await withPage("alice", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "pendingMaker", approvalKey: "pendingMaker", name: "self" }, state);
        await settle(page, { waitMs: 350 });
        const dom = await readWorkbench(page);
        assertWorkbenchSurface(dom, "pendingMaker self");
        const detail = dom.approvals.detail;
        assert(detail.state === "PENDING" && detail.executable === "true" && detail.canDecide === "false", `self detail ${detail.state}/${detail.executable}/${detail.canDecide}`);
        assert(detail.selfWarning.exists && detail.selfWarning.selfBlocked === "true", "self warning missing for creator alice");
        assert(detail.alreadyDecided.exists === false, "self should not be already-decided");
        assert(detail.makerChecker.exists === false, "self view must not duplicate maker-checker note alongside the merged self warning");
        assert(detail.selfWarning.makerChecker === "true", "merged self warning should carry data-maker-checker=true");
        assert(/creator|self-approve|another approver/i.test(detail.selfWarning.text), `self warning copy ${detail.selfWarning.text}`);
        // Stage 8: a non-decidable approval renders a plain blocked reason
        // instead of disabled choice buttons. The denial is preserved by the
        // absent choices + self warning + blocked sentence.
        assert(detail.choices.length === 0, `self state should not render choice buttons: ${JSON.stringify(detail.choices)}`);
        assert(detail.blockedReason.exists && /created this task|another approver|self/i.test(detail.blockedReason.text), `self blocked reason ${JSON.stringify(detail.blockedReason)}`);
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "self page wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B02 self" });
        return { selfWarning: detail.selfWarning.text, choices: detail.choices.map((c) => ({ choice: c.choice, disabled: c.disabled, denial: c.denial })) };
      });

      const nonSelf = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "pendingMaker", approvalKey: "pendingMaker", name: "nonSelf" }, state);
        await settle(page, { waitMs: 350 });
        const dom = await readWorkbench(page);
        const detail = dom.approvals.detail;
        assert(detail.canDecide === "true" && detail.selfWarning.exists === false, "carol should be able to decide pendingMaker");
        assert(detail.makerChecker.exists && detail.makerChecker.canDecide === "true" && /enabled/i.test(detail.makerChecker.text), `carol pendingMaker maker-checker note ${JSON.stringify(detail.makerChecker)}`);
        assert(detail.choices.length === 2 && detail.choices.every((c) => !c.disabled), "non-self choices should be enabled");
        assert(detail.preview.state === "ok" && detail.preview.files.length === 1, "pendingMaker preview missing");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "non-self page wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B02 nonSelf" });
        return { choices: detail.choices.map((c) => c.choice), preview: detail.preview.state };
      });

      const erin = await withPage("erin", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "a2Decision", approvalKey: "a2Decision", name: "erin" }, state);
        await settle(page, { waitMs: 350 });
        const dom = await readWorkbench(page);
        assertWorkbenchSurface(dom, "a2Decision erin");
        const detail = dom.approvals.detail;
        assert(detail.state === "PENDING" && detail.canDecide === "false", `already-decided detail ${detail.state}/${detail.canDecide}`);
        assert(detail.alreadyDecided.exists && detail.alreadyDecided.value === "true", "already-decided warning missing for erin");
        assert(detail.decisions.some((d) => d.actor === "erin@example.com" && d.choice === "ACCEPT"), "erin decision row missing");
        // Stage 8: disabled choice buttons are replaced by no choices + an
        // explicit blocked reason (already-decided); the warning still shows.
        assert(detail.choices.length === 0, "already-decided state should not render choice buttons");
        assert(detail.blockedReason.exists && /already/i.test(detail.blockedReason.text), `already-decided blocked reason ${JSON.stringify(detail.blockedReason)}`);
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "already-decided page wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B02 erin" });
        return { alreadyDecided: detail.alreadyDecided.text, choices: detail.choices.map((c) => ({ choice: c.choice, disabled: c.disabled, denial: c.denial })) };
      });

      const carolA2 = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "a2Decision", approvalKey: "a2Decision", name: "carolA2" }, state);
        await settle(page, { waitMs: 350 });
        const dom = await readWorkbench(page);
        const detail = dom.approvals.detail;
        assert(detail.state === "PENDING" && detail.canDecide === "true" && detail.alreadyDecided.exists === false, "carol should be able to finish a2 quorum");
        assert(detail.choices.every((c) => !c.disabled), "carol A2 choices should be enabled");
        assert(detail.decisions.length === 1 && detail.decisions[0].actor === "erin@example.com", "a2 prior decision");
        return { choices: detail.choices.map((c) => c.choice), decisions: detail.decisions };
      });

      const expired = await withPage("alice", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "finalExpired", approvalKey: "finalExpired", name: "expired" }, state);
        await settle(page, { waitMs: 350 });
        const dom = await readWorkbench(page);
        const detail = dom.approvals.detail;
        assert(detail.state === "EXPIRED" && detail.executable === "false" && detail.canDecide === "false", "expired detail state");
        assert(detail.notExecutable.exists && detail.notExecutable.value === "false", "expired not-executable warning");
        assert(detail.choices.length === 0 && detail.blockedReason.exists && /expired/i.test(detail.blockedReason.text), `expired Stage 8 surface ${JSON.stringify({ choices: detail.choices, blocked: detail.blockedReason })}`);
        assert(decisionPosts(diag).length === 0, "expired page auto-decided");
        return { state: detail.state, choices: detail.choices.map((c) => ({ choice: c.choice, disabled: c.disabled, denial: c.denial })) };
      });

      const decided = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "done", approvalKey: "done", name: "decided" }, state);
        await settle(page, { waitMs: 350 });
        const dom = await readWorkbench(page);
        assertWorkbenchSurface(dom, "done");
        const detail = dom.approvals.detail;
        assert(detail.state === "DECIDED" && detail.executable === "false" && detail.canDecide === "false", "decided detail state");
        assert(detail.decisions.length === 1 && detail.decisions[0].actor === "erin@example.com" && detail.decisions[0].choice === "ACCEPT", "decided decisions list");
        assert(detail.choices.length === 0 && detail.outcome.length > 0, `decided Stage 8 surface ${JSON.stringify({ choices: detail.choices, outcome: detail.outcome })}`);
        assert(detail.preview.state === "none", "done preview should be none");
        assert(/DONE|Done/i.test(dom.overview.fields.phase), `done phase ${dom.overview.fields.phase}`);
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "decided page wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B02 decided" });
        return { state: detail.state, decisions: detail.decisions, choices: detail.choices.map((c) => c.disabled), phase: dom.overview.fields.phase };
      });

      const noPreview = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "doubleClick", approvalKey: "doubleClick", name: "noPreview" }, state);
        await settle(page, { waitMs: 300 });
        const dom = await readWorkbench(page);
        const detail = dom.approvals.detail;
        assert(detail.preview.state === "none", `doubleClick preview ${detail.preview.state}`);
        assert(detail.choices.length === 2 && detail.choices.every((c) => !c.disabled), "doubleClick choices should be enabled for carol");
        assert(decisionPosts(diag).length === 0, "doubleClick page auto-decided");
        return { preview: detail.preview.state, choices: detail.choices.map((c) => c.choice) };
      });

      artifacts.approvals = { partial, a1, self, nonSelf, erin, carolA2, expired, decided, noPreview };
      return artifacts.approvals;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B03: real A1 CORRECT decision, partial 1/2 then final 2/2
  // ---------------------------------------------------------------------
  await check(
    "S3A-B03",
    "Real A1 CORRECT via native UI: carol partial 1/2 PENDING notice + disabled controls, then erin final 2/2 DECIDED/CORRECTING; POST body/idempotency parity, server-authoritative, no optimistic/auto",
    "P0",
    async () => {
      const approvalKey = "a1Decision";
      const aid = approvalId(approvalKey);
      const tid = taskId(approvalKey);
      const before = (await apiFetch("carol", `/v1/approvals/${aid}`)).body;
      assert(before.state === "PENDING" && before.decisionCount === 0 && before.requiredApprovals === 2, "A1 initial state");
      const captured = [];
      const partial = await withPage("carol", {}, async (page, diag) => {
        page.on("request", (request) => {
          if (request.method() === "POST" && request.url().includes(`/approvals/${aid}/decisions`)) {
            captured.push({ body: JSON.parse(request.postData() || "{}"), idem: request.headers()["idempotency-key"] || "" });
          }
        });
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: approvalKey, approvalKey, name: "a1-carol" }, state);
        await settle(page, { waitMs: 300 });
        const beforeClick = await readWorkbench(page);
        assert(beforeClick.approvals.detail.canDecide === "true", "carol cannot decide A1");
        assert(decisionPosts(diag).length === 0, "A1 auto-decided before click");
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="CORRECT"]').click();
        await page.waitForFunction(
          () => document.querySelector("#consoleDecisionNotice")?.getAttribute("data-partial") === "true",
          null,
          { timeout: 25000 }
        );
        await settle(page, { waitMs: 500 });
        const dom = await readWorkbench(page);
        assert(dom.approvals.detail.state === "PENDING" && dom.approvals.detail.canDecide === "false", `A1 partial detail ${dom.approvals.detail.state}/${dom.approvals.detail.canDecide}`);
        assert(dom.approvals.detail.decisions.length === 1 && dom.approvals.detail.decisions[0].actor === "carol@example.com" && dom.approvals.detail.decisions[0].choice === "CORRECT", `A1 partial decisions ${JSON.stringify(dom.approvals.detail.decisions)}`);
        assert(dom.approvals.detail.choices.every((c) => c.disabled), "A1 partial choices should be disabled after carol decided");
        assert(dom.approvals.detail.choices.every((c) => /ALREADY|already|SELF|self/i.test(`${c.denial} ${c.ariaLabel}`)), "A1 partial denial should be already-decided");
        assert(dom.approvals.detail.notice.exists && dom.approvals.detail.notice.partial === "true", "A1 partial notice missing");
        assert(/1/.test(dom.approvals.detail.notice.text) && /2/.test(dom.approvals.detail.notice.text), `A1 partial notice text ${dom.approvals.detail.notice.text}`);
        assert(dom.approvals.detail.decisionError.exists === false, "A1 partial should not show error");
        assert(decisionPosts(diag).length === 1, `A1 carol decision POSTs ${decisionPosts(diag).length}`);
        assert(writeRequests(diag).length === 1, `A1 carol writes ${writeRequests(diag).length}`);
        assertNoRuntimeErrors(diag, { label: "S3A-B03 carol" });
        const serverApproval = (await apiFetch("carol", `/v1/approvals/${aid}`)).body;
        assert(serverApproval.state === "PENDING" && serverApproval.decisionCount === 1 && serverApproval.approvalsRemaining === 1, "A1 server partial state");
        const serverTask = (await apiFetch("carol", `/v1/tasks/${tid}`)).body;
        assert(serverTask.phase === "WAITING_DECISION", `A1 server task phase ${serverTask.phase}`);
        const q9 = (await apiFetch("carol", `/v1/tasks/${tid}/sop`)).body;
        assert(q9.sopState === "ACTIVE" && q9.currentStage.stageId === "S50", "A1 Q9 stage");
        assert(q9.currentStage.state === "WAITING", `A1 Q9 state ${q9.currentStage.state}`);
        return {
          state: dom.approvals.detail.state,
          decisions: dom.approvals.detail.decisions,
          notice: dom.approvals.detail.notice.text,
          server: { approvalState: serverApproval.state, decisionCount: serverApproval.decisionCount, remaining: serverApproval.approvalsRemaining, taskPhase: serverTask.phase },
        };
      });

      const final = await withPage("erin", {}, async (page, diag) => {
        const capturedErin = [];
        page.on("request", (request) => {
          if (request.method() === "POST" && request.url().includes(`/approvals/${aid}/decisions`)) {
            capturedErin.push({ body: JSON.parse(request.postData() || "{}"), idem: request.headers()["idempotency-key"] || "" });
          }
        });
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: approvalKey, approvalKey, name: "a1-erin" }, state);
        await settle(page, { waitMs: 350 });
        const beforeClick = await readWorkbench(page);
        assert(beforeClick.approvals.detail.state === "PENDING" && beforeClick.approvals.detail.canDecide === "true", "erin cannot decide A1");
        assert(beforeClick.approvals.detail.decisions.length === 1, "A1 partial decision not visible to erin");
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="CORRECT"]').click();
        await page.waitForFunction(
          () => document.querySelector("#consoleDecisionNotice")?.getAttribute("data-partial") === "false",
          null,
          { timeout: 25000 }
        );
        await settle(page, { waitMs: 500 });
        const dom = await readWorkbench(page);
        assert(dom.approvals.detail.state === "DECIDED" && dom.approvals.detail.canDecide === "false", `A1 final detail ${dom.approvals.detail.state}/${dom.approvals.detail.canDecide}`);
        assert(dom.approvals.detail.decisions.length === 2, `A1 final decisions ${dom.approvals.detail.decisions.length}`);
        assert(dom.approvals.detail.decisions.some((d) => d.actor === "carol@example.com" && d.choice === "CORRECT") && dom.approvals.detail.decisions.some((d) => d.actor === "erin@example.com" && d.choice === "CORRECT"), "A1 final decisions actors");
        assert(dom.approvals.detail.choices.every((c) => c.disabled), "A1 final choices should be disabled");
        assert(dom.approvals.detail.notice.exists && dom.approvals.detail.notice.partial === "false", "A1 final notice missing");
        assert(/CORRECTING|Correcting/i.test(dom.approvals.detail.notice.text), `A1 final notice text ${dom.approvals.detail.notice.text}`);
        assert(/S40/.test(dom.overview.fields.currentStage), `A1 final currentStage ${dom.overview.fields.currentStage}`);
        assert(decisionPosts(diag).length === 1, `A1 erin decision POSTs ${decisionPosts(diag).length}`);
        assert(writeRequests(diag).length === 1, `A1 erin writes ${writeRequests(diag).length}`);
        assertNoRuntimeErrors(diag, { label: "S3A-B03 erin" });
        const serverApproval = (await apiFetch("erin", `/v1/approvals/${aid}`)).body;
        assert(serverApproval.state === "DECIDED" && serverApproval.decisionCount === 2 && serverApproval.approvalsRemaining === 0, "A1 server final state");
        const serverTask = (await apiFetch("erin", `/v1/tasks/${tid}`)).body;
        assert(serverTask.phase === "CORRECTING", `A1 server final task phase ${serverTask.phase}`);
        const q9 = (await apiFetch("erin", `/v1/tasks/${tid}/sop`)).body;
        assert(q9.sopState === "ACTIVE" && q9.currentStage.stageId === "S40" && q9.currentStage.state === "ACTIVE", `A1 final Q9 ${JSON.stringify(q9.currentStage)}`);
        return {
          state: dom.approvals.detail.state,
          decisions: dom.approvals.detail.decisions,
          notice: dom.approvals.detail.notice.text,
          captured: capturedErin,
          server: { approvalState: serverApproval.state, decisionCount: serverApproval.decisionCount, taskPhase: serverTask.phase, q9: q9.currentStage },
        };
      });

      // POST body / Idempotency-Key parity on both decisions.
      const expectedFirstTaskRev = String((await apiFetch("carol", `/v1/tasks/${tid}`)).body.rev ?? "");
      assert(captured.length === 1, `A1 carol captured ${captured.length}`);
      const body1 = captured[0].body;
      assert(body1.choice === "CORRECT", `A1 carol body choice ${body1.choice}`);
      assert(body1.expectedTaskRev === "5" && body1.expectedApprovalRev === "1", `A1 carol body revs ${JSON.stringify(body1)}`);
      assert(/^sha256:/.test(body1.boundDigest || ""), "A1 carol boundDigest missing");
      assert(captured[0].idem === `ui-decision:${aid}:CORRECT:1:5`, `A1 carol idempotency ${captured[0].idem}`);
      assert(final.captured.length === 1, `A1 erin captured ${final.captured.length}`);
      const body2 = final.captured[0].body;
      assert(body2.choice === "CORRECT" && body2.expectedTaskRev === "5" && body2.expectedApprovalRev === "2", `A1 erin body ${JSON.stringify(body2)}`);
      assert(final.captured[0].idem === `ui-decision:${aid}:CORRECT:2:5`, `A1 erin idempotency ${final.captured[0].idem}`);
      artifacts.decisions.a1 = { partial, final, body1: { ...body1, boundDigest: "sha256:<bound>" }, idem1: captured[0].idem, idem2: final.captured[0].idem };
      return artifacts.decisions.a1;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B04: real A2 FINAL ACCEPT partial→final quorum
  // ---------------------------------------------------------------------
  await check(
    "S3A-B04",
    "Real A2 ACCEPT via native UI: carol finishes 1/2→2/2 quorum, DECIDED/DONE, decisions list, notice, POST body/idempotency parity, no optimistic/auto",
    "P0",
    async () => {
      const aid = approvalId("a2Decision");
      const tid = taskId("a2Decision");
      const captured = [];
      const result = await withPage("carol", {}, async (page, diag) => {
        page.on("request", (request) => {
          if (request.method() === "POST" && request.url().includes(`/approvals/${aid}/decisions`)) {
            captured.push({ body: JSON.parse(request.postData() || "{}"), idem: request.headers()["idempotency-key"] || "" });
          }
        });
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "a2Decision", approvalKey: "a2Decision", name: "a2" }, state);
        await settle(page, { waitMs: 350 });
        const beforeClick = await readWorkbench(page);
        assert(beforeClick.approvals.detail.state === "PENDING" && beforeClick.approvals.detail.canDecide === "true", "carol cannot decide A2");
        assert(beforeClick.approvals.detail.decisions.length === 1 && beforeClick.approvals.detail.decisions[0].actor === "erin@example.com", "A2 initial erin decision");
        assert(decisionPosts(diag).length === 0, "A2 auto-decided before click");
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="ACCEPT"]').click();
        await page.waitForFunction(
          () => document.querySelector("#consoleDecisionNotice")?.getAttribute("data-partial") === "false",
          null,
          { timeout: 25000 }
        );
        await settle(page, { waitMs: 500 });
        const dom = await readWorkbench(page);
        assert(dom.approvals.detail.state === "DECIDED" && dom.approvals.detail.canDecide === "false", `A2 final detail ${dom.approvals.detail.state}/${dom.approvals.detail.canDecide}`);
        assert(dom.approvals.detail.decisions.length === 2 && dom.approvals.detail.decisions.some((d) => d.actor === "carol@example.com" && d.choice === "ACCEPT") && dom.approvals.detail.decisions.some((d) => d.actor === "erin@example.com" && d.choice === "ACCEPT"), `A2 final decisions ${JSON.stringify(dom.approvals.detail.decisions)}`);
        assert(dom.approvals.detail.choices.every((c) => c.disabled), "A2 final choices should be disabled");
        assert(dom.approvals.detail.notice.exists && dom.approvals.detail.notice.partial === "false", "A2 final notice missing");
        assert(/DONE|Done/i.test(dom.approvals.detail.notice.text), `A2 notice ${dom.approvals.detail.notice.text}`);
        assert(/DONE|Done/i.test(dom.overview.fields.phase), `A2 overview phase ${dom.overview.fields.phase}`);
        assert(/S80/.test(dom.overview.fields.currentStage), `A2 currentStage ${dom.overview.fields.currentStage}`);
        assert(dom.approvals.detail.decisionError.exists === false, "A2 should not show error");
        assert(decisionPosts(diag).length === 1, `A2 decision POSTs ${decisionPosts(diag).length}`);
        assert(writeRequests(diag).length === 1, `A2 writes ${writeRequests(diag).length}`);
        assertNoRuntimeErrors(diag, { label: "S3A-B04" });
        const serverApproval = (await apiFetch("carol", `/v1/approvals/${aid}`)).body;
        assert(serverApproval.state === "DECIDED" && serverApproval.decisionCount === 2 && serverApproval.approvalsRemaining === 0, "A2 server approval");
        const serverTask = (await apiFetch("carol", `/v1/tasks/${tid}`)).body;
        assert(serverTask.phase === "DONE", `A2 server task phase ${serverTask.phase}`);
        const q9 = (await apiFetch("carol", `/v1/tasks/${tid}/sop`)).body;
        assert(q9.sopState === "DONE" && q9.currentStage.stageId === "S80" && q9.currentStage.state === "PASSED", "A2 Q9 DONE/S80");
        const q10 = (await apiFetch("carol", `/v1/tasks/${tid}/evidence-bundles`)).body;
        assert(q10.bundles.length === 1 && q10.bundles[0].acceptanceEligible === true, "A2 Q10 eligible");
        return {
          state: dom.approvals.detail.state,
          decisions: dom.approvals.detail.decisions,
          notice: dom.approvals.detail.notice.text,
          overviewPhase: dom.overview.fields.phase,
          server: { approvalState: serverApproval.state, decisionCount: serverApproval.decisionCount, taskPhase: serverTask.phase, q9: q9.currentStage, eligible: q10.bundles[0].acceptanceEligible },
        };
      });
      assert(captured.length === 1, `A2 captured ${captured.length}`);
      const body = captured[0].body;
      assert(body.choice === "ACCEPT" && body.expectedTaskRev === "5" && body.expectedApprovalRev === "2", `A2 body ${JSON.stringify(body)}`);
      assert(/^sha256:/.test(body.boundDigest || ""), "A2 boundDigest missing");
      assert(captured[0].idem === `ui-decision:${aid}:ACCEPT:2:5`, `A2 idempotency ${captured[0].idem}`);
      artifacts.decisions.a2 = { result, body: { ...body, boundDigest: "sha256:<bound>" }, idem: captured[0].idem };
      return artifacts.decisions.a2;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B05: in-flight double-click + stale decision error retention
  // ---------------------------------------------------------------------
  await check(
    "S3A-B05",
    "Decision safety: delayed ACCEPT keeps PENDING/no-optimistic and exactly 1 POST on double-click; stale 409 maps to actionable error, retains state, refreshes to server DECIDED, no duplicate/optimistic decision",
    "P0",
    async () => {
      const tidDouble = taskId("doubleClick");
      const aidDouble = approvalId("doubleClick");
      let decisionPosts = 0;
      const doubleResult = await withPage("carol", {}, async (page, diag) => {
        await page.route("**/api/v1/approvals/*/decisions", async (route) => {
          decisionPosts += 1;
          const response = await route.fetch();
          await new Promise((resolve) => setTimeout(resolve, 1300));
          await route.fulfill({ response });
        });
        try {
          await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "doubleClick", approvalKey: "doubleClick", name: "dbl" }, state);
          await settle(page, { waitMs: 300 });
          const before = await readWorkbench(page);
          assert(before.approvals.detail.state === "PENDING" && before.approvals.detail.canDecide === "true", "doubleClick initial detail");
          await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="ACCEPT"]').click();
          await page.waitForTimeout(350);
          const during = await readWorkbench(page);
          assert(during.approvals.detail.state === "PENDING", `no-optimistic: detail state during in-flight ${during.approvals.detail.state}`);
          assert(/Awaiting|AWAITING/i.test(during.overview.fields.phase), `no-optimistic: phase during in-flight ${during.overview.fields.phase}`);
          assert(/Submitting|submitting/i.test(during.approvals.detail.status.text), `in-flight status missing: ${during.approvals.detail.status.text}`);
          assert(during.approvals.detail.notice.exists === false, "notice must not appear before server response");
          assert(during.approvals.detail.choices.length === 2 && during.approvals.detail.choices.every((c) => c.disabled), "choices must be disabled in flight");
          assert(during.approvals.detail.choices.every((c) => c.denial === "IN_FLIGHT"), `in-flight denial attrs ${JSON.stringify(during.approvals.detail.choices)}`);
          assert(during.approvals.rows.every((r) => r.selected !== "false" || true), "rows read");
          try {
            await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="ACCEPT"]').click({ timeout: 500, force: true });
          } catch {
            // Disabled button cannot be activated again; expected.
          }
          assert(decisionPosts === 1, `second click sent a duplicate POST (${decisionPosts})`);
          await page.waitForFunction(
            () => document.querySelector("#consoleDecisionNotice")?.getAttribute("data-partial") === "false",
            null,
            { timeout: 25000 }
          );
          await settle(page, { waitMs: 600 });
          const after = await readWorkbench(page);
          assert(after.approvals.detail.state === "DECIDED" && after.approvals.detail.canDecide === "false", `doubleClick final detail ${after.approvals.detail.state}`);
          assert(after.approvals.detail.decisions.length === 1 && after.approvals.detail.decisions[0].actor === "carol@example.com" && after.approvals.detail.decisions[0].choice === "ACCEPT", `doubleClick decisions ${JSON.stringify(after.approvals.detail.decisions)}`);
          assert(after.approvals.detail.notice.exists && after.approvals.detail.notice.partial === "false", "doubleClick success notice missing");
          assert(decisionPosts === 1, `double-click guard failed: ${decisionPosts} POSTs`);
          assertNoRuntimeErrors(diag, { label: "S3A-B05 double" });
          const serverApproval = (await apiFetch("carol", `/v1/approvals/${aidDouble}`)).body;
          assert(serverApproval.state === "DECIDED" && serverApproval.decisionCount === 1, "doubleClick server approval");
          const serverTask = (await apiFetch("carol", `/v1/tasks/${tidDouble}`)).body;
          assert(serverTask.phase === "DONE", "doubleClick server task DONE");
          return {
            decisionPosts,
            during: { state: during.approvals.detail.state, phase: during.overview.fields.phase, status: during.approvals.detail.status.text, choices: during.approvals.detail.choices.map((c) => ({ choice: c.choice, disabled: c.disabled, denial: c.denial })) },
            after: { state: after.approvals.detail.state, decisions: after.approvals.detail.decisions, notice: after.approvals.detail.notice.text },
            server: { approvalState: serverApproval.state, decisionCount: serverApproval.decisionCount, taskPhase: serverTask.phase },
          };
        } finally {
          await page.unroute("**/api/v1/approvals/*/decisions");
        }
      });

      // Stale 409: carol opens approval-15 (PENDING), erin decides via API,
      // then carol's stale click must map to an actionable conflict error,
      // refresh to the server state, and never optimistically add carol.
      const tidStale = taskId("staleDecision");
      const aidStale = approvalId("staleDecision");
      let staleUiPosts = 0;
      const staleResult = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "staleDecision", approvalKey: "staleDecision", name: "stale" }, state);
        await settle(page, { waitMs: 300 });
        const beforeClick = await readWorkbench(page);
        assert(beforeClick.approvals.detail.state === "PENDING" && beforeClick.approvals.detail.canDecide === "true", "stale initial detail");
        const erinTask = (await apiFetch("erin", `/v1/tasks/${tidStale}`)).body;
        const erinApproval = (await apiFetch("erin", `/v1/approvals/${aidStale}`)).body;
        const erin = await apiFetch("erin", `/v1/approvals/${aidStale}/decisions`, {
          method: "POST",
          idem: "ui-fixture-erin-stale-decision",
          body: {
            choice: "ACCEPT",
            expectedTaskRev: String(erinTask.rev),
            expectedApprovalRev: String(erinApproval.approvalRev),
            boundDigest: erinApproval.boundDigest,
            reason: "Stage 3A stale-decision fixture",
          },
        });
        assert(erin.status === 200 && erin.body.approvalState === "DECIDED" && erin.body.taskPhase === "DONE", `erin API decision failed: ${erin.status}`);
        page.on("request", (request) => {
          if (request.method() === "POST" && request.url().includes(`/approvals/${aidStale}/decisions`)) staleUiPosts += 1;
        });
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="ACCEPT"]').click();
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleDecisionError")), null, { timeout: 20000 });
        await settle(page, { waitMs: 1200 });
        const dom = await readWorkbench(page);
        assert(dom.approvals.detail.decisionError.exists, "stale 409 error not shown");
        assert(dom.approvals.detail.decisionError.role === "alert", "decision error role not alert");
        assert(dom.approvals.detail.decisionError.code === "APPROVAL_FINAL", `stale error code ${dom.approvals.detail.decisionError.code}`);
        assert(/409|conflict|no longer pending|refreshed/i.test(dom.approvals.detail.decisionError.text), `stale error text not actionable: ${dom.approvals.detail.decisionError.text}`);
        assert(dom.approvals.detail.notice.exists === false, "stale error must not show success notice");
        assert(!dom.approvals.detail.decisions.some((d) => d.actor === "carol@example.com"), `optimistic carol decision rendered: ${JSON.stringify(dom.approvals.detail.decisions)}`);
        assert(staleUiPosts === 1, `stale UI POSTs ${staleUiPosts}`);
        assert(writeRequests(diag).length === 1, `stale page writes ${writeRequests(diag).length}`);
        assertNoRuntimeErrors(diag, { allowedStatuses: [409], label: "S3A-B05 stale" });
        const serverApproval = (await apiFetch("carol", `/v1/approvals/${aidStale}`)).body;
        assert(serverApproval.state === "DECIDED" && serverApproval.decisionCount === 1 && serverApproval.decisions[0].actor === "erin@example.com", "stale server approval wrong");
        const stateAfter = dom.approvals.detail.state;
        assert(stateAfter === "DECIDED" || stateAfter === "PENDING", `unexpected stale detail state ${stateAfter}`);
        // Reload: error is cleared, server DECIDED state is authoritative.
        await page.reload({ waitUntil: "domcontentloaded" });
        await waitForStage3aScreen(page, { wait: "workbench-approval", taskKey: "staleDecision", approvalKey: "staleDecision", name: "stale-reload" }, state);
        await settle(page, { waitMs: 600 });
        const reloaded = await readWorkbench(page);
        assert(reloaded.approvals.detail.state === "DECIDED" && reloaded.approvals.detail.decisions.length === 1 && reloaded.approvals.detail.decisions[0].actor === "erin@example.com", "stale reload not server-authoritative");
        assert(reloaded.approvals.detail.decisionError.exists === false, "stale error persisted after reload");
        assert(reloaded.approvals.detail.choices.every((c) => c.disabled), "stale reload choices should be disabled");
        assert(staleUiPosts === 1, "reload sent another decision POST");
        return {
          error: dom.approvals.detail.decisionError,
          decisionPosts: staleUiPosts,
          detailStateAfterError: stateAfter,
          decisions: dom.approvals.detail.decisions,
          reloaded: { state: reloaded.approvals.detail.state, decisions: reloaded.approvals.detail.decisions, error: reloaded.approvals.detail.decisionError.exists },
          server: { approvalState: serverApproval.state, decisions: serverApproval.decisions.map((d) => d.actor) },
        };
      });
      artifacts.inFlight = { double: doubleResult, stale: staleResult };
      return artifacts.inFlight;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B06: native Hold (409 error retention → retry → HOLDING)
  // ---------------------------------------------------------------------
  await check(
    "S3A-B06",
    "Native Hold via shared confirm: 409 conflict surfaces inline confirm error, keeps phase/reason, no optimistic HOLDING; retry through shared confirm posts idempotent hold (body/expectedTaskRev/key parity), maps HOLDING/rev on refresh with notice/focus; no extra writes; legacy control cards hidden",
    "P0",
    async () => {
      const tid = taskId("holdTask");
      let holdPosts = 0;
      let first = true;
      const captured = [];
      const result = await withPage("carol", {}, async (page, diag) => {
        page.on("request", (r) => { if (r.method() === "POST" && /\/hold$/.test(new URL(r.url()).pathname)) captured.push({ url: new URL(r.url()).pathname, body: JSON.parse(r.postData() || "{}"), idem: r.headers()["idempotency-key"] || "" }); });
        await page.route("**/api/v1/tasks/*/hold", async (route) => {
          holdPosts += 1;
          if (first) {
            first = false;
            await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }) });
            return;
          }
          const response = await route.fetch();
          await new Promise((resolve) => setTimeout(resolve, 900));
          await route.fulfill({ response });
        });
        try {
          const beforeServer = (await apiFetch("carol", `/v1/tasks/${tid}`)).body;
          await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "holdTask", name: "hold" }, state);
          await settle(page, { waitMs: 400 });
          const before = await readWorkbench(page);
          assert(/Running/i.test(before.overview.fields.phase), `hold initial phase ${before.overview.fields.phase}`);
          const beforeHold = assertHoldGating(before, "hold before", { available: true });
          assert(before.overview.hold.inlineForm === false && before.overview.hold.reasonVisible === false, "inline hold form/reason present in 6B");
          const reason = "operator pause for Stage 3A check";
          // Open shared confirm; verify default reason/focus; fill and submit → 409 inline error.
          await page.locator("#consoleHoldButton").click();
          await page.waitForFunction(() => Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length > 0), null, { timeout: 10000 });
          await page.waitForTimeout(300);
          const dlgOpen = await page.evaluate(() => ({ reason: document.querySelector("#consoleConfirmReason")?.value || "", required: document.querySelector("#consoleConfirmReason")?.required ?? null, focus: document.activeElement?.id || "", kind: document.querySelector("#consoleConfirmSubmit")?.getAttribute("data-confirm-kind") || "", title: (document.querySelector("#consoleConfirmTitle")?.innerText || "").trim(), submit: (document.querySelector("#consoleConfirmSubmit")?.innerText || "").trim(), cls: document.querySelector("#consoleConfirmSubmit")?.className || "" }));
          assert(dlgOpen.kind === "hold" && dlgOpen.reason === "manual policy hold", `hold confirm initial ${JSON.stringify(dlgOpen)}`);
          assert(dlgOpen.focus === "consoleConfirmReason", `hold confirm initial focus ${dlgOpen.focus}`);
          await page.locator("#consoleConfirmReason").fill(reason);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 2); }, null, { timeout: 15000 });
          await settle(page, { waitMs: 550 });
          const errDlg = await page.evaluate(() => { const q = (s) => document.querySelector(s); return { visible: Boolean(q("#consoleConfirmDialog") && q("#consoleConfirmDialog").getClientRects().length > 0), errorText: (q("#consoleConfirmError")?.innerText || "").trim(), errorRole: q("#consoleConfirmError")?.getAttribute("role") || "", errorCode: q("#consoleConfirmError")?.getAttribute("data-code") || "", submitDisabled: Boolean(q("#consoleConfirmSubmit")?.disabled || q("#consoleConfirmSubmit")?.getAttribute("aria-disabled") === "true"), reason: q("#consoleConfirmReason")?.value || "" }; });
          assert(errDlg.errorText.length > 0 && errDlg.errorRole === "alert", `hold 409 error alert ${JSON.stringify(errDlg)}`);
          assert(/REV_CONFLICT|conflict|revision|changed/i.test(errDlg.errorCode + " " + errDlg.errorText), `hold 409 error copy ${JSON.stringify(errDlg)}`);
          assert(errDlg.reason === reason, `hold reason not preserved in dialog: ${errDlg.reason}`);
          assert(errDlg.submitDisabled === true, "hold 409 should disable submit (no replay)");
          const errored = await readWorkbench(page);
          assert(/Running/i.test(errored.overview.fields.phase), `no-optimistic: phase after hold error ${errored.overview.fields.phase}`);
          assert(errored.overview.hold.notice === "", "hold error must not show notice");
          assert(holdPosts === 1, `hold posts after error ${holdPosts}`);
          await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
          await page.waitForTimeout(400);
          assert(holdPosts === 1, "hold 409 replayed");
          // Cancel dialog; hold remains RUNNING/eligible.
          await page.locator("#consoleConfirmCancel").click();
          await page.waitForFunction(() => !document.querySelector("#consoleConfirmDialog") || document.querySelector("#consoleConfirmDialog").getClientRects().length === 0 || document.querySelector("#consoleConfirmDialog").hidden, null, { timeout: 8000 });
          await settle(page, { waitMs: 450 });
          const after409 = await readWorkbench(page);
          assertHoldGating(after409, "hold after 409 (still RUNNING)", { available: true });
          // Retry via shared confirm (second POST delayed 900ms): no optimistic HOLDING while in flight.
          await page.locator("#consoleHoldButton").click();
          await page.waitForFunction(() => Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length > 0), null, { timeout: 10000 });
          await page.waitForTimeout(250);
          await page.locator("#consoleConfirmReason").fill(reason);
          await page.locator("#consoleConfirmSubmit").click();
          await page.waitForTimeout(380);
          const during = await readWorkbench(page);
          const duringDlg = await page.evaluate(() => ({ visible: Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length > 0), submitDisabled: Boolean(document.querySelector("#consoleConfirmSubmit")?.disabled || document.querySelector("#consoleConfirmSubmit")?.getAttribute("aria-disabled") === "true"), submitBusy: document.querySelector("#consoleConfirmSubmit")?.getAttribute("aria-busy") || "" }));
          assert(/Running/i.test(during.overview.fields.phase), `no-optimistic: phase during hold in-flight ${during.overview.fields.phase}`);
          assert(!/Holding|accepted/i.test(during.overview.hold.notice), `hold accepted notice must not appear before response: ${during.overview.hold.notice}`);
          assert(duringDlg.visible && (duringDlg.submitDisabled || duringDlg.submitBusy === "true"), `in-flight confirm not locked: ${JSON.stringify(duringDlg)}`);
          await page.waitForFunction(() => { const notice = document.querySelector("#consoleHoldNotice"); return Boolean(notice && /Holding|HOLDING/i.test(notice.textContent || "")) && (!document.querySelector("#consoleConfirmDialog") || document.querySelector("#consoleConfirmDialog").getClientRects().length === 0 || document.querySelector("#consoleConfirmDialog").hidden); }, null, { timeout: 25000 });
          await settle(page, { waitMs: 700 });
          const after = await readWorkbench(page);
          assert(/Holding/i.test(after.overview.fields.phase), `hold final phase ${after.overview.fields.phase}`);
          assert(after.overview.hold.notice.length > 0 && /Holding|rev/i.test(after.overview.hold.notice), "hold accepted notice missing");
          assert(after.overview.hold.errorExists === false, "hold error persisted after success");
          const afterHold = assertHoldGating(after, "hold after HOLDING", { available: false });
          assert(/Holding/i.test(after.overview.hold.unavailableText), `hold unavailable phase copy ${after.overview.hold.unavailableText}`);
          assert(after.overview.hold.unavailablePhase === "HOLDING", `hold unavailable phase attr ${after.overview.hold.unavailablePhase}`);
          assert(after.overview.hold.notice.length > 0, "hold confirmation notice lost after form became unavailable");
          assert(after.legacy.legacyControlsArea === false && Object.values(after.legacy.legacyControlCards).every((v) => v === false), "HOLDING task legacy controls should be hidden in native default");
          assert(holdPosts === 2, `hold posts total ${holdPosts}`);
          assert(captured.length === 2, `hold captured ${captured.length}`);
          assert(captured.every((c) => c.body.expectedTaskRev === String(beforeServer.rev) && c.body.reason === reason && c.idem.length > 5), `hold body/key parity ${JSON.stringify(captured.map((c) => ({ b: c.body, i: c.idem })))}`);
          assert(captured[0].idem === captured[1].idem, `hold retry idempotency differs: ${captured[0].idem} vs ${captured[1].idem}`);
          assert(writeRequests(diag).length === 2, `hold page writes ${writeRequests(diag).length}`);
          assert(decisionPosts(diag).length === 0, "hold page submitted a decision");
          assertNoRuntimeErrors(diag, { allowedStatuses: [409], label: "S3A-B06" });
          const serverTask = (await apiFetch("carol", `/v1/tasks/${tid}`)).body;
          assert(serverTask.phase === "HOLDING" && Number(serverTask.rev) >= 4, `hold server state ${serverTask.phase}/${serverTask.rev}`);
          return { holdPosts, error: { code: errDlg.errorCode, text: errDlg.errorText, phase: errored.overview.fields.phase, reason: errDlg.reason }, during: { phase: during.overview.fields.phase, dlg: duringDlg }, holdGating: { before: beforeHold, after: afterHold }, after: { phase: after.overview.fields.phase, notice: after.overview.hold.notice, unavailable: after.overview.hold.unavailableText, legacyControlCards: after.legacy.legacyControlCards }, body: captured.map((c) => ({ rev: c.body.expectedTaskRev, reason: c.body.reason, idem: c.idem })), server: { phase: serverTask.phase, rev: serverTask.rev } };
        } finally {
          await page.unroute("**/api/v1/tasks/*/hold");
        }
      });
      artifacts.hold = result;
      return result;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B07: activity (Q2) list / note / no storm / error+retry / empty
  // ---------------------------------------------------------------------
  await check(
    "S3A-B07",
    "Activity (Q2): real outbox events newest-first with kind/UTC/run/goal/seq/payloadRef, explicit outbox-only note, no raw payload, no idle storm, refresh, 503 error+retry, empty state",
    "P1",
    async () => {
      const tid = taskId("handoffQ6");
      const normal = await withPage("alice", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "handoffQ6", name: "activity" }, state);
        await settle(page, { waitMs: 500 });
        const dom = await readWorkbench(page);
        assert(dom.activity.state === "ok" && dom.activity.rows.length === 18, `activity rows ${dom.activity.state}/${dom.activity.rows.length}`);
        assert(/outbox|tool-call and payload|payload details/i.test(dom.activity.note), `activity note ${dom.activity.note}`);
        const rows = dom.activity.rows;
        assert(rows.every((row) => row.kind && row.eventId && row.seq && row.runId), "activity row missing attrs");
        assert(rows.every((row) => row.fields.kind === row.kind && row.fields.runId === row.runId && row.fields.seq === row.seq), "activity fields mismatch");
        assert(rows.every((row) => row.fields.time && /2026-12-24|UTC/.test(row.fields.time)), "activity time not UTC/2026");
        assert(rows[0].fields.payloadRef && /outbox:|local:/.test(rows[0].fields.payloadRef), `payloadRef ${rows[0].fields.payloadRef}`);
        const seqs = rows.map((row) => Number(row.seq));
        assert(seqs.every((value, index) => index === 0 || seqs[index - 1] >= value), `activity not newest-first: ${seqs.slice(0, 8)}`);
        assert(!/"payload":|"data":|base64|eyJ/i.test(dom.activity.text), "raw payload material rendered in activity");
        // Idle >5.5s: no events reload storm; task refresh only.
        const start = diag.requests.length;
        await page.waitForTimeout(5800);
        const idle = diag.requests.slice(start);
        const idleEvents = idle.filter((request) => /\/events\?/.test(request.url));
        assert(idleEvents.length === 0, `idle refresh re-fetched events ${idleEvents.length} times`);
        // Manual refresh: exactly one new events GET.
        const beforeRefresh = diag.requests.length;
        await page.locator("#consoleActivityRefresh").click();
        await page.waitForTimeout(1000);
        const refreshEvents = diag.requests.slice(beforeRefresh).filter((request) => /\/events\?/.test(request.url));
        assert(refreshEvents.length === 1, `manual activity refresh events GETs ${refreshEvents.length}`);
        assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, "activity page wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B07 normal" });
        return {
          rows: rows.length,
          newestFirst: `${rows[0].seq}>=${rows[rows.length - 1].seq}`,
          note: dom.activity.note,
          idleEvents: idleEvents.length,
          refreshEvents: refreshEvents.length,
          sample: rows.slice(0, 3).map((row) => ({ kind: row.kind, time: row.fields.time, run: row.runId, seq: row.seq })),
        };
      });

      const errorRetry = await withPage("alice", {}, async (page, diag) => {
        let fail = true;
        await page.route(`**/api/v1/tasks/${tid}/events*`, async (route) => {
          if (fail) await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "events down" }) });
          else await route.continue();
        });
        try {
          await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "handoffQ6", name: "activity-error" }, state);
          await page.waitForFunction(() => Boolean(document.querySelector("#consoleActivityError")), null, { timeout: 20000 });
          await settle(page, { waitMs: 300 });
          const errored = await readWorkbench(page);
          assert(errored.activity.state === "error" && errored.activity.error.exists && errored.activity.error.retry, "activity error state");
          assert(/503|UNAVAILABLE|unavailable/i.test(errored.activity.error.text), `activity error text ${errored.activity.error.text}`);
          assert(errored.activity.rows.length === 0, "activity rows should be empty in error state");
          fail = false;
          await page.locator("#consoleActivityRetry").click();
          await page.waitForFunction(() => document.querySelectorAll("#consoleActivityList [data-activity-row], #consoleActivityAllList [data-activity-row]").length === 18, null, { timeout: 20000 });
          await settle(page, { waitMs: 400 });
          const recovered = await readWorkbench(page);
          assert(recovered.activity.state === "ok" && recovered.activity.rows.length === 18, `activity recovery ${recovered.activity.state}/${recovered.activity.rows.length}`);
          assert(recovered.activity.error.exists === false, "activity error persisted after retry");
          assertNoRuntimeErrors(diag, { allow503: true, label: "S3A-B07 error" });
          return { error: errored.activity.error.text, recovered: recovered.activity.rows.length, http503: diag.httpErrors.filter((entry) => entry.status === 503).length };
        } finally {
          await page.unroute(`**/api/v1/tasks/${tid}/events*`);
        }
      });

      const empty = await withPage("carol", {}, async (page, diag) => {
        await page.route(`**/api/v1/tasks/${taskId("running")}/events*`, (route) =>
          route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [], nextCursor: "0", hasMore: false, gaps: [] }) })
        );
        try {
          await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "running", name: "activity-empty" }, state);
          await settle(page, { waitMs: 300 });
          const dom = await readWorkbench(page);
          assert(dom.activity.state === "empty" && dom.activity.empty.length > 0, `activity empty ${dom.activity.state}/${dom.activity.empty}`);
          assert(dom.activity.rows.length === 0 && dom.activity.error.exists === false, "activity empty rows/error");
          return { state: dom.activity.state, empty: dom.activity.empty };
        } finally {
          await page.unroute(`**/api/v1/tasks/${taskId("running")}/events*`);
        }
      });
      artifacts.activity = { normal, errorRetry, empty };
      return artifacts.activity;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B08: context audit (Q6) list / note / no storm / error+retry / empty
  // ---------------------------------------------------------------------
  await check(
    "S3A-B08",
    "Context audit (Q6): manifest summary rows (run/command/plan/p0/digest/renderer/tokens/included/omitted/createdAt), explicit no-preview/no-control note, no raw manifest/secrets, no idle storm, error+retry, empty",
    "P1",
    async () => {
      const tid = taskId("handoffQ6");
      const normal = await withPage("alice", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "handoffQ6", name: "context" }, state);
        await settle(page, { waitMs: 500 });
        const dom = await readWorkbench(page);
        assert(dom.context.state === "ok" && dom.context.rows.length === 1, `context rows ${dom.context.state}/${dom.context.rows.length}`);
        assert(/full render preview and context control are not (implemented|available)/i.test(dom.context.note), `context note ${dom.context.note}`);
        const row = dom.context.rows[0];
        assert(row.manifestId === state.tasks.handoffQ6.manifestId, `context manifest id ${row.manifestId}`);
        assert(row.runId === state.tasks.handoffQ6.oldRunId, `context run id ${row.runId}`);
        const fields = row.fields;
        assert(fields.planRef === "S1", `context planRef ${fields.planRef}`);
        assert(fields.p0Digest === "sha256:ui-stage3a-p0-goal-1", `context p0 ${fields.p0Digest}`);
        assert(fields.manifestDigest === state.tasks.handoffQ6.manifestDigest, `context digest ${fields.manifestDigest}`);
        assert(/1200 tokens/.test(fields.tokenEstimate || ""), `context tokens ${fields.tokenEstimate}`);
        assert(/agentconsistency-context-policy/.test(fields.renderer || ""), `context renderer ${fields.renderer}`);
        assert(/included 2/.test(fields.evidence || "") && /omitted 1/.test(fields.evidence || "") && /summary sources 1/.test(fields.evidence || ""), `context evidence ${fields.evidence}`);
        assert(/2026-12-24/.test(fields.createdAt || ""), `context createdAt ${fields.createdAt}`);
        assert(/included 2|omitted 1/.test(dom.context.text), "context summary counts missing");
        assert(!/"includedEvidence"|"omittedEntries"|"summarySources"|ui-stage3a-goal-1|ui-stage3a-clause-1|"manifest":|eyJ/i.test(dom.context.text), "raw manifest or included evidence digest rendered in Q6");
        assert(!/secret|token=/i.test(dom.context.text), "secret-like material in Q6");
        const start = diag.requests.length;
        await page.waitForTimeout(5800);
        const idle = diag.requests.slice(start);
        const idleQ6 = idle.filter((request) => /\/context-manifests\?/.test(request.url));
        assert(idleQ6.length === 0, `idle refresh re-fetched Q6 ${idleQ6.length} times`);
        const beforeRefresh = diag.requests.length;
        await page.locator("#consoleContextAuditRefresh").click();
        await page.waitForTimeout(1000);
        const refreshQ6 = diag.requests.slice(beforeRefresh).filter((request) => /\/context-manifests\?/.test(request.url));
        assert(refreshQ6.length === 1, `manual Q6 refresh GETs ${refreshQ6.length}`);
        assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, "Q6 page wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B08 normal" });
        return { row: { manifestId: row.manifestId, runId: row.runId, planRef: fields.planRef, tokens: fields.tokenEstimate, renderer: fields.renderer, evidence: fields.evidence, createdAt: fields.createdAt }, note: dom.context.note, idleQ6: idleQ6.length, refreshQ6: refreshQ6.length };
      });

      const errorRetry = await withPage("alice", {}, async (page, diag) => {
        let fail = true;
        await page.route(`**/api/v1/tasks/${tid}/context-manifests*`, async (route) => {
          if (fail) await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "context down" }) });
          else await route.continue();
        });
        try {
          await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "handoffQ6", name: "context-error" }, state);
          await page.waitForFunction(() => Boolean(document.querySelector("#consoleContextAuditError")), null, { timeout: 20000 });
          await settle(page, { waitMs: 300 });
          const errored = await readWorkbench(page);
          assert(errored.context.state === "error" && errored.context.error.exists && errored.context.error.retry, "Q6 error state");
          assert(/503|UNAVAILABLE|unavailable/i.test(errored.context.error.text), `Q6 error text ${errored.context.error.text}`);
          fail = false;
          await page.locator("#consoleContextAuditRetry").click();
          await page.waitForFunction(() => document.querySelectorAll("#consoleContextAuditList [data-context-row]").length >= 1, null, { timeout: 20000 });
          await settle(page, { waitMs: 400 });
          const recovered = await readWorkbench(page);
          assert(recovered.context.state === "ok" && recovered.context.rows.length === 1 && recovered.context.error.exists === false, "Q6 recovery");
          assertNoRuntimeErrors(diag, { allow503: true, label: "S3A-B08 error" });
          return { error: errored.context.error.text, recovered: recovered.context.rows.length, http503: diag.httpErrors.filter((entry) => entry.status === 503).length };
        } finally {
          await page.unroute(`**/api/v1/tasks/${tid}/context-manifests*`);
        }
      });

      const empty = await withPage("carol", {}, async (page) => {
        await page.route(`**/api/v1/tasks/${taskId("running")}/context-manifests*`, (route) =>
          route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [], nextCursor: "0", hasMore: false }) })
        );
        try {
          await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "running", name: "context-empty" }, state);
          await settle(page, { waitMs: 300 });
          const dom = await readWorkbench(page);
          assert(dom.context.state === "empty" && dom.context.empty.length > 0, `Q6 empty ${dom.context.state}/${dom.context.empty}`);
          assert(dom.context.rows.length === 0 && dom.context.error.exists === false, "Q6 empty rows/error");
          return { state: dom.context.state, empty: dom.context.empty };
        } finally {
          await page.unroute(`**/api/v1/tasks/${taskId("running")}/context-manifests*`);
        }
      });
      artifacts.context = { normal, errorRetry, empty };
      return artifacts.context;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B09: handoff native ok / malformed / empty + overview summary
  // ---------------------------------------------------------------------
  await check(
    "S3A-B09",
    "Handoff: real two-run handoff renders from/to runs/epochs/goals, bundle eligibility/assertions/approvals/manifests/instructions/effects/digest, advisory note; overview summary matches; malformed and empty handled honestly",
    "P0",
    async () => {
      const tid = taskId("handoffQ6");
      const ok = await withPage("alice", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "handoffQ6", name: "handoff" }, state);
        await settle(page, { waitMs: 500 });
        const dom = await readWorkbench(page);
        assert(dom.handoff.exists && dom.handoff.hidden === false && dom.handoff.state === "ok", `handoff state ${dom.handoff.state}/${dom.handoff.hidden}`);
        assert(/advisory/i.test(dom.handoff.note), `handoff note ${dom.handoff.note}`);
        const f = dom.handoff.fields;
        assert(f.fromRunId === state.tasks.handoffQ6.oldRunId && f.toRunId === state.tasks.handoffQ6.runId, `handoff from/to ${f.fromRunId}->${f.toRunId}`);
        assert(f.fromEpoch === "1" && f.toEpoch === "2", `handoff epochs ${f.fromEpoch}/${f.toEpoch}`);
        assert(f.fromGoalVersion === "1" && f.toGoalVersion === "1", "handoff goals");
        assert(dom.handoff.fieldValues.priorBundleEligible === "true" && /^Yes$/i.test(f.priorBundleEligible || ""), `handoff bundle eligible ${JSON.stringify({ text: f.priorBundleEligible, value: dom.handoff.fieldValues.priorBundleEligible })}`);
        assert(f.priorApprovalCount === "1" && f.manifestCount === "1", `handoff counts ${f.priorApprovalCount}/${f.manifestCount}`);
        assert(f.unresolvedEffects === "0", `handoff unresolved ${f.unresolvedEffects}`);
        assert(f.handoffDigest === state.tasks.handoffQ6.handoffDigest, "handoff digest");
        assert(dom.handoff.fieldValues.truncated === "false" && /^No$/i.test(f.truncated || ""), `handoff truncated ${JSON.stringify({ text: f.truncated, value: dom.handoff.fieldValues.truncated })}`);
        assert(/2026-12-24/.test(f.createdAt || ""), `handoff createdAt ${f.createdAt}`);
        assert(dom.handoff.approvals.length === 1 && dom.handoff.approvals[0].approvalId === approvalId("handoffQ6") && dom.handoff.approvals[0].state === "SUPERSEDED", `handoff approvals ${JSON.stringify(dom.handoff.approvals)}`);
        assert(dom.handoff.manifestsText.includes(state.tasks.handoffQ6.manifestDigest), "handoff manifest digest missing");
        assert(dom.handoff.instructionsText.includes("Handoff and context audit evidence"), "handoff instructions missing");
        assert(/no unresolved|unresolved/i.test(dom.handoff.effectsText), "handoff effects text missing");
        assert(/PASS 1|1 pass|pass 1/i.test(dom.handoff.text), `handoff assertions summary missing: ${dom.handoff.text.slice(0, 300)}`);
        const summary = dom.overview.handoffSummary;
        assert(summary.exists && summary.state === "ok", `overview handoff summary ${summary.state}`);
        // Stage 8: the default overview summary is human-only ("Run handoff");
        // the run ids stay in the opened handoff body (and Technical details).
        assert(/handoff/i.test(summary.text) && !summary.text.includes(state.tasks.handoffQ6.oldRunId) && !summary.text.includes(state.tasks.handoffQ6.runId), `overview handoff default summary ${summary.text}`);
        if (!dom.handoff.disclosure?.open) {
          await page.locator("#consoleOverviewHandoffSummary").click();
          await page.waitForFunction(() => document.querySelector("#consoleOverviewHandoffDetails")?.open === true, null, { timeout: 5000 });
        }
        const openedHandoffText = await page.evaluate(() => document.querySelector("#consoleHandoff")?.innerText || "");
        assert(openedHandoffText.includes(state.tasks.handoffQ6.oldRunId) && openedHandoffText.includes(state.tasks.handoffQ6.runId), `opened handoff run ids missing: ${openedHandoffText.slice(0, 200)}`);
        assert(!/"latestHandoff"|"priorApprovals":|"priorManifests":|eyJ|secret/i.test(dom.handoff.text), "raw handoff JSON/secrets rendered");
        assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, "handoff page wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B09 ok" });
        return { fields: { fromRunId: f.fromRunId, toRunId: f.toRunId, fromEpoch: f.fromEpoch, toEpoch: f.toEpoch, priorBundleEligible: f.priorBundleEligible, priorApprovalCount: f.priorApprovalCount, manifestCount: f.manifestCount, handoffDigest: f.handoffDigest }, approvals: dom.handoff.approvals, overviewSummary: summary.text };
      });

      const malformed = await withPage("alice", {}, async (page, diag) => {
        await page.route(`**/api/v1/tasks/${tid}`, async (route) => {
          const response = await route.fetch();
          const body = await response.json();
          body.latestHandoff = "not-an-object";
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        try {
          await page.goto(
            `${state.webUrl}/?project=P9&task=${tid}&lang=en&theme=light`,
            { waitUntil: "domcontentloaded" }
          );
          await waitForStage3aScreen(page, { wait: "workbench-ready", taskKey: "handoffQ6", name: "handoff-malformed" }, state);
          await settle(page, { waitMs: 500 });
          const dom = await readWorkbench(page);
          assert(dom.handoff.hidden === false && dom.handoff.state === "malformed", `malformed handoff attr ${dom.handoff.state}`);
          assert(dom.handoff.malformed.exists && dom.handoff.malformed.text.length > 5, "malformed handoff block missing");
          assert(/malformed|unavailable|not available/i.test(dom.handoff.malformed.text), `malformed text ${dom.handoff.malformed.text}`);
          assert(dom.overview.handoffSummary.exists && dom.overview.handoffSummary.state === "malformed", `overview malformed summary ${dom.overview.handoffSummary.state}`);
          assert(dom.handoff.fields.fromRunId === undefined, "malformed handoff must not render fabricated fields");
          assert(dom.overview.fields.title === "Handoff and context audit evidence", "malformed handoff broke workspace");
          assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, "malformed handoff wrote/decided");
          assertNoRuntimeErrors(diag, { label: "S3A-B09 malformed" });
          return { state: dom.handoff.state, text: dom.handoff.malformed.text, summary: dom.overview.handoffSummary };
        } finally {
          await page.unroute(`**/api/v1/tasks/${tid}`);
        }
      });

      const empty = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "running", name: "handoff-empty" }, state);
        await settle(page, { waitMs: 300 });
        const dom = await readWorkbench(page);
        assert(dom.handoff.hidden === true && dom.handoff.state === "none", `empty handoff ${dom.handoff.state}/${dom.handoff.hidden}`);
        assert(dom.overview.handoffSummary.exists && dom.overview.handoffSummary.state === "none", "empty overview summary");
        assert(dom.handoff.fields.fromRunId === undefined, "empty handoff fabricated fields");
        assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, "empty handoff wrote/decided");
        return { state: dom.handoff.state, summary: dom.overview.handoffSummary };
      });
      artifacts.handoff = { ok, malformed, empty };
      return artifacts.handoff;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B10: deep link / Review auto-discovery / legacy toggle / ?legacy=1
  // ---------------------------------------------------------------------
  await check(
    "S3A-B10",
    "Navigation: ?task=&approval= opens native detail directly; pending-row Review stays ?task= and auto-discovers the pending approval; legacy cards toggle reveals migrated legacy cards while native remains; ?legacy=1 full legacy fallback preserved; no auto-decision",
    "P0",
    async () => {
      const deep = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "keyboardDecision", approvalKey: "keyboardDecision", name: "deep" }, state);
        await settle(page, { waitMs: 400 });
        const dom = await readWorkbench(page);
        const url = new URL(dom.url);
        assert(url.searchParams.get("task") === taskId("keyboardDecision") && url.searchParams.get("approval") === approvalId("keyboardDecision"), `deep link URL ${dom.url}`);
        assert(dom.approvals.detail.exists && dom.approvals.detail.id === approvalId("keyboardDecision") && dom.approvals.detail.state === "PENDING", "deep link detail");
        assert(dom.approvals.detail.choices.length === 2 && dom.approvals.detail.choices.every((c) => !c.disabled), "deep link choices");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "deep link auto-decided/wrote");
        assertNoRuntimeErrors(diag, { label: "S3A-B10 deep" });
        return { url: dom.url, detail: dom.approvals.detail.id, state: dom.approvals.detail.state, choices: dom.approvals.detail.choices.map((c) => c.choice) };
      });

      const review = await withPage("carol", {}, async (page, diag) => {
        await page.goto(`${state.webUrl}/?view=tasks&project=P9&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => document.querySelectorAll("[data-task-row]").length >= 23, null, { timeout: 20000 });
        await settle(page, { waitMs: 500 });
        const row = page.locator(`[data-task-row][data-task-id="${taskId("pendingQuorumPartial")}"]`);
        const rowAttrs = await row.evaluate((el) => ({
          approvalId: el.getAttribute("data-approval-id"),
          pendingCount: el.getAttribute("data-pending-count"),
          pendingExecutable: el.getAttribute("data-pending-executable"),
        }));
        assert(rowAttrs.approvalId === null, "summary pending row must not pin approval id");
        assert(rowAttrs.pendingCount === "1" && rowAttrs.pendingExecutable === "unknown", `pending row attrs ${JSON.stringify(rowAttrs)}`);
        await row.locator("button, a").filter({ hasText: /review|查看|审查/i }).first().click();
        await waitForStage3aScreen(page, { wait: "workbench-approval", taskKey: "pendingQuorumPartial", approvalKey: "pendingQuorumPartial", name: "review-auto" }, state);
        await settle(page, { waitMs: 500 });
        const dom = await readWorkbench(page);
        const url = new URL(dom.url);
        assert(url.searchParams.get("task") === taskId("pendingQuorumPartial"), `review URL ${dom.url}`);
        assert(url.searchParams.get("approval") === null, `summary Review must not pin approval param: ${dom.url}`);
        assert(dom.approvals.rows.length === 1 && dom.approvals.rows[0].id === approvalId("pendingQuorumPartial") && dom.approvals.rows[0].selected === "true", `auto-selected row ${JSON.stringify(dom.approvals.rows)}`);
        assert(dom.approvals.detail.exists && dom.approvals.detail.id === approvalId("pendingQuorumPartial") && dom.approvals.detail.state === "PENDING", "auto-discovered detail");
        assert(dom.approvals.detail.choices.some((c) => c.choice === "ACCEPT" && !c.disabled), "auto-discovered choices not enabled");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "Review auto-discovery wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B10 review" });
        return { url: dom.url, detail: dom.approvals.detail.id, state: dom.approvals.detail.state, rowAttrs };
      });

      const toggle = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "pendingQuorumPartial", approvalKey: "pendingQuorumPartial", name: "toggle" }, state);
        await settle(page, { waitMs: 400 });
        const before = await readWorkbench(page);
        assert(before.legacyReadVisible === false && before.nativeVisible, "native default should hide migrated legacy read cards");
        assert(before.legacyToggle.exists && before.legacyToggle.pressed === "false", `toggle initial ${JSON.stringify(before.legacyToggle)}`);
        // Stage 8: the legacy toggle lives in the profile/workspace menu.
        await openProfileMenu(page);
        await page.locator("#consoleLegacyCardsToggle").click();
        await settle(page, { waitMs: 350 });
        const open = await readWorkbench(page);
        assert(open.legacyToggle.pressed === "true" && /console-legacy-cards/.test(open.bodyClass), `toggle on state ${open.legacyToggle.pressed}/${open.bodyClass}`);
        assert(open.legacyReadVisible === true && open.legacy.taskCard === true && open.legacy.approvalCard === true, `legacy cards not revealed: ${JSON.stringify(open.legacyReadVisibleIds)}`);
        assert(open.nativeVisible === true, "native workbench should stay visible when legacy cards shown");
        assert(open.legacy.approvalText.includes(approvalId("pendingQuorumPartial")), "revealed legacy approval card missing approval id");
        await page.locator("#consoleLegacyCardsToggle").click();
        await settle(page, { waitMs: 350 });
        const closed = await readWorkbench(page);
        assert(closed.legacyToggle.pressed === "false" && closed.legacyReadVisible === false, "toggle off did not re-hide legacy read cards");
        assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, "toggle wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B10 toggle" });
        return { before: { pressed: before.legacyToggle.pressed, legacyRead: before.legacyReadVisible }, open: { pressed: open.legacyToggle.pressed, legacyRead: open.legacyReadVisible, label: open.legacyControlsLabel }, closed: { pressed: closed.legacyToggle.pressed, legacyRead: closed.legacyReadVisible } };
      });

      const legacy = await withPage("alice", {}, async (page, diag) => {
        await page.goto(
          `${state.webUrl}/?legacy=1&project=P9&task=${taskId("pendingMaker")}&approval=${approvalId("pendingMaker")}&lang=en&theme=light`,
          { waitUntil: "domcontentloaded" }
        );
        await waitForLegacy(page);
        await page.waitForFunction(
          (aid) => {
            const card = document.querySelector("#legacyApprovalSection");
            return Boolean(card && card.getBoundingClientRect().height > 0 && (card.innerText || "").includes(aid) && document.querySelectorAll("#legacyApprovalSection button").length > 0);
          },
          approvalId("pendingMaker"),
          { timeout: 20000 }
        );
        await settle(page, { waitMs: 800 });
        const dom = await readWorkbench(page);
        assert(dom.legacy.nativeVisible === false, "native workbench visible in ?legacy=1 fallback");
        assert(dom.legacy.taskCard && dom.legacy.approvalCard && dom.legacy.logSection, `legacy read cards missing: ${JSON.stringify({ task: dom.legacy.taskCard, approval: dom.legacy.approvalCard, log: dom.legacy.logSection })}`);
        assert(dom.legacy.approvalText.includes("web/index.html") && /Updated footer copy|Diff excerpt/.test(dom.legacy.approvalText), "legacy approval preview missing");
        assert(dom.legacy.approvalButtons.some((text) => /accept/i.test(text)) && dom.legacy.approvalButtons.some((text) => /return/i.test(text)), `legacy choices ${JSON.stringify(dom.legacy.approvalButtons)}`);
        assert(dom.legacy.controlsLabelVisible === false, "native legacy-controls label visible in legacy fallback");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "legacy fallback wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B10 legacy" });
        const approval = (await apiFetch("alice", `/v1/approvals/${approvalId("pendingMaker")}`)).body;
        assert(approval.state === "PENDING", "legacy fallback changed approval state");
        // Legacy handoff/Q6 cards are still rendered by the legacy console when data exists.
        const hqLegacyTid = taskId("handoffQ6");
        await page.goto(
          `${state.webUrl}/?legacy=1&project=P9&task=${hqLegacyTid}&lang=en&theme=light`,
          { waitUntil: "domcontentloaded" }
        );
        await waitForLegacy(page);
        await page.waitForFunction(
          () => {
            const handoff = document.querySelector("#handoffCard");
            const context = document.querySelector("#contextAuditCard");
            const vis = (el) => Boolean(el && !el.hidden && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
            return vis(handoff) && vis(context);
          },
          null,
          { timeout: 20000 }
        );
        await settle(page, { waitMs: 700 });
        const hqLegacy = await readWorkbench(page);
        assert(hqLegacy.legacy.handoffCard === true && hqLegacy.legacy.contextAuditCard === true, "legacy handoff/context cards missing for handoff task");
        assert(hqLegacy.legacy.nativeVisible === false, "native workbench visible in legacy handoff task");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "legacy handoff/Q6 page wrote/decided");
        return { nativeVisible: dom.legacy.nativeVisible, cards: { task: dom.legacy.taskCard, approval: dom.legacy.approvalCard, log: dom.legacy.logSection, handoff: dom.legacy.handoffCard, context: dom.legacy.contextAuditCard }, buttons: dom.legacy.approvalButtons, approvalState: approval.state, legacyHandoffTask: { handoff: hqLegacy.legacy.handoffCard, context: hqLegacy.legacy.contextAuditCard } };
      });
      artifacts.navigation = { deep, review, toggle, legacy };
      return artifacts.navigation;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B11: 5s refresh focus/input/selection/scroll + task-switch race
  // ---------------------------------------------------------------------
  await check(
    "S3A-B11",
    "5s refresh retains Hold-reason input/focus, approval-title text selection and scroll over >5.5s; records >=1 task + >=1 approval refresh (observed 1 each; no events/Q6 idle fetch), no writes/auto-decision; delayed task-detail switch guard keeps second workspace",
    "P0",
    async () => {
      // Hold reason/focus retention inside the shared confirm dialog on a RUNNING task.
      const holdRetention = await withPage("alice", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "handoffQ6", name: "retention-hold" }, state);
        await settle(page, { waitMs: 700 });
        const reason = "keep this Hold reason across 5s refresh";
        await page.locator("#consoleHoldButton").click();
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length > 0), null, { timeout: 10000 });
        await page.waitForTimeout(300);
        await page.locator("#consoleConfirmReason").fill(reason);
        await page.locator("#consoleConfirmReason").focus();
        await page.waitForTimeout(300);
        const read = () =>
          page.evaluate(() => ({
            focusId: document.activeElement?.id || null,
            dialogVisible: Boolean(document.querySelector("#consoleConfirmDialog") && document.querySelector("#consoleConfirmDialog").getClientRects().length > 0),
            value: document.querySelector("#consoleConfirmReason")?.value || "",
            holdAvailable: document.querySelector("#consoleHoldArea")?.getAttribute("data-hold-available") || "",
            phase: document.querySelector('[data-wb-overview="phase"]')?.textContent || "",
            submitDisabled: Boolean(document.querySelector("#consoleConfirmSubmit")?.disabled),
          }));
        const before = await read();
        assert(before.focusId === "consoleConfirmReason" && before.dialogVisible && before.value === reason, `hold confirm before ${JSON.stringify(before)}`);
        assert(before.holdAvailable === "true", `hold before ${JSON.stringify(before)}`);
        const start = diag.requests.length;
        await page.waitForTimeout(5800);
        const after = await read();
        const period = diag.requests.slice(start);
        const taskGets = period.filter((request) => new URL(request.url).pathname === `/api/v1/tasks/${taskId("handoffQ6")}`);
        const eventsGets = period.filter((request) => /\/events\?/.test(request.url));
        const q6Gets = period.filter((request) => /\/context-manifests\?/.test(request.url));
        const writesPeriod = period.filter((request) => request.method !== "GET" && request.method !== "HEAD");
        assert(after.dialogVisible && after.focusId === before.focusId, `hold confirm/focus lost across 5s refresh: ${JSON.stringify({ before, after })}`);
        assert(after.value === reason, `Hold reason input clobbered: ${JSON.stringify(after.value)}`);
        assert(after.holdAvailable === "true" && /Running|RUNNING/i.test(after.phase), `hold state changed across refresh: ${JSON.stringify(after)}`);
        assert(taskGets.length >= 1, `no task refresh during 5.8s (${taskGets.length})`);
        assert(eventsGets.length === 0, `events refetched during idle 5s refresh (${eventsGets.length})`);
        assert(q6Gets.length === 0, `Q6 refetched during idle 5s refresh (${q6Gets.length})`);
        assert(writesPeriod.length === 0 && decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "hold retention page wrote/decided");
        // Cancel confirm without POST.
        await page.locator("#consoleConfirmCancel").click();
        await page.waitForFunction(() => !document.querySelector("#consoleConfirmDialog") || document.querySelector("#consoleConfirmDialog").getClientRects().length === 0 || document.querySelector("#consoleConfirmDialog").hidden, null, { timeout: 8000 });
        await page.waitForTimeout(350);
        assert(writeRequests(diag).length === 0, "cancelling hold confirm wrote");
        assertNoRuntimeErrors(diag, { label: "S3A-B11 hold retention" });
        return { focus: after.focusId, valueRetained: after.value === reason, dialogRetained: after.dialogVisible, taskGets: taskGets.length, approvalGets: 0, eventsGets: eventsGets.length, q6Gets: q6Gets.length };
      });

      // Approval-title selection + scroll retention on the approval workspace.
      const selectionRetention = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "pendingQuorumPartial", approvalKey: "pendingQuorumPartial", name: "retention-selection" }, state);
        await settle(page, { waitMs: 600 });
        await page.evaluate(() => {
          const title = document.querySelector("#consoleApprovalDetailTitle");
          const node = title?.firstChild;
          if (node) {
            const range = document.createRange();
            range.selectNodeContents(node);
            const selection = window.getSelection();
            selection.removeAllRanges();
            selection.addRange(range);
          }
          const detail = document.querySelector("#consoleApprovalDetail");
          if (detail) {
            const top = detail.getBoundingClientRect().top + window.scrollY - 120;
            window.scrollTo(0, Math.max(0, top));
          }
        });
        await page.waitForTimeout(300);
        const read = () =>
          page.evaluate(() => ({
            selection: window.getSelection()?.toString() || "",
            scrollY: window.scrollY,
            detailState: document.querySelector("#consoleApprovalDetail")?.getAttribute("data-state"),
            detailId: document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id"),
          }));
        const before = await read();
        assert(before.selection.length > 0, "approval title selection before empty");
        assert(before.detailId === approvalId("pendingQuorumPartial") && before.detailState === "PENDING", `selection page before ${JSON.stringify(before)}`);
        const start = diag.requests.length;
        await page.waitForTimeout(5800);
        const after = await read();
        const period = diag.requests.slice(start);
        const taskGets = period.filter((request) => new URL(request.url).pathname === `/api/v1/tasks/${taskId("pendingQuorumPartial")}`);
        const approvalGets = period.filter((request) => new URL(request.url).pathname === `/api/v1/approvals/${approvalId("pendingQuorumPartial")}`);
        const eventsGets = period.filter((request) => /\/events\?/.test(request.url));
        const q6Gets = period.filter((request) => /\/context-manifests\?/.test(request.url));
        const writesPeriod = period.filter((request) => request.method !== "GET" && request.method !== "HEAD");
        assert(after.selection === before.selection && after.selection.length > 0, `selection lost across refresh: ${JSON.stringify({ before: before.selection, after: after.selection })}`);
        assert(Math.abs(after.scrollY - before.scrollY) <= 2, `scroll changed across refresh: ${before.scrollY} -> ${after.scrollY}`);
        assert(after.detailState === "PENDING" && after.detailId === before.detailId, `approval detail changed across refresh: ${JSON.stringify(after)}`);
        assert(taskGets.length >= 1, `no task refresh during 5.8s (${taskGets.length})`);
        assert(approvalGets.length >= 1, `no approval refresh during 5.8s (${approvalGets.length})`);
        assert(eventsGets.length === 0, `events refetched during idle 5s refresh (${eventsGets.length})`);
        assert(q6Gets.length === 0, `Q6 refetched during idle 5s refresh (${q6Gets.length})`);
        assert(writesPeriod.length === 0 && decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "selection retention page wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B11 selection retention" });
        return { selection: after.selection, scrollY: after.scrollY, taskGets: taskGets.length, approvalGets: approvalGets.length, eventsGets: eventsGets.length, q6Gets: q6Gets.length };
      });
      const retention = {
        hold: holdRetention,
        selection: selectionRetention,
        taskGets: holdRetention.taskGets + selectionRetention.taskGets,
        approvalGets: selectionRetention.approvalGets,
        eventsGets: holdRetention.eventsGets + selectionRetention.eventsGets,
        q6Gets: holdRetention.q6Gets + selectionRetention.q6Gets,
        note: "Hold/reason focus+value+scroll retained on RUNNING handoffQ6; approval-title selection+scroll retained on pendingQuorumPartial; task refresh observed (>=1), approval refresh observed (>=1), zero events/Q6 idle fetch.",
      };

      const race = await withPage("carol", {}, async (page, diag) => {
        const firstTid = taskId("a1Pending");
        let delayed = 0;
        await page.route(`**/api/v1/tasks/${firstTid}`, async (route) => {
          delayed += 1;
          try {
            const response = await route.fetch();
            await new Promise((resolve) => setTimeout(resolve, 1700));
            await route.fulfill({ response });
          } catch {
            // Request superseded/aborted by switching tasks.
          }
        });
        try {
          await page.goto(`${state.webUrl}/?view=tasks&project=P9&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
          await page.waitForFunction(() => document.querySelectorAll("[data-task-row]").length >= 23, null, { timeout: 20000 });
          await settle(page, { waitMs: 400 });
          await page.locator(`[data-task-row][data-task-id="${firstTid}"] button`).filter({ hasText: /review/i }).first().click();
          await page.waitForTimeout(220);
          await page.locator("#consoleBackButton").click();
          await page.waitForFunction(() => document.querySelectorAll("[data-task-row]").length >= 23, null, { timeout: 20000 });
          await settle(page, { waitMs: 250 });
          const secondTid = taskId("keyboardDecision");
          await page.locator(`[data-task-row][data-task-id="${secondTid}"] button`).filter({ hasText: /review/i }).first().click();
          await waitForStage3aScreen(page, { wait: "workbench-approval", taskKey: "keyboardDecision", approvalKey: "keyboardDecision", name: "race-second" }, state);
          await settle(page, { waitMs: 500 });
          await page.waitForTimeout(2000);
          const dom = await readWorkbench(page);
          const url = new URL(dom.url);
          assert(url.searchParams.get("task") === secondTid, `race URL ${dom.url}`);
          const keyboardHumanTitle = await scenarioNameFor("keyboardDecision");
          assert(keyboardHumanTitle, "keyboard scenario name unavailable");
          assert(dom.title === keyboardHumanTitle, `race human title ${dom.title} != ${keyboardHumanTitle}`);
          assert(dom.rawTitle === "Keyboard acceptance decision", `race raw title ${dom.rawTitle}`);
          assert(dom.overview.fields.title === "Keyboard acceptance decision", `race overview title ${dom.overview.fields.title}`);
          assert(dom.approvals.detail.exists && dom.approvals.detail.id === approvalId("keyboardDecision") && dom.approvals.detail.state === "PENDING", `race detail ${dom.approvals.detail.id}/${dom.approvals.detail.state}`);
          assert(dom.approvals.rows.length === 1 && dom.approvals.rows[0].id === approvalId("keyboardDecision"), "stale task approvals leaked into second workspace");
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "race wrote/decided");
          assertNoRuntimeErrors(diag, { label: "S3A-B11 race" });
          return { delayedDetailRequests: delayed, url: dom.url, title: dom.title, detail: dom.approvals.detail.id, detailState: dom.approvals.detail.state, rows: dom.approvals.rows.map((r) => r.id) };
        } finally {
          await page.unroute(`**/api/v1/tasks/${firstTid}`);
        }
      });
      artifacts.refresh = { retention, race };
      return artifacts.refresh;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B12: legacy control cards functional in native workspace
  // ---------------------------------------------------------------------
  await check(
    "S3A-B12",
    "Legacy fallback controls (revealed via legacy toggle; native default retired) still function: steer + P4 Request stop/confirm on RUNNING, P6 takeover on AWAITING_ACCEPTANCE, P3 goal revision on HOLDING; real writes, no fake success",
    "P0",
    async () => {
      async function revealLegacyFallback(page) {
        // Stage 8: the legacy cards toggle lives in the profile/workspace menu.
        await openProfileMenu(page);
        const pressed = await page.locator("#consoleLegacyCardsToggle").getAttribute("aria-pressed").catch(() => null);
        if (pressed !== "true") {
          await page.locator("#consoleLegacyCardsToggle").click();
          await page.waitForFunction(() => {
            const el = document.querySelector("#taskControlCard, #goalRevisionCard, #takeoverCard, #steerCard, #legacyTaskSection");
            return Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
          }, null, { timeout: 10000 });
          await settle(page, { waitMs: 400 });
        }
        await closeProfileMenu(page);
      }
      const steerStop = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "running", name: "controls-running" }, state);
        await settle(page, { waitMs: 400 });
        await revealLegacyFallback(page);
        const cards = await page.evaluate(() => {
          const vis = (id) => {
            const el = document.querySelector(id);
            return Boolean(el && !el.hidden && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
          };
          return {
            label: (document.querySelector("#consoleLegacyControlsLabel")?.textContent || "").trim(),
            labelVisible: vis("#consoleLegacyControlsLabel"),
            taskControl: vis("#taskControlCard"),
            steer: vis("#steerCard"),
            takeover: vis("#takeoverCard"),
            goal: vis("#goalRevisionCard"),
            steerInputDisabled: Boolean(document.querySelector("#steerInstruction")?.disabled),
            sendSteerDisabled: Boolean(document.querySelector("#sendSteerButton")?.disabled),
            stopVisible: vis("#requestStopButton"),
            stopDisabled: Boolean(document.querySelector("#requestStopButton")?.disabled),
          };
        });
        assert(cards.labelVisible && /Legacy operation cards|Legacy controls/i.test(cards.label), `legacy controls label ${cards.label}`);
        assert(cards.taskControl && cards.steer && cards.stopVisible, `P4/steer cards not visible: ${JSON.stringify(cards)}`);
        assert(cards.takeover === false && cards.goal === false, "takeover/P3 should be hidden for RUNNING task");
        assert(cards.steerInputDisabled === false && cards.sendSteerDisabled === false && cards.stopDisabled === false, `steer/P4 disabled: ${JSON.stringify(cards)}`);
        await page.locator("#steerInstruction").fill("Focus on timeline boundary test only");
        await page.locator("#sendSteerButton").click();
        await page.waitForFunction(
          () => /Steer queued|PENDING|await/i.test(document.querySelector("#steerOutcome")?.textContent || ""),
          null,
          { timeout: 20000 }
        );
        await settle(page, { waitMs: 500 });
        const steer = await readWorkbench(page);
        const steerDom = await page.evaluate(() => ({
          state: (document.querySelector("#steerState")?.textContent || "").trim(),
          outcome: (document.querySelector("#steerOutcome")?.textContent || "").trim(),
          alert: (document.querySelector("#steerAlert")?.textContent || "").trim(),
        }));
        assert(/PENDING|awaiting node/i.test(`${steerDom.state} ${steerDom.outcome}`), `steer result not shown: ${JSON.stringify(steerDom)}`);
        const server1 = (await apiFetch("carol", `/v1/tasks/${taskId("running")}`)).body;
        assert(server1.phase === "RUNNING" && server1.latestControlCommand?.kind === "STEER_RUN" && server1.latestControlCommand?.status === "PENDING", `steer server state ${JSON.stringify({ phase: server1.phase, kind: server1.latestControlCommand?.kind, status: server1.latestControlCommand?.status })}`);
        assert(/NOT delivered|not delivered|awaiting node/i.test(steerDom.outcome + steerDom.state), "steer UI must not claim delivery before receipt");
        // P4 Request stop with explicit confirmation.
        await page.locator("#requestStopButton").click();
        await page.waitForFunction(() => {
          const confirm = document.querySelector("#controlConfirmButton");
          const box = document.querySelector("#controlConfirm");
          return Boolean(confirm && box && !box.hidden && box.getBoundingClientRect().height > 0);
        }, null, { timeout: 10000 });
        const confirmText = (await page.locator("#controlConfirmText").textContent()) || "";
        assert(/Request stop/i.test(confirmText) && /STOPPING/i.test(confirmText), `stop confirm text ${confirmText.slice(0, 140)}`);
        await page.locator("#controlConfirmButton").click();
        await page.waitForFunction(
          () => /STOPPING|Stopping/i.test(document.querySelector("#controlState")?.textContent || "") || /PENDING|awaiting node/i.test(document.querySelector("#controlOutcome")?.textContent || ""),
          null,
          { timeout: 20000 }
        );
        await settle(page, { waitMs: 600 });
        const stopDom = await page.evaluate(() => ({
          state: (document.querySelector("#controlState")?.textContent || "").trim(),
          outcome: (document.querySelector("#controlOutcome")?.textContent || "").trim(),
          phase: (document.querySelector('[data-wb-overview="phase"]')?.textContent || "").trim(),
        }));
        assert(/STOPPING|Stopping/i.test(stopDom.phase), `P4 phase ${stopDom.phase}`);
        assert(/STOPPING|not cancelled|awaiting node/i.test(`${stopDom.state} ${stopDom.outcome}`), `P4 outcome ${JSON.stringify(stopDom)}`);
        const server2 = (await apiFetch("carol", `/v1/tasks/${taskId("running")}`)).body;
        assert(server2.phase === "STOPPING" && server2.latestControlCommand?.kind === "REQUEST_STOP", `P4 server state ${JSON.stringify({ phase: server2.phase, kind: server2.latestControlCommand?.kind })}`);
        assert(decisionPosts(diag).length === 0, "control page submitted a decision");
        const commands = writeRequests(diag).filter((request) => /\/commands$/.test(new URL(request.url).pathname));
        assert(commands.length === 2, `control commands POSTs ${commands.length}`);
        assertNoRuntimeErrors(diag, { label: "S3A-B12 steer/stop" });
        return { cards, steer: { dom: steerDom, server: { kind: server1.latestControlCommand.kind, status: server1.latestControlCommand.status } }, stop: { dom: stopDom, confirmText: confirmText.slice(0, 120), server: { phase: server2.phase, kind: server2.latestControlCommand.kind } }, commands: commands.length };
      });

      const takeover = await withPage("alice", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: "pendingMaker", approvalKey: "pendingMaker", name: "controls-takeover" }, state);
        await settle(page, { waitMs: 400 });
        await revealLegacyFallback(page);
        assert(await page.locator("#takeoverButton").isVisible(), "P6 takeover button not visible for creator");
        await page.locator("#takeoverButton").click();
        await page.waitForFunction(() => {
          const confirm = document.querySelector("#takeoverConfirmButton");
          const box = document.querySelector("#takeoverConfirm");
          return Boolean(confirm && box && !box.hidden && box.getBoundingClientRect().height > 0);
        }, null, { timeout: 10000 });
        await page.locator("#takeoverConfirmCheckbox").check();
        await page.locator("#takeoverReason").fill("Stage 3A legacy P6 takeover check");
        await page.locator("#takeoverConfirmButton").click();
        await page.waitForFunction(
          () => /QUEUED|Queued/i.test(document.querySelector('[data-wb-overview="phase"]')?.textContent || "") && /Takeover/i.test(document.querySelector("#takeoverOutcome")?.textContent || ""),
          null,
          { timeout: 25000 }
        );
        await settle(page, { waitMs: 600 });
        const dom = await readWorkbench(page);
        const takeoverDom = await page.evaluate(() => ({
          outcome: (document.querySelector("#takeoverOutcome")?.textContent || "").trim(),
          state: (document.querySelector("#takeoverState")?.textContent || "").trim(),
          alert: (document.querySelector("#takeoverAlert")?.textContent || "").trim(),
        }));
        assert(/Queued|QUEUED/i.test(dom.overview.fields.phase), `P6 phase ${dom.overview.fields.phase}`);
        assert(/Takeover queued|QUEUED/i.test(takeoverDom.outcome), `P6 outcome ${takeoverDom.outcome.slice(0, 130)}`);
        assert(/not complete|awaiting new START_RUN/i.test(takeoverDom.outcome + takeoverDom.state), "P6 must not claim completion");
        assert(dom.approvals.detail.state === "SUPERSEDED", `P6 approval state ${dom.approvals.detail.state}`);
        assert(dom.approvals.detail.choices.every((c) => c.disabled), "P6 superseded choices should be disabled");
        const serverTask = (await apiFetch("alice", `/v1/tasks/${taskId("pendingMaker")}`)).body;
        const serverApproval = (await apiFetch("alice", `/v1/approvals/${approvalId("pendingMaker")}`)).body;
        assert(serverTask.phase === "QUEUED" && serverTask.currentRunId === null, `P6 server task ${serverTask.phase}/${serverTask.currentRunId}`);
        assert(serverApproval.state === "SUPERSEDED", `P6 server approval ${serverApproval.state}`);
        assert(decisionPosts(diag).length === 0, "P6 page submitted a decision");
        const takeoverPosts = writeRequests(diag).filter((request) => /\/takeover$/.test(new URL(request.url).pathname));
        assert(takeoverPosts.length === 1, `takeover POSTs ${takeoverPosts.length}`);
        assertNoRuntimeErrors(diag, { label: "S3A-B12 takeover" });
        return { phase: dom.overview.fields.phase, detailState: dom.approvals.detail.state, outcome: takeoverDom.outcome.slice(0, 160), server: { phase: serverTask.phase, currentRunId: serverTask.currentRunId, approvalState: serverApproval.state }, takeoverPosts: takeoverPosts.length };
      });

      const revise = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "holdTask", name: "controls-revise" }, state);
        await settle(page, { waitMs: 500 });
        await revealLegacyFallback(page);
        const taskBefore = (await apiFetch("carol", `/v1/tasks/${taskId("holdTask")}`)).body;
        assert(taskBefore.phase === "HOLDING" && taskBefore.goalVersion === "1", `P3 preconditions: ${taskBefore.phase}/v${taskBefore.goalVersion}`);
        const form = await page.evaluate(() => ({
          goalVisible: Boolean(document.querySelector("#goalRevisionCard") && !document.querySelector("#goalRevisionCard").hidden && document.querySelector("#goalRevisionCard").getBoundingClientRect().height > 0),
          parent: document.querySelector("#reviseParentGoalVersion")?.value || "",
          rev: document.querySelector("#reviseExpectedTaskRev")?.value || "",
          goalLen: document.querySelector("#reviseGoal")?.value?.length || 0,
        }));
        assert(form.goalVisible, "P3 goalRevisionCard not visible for HOLDING task");
        assert(form.parent === "1" && form.rev === String(taskBefore.rev) && form.goalLen > 10, `P3 prefill ${JSON.stringify(form)}`);
        await page.locator("#reviseReason").fill("Stage 3A legacy P3 revision check");
        await page.locator("#reviseGoalButton").click();
        await page.waitForFunction(
          () => /v2|Queued|QUEUED/i.test(document.querySelector('[data-wb-overview="goalVersion"]')?.textContent || "") || /Queued|QUEUED/i.test(document.querySelector('[data-wb-overview="phase"]')?.textContent || ""),
          null,
          { timeout: 25000 }
        );
        await settle(page, { waitMs: 700 });
        const dom = await readWorkbench(page);
        assert(dom.overview.fields.goalVersion === "v2", `P3 goalVersion ${dom.overview.fields.goalVersion}`);
        assert(/Queued|QUEUED/i.test(dom.overview.fields.phase), `P3 phase ${dom.overview.fields.phase}`);
        const serverTask = (await apiFetch("carol", `/v1/tasks/${taskId("holdTask")}`)).body;
        assert(serverTask.goalVersion === "2" && serverTask.phase === "QUEUED", `P3 server ${serverTask.goalVersion}/${serverTask.phase}`);
        const goalPosts = writeRequests(diag).filter((request) => /\/goals$/.test(new URL(request.url).pathname));
        assert(goalPosts.length === 1, `P3 goal POSTs ${goalPosts.length}`);
        assert(decisionPosts(diag).length === 0, "P3 page submitted a decision");
        assertNoRuntimeErrors(diag, { label: "S3A-B12 revise" });
        return { prefill: form, after: { goalVersion: dom.overview.fields.goalVersion, phase: dom.overview.fields.phase }, server: { goalVersion: serverTask.goalVersion, phase: serverTask.phase }, goalPosts: goalPosts.length };
      });
      artifacts.controls = { steerStop, takeover, revise };
      return artifacts.controls;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B13: approval-detail error/Retry retention, failed row-select and post-refresh notice
  // ---------------------------------------------------------------------
  await check(
    "S3A-B13",
    "Approval-detail 503 isolation + P1-1 retention: initial 503 → Retry while 503 persists (error+Retry+row selected stay, no NoDetail) → recover; failed row-select keeps error+Retry+selection while failing → recover; post-decision approval-refresh failure keeps decision notice (no optimistic state) then detail+notice recover; malformed preview bounded warning without changing authorization/choices",
    "P1",
    async () => {
      const aid = approvalId("keyboardDecision");
      const tid = taskId("keyboardDecision");
      // (a) Initial 503 deep link: retry while still failing, then recover.
      const error = await withPage("carol", {}, async (page, diag) => {
        let fail = true;
        let approvalGets = 0;
        await page.route(`**/api/v1/approvals/${aid}`, async (route) => {
          approvalGets += 1;
          if (fail) {
            await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Approval temporarily unavailable (simulated)" }) });
          } else {
            await route.continue();
          }
        });
        try {
          await page.goto(`${state.webUrl}/?project=P9&task=${tid}&approval=${aid}&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
          await waitForStage3aScreen(page, { wait: "approval-error", taskKey: "keyboardDecision", approvalKey: "keyboardDecision", name: "approval-error" }, state);
          await settle(page, { waitMs: 500 });
          const dom = await readWorkbench(page);
          assert(/console-active console-workspace/.test(dom.bodyClass), `error page body ${dom.bodyClass}`);
          assert(dom.overview.fields.title === "Keyboard acceptance decision", `error page title ${dom.overview.fields.title}`);
          assert(/503|UNAVAILABLE|unavailable/i.test(dom.approvals.detail.error.text), `detail error text ${dom.approvals.detail.error.text}`);
          const retained = assertApprovalErrorRetained(dom, "initial 503", aid);
          const workspaceError = await page.evaluate(() => Boolean(document.querySelector("#consoleWorkspaceError")));
          assert(workspaceError === false, "approval detail 503 must not fail the whole workspace");
          const url = new URL(dom.url);
          assert(url.searchParams.get("task") === tid && url.searchParams.get("approval") === aid, `error URL ${dom.url}`);
          assert(decisionPosts(diag).length === 0, "error page auto-decided");
          // Retry while the 503 persists: error+Retry+selection must remain.
          const getsBeforeRetry = approvalGets;
          await page.locator("#consoleApprovalDetailRetry").click();
          await page.waitForTimeout(750);
          await waitApprovalError(page);
          await settle(page, { waitMs: 450 });
          const still = await readWorkbench(page);
          assert(approvalGets > getsBeforeRetry, `initial retry did not issue another approval GET (${getsBeforeRetry} -> ${approvalGets})`);
          assertApprovalErrorRetained(still, "initial 503 retry-still-failing", aid);
          // Recover.
          fail = false;
          await page.locator("#consoleApprovalDetailRetry").click();
          await page.waitForFunction(
            (id) => {
              const detail = document.querySelector("#consoleApprovalDetail");
              return Boolean(detail && detail.getAttribute("data-approval-id") === id && detail.getAttribute("data-state") === "PENDING");
            },
            aid,
            { timeout: 25000 }
          );
          await settle(page, { waitMs: 500 });
          const recovered = await readWorkbench(page);
          assert(recovered.approvals.detail.error.exists === false && recovered.approvals.detail.choices.length === 2 && recovered.approvals.detail.choices.every((c) => !c.disabled), "detail retry did not recover choices");
          assert(recovered.approvals.detail.state === "PENDING" && recovered.overview.fields.title === "Keyboard acceptance decision", "detail recovery state");
          assert(recovered.approvals.rows[0].selected === "true", "row selection lost after recovery");
          assert(recovered.approvals.detail.noDetailExists === false, "NoDetail shown after recovery");
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "detail error/retry wrote/decided API");
          assertNoRuntimeErrors(diag, { allow503: true, label: "S3A-B13 error" });
          return {
            error: dom.approvals.detail.error,
            retainedWhileFailing: retained,
            approvalGets,
            recovered: { id: recovered.approvals.detail.id, state: recovered.approvals.detail.state, choices: recovered.approvals.detail.choices.map((c) => c.choice) },
            http503: diag.httpErrors.filter((entry) => entry.status === 503).length,
          };
        } finally {
          await page.unroute(`**/api/v1/approvals/${aid}`);
        }
      });

      // (b) Failed row-select. Stage 8 moved the approval selector into the
      // detail-only Approval details disclosure, so a no-detail task has no
      // row UI; use the pending task (auto-selected row) and re-select its
      // row while the GET is failing. Selection/recovery assertions stay.
      const aid2 = approvalId("pendingQuorumPartial");
      const tid2 = taskId("pendingQuorumPartial");
      const rowSelect = await withPage("carol", {}, async (page, diag) => {
        let fail = false;
        let approvalGets = 0;
        await page.route(`**/api/v1/approvals/${aid2}`, async (route) => {
          approvalGets += 1;
          if (fail) {
            await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Approval temporarily unavailable (simulated)" }) });
          } else {
            await route.continue();
          }
        });
        try {
          await page.goto(`${state.webUrl}/?project=P9&task=${tid2}&approval=${aid2}&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
          await waitForStage3aScreen(page, { wait: "workbench-approval", taskKey: "pendingQuorumPartial", approvalKey: "pendingQuorumPartial", name: "rowselect" }, state);
          await settle(page, { waitMs: 500 });
          const initial = await readWorkbench(page);
          assert(initial.approvals.rows.length === 1 && initial.approvals.rows[0].id === aid2 && initial.approvals.rows[0].selected === "true", `row-select initial row ${JSON.stringify(initial.approvals.rows)}`);
          assert(initial.approvals.detail.error.exists === false && initial.approvals.detail.id === aid2 && initial.approvals.detail.state === "PENDING", `row-select initial detail ${initial.approvals.detail.id}/${initial.approvals.detail.state}`);
          // Stage 8: the selector lives inside the (default-closed) Approval
          // details disclosure; open it through its summary before row-select.
          if (!(await page.evaluate(() => Boolean(document.querySelector("#consoleApprovalDetails")?.open)))) {
            await page.locator("#consoleApprovalDetailsSummary").click();
            await page.waitForFunction(() => document.querySelector("#consoleApprovalDetails")?.open === true, null, { timeout: 5000 });
          }
          fail = true;
          await page.locator(`#consoleApprovalList [data-approval-row][data-approval-id="${aid2}"] [data-wb-action="select-approval"]`).click();
          await waitApprovalError(page);
          await settle(page, { waitMs: 500 });
          const failed = await readWorkbench(page);
          const retained = assertApprovalErrorRetained(failed, "failed row-select", aid2);
          assert(/503|UNAVAILABLE|unavailable/i.test(failed.approvals.detail.error.text), `failed row-select error text ${failed.approvals.detail.error.text}`);
          const getsBeforeRetry = approvalGets;
          await page.locator("#consoleApprovalDetailRetry").click();
          await page.waitForTimeout(750);
          await waitApprovalError(page);
          await settle(page, { waitMs: 450 });
          const still = await readWorkbench(page);
          assert(approvalGets > getsBeforeRetry, "failed row-select retry did not issue another approval GET");
          assertApprovalErrorRetained(still, "failed row-select retry-still-failing", aid2);
          fail = false;
          await page.locator("#consoleApprovalDetailRetry").click();
          await page.waitForFunction(
            (id) => {
              const detail = document.querySelector("#consoleApprovalDetail");
              return Boolean(detail && detail.getAttribute("data-approval-id") === id);
            },
            aid2,
            { timeout: 25000 }
          );
          await settle(page, { waitMs: 500 });
          const recovered = await readWorkbench(page);
          assert(recovered.approvals.detail.error.exists === false && recovered.approvals.detail.id === aid2 && recovered.approvals.detail.state === "PENDING", `row-select recovery ${recovered.approvals.detail.state}/${recovered.approvals.detail.id}`);
          assert(recovered.approvals.rows[0].selected === "true", "row selection lost after row-select recovery");
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "failed row-select wrote/decided");
          assertNoRuntimeErrors(diag, { allow503: true, label: "S3A-B13 row-select" });
          return { retained, approvalGets, recovered: { id: recovered.approvals.detail.id, state: recovered.approvals.detail.state, selected: recovered.approvals.rows[0].selected } };
        } finally {
          await page.unroute(`**/api/v1/approvals/${aid2}`);
        }
      });

      // (c) Post-decision refresh failure: notice retained while detail unavailable; then detail+notice recover.
      const aid3 = approvalId("pendingQuorumPartial");
      const tid3 = taskId("pendingQuorumPartial");
      const postRefresh = await withPage("carol", {}, async (page, diag) => {
        let failApproval = false;
        let approvalFailures = 0;
        await page.route(`**/api/v1/approvals/${aid3}`, async (route) => {
          if (failApproval) {
            approvalFailures += 1;
            await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Approval refresh unavailable (simulated)" }) });
          } else {
            await route.continue();
          }
        });
        try {
          await page.goto(`${state.webUrl}/?project=P9&task=${tid3}&approval=${aid3}&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
          await waitForStage3aScreen(page, { wait: "workbench-approval", taskKey: "pendingQuorumPartial", approvalKey: "pendingQuorumPartial", name: "postrefresh" }, state);
          await settle(page, { waitMs: 500 });
          const before = await readWorkbench(page);
          assert(before.approvals.detail.state === "PENDING" && before.approvals.detail.canDecide === "true", `post-refresh before state ${before.approvals.detail.state}/${before.approvals.detail.canDecide}`);
          const accept = before.approvals.detail.choices.find((c) => c.choice === "ACCEPT");
          assert(accept && accept.disabled === false, `post-refresh ACCEPT unavailable: ${JSON.stringify(before.approvals.detail.choices)}`);
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "post-refresh pre-click writes");
          failApproval = true;
          await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="ACCEPT"]').click();
          await page.waitForFunction(
            () => {
              const notice = document.querySelector("#consoleDecisionNotice");
              return Boolean(notice && notice.getAttribute("data-partial") === "false" && notice.getBoundingClientRect().height > 0);
            },
            null,
            { timeout: 30000 }
          );
          await settle(page, { waitMs: 800 });
          const post = await readWorkbench(page);
          assert(post.approvals.detail.notice.exists === true && post.approvals.detail.notice.partial === "false", `post-refresh decision notice missing: ${JSON.stringify(post.approvals.detail.notice)}`);
          assert(post.approvals.detail.notice.text.length > 0, "post-refresh decision notice empty");
          assert(post.approvals.detail.id === null, `post-refresh detail should be unavailable during simulated 503 (id=${post.approvals.detail.id})`);
          assert(approvalFailures >= 1, `post-refresh simulated approval failure not hit (${approvalFailures})`);
          assert(/DONE|Done/i.test(post.overview.fields.phase), `post-refresh overview phase ${post.overview.fields.phase}`);
          assert(post.approvals.detail.decisionError.exists === false, "post-refresh success must not render a decision error");
          assert(decisionPosts(diag).length === 1, `post-refresh decision POSTs ${decisionPosts(diag).length}`);
          assert(writeRequests(diag).length === 1, `post-refresh writes ${writeRequests(diag).length}`);
          const serverApproval = (await apiFetch("carol", `/v1/approvals/${aid3}`)).body;
          assert(serverApproval.state === "DECIDED" && serverApproval.decisionCount === 2 && serverApproval.approvalsRemaining === 0, "post-refresh server approval not DECIDED 2/2");
          const serverTask = (await apiFetch("carol", `/v1/tasks/${tid3}`)).body;
          assert(serverTask.phase === "DONE", `post-refresh server task phase ${serverTask.phase}`);
          // Recover: retry if offered, else wait for refresh; detail + notice both show.
          failApproval = false;
          if (await page.locator("#consoleApprovalDetailRetry").count()) {
            await page.locator("#consoleApprovalDetailRetry").click();
          }
          await page.waitForFunction(
            (id) => {
              const detail = document.querySelector("#consoleApprovalDetail");
              return Boolean(detail && detail.getAttribute("data-approval-id") === id && detail.getAttribute("data-state") === "DECIDED");
            },
            aid3,
            { timeout: 30000 }
          );
          await settle(page, { waitMs: 600 });
          const recovered = await readWorkbench(page);
          assert(recovered.approvals.detail.error.exists === false && recovered.approvals.detail.state === "DECIDED" && recovered.approvals.detail.id === aid3, `post-refresh detail recovery ${recovered.approvals.detail.state}/${recovered.approvals.detail.id}`);
          assert(recovered.approvals.detail.notice.exists === true && recovered.approvals.detail.notice.partial === "false", "post-refresh notice lost after detail recovery");
          assert(recovered.approvals.rows[0].selected === "true", "post-refresh row selection lost after recovery");
          assert(decisionPosts(diag).length === 1 && writeRequests(diag).length === 1, "post-refresh extra writes on recovery");
          assertNoRuntimeErrors(diag, { allow503: true, label: "S3A-B13 post-refresh" });
          return {
            notice: post.approvals.detail.notice,
            detailUnavailable: { id: post.approvals.detail.id, noDetail: post.approvals.detail.noDetailExists, errorCode: post.approvals.detail.error.code, retry: post.approvals.detail.error.retry },
            approvalFailures,
            overviewPhase: post.overview.fields.phase,
            server: { approval: serverApproval.state, decisions: serverApproval.decisionCount, taskPhase: serverTask.phase },
            recovered: { id: recovered.approvals.detail.id, state: recovered.approvals.detail.state, notice: recovered.approvals.detail.notice.text },
          };
        } finally {
          await page.unroute(`**/api/v1/approvals/${aid3}`);
        }
      });

      const malformedPreview = await withPage("carol", {}, async (page, diag) => {
        await page.route(`**/api/v1/approvals/${aid}`, async (route) => {
          const response = await route.fetch();
          const body = await response.json();
          body.boundFacts = { ...(body.boundFacts || {}), preview: "not-an-object" };
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        try {
          await page.goto(`${state.webUrl}/?project=P9&task=${tid}&approval=${aid}&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
          await waitForStage3aScreen(page, { wait: "workbench-approval", taskKey: "keyboardDecision", approvalKey: "keyboardDecision", name: "malformed-preview" }, state);
          await settle(page, { waitMs: 500 });
          const dom = await readWorkbench(page);
          assert(dom.approvals.detail.preview.state === "malformed", `preview state ${dom.approvals.detail.preview.state}`);
          assert(dom.approvals.detail.preview.malformed.length > 5 && /malformed|unavailable/i.test(dom.approvals.detail.preview.malformed), `preview malformed text ${dom.approvals.detail.preview.malformed}`);
          assert(dom.approvals.detail.preview.files.length === 0, "malformed preview must not render files");
          assert(dom.approvals.detail.state === "PENDING" && dom.approvals.detail.canDecide === "true", "malformed preview must not change approval state/gating");
          assert(dom.approvals.detail.choices.length === 2 && dom.approvals.detail.choices.every((c) => !c.disabled), "malformed preview must not disable decisions");
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "malformed preview page wrote/decided");
          assertNoRuntimeErrors(diag, { label: "S3A-B13 malformed preview" });
          return { state: dom.approvals.detail.preview.state, malformed: dom.approvals.detail.preview.malformed, choices: dom.approvals.detail.choices.map((c) => c.choice) };
        } finally {
          await page.unroute(`**/api/v1/approvals/${aid}`);
        }
      });
      artifacts.errors = { approvalDetail: error, rowSelect, postRefresh, malformedPreview };
      return artifacts.errors;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-B14: Hold gating + P2 polish (maker-checker copy, zh Q6/handoff, notes, wrapper, missing handoff)
  // ---------------------------------------------------------------------
  await check(
    "S3A-B14",
    "P2/Hold gating: RUNNING-only Hold (secondary; DONE/QUEUED/AWAITING_ACCEPTANCE/WAITING_DECISION show unavailable, no form/button, no invalid primary); empty legacy-controls wrapper/label hidden when no control card applies; maker-checker enabled copy only when canDecide + single merged self warning; zh Q6/handoff labels and booleans localized (no English/true-false); workspace header/legacy notes reference native workbench + Stage 3B (no stale 'until Stage 3'); handoff missing fields render — with missing-fields warning; no writes",
    "P1",
    async () => {
      // Stage 6A compact header: #consoleWorkspaceNote is contextual only (empty on a
      // plain workspace) and the stale Stage-3 intro is gone; native tabs + compact
      // legacy actions (Legacy cards / Legacy console) replace the old wording.
      const noteEn = (dom, label) => {
        assert(!/until Stage 3(?!B)|Stage 3B migration|native task workbench|shown below|Legacy operation cards remain available/i.test(dom.workspaceNote), `${label}: stale header note: ${dom.workspaceNote}`);
        assert(dom.tabs, `${label}: native workspace tabs missing`);
        assert(dom.legacyToggle && dom.legacyLink, `${label}: compact legacy actions missing (toggle=${dom.legacyToggle}, link=${dom.legacyLink})`);
        assert(/legacy/i.test(dom.legacyToggleText + " " + dom.legacyLinkText), `${label}: legacy actions missing legacy labels: ${JSON.stringify({ t: dom.legacyToggleText, l: dom.legacyLinkText })}`);
        assert(dom.workspaceNote.length <= 200, `${label}: header note not compact (${dom.workspaceNote.length} chars): ${dom.workspaceNote.slice(0, 120)}`);
        assert(!/until Stage 3(?!B)/i.test(dom.workspaceText), `${label}: stale 'until Stage 3' visible in workspace text`);
        assert(!/Legacy task, approval, control, goal, audit and handoff cards remain below/i.test(dom.workspaceText), `${label}: old legacy-remain-below note still visible`);
      };
      // Tasks not mutated by B03–B12 at this point: handoffQ6 stays RUNNING,
      // done/queued/legacyUnsupported stay terminal/queued, a1Pending stays
      // WAITING_DECISION, finalExpired stays AWAITING_ACCEPTANCE, pendingQuorumZero stays pending.
      const cases = [
        { actor: "alice", taskKey: "handoffQ6", approvalKey: null, wait: "workbench-ready", phase: "RUNNING", available: true, cards: "empty" },
        { actor: "carol", taskKey: "done", approvalKey: null, wait: "workbench-ready", phase: "DONE", available: false, cards: "empty" },
        { actor: "carol", taskKey: "queued", approvalKey: null, wait: "workbench-ready", phase: "QUEUED", available: false, cards: "empty" },
        { actor: "carol", taskKey: "legacyUnsupported", approvalKey: null, wait: "workbench-ready", phase: "QUEUED", available: false, cards: "empty" },
        { actor: "carol", taskKey: "a1Pending", approvalKey: "a1Pending", wait: "workbench-approval", phase: "WAITING_DECISION", available: false, cards: "empty" },
        { actor: "alice", taskKey: "a1Pending", approvalKey: "a1Pending", wait: "workbench-approval", phase: "WAITING_DECISION", available: false, cards: "empty" },
        { actor: "carol", taskKey: "pendingQuorumZero", approvalKey: "pendingQuorumZero", wait: "workbench-approval", phase: "AWAITING_ACCEPTANCE", available: false, cards: "empty" },
        { actor: "alice", taskKey: "finalExpired", approvalKey: "finalExpired", wait: "workbench-approval", phase: "AWAITING_ACCEPTANCE", available: false, cards: "empty" },
      ];
      const gating = [];
      for (const c of cases) {
        const label = `${c.actor}/${c.taskKey}`;
        const result = await withPage(c.actor, {}, async (page, diag) => {
          await gotoStage3aScreen(page, { wait: c.wait, taskKey: c.taskKey, approvalKey: c.approvalKey || undefined, name: `b14-${c.taskKey}` }, state);
          await settle(page, { waitMs: 450 });
          const dom = await readWorkbench(page);
          assertWorkbenchSurface(dom, label);
          noteEn(dom, label);
          const hold = assertHoldGating(dom, label, { available: c.available });
          assert(dom.legacy.legacyControlsArea === false && dom.legacy.legacyControlsEmptyAttr === "true", `${label}: wrapper should be hidden/empty in native default`);
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, `${label}: wrote/decided`);
          assertNoRuntimeErrors(diag, { label: `S3A-B14 ${label}` });
          return { available: hold.available, phase: hold.phase, buttonPresent: hold.buttonPresent, unavailable: hold.unavailable.slice(0, 120), cards: dom.legacy.legacyControlCards, dataEmpty: dom.legacy.legacyControlsEmptyAttr };
        });
        gating.push({ actor: c.actor, task: c.taskKey, ...result });
      }

      // Maker-checker enabled/blocked copy and merged self warning.
      const makerChecker = {};
      // Pending tasks still available after B03–B13: a1Pending (task-11) and
      // pendingQuorumZero (task-7); completed/expired cases are read-only.
      const mcCases = [
        { key: "alice/a1Pending-self", actor: "alice", taskKey: "a1Pending", approvalKey: "a1Pending", self: true },
        { key: "carol/a1Pending-enabled", actor: "carol", taskKey: "a1Pending", approvalKey: "a1Pending", self: false, enabled: true },
        { key: "alice/pendingQuorumZero-self", actor: "alice", taskKey: "pendingQuorumZero", approvalKey: "pendingQuorumZero", self: true },
        { key: "erin/a2Decision-decided", actor: "erin", taskKey: "a2Decision", approvalKey: "a2Decision", self: false, disabled: true },
        { key: "alice/finalExpired", actor: "alice", taskKey: "finalExpired", approvalKey: "finalExpired", self: false, disabled: true },
        { key: "carol/done-decided", actor: "carol", taskKey: "done", approvalKey: "done", self: false, disabled: true },
      ];
      for (const c of mcCases) {
        makerChecker[c.key] = await withPage(c.actor, {}, async (page, diag) => {
          await gotoStage3aScreen(page, { wait: "workbench-approval", taskKey: c.taskKey, approvalKey: c.approvalKey, name: `b14-mc-${c.key.replace(/\//g, "-")}` }, state);
          await settle(page, { waitMs: 400 });
          const dom = await readWorkbench(page);
          const d = dom.approvals.detail;
          assert(d.makerChecker.exists || d.selfWarning.exists || c.actor === "carol" && c.taskKey === "done", `${c.key}: neither maker-checker note nor self warning rendered`);
          if (c.self) {
            assert(!/decisions are enabled|可以决定/i.test(d.text), `${c.key}: enabled copy shown for self: ${d.selfWarning.text}`);
            assert(d.canDecide === "false", `${c.key}: self canDecide ${d.canDecide}`);
            assert(d.selfWarning.exists === true && d.selfWarning.selfBlocked === "true" && d.selfWarning.makerChecker === "true", `${c.key}: merged self warning missing: ${JSON.stringify(d.selfWarning)}`);
            assert(d.makerChecker.exists === false, `${c.key}: duplicate maker-checker note rendered for self`);
            assert(/creator|self-approve|another approver/i.test(d.selfWarning.text), `${c.key}: self warning copy ${d.selfWarning.text}`);
            assert(d.choices.every((ch) => ch.disabled), `${c.key}: self choices should be disabled`);
          } else if (c.enabled) {
            assert(d.canDecide === "true", `${c.key}: canDecide ${d.canDecide}`);
            assert(d.makerChecker.exists === true && d.makerChecker.canDecide === "true" && d.makerChecker.selfBlocked === "false", `${c.key}: maker-checker attrs ${JSON.stringify(d.makerChecker)}`);
            assert(/enabled/i.test(d.makerChecker.text), `${c.key}: enabled copy missing: ${d.makerChecker.text}`);
            assert(d.selfWarning.exists === false, `${c.key}: self warning shown for non-self`);
          } else if (c.disabled) {
            assert(!/decisions are enabled|可以决定/i.test(d.text), `${c.key}: enabled copy shown when canDecide=false: ${d.makerChecker.text}`);
            assert(d.canDecide === "false", `${c.key}: canDecide ${d.canDecide}`);
            assert(d.makerChecker.exists === true && d.makerChecker.canDecide === "false", `${c.key}: blocked maker-checker note missing: ${JSON.stringify(d.makerChecker)}`);
            assert(/disabled|not available|cannot|not permitted/i.test(d.makerChecker.text), `${c.key}: blocked copy missing: ${d.makerChecker.text}`);
            assert(d.selfWarning.exists === false, `${c.key}: self warning shown for non-self`);
          }
          if (c.key === "erin/a2Decision-decided") {
            // After B04 this approval is DECIDED 2/2 (not PENDING), so the
            // pending-time "already decided" banner may be replaced by the
            // blocked/decided maker-checker copy; either way no enabled copy.
            assert(d.alreadyDecided.exists === true || /already|decided/i.test(d.makerChecker.text), `erin decided/blocked copy missing: ${d.makerChecker.text}`);
            assert(d.notExecutable.exists === false, "decided approval should not render not-executable warning");
          }
          if (c.key === "alice/finalExpired") {
            assert(d.notExecutable.exists === true && d.notExecutable.value === "false", "expired not-executable warning missing");
          }
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, `${c.key}: wrote/decided`);
          assertNoRuntimeErrors(diag, { label: `S3A-B14 mc ${c.key}` });
          return { canDecide: d.canDecide, makerChecker: d.makerChecker, selfWarning: d.selfWarning, alreadyDecided: d.alreadyDecided.exists, notExecutable: d.notExecutable.exists, choices: d.choices.map((ch) => ({ choice: ch.choice, disabled: ch.disabled })) };
        });
      }

      // zh Q6/handoff localization + notes + booleans.
      const zh = await withPage("alice", { lang: "zh" }, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "handoffQ6", name: "b14-zh" }, state, { lang: "zh", theme: "light" });
        await settle(page, { waitMs: 1600 });
        const dom = await readWorkbench(page);
        assert(!/直至阶段 3(?!B)|Stage 3B|原生任务工作台|如下所示/.test(dom.workspaceNote), `zh stale/obsolete header note: ${dom.workspaceNote}`);
        assert(dom.tabs, "zh native workspace tabs missing");
        assert(dom.legacyToggle && dom.legacyLink, `zh compact legacy actions missing: ${JSON.stringify({ t: dom.legacyToggle, l: dom.legacyLink })}`);
        assert(/(旧版|卡片|Legacy)/.test(dom.legacyToggleText + " " + dom.legacyLinkText), `zh legacy labels: ${JSON.stringify({ t: dom.legacyToggleText, l: dom.legacyLinkText })}`);
        assert(dom.workspaceNote.length <= 200, `zh header note not compact (${dom.workspaceNote.length} chars): ${dom.workspaceNote.slice(0, 120)}`);
        const q6 = dom.context.text;
        assert(dom.context.rows.length === 1, `zh Q6 rows ${dom.context.rows.length}`);
        assert(!/\bgoal v\d|\bincluded\b|\bomitted\b|summary sources|\btokens\b|not reported/i.test(q6), `zh Q6 still has English labels: ${q6.slice(0, 500)}`);
        assert(/清单 manifest-1 · 目标 v1/.test(q6), `zh Q6 manifest head: ${q6.slice(0, 160)}`);
        assert(/已纳入 2/.test(q6) && /已省略 1/.test(q6) && /摘要来源 1/.test(q6), `zh Q6 included/omitted/sources: ${q6.slice(0, 600)}`);
        assert(/目标 1/.test(q6) && /约束 1/.test(q6), `zh Q6 kind labels: ${q6.slice(0, 600)}`);
        assert(/1200\s*词元/.test(q6) && /conservative-char-estimate/.test(q6), `zh Q6 token estimate: ${q6.slice(0, 600)}`);
        const rowFields = dom.context.rows[0].fields;
        assert(!/\bincluded\b|\bomitted\b|summary sources|goal v|\btokens\b|not reported/i.test(JSON.stringify(rowFields)), `zh Q6 row fields English: ${JSON.stringify(rowFields)}`);
        assert(/已纳入 2/.test(rowFields.evidence || "") && /已省略 1/.test(rowFields.evidence || ""), `zh Q6 evidence field: ${rowFields.evidence}`);
        assert(/词元/.test(rowFields.tokenEstimate || ""), `zh Q6 tokenEl: ${rowFields.tokenEstimate}`);
        const h = dom.handoff.text;
        assert(dom.handoff.state === "ok", `zh handoff state ${dom.handoff.state}`);
        assert(!/\bdecisionRef\b|\bapprovalRev\b|\bcreated\b|\bupdated\b|\btrue\b|\bfalse\b|\bPASS\b|\bFAIL\b|\bUNKNOWN\b|\bmissing\b/i.test(h), `zh handoff still has English labels/booleans: ${h.slice(0, 900)}`);
        assert(/决定引用/.test(h) && /审批版本/.test(h) && /创建/.test(h) && /更新/.test(h), `zh handoff approval meta labels: ${h.slice(0, 900)}`);
        assert(/总计 1 · 通过 1 · 失败 0 · 未知 0 · 缺失 0/.test(h), `zh handoff assertions summary: ${h.slice(0, 900)}`);
        const f = dom.handoff.fields;
        const fv = dom.handoff.fieldValues;
        assert(f.priorBundleEligible === "是" && fv.priorBundleEligible === "true", `zh handoff priorBundleEligible ${JSON.stringify({ text: f.priorBundleEligible, value: fv.priorBundleEligible })}`);
        assert(f.truncated === "否" && fv.truncated === "false", `zh handoff truncated ${JSON.stringify({ text: f.truncated, value: fv.truncated })}`);
        assert(/是/.test(h) && !/\btrue\b/.test(h), "zh handoff boolean rendering");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "zh Q6/handoff wrote/decided");
        assertNoRuntimeErrors(diag, { label: "S3A-B14 zh" });
        return { headerNote: dom.workspaceNote, q6Evidence: rowFields.evidence, q6Token: rowFields.tokenEstimate, handoffApproval: dom.handoff.approvals[0]?.text || "", booleans: { priorBundleEligible: f.priorBundleEligible, truncated: f.truncated }, assertions: f.assertions };
      });

      // Handoff missing fields render — (not 0), with missing-fields warning.
      const missing = await withPage("alice", {}, async (page, diag) => {
        await page.route(`**/api/v1/tasks/${taskId("handoffQ6")}`, async (route) => {
          const response = await route.fetch();
          const body = await response.json();
          assert(body.latestHandoff && typeof body.latestHandoff === "object", "fixture latestHandoff missing");
          const h = { ...body.latestHandoff };
          delete h.priorApprovalCount;
          delete h.priorManifestCount;
          delete h.priorManifests;
          delete h.assertions;
          delete h.assertionSummary;
          delete h.priorBundleEligible;
          delete h.truncated;
          body.latestHandoff = h;
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        try {
          await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "handoffQ6", name: "b14-missing" }, state);
          await settle(page, { waitMs: 1200 });
          const dom = await readWorkbench(page);
          const f = dom.handoff.fields;
          const fv = dom.handoff.fieldValues;
          assert(dom.handoff.state === "ok", `missing handoff state ${dom.handoff.state}`);
          assert(f.priorApprovalCount === "—" && fv.priorApprovalCount === "unknown", `missing priorApprovalCount ${JSON.stringify({ text: f.priorApprovalCount, value: fv.priorApprovalCount })}`);
          assert(f.manifestCount === "—" && fv.manifestCount === "unknown", `missing manifestCount ${JSON.stringify({ text: f.manifestCount, value: fv.manifestCount })}`);
          assert(f.priorBundleEligible === "—" && fv.priorBundleEligible === "unknown", `missing priorBundleEligible ${JSON.stringify({ text: f.priorBundleEligible, value: fv.priorBundleEligible })}`);
          assert(f.truncated === "—" && fv.truncated === "unknown", `missing truncated ${JSON.stringify({ text: f.truncated, value: fv.truncated })}`);
          assert(/—/.test(f.assertions) && !/\b0\b/.test(f.assertions), `missing assertions summary should use — not 0: ${f.assertions}`);
          assert(dom.handoff.warningKeys.includes("wbHandoffWarnMissingFields"), `missing-fields warning absent: ${JSON.stringify(dom.handoff.warningKeys)}`);
          assert(dom.handoff.warnings.length > 0 && !/\bnull\b|undefined|\bNaN\b/.test(dom.handoff.text), `missing handoff rendered null/undefined: ${dom.handoff.text.slice(0, 500)}`);
          assert(dom.handoff.approvals.length === 1, "missing-field mock should keep priorApprovals list");
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "missing handoff wrote/decided");
          assertNoRuntimeErrors(diag, { label: "S3A-B14 missing handoff" });
          return { fields: { priorApprovalCount: f.priorApprovalCount, manifestCount: f.manifestCount, priorBundleEligible: f.priorBundleEligible, truncated: f.truncated, assertions: f.assertions }, values: { priorApprovalCount: fv.priorApprovalCount, manifestCount: fv.manifestCount, priorBundleEligible: fv.priorBundleEligible, truncated: fv.truncated }, warnings: dom.handoff.warningKeys };
        } finally {
          await page.unroute(`**/api/v1/tasks/${taskId("handoffQ6")}`);
        }
      });

      artifacts.polish = { holdGating: gating, makerChecker, zh, missingHandoff: missing };
      return artifacts.polish;
    }
  );

  // ---------------------------------------------------------------------
  // S3A-K01: keyboard-only + IME + aria-live + semantics
  // ---------------------------------------------------------------------
  await check(
    "S3A-K01",
    "Keyboard/IME/a11y: Tab reaches approval select/choice with visible focus, Enter performs ACCEPT decision and aria-live notice, no mouse; IME composition in Hold reason does not submit; Escape returns to list; semantics/roles/no positive tabindex",
    "P1",
    async () => {
      const tid = taskId("keyboardDecision");
      const aid = approvalId("keyboardDecision");
      const keyboard = await withPage("carol", {}, async (page, diag) => {
        await page.goto(`${state.webUrl}/?project=P9&task=${tid}&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
        await waitForStage3aScreen(page, { wait: "workbench-approval", taskKey: "keyboardDecision", approvalKey: "keyboardDecision", name: "kbd" }, state);
        await settle(page, { waitMs: 500 });
        // Semantics snapshot.
        const semantics = await page.evaluate(() => {
          const q = (s) => document.querySelector(s);
          const workbench = q("#consoleWorkbenchOverview")?.parentElement;
          const focusables = [...document.querySelectorAll("#consoleWorkbenchOverview button, #consoleWorkbenchOverview input, #consoleWorkbenchOverview a[href], #consoleApprovals button, #consoleApprovals a[href], #consoleActivity button, #consoleContextAudit button")];
          return {
            // Stage 6A: the Overview section heading is the tab heading (#consoleTabHeading-overview, h2);
            // Overview itself has no visible h2 (only the tab heading + sr-only compat title).
            headings: [...document.querySelectorAll("#consoleTabHeading-overview, #consoleApprovals h2, #consoleActivity h2, #consoleContextAudit h2, #consoleHandoff h2")].map((h) => h.tagName),
            approvalListTag: q("#consoleApprovalList")?.tagName || null,
            approvalListLabel: q("#consoleApprovalList")?.getAttribute("aria-label") || "",
            activityListTag: q("#consoleActivityList")?.tagName || null,
            choicesRole: q("#consoleApprovalChoices")?.getAttribute("role") || "",
            choicesLabel: q("#consoleApprovalChoices")?.getAttribute("aria-label") || "",
            statusLive: [q("#consoleDecisionStatus")?.getAttribute("role"), q("#consoleDecisionStatus")?.getAttribute("aria-live")],
            noticeLive: [q("#consoleDecisionNotice")?.getAttribute("role"), q("#consoleDecisionNotice")?.getAttribute("aria-live")],
            positiveTabindex: [...document.querySelectorAll("#consoleWorkspace [tabindex]")].filter((el) => Number(el.getAttribute("tabindex")) > 0).length,
            focusableCount: focusables.length,
            buttonsWithoutName: [...document.querySelectorAll("#consoleWorkspace button")].filter((b) => {
              // Collapsed <details> content is not rendered: innerText is empty even
              // though the button has visible text in textContent (6A disclosures).
              const name = (b.innerText || b.textContent || b.getAttribute("aria-label") || b.getAttribute("title") || "").trim();
              return !name;
            }).length,
            workbenchLandmarks: [...document.querySelectorAll("#consoleWorkspace [data-wb-section]")].map((s) => s.getAttribute("data-wb-section")),
          };
        });
        assert(semantics.headings.length >= 4 && semantics.headings.every((tag) => tag === "H2"), `headings ${JSON.stringify(semantics.headings)}`);
        assert(semantics.approvalListTag === "UL" && semantics.approvalListLabel.length > 0, "approval list semantics");
        assert(semantics.activityListTag === "UL", "activity list semantics");
        assert(semantics.choicesRole === "group" && semantics.choicesLabel.length > 0, "choices group semantics");
        assert(semantics.statusLive[0] === "status" && semantics.statusLive[1] === "polite", `decision status live ${JSON.stringify(semantics.statusLive)}`);
        assert(semantics.noticeLive[0] == null || (semantics.noticeLive[0] === "status" && semantics.noticeLive[1] === "polite"), `decision notice live ${JSON.stringify(semantics.noticeLive)}`);
        assert(semantics.positiveTabindex === 0, "positive tabindex in workspace");
        assert(semantics.buttonsWithoutName === 0, "buttons without accessible names");
        // Stage 3B adds goal/controls/steer/takeover sections after handoff.
        assert(semantics.workbenchLandmarks.length === 9 && ["overview", "approvals", "activity", "context-audit", "handoff", "goal", "controls", "steer", "takeover"].every((s) => semantics.workbenchLandmarks.includes(s)), `workbench sections ${JSON.stringify(semantics.workbenchLandmarks)}`);
        // Keyboard-only: Tab to approval select/choice, Enter decides ACCEPT.
        const stops = [];
        let selectedReloaded = false;
        let chosen = null;
        for (let i = 0; i < 180; i += 1) {
          await page.keyboard.press("Tab");
          const entry = await page.evaluate(() => {
            const el = document.activeElement;
            if (!el || el === document.body) return null;
            const style = getComputedStyle(el);
            const rect = el.getBoundingClientRect();
            return {
              tag: el.tagName,
              id: el.id || null,
              action: el.getAttribute("data-wb-action"),
              approvalId: el.getAttribute("data-approval-id"),
              choice: el.getAttribute("data-choice"),
              text: (el.innerText || el.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim().slice(0, 60),
              visible: rect.width > 0 && rect.height > 0,
              focusVisible: el.matches(":focus-visible"),
              outline: `${style.outlineStyle} ${style.outlineWidth}`,
              shadow: style.boxShadow,
            };
          });
          if (!entry) continue;
          stops.push(entry);
          if (entry.action === "select-approval" && entry.approvalId === aid && !selectedReloaded) {
            await page.keyboard.press("Enter");
            selectedReloaded = true;
            await page.waitForTimeout(500);
            continue;
          }
          if (entry.action === "decide" && entry.choice === "ACCEPT" && entry.approvalId === aid) {
            chosen = entry;
            break;
          }
        }
        assert(chosen, `keyboard never reached ACCEPT choice; stops=${JSON.stringify(stops.slice(0, 20).map((s) => s.text || s.id))}`);
        assert(stops.some((s) => s.action === "select-approval" || s.action === "decide"), "keyboard did not reach approval controls");
        const focusVisibleStops = stops.filter((s) => s.focusVisible);
        assert(focusVisibleStops.length >= Math.min(2, stops.length), `too few focus-visible stops: ${focusVisibleStops.length}/${stops.length}`);
        // Focus indicator check: at least outline or shadow on all focus-visible stops.
        const missingIndicator = focusVisibleStops.filter((s) => {
          const outlineVisible = !/none 0px/.test(s.outline) && !/none 0px none/.test(s.outline);
          const shadowVisible = s.shadow && s.shadow !== "none";
          return !outlineVisible && !shadowVisible;
        });
        assert(missingIndicator.length === 0, `focus-visible controls without indicator: ${JSON.stringify(missingIndicator.slice(0, 3))}`);
        assert(decisionPosts(diag).length === 0, "keyboard decision activated before Enter");
        await page.keyboard.press("Enter");
        await page.waitForFunction(
          () => document.querySelector("#consoleDecisionNotice")?.getAttribute("data-partial") === "false",
          null,
          { timeout: 25000 }
        );
        await settle(page, { waitMs: 600 });
        const dom = await readWorkbench(page);
        assert(dom.approvals.detail.state === "DECIDED" && dom.approvals.detail.canDecide === "false", `keyboard decision detail ${dom.approvals.detail.state}`);
        assert(dom.approvals.detail.decisions.length === 1 && dom.approvals.detail.decisions[0].actor === "carol@example.com" && dom.approvals.detail.decisions[0].choice === "ACCEPT", "keyboard decision not recorded");
        assert(dom.approvals.detail.notice.exists && dom.approvals.detail.notice.partial === "false" && dom.approvals.detail.notice.role === "status", "keyboard decision notice/role");
        assert(dom.approvals.detail.notice.live === "polite", `keyboard decision notice aria-live ${dom.approvals.detail.notice.live}`);
        const active = await page.evaluate(() => ({
          id: document.activeElement?.id || "",
          tag: document.activeElement?.tagName || "",
          live: document.activeElement?.getAttribute("aria-live") || "",
          role: document.activeElement?.getAttribute("role") || "",
        }));
        assert(active.id === "consoleDecisionNotice" && active.live === "polite" && active.role === "status", `decision result not focused/announced: ${JSON.stringify(active)}`);
        assert(decisionPosts(diag).length === 1, `keyboard decision POSTs ${decisionPosts(diag).length}`);
        assert(writeRequests(diag).length === 1, `keyboard page writes ${writeRequests(diag).length}`);
        assertNoRuntimeErrors(diag, { label: "S3A-K01 keyboard" });
        const serverApproval = (await apiFetch("carol", `/v1/approvals/${aid}`)).body;
        const serverTask = (await apiFetch("carol", `/v1/tasks/${tid}`)).body;
        assert(serverApproval.state === "DECIDED" && serverTask.phase === "DONE", "keyboard server state");
        return {
          semantics,
          keyboard: { stops: stops.length, selectViaKeyboard: selectedReloaded, chosen: chosen.text, focusVisibleStops: focusVisibleStops.length },
          decision: { state: dom.approvals.detail.state, decisions: dom.approvals.detail.decisions, notice: dom.approvals.detail.notice.text, focused: active, posts: 1 },
          server: { approvalState: serverApproval.state, taskPhase: serverTask.phase },
        };
      });

      const ime = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "handoffQ6", name: "ime" }, state);
        await settle(page, { waitMs: 500 });
        // Stage 6B: the hold reason lives in the shared confirm dialog.
        await page.locator("#consoleHoldButton").click();
        await page.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return Boolean(d && !d.hidden && d.getClientRects().length > 0); }, null, { timeout: 10000 });
        await page.waitForTimeout(300);
        const holdInput = page.locator("#consoleConfirmReason");
        await holdInput.click();
        await holdInput.fill("");
        let imeSupported = true;
        let compositionValue = "";
        try {
          const cdp = await page.context().newCDPSession(page);
          await cdp.send("Input.imeSetComposition", { text: "hold", selectionStart: 4, selectionEnd: 4 });
          await page.waitForTimeout(250);
          compositionValue = await holdInput.inputValue();
          await cdp.send("Input.insertText", { text: "hold-中文" });
          await cdp.send("Input.imeSetComposition", { text: "", selectionStart: 0, selectionEnd: 0 });
          await page.waitForTimeout(250);
          await cdp.detach().catch(() => {});
        } catch {
          imeSupported = false;
        }
        const afterIme = await page.evaluate(() => {
          const q = (s) => document.querySelector(s);
          const dlg = q("#consoleConfirmDialog");
          const err = q("#consoleConfirmError");
          return {
            value: q("#consoleConfirmReason")?.value || "",
            dialog: Boolean(dlg && dlg.getClientRects().length > 0 && !dlg.hidden),
            kind: q("#consoleConfirmSubmit")?.getAttribute("data-confirm-kind") || "",
            holdAvailable: q("#consoleHoldArea")?.getAttribute("data-hold-available") || "",
            phase: q('[data-wb-overview="phase"]')?.textContent || "",
            notice: q("#consoleHoldNotice")?.textContent || "",
            error: Boolean(err && err.getClientRects().length > 0),
            labelled: Boolean(q("#consoleConfirmReason")?.closest("label") || q("#consoleConfirmReason")?.getAttribute("aria-label") || q("#consoleConfirmReason")?.getAttribute("aria-labelledby") || (q("#consoleConfirmReason")?.id && q(`label[for="${q("#consoleConfirmReason").id}"]`))),
          };
        });
        assert(afterIme.holdAvailable === "true", `IME page Hold should be available: ${JSON.stringify(afterIme)}`);
        assert(afterIme.dialog && afterIme.kind === "hold", `IME hold confirm missing: ${JSON.stringify({ d: afterIme.dialog, k: afterIme.kind })}`);
        assert(afterIme.notice === "" && afterIme.error === false, `IME composition triggered/submitted Hold: ${JSON.stringify(afterIme)}`);
        assert(holdPostsFrom(diag) === 0, "IME composition submitted hold");
        assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, "IME page wrote/decided");
        assert(afterIme.labelled === true, "Hold reason field not labelled in shared confirm");
        if (imeSupported) assert(afterIme.value.includes("hold"), `IME composition value lost: ${JSON.stringify(afterIme.value)}`);
        await page.keyboard.press("Escape");
        await page.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return !d || d.hidden || d.getClientRects().length === 0; }, null, { timeout: 8000 });
        assert(holdPostsFrom(diag) === 0, "Escape after IME composition submitted hold");
        assertNoRuntimeErrors(diag, { label: "S3A-K01 IME" });
        return { imeSupported, compositionValue, value: afterIme.value, holdPosts: 0, labelled: afterIme.labelled };
      });

      const escape = await withPage("carol", {}, async (page, diag) => {
        await gotoStage3aScreen(page, { wait: "workbench-ready", taskKey: "running", name: "escape" }, state);
        await settle(page, { waitMs: 400 });
        // Focus the workspace heading (as openWorkspace does); the Escape
        // handler is attached to #consoleRoot, so a direct-deep-link page whose
        // active element stays <body> is outside that listener.
        await page.locator("#consoleWorkspaceTitle").focus();
        await page.keyboard.press("Escape");
        await page.waitForFunction(() => {
          const rows = document.querySelectorAll("[data-needs-row]").length;
          const view = document.querySelector("#consoleView")?.getAttribute("data-view");
          return view === "needs" && rows >= 1 && !new URLSearchParams(location.search).get("task");
        }, null, { timeout: 15000 });
        await settle(page, { waitMs: 300 });
        assert(!page.url().includes("task="), "Escape did not clear task URL");
        assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, "Escape wrote/decided");
        return { url: page.url(), needsRows: await page.locator("[data-needs-row]").count() };
      });
      artifacts.keyboard = { ...keyboard, ime, escape };
      return artifacts.keyboard;
    }
  );

  function holdPostsFrom(diag) {
    return diag.requests.filter((request) => request.method === "POST" && /\/hold$/.test(new URL(request.url).pathname)).length;
  }

  // ---------------------------------------------------------------------
  // S3A-L01: layout audit across all Stage 3A screens
  // ---------------------------------------------------------------------
  if (!process.argv.includes("--no-layout")) {
    await check(
      "S3A-L01",
      "Layout audit: 18 Stage 3A screens × 1440/1024/390 × light/dark × en/zh spot: no overflow, clipped primary controls, topbar overlap, mobile <44px native controls; workspace panels/sections within width; legacy fallback intact",
      "P0",
      async () => {
        const reports = [];
        const configs = [
          { vp: "1440x900", width: 1440, height: 900, theme: "light", lang: "en" },
          { vp: "1024x768", width: 1024, height: 768, theme: "light", lang: "en" },
          { vp: "390x844", width: 390, height: 844, theme: "light", lang: "en" },
          { vp: "390x844", width: 390, height: 844, theme: "dark", lang: "zh" },
        ];
        for (const screen of STAGE3A_SCREENS) {
          for (const cfg of configs) {
            const result = await withPage(
              screen.actor,
              { viewport: { width: cfg.width, height: cfg.height }, lang: cfg.lang, theme: cfg.theme },
              async (page, diag) => {
                await gotoStage3aScreen(page, screen, state, { lang: cfg.lang, theme: cfg.theme, scroll: Boolean(screen.scrollTo) });
                await settle(page, { waitMs: 300 });
                const audit = await layoutAudit(page);
                const layout = await page.evaluate(() => {
                  const q = (sel) => document.querySelector(sel);
                  const rect = (sel) => {
                    const el = q(sel);
                    if (!el || el.closest("[hidden]") || getComputedStyle(el).display === "none") return null;
                    const box = el.getBoundingClientRect();
                    if (box.height <= 0) return null;
                    return { top: Math.round(box.top + window.scrollY), bottom: Math.round(box.bottom + window.scrollY), left: Math.round(box.left), right: Math.round(box.right), width: Math.round(box.width), height: Math.round(box.height) };
                  };
                  return {
                    workspace: rect("#consoleWorkspace"),
                    overview: rect("#consoleWorkbenchOverview"),
                    panels: rect("#consoleWorkspacePanels"),
                    approvals: rect("#consoleApprovals"),
                    activity: rect("#consoleActivity"),
                    context: rect("#consoleContextAudit"),
                    handoff: rect("#consoleHandoff"),
                    legacyShell: rect("#legacyShell"),
                    legacyTask: rect("#legacyTaskSection"),
                    legacyApproval: rect("#legacyApprovalSection"),
                    controls: rect("#consoleLegacyControls"),
                    tabs: rect("#consoleWorkspaceTabs"),
                    activePanel: rect('[role="tabpanel"][data-tab-panel]:not([hidden])'),
                    nativeVisible: Boolean(rect("#consoleWorkspaceTabs") || rect("#consoleWorkbenchOverview")),
                    overviewVisible: Boolean(rect("#consoleWorkbenchOverview")),
                    approvalsVisible: Boolean(rect("#consoleApprovals")),
                    viewportWidth: window.innerWidth,
                  };
                });
                const errors = {
                  pageErrors: diag.pageErrors,
                  httpErrors: diag.httpErrors.filter((entry) => !(screen.prepare === "approval-error" && entry.status === 503)),
                  consoleErrors: diag.consoleErrors.filter((message) => !(screen.prepare === "approval-error" && EXPECTED_CONSOLE_PATTERNS.some((p) => p.test(message)))),
                };
                return { audit, layout, errors };
              }
            );
            const { audit, layout, errors } = result;
            const issues = [];
            if (audit.horizontalOverflow) issues.push(`horizontalOverflow ${audit.overflowPx}px`);
            if (audit.primaryClipped.length) issues.push(`clipped ${JSON.stringify(audit.primaryClipped.map((c) => c.text || c.id || c.cls))}`);
            if (audit.topbarOverlaps.length) issues.push(`topbar overlaps ${audit.topbarOverlaps.length}`);
            if (cfg.vp === "390x844" && audit.smallConsoleTargets.length) issues.push(`mobile <44px console targets ${JSON.stringify(audit.smallConsoleTargets.map((c) => ({ id: c.id, text: c.text, w: c.rect.width, h: c.rect.height })))}`);
            if (audit.contentLayout && audit.contentLayout.hidden === false && (!audit.contentLayout.fullWidth || !audit.contentLayout.leftAligned)) issues.push(`content layout ${JSON.stringify(audit.contentLayout)}`);
            if (screen.legacy) {
              if (layout.nativeVisible) issues.push("native workbench visible in legacy fallback");
              if (!layout.legacyTask || !layout.legacyApproval) issues.push("legacy fallback cards missing");
            } else {
              // Stage 6A: each screen opens its tab; only Evidence screens show the
              // SOP/evidence panels, only Overview screens show Overview, etc.
              const screenTab = stage3aTabForScreen(screen);
              if (!layout.nativeVisible || !layout.tabs || !layout.activePanel) issues.push(`native workspace tabs/active panel missing (tab=${screenTab})`);
              if (screenTab === "evidence") {
                if (!layout.panels) issues.push("SOP/evidence panels missing");
                if (layout.panels && (layout.panels.left < 0 || layout.panels.right > layout.viewportWidth + 1)) issues.push("panels outside viewport");
                if (layout.workspace && layout.panels && layout.panels.width < layout.workspace.width * 0.75) issues.push(`panels width ratio ${(layout.panels.width / layout.workspace.width).toFixed(2)}`);
              }
              if (screenTab === "overview" && !layout.overviewVisible) issues.push("overview panel not visible");
              if (screenTab === "approvals" && !layout.approvalsVisible) issues.push("approvals panel not visible");
            }
            if (errors.pageErrors.length || errors.httpErrors.length || errors.consoleErrors.length) issues.push(`runtime errors ${JSON.stringify(errors)}`);
            reports.push({
              screen: screen.name,
              vp: cfg.vp,
              theme: cfg.theme,
              lang: cfg.lang,
              overflowPx: audit.overflowPx,
              horizontalOverflow: audit.horizontalOverflow,
              clippedPrimary: audit.primaryClipped.length,
              topbarOverlaps: audit.topbarOverlaps.length,
              smallConsoleTargets: audit.smallConsoleTargets.length,
              smallLegacyTargets: audit.smallLegacyTargets.length,
              nativeVisible: layout.nativeVisible,
              layout,
              issues,
            });
            assert(issues.length === 0, `${screen.name}/${cfg.vp}/${cfg.theme}/${cfg.lang}: ${issues.join("; ")}`);
          }
        }
        artifacts.layout = reports;
        return {
          views: reports.length,
          overflowViews: reports.filter((r) => r.horizontalOverflow).length,
          clippedViews: reports.filter((r) => r.clippedPrimary > 0).length,
          topbarOverlapViews: reports.filter((r) => r.topbarOverlaps > 0).length,
          mobileSmallConsoleTargets: reports.filter((r) => r.vp === "390x844").reduce((n, r) => n + r.smallConsoleTargets, 0),
          maxOverflowPx: Math.max(0, ...reports.map((r) => r.overflowPx)),
        };
      }
    );
  }

  // ---------------------------------------------------------------------
  // S3A-X01: axe-core on all Stage 3A screens
  // ---------------------------------------------------------------------
  if (!process.argv.includes("--no-axe")) {
    await check(
      "S3A-X01",
      "axe-core: 18 Stage 3A screens (desktop 1440 light/en, mobile 390 dark/zh, + 1024 spot on 3 screens): 0 critical/serious violations",
      "P0",
      async () => {
        const cases = [];
        for (const screen of STAGE3A_SCREENS) {
          cases.push({ screen, vp: "1440x900", width: 1440, height: 900, theme: "light", lang: "en" });
          cases.push({ screen, vp: "390x844", width: 390, height: 844, theme: "dark", lang: "zh" });
        }
        for (const name of ["workbench-overview-running", "workbench-handoff-context", "legacy-full-fallback"]) {
          cases.push({ screen: STAGE3A_SCREENS.find((s) => s.name === name), vp: "1024x768", width: 1024, height: 768, theme: "light", lang: "en" });
        }
        const results = [];
        for (const cfg of cases) {
          await withPage(
            cfg.screen.actor,
            { viewport: { width: cfg.width, height: cfg.height }, lang: cfg.lang, theme: cfg.theme },
            async (page) => {
              await gotoStage3aScreen(page, cfg.screen, state, { lang: cfg.lang, theme: cfg.theme, scroll: Boolean(cfg.screen.scrollTo) });
              await settle(page, { waitMs: 350 });
              const result = await axeScan(page);
              const record = {
                screen: cfg.screen.name,
                vp: cfg.vp,
                theme: cfg.theme,
                lang: cfg.lang,
                counts: result.counts,
                violations: result.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length, targets: v.nodes.slice(0, 3).map((n) => n.target) })),
                incomplete: result.incomplete.length,
              };
              results.push(record);
              assert(
                result.counts.critical === 0 && result.counts.serious === 0,
                `${cfg.screen.name}/${cfg.vp}/${cfg.theme}/${cfg.lang}: critical=${result.counts.critical} serious=${result.counts.serious} ${JSON.stringify(record.violations)}`
              );
            }
          );
        }
        artifacts.axe = results;
        const totals = results.reduce(
          (acc, r) => {
            for (const key of ["critical", "serious", "moderate", "minor"]) acc[key] += r.counts[key];
            return acc;
          },
          { critical: 0, serious: 0, moderate: 0, minor: 0 }
        );
        return { runs: results.length, totals, ruleIds: [...new Set(results.flatMap((r) => r.violations.map((v) => `${v.impact}:${v.id}`)))].sort() };
      }
    );
  }

  // ---------------------------------------------------------------------
  // S3A-N01: write/decision accounting + no auto-decision
  // ---------------------------------------------------------------------
  await check(
    "S3A-N01",
    "Write accounting: only the 7 explicit native decisions (6 prior + B13 post-refresh notice decision), 1 accepted Hold (1 deliberate 409), and 4 legacy control writes occurred; A01 blocked probes excluded/counted; all untouched pending approvals remain PENDING; no auto-decision",
    "P0",
    async () => {
      const browserWrites = allDiags
        .filter((diag) => !diag.blockedWriteProbes)
        .flatMap((diag) =>
          writeRequests(diag).map((request) => ({
            actor: diag.actor,
            method: request.method,
            path: new URL(request.url).pathname,
          }))
        );
      const blockedProbeWrites = allDiags
        .filter((diag) => diag.blockedWriteProbes)
        .flatMap((diag) => writeRequests(diag).map((request) => ({ actor: diag.actor, method: request.method, path: new URL(request.url).pathname })));
      const nodeWrites = apiWrites.map((entry) => ({ actor: entry.actor, method: entry.method, path: entry.pathname }));
      const writes = [...browserWrites, ...nodeWrites];
      const groups = {};
      for (const write of writes) {
        const key = `${write.method} ${write.path}`;
        groups[key] = (groups[key] || 0) + 1;
      }
      const expected = {
        [`POST /api/v1/approvals/${approvalId("a1Decision")}/decisions`]: 2,
        [`POST /api/v1/approvals/${approvalId("a2Decision")}/decisions`]: 1,
        [`POST /api/v1/approvals/${approvalId("staleDecision")}/decisions`]: 2,
        [`POST /api/v1/approvals/${approvalId("doubleClick")}/decisions`]: 1,
        [`POST /api/v1/approvals/${approvalId("keyboardDecision")}/decisions`]: 1,
        [`POST /api/v1/approvals/${approvalId("pendingQuorumPartial")}/decisions`]: 1,
        [`POST /api/v1/tasks/${taskId("holdTask")}/hold`]: 2,
        [`POST /api/v1/tasks/${taskId("running")}/commands`]: 2,
        [`POST /api/v1/tasks/${taskId("pendingMaker")}/takeover`]: 1,
        [`POST /api/v1/tasks/${taskId("holdTask")}/goals`]: 1,
      };
      assert(JSON.stringify(Object.fromEntries(Object.entries(groups).sort())) === JSON.stringify(Object.fromEntries(Object.entries(expected).sort())), `unexpected write set: got ${JSON.stringify(groups)} expected ${JSON.stringify(expected)}`);
      const rejected409 = allDiags.reduce((n, diag) => n + diag.httpErrors.filter((entry) => entry.status === 409).length, 0);
      const total = writes.length;
      const accepted = total - rejected409;
      assert(total === 14, `write requests ${total} != 14`);
      assert(rejected409 === 2, `expected 2 deliberate 409 responses (stale decision + hold conflict), got ${rejected409}`);
      assert(accepted === 12, `accepted writes ${accepted} != 12`);
      assert(blockedProbeWrites.length === 6, `A01 blocked write probes ${blockedProbeWrites.length} != 6`);
      assert(decisionPosts({ requests: writes.map((w) => ({ method: w.method, url: `${state.webUrl}${w.path}` })) }).length === 8, "expected 8 decision POSTs (7 accepted + 1 stale 409)");
      assert(writes.filter((w) => /\/approvals\/.+\/decisions$/.test(w.path)).length === 8, "decision POST count");
      // Server state: untouched pending approvals remain PENDING; explicit targets in expected final states.
      const expectedApprovals = {
        pendingQuorumZero: ["PENDING", 0, 2],
        pendingQuorumPartial: ["DECIDED", 2, 2],
        a1Pending: ["PENDING", 0, 2],
        a1Partial: ["PENDING", 1, 2],
        conflict: ["PENDING", 0, 1],
        finalExpired: ["EXPIRED", 0, 1],
        a1Expired: ["EXPIRED", 0, 2],
        finalRevoked: ["REVOKED", 0, 1],
        finalTakeover: ["SUPERSEDED", 0, 1],
        pendingMaker: ["SUPERSEDED", 0, 1],
        a1Decision: ["DECIDED", 2, 2],
        a2Decision: ["DECIDED", 2, 2],
        staleDecision: ["DECIDED", 1, 1],
        doubleClick: ["DECIDED", 1, 1],
        keyboardDecision: ["DECIDED", 1, 1],
        done: ["DECIDED", 1, 1],
        issueDone: ["DECIDED", 2, 2],
        handoffQ6: ["SUPERSEDED", 0, 1],
      };
      const approvals = {};
      for (const [key, [stateName, count, required]] of Object.entries(expectedApprovals)) {
        const approval = (await apiFetch("carol", `/v1/approvals/${approvalId(key)}`)).body;
        assert(approval.state === stateName, `${key} approval state ${approval.state} != ${stateName}`);
        assert(approval.decisionCount === count, `${key} decisionCount ${approval.decisionCount} != ${count}`);
        assert(approval.requiredApprovals === required, `${key} requiredApprovals ${approval.requiredApprovals} != ${required}`);
        approvals[key] = { state: approval.state, decisionCount: approval.decisionCount, remaining: approval.approvalsRemaining };
      }
      const expectedTasks = {
        a1Decision: ["CORRECTING", "1"],
        a2Decision: ["DONE", "1"],
        staleDecision: ["DONE", "1"],
        doubleClick: ["DONE", "1"],
        keyboardDecision: ["DONE", "1"],
        pendingMaker: ["QUEUED", "1"],
        running: ["STOPPING", "1"],
        holdTask: ["QUEUED", "2"],
        handoffQ6: ["RUNNING", "1"],
        legacyUnsupported: ["QUEUED", "1"],
        done: ["DONE", "1"],
        issueDone: ["DONE", "1"],
        blockedLease: ["RUNNING", "1"],
        pendingQuorumPartial: ["DONE", "1"],
        pendingQuorumZero: ["AWAITING_ACCEPTANCE", "1"],
        a1Pending: ["WAITING_DECISION", "1"],
        a1Partial: ["WAITING_DECISION", "1"],
        finalExpired: ["AWAITING_ACCEPTANCE", "1"],
        finalRevoked: ["AWAITING_ACCEPTANCE", "1"],
        finalTakeover: ["QUEUED", "1"],
        conflict: ["AWAITING_ACCEPTANCE", "1"],
        a1Expired: ["WAITING_DECISION", "1"],
      };
      const tasks = {};
      for (const [key, [phase, goalVersion]] of Object.entries(expectedTasks)) {
        const task = (await apiFetch("carol", `/v1/tasks/${taskId(key)}`)).body;
        assert(task.phase === phase, `${key} phase ${task.phase} != ${phase}`);
        assert(String(task.goalVersion) === goalVersion, `${key} goalVersion ${task.goalVersion} != ${goalVersion}`);
        tasks[key] = { phase: task.phase, goalVersion: task.goalVersion };
      }
      artifacts.readOnly = {
        browserWrites: browserWrites.length,
        nodeWrites: nodeWrites.length,
        acceptedWrites: accepted,
        rejected409,
        blockedProbeWrites: blockedProbeWrites.length,
        decisionPosts: 8,
        acceptedDecisions: 7,
        groups,
        approvals,
        tasks,
      };
      assertNoRuntimeErrors({ pageErrors: [], requestFailures: [], httpErrors: [], consoleErrors: [] }, { label: "S3A-N01" });
      return artifacts.readOnly;
    }
  );

  // ---------------------------------------------------------------------
  // Write checks.json
  // ---------------------------------------------------------------------
  const summary = rec.summary();
  const base = loadStage3aTestBaseline();
  const provenance = stage3aProvenance();
  const evidenceDocs = stage3aEvidenceDocs();
  const payload = {
    schemaVersion: "1",
    stage: "3A",
    kind: "ui-stage3a-browser-checks",
    generatedAt: new Date().toISOString(),
    tool: "quality/ui/run_stage3a_checks.mjs",
    environment: environmentInfo(),
    fixture: {
      script: "quality/ui/run_fixture.py",
      args: ["--stage3a"],
      kind: state.kind,
      fixedNow: state.fixedNow,
      taskCount: Object.keys(state.tasks).length,
      tasks: Object.fromEntries(
        Object.entries(state.tasks).map(([key, task]) => [
          key,
          { taskId: task.taskId, phase: task.phase, title: task.title, approvalId: task.approvalId || null, creator: task.creator || null, scenarioPack: task.scenarioPack || null },
        ])
      ),
      stage3a: state.stage3a,
      leaseRenewal: state.verification?.stage3a?.leaseRenewal || [],
      verification: state.verification?.stage3a || null,
    },
    provenance,
    testBaseline: base,
    evidenceDocs,
    stage2FrozenEvidence: stage2FrozenEvidence(),
    checks: checksMeta.map((meta) => {
      const recorded = rec.checks.find((entry) => entry.id === meta.id);
      return { ...meta, status: recorded?.status || meta.status, details: recorded?.details ?? null };
    }),
    summary,
    failures,
    artifacts,
    expectedErrorHandling: {
      simulatedStatuses: [...EXPECTED_ERROR_STATUSES],
      whitelistedStatuses: [503, 409],
      note: "Only deliberate 503 (approval-detail initial/retry/row-select/post-refresh, activity/Q6 errors) and 409 (stale decision/hold conflict) responses are whitelisted in the specific checks; all other HTTP/console/page errors fail checks.",
    },
    unverified: [
      "Automated axe-core only; no manual screen-reader/AT or zoom/reflow audit.",
      "No live Caddy OIDC redirect/SSO in browser fixture (trusted-header); Caddy edge/auth covered by deploy tests + smoke.",
      "Q6/activity/handoff/preview malformed/empty/error cases use route interception/mocks; real backend failure modes are covered by API/coordinator tests, not production fault injection.",
      "Preview diff is rendered inside a collapsed <details>; screenshots show the summary/files and closed diff disclosure, not expanded diff text (B02 reads the bounded diff text).",
      "No pixel-diff baseline; screenshot recapture not bit-identical; current manifest hashes are self-consistent.",
      "Legacy P3/P4/P6/steer are exercised on dedicated fixture tasks via the retained legacy cards under native workspace; cross-node takeover/P3 compiler flows remain covered by Stage 1/coordinator tests.",
      "Real A1/A2/decision flows run in a deterministic dev fixture (fixed clock, trusted headers, no production data); live OIDC/Keycloak and real-model smokes were not rerun (no backend/Caddy change in Stage 3A).",
      "Screenshots cover 18 states; exhaustive combinations (e.g., every revoked/superseded/conflict task, every locale/theme/viewport cross-product of expanded diff) are not all captured.",
      "Post-decision approval-refresh failure recovery is verified via the detail Retry button (B13); auto-recovery without a click is not claimed.",
      "Hold gating (RUNNING-only, secondary, no invalid primary) and empty legacy-controls wrapper hiding are checked on the listed tasks; legacy P3/P4/P6/steer cards remain the operation engine until Stage 3B.",
      "Handoff missing-field rendering uses a route-mocked partial latestHandoff (B14); real backend bounded payloads remain covered by coordinator tests.",
      "Q6/handoff zh localization is checked on the real task-22 fixture; legacy fallback content remains English (documented).",
      "Stage 1/2 existing evidence is immutable; regression runs on the Stage 3A tree are recorded separately under evidence/ui/stage3a/regression/.",
    ],
    cleanup: { fixtureStopped: true, browserClosed: true },
  };
  // Refuse-overwrite guard: never default-overwrite the accepted Stage 3A
  // evidence file. Regressions on any other tree must pass --out <path>.
  if (WRITING_ACCEPTED_PATH && fs.existsSync(CHECKS_PATH) && !CLI.allowAcceptedOverwrite) {
    throw new Error(
      `refusing to overwrite accepted Stage 3A evidence ${relPath(CHECKS_PATH)} by default; ` +
        "pass --out <path> for a regression run, or --allow-accepted-overwrite to intentionally regenerate accepted Stage 3A checks on the accepted tree"
    );
  }
  await writeJson(CHECKS_PATH, payload);
  console.log(`\nchecks: ${JSON.stringify(summary)} -> ${relPath(CHECKS_PATH)}${CLI.out ? " (via --out)" : ""}`);
  return summary;
}

let exitCode = 0;
try {
  const summary = await run();
  if (summary.fail > 0) exitCode = 1;
} catch (error) {
  console.error("Stage 3A checks aborted:", error && error.stack ? error.stack : error);
  exitCode = 1;
} finally {
  if (browser) await browser.close().catch(() => {});
  if (fixture) await fixture.stop().catch(() => {});
}
process.exit(exitCode);
