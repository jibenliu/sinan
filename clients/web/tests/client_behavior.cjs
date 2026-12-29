"use strict";

// Behavioural tests for clients/web/app.js using a small DOM/fetch stub.
// Run with: node clients/web/tests/client_behavior.cjs

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// Run the actual classic-script chain, in document order, in each fresh VM.
// Reuse parsed scripts only. State, DOM, timers and handlers belong to that VM.
const WEB_DIR = path.resolve(__dirname, "..");
const index = fs.readFileSync(path.join(WEB_DIR, "index.html"), "utf8");
const classicScripts = [...index.matchAll(/<script src="\/([^"]+\.js)" defer><\/script>/g)]
  .map(([, filename]) => {
    const source = fs.readFileSync(path.join(WEB_DIR, filename), "utf8");
    return new vm.Script(source, { filename });
  });

class FakeElement {
  constructor(id = "", tagName = "div") {
    this.id = id;
    this.tagName = tagName.toUpperCase();
    this.children = [];
    this._textContent = "";
    this.className = "";
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.checked = false;
    this.type = "";
    this.dataset = {};
    this.listeners = new Map();
    this.attributes = new Map();
  }

  get textContent() {
    if (!this.children.length) return this._textContent;
    return [this._textContent, ...this.children.map((child) => child.textContent)]
      .filter(Boolean)
      .join(" ");
  }

  set textContent(value) {
    this._textContent = String(value);
    this.children = [];
  }

  append(...nodes) {
    for (const node of nodes) this.appendChild(node);
  }

  appendChild(node) {
    this.children.push(node);
    return node;
  }

  replaceChildren(...nodes) {
    this._textContent = "";
    this.children = [...nodes];
  }

  addEventListener(type, listener) {
    const entries = this.listeners.get(type) || [];
    entries.push(listener);
    this.listeners.set(type, entries);
  }

  dispatchEvent(type, event = {}) {
    for (const listener of this.listeners.get(type) || []) {
      listener({ type, target: this, ...event });
    }
  }

  click() {
    this.dispatchEvent("click", { type: "click", target: this });
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }

  getAttribute(name) {
    return this.attributes.get(name) ?? null;
  }
}

const ID_DEFAULTS = {
  actor: { value: "actor:U7" },
  actorField: { hidden: false },
  identityDisplay: { hidden: true },
  projectDisplay: { hidden: true },
  identityRoles: { hidden: true },
  deepLinkNotice: { hidden: true },
  copyTaskLink: { text: "Copy task link" },
  copyApprovalLink: { text: "Copy approval link" },
  taskCopyStatus: { hidden: true },
  taskCopyFallbackField: { hidden: true },
  taskCopyFallback: { value: "" },
  approvalCopyStatus: { hidden: true },
  approvalCopyFallbackField: { hidden: true },
  approvalCopyFallback: { value: "" },
  projectId: { value: "P9" },
  // Legacy node filter defaults unfiltered (real HTML has empty values).
  nodeHarness: { value: "" },
  requiredMode: { value: "MANAGED_WRITE" },
  nodeId: { value: "N3" },
  // Existing legacy create tests simulate an explicitly entered harness; the
  // empty-harness legacy flow is covered by its own check below.
  harness: { value: "codex" },
  harnessRequiredHint: { hidden: true },
  mode: { value: "MANAGED_WRITE" },
  capabilityRef: { value: "K1" },
  clientTaskId: { value: "ui-task-1" },
  sopRef: { value: "timeline-change@1" },
  taskPhaseBadge: { hidden: true },
  taskGoalVersionBadge: { hidden: true },
  taskPendingBadge: { hidden: true },
  approvalAlert: { hidden: true },
  approvalPreviewCard: { hidden: true },
  approvalPreviewAlert: { hidden: true },
  approvalPreviewWarnings: { hidden: true },
  taskNotice: { hidden: true },
  goalRevisionCard: { hidden: true },
  goalCompilerRequirement: { value: "" },
  goalCompilerCharCount: { text: "0 / 8000" },
  compileGoalButton: { text: "Compile candidates" },
  goalCompilerAlert: { hidden: true },
  goalCompilerResults: { hidden: true },
  goalCompilerPolicyBanner: { hidden: true },
  goalCompilerWarnings: { hidden: true },
  goalCompilerSuggested: { hidden: true },
  applySelectedClausesButton: {
    text: "Apply selected ALLOW/DENY clauses",
    disabled: true,
  },
  loadSuggestedGoalButton: {
    text: "Load suggested draft into P3 editor",
    disabled: true,
  },
  goalCompilerApplyNotice: { hidden: true },
  scenarioPackSelect: { value: "", disabled: true },
  refreshScenarioPacksButton: { text: "Refresh templates" },
  createMakerChecker: { checked: false, disabled: false },
  createMakerCheckerHint: { text: "" },
  createRequiredApprovalsRow: { hidden: true },
  createRequiredApprovals: { value: "1", disabled: true },
  createRequiredApprovalsHint: { text: "" },
  scenarioPackAlert: { hidden: true },
  scenarioPackDetail: { hidden: true },
  createTaskAlert: { hidden: true },
  taskScenarioBadge: { hidden: true },
  taskMakerCheckerBadge: { hidden: true },
  taskIssueOrigin: { hidden: true },
  loadApproverQueue: { text: "Load approver queue" },
  approvalDecisionAlert: { hidden: true },
  approvalDecisionNotice: { hidden: true },
  overviewProjectLabel: { text: "Project: P9" },
  refreshOverviewButton: { text: "Refresh overview" },
  overviewNotice: { hidden: true },
  overviewStatus: { text: "No overview loaded." },
  overviewContent: { hidden: true },
  overviewEmptyNote: { hidden: true },
  overviewQueueEmpty: { hidden: true },
  taskControlCard: { hidden: true },
  controlState: { hidden: true },
  controlOutcome: { hidden: true },
  controlActions: { hidden: true },
  controlConfirm: { hidden: true },
  controlConfirmButton: { text: "Confirm" },
  controlConfirmCancelButton: { text: "Cancel" },
  requestStopButton: { text: "Request stop" },
  cancelRunButton: { text: "Cancel run" },
  replanButton: { text: "Replan" },
  retryStopButton: { text: "Retry stop", hidden: true },
  retryCancelButton: { text: "Retry cancel", hidden: true },
  steerCard: { hidden: true },
  steerInputArea: { hidden: false },
  steerInstruction: { value: "", disabled: true },
  sendSteerButton: { text: "Send steer", disabled: true },
  clearSteerButton: { text: "Clear", disabled: true },
  steerCharCount: { text: "0 / 4000" },
  steerAlert: { hidden: true },
  steerState: { hidden: true },
  steerOutcome: { hidden: true },
  steerLatestInstruction: { hidden: true },
  handoffCard: { hidden: true },
  handoffAlert: { hidden: true },
  handoffWarnings: { hidden: true },
  takeoverCard: { hidden: true },
  takeoverTargetNode: { value: "", disabled: true },
  takeoverRefreshNodesButton: { text: "Refresh nodes" },
  takeoverNodesAlert: { hidden: true },
  takeoverState: { hidden: true },
  takeoverButton: { text: "Take over run (new thread)", disabled: true },
  takeoverConfirm: { hidden: true },
  takeoverConfirmButton: { text: "Confirm takeover" },
  takeoverCancelButton: { text: "Cancel" },
  takeoverAlert: { hidden: true },
  takeoverOutcome: { hidden: true },
  takeoverProgress: { hidden: true },
  takeoverProgressWarnings: { hidden: true },
  contextAuditCard: { hidden: true },
  contextAuditAlert: { hidden: true },
  contextAuditBounded: { hidden: true },
  refreshContextAuditButton: { text: "Refresh context audit" },
  loadMoreContextAuditButton: { text: "Load more records", hidden: true },
};

const ELEMENT_IDS = [
  ...Object.keys(ID_DEFAULTS),
  "goal",
  "sampleGoal",
  "loadNodes",
  "identityDisplay",
  "projectDisplay",
  "actorField",
  "loadTasks",
  "taskListSummary",
  "taskListHint",
  "taskList",
  "overviewCard",
  "overviewHint",
  "overviewGeneratedAt",
  "overviewAccessHint",
  "overviewTasks",
  "overviewApprovals",
  "overviewQueueSummary",
  "overviewQueue",
  "overviewNodes",
  "overviewControls",
  "overviewNotifications",
  "overviewEvidence",
  "createTask",
  "newClientTaskId",
  "taskId",
  "loadTask",
  "holdTask",
  "autoRefresh",
  "taskPhaseBadge",
  "taskGoalVersionBadge",
  "taskPendingBadge",
  "approvalAlert",
  "approvalPreviewCard",
  "approvalPreviewBadges",
  "approvalPreviewAlert",
  "approvalPreviewSummary",
  "approvalPreviewWarnings",
  "approvalPreviewFiles",
  "approvalPreviewNote",
  "taskNotice",
  "goalRevisionCard",
  "goalCompilerPanel",
  "goalCompilerPolicy",
  "goalCompilerRequirement",
  "goalCompilerCharCount",
  "compileGoalButton",
  "goalCompilerAlert",
  "goalCompilerResults",
  "goalCompilerPolicyBanner",
  "goalCompilerBadges",
  "goalCompilerSummary",
  "goalCompilerWarnings",
  "goalCompilerQuestions",
  "goalCompilerClauses",
  "goalCompilerSuggested",
  "goalCompilerSuggestedSummary",
  "applySelectedClausesButton",
  "loadSuggestedGoalButton",
  "goalCompilerApplyNotice",
  "scenarioPackSelect",
  "refreshScenarioPacksButton",
  "scenarioPackStatus",
  "scenarioPackAlert",
  "scenarioPackDetail",
  "scenarioPackBadges",
  "scenarioPackDescription",
  "scenarioPackRequirement",
  "scenarioPackAcceptance",
  "scenarioPackApproval",
  "scenarioPackTemplateNote",
  "createTaskAlert",
  "taskScenarioBadge",
  "taskControlCard",
  "controlState",
  "controlOutcome",
  "controlActions",
  "controlConfirm",
  "controlConfirmText",
  "controlConfirmButton",
  "controlConfirmCancelButton",
  "requestStopButton",
  "cancelRunButton",
  "replanButton",
  "retryStopButton",
  "retryCancelButton",
  "steerCard",
  "steerInputArea",
  "steerInstruction",
  "sendSteerButton",
  "clearSteerButton",
  "steerCharCount",
  "steerAlert",
  "steerState",
  "steerOutcome",
  "steerLatestInstruction",
  "steerNote",
  "handoffCard",
  "handoffBadges",
  "handoffAlert",
  "handoffSummary",
  "handoffWarnings",
  "handoffBody",
  "handoffBundle",
  "handoffAssertions",
  "handoffApprovals",
  "handoffManifests",
  "handoffInstructions",
  "handoffEffects",
  "handoffNote",
  "takeoverCard",
  "takeoverHint",
  "takeoverCrossHint",
  "takeoverTargetArea",
  "takeoverTargetNode",
  "takeoverRefreshNodesButton",
  "takeoverTargetInfo",
  "takeoverNodesAlert",
  "takeoverState",
  "takeoverButton",
  "takeoverConfirm",
  "takeoverConfirmText",
  "takeoverConfirmCheckbox",
  "takeoverReason",
  "takeoverConfirmButton",
  "takeoverCancelButton",
  "takeoverAlert",
  "takeoverOutcome",
  "takeoverProgress",
  "takeoverProgressSummary",
  "takeoverProgressWarnings",
  "controlHint",
  "contextAuditCard",
  "contextAuditAlert",
  "contextAuditMeta",
  "contextAuditBounded",
  "contextAuditList",
  "refreshContextAuditButton",
  "loadMoreContextAuditButton",
  "contextAuditHint",
  "revisionHint",
  "reviseParentGoalVersion",
  "reviseExpectedTaskRev",
  "reviseReason",
  "reviseGoal",
  "resetRevisionForm",
  "reviseGoalButton",
  "taskOutput",
  "taskApprovals",
  "loadTaskEvents",
  "taskEvents",
  "approvalId",
  "loadApproval",
  "approvalCard",
  "log",
  "nodes",
];

const ELEMENT_TAGS = {
  goal: "textarea",
  taskList: "div",
  taskListSummary: "span",
  taskApprovals: "div",
  approvalCard: "div",
  approvalAlert: "div",
  approvalPreviewCard: "div",
  approvalPreviewBadges: "div",
  approvalPreviewAlert: "div",
  approvalPreviewSummary: "div",
  approvalPreviewWarnings: "div",
  approvalPreviewFiles: "div",
  approvalPreviewNote: "p",
  taskOutput: "pre",
  log: "pre",
  taskPhaseBadge: "span",
  taskGoalVersionBadge: "span",
  taskPendingBadge: "span",
  autoRefresh: "input",
  taskNotice: "div",
  goalRevisionCard: "section",
  goalCompilerPanel: "div",
  goalCompilerPolicy: "p",
  goalCompilerRequirement: "textarea",
  goalCompilerCharCount: "span",
  compileGoalButton: "button",
  goalCompilerAlert: "div",
  goalCompilerResults: "div",
  goalCompilerPolicyBanner: "div",
  goalCompilerBadges: "div",
  goalCompilerSummary: "div",
  goalCompilerWarnings: "div",
  goalCompilerQuestions: "div",
  goalCompilerClauses: "div",
  goalCompilerSuggested: "div",
  goalCompilerSuggestedSummary: "div",
  applySelectedClausesButton: "button",
  loadSuggestedGoalButton: "button",
  goalCompilerApplyNotice: "div",
  scenarioPackSelect: "select",
  refreshScenarioPacksButton: "button",
  scenarioPackStatus: "div",
  scenarioPackAlert: "div",
  scenarioPackDetail: "div",
  scenarioPackBadges: "div",
  scenarioPackDescription: "p",
  scenarioPackRequirement: "p",
  scenarioPackAcceptance: "p",
  scenarioPackApproval: "p",
  scenarioPackTemplateNote: "p",
  createTaskAlert: "div",
  taskScenarioBadge: "span",
  taskControlCard: "section",
  controlState: "div",
  controlOutcome: "div",
  controlActions: "div",
  controlConfirm: "div",
  controlConfirmText: "p",
  controlConfirmButton: "button",
  controlConfirmCancelButton: "button",
  requestStopButton: "button",
  cancelRunButton: "button",
  replanButton: "button",
  retryStopButton: "button",
  retryCancelButton: "button",
  steerCard: "section",
  steerInputArea: "div",
  steerInstruction: "textarea",
  sendSteerButton: "button",
  clearSteerButton: "button",
  steerCharCount: "span",
  steerAlert: "div",
  steerState: "div",
  steerOutcome: "div",
  steerLatestInstruction: "p",
  steerNote: "p",
  handoffCard: "section",
  handoffBadges: "div",
  handoffAlert: "div",
  handoffSummary: "div",
  handoffWarnings: "div",
  handoffBody: "div",
  handoffBundle: "div",
  handoffAssertions: "div",
  handoffApprovals: "div",
  handoffManifests: "div",
  handoffInstructions: "div",
  handoffEffects: "div",
  handoffNote: "p",
  takeoverCard: "section",
  takeoverHint: "p",
  takeoverCrossHint: "p",
  takeoverTargetArea: "div",
  takeoverTargetNode: "select",
  takeoverRefreshNodesButton: "button",
  takeoverTargetInfo: "div",
  takeoverNodesAlert: "div",
  takeoverState: "div",
  takeoverButton: "button",
  takeoverConfirm: "div",
  takeoverConfirmText: "p",
  takeoverConfirmCheckbox: "input",
  takeoverReason: "input",
  takeoverConfirmButton: "button",
  takeoverCancelButton: "button",
  takeoverAlert: "div",
  takeoverOutcome: "div",
  takeoverProgress: "div",
  takeoverProgressSummary: "div",
  takeoverProgressWarnings: "div",
  contextAuditCard: "section",
  contextAuditAlert: "div",
  contextAuditMeta: "p",
  contextAuditBounded: "div",
  contextAuditList: "div",
  refreshContextAuditButton: "button",
  loadMoreContextAuditButton: "button",
  contextAuditHint: "p",
  reviseGoal: "textarea",
  reviseReason: "input",
  reviseParentGoalVersion: "input",
  reviseExpectedTaskRev: "input",
  identityDisplay: "span",
  projectDisplay: "span",
  identityRoles: "span",
  deepLinkNotice: "div",
  copyTaskLink: "button",
  copyApprovalLink: "button",
  taskCopyStatus: "div",
  taskCopyFallbackField: "label",
  taskCopyFallback: "input",
  approvalCopyStatus: "div",
  approvalCopyFallbackField: "label",
  approvalCopyFallback: "input",
  taskMakerCheckerBadge: "span",
  taskIssueOrigin: "div",
  createMakerChecker: "input",
  createMakerCheckerHint: "p",
  createRequiredApprovalsRow: "div",
  createRequiredApprovals: "select",
  createRequiredApprovalsHint: "p",
  approvalDecisionAlert: "div",
  approvalDecisionNotice: "div",
  loadApproverQueue: "button",
  taskListHint: "p",
  overviewCard: "section",
  overviewHint: "p",
  overviewGeneratedAt: "div",
  overviewAccessHint: "div",
  overviewTasks: "div",
  overviewApprovals: "div",
  overviewQueueSummary: "div",
  overviewQueue: "div",
  overviewNodes: "div",
  overviewControls: "div",
  overviewNotifications: "div",
  overviewEvidence: "div",
  actorField: "label",
};

function flush(rounds = 20) {
  return (async () => {
    for (let index = 0; index < rounds; index += 1) {
      await new Promise((resolve) => setImmediate(resolve));
    }
  })();
}

function descendants(root) {
  const found = [];
  const visit = (node) => {
    for (const child of node.children || []) {
      found.push(child);
      visit(child);
    }
  };
  visit(root);
  return found;
}

function buttonsIn(root) {
  return descendants(root).filter((node) => node.tagName === "BUTTON");
}

function buttonWithText(root, text) {
  return buttonsIn(root).find((button) => button.textContent.trim() === text);
}

function makerCheckerNote(env) {
  return descendants(env.elements.get("approvalCard")).find((node) =>
    (node.className || "").includes("maker-checker-note")
  );
}

function makerCheckerNoteText(env) {
  const card = env.elements.get("approvalCard");
  return [card.textContent, ...descendants(card).map((node) => node.textContent)]
    .filter(Boolean)
    .join(" ");
}

async function setMakerChecker(env, checked) {
  const checkbox = env.elements.get("createMakerChecker");
  checkbox.checked = checked;
  checkbox.dispatchEvent("change", { type: "change", target: checkbox });
  await flush();
}

function taskRows(env) {
  return env.elements.get("taskList").children.filter((child) =>
    (child.className || "").includes("task-row")
  );
}

function overviewQueueRows(env) {
  return descendants(env.elements.get("overviewQueue")).filter((node) =>
    (node.className || "").split(/\s+/).includes("overview-queue-row")
  );
}

function contextManifestRows(env) {
  return descendants(env.elements.get("contextAuditList")).filter(
    (node) =>
      node.tagName === "DIV" &&
      (node.className || "").includes("context-manifest-row")
  );
}

function approvalPreviewFileRows(env) {
  return descendants(env.elements.get("approvalPreviewFiles")).filter(
    (node) =>
      node.tagName === "DIV" &&
      (node.className || "").split(/\s+/).includes("preview-file")
  );
}

function approvalPreviewText(env) {
  return [
    "approvalPreviewCard",
    "approvalPreviewBadges",
    "approvalPreviewAlert",
    "approvalPreviewSummary",
    "approvalPreviewWarnings",
    "approvalPreviewFiles",
    "approvalPreviewNote",
  ]
    .map((id) => env.elements.get(id).textContent)
    .join(" ");
}

function handoffApprovalRows(env) {
  return descendants(env.elements.get("handoffApprovals")).filter((node) =>
    (node.className || "").split(/\s+/).includes("handoff-approval")
  );
}

function handoffText(env) {
  return [
    "handoffCard",
    "handoffBadges",
    "handoffAlert",
    "handoffSummary",
    "handoffWarnings",
    "handoffBundle",
    "handoffAssertions",
    "handoffApprovals",
    "handoffManifests",
    "handoffInstructions",
    "handoffEffects",
    "handoffNote",
  ]
    .map((id) => env.elements.get(id).textContent)
    .join(" ");
}

const DEV_IDENTITY = {
  mode: "dev",
  identityHeader: null,
  actor: null,
  authenticated: false,
  actorEditable: true,
};

function createClient(handler, clientOptions = {}) {
  const elements = new Map();
  for (const id of ELEMENT_IDS) {
    const element = new FakeElement(id, ELEMENT_TAGS[id] || "div");
    const defaults = ID_DEFAULTS[id];
    if (defaults) {
      if (defaults.value !== undefined) element.value = defaults.value;
      if (defaults.hidden !== undefined) element.hidden = defaults.hidden;
      if (defaults.text !== undefined) element.textContent = defaults.text;
      if (defaults.disabled !== undefined) element.disabled = defaults.disabled;
    }
    elements.set(id, element);
  }
  elements.get("goal").value = "";
  elements.get("log").textContent = "Ready.";

  const domReady = [];
  const document = {
    getElementById: (id) => elements.get(id) || null,
    createElement: (tagName) => new FakeElement("", tagName),
    addEventListener: (type, listener) => {
      if (type === "DOMContentLoaded") domReady.push(listener);
    },
  };
  if (clientOptions.documentHidden !== undefined) {
    document.hidden = Boolean(clientOptions.documentHidden);
    document.visibilityState = document.hidden ? "hidden" : "visible";
  }
  if (clientOptions.legacyCopy) {
    document.body = new FakeElement("body", "body");
    document.execCommand = (command) => {
      if (command !== "copy") return false;
      return clientOptions.legacyCopy(document.body);
    };
  }

  const calls = [];
  async function identityResult(headers) {
    const configured = clientOptions.identity;
    if (configured === undefined) {
      return { status: 200, data: { ...DEV_IDENTITY } };
    }
    if (typeof configured === "function") {
      return (await configured({ headers })) || { status: 200, data: { ...DEV_IDENTITY } };
    }
    return configured;
  }

  async function fetchStub(url, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const headers = options.headers || {};
    const body = options.body ? JSON.parse(options.body) : undefined;
    calls.push({ method, url, headers, body });
    const parsed = new URL(url, "http://web.local");
    let result;
    if (method === "GET" && parsed.pathname === "/identity") {
      result = await identityResult(headers);
    } else {
      result = (await handler({ method, url, headers, body })) || {};
    }
    const status = result.status ?? 200;
    const text =
      result.text !== undefined
        ? result.text
        : JSON.stringify(result.data === undefined ? {} : result.data);
    return {
      ok: status >= 200 && status < 300,
      status,
      async text() {
        return text;
      },
    };
  }

  let intervalCallback = null;
  let intervalMs = null;
  let timerSequence = 0;
  let uuidSequence = 0;
  const cryptoStub = {
    randomUUID: () => {
      uuidSequence += 1;
      return `00000000-0000-4000-8000-${uuidSequence
        .toString(16)
        .padStart(12, "0")}`;
    },
  };

  let locationValue = clientOptions.location;
  if (typeof locationValue === "string") {
    const parsed = new URL(locationValue, "http://web.local");
    locationValue = {
      origin: parsed.origin,
      pathname: parsed.pathname,
      search: parsed.search,
      href: parsed.href,
    };
  }
  if (!locationValue) {
    const search =
      typeof clientOptions.search === "string" ? clientOptions.search : "";
    locationValue = {
      origin: "http://web.local",
      pathname: "/",
      search,
      href: `http://web.local/${search}`,
    };
  }
  const navigatorValue = {};
  if (clientOptions.clipboard !== undefined && clientOptions.clipboard !== null) {
    navigatorValue.clipboard =
      typeof clientOptions.clipboard === "function"
        ? { writeText: clientOptions.clipboard }
        : clientOptions.clipboard;
  }

  const context = {
    document,
    fetch: fetchStub,
    URLSearchParams,
    URL,
    crypto: cryptoStub,
    location: locationValue,
    setInterval: (callback, ms) => {
      intervalCallback = callback;
      intervalMs = ms;
      timerSequence += 1;
      return timerSequence;
    },
    clearInterval: () => {
      intervalCallback = null;
    },
    setTimeout,
    clearTimeout,
    console,
  };
  const serviceWorkerRegistrations = [];
  if (clientOptions.serviceWorkerRegister) {
    navigatorValue.serviceWorker = {
      register: (path) => {
        serviceWorkerRegistrations.push(path);
        return clientOptions.serviceWorkerRegister(path);
      },
    };
  }
  if (Object.keys(navigatorValue).length) {
    context.navigator = navigatorValue;
  }

  vm.createContext(context);
  const originalKeys = new Set(Object.keys(context));
  for (const script of classicScripts) script.runInContext(context);
  assert.deepEqual(Object.keys(context).filter((key) => !originalKeys.has(key)), ["ACBridge"]);

  async function start() {
    for (const listener of domReady) listener();
    await flush();
  }

  async function click(id) {
    elements.get(id).click();
    await flush();
  }

  async function enableAutoRefresh() {
    elements.get("autoRefresh").checked = true;
    elements.get("autoRefresh").dispatchEvent("change", { type: "change" });
    await flush();
  }

  async function tickAutoRefresh(times = 1) {
    for (let index = 0; index < times; index += 1) {
      assert.ok(intervalCallback, "auto refresh interval was not registered");
      intervalCallback();
      await flush();
    }
  }

  return {
    elements,
    calls,
    start,
    click,
    enableAutoRefresh,
    tickAutoRefresh,
    flush,
    intervalMs: () => intervalMs,
    intervalCallback: () => intervalCallback,
    logText: () => elements.get("log").textContent,
    serviceWorkerRegistrations,
    bridge: () => context.ACBridge,
  };
}

const SAMPLE_GOAL = {
  instructionRef:
    "Create or replace web/index.html with a minimal page containing the text: Hello from Sinan. Only modify web/index.html.",
  allow: [],
  deny: [],
  acceptanceRefs: ["AC01"],
  sourceRefs: ["user-message:demo:instruction"],
};

function taskDetail(overrides = {}) {
  const task = {
    taskId: "task-1",
    projectId: "P9",
    creator: "actor:U7",
    clientTaskId: "ui-task-1",
    goalVersion: "1",
    phase: "WAITING_DECISION",
    rev: "5",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    goal: SAMPLE_GOAL,
    approvals: [],
    issueOrigin: null,
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: false,
      requiredApprovals: 1,
    },
    latestControlCommand: null,
    ...overrides,
  };
  if (!task.currentRunId && overrides.currentRunEpoch === undefined) {
    task.currentRunEpoch = null;
  }
  return task;
}

function taskSummary(task) {
  return {
    taskId: task.taskId,
    projectId: task.projectId,
    creator: task.creator,
    clientTaskId: task.clientTaskId,
    goalVersion: task.goalVersion,
    phase: task.phase,
    rev: task.rev,
    currentRunId: task.currentRunId,
    makerCheckerRequired:
      task.makerCheckerRequired ?? task.approvalPolicy?.makerChecker ?? false,
    requiredApprovals:
      task.requiredApprovals ?? task.approvalPolicy?.requiredApprovals ?? 1,
    issueOrigin: task.issueOrigin ?? null,
    scenarioPackId:
      task.scenarioPackId ?? task.scenarioPack?.id ?? null,
    scenarioPackVersion:
      task.scenarioPackVersion ?? task.scenarioPack?.version ?? null,
    // Stage 2 TaskSummary additive fields: only forwarded when explicitly
    // present so legacy fixtures without them keep the old detail-fetch path.
    ...(task.instructionPreview !== undefined
      ? { instructionPreview: task.instructionPreview }
      : {}),
    ...(task.pendingApprovalCount !== undefined
      ? { pendingApprovalCount: task.pendingApprovalCount }
      : {}),
  };
}

const OVERVIEW_TASK_PHASES = [
  "QUEUED",
  "PREPARING",
  "RUNNING",
  "HOLDING",
  "WAITING_DECISION",
  "CORRECTING",
  "VERIFYING",
  "AWAITING_ACCEPTANCE",
  "DONE",
  "BLOCKED",
  "STOPPING",
  "CANCELLED",
  "FAILED",
];

function overviewPayload(projectId, overrides = {}) {
  const base = {
    schemaVersion: "1",
    projectId,
    generatedAt: "2026-12-24T13:30:00Z",
    access: { canApproveMakerChecker: false, projectScopedRole: null },
    tasks: {
      total: 0,
      byPhase: Object.fromEntries(
        OVERVIEW_TASK_PHASES.map((phase) => [phase, 0])
      ),
      makerCheckerRequired: 0,
      issueLinked: 0,
      last24h: 0,
      last7d: 0,
      scenarioUsage: [],
    },
    approvals: {
      total: 0,
      byState: { PENDING: 0, DECIDED: 0, EXPIRED: 0, SUPERSEDED: 0 },
      byKind: { CORRECTION: 0, FINAL: 0 },
      pending: 0,
      pendingMakerChecker: 0,
      partiallyApproved: 0,
      oldestPendingAgeSeconds: null,
      avgPendingAgeSeconds: null,
      decisions: {
        total: 0,
        byKindChoice: {},
        makerCheckerDecided: 0,
        recorded: 0,
      },
      waitSeconds: {
        avg: null,
        median: null,
        sampleCount: 0,
        byKind: {
          CORRECTION: { avg: null, median: null, sampleCount: 0 },
          FINAL: { avg: null, median: null, sampleCount: 0 },
        },
      },
    },
    queue: [],
    queueLimit: 20,
    queueTruncated: false,
    projectPendingApprovals: 0,
    nodes: { total: 0, online: 0, offline: 0, items: [], truncated: false },
    controls: {
      commands: { byKind: {}, byStatus: {} },
      steer: {
        total: 0,
        APPLIED: 0,
        REJECTED: 0,
        UNSUPPORTED: 0,
        UNKNOWN: 0,
      },
      takeovers: { total: 0, byState: {}, failed: 0, claimed: 0 },
      exports: 0,
      handoffs: 0,
    },
    notifications: {
      total: 0,
      deliveriesByStatus: { PENDING: 0, RETRY: 0, SENT: 0, FAILED: 0 },
    },
    evidence: { contextManifests: 0, evidenceBundles: 0, handoffs: 0 },
    audit: { outboxEvents: 0 },
  };
  return {
    ...base,
    ...overrides,
    projectId,
    access: { ...base.access, ...(overrides.access || {}) },
    tasks: { ...base.tasks, ...(overrides.tasks || {}) },
    approvals: {
      ...base.approvals,
      ...(overrides.approvals || {}),
      decisions: {
        ...base.approvals.decisions,
        ...((overrides.approvals && overrides.approvals.decisions) || {}),
      },
      waitSeconds: {
        ...base.approvals.waitSeconds,
        ...((overrides.approvals && overrides.approvals.waitSeconds) || {}),
      },
    },
    nodes: { ...base.nodes, ...(overrides.nodes || {}) },
    controls: {
      ...base.controls,
      ...(overrides.controls || {}),
      commands: {
        ...base.controls.commands,
        ...((overrides.controls && overrides.controls.commands) || {}),
      },
      steer: {
        ...base.controls.steer,
        ...((overrides.controls && overrides.controls.steer) || {}),
      },
      takeovers: {
        ...base.controls.takeovers,
        ...((overrides.controls && overrides.controls.takeovers) || {}),
      },
    },
    notifications: {
      ...base.notifications,
      ...(overrides.notifications || {}),
      deliveriesByStatus: {
        ...base.notifications.deliveriesByStatus,
        ...((overrides.notifications &&
          overrides.notifications.deliveriesByStatus) ||
          {}),
      },
    },
    evidence: { ...base.evidence, ...(overrides.evidence || {}) },
    audit: { ...base.audit, ...(overrides.audit || {}) },
  };
}

function pendingApproval(overrides = {}) {
  return {
    approvalId: "approval-1",
    taskId: "task-1",
    runId: "run-1",
    kind: "CORRECTION",
    state: "PENDING",
    approvalRev: "1",
    taskRev: "5",
    boundDigest: "sha256:bound-correction",
    expiresAt: "2026-12-22T09:15:00Z",
    choices: ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
    boundFacts: {},
    decisionRef: "D1",
    actor: null,
    choice: null,
    remainingSeconds: 874,
    executable: true,
    requiredApprovals: 1,
    decisionCount: 0,
    approvalsRemaining: 1,
    decisions: [],
    ...overrides,
  };
}

function controlCommand(overrides = {}) {
  return {
    commandId: "cmd-2",
    kind: "REQUEST_STOP",
    status: "PENDING",
    runId: "run-1",
    epoch: "1",
    expectedPhase: "STOPPING",
    targetNodeId: "N3",
    claimedBy: null,
    nativeReceipt: null,
    createdAt: "2026-12-22T09:00:00Z",
    updatedAt: "2026-12-22T09:00:00Z",
    ...overrides,
  };
}

function steerCommand(overrides = {}) {
  return {
    commandId: "cmd-steer-1",
    kind: "STEER_RUN",
    status: "PENDING",
    instruction: "Prefer smaller edits and keep tests green.",
    runId: "run-1",
    epoch: "1",
    expectedPhase: "RUNNING",
    targetNodeId: "N3",
    claimedBy: null,
    nativeReceipt: null,
    createdAt: "2026-12-23T06:00:00Z",
    updatedAt: "2026-12-23T06:00:00Z",
    ...overrides,
  };
}

function contextManifestRecord(overrides = {}) {
  const manifestOverrides =
    overrides.manifest && typeof overrides.manifest === "object"
      ? overrides.manifest
      : {};
  return {
    manifestId: "manifest-1",
    taskId: "task-1",
    runId: "run-1",
    commandId: "cmd-1",
    goalVersion: "1",
    p0Digest: "sha256:p0-one",
    manifestDigest: "sha256:manifest-one",
    createdAt: "2026-12-23T04:00:00Z",
    ...overrides,
    manifest: {
      goalVersion: "1",
      planRef: "S1",
      p0Digest: "sha256:p0-one",
      includedEvidence: [
        { kind: "GOAL", ref: "goal:0" },
        { kind: "CONSTRAINT", ref: "constraint:0", digest: "sha256:c0" },
        { kind: "EVIDENCE", ref: "evidence:0", digest: "sha256:e0" },
      ],
      omittedEntries: [{ ref: "history:9", reason: "BUDGET" }],
      summarySources: [{ ref: "summary:0", digest: "sha256:s0" }],
      renderer: { name: "context-renderer", version: "1.0.0" },
      tokenEstimate: { method: "heuristic", value: 128 },
      createdAt: "2026-12-23T04:00:00Z",
      ...manifestOverrides,
    },
  };
}

function workspacePreviewFixture(overrides = {}) {
  return {
    schemaVersion: "1",
    workspaceRev: "W1",
    baselineDigest: "sha256:baseline-1",
    generatedAt: "2026-12-23T05:00:00Z",
    previewDigest: "sha256:preview-1",
    files: [
      {
        path: "web/index.html",
        status: "MODIFIED",
        additions: 12,
        deletions: 4,
        binary: false,
        protected: false,
        outsideAllow: false,
        diff: "@@ -1,2 +1,3 @@\n-<h1>Old</h1>\n+<h1>New</h1>\n+<p>Preview</p>",
      },
      {
        path: "web/notes.md",
        status: "ADDED",
        additions: 3,
        deletions: 0,
        binary: false,
        protected: true,
        outsideAllow: false,
        diff: "@@ -0,0 +1,3 @@\n+note one\n+note two\n+note three",
      },
    ],
    fileCount: 2,
    truncated: false,
    redactions: 0,
    ...overrides,
  };
}

function handoffFixture(overrides = {}) {
  const assertions = {
    total: 9,
    PASS: 9,
    FAIL: 0,
    UNKNOWN: 0,
    pass: 9,
    fail: 0,
    unknown: 0,
    byStatus: { PASS: 9, FAIL: 0, UNKNOWN: 0 },
    missing: 0,
    missingAssertionIds: [],
    ...(overrides.assertions || {}),
  };
  return {
    handoffId: "handoff-1",
    taskId: "task-1",
    fromRunId: "run-1",
    fromEpoch: "1",
    fromGoalVersion: "1",
    toRunId: "run-2",
    toEpoch: "2",
    toGoalVersion: "2",
    priorWorkspaceRev: "W1",
    priorBundleId: "bundle-1",
    priorBundleRef: "B1",
    priorArtifactRef: "artifact:W1",
    priorBundleEligible: true,
    priorBundleDigest: "sha256:prior-bundle",
    priorApprovals: [
      {
        approvalId: "approval-1",
        kind: "FINAL",
        state: "DECIDED",
        choice: "RETURN",
        decisionRef: "D1",
        approvalRev: "2",
        createdAt: "2026-12-23T06:00:00Z",
        updatedAt: "2026-12-23T06:05:00Z",
      },
      {
        approvalId: "approval-2",
        kind: "CORRECTION",
        state: "DECIDED",
        choice: "REPLAN",
        decisionRef: "D2",
        approvalRev: "1",
        createdAt: "2026-12-23T06:10:00Z",
        updatedAt: "2026-12-23T06:11:00Z",
      },
    ],
    priorApprovalCount: 2,
    priorManifests: {
      count: 2,
      digests: ["sha256:m1", "sha256:m2"],
      truncated: false,
    },
    priorManifestCount: 2,
    priorManifestDigests: ["sha256:m1", "sha256:m2"],
    instructionRefs: {
      prior: "user-message:prior-run",
      new: "user-message:new-run",
    },
    unresolvedEffects: ["call:X1"],
    handoffDigest: "sha256:handoff-digest",
    createdAt: "2026-12-23T07:00:00Z",
    truncated: false,
    ...overrides,
    assertions,
    assertionSummary: { ...assertions },
  };
}

function nodeFixture(
  nodeId,
  {
    online = true,
    lastSeen = "2026-12-24T09:00:00Z",
    capabilityRef = "K1",
    harness = "codex",
  } = {}
) {
  return {
    nodeId,
    capabilityRef,
    lastSeen,
    online,
    availableActions: ["write"],
    environment: { harness, deviceVersion: "1.0" },
  };
}

function takeoverProgressFixture(overrides = {}) {
  return {
    takeoverId: "takeover-1",
    taskId: "task-1",
    state: "EXPORT_PENDING",
    fromRunId: "run-1",
    fromEpoch: "1",
    fromGoalVersion: "1",
    sourceNodeId: "N3",
    targetNodeId: "N4",
    exportCommandId: "cmd-exp-1",
    startCommandId: null,
    toRunId: null,
    bundleDigest: null,
    bundleSize: null,
    error: null,
    reason: "move to N4",
    createdAt: "2026-12-24T09:10:00Z",
    updatedAt: "2026-12-24T09:10:00Z",
    ...overrides,
  };
}

function takeoverNodeOptions(env) {
  return descendants(env.elements.get("takeoverTargetNode")).filter(
    (node) => node.tagName === "OPTION"
  );
}

function takeoverCardText(env) {
  return [
    "takeoverHint",
    "takeoverCrossHint",
    "takeoverTargetInfo",
    "takeoverNodesAlert",
    "takeoverState",
    "takeoverConfirmText",
    "takeoverAlert",
    "takeoverOutcome",
    "takeoverProgressSummary",
    "takeoverProgressWarnings",
  ]
    .map((id) => env.elements.get(id)?.textContent || "")
    .join(" ");
}

async function selectTakeoverTarget(env, nodeId) {
  const select = env.elements.get("takeoverTargetNode");
  select.value = nodeId;
  select.dispatchEvent("change", { type: "change", target: select });
  await flush();
}

function compilerClauseRows(env) {
  return descendants(env.elements.get("goalCompilerClauses")).filter((node) =>
    (node.className || "").split(/\s+/).includes("compiler-clause")
  );
}

function compilerClauseCheckboxes(env) {
  return descendants(env.elements.get("goalCompilerClauses")).filter((node) =>
    (node.className || "").split(/\s+/).includes("compiler-clause-select")
  );
}

function compilerQuestionRows(env) {
  return descendants(env.elements.get("goalCompilerQuestions")).filter(
    (node) => (node.className || "").split(/\s+/).includes("compiler-question")
  );
}

function compilerText(env) {
  return [
    "goalCompilerPolicy",
    "goalCompilerAlert",
    "goalCompilerPolicyBanner",
    "goalCompilerBadges",
    "goalCompilerSummary",
    "goalCompilerWarnings",
    "goalCompilerQuestions",
    "goalCompilerClauses",
    "goalCompilerSuggestedSummary",
    "goalCompilerApplyNotice",
  ]
    .map((id) => env.elements.get(id)?.textContent || "")
    .join(" ");
}

function compilerClauseFixture(overrides = {}) {
  const source = {
    kind: "EXPLICIT",
    quote: "only modify web/index.html",
    start: 0,
    end: 25,
    derivedFrom: [],
    ...(overrides.source || {}),
  };
  return {
    candidateId: "cand-1",
    kind: "ALLOW",
    polarity: "ALLOW",
    subject: "DEVELOPMENT",
    statement: "Only modify web/index.html",
    objectRef: "path:web/index.html",
    conditions: ["only inside the isolated workspace"],
    source,
    confidence: "HIGH",
    requiresConfirmation: true,
    rationale: "explicit allow path clause",
    ...overrides,
    source,
  };
}

function compilerGoalFixture(overrides = {}) {
  return {
    instructionRef: "only modify web/index.html and keep queries read-only",
    allow: [
      {
        clauseId: "C-ALLOW-1",
        sourceRef: "requirement#0-25",
        subject: "DEVELOPMENT",
        polarity: "ALLOW",
        objectRef: "path:web/index.html",
        action: "write",
        phase: "IMPLEMENT",
        conditions: [
          "only inside the isolated workspace",
          "protected files must remain unchanged",
        ],
        exceptions: [],
        confirmedBy: "actor:U7",
        verification: "AC01",
      },
    ],
    deny: [],
    acceptanceRefs: ["AC01"],
    sourceRefs: [{ ref: "requirement", locator: "chars:0-25" }],
    ...overrides,
  };
}

function scenarioPackFixture(overrides = {}) {
  const id = overrides.id || "frontend-change";
  const version = overrides.version || "1.0.0";
  const goalTemplate =
    overrides.goalTemplate ||
    {
      instructionRef: `scenario:${id}@${version}:instruction`,
      allow: [
        {
          clauseId: `SC-ALLOW-${id}`,
          sourceRef: `scenario:${id}@${version}:instruction#p1`,
          subject: "DEVELOPMENT",
          polarity: "ALLOW",
          objectRef: "path:web/index.html",
          action: "write",
          phase: "IMPLEMENT",
          conditions: ["only inside the isolated workspace"],
          exceptions: [],
          confirmedBy: "actor:U7",
          verification: "AC01",
        },
      ],
      deny: [
        {
          clauseId: `SC-DENY-${id}`,
          sourceRef: `scenario:${id}@${version}:instruction#p1`,
          subject: "DEVELOPMENT",
          polarity: "DENY",
          objectRef: "path:ac/store.py",
          action: "write",
          phase: "IMPLEMENT",
          conditions: [],
          exceptions: [],
          confirmedBy: "actor:U7",
          verification: "AC01",
        },
      ],
      acceptanceRefs: ["AC01"],
      sourceRefs: [`scenario:${id}@${version}:instruction`],
    };
  return {
    schemaVersion: "1",
    id,
    version,
    name: "Frontend change",
    description: "Controlled frontend/page edit template.",
    riskLevel: "MEDIUM",
    tags: ["frontend", "controlled"],
    defaultInstruction:
      "Modify only web/index.html for the controlled frontend change.",
    goalTemplate,
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: false,
      requiredApprovals: 1,
    },
    acceptanceNote:
      "Acceptance refs bind to the deployment verifier packs; review before use.",
    templateDigest: `sha256:${"c".repeat(64)}`,
    ...overrides,
    goalTemplate,
  };
}

function scenarioPrefillDraft(pack) {
  return {
    ...pack.goalTemplate,
    instructionRef:
      pack.defaultInstruction || pack.goalTemplate.instructionRef || "",
  };
}

function scenarioPackOptions(env) {
  return descendants(env.elements.get("scenarioPackSelect")).filter(
    (node) => node.tagName === "OPTION"
  );
}

async function selectScenarioPack(env, packId) {
  const select = env.elements.get("scenarioPackSelect");
  select.value = packId;
  select.dispatchEvent("change", { type: "change", target: select });
  await flush();
}

function scenarioDetailText(env) {
  return [
    "scenarioPackBadges",
    "scenarioPackDescription",
    "scenarioPackRequirement",
    "scenarioPackAcceptance",
    "scenarioPackApproval",
    "scenarioPackTemplateNote",
  ]
    .map((id) => env.elements.get(id)?.textContent || "")
    .join(" ");
}

function routeFixtures(fixtures, state) {
  return async ({ method, url, headers, body }) => {
    const parsed = new URL(url, "http://web.local");
    const pathname = parsed.pathname;
    const overviewMatch = pathname.match(
      /^\/api\/v1\/projects\/([^/]+)\/overview$/
    );
    if (method === "GET" && overviewMatch) {
      const projectId = decodeURIComponent(overviewMatch[1]);
      state.overviewRequests = state.overviewRequests || [];
      state.overviewRequests.push({ projectId, url, headers });
      if (state.overviewError) throw state.overviewError;
      if (state.overviewHandler) {
        return await state.overviewHandler({ projectId, url, headers });
      }
      return { data: overviewPayload(projectId, state.overview || {}) };
    }
    const nodesMatch = pathname.match(
      /^\/api\/v1\/projects\/([^/]+)\/nodes$/
    );
    if (method === "GET" && nodesMatch) {
      state.nodeRequests = state.nodeRequests || [];
      state.nodeRequests.push({
        projectId: decodeURIComponent(nodesMatch[1]),
        url,
        headers,
      });
      if (state.nodesError) throw state.nodesError;
      return {
        data: { nodes: Array.isArray(state.nodes) ? state.nodes : [] },
      };
    }
    if (
      method === "GET" &&
      (pathname === "/api/v1/scenario-packs" ||
        /^\/api\/v1\/scenario-packs\/[^/]+$/.test(pathname))
    ) {
      state.scenarioPackRequests = state.scenarioPackRequests || [];
      state.scenarioPackRequests.push({ url, headers });
      if (state.scenarioPacksError) throw state.scenarioPacksError;
      if (state.scenarioPacksHandler) {
        return await state.scenarioPacksHandler({
          url,
          pathname,
          headers,
        });
      }
      if (pathname === "/api/v1/scenario-packs") {
        return {
          data: {
            schemaVersion: "1",
            packs: Array.isArray(state.scenarioPacks)
              ? state.scenarioPacks
              : [],
          },
        };
      }
      const packId = decodeURIComponent(pathname.split("/").pop());
      const pack = (state.scenarioPacks || []).find(
        (item) => item && item.id === packId
      );
      if (!pack) {
        return {
          status: 404,
          data: { code: "NOT_FOUND", message: `scenario pack not found: ${packId}` },
        };
      }
      return { data: pack };
    }
    if (method === "POST" && pathname === "/api/v1/goals/compile") {
      state.compileRequests = state.compileRequests || [];
      state.compileRequests.push({ headers, body });
      if (!state.compileHandler) {
        throw new Error("goal compiler handler not configured");
      }
      return await state.compileHandler({ headers, body });
    }
    if (method === "GET" && pathname === "/api/v1/tasks") {
      state.listFetches = (state.listFetches || 0) + 1;
      return {
        data: {
          items: state.taskList.map((task) => taskSummary(task)),
          nextCursor: "",
          hasMore: false,
        },
      };
    }
    if (
      method === "GET" &&
      /^\/api\/v1\/tasks\/[^/]+\/events$/.test(pathname)
    ) {
      state.eventFetches = (state.eventFetches || 0) + 1;
      return {
        data: {
          items: state.events || [],
          nextCursor: "",
          hasMore: false,
          gaps: [],
        },
      };
    }
    const contextMatch = pathname.match(
      /^\/api\/v1\/tasks\/([^/]+)\/context-manifests$/
    );
    if (method === "GET" && contextMatch) {
      const taskId = decodeURIComponent(contextMatch[1]);
      state.contextManifestRequests = state.contextManifestRequests || [];
      state.contextManifestRequests.push({
        taskId,
        url,
        headers,
        limit: parsed.searchParams.get("limit"),
        afterCursor: parsed.searchParams.get("afterCursor"),
        runId: parsed.searchParams.get("runId"),
      });
      if (state.contextManifestHandler) {
        return await state.contextManifestHandler({
          taskId,
          url,
          headers,
          query: parsed.searchParams,
        });
      }
      return {
        data: {
          items: state.contextManifests || [],
          nextCursor: "",
          hasMore: false,
        },
      };
    }
    if (method === "GET" && pathname.startsWith("/api/v1/tasks/")) {
      const taskId = decodeURIComponent(pathname.split("/").pop());
      state.taskDetailFetches[taskId] =
        (state.taskDetailFetches[taskId] || 0) + 1;
      const task = fixtures.tasks[taskId];
      if (!task) {
        return {
          status: 404,
          data: { code: "NOT_FOUND", message: "task not found" },
        };
      }
      return { data: task };
    }
    if (method === "GET" && pathname.startsWith("/api/v1/approvals/")) {
      const approvalId = decodeURIComponent(pathname.split("/").pop());
      state.approvalFetches[approvalId] =
        (state.approvalFetches[approvalId] || 0) + 1;
      const approval = fixtures.approvals[approvalId];
      if (!approval) {
        return {
          status: 404,
          data: { code: "NOT_FOUND", message: "approval not found" },
        };
      }
      return { data: approval };
    }
    if (method === "POST" && pathname === "/api/v1/tasks") {
      state.createRequests.push({ headers, body });
      if (state.createHandler) {
        return await state.createHandler({ headers, body });
      }
      const key = headers["Idempotency-Key"];
      const digest = JSON.stringify(body);
      const seen = state.idempotency.get(key);
      if (seen) {
        if (seen.digest !== digest) {
          return {
            status: 409,
            data: {
              code: "KEY_REUSED",
              message: "idempotency key was reused with a different payload",
            },
          };
        }
        return { status: 201, data: seen.response };
      }
      const index = state.createRequests.length;
      const response = {
        taskId: `task-${index}`,
        goalVersion: "1",
        taskRev: "1",
        phase: "QUEUED",
        commandId: `cmd-${index}`,
      };
      state.idempotency.set(key, { digest, response });
      const created = taskDetail({
        taskId: response.taskId,
        clientTaskId: body.clientTaskId,
        phase: "QUEUED",
        rev: "1",
        currentRunId: null,
        approvals: [],
      });
      fixtures.tasks[created.taskId] = created;
      state.taskList.push(created);
      return { status: 201, data: response };
    }
    const goalsMatch = pathname.match(/^\/api\/v1\/tasks\/([^/]+)\/goals$/);
    if (method === "POST" && goalsMatch) {
      const taskId = decodeURIComponent(goalsMatch[1]);
      state.goalRevisionRequests = state.goalRevisionRequests || [];
      state.goalRevisionRequests.push({ taskId, headers, body });
      if (!state.goalRevisionHandler) {
        throw new Error("goal revision handler not configured");
      }
      return await state.goalRevisionHandler({ taskId, headers, body });
    }
    const commandsMatch = pathname.match(
      /^\/api\/v1\/tasks\/([^/]+)\/commands$/
    );
    if (method === "POST" && commandsMatch) {
      const taskId = decodeURIComponent(commandsMatch[1]);
      state.controlRequests = state.controlRequests || [];
      state.controlRequests.push({ taskId, headers, body });
      if (!state.controlHandler) {
        throw new Error("task control handler not configured");
      }
      return await state.controlHandler({ taskId, headers, body });
    }
    const takeoverMatch = pathname.match(
      /^\/api\/v1\/tasks\/([^/]+)\/takeover$/
    );
    if (method === "POST" && takeoverMatch) {
      const taskId = decodeURIComponent(takeoverMatch[1]);
      state.takeoverRequests = state.takeoverRequests || [];
      state.takeoverRequests.push({ taskId, headers, body });
      if (!state.takeoverHandler) {
        throw new Error("task takeover handler not configured");
      }
      return await state.takeoverHandler({ taskId, headers, body });
    }
    if (method === "POST" && pathname.endsWith("/decisions")) {
      state.decisionRequests.push({ headers, body });
      const approvalId = pathname.split("/")[4];
      if (state.decisionHandler) {
        return await state.decisionHandler({ approvalId, headers, body });
      }
      const response = state.decisionResponse(approvalId, body);
      return { status: 200, data: response };
    }
    throw new Error(`unhandled fetch ${method} ${url}`);
  };
}

const tests = [];
function test(name, fn) {
  tests.push({ name, fn });
}

function revisionState(taskList = []) {
  return {
    taskList,
    taskDetailFetches: {},
    approvalFetches: {},
    listFetches: 0,
    createRequests: [],
    decisionRequests: [],
    idempotency: new Map(),
    goalRevisionRequests: [],
    controlRequests: [],
    contextManifestRequests: [],
    takeoverRequests: [],
    nodeRequests: [],
    nodes: [],
    nodesError: null,
    compileRequests: [],
    scenarioPackRequests: [],
    scenarioPacks: [],
    overviewRequests: [],
  };
}

test("create rotates clientTaskId and supports a second create", async () => {
  const fixtures = { tasks: {}, approvals: {} };
  const state = {
    taskList: [],
    taskDetailFetches: {},
    approvalFetches: {},
    listFetches: 0,
    createRequests: [],
    decisionRequests: [],
    idempotency: new Map(),
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  assert.match(env.logText(), /Loaded 0 task\(s\)\./);
  assert.equal(env.elements.get("identityDisplay").hidden, true);
  assert.equal(env.elements.get("projectDisplay").hidden, true);
  assert.equal(env.elements.get("actorField").hidden, false);
  assert.equal(env.elements.get("actor").disabled, false);

  await env.click("createTask");
  assert.equal(state.createRequests.length, 1);
  const first = state.createRequests[0];
  assert.equal(first.body.clientTaskId, "ui-task-1");
  assert.equal(first.headers["Idempotency-Key"], "ui-task:ui-task-1");
  assert.equal(first.headers["X-Actor"], "actor:U7");
  assert.equal(first.headers["X-Authenticated-Projects"], undefined);
  assert.equal(env.elements.get("taskId").value, "task-1");

  const rotatedOnce = env.elements.get("clientTaskId").value;
  assert.notEqual(rotatedOnce, "ui-task-1");
  assert.match(rotatedOnce, /^ui-task-[a-z0-9]+-[a-z0-9]+$/);
  assert.equal(env.elements.get("clientTaskId").disabled, false);
  assert.equal(env.elements.get("clientTaskId").getAttribute("disabled"), null);
  assert.match(env.logText(), new RegExp(`Next clientTaskId: ${rotatedOnce}`));

  // Simulate editing the form for a second, different task. Without rotation
  // this would reuse ui-task:ui-task-1 with a different payload (KEY_REUSED).
  const goal = JSON.parse(env.elements.get("goal").value);
  goal.instructionRef = "Second task instruction";
  env.elements.get("goal").value = JSON.stringify(goal);
  await env.click("createTask");

  assert.equal(state.createRequests.length, 2);
  const second = state.createRequests[1];
  assert.equal(second.body.clientTaskId, rotatedOnce);
  assert.equal(second.headers["Idempotency-Key"], `ui-task:${rotatedOnce}`);
  assert.notEqual(second.headers["Idempotency-Key"], first.headers["Idempotency-Key"]);
  assert.equal(env.elements.get("taskId").value, "task-2");
  const rotatedTwice = env.elements.get("clientTaskId").value;
  assert.notEqual(rotatedTwice, rotatedOnce);
  assert.notEqual(rotatedTwice, "ui-task-1");
  assert.doesNotMatch(env.logText(), /Create task failed/);

  // Manual button and manual edit remain available.
  await env.click("newClientTaskId");
  const rotatedByButton = env.elements.get("clientTaskId").value;
  assert.notEqual(rotatedByButton, rotatedTwice);
  assert.match(env.logText(), new RegExp(`New clientTaskId: ${rotatedByButton}`));

  env.elements.get("clientTaskId").value = "manual-task-id";
  await env.click("createTask");
  const third = state.createRequests[2];
  assert.equal(third.body.clientTaskId, "manual-task-id");
  assert.equal(third.headers["Idempotency-Key"], "ui-task:manual-task-id");
  assert.notEqual(env.elements.get("clientTaskId").value, "manual-task-id");
});

test("failed create keeps clientTaskId and explains KEY_REUSED", async () => {
  const fixtures = { tasks: {}, approvals: {} };
  const state = {
    taskList: [],
    taskDetailFetches: {},
    approvalFetches: {},
    listFetches: 0,
    createRequests: [],
    decisionRequests: [],
    idempotency: new Map(),
  };
  const env = createClient(async (request) => {
    const overviewPath = new URL(request.url, "http://web.local").pathname;
    if (
      request.method === "GET" &&
      /^\/api\/v1\/projects\/[^/]+\/overview$/.test(overviewPath)
    ) {
      return {
        data: overviewPayload(
          decodeURIComponent(overviewPath.split("/")[4])
        ),
      };
    }
    if (request.method === "GET" && request.url.startsWith("/api/v1/tasks?")) {
      return { data: { items: [], nextCursor: "", hasMore: false } };
    }
    if (request.method === "GET" && request.url === "/api/v1/scenario-packs") {
      return { data: { schemaVersion: "1", packs: [] } };
    }
    if (request.method === "POST" && request.url === "/api/v1/tasks") {
      return {
        status: 409,
        data: {
          code: "KEY_REUSED",
          message: "idempotency key was reused with a different payload",
        },
      };
    }
    throw new Error(`unhandled fetch ${request.method} ${request.url}`);
  });
  await env.start();
  await env.click("createTask");
  assert.equal(env.elements.get("clientTaskId").value, "ui-task-1");
  assert.equal(env.elements.get("clientTaskId").disabled, false);
  assert.match(env.logText(), /Create task failed: HTTP 409 \(KEY_REUSED\)/);
  assert.match(env.logText(), /New client task id/);
});

test("TaskSummary instructionPreview and pendingApprovalCount remove list N+1", async () => {
  const previewTask = {
    taskId: "task-preview",
    projectId: "P9",
    creator: "actor:U7",
    clientTaskId: "ui-task-preview",
    goalVersion: "2",
    phase: "RUNNING",
    rev: "1",
    currentRunId: "run-preview",
    currentRunEpoch: "1",
    issueOrigin: null,
    instructionPreview: "Preview from TaskSummary",
    pendingApprovalCount: 0,
    approvals: [],
  };
  const pendingTask = {
    taskId: "task-pending",
    projectId: "P9",
    creator: "actor:U7",
    clientTaskId: "ui-task-pending",
    goalVersion: "3",
    phase: "WAITING_DECISION",
    rev: "2",
    currentRunId: "run-pending",
    currentRunEpoch: "1",
    issueOrigin: {
      provider: "github",
      repo: "octo/demo",
      issueNumber: 7,
      issueUrl: "https://github.com/octo/demo/issues/7",
      title: "Issue title beats preview",
    },
    instructionPreview: "Preview should not beat issue title",
    pendingApprovalCount: 2,
    approvals: [],
  };
  const fixtures = { tasks: {}, approvals: {} };
  const state = {
    taskList: [previewTask, pendingTask],
    taskDetailFetches: {},
    approvalFetches: {},
    listFetches: 0,
    createRequests: [],
    decisionRequests: [],
    idempotency: new Map(),
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();

  // List load uses TaskSummary fields directly: zero per-task detail fetches
  // (no pending-approval fan-out and no title-detail titles).
  assert.equal(state.listFetches, 1);
  assert.equal(state.taskDetailFetches["task-preview"] || 0, 0);
  assert.equal(state.taskDetailFetches["task-pending"] || 0, 0);
  const rows = taskRows(env);
  assert.equal(rows.length, 2);
  // The legacy list keeps its row shape (task id title; issue badge); the N+1
  // removal is observable as zero detail fetches plus summary-driven counts.
  assert.match(rows[0].textContent, /task-preview/);
  assert.match(rows[0].textContent, /phase RUNNING/);
  assert.match(rows[0].textContent, /0 pending/);
  assert.match(rows[1].textContent, /task-pending/);
  assert.match(rows[1].textContent, /phase WAITING_DECISION/);
  assert.match(rows[1].textContent, /2 pending approvals/);
  assert.doesNotMatch(rows[1].textContent, /Action needed/);
  assert.match(rows[1].textContent, /GitHub #7/);
  assert.equal(rows[0].dataset.pendingApprovals, "0");
  assert.equal(rows[1].dataset.pendingApprovals, "2");
  assert.match(
    env.elements.get("taskListSummary").textContent,
    /2 task\(s\) · 1 awaiting approval · 2 pending/
  );
  // Count drives Review approval; no detail-derived kinds/attempted action
  // claim is invented for the summary-only row.
  assert.match(rows[1].textContent, /Review approval/);
  assert.equal(env.elements.get("approvalAlert").hidden, true);
});

test("auto refresh updates detail, list and pending approval without log spam", async () => {
  const correctionTask = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    approvals: [pendingApproval()],
  });
  const runningTask = taskDetail({
    taskId: "task-2",
    clientTaskId: "ui-task-2",
    phase: "RUNNING",
    rev: "3",
    currentRunId: "run-2",
    approvals: [],
  });
  const fixtures = {
    tasks: { "task-1": correctionTask, "task-2": runningTask },
    approvals: { "approval-1": pendingApproval() },
  };
  const state = {
    taskList: [correctionTask, runningTask],
    taskDetailFetches: {},
    approvalFetches: {},
    listFetches: 0,
    createRequests: [],
    decisionRequests: [],
    idempotency: new Map(),
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();

  // Initial list enrichment only inspects the phase that can have approvals.
  assert.equal(state.taskDetailFetches["task-1"], 1);
  assert.equal(state.taskDetailFetches["task-2"] || 0, 0);
  let rows = taskRows(env);
  assert.equal(rows.length, 2);
  assert.match(rows[0].textContent, /phase WAITING_DECISION/);
  assert.match(rows[0].textContent, /Action needed: 1 pending CORRECTION/);
  assert.match(rows[1].textContent, /phase RUNNING/);
  assert.match(rows[1].textContent, /0 pending/);
  assert.match(env.elements.get("taskListSummary").textContent, /2 task\(s\) · 1 awaiting approval · 1 pending/);
  assert.equal(env.elements.get("approvalAlert").hidden, true);

  // Opening a task discovers and opens the pending CORRECTION approval.
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  assert.match(env.logText(), /Loaded task task-1: WAITING_DECISION rev 5\./);
  assert.match(env.logText(), /Pending CORRECTION approval approval-1 discovered/);
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  assert.equal(env.elements.get("taskPhaseBadge").hidden, false);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase WAITING_DECISION");
  assert.match(env.elements.get("taskPendingBadge").textContent, /Action needed: 1 pending CORRECTION/);
  assert.equal(env.elements.get("approvalAlert").hidden, false);
  assert.match(env.elements.get("approvalAlert").textContent, /Action needed: pending CORRECTION approval approval-1\./);
  assert.match(env.elements.get("approvalCard").textContent, /Action needed: CORRECTION approval approval-1 is waiting for a decision/);
  for (const choice of ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    assert.ok(buttonWithText(env.elements.get("approvalCard"), choice), `missing choice ${choice}`);
  }
  const approvalRow = descendants(env.elements.get("taskApprovals")).find((node) =>
    (node.className || "").includes("approval-row")
  );
  assert.ok(approvalRow);
  assert.match(approvalRow.textContent, /PENDING · action needed/);

  // Enabling auto refresh performs an immediate silent refresh.
  const logBeforeRefresh = env.logText();
  await env.enableAutoRefresh();
  assert.equal(env.intervalMs(), 2000);
  assert.equal(env.logText(), logBeforeRefresh);

  // Repeated cyclic refreshes update detail + list + approval but add no log lines.
  const listFetchesBefore = state.listFetches;
  const detailFetchesBefore = state.taskDetailFetches["task-1"] || 0;
  const approvalFetchesBefore = state.approvalFetches["approval-1"] || 0;
  await env.tickAutoRefresh(4);
  assert.ok(state.listFetches > listFetchesBefore);
  assert.ok((state.taskDetailFetches["task-1"] || 0) > detailFetchesBefore);
  assert.ok((state.approvalFetches["approval-1"] || 0) > approvalFetchesBefore);
  assert.equal(env.logText(), logBeforeRefresh);

  // The task moves to AWAITING_ACCEPTANCE with a pending FINAL approval.
  const finalApproval = pendingApproval({
    approvalId: "approval-2",
    kind: "FINAL",
    taskRev: "8",
    boundDigest: "sha256:bound-final",
    choices: ["ACCEPT", "RETURN"],
    remainingSeconds: 890,
    decisionRef: "B1",
  });
  fixtures.tasks["task-1"] = taskDetail({
    phase: "AWAITING_ACCEPTANCE",
    rev: "8",
    approvals: [finalApproval],
  });
  fixtures.approvals["approval-2"] = finalApproval;
  state.taskList[0] = fixtures.tasks["task-1"];

  await env.tickAutoRefresh();
  assert.match(env.elements.get("taskOutput").textContent, /"phase": "AWAITING_ACCEPTANCE"/);
  assert.equal(env.elements.get("approvalId").value, "approval-2");
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase AWAITING_ACCEPTANCE");
  assert.match(env.elements.get("taskPendingBadge").textContent, /Action needed: 1 pending FINAL/);
  assert.match(env.elements.get("approvalAlert").textContent, /Action needed: pending FINAL approval approval-2\./);
  assert.match(env.elements.get("approvalCard").textContent, /Action needed: FINAL approval approval-2 is waiting for a decision/);
  assert.ok(buttonWithText(env.elements.get("approvalCard"), "ACCEPT"));
  assert.ok(buttonWithText(env.elements.get("approvalCard"), "RETURN"));
  rows = taskRows(env);
  assert.match(rows[0].textContent, /phase AWAITING_ACCEPTANCE/);
  assert.match(rows[0].textContent, /Action needed: 1 pending FINAL/);
  assert.match(env.elements.get("taskListSummary").textContent, /1 awaiting approval · 1 pending/);
  assert.match(env.logText(), /Pending FINAL approval approval-2 discovered; review and decide\./);

  // Further refreshes do not repeat the discovery log and keep the approval fresh.
  const logAfterDiscovery = env.logText();
  fixtures.approvals["approval-2"] = { ...finalApproval, remainingSeconds: 42 };
  await env.tickAutoRefresh(2);
  assert.equal(env.logText(), logAfterDiscovery);
  assert.match(env.elements.get("approvalCard").textContent, /42s remaining/);

  // Manual task/approval id entry still works as a fallback.
  env.elements.get("approvalId").value = "approval-manual";
  fixtures.approvals["approval-manual"] = pendingApproval({
    approvalId: "approval-manual",
    taskId: "task-2",
  });
  await env.click("loadApproval");
  assert.match(env.logText(), /Loaded approval approval-manual: PENDING\./);
  assert.match(env.elements.get("approvalCard").textContent, /approval-manual/);
});

test("pending approval stays obvious when not executable and clears after decision", async () => {
  const pending = pendingApproval({
    approvalId: "approval-stale",
    kind: "CORRECTION",
    executable: false,
    remainingSeconds: 0,
  });
  const task = taskDetail({
    phase: "STOPPING",
    rev: "6",
    approvals: [pending],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: { "approval-stale": pending } };
  const state = {
    taskList: [task],
    taskDetailFetches: {},
    approvalFetches: {},
    listFetches: 0,
    createRequests: [],
    decisionRequests: [],
    idempotency: new Map(),
    decisionResponse: () => ({}),
  };
  const env = createClient(async (request) => {
    const route = routeFixtures(fixtures, state);
    return route(request);
  });
  await env.start();

  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  assert.equal(env.elements.get("approvalAlert").hidden, false);
  assert.match(env.elements.get("approvalAlert").className, /\bwarning\b/);
  assert.match(env.elements.get("approvalAlert").textContent, /is not executable right now\./);
  assert.match(env.elements.get("approvalCard").textContent, /not executable right now/);
  for (const button of buttonsIn(env.elements.get("approvalCard"))) {
    assert.equal(button.disabled, true, `${button.textContent} should be disabled`);
  }
});

test("deciding an approval updates task, list and clears the alert", async () => {
  const pending = pendingApproval({
    approvalId: "approval-2",
    kind: "FINAL",
    taskRev: "8",
    choices: ["ACCEPT", "RETURN"],
  });
  const task = taskDetail({
    phase: "AWAITING_ACCEPTANCE",
    rev: "8",
    approvals: [pending],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: { "approval-2": pending } };
  const state = {
    taskList: [task],
    taskDetailFetches: {},
    approvalFetches: {},
    listFetches: 0,
    createRequests: [],
    decisionRequests: [],
    idempotency: new Map(),
    decisionResponse: (approvalId, body) => {
      assert.equal(approvalId, "approval-2");
      assert.equal(body.choice, "ACCEPT");
      const decided = { ...pending, state: "DECIDED", approvalRev: "2", actor: "actor:U7", choice: "ACCEPT" };
      fixtures.approvals["approval-2"] = decided;
      fixtures.tasks["task-1"] = taskDetail({
        phase: "DONE",
        rev: "9",
        approvals: [decided],
      });
      state.taskList[0] = fixtures.tasks["task-1"];
      return {
        decisionId: "approval-2:decision:1",
        approvalId: "approval-2",
        taskId: "task-1",
        choice: "ACCEPT",
        taskRev: "9",
        taskPhase: "DONE",
        approvalRev: "2",
        approvalState: "DECIDED",
      };
    },
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  assert.equal(env.elements.get("approvalId").value, "approval-2");

  const accept = buttonWithText(env.elements.get("approvalCard"), "ACCEPT");
  assert.ok(accept);
  assert.equal(accept.disabled, false);
  const logBeforeDecision = env.logText();
  accept.click();
  await env.flush();

  assert.equal(state.decisionRequests.length, 1);
  assert.equal(
    state.decisionRequests[0].headers["Idempotency-Key"],
    "ui-decision:approval-2:ACCEPT:1:8"
  );
  assert.equal(state.decisionRequests[0].headers["X-Actor"], "actor:U7");
  const logAfterDecision = env.logText();
  assert.ok(
    logAfterDecision.endsWith(logBeforeDecision),
    "follow-up refreshes should not append activity log lines"
  );
  const newLogLines = logAfterDecision.slice(
    0,
    logAfterDecision.length - logBeforeDecision.length
  );
  assert.match(newLogLines, /Decision ACCEPT accepted: task DONE 9\./);
  assert.doesNotMatch(newLogLines, /Loaded /);
  assert.equal(env.elements.get("approvalAlert").hidden, true);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase DONE");
  assert.equal(env.elements.get("taskPendingBadge").textContent, "no pending approvals");
  assert.match(env.elements.get("approvalCard").textContent, /DECIDED/);
  const rows = taskRows(env);
  assert.match(rows[0].textContent, /phase DONE/);
  assert.match(rows[0].textContent, /0 pending/);
  const declared = buttonWithText(env.elements.get("approvalCard"), "ACCEPT");
  assert.ok(declared);
  assert.equal(declared.disabled, true);
});

test("list enrichment failure is shown as unavailable instead of claiming zero", async () => {
  const task = taskDetail({ phase: "WAITING_DECISION", rev: "5", approvals: [] });
  const env = createClient(async (request) => {
    const overviewPath = new URL(request.url, "http://web.local").pathname;
    if (
      request.method === "GET" &&
      /^\/api\/v1\/projects\/[^/]+\/overview$/.test(overviewPath)
    ) {
      return {
        data: overviewPayload(
          decodeURIComponent(overviewPath.split("/")[4])
        ),
      };
    }
    if (request.method === "GET" && request.url === "/api/v1/scenario-packs") {
      return { data: { schemaVersion: "1", packs: [] } };
    }
    if (request.method === "GET" && request.url.startsWith("/api/v1/tasks?")) {
      return {
        data: { items: [taskSummary(task)], nextCursor: "", hasMore: false },
      };
    }
    if (request.method === "GET" && request.url === "/api/v1/tasks/task-1") {
      return { status: 500, data: { code: "INTERNAL", message: "boom" } };
    }
    throw new Error(`unhandled fetch ${request.method} ${request.url}`);
  });
  await env.start();
  const rows = taskRows(env);
  assert.equal(rows.length, 1);
  assert.match(rows[0].textContent, /approvals unavailable/);
  assert.match(rows[0].textContent, /phase WAITING_DECISION/);
});

test("trusted identity locks actor field and never sends X-Actor", async () => {
  const fixtures = { tasks: {}, approvals: {} };
  const state = {
    taskList: [],
    taskDetailFetches: {},
    approvalFetches: {},
    listFetches: 0,
    createRequests: [],
    decisionRequests: [],
    idempotency: new Map(),
  };
  const env = createClient(routeFixtures(fixtures, state), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U8",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9", "P10"],
      },
    },
  });
  await env.start();

  assert.equal(env.elements.get("identityDisplay").hidden, false);
  assert.match(
    env.elements.get("identityDisplay").textContent,
    /Signed in as actor:U8 \(trusted header X-Authenticated-Subject\)/
  );
  assert.equal(env.elements.get("actorField").hidden, true);
  assert.equal(env.elements.get("actor").disabled, true);
  assert.equal(env.elements.get("actor").value, "actor:U8");
  assert.equal(env.elements.get("projectDisplay").hidden, false);
  assert.equal(
    env.elements.get("projectDisplay").textContent,
    "Projects: P9, P10"
  );
  // The project input remains usable for list filtering; it grants no authority.
  assert.equal(env.elements.get("projectId").disabled, false);

  const listCalls = () =>
    env.calls.filter(
      (call) => call.method === "GET" && call.url.startsWith("/api/v1/tasks?")
    );
  assert.ok(listCalls().length >= 1);
  assert.match(listCalls()[0].url, /projectId=P9/);
  assert.match(listCalls()[0].url, /creator=actor%3AU8/);
  assert.equal(listCalls()[0].headers["X-Actor"], undefined);
  assert.equal(listCalls()[0].headers["X-Authenticated-Projects"], undefined);

  // Even if JavaScript or a compromised extension changes the locked input,
  // the request still uses the proxy identity and never sends X-Actor or
  // project-claims headers.
  env.elements.get("actor").value = "actor:EVIL";
  env.elements.get("projectId").value = "P10";
  await env.click("createTask");
  assert.equal(state.createRequests.length, 1);
  assert.equal(state.createRequests[0].headers["X-Actor"], undefined);
  assert.equal(
    state.createRequests[0].headers["X-Authenticated-Projects"],
    undefined
  );
  assert.equal(state.createRequests[0].body.projectId, "P10");
  assert.equal(
    state.createRequests[0].headers["Idempotency-Key"],
    "ui-task:ui-task-1"
  );
  assert.notEqual(env.elements.get("clientTaskId").value, "ui-task-1");
  for (const call of listCalls()) {
    assert.match(call.url, /creator=actor%3AU8/);
    assert.doesNotMatch(call.url, /EVIL/);
    assert.equal(call.headers["X-Authenticated-Projects"], undefined);
  }
  assert.ok(listCalls().length >= 2);
  assert.match(listCalls().at(-1).url, /projectId=P10/);
  for (const call of env.calls) {
    assert.equal(call.headers["X-Authenticated-Projects"], undefined);
    assert.equal(call.headers["X-Actor"], undefined);
  }
});

test("missing trusted identity shows warning and never sends X-Actor", async () => {
  const env = createClient(
    async (request) => {
      if (request.method === "GET" && request.url.startsWith("/api/v1/tasks?")) {
        return { data: { items: [], nextCursor: "", hasMore: false } };
      }
      if (request.method === "POST" && request.url === "/api/v1/tasks") {
        return {
          status: 401,
          data: {
            code: "UNAUTHENTICATED",
            message: "trusted identity header X-Authenticated-Subject is missing",
          },
        };
      }
      throw new Error(`unhandled fetch ${request.method} ${request.url}`);
    },
    {
      identity: {
        status: 401,
        data: {
          mode: "trusted-header",
          identityHeader: "X-Authenticated-Subject",
          actor: null,
          authenticated: false,
          actorEditable: false,
          projectClaimsHeader: "X-Authenticated-Projects",
          projects: [],
          code: "UNAUTHENTICATED",
          message: "trusted identity header X-Authenticated-Subject is missing",
        },
      },
    }
  );
  await env.start();

  const display = env.elements.get("identityDisplay");
  assert.equal(display.hidden, false);
  assert.match(display.className, /\bwarning\b/);
  assert.match(
    display.textContent,
    /Not authenticated: X-Authenticated-Subject is missing/
  );
  assert.equal(env.elements.get("actorField").hidden, true);
  assert.equal(env.elements.get("actor").disabled, true);
  assert.equal(env.elements.get("projectDisplay").hidden, false);
  assert.equal(
    env.elements.get("projectDisplay").textContent,
    "Projects: none claimed"
  );

  const listCall = env.calls.find(
    (call) => call.method === "GET" && call.url.startsWith("/api/v1/tasks?")
  );
  assert.ok(listCall);
  assert.doesNotMatch(listCall.url, /creator=/);
  assert.equal(listCall.headers["X-Actor"], undefined);

  env.elements.get("actor").value = "actor:EVIL";
  await env.click("createTask");
  const post = env.calls.find(
    (call) => call.method === "POST" && call.url === "/api/v1/tasks"
  );
  assert.ok(post);
  assert.equal(post.headers["X-Actor"], undefined);
  assert.match(env.logText(), /Create task failed: HTTP 401 \(UNAUTHENTICATED\)/);
});

test("auth proxy interception is shown as unauthenticated trusted mode", async () => {
  const env = createClient(
    async (request) => {
      if (request.method === "GET" && request.url.startsWith("/api/v1/tasks?")) {
        return { data: { items: [], nextCursor: "", hasMore: false } };
      }
      throw new Error(`unhandled fetch ${request.method} ${request.url}`);
    },
    { identity: { status: 401, text: "<html><body>Sign in</body></html>" } }
  );
  await env.start();

  const display = env.elements.get("identityDisplay");
  assert.equal(display.hidden, false);
  assert.match(display.className, /\bwarning\b/);
  assert.match(
    display.textContent,
    /Not authenticated: trusted identity header is missing/
  );
  assert.equal(env.elements.get("actorField").hidden, true);
  assert.equal(env.elements.get("actor").disabled, true);
  const listCall = env.calls.find(
    (call) => call.method === "GET" && call.url.startsWith("/api/v1/tasks?")
  );
  assert.ok(listCall);
  assert.doesNotMatch(listCall.url, /creator=/);
  assert.equal(listCall.headers["X-Actor"], undefined);
});

test("invalid trusted project claims show no projects but keep the actor", async () => {
  const env = createClient(
    async (request) => {
      if (request.method === "GET" && request.url.startsWith("/api/v1/tasks?")) {
        return { data: { items: [], nextCursor: "", hasMore: false } };
      }
      throw new Error(`unhandled fetch ${request.method} ${request.url}`);
    },
    {
      identity: {
        status: 400,
        data: {
          mode: "trusted-header",
          identityHeader: "X-Authenticated-Subject",
          actor: "actor:U7",
          authenticated: true,
          actorEditable: false,
          projectClaimsHeader: "X-Authenticated-Projects",
          projects: [],
          code: "INVALID_PROJECT_CLAIMS",
          message:
            "trusted project claims header X-Authenticated-Projects is ambiguous",
        },
      },
    }
  );
  await env.start();

  assert.equal(env.elements.get("identityDisplay").hidden, false);
  assert.match(
    env.elements.get("identityDisplay").textContent,
    /Signed in as actor:U7/
  );
  assert.equal(env.elements.get("projectDisplay").hidden, false);
  assert.equal(
    env.elements.get("projectDisplay").textContent,
    "Projects: none claimed"
  );
  assert.equal(env.elements.get("actor").disabled, true);
  const listCall = env.calls.find(
    (call) => call.method === "GET" && call.url.startsWith("/api/v1/tasks?")
  );
  assert.ok(listCall);
  assert.match(listCall.url, /creator=actor%3AU7/);
  assert.equal(listCall.headers["X-Actor"], undefined);
  assert.equal(listCall.headers["X-Authenticated-Projects"], undefined);
  assert.match(
    env.logText(),
    /Trusted project claims were rejected by the web proxy/
  );
});

test("service worker registration does not disturb API flows", async () => {
  const fixtures = { tasks: {}, approvals: {} };
  const state = {
    taskList: [],
    taskDetailFetches: {},
    approvalFetches: {},
    listFetches: 0,
    createRequests: [],
    decisionRequests: [],
    idempotency: new Map(),
  };
  const env = createClient(routeFixtures(fixtures, state), {
    serviceWorkerRegister: () => Promise.resolve({ scope: "/" }),
  });
  await env.start();
  assert.deepEqual(env.serviceWorkerRegistrations, ["/sw.js"]);
  assert.match(env.logText(), /Loaded 0 task\(s\)\./);
  assert.doesNotMatch(env.logText(), /Offline shell/);

  const failing = createClient(
    async (request) => {
      if (request.method === "GET" && request.url.startsWith("/api/v1/tasks?")) {
        return { data: { items: [], nextCursor: "", hasMore: false } };
      }
      throw new Error(`unhandled fetch ${request.method} ${request.url}`);
    },
    {
      serviceWorkerRegister: () =>
        Promise.reject(new Error("registration denied")),
    }
  );
  await failing.start();
  assert.deepEqual(failing.serviceWorkerRegistrations, ["/sw.js"]);
  assert.match(
    failing.logText(),
    /Offline shell unavailable: registration denied/
  );
  assert.ok(
    failing.calls.some(
      (call) => call.method === "GET" && call.url.startsWith("/api/v1/tasks?")
    )
  );
});

test("revision form prefills from the current goal and protects edits across refresh", async () => {
  const goal = { ...SAMPLE_GOAL, digest: "sha256:old-goal" };
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    goalVersion: "1",
    goal,
    approvals: [pendingApproval()],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": pendingApproval() },
  };
  const state = revisionState([task]);
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();

  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  assert.equal(env.elements.get("goalRevisionCard").hidden, false);
  assert.equal(env.elements.get("taskGoalVersionBadge").textContent, "goal v1");
  assert.match(taskRows(env)[0].textContent, /goal v1/);
  assert.equal(env.elements.get("reviseParentGoalVersion").value, "1");
  assert.equal(env.elements.get("reviseExpectedTaskRev").value, "5");
  assert.equal(env.elements.get("reviseReason").value, "");
  const prefilledGoal = JSON.parse(env.elements.get("reviseGoal").value);
  assert.equal(prefilledGoal.digest, undefined);
  assert.equal(prefilledGoal.instructionRef, SAMPLE_GOAL.instructionRef);
  assert.match(
    env.elements.get("revisionHint").textContent,
    /phase WAITING_DECISION · goalVersion 1 · rev 5/
  );
  assert.match(
    env.elements.get("revisionHint").textContent,
    /CORRECTION approval approval-1 is pending/
  );

  await env.enableAutoRefresh();

  // User edits reason and goal; they must survive auto refresh while the
  // untouched rev field resyncs to the task's new revision.
  env.elements.get("reviseReason").value = "Keep user wording";
  prefilledGoal.instructionRef = "User edited instruction";
  env.elements.get("reviseGoal").value = JSON.stringify(prefilledGoal, null, 2);
  fixtures.tasks["task-1"] = taskDetail({
    phase: "WAITING_DECISION",
    rev: "6",
    goalVersion: "1",
    goal,
    approvals: [pendingApproval()],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("reviseExpectedTaskRev").value, "6");
  assert.equal(env.elements.get("reviseParentGoalVersion").value, "1");
  assert.equal(env.elements.get("reviseReason").value, "Keep user wording");
  assert.match(env.elements.get("reviseGoal").value, /User edited instruction/);
  assert.match(env.elements.get("revisionHint").textContent, /rev 6/);
  assert.doesNotMatch(
    env.elements.get("revisionHint").textContent,
    /differ from the current task/
  );

  // Editing the rev by hand is preserved and flagged as a mismatch.
  env.elements.get("reviseExpectedTaskRev").value = "99";
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("reviseExpectedTaskRev").value, "99");
  assert.match(
    env.elements.get("revisionHint").textContent,
    /differ from the current task/
  );

  // Reset discards edits and repopulates from the current task.
  await env.click("resetRevisionForm");
  assert.equal(env.elements.get("reviseExpectedTaskRev").value, "6");
  assert.equal(env.elements.get("reviseParentGoalVersion").value, "1");
  assert.equal(env.elements.get("reviseReason").value, "");
  const resetGoal = JSON.parse(env.elements.get("reviseGoal").value);
  assert.equal(resetGoal.instructionRef, SAMPLE_GOAL.instructionRef);
  assert.equal(resetGoal.digest, undefined);
  assert.match(env.logText(), /Revision form reset from the current task\./);

  // Leaving the revision phases hides the panel while keeping state badges.
  fixtures.tasks["task-1"] = taskDetail({
    phase: "CORRECTING",
    rev: "7",
    goalVersion: "1",
    goal,
    approvals: [
      pendingApproval({ state: "DECIDED", choice: "CORRECT", approvalRev: "2" }),
    ],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("goalRevisionCard").hidden, true);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase CORRECTING");
  assert.equal(env.elements.get("taskGoalVersionBadge").textContent, "goal v1");
});

test("REPLAN correction decision prefills and submits trusted P3 goal revision", async () => {
  const pending = pendingApproval();
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    goalVersion: "1",
    goal: { ...SAMPLE_GOAL },
    approvals: [pending],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": pending },
  };
  const state = revisionState([task]);
  state.decisionResponse = (approvalId, body) => {
    assert.equal(approvalId, "approval-1");
    assert.equal(body.choice, "REPLAN");
    const decided = {
      ...pending,
      state: "DECIDED",
      approvalRev: "2",
      actor: "actor:U7",
      choice: "REPLAN",
    };
    fixtures.approvals["approval-1"] = decided;
    fixtures.tasks["task-1"] = taskDetail({
      phase: "WAITING_DECISION",
      rev: "6",
      goalVersion: "1",
      goal: { ...SAMPLE_GOAL },
      approvals: [decided],
    });
    state.taskList[0] = fixtures.tasks["task-1"];
    return {
      decisionId: "approval-1:decision:1",
      approvalId: "approval-1",
      taskId: "task-1",
      choice: "REPLAN",
      taskRev: "6",
      taskPhase: "WAITING_DECISION",
      approvalRev: "2",
      approvalState: "DECIDED",
      commandId: "cmd-2",
    };
  };
  state.goalRevisionHandler = async ({ taskId, body }) => {
    assert.equal(taskId, "task-1");
    assert.equal(body.expectedTaskRev, "6");
    assert.equal(body.parentGoalVersion, "1");
    assert.equal(body.reason, "Replan requested via correction approval");
    const revised = taskDetail({
      phase: "QUEUED",
      rev: "7",
      goalVersion: "2",
      currentRunId: null,
      goal: body.goal,
      approvals: fixtures.tasks["task-1"].approvals,
    });
    fixtures.tasks["task-1"] = revised;
    state.taskList[0] = revised;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        goalVersion: "2",
        previousGoalVersion: "1",
        phase: "QUEUED",
        taskRev: "7",
        commandId: "cmd-3",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U7",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
      },
    },
  });
  await env.start();

  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  assert.equal(env.elements.get("goalRevisionCard").hidden, false);
  assert.equal(env.elements.get("reviseReason").value, "");
  const replanButton = buttonWithText(env.elements.get("approvalCard"), "REPLAN");
  assert.ok(replanButton);
  replanButton.click();
  await env.flush();

  assert.equal(env.elements.get("goalRevisionCard").hidden, false);
  assert.equal(env.elements.get("reviseParentGoalVersion").value, "1");
  assert.equal(env.elements.get("reviseExpectedTaskRev").value, "6");
  assert.equal(
    env.elements.get("reviseReason").value,
    "Replan requested via correction approval"
  );
  assert.match(
    env.elements.get("revisionHint").textContent,
    /Correction choice REPLAN was recorded/
  );
  assert.equal(env.elements.get("taskPendingBadge").textContent, "no pending approvals");

  const edited = JSON.parse(env.elements.get("reviseGoal").value);
  edited.instructionRef = "user-message:replan-goal";
  env.elements.get("reviseGoal").value = JSON.stringify(edited, null, 2);
  await env.click("reviseGoalButton");

  assert.equal(state.goalRevisionRequests.length, 1);
  const request = state.goalRevisionRequests[0];
  assert.equal(request.headers["X-Actor"], undefined);
  assert.equal(request.headers["X-Authenticated-Projects"], undefined);
  assert.match(
    request.headers["Idempotency-Key"],
    /^ui-goal:task-1:6:1:\d+:[0-9a-f]{8}$/
  );
  assert.equal(request.body.goal.instructionRef, "user-message:replan-goal");
  assert.equal(request.body.goal.digest, undefined);

  assert.equal(env.elements.get("goalRevisionCard").hidden, true);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
  assert.equal(env.elements.get("taskGoalVersionBadge").textContent, "goal v2");
  assert.equal(env.elements.get("taskNotice").hidden, false);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Goal revised to v2 \(task rev 7\)\. Phase QUEUED; new run command cmd-3 queued\./
  );
  assert.match(
    env.logText(),
    /Goal revised: goal v2 \(task rev 7\), phase QUEUED, command cmd-3\./
  );
  assert.match(env.elements.get("taskOutput").textContent, /"goalVersion": "2"/);
  assert.match(env.elements.get("taskOutput").textContent, /"phase": "QUEUED"/);
  const row = taskRows(env)[0];
  assert.match(row.textContent, /phase QUEUED/);
  assert.match(row.textContent, /goal v2/);
});

test("REQUEST_REVISION state prefills revision and retries with the same idempotency key", async () => {
  const decided = pendingApproval({
    state: "DECIDED",
    approvalRev: "2",
    actor: "actor:U7",
    choice: "REQUEST_REVISION",
  });
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    goalVersion: "1",
    goal: { ...SAMPLE_GOAL },
    approvals: [decided],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": decided },
  };
  const state = revisionState([task]);
  let attempts = 0;
  state.goalRevisionHandler = async ({ body }) => {
    attempts += 1;
    if (attempts === 1) throw new Error("simulated network failure");
    const revised = taskDetail({
      phase: "QUEUED",
      rev: "6",
      goalVersion: "2",
      currentRunId: null,
      goal: body.goal,
      approvals: [decided],
    });
    fixtures.tasks["task-1"] = revised;
    state.taskList[0] = revised;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        goalVersion: "2",
        previousGoalVersion: "1",
        phase: "QUEUED",
        taskRev: "6",
        commandId: "cmd-2",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  assert.equal(
    env.elements.get("reviseReason").value,
    "Revision requested via correction approval"
  );
  assert.match(
    env.elements.get("revisionHint").textContent,
    /Correction choice REQUEST_REVISION was recorded/
  );
  assert.equal(env.elements.get("reviseExpectedTaskRev").value, "5");
  const edited = JSON.parse(env.elements.get("reviseGoal").value);
  edited.instructionRef = "user-message:request-revision-goal";
  env.elements.get("reviseGoal").value = JSON.stringify(edited, null, 2);

  await env.click("reviseGoalButton");
  assert.equal(state.goalRevisionRequests.length, 1);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Goal revision failed: simulated network failure/
  );
  assert.equal(env.elements.get("goalRevisionCard").hidden, false);

  // Retry without changing the form reuses the same key and payload.
  await env.click("reviseGoalButton");
  assert.equal(state.goalRevisionRequests.length, 2);
  const [firstRequest, secondRequest] = state.goalRevisionRequests;
  assert.equal(
    firstRequest.headers["Idempotency-Key"],
    secondRequest.headers["Idempotency-Key"]
  );
  assert.equal(firstRequest.headers["X-Actor"], "actor:U7");
  assert.equal(firstRequest.headers["X-Authenticated-Projects"], undefined);
  assert.equal(secondRequest.headers["X-Actor"], "actor:U7");
  assert.deepEqual(firstRequest.body, secondRequest.body);
  assert.equal(env.elements.get("goalRevisionCard").hidden, true);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
  assert.equal(env.elements.get("taskGoalVersionBadge").textContent, "goal v2");
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Goal revised to v2 \(task rev 6\)/
  );
});

test("REV_CONFLICT refreshes the task and keeps the user's draft for retry", async () => {
  const goal = { ...SAMPLE_GOAL, digest: "sha256:old" };
  const task = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    goal,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  let attempts = 0;
  state.goalRevisionHandler = async ({ body }) => {
    attempts += 1;
    if (attempts === 1) {
      assert.equal(body.expectedTaskRev, "4");
      const bumped = taskDetail({
        phase: "HOLDING",
        rev: "5",
        goalVersion: "1",
        goal,
        approvals: [],
      });
      fixtures.tasks["task-1"] = bumped;
      state.taskList[0] = bumped;
      return {
        status: 409,
        data: { code: "REV_CONFLICT", message: "task revision changed" },
      };
    }
    assert.equal(body.expectedTaskRev, "5");
    const revised = taskDetail({
      phase: "QUEUED",
      rev: "6",
      goalVersion: "2",
      currentRunId: null,
      goal: body.goal,
      approvals: [],
    });
    fixtures.tasks["task-1"] = revised;
    state.taskList[0] = revised;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        goalVersion: "2",
        previousGoalVersion: "1",
        phase: "QUEUED",
        taskRev: "6",
        commandId: "cmd-2",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  env.elements.get("reviseReason").value = "Tighten scope";
  const edited = JSON.parse(env.elements.get("reviseGoal").value);
  edited.instructionRef = "user-message:conflict-goal";
  env.elements.get("reviseGoal").value = JSON.stringify(edited, null, 2);
  await env.click("reviseGoalButton");

  assert.equal(state.goalRevisionRequests.length, 1);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Conflict \(REV_CONFLICT\)/
  );
  assert.match(env.elements.get("taskNotice").textContent, /refreshed/);
  assert.equal(env.elements.get("goalRevisionCard").hidden, false);
  assert.equal(env.elements.get("reviseExpectedTaskRev").value, "5");
  assert.equal(env.elements.get("reviseParentGoalVersion").value, "1");
  assert.equal(env.elements.get("reviseReason").value, "Tighten scope");
  assert.match(env.elements.get("reviseGoal").value, /user-message:conflict-goal/);
  assert.match(env.elements.get("revisionHint").textContent, /rev 5/);

  await env.click("reviseGoalButton");
  assert.equal(state.goalRevisionRequests.length, 2);
  assert.equal(state.goalRevisionRequests[1].body.expectedTaskRev, "5");
  assert.equal(state.goalRevisionRequests[1].body.reason, "Tighten scope");
  assert.equal(env.elements.get("goalRevisionCard").hidden, true);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
  assert.match(env.elements.get("taskNotice").textContent, /Goal revised to v2/);
});

test("revision validation and GOAL_VERSION_CONFLICT errors are shown clearly", async () => {
  const task = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    goal: { ...SAMPLE_GOAL },
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  state.goalRevisionHandler = async () => ({
    status: 409,
    data: {
      code: "GOAL_VERSION_CONFLICT",
      message: "parent goal version is not the current version",
    },
  });
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  await env.click("reviseGoalButton");
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /A reason is required to revise the goal\./
  );

  env.elements.get("reviseReason").value = "Version mismatch";
  env.elements.get("reviseGoal").value = "{not json";
  await env.click("reviseGoalButton");
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.match(env.elements.get("taskNotice").textContent, /Goal JSON is invalid/);

  env.elements.get("reviseGoal").value = JSON.stringify(SAMPLE_GOAL, null, 2);
  await env.click("reviseGoalButton");
  assert.equal(state.goalRevisionRequests.length, 1);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /GOAL_VERSION_CONFLICT/
  );
  assert.match(
    env.elements.get("taskNotice").textContent,
    /parentGoalVersion is not the current goal version/
  );
  assert.match(env.elements.get("taskNotice").textContent, /reset the form/);
  assert.match(
    env.logText(),
    /Goal revision failed: Conflict \(GOAL_VERSION_CONFLICT\)/
  );
  assert.equal(env.elements.get("goalRevisionCard").hidden, false);
});

test("task control actions are phase-gated with clear stop vs cancel confirmation", async () => {
  const task = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  assert.equal(env.elements.get("taskControlCard").hidden, false);
  assert.match(
    env.elements.get("controlState").textContent,
    /^RUNNING — run run-1 \(epoch 1\)/
  );
  assert.equal(env.elements.get("requestStopButton").hidden, false);
  assert.equal(env.elements.get("cancelRunButton").hidden, false);
  assert.equal(env.elements.get("replanButton").hidden, true);
  assert.equal(
    env.elements.get("requestStopButton").textContent.trim(),
    "Request stop"
  );
  assert.equal(
    env.elements.get("cancelRunButton").textContent.trim(),
    "Cancel run"
  );
  assert.equal(env.elements.get("replanButton").textContent.trim(), "Replan");
  assert.match(
    env.elements.get("controlHint").textContent,
    /Request stop asks the node to stop the current turn; Cancel run requests cancellation of the active run/
  );
  assert.match(
    env.elements.get("controlHint").textContent,
    /never cancel immediately/
  );

  // The action opens an in-page confirmation; cancelling must not POST.
  await env.click("requestStopButton");
  assert.equal(state.controlRequests.length, 0);
  assert.equal(env.elements.get("controlConfirm").hidden, false);
  const confirmText = env.elements.get("controlConfirmText").textContent;
  assert.match(confirmText, /Request stop for task task-1\?/);
  assert.match(confirmText, /NOT confirmed yet/);
  assert.match(
    confirmText,
    /becomes CANCELLED only after the node returns an APPLIED control receipt/
  );
  assert.match(confirmText, /UNSUPPORTED/);
  assert.equal(
    env.elements.get("controlConfirmButton").textContent,
    "Confirm Request stop"
  );
  assert.match(
    env.elements.get("controlHint").textContent,
    /Confirmation required for Request stop; no command has been sent yet\./
  );
  await env.click("controlConfirmCancelButton");
  assert.equal(env.elements.get("controlConfirm").hidden, true);
  assert.equal(state.controlRequests.length, 0);
  assert.match(env.logText(), /Request stop not sent \(confirmation cancelled\)\./);

  // A pending confirmation is discarded when the task revision changes.
  await env.click("requestStopButton");
  assert.equal(env.elements.get("controlConfirm").hidden, false);
  await env.enableAutoRefresh();
  fixtures.tasks["task-1"] = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("controlConfirm").hidden, true);
  assert.equal(env.elements.get("replanButton").hidden, false);
  assert.equal(env.elements.get("requestStopButton").hidden, false);
  assert.match(
    env.elements.get("controlState").textContent,
    /^HOLDING — run run-1/
  );

  fixtures.tasks["task-1"] = taskDetail({
    phase: "AWAITING_ACCEPTANCE",
    rev: "5",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("requestStopButton").hidden, false);
  assert.equal(env.elements.get("cancelRunButton").hidden, false);
  assert.equal(env.elements.get("replanButton").hidden, true);

  fixtures.tasks["task-1"] = taskDetail({
    phase: "STOPPING",
    rev: "6",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({ commandId: "cmd-9" }),
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("taskControlCard").hidden, false);
  assert.match(
    env.elements.get("controlState").textContent,
    /^STOPPING — stop\/cancel was requested; waiting for the node to confirm/
  );
  assert.equal(env.elements.get("controlActions").hidden, true);
  assert.equal(env.elements.get("controlOutcome").hidden, false);
  assert.equal(env.elements.get("controlOutcome").dataset.commandId, "cmd-9");
  assert.equal(env.elements.get("controlOutcome").dataset.status, "PENDING");

  fixtures.tasks["task-1"] = taskDetail({
    phase: "BLOCKED",
    rev: "7",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: null,
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("taskControlCard").hidden, false);
  assert.match(
    env.elements.get("controlState").textContent,
    /^BLOCKED — the task cannot proceed/
  );
  assert.equal(env.elements.get("controlActions").hidden, true);
  assert.equal(env.elements.get("controlOutcome").hidden, true);
  assert.match(env.elements.get("taskPhaseBadge").textContent, /BLOCKED/);

  fixtures.tasks["task-1"] = taskDetail({
    phase: "CANCELLED",
    rev: "8",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({
      commandId: "cmd-9",
      status: "APPLIED",
      nativeReceipt: {
        receiptSeq: "1",
        status: "APPLIED",
        nativeRef: null,
        observedAt: "2026-12-22T09:00:01Z",
        reason: "native turn cancellation applied; lease released",
      },
    }),
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.match(env.elements.get("controlState").textContent, /^CANCELLED/);
  assert.equal(env.elements.get("controlOutcome").dataset.status, "APPLIED");
  assert.match(env.elements.get("controlOutcome").textContent, /Task is CANCELLED/);
  assert.equal(env.elements.get("controlActions").hidden, true);

  fixtures.tasks["task-1"] = taskDetail({
    phase: "QUEUED",
    rev: "9",
    goalVersion: "2",
    currentRunId: null,
    currentRunEpoch: null,
    latestControlCommand: null,
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("taskControlCard").hidden, true);
  assert.equal(env.elements.get("requestStopButton").hidden, true);
});

test("Request stop retries with the same key and only shows CANCELLED after node confirmation", async () => {
  const running = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": running }, approvals: {} };
  const state = revisionState([running]);
  let attempts = 0;
  state.controlHandler = async ({ taskId, body }) => {
    attempts += 1;
    assert.equal(taskId, "task-1");
    assert.equal(body.expectedTaskRev, "3");
    assert.equal(body.runId, "run-1");
    assert.equal(body.epoch, "1");
    assert.equal(body.kind, "REQUEST_STOP");
    assert.equal(body.reason, "web client: request stop");
    if (attempts === 1) throw new Error("simulated network failure");
    const stopping = taskDetail({
      phase: "STOPPING",
      rev: "4",
      goalVersion: "1",
      currentRunId: "run-1",
      currentRunEpoch: "1",
      latestControlCommand: controlCommand({
        commandId: "cmd-2",
        kind: "REQUEST_STOP",
        status: "PENDING",
      }),
      approvals: [],
    });
    fixtures.tasks["task-1"] = stopping;
    state.taskList[0] = stopping;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        commandId: "cmd-2",
        kind: "REQUEST_STOP",
        status: "PENDING",
        phase: "STOPPING",
        taskRev: "4",
        commandUrl: "/v1/commands/cmd-2",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  await env.click("requestStopButton");
  assert.equal(env.elements.get("controlConfirm").hidden, false);
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 1);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Request stop failed: simulated network failure/
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase RUNNING");

  await env.click("requestStopButton");
  assert.equal(env.elements.get("controlConfirm").hidden, false);
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 2);
  const [firstRequest, secondRequest] = state.controlRequests;
  assert.equal(
    firstRequest.headers["Idempotency-Key"],
    "ui-control:task-1:REQUEST_STOP:3:run-1:1"
  );
  assert.equal(
    secondRequest.headers["Idempotency-Key"],
    firstRequest.headers["Idempotency-Key"]
  );
  assert.deepEqual(firstRequest.body, secondRequest.body);
  assert.equal(firstRequest.headers["X-Actor"], "actor:U7");
  assert.equal(firstRequest.headers["X-Authenticated-Projects"], undefined);
  assert.equal(env.elements.get("controlConfirm").hidden, true);

  // 202 only queues the command: the UI must show STOPPING, not CANCELLED.
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase STOPPING");
  assert.match(
    env.elements.get("controlState").textContent,
    /^STOPPING — stop\/cancel was requested; waiting for the node to confirm\. The task is not cancelled yet\./
  );
  assert.equal(env.elements.get("controlOutcome").dataset.commandId, "cmd-2");
  assert.equal(env.elements.get("controlOutcome").dataset.status, "PENDING");
  assert.match(
    env.elements.get("controlOutcome").textContent,
    /Command cmd-2 \(Request stop\): PENDING — awaiting node confirmation\. Task is STOPPING; cancellation is not confirmed yet\./
  );
  assert.doesNotMatch(
    env.elements.get("controlOutcome").textContent,
    /Task is CANCELLED/
  );
  assert.doesNotMatch(env.elements.get("taskOutput").textContent, /"phase": "CANCELLED"/);
  assert.equal(env.elements.get("controlActions").hidden, true);
  assert.match(taskRows(env)[0].textContent, /phase STOPPING/);
  assert.match(
    env.logText(),
    /Request stop requested: command cmd-2 queued \(PENDING\); task is STOPPING — awaiting node confirmation, not cancelled yet\./
  );

  // Node claims the command; still waiting for a receipt.
  await env.enableAutoRefresh();
  const stoppingClaimed = taskDetail({
    phase: "STOPPING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({
      commandId: "cmd-2",
      kind: "REQUEST_STOP",
      status: "ACCEPTED",
      claimedBy: "N3",
    }),
    approvals: [],
  });
  fixtures.tasks["task-1"] = stoppingClaimed;
  state.taskList[0] = stoppingClaimed;
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("controlOutcome").dataset.status, "ACCEPTED");
  assert.match(
    env.elements.get("controlOutcome").textContent,
    /ACCEPTED — awaiting node confirmation\. Task is STOPPING; cancellation is not confirmed yet\./
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase STOPPING");

  // Node confirms with an APPLIED control receipt -> task refresh shows CANCELLED.
  const cancelled = taskDetail({
    phase: "CANCELLED",
    rev: "5",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({
      commandId: "cmd-2",
      kind: "REQUEST_STOP",
      status: "APPLIED",
      claimedBy: "N3",
      nativeReceipt: {
        receiptSeq: "1",
        status: "APPLIED",
        nativeRef: null,
        observedAt: "2026-12-22T09:00:01Z",
        reason: "native turn cancellation applied; lease released",
      },
    }),
    approvals: [],
  });
  fixtures.tasks["task-1"] = cancelled;
  state.taskList[0] = cancelled;
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase CANCELLED");
  assert.match(env.elements.get("controlState").textContent, /^CANCELLED — the node confirmed cancellation/);
  assert.equal(env.elements.get("controlOutcome").dataset.status, "APPLIED");
  assert.match(
    env.elements.get("controlOutcome").textContent,
    /Command cmd-2 \(Request stop\): APPLIED \(receipt APPLIED; reason: native turn cancellation applied; lease released\) — the node confirmed cancellation\. Task is CANCELLED\./
  );
  assert.equal(env.elements.get("controlActions").hidden, true);
  assert.match(taskRows(env)[0].textContent, /phase CANCELLED/);
});

test("UNSUPPORTED control receipt leaves the task STOPPING and offers retry stop/cancel", async () => {
  const running = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": running }, approvals: {} };
  const state = revisionState([running]);
  state.controlHandler = async ({ body }) => {
    assert.equal(body.kind, "CANCEL_RUN");
    assert.equal(body.reason, "web client: cancel run");
    const unsupported = taskDetail({
      phase: "STOPPING",
      rev: "4",
      goalVersion: "1",
      currentRunId: "run-1",
      currentRunEpoch: "1",
      latestControlCommand: controlCommand({
        commandId: "cmd-3",
        kind: "CANCEL_RUN",
        status: "UNSUPPORTED",
        claimedBy: "N3",
        nativeReceipt: {
          receiptSeq: "1",
          status: "UNSUPPORTED",
          nativeRef: null,
          observedAt: "2026-12-22T09:00:01Z",
          reason: "native turn cancellation is not supported",
        },
      }),
      approvals: [],
    });
    fixtures.tasks["task-1"] = unsupported;
    state.taskList[0] = unsupported;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        commandId: "cmd-3",
        kind: "CANCEL_RUN",
        status: "PENDING",
        phase: "STOPPING",
        taskRev: "4",
        commandUrl: "/v1/commands/cmd-3",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.click("cancelRunButton");

  assert.equal(state.controlRequests.length, 0);
  const confirmText = env.elements.get("controlConfirmText").textContent;
  assert.match(confirmText, /Cancel run for task task-1\?/);
  assert.match(confirmText, /NOT cancelled immediately/);
  assert.match(confirmText, /UNSUPPORTED/);
  assert.match(confirmText, /STOPPING/);
  assert.equal(
    env.elements.get("controlConfirmButton").textContent,
    "Confirm Cancel run"
  );
  await env.click("controlConfirmButton");

  assert.equal(state.controlRequests.length, 1);
  assert.equal(
    state.controlRequests[0].headers["Idempotency-Key"],
    "ui-control:task-1:CANCEL_RUN:3:run-1:1"
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase STOPPING");
  assert.match(
    env.elements.get("controlState").textContent,
    /^STOPPING — the node reported UNSUPPORTED; stop is unconfirmed and the task is not cancelled\./
  );
  const outcome = env.elements.get("controlOutcome");
  assert.equal(outcome.dataset.commandId, "cmd-3");
  assert.equal(outcome.dataset.status, "UNSUPPORTED");
  assert.equal(outcome.className, "alert warning");
  assert.match(
    outcome.textContent,
    /Command cmd-3 \(Cancel run\): UNSUPPORTED \(receipt UNSUPPORTED; reason: native turn cancellation is not supported\) — stop unconfirmed\/degraded\. Task remains STOPPING; cancellation is not confirmed\. Retry stop\/cancel is available below\./
  );
  assert.doesNotMatch(outcome.textContent, /Task is CANCELLED/);
  assert.equal(env.elements.get("controlActions").hidden, false);
  assert.equal(env.elements.get("requestStopButton").hidden, true);
  assert.equal(env.elements.get("cancelRunButton").hidden, true);
  assert.equal(env.elements.get("replanButton").hidden, true);
  assert.equal(env.elements.get("retryStopButton").hidden, false);
  assert.equal(env.elements.get("retryCancelButton").hidden, false);
  assert.equal(
    env.elements.get("retryCancelButton").className,
    "danger default-action"
  );
  assert.equal(env.elements.get("retryStopButton").className, "");
  assert.equal(env.elements.get("retryStopButton").disabled, false);
  assert.equal(env.elements.get("retryCancelButton").disabled, false);
  assert.match(taskRows(env)[0].textContent, /phase STOPPING/);
  assert.match(
    env.logText(),
    /Cancel run requested: command cmd-3 queued \(PENDING\); task is STOPPING — awaiting node confirmation, not cancelled yet\./
  );
  assert.match(
    env.elements.get("controlHint").textContent,
    /The latest control command cmd-3 \(Cancel run UNSUPPORTED\) was not confirmed\. Default retry: Retry cancel \(matching the latest degraded Cancel run command\)\./
  );
  assert.match(
    env.elements.get("controlHint").textContent,
    /A retry queues a new P4 stop\/cancel command for the same run and epoch, keeps the task in STOPPING/
  );
  assert.match(
    env.elements.get("controlHint").textContent,
    /Retry does not extend the node lease; if the lease has expired the node claim fails with LEASE_EXPIRED and there is no automatic retry\./
  );
});

test("degraded STOPPING retry defaults to the latest kind and allows choosing the other intent", async () => {
  const stopping = taskDetail({
    phase: "STOPPING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": stopping }, approvals: {} };
  const state = revisionState([stopping]);
  state.controlHandler = async ({ taskId, body }) => {
    assert.equal(taskId, "task-1");
    assert.equal(body.expectedTaskRev, "4");
    assert.equal(body.runId, "run-1");
    assert.equal(body.epoch, "1");
    assert.equal(body.kind, "CANCEL_RUN");
    assert.equal(body.reason, "web client: retry cancel run after UNSUPPORTED");
    const retried = taskDetail({
      phase: "STOPPING",
      rev: "5",
      goalVersion: "1",
      currentRunId: "run-1",
      currentRunEpoch: "1",
      latestControlCommand: controlCommand({
        commandId: "cmd-3",
        kind: "CANCEL_RUN",
        status: "PENDING",
        expectedPhase: "STOPPING",
      }),
      approvals: [],
    });
    fixtures.tasks["task-1"] = retried;
    state.taskList[0] = retried;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        commandId: "cmd-3",
        kind: "CANCEL_RUN",
        status: "PENDING",
        phase: "STOPPING",
        taskRev: "5",
        commandUrl: "/v1/commands/cmd-3",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  // STOPPING with no latest control detail: both retry choices are offered,
  // neither is marked as the default.
  assert.equal(env.elements.get("taskControlCard").hidden, false);
  assert.equal(env.elements.get("controlActions").hidden, false);
  assert.equal(env.elements.get("retryStopButton").hidden, false);
  assert.equal(env.elements.get("retryCancelButton").hidden, false);
  assert.equal(env.elements.get("retryStopButton").className, "");
  assert.equal(
    env.elements.get("retryCancelButton").className,
    "danger"
  );
  assert.match(
    env.elements.get("controlState").textContent,
    /^STOPPING — stop\/cancel was requested; waiting for the node to confirm\. The task is not cancelled yet\. Retry stop\/cancel is available below\./
  );
  assert.match(
    env.elements.get("controlHint").textContent,
    /no latest control command details are available; choose Retry stop or Retry cancel\./
  );

  // Latest degraded command is Request stop: Retry stop is the default, but
  // the user can still choose Retry cancel for their actual intent.
  await env.enableAutoRefresh();
  const degraded = taskDetail({
    phase: "STOPPING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({
      commandId: "cmd-2",
      kind: "REQUEST_STOP",
      status: "UNSUPPORTED",
      expectedPhase: "STOPPING",
      claimedBy: "N3",
      nativeReceipt: {
        receiptSeq: "1",
        status: "UNSUPPORTED",
        nativeRef: null,
        observedAt: "2026-12-22T09:00:01Z",
        reason: "native turn cancellation is not supported",
      },
    }),
    approvals: [],
  });
  fixtures.tasks["task-1"] = degraded;
  state.taskList[0] = degraded;
  await env.tickAutoRefresh();
  assert.equal(
    env.elements.get("retryStopButton").className,
    "primary default-action"
  );
  assert.equal(
    env.elements.get("retryCancelButton").className,
    "danger"
  );
  assert.match(
    env.elements.get("controlHint").textContent,
    /Default retry: Retry stop \(matching the latest degraded Request stop command\)\./
  );

  // The default action opens its own confirmation and can be cancelled.
  await env.click("retryStopButton");
  assert.equal(env.elements.get("controlConfirm").hidden, false);
  assert.match(
    env.elements.get("controlConfirmText").textContent,
    /Retry stop for task task-1\?/
  );
  assert.match(
    env.elements.get("controlConfirmText").textContent,
    /Latest control command cmd-2 \(Request stop\) is UNSUPPORTED\./
  );
  assert.equal(
    env.elements.get("controlConfirmButton").textContent,
    "Confirm Retry stop"
  );
  await env.click("controlConfirmCancelButton");
  assert.equal(state.controlRequests.length, 0);
  assert.match(env.logText(), /Retry stop not sent \(confirmation cancelled\)\./);

  await env.click("retryCancelButton");
  assert.equal(state.controlRequests.length, 0);
  const confirmText = env.elements.get("controlConfirmText").textContent;
  assert.match(confirmText, /Retry cancel for task task-1\?/);
  assert.match(
    confirmText,
    /Latest control command cmd-2 \(Request stop\) is UNSUPPORTED\./
  );
  assert.match(confirmText, /NOT cancelled immediately/);
  assert.match(confirmText, /may report UNSUPPORTED again/);
  assert.equal(
    env.elements.get("controlConfirmButton").textContent,
    "Confirm Retry cancel"
  );
  assert.match(
    env.elements.get("controlHint").textContent,
    /^Confirmation required for Retry cancel; no command has been sent yet\./
  );
  await env.click("controlConfirmCancelButton");
  assert.equal(state.controlRequests.length, 0);
  assert.match(env.logText(), /Retry cancel not sent \(confirmation cancelled\)\./);

  await env.click("retryCancelButton");
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 1);
  const request = state.controlRequests[0];
  assert.equal(
    request.headers["Idempotency-Key"],
    "ui-control-retry:task-1:CANCEL_RUN:4:run-1:1:cmd-2"
  );
  assert.equal(request.headers["X-Actor"], "actor:U7");
  assert.equal(request.headers["X-Authenticated-Projects"], undefined);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase STOPPING");
  const outcome = env.elements.get("controlOutcome");
  assert.equal(outcome.dataset.commandId, "cmd-3");
  assert.equal(outcome.dataset.status, "PENDING");
  assert.equal(outcome.dataset.retryQueued, "true");
  assert.match(
    outcome.textContent,
    /^Retry queued — Command cmd-3 \(Cancel run\): PENDING — awaiting node confirmation\. Task is STOPPING; cancellation is not confirmed yet\./
  );
  assert.doesNotMatch(outcome.textContent, /Task is CANCELLED/);
  assert.equal(env.elements.get("controlActions").hidden, true);
  assert.equal(env.elements.get("retryStopButton").hidden, true);
  assert.equal(env.elements.get("retryCancelButton").hidden, true);
  assert.match(
    env.elements.get("controlHint").textContent,
    /Waiting for the node to confirm control command cmd-3 \(Cancel run PENDING\)\. Retry is disabled until the control ends in a degraded terminal receipt/
  );
  assert.match(
    env.logText(),
    /Retry cancel queued: command cmd-3 \(PENDING\); task remains STOPPING — awaiting node confirmation, not cancelled yet\./
  );
});

test("Retry cancel replays the same key after a transient failure and gets a new key after another degraded receipt", async () => {
  const stopping = taskDetail({
    phase: "STOPPING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({
      commandId: "cmd-3",
      kind: "CANCEL_RUN",
      status: "UNSUPPORTED",
      expectedPhase: "STOPPING",
      claimedBy: "N3",
      nativeReceipt: {
        receiptSeq: "1",
        status: "UNSUPPORTED",
        nativeRef: null,
        observedAt: "2026-12-22T09:00:01Z",
        reason: "native turn cancellation is not supported",
      },
    }),
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": stopping }, approvals: {} };
  const state = revisionState([stopping]);
  let attempts = 0;
  state.controlHandler = async ({ body }) => {
    attempts += 1;
    assert.equal(body.runId, "run-1");
    assert.equal(body.epoch, "1");
    assert.equal(body.kind, "CANCEL_RUN");
    if (attempts === 1) {
      assert.equal(body.expectedTaskRev, "4");
      assert.equal(body.reason, "web client: retry cancel run after UNSUPPORTED");
      throw new Error("simulated network failure");
    }
    if (attempts === 2) {
      assert.equal(body.expectedTaskRev, "4");
      assert.equal(body.reason, "web client: retry cancel run after UNSUPPORTED");
      const retried = taskDetail({
        phase: "STOPPING",
        rev: "5",
        goalVersion: "1",
        currentRunId: "run-1",
        currentRunEpoch: "1",
        latestControlCommand: controlCommand({
          commandId: "cmd-4",
          kind: "CANCEL_RUN",
          status: "PENDING",
          expectedPhase: "STOPPING",
        }),
        approvals: [],
      });
      fixtures.tasks["task-1"] = retried;
      state.taskList[0] = retried;
      return {
        status: 202,
        data: {
          taskId: "task-1",
          commandId: "cmd-4",
          kind: "CANCEL_RUN",
          status: "PENDING",
          phase: "STOPPING",
          taskRev: "5",
          commandUrl: "/v1/commands/cmd-4",
        },
      };
    }
    assert.equal(attempts, 3);
    assert.equal(body.expectedTaskRev, "5");
    assert.equal(body.reason, "web client: retry cancel run after REJECTED");
    const retriedAgain = taskDetail({
      phase: "STOPPING",
      rev: "6",
      goalVersion: "1",
      currentRunId: "run-1",
      currentRunEpoch: "1",
      latestControlCommand: controlCommand({
        commandId: "cmd-5",
        kind: "CANCEL_RUN",
        status: "PENDING",
        expectedPhase: "STOPPING",
      }),
      approvals: [],
    });
    fixtures.tasks["task-1"] = retriedAgain;
    state.taskList[0] = retriedAgain;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        commandId: "cmd-5",
        kind: "CANCEL_RUN",
        status: "PENDING",
        phase: "STOPPING",
        taskRev: "6",
        commandUrl: "/v1/commands/cmd-5",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  await env.click("retryCancelButton");
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 1);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Retry cancel failed: simulated network failure/
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase STOPPING");
  assert.equal(env.elements.get("retryCancelButton").hidden, false);

  await env.click("retryCancelButton");
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 2);
  assert.equal(
    state.controlRequests[0].headers["Idempotency-Key"],
    "ui-control-retry:task-1:CANCEL_RUN:4:run-1:1:cmd-3"
  );
  assert.equal(
    state.controlRequests[1].headers["Idempotency-Key"],
    state.controlRequests[0].headers["Idempotency-Key"]
  );
  assert.deepEqual(
    state.controlRequests[0].body,
    state.controlRequests[1].body
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase STOPPING");
  assert.equal(env.elements.get("controlOutcome").dataset.commandId, "cmd-4");
  assert.equal(env.elements.get("controlOutcome").dataset.retryQueued, "true");
  assert.match(
    env.elements.get("controlOutcome").textContent,
    /^Retry queued — Command cmd-4 \(Cancel run\): PENDING/
  );
  assert.equal(env.elements.get("controlActions").hidden, true);

  // Node returns another degraded receipt: a new attempt must use a new key.
  await env.enableAutoRefresh();
  const rejectedAgain = taskDetail({
    phase: "STOPPING",
    rev: "5",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({
      commandId: "cmd-4",
      kind: "CANCEL_RUN",
      status: "REJECTED",
      expectedPhase: "STOPPING",
      claimedBy: "N3",
      nativeReceipt: {
        receiptSeq: "1",
        status: "REJECTED",
        nativeRef: null,
        observedAt: "2026-12-22T09:00:02Z",
        reason: "native turn cancellation rejected",
      },
    }),
    approvals: [],
  });
  fixtures.tasks["task-1"] = rejectedAgain;
  state.taskList[0] = rejectedAgain;
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("retryCancelButton").hidden, false);
  assert.match(
    env.elements.get("controlHint").textContent,
    /The latest control command cmd-4 \(Cancel run REJECTED\) was not confirmed\. Default retry: Retry cancel/
  );
  await env.click("retryCancelButton");
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 3);
  assert.equal(
    state.controlRequests[2].headers["Idempotency-Key"],
    "ui-control-retry:task-1:CANCEL_RUN:5:run-1:1:cmd-4"
  );
  assert.notEqual(
    state.controlRequests[2].headers["Idempotency-Key"],
    state.controlRequests[0].headers["Idempotency-Key"]
  );
  assert.equal(env.elements.get("controlOutcome").dataset.commandId, "cmd-5");
  assert.equal(env.elements.get("controlOutcome").dataset.retryQueued, "true");
  assert.match(
    env.logText(),
    /Retry cancel queued: command cmd-5 \(PENDING\); task remains STOPPING — awaiting node confirmation, not cancelled yet\./
  );

  // Only the APPLIED control receipt on task refresh confirms CANCELLED.
  const cancelled = taskDetail({
    phase: "CANCELLED",
    rev: "7",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({
      commandId: "cmd-5",
      kind: "CANCEL_RUN",
      status: "APPLIED",
      expectedPhase: "STOPPING",
      claimedBy: "N3",
      nativeReceipt: {
        receiptSeq: "1",
        status: "APPLIED",
        nativeRef: null,
        observedAt: "2026-12-22T09:00:03Z",
        reason: "native turn cancellation applied; lease released",
      },
    }),
    approvals: [],
  });
  fixtures.tasks["task-1"] = cancelled;
  state.taskList[0] = cancelled;
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase CANCELLED");
  assert.match(env.elements.get("controlState").textContent, /^CANCELLED — the node confirmed cancellation/);
  assert.match(
    env.elements.get("controlOutcome").textContent,
    /^Retry queued — Command cmd-5 \(Cancel run\): APPLIED \(receipt APPLIED; reason: native turn cancellation applied; lease released\) — the node confirmed cancellation\. Task is CANCELLED\./
  );
  assert.equal(env.elements.get("controlActions").hidden, true);
  assert.equal(env.elements.get("retryCancelButton").hidden, true);
  assert.match(taskRows(env)[0].textContent, /phase CANCELLED/);
});

test("retry conflicts refresh the task: CONTROL_IN_PROGRESS and CONTROL_NOT_RETRYABLE disable retry", async () => {
  const stopping = taskDetail({
    phase: "STOPPING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({
      commandId: "cmd-2",
      kind: "CANCEL_RUN",
      status: "UNSUPPORTED",
      expectedPhase: "STOPPING",
      claimedBy: "N3",
      nativeReceipt: {
        receiptSeq: "1",
        status: "UNSUPPORTED",
        nativeRef: null,
        observedAt: "2026-12-22T09:00:01Z",
        reason: "native turn cancellation is not supported",
      },
    }),
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": stopping }, approvals: {} };
  const state = revisionState([stopping]);
  let attempts = 0;
  state.controlHandler = async () => {
    attempts += 1;
    if (attempts === 1) {
      const inProgress = taskDetail({
        phase: "STOPPING",
        rev: "4",
        goalVersion: "1",
        currentRunId: "run-1",
        currentRunEpoch: "1",
        latestControlCommand: controlCommand({
          commandId: "cmd-3",
          kind: "CANCEL_RUN",
          status: "PENDING",
          expectedPhase: "STOPPING",
        }),
        approvals: [],
      });
      fixtures.tasks["task-1"] = inProgress;
      state.taskList[0] = inProgress;
      return {
        status: 409,
        data: {
          code: "CONTROL_IN_PROGRESS",
          message: "control command cmd-3 is already PENDING",
        },
      };
    }
    const notRetryable = taskDetail({
      phase: "STOPPING",
      rev: "5",
      goalVersion: "1",
      currentRunId: "run-1",
      currentRunEpoch: "1",
      latestControlCommand: controlCommand({
        commandId: "cmd-4",
        kind: "CANCEL_RUN",
        status: "APPLIED",
        expectedPhase: "STOPPING",
        claimedBy: "N3",
        nativeReceipt: {
          receiptSeq: "1",
          status: "APPLIED",
          nativeRef: null,
          observedAt: "2026-12-22T09:00:02Z",
          reason: "native turn cancellation applied; lease released",
        },
      }),
      approvals: [],
    });
    fixtures.tasks["task-1"] = notRetryable;
    state.taskList[0] = notRetryable;
    return {
      status: 409,
      data: {
        code: "CONTROL_NOT_RETRYABLE",
        message: "latest control command cmd-4 is APPLIED and cannot be retried",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  // Another actor queues a command between opening the confirmation and POST.
  await env.click("retryCancelButton");
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 1);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Control already in progress \(CONTROL_IN_PROGRESS\): another control command is PENDING\/ACCEPTED\. The task has been refreshed; wait for the node receipt\./
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase STOPPING");
  assert.equal(env.elements.get("controlOutcome").dataset.commandId, "cmd-3");
  assert.equal(env.elements.get("controlOutcome").dataset.status, "PENDING");
  assert.equal(env.elements.get("controlActions").hidden, true);
  assert.equal(env.elements.get("retryCancelButton").hidden, true);
  assert.match(
    env.elements.get("controlHint").textContent,
    /Waiting for the node to confirm control command cmd-3 \(Cancel run PENDING\)\. Retry is disabled/
  );

  // Another degraded receipt makes retry available again; a manual APPLIED
  // STOPPING state is not retryable and the race error refreshes to it.
  await env.enableAutoRefresh();
  const degradedAgain = taskDetail({
    phase: "STOPPING",
    rev: "5",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({
      commandId: "cmd-4",
      kind: "CANCEL_RUN",
      status: "UNSUPPORTED",
      expectedPhase: "STOPPING",
      claimedBy: "N3",
      nativeReceipt: {
        receiptSeq: "1",
        status: "UNSUPPORTED",
        nativeRef: null,
        observedAt: "2026-12-22T09:00:02Z",
        reason: "native turn cancellation is not supported",
      },
    }),
    approvals: [],
  });
  fixtures.tasks["task-1"] = degradedAgain;
  state.taskList[0] = degradedAgain;
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("retryCancelButton").hidden, false);
  await env.click("retryCancelButton");
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 2);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Control not retryable \(CONTROL_NOT_RETRYABLE\): the latest control command is not in a degraded terminal state\. The task has been refreshed\./
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase STOPPING");
  assert.equal(env.elements.get("controlOutcome").dataset.commandId, "cmd-4");
  assert.equal(env.elements.get("controlOutcome").dataset.status, "APPLIED");
  assert.equal(env.elements.get("controlActions").hidden, true);
  assert.equal(env.elements.get("retryCancelButton").hidden, true);
  assert.match(
    env.elements.get("controlHint").textContent,
    /no retry is available while the latest control command is not in a degraded terminal state/
  );
  assert.doesNotMatch(env.elements.get("controlOutcome").textContent, /Task is CANCELLED/);
  assert.match(env.logText(), /Control Retry cancel failed: .*CONTROL_NOT_RETRYABLE/);
});

test("Replan queues P4, keeps WAITING_DECISION, supersedes approvals and preserves the P3 draft", async () => {
  const pending = pendingApproval();
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: null,
    goal: { ...SAMPLE_GOAL },
    approvals: [pending],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": pending },
  };
  const state = revisionState([task]);
  state.controlHandler = async ({ body }) => {
    assert.equal(body.expectedTaskRev, "5");
    assert.equal(body.runId, "run-1");
    assert.equal(body.epoch, "1");
    assert.equal(body.kind, "REQUEST_REPLAN");
    assert.equal(body.reason, "web client: replan");
    const superseded = pendingApproval({
      state: "SUPERSEDED",
      approvalRev: "2",
      executable: false,
    });
    const replanned = taskDetail({
      phase: "WAITING_DECISION",
      rev: "6",
      goalVersion: "1",
      currentRunId: "run-1",
      currentRunEpoch: "1",
      goal: { ...SAMPLE_GOAL },
      approvals: [superseded],
      latestControlCommand: controlCommand({
        commandId: "cmd-4",
        kind: "REQUEST_REPLAN",
        status: "PENDING",
        expectedPhase: "WAITING_DECISION",
      }),
    });
    fixtures.tasks["task-1"] = replanned;
    fixtures.approvals["approval-1"] = superseded;
    state.taskList[0] = replanned;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        commandId: "cmd-4",
        kind: "REQUEST_REPLAN",
        status: "PENDING",
        phase: "WAITING_DECISION",
        taskRev: "6",
        commandUrl: "/v1/commands/cmd-4",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U7",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
      },
    },
  });
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  // User has an edited P3 draft before issuing P4 Replan.
  env.elements.get("reviseReason").value = "Keep my revision draft";
  const draft = JSON.parse(env.elements.get("reviseGoal").value);
  draft.instructionRef = "user-message:draft-goal";
  env.elements.get("reviseGoal").value = JSON.stringify(draft, null, 2);
  await env.enableAutoRefresh();

  await env.click("replanButton");
  assert.equal(state.controlRequests.length, 0);
  const confirmText = env.elements.get("controlConfirmText").textContent;
  assert.match(confirmText, /Request replan for task task-1\?/);
  assert.match(confirmText, /pending approvals are superseded/);
  assert.match(confirmText, /Revise the goal \(P3\) afterwards/);
  assert.equal(
    env.elements.get("controlConfirmButton").textContent,
    "Confirm Replan"
  );
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 1);
  const request = state.controlRequests[0];
  assert.equal(
    request.headers["Idempotency-Key"],
    "ui-control:task-1:REQUEST_REPLAN:5:run-1:1"
  );
  assert.equal(request.headers["X-Actor"], undefined);
  assert.equal(request.headers["X-Authenticated-Projects"], undefined);
  assert.equal(env.elements.get("controlConfirm").hidden, true);

  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase WAITING_DECISION");
  assert.match(
    env.elements.get("controlState").textContent,
    /^WAITING_DECISION — replan command queued; waiting for the node to confirm\. Pending approvals were superseded\./
  );
  assert.equal(env.elements.get("controlOutcome").dataset.commandId, "cmd-4");
  assert.equal(env.elements.get("controlOutcome").dataset.status, "PENDING");
  assert.match(
    env.elements.get("controlOutcome").textContent,
    /Command cmd-4 \(Replan\): PENDING — awaiting node confirmation\. Task remains WAITING_DECISION; pending approvals were superseded\./
  );
  assert.equal(env.elements.get("controlActions").hidden, false);
  assert.equal(env.elements.get("requestStopButton").disabled, true);
  assert.equal(env.elements.get("cancelRunButton").disabled, true);
  assert.equal(env.elements.get("replanButton").disabled, true);
  assert.match(
    env.elements.get("controlHint").textContent,
    /Control command cmd-4 \(Replan PENDING\) is already in progress/
  );
  assert.equal(env.elements.get("approvalAlert").hidden, true);
  assert.equal(env.elements.get("taskPendingBadge").textContent, "no pending approvals");
  assert.match(env.elements.get("taskApprovals").textContent, /SUPERSEDED/);

  // The P3 revision draft is preserved and the untouched expected rev resynced.
  assert.equal(env.elements.get("goalRevisionCard").hidden, false);
  assert.equal(env.elements.get("reviseExpectedTaskRev").value, "6");
  assert.equal(env.elements.get("reviseParentGoalVersion").value, "1");
  assert.equal(env.elements.get("reviseReason").value, "Keep my revision draft");
  assert.match(env.elements.get("reviseGoal").value, /user-message:draft-goal/);
  assert.match(
    env.logText(),
    /Replan requested: command cmd-4 queued \(PENDING\); task remains WAITING_DECISION — revise the goal \(P3\) to queue a new run\./
  );

  // Node receipt APPLIED: task stays WAITING_DECISION, controls re-enable.
  const applied = taskDetail({
    phase: "WAITING_DECISION",
    rev: "6",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    goal: { ...SAMPLE_GOAL },
    approvals: [
      pendingApproval({
        state: "SUPERSEDED",
        approvalRev: "2",
        executable: false,
      }),
    ],
    latestControlCommand: controlCommand({
      commandId: "cmd-4",
      kind: "REQUEST_REPLAN",
      status: "APPLIED",
      expectedPhase: "WAITING_DECISION",
      claimedBy: "N3",
      nativeReceipt: {
        receiptSeq: "1",
        status: "APPLIED",
        nativeRef: null,
        observedAt: "2026-12-22T09:00:02Z",
        reason: "replan command processed",
      },
    }),
  });
  fixtures.tasks["task-1"] = applied;
  state.taskList[0] = applied;
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase WAITING_DECISION");
  assert.match(
    env.elements.get("controlState").textContent,
    /^WAITING_DECISION — replan command APPLIED; revise the goal \(P3\) to queue a new run\./
  );
  assert.equal(env.elements.get("controlOutcome").dataset.status, "APPLIED");
  assert.match(
    env.elements.get("controlOutcome").textContent,
    /Command cmd-4 \(Replan\): APPLIED \(receipt APPLIED; reason: replan command processed\) — the node processed the replan request\. Task remains WAITING_DECISION; revise the goal \(P3\) to queue a new run\./
  );
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("replanButton").disabled, false);
  assert.equal(env.elements.get("reviseReason").value, "Keep my revision draft");
  assert.match(env.elements.get("reviseGoal").value, /user-message:draft-goal/);
  assert.equal(env.elements.get("reviseExpectedTaskRev").value, "6");
});

test("control errors refresh the task and Blocked is shown clearly", async () => {
  const running = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": running }, approvals: {} };
  const state = revisionState([running]);
  let attempts = 0;
  state.controlHandler = async () => {
    attempts += 1;
    if (attempts === 1) {
      const bumped = taskDetail({
        phase: "RUNNING",
        rev: "4",
        goalVersion: "1",
        currentRunId: "run-1",
        currentRunEpoch: "1",
        approvals: [],
      });
      fixtures.tasks["task-1"] = bumped;
      state.taskList[0] = bumped;
      return {
        status: 409,
        data: { code: "REV_CONFLICT", message: "task revision changed" },
      };
    }
    if (attempts === 2) {
      return {
        status: 403,
        data: {
          code: "FORBIDDEN",
          message: "task is owned by another subject",
        },
      };
    }
    const blocked = taskDetail({
      phase: "BLOCKED",
      rev: "5",
      goalVersion: "1",
      currentRunId: "run-1",
      currentRunEpoch: "1",
      latestControlCommand: null,
      approvals: [],
    });
    fixtures.tasks["task-1"] = blocked;
    state.taskList[0] = blocked;
    return {
      status: 409,
      data: {
        code: "INVALID_TASK_STATE",
        message: "illegal task transition: BLOCKED -> STOPPING",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  await env.click("cancelRunButton");
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 1);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Conflict \(REV_CONFLICT\): the task revision changed\. The task has been refreshed/
  );
  assert.match(env.elements.get("taskOutput").textContent, /"rev": "4"/);
  assert.equal(env.elements.get("cancelRunButton").disabled, false);

  await env.click("cancelRunButton");
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 2);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Not authorized for task control \(FORBIDDEN\)/
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase RUNNING");
  assert.equal(env.elements.get("cancelRunButton").disabled, false);

  await env.click("cancelRunButton");
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 3);
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Control action is not allowed in the current task phase \(INVALID_TASK_STATE\)/
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase BLOCKED");
  assert.match(
    env.elements.get("controlState").textContent,
    /^BLOCKED — the task cannot proceed/
  );
  assert.equal(env.elements.get("controlActions").hidden, true);
  assert.equal(env.elements.get("controlOutcome").hidden, true);
  assert.match(env.logText(), /Control Cancel run failed: .*INVALID_TASK_STATE/);
});

test("run epoch falls back to task events when currentRunEpoch is absent", async () => {
  const running = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: null,
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": running }, approvals: {} };
  const state = revisionState([running]);
  state.events = [
    { kind: "CommandAccepted", runId: "run-1", epoch: "7", seq: "4" },
  ];
  state.controlHandler = async ({ body }) => {
    assert.equal(body.epoch, "7");
    const stopping = taskDetail({
      phase: "STOPPING",
      rev: "4",
      goalVersion: "1",
      currentRunId: "run-1",
      currentRunEpoch: "7",
      latestControlCommand: controlCommand({
        commandId: "cmd-5",
        epoch: "7",
        status: "PENDING",
      }),
      approvals: [],
    });
    fixtures.tasks["task-1"] = stopping;
    state.taskList[0] = stopping;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        commandId: "cmd-5",
        kind: "REQUEST_STOP",
        status: "PENDING",
        phase: "STOPPING",
        taskRev: "4",
        commandUrl: "/v1/commands/cmd-5",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  assert.equal(state.eventFetches, 1);
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.match(
    env.elements.get("controlState").textContent,
    /^RUNNING — run run-1 \(epoch 7\)/
  );
  await env.click("requestStopButton");
  assert.equal(env.elements.get("controlConfirm").hidden, false);
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 1);
  assert.equal(
    state.controlRequests[0].headers["Idempotency-Key"],
    "ui-control:task-1:REQUEST_STOP:3:run-1:7"
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase STOPPING");
});

test("context audit loads Q6 newest-first summaries without raw manifest refs", async () => {
  const task = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  const oldest = contextManifestRecord({
    manifestId: "manifest-1",
    taskId: "task-1",
    runId: "run-1",
    commandId: "cmd-1",
    goalVersion: "1",
    p0Digest: "sha256:p0-one",
    manifestDigest: "sha256:manifest-one",
    createdAt: "2026-12-23T04:00:00Z",
    manifest: {
      goalVersion: "1",
      planRef: "S1",
      p0Digest: "sha256:p0-one",
      includedEvidence: [
        { kind: "GOAL", ref: "goal:0" },
        { kind: "CONSTRAINT", ref: "constraint:0", digest: "sha256:c0" },
        { kind: "EVIDENCE", ref: "evidence:0", digest: "sha256:e0" },
      ],
      omittedEntries: [{ ref: "cookie:session", reason: "UNSAFE" }],
      summarySources: [{ ref: "summary:0", digest: "sha256:s0" }],
      renderer: { name: "context-renderer", version: "1.0.0" },
      tokenEstimate: { method: "heuristic", value: 128 },
      createdAt: "2026-12-23T04:00:00Z",
    },
  });
  const newest = contextManifestRecord({
    manifestId: "manifest-2",
    taskId: "task-1",
    runId: "run-2",
    commandId: null,
    goalVersion: "2",
    p0Digest: "sha256:p0-two",
    manifestDigest: "sha256:manifest-two",
    createdAt: "2026-12-23T04:05:00Z",
    manifest: {
      goalVersion: "2",
      planRef: "S2",
      p0Digest: "sha256:p0-two",
      includedEvidence: [
        { kind: "GOAL", ref: "goal:1" },
        { kind: "HISTORY", ref: "history:1" },
        { kind: "POLICY", ref: "policy:1" },
      ],
      omittedEntries: [],
      summarySources: [{ ref: "summary:1" }, { ref: "summary:2" }],
      renderer: { name: "context-renderer", version: "2.0.0" },
      tokenEstimate: { method: "heuristic", value: 256 },
      createdAt: "2026-12-23T04:05:00Z",
    },
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  state.contextManifests = [oldest, newest];
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(30);

  assert.equal(env.elements.get("contextAuditCard").hidden, false);
  assert.equal(state.contextManifestRequests.length, 1);
  const request = state.contextManifestRequests[0];
  assert.equal(request.taskId, "task-1");
  assert.equal(request.limit, "100");
  assert.equal(request.afterCursor, null);
  assert.equal(request.runId, null);
  assert.equal(request.headers["X-Actor"], "actor:U7");
  assert.equal(request.headers["X-Authenticated-Projects"], undefined);

  const meta = env.elements.get("contextAuditMeta").textContent;
  assert.match(meta, /^2 manifest records · newest first/);
  assert.equal(env.elements.get("contextAuditAlert").hidden, true);
  assert.equal(env.elements.get("contextAuditBounded").hidden, true);
  assert.equal(env.elements.get("loadMoreContextAuditButton").hidden, true);

  // Newest-first even though Q6 returns insertion order (oldest first).
  const rows = contextManifestRows(env);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].dataset.manifestId, "manifest-2");
  assert.equal(rows[1].dataset.manifestId, "manifest-1");
  assert.equal(rows[0].dataset.goalVersion, "2");
  assert.equal(rows[0].dataset.runId, "run-2");
  assert.equal(rows[0].dataset.commandId, "");
  assert.equal(rows[0].dataset.p0Digest, "sha256:p0-two");
  assert.equal(rows[0].dataset.manifestDigest, "sha256:manifest-two");
  assert.equal(rows[0].dataset.tokenEstimate, "256 tokens (heuristic)");
  assert.equal(rows[0].dataset.renderer, "context-renderer 2.0.0");
  assert.equal(rows[0].dataset.includedCount, "3");
  assert.equal(rows[0].dataset.omittedCount, "0");
  assert.equal(rows[0].dataset.summarySourcesCount, "2");
  assert.equal(rows[0].dataset.createdAt, "2026-12-23T04:05:00Z");
  assert.match(rows[0].textContent, /manifest-2 · goal v2/);
  assert.match(rows[0].textContent, /Included 3|included 3/);
  assert.match(
    rows[0].textContent,
    /included 3 \(GOAL 1, HISTORY 1, POLICY 1\) · omitted 0 · summary sources 2/
  );
  assert.match(rows[0].textContent, /256 tokens \(heuristic\)/);
  assert.match(rows[0].textContent, /context-renderer 2\.0\.0/);
  assert.match(rows[0].textContent, /2026-12-23T04:05:00Z/);
  assert.match(rows[0].textContent, /Command\s+—/);

  assert.match(rows[1].textContent, /manifest-1 · goal v1/);
  assert.match(
    rows[1].textContent,
    /included 3 \(GOAL 1, CONSTRAINT 1, EVIDENCE 1\) · omitted 1 · summary sources 1/
  );
  assert.match(rows[1].textContent, /128 tokens \(heuristic\)/);
  assert.match(rows[1].textContent, /cmd-1/);
  assert.match(rows[1].textContent, /2026-12-23T04:00:00Z/);

  // Raw evidence/summary refs, omitted refs and secret-looking content must
  // never reach the DOM; only counts/summary metadata are rendered.
  const cardText = env.elements.get("contextAuditCard").textContent;
  for (const raw of [
    "goal:0",
    "goal:1",
    "constraint:0",
    "evidence:0",
    "history:1",
    "policy:1",
    "summary:0",
    "summary:1",
    "summary:2",
    "cookie:session",
    "Bearer",
    "includedEvidence",
    "omittedEntries",
  ]) {
    assert.equal(cardText.includes(raw), false, `raw content leaked: ${raw}`);
  }
  assert.equal(buttonsIn(env.elements.get("contextAuditList")).length, 0);
  assert.equal(env.elements.get("taskOutput").hidden, false);
  assert.match(env.elements.get("taskOutput").textContent, /"taskId": "task-1"/);
  assert.equal(env.elements.get("taskNotice").hidden, true);
  assert.equal(env.elements.get("taskControlCard").hidden, false);
});

test("context audit follows Q6 pages, bounds auto-fetch, and Load more fetches newer pages", async () => {
  const task = taskDetail({
    phase: "RUNNING",
    rev: "3",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  state.contextManifestHandler = async ({ query }) => {
    assert.equal(query.get("limit"), "100");
    assert.equal(query.get("runId"), null);
    const cursor = query.get("afterCursor");
    const page = cursor ? Number(cursor) + 1 : 1;
    return {
      data: {
        items: [
          contextManifestRecord({
            manifestId: `manifest-${page}`,
            runId: `run-${page}`,
            goalVersion: String(page),
            manifest: { goalVersion: String(page) },
          }),
        ],
        nextCursor: String(page),
        hasMore: page < 6,
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(80);

  // Auto-fetch stops at the bounded 5-page view; page 6 is left for Load more.
  assert.equal(state.contextManifestRequests.length, 5);
  assert.deepEqual(
    state.contextManifestRequests.map((request) => request.afterCursor),
    [null, "1", "2", "3", "4"]
  );
  let rows = contextManifestRows(env);
  assert.equal(rows.length, 5);
  assert.equal(rows[0].dataset.manifestId, "manifest-5");
  assert.equal(rows[4].dataset.manifestId, "manifest-1");
  assert.match(
    env.elements.get("contextAuditMeta").textContent,
    /^5 manifest records · newest first/
  );
  const bounded = env.elements.get("contextAuditBounded");
  assert.equal(bounded.hidden, false);
  assert.match(
    bounded.textContent,
    /^Bounded audit view: loaded 5 record\(s\) from 5 oldest-first page\(s\) × 100; more records exist beyond the fetched pages\. Load more to fetch newer pages\./
  );
  assert.equal(env.elements.get("loadMoreContextAuditButton").hidden, false);

  await env.click("loadMoreContextAuditButton");
  await env.flush(40);
  assert.equal(state.contextManifestRequests.length, 6);
  assert.equal(state.contextManifestRequests[5].afterCursor, "5");
  rows = contextManifestRows(env);
  assert.equal(rows.length, 6);
  assert.equal(rows[0].dataset.manifestId, "manifest-6");
  assert.equal(rows[5].dataset.manifestId, "manifest-1");
  assert.equal(env.elements.get("contextAuditBounded").hidden, true);
  assert.equal(env.elements.get("loadMoreContextAuditButton").hidden, true);
  assert.match(
    env.elements.get("contextAuditMeta").textContent,
    /^6 manifest records · newest first/
  );
  assert.match(
    env.logText(),
    /Loaded 6 context manifest record\(s\) for task-1\./
  );

  // A non-advancing cursor must stop pagination instead of looping forever.
  const stuckTask = taskDetail({
    taskId: "task-2",
    clientTaskId: "ui-task-2",
    phase: "RUNNING",
    rev: "3",
    currentRunId: "run-2",
    currentRunEpoch: "1",
    approvals: [],
  });
  const stuckFixtures = { tasks: { "task-2": stuckTask }, approvals: {} };
  const stuckState = revisionState([stuckTask]);
  stuckState.contextManifestHandler = async () => ({
    data: {
      items: [
        contextManifestRecord({
          manifestId: "stuck-1",
          taskId: "task-2",
          runId: "run-2",
        }),
      ],
      nextCursor: "1",
      hasMore: true,
    },
  });
  const stuckEnv = createClient(routeFixtures(stuckFixtures, stuckState));
  await stuckEnv.start();
  stuckEnv.elements.get("taskId").value = "task-2";
  await stuckEnv.click("loadTask");
  await stuckEnv.flush(40);
  assert.equal(stuckState.contextManifestRequests.length, 2);
  assert.equal(contextManifestRows(stuckEnv).length, 1);
  assert.match(
    stuckEnv.elements.get("contextAuditBounded").textContent,
    /the server reports more records but did not return an advancing cursor, so Load more is unavailable\. Refresh or try again\./
  );
  assert.equal(
    stuckEnv.elements.get("loadMoreContextAuditButton").hidden,
    true
  );
});

test("context audit shows empty state and clear 403/404 allowlist errors across refresh and task switch", async () => {
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  state.contextManifests = [];
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(30);

  assert.equal(env.elements.get("contextAuditCard").hidden, false);
  assert.equal(state.contextManifestRequests.length, 1);
  assert.match(
    env.elements.get("contextAuditMeta").textContent,
    /^No ContextManifest audit records for this task yet\. The node uploads one manifest per model step; summaries appear here after the first step\./
  );
  assert.equal(contextManifestRows(env).length, 0);
  assert.equal(env.elements.get("contextAuditAlert").hidden, true);
  assert.equal(env.elements.get("contextAuditBounded").hidden, true);
  assert.equal(env.elements.get("loadMoreContextAuditButton").hidden, true);

  // Manual Refresh loads newly uploaded manifests.
  state.contextManifests = [
    contextManifestRecord({ manifestId: "manifest-1" }),
  ];
  await env.click("refreshContextAuditButton");
  await env.flush(30);
  assert.equal(state.contextManifestRequests.length, 2);
  assert.equal(contextManifestRows(env).length, 1);
  assert.match(
    env.elements.get("contextAuditMeta").textContent,
    /^1 manifest record · newest first/
  );
  assert.match(
    env.logText(),
    /Loaded 1 context manifest record\(s\) for task-1\./
  );

  // 403 keeps the stale summaries visible as a warning and explains the edge
  // allowlist requirement.
  state.contextManifestHandler = async () => ({
    status: 403,
    data: {
      code: "FORBIDDEN",
      message: "task read requires project access",
    },
  });
  await env.click("refreshContextAuditButton");
  await env.flush(30);
  assert.equal(state.contextManifestRequests.length, 3);
  assert.equal(contextManifestRows(env).length, 1);
  const alert = env.elements.get("contextAuditAlert");
  assert.equal(alert.hidden, false);
  assert.equal(alert.className, "alert warning");
  assert.match(alert.textContent, /Context audit unavailable/);
  assert.match(alert.textContent, /HTTP 403 \(FORBIDDEN\): task read requires project access/);
  assert.match(
    alert.textContent,
    /Q6 requires the task creator, a matching project claim, or the assigned node\./
  );
  assert.match(
    alert.textContent,
    /In trusted deployments the web\/edge allowlist must also expose GET \/api\/v1\/tasks\/task-1\/context-manifests\./
  );
  assert.match(
    env.elements.get("contextAuditMeta").textContent,
    /^1 manifest record · newest first/
  );
  assert.match(env.logText(), /Context audit refresh failed: HTTP 403/);
  assert.equal(env.elements.get("refreshContextAuditButton").disabled, false);
  assert.equal(env.elements.get("taskNotice").hidden, true);
  assert.match(
    env.elements.get("taskOutput").textContent,
    /"taskId": "task-1"/
  );

  // Switching tasks clears the old audit; a 404 shows the proxy/allowlist hint.
  const task2 = taskDetail({
    taskId: "task-2",
    clientTaskId: "ui-task-2",
    phase: "RUNNING",
    rev: "3",
    currentRunId: "run-2",
    currentRunEpoch: "1",
    approvals: [],
  });
  fixtures.tasks["task-2"] = task2;
  state.taskList.push(task2);
  state.contextManifestHandler = async ({ taskId }) => {
    if (taskId === "task-2") {
      return {
        status: 404,
        data: { code: "NOT_FOUND", message: "task not found" },
      };
    }
    return { data: { items: [], nextCursor: "", hasMore: false } };
  };
  env.elements.get("taskId").value = "task-2";
  await env.click("loadTask");
  await env.flush(30);
  assert.equal(state.contextManifestRequests.length, 4);
  assert.equal(state.contextManifestRequests.at(-1).taskId, "task-2");
  assert.equal(contextManifestRows(env).length, 0);
  const notFoundAlert = env.elements.get("contextAuditAlert");
  assert.equal(notFoundAlert.hidden, false);
  assert.equal(notFoundAlert.className, "alert error");
  assert.match(
    notFoundAlert.textContent,
    /Context audit unavailable — HTTP 404 \(NOT_FOUND\): task not found\./
  );
  assert.match(
    notFoundAlert.textContent,
    /The task may have been removed, or the web\/edge allowlist or proxy does not expose GET \/api\/v1\/tasks\/task-2\/context-manifests/
  );
  assert.equal(env.elements.get("contextAuditMeta").hidden, true);

  // Recovery on manual Refresh clears the error.
  state.contextManifestHandler = null;
  state.contextManifests = [
    contextManifestRecord({
      manifestId: "task2-manifest-1",
      taskId: "task-2",
      runId: "run-2",
    }),
  ];
  await env.click("refreshContextAuditButton");
  await env.flush(30);
  assert.equal(state.contextManifestRequests.length, 5);
  assert.equal(env.elements.get("contextAuditAlert").hidden, true);
  assert.equal(contextManifestRows(env).length, 1);
  assert.equal(
    contextManifestRows(env)[0].dataset.manifestId,
    "task2-manifest-1"
  );
  assert.match(
    env.elements.get("contextAuditMeta").textContent,
    /^1 manifest record · newest first/
  );
});

test("context audit preserves P3 drafts, approvals, P4 controls and trusted headers during refresh and auto-refresh", async () => {
  const pending = pendingApproval();
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    goal: { ...SAMPLE_GOAL },
    approvals: [pending],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": pending },
  };
  const state = revisionState([task]);
  state.contextManifests = [
    contextManifestRecord({ manifestId: "manifest-1" }),
  ];
  const env = createClient(routeFixtures(fixtures, state), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U7",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
      },
    },
  });
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(40);

  assert.equal(state.contextManifestRequests.length, 1);
  assert.equal(state.contextManifestRequests[0].headers["X-Actor"], undefined);
  assert.equal(
    state.contextManifestRequests[0].headers["X-Authenticated-Projects"],
    undefined
  );
  assert.equal(
    state.contextManifestRequests[0].headers["X-Authenticated-Subject"],
    undefined
  );
  assert.equal(
    state.contextManifestRequests[0].headers["X-Node-Token"],
    undefined
  );
  assert.equal(env.elements.get("goalRevisionCard").hidden, false);
  assert.equal(env.elements.get("approvalAlert").hidden, false);
  assert.equal(env.elements.get("taskControlCard").hidden, false);
  assert.equal(env.elements.get("requestStopButton").hidden, false);

  // Edit a P3 draft, then let auto-refresh run: the Q6 audit must not refetch,
  // reset the draft, clear the approval, or hide P4 controls.
  env.elements.get("reviseReason").value = "Keep draft during audit refresh";
  const draft = JSON.parse(env.elements.get("reviseGoal").value);
  draft.instructionRef = "user-message:audit-draft-goal";
  env.elements.get("reviseGoal").value = JSON.stringify(draft, null, 2);
  await env.enableAutoRefresh();
  await env.tickAutoRefresh(2);
  assert.equal(state.contextManifestRequests.length, 1);
  assert.equal(env.elements.get("reviseReason").value, "Keep draft during audit refresh");
  assert.match(env.elements.get("reviseGoal").value, /user-message:audit-draft-goal/);
  assert.equal(env.elements.get("approvalAlert").hidden, false);
  assert.equal(env.elements.get("taskControlCard").hidden, false);
  assert.equal(env.elements.get("requestStopButton").hidden, false);
  assert.equal(contextManifestRows(env).length, 1);

  // Manual Q6 Refresh updates the list without disturbing the draft/approval/P4.
  state.contextManifests = [
    contextManifestRecord({ manifestId: "manifest-1" }),
    contextManifestRecord({
      manifestId: "manifest-2",
      runId: "run-2",
      goalVersion: "2",
      manifest: { goalVersion: "2" },
    }),
  ];
  await env.click("refreshContextAuditButton");
  await env.flush(30);
  assert.equal(state.contextManifestRequests.length, 2);
  assert.equal(
    state.contextManifestRequests[1].headers["X-Actor"],
    undefined
  );
  assert.equal(
    state.contextManifestRequests[1].headers["X-Authenticated-Projects"],
    undefined
  );
  const rows = contextManifestRows(env);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].dataset.manifestId, "manifest-2");
  assert.equal(env.elements.get("reviseReason").value, "Keep draft during audit refresh");
  assert.match(env.elements.get("reviseGoal").value, /user-message:audit-draft-goal/);
  assert.equal(env.elements.get("reviseExpectedTaskRev").value, "5");
  assert.equal(env.elements.get("approvalAlert").hidden, false);
  assert.equal(env.elements.get("taskControlCard").hidden, false);
  assert.equal(env.elements.get("requestStopButton").hidden, false);
  assert.equal(env.elements.get("taskNotice").hidden, true);
});

test("A1 CORRECTION approval renders advisory workspace preview and decisions stay preview-independent", async () => {
  const preview = workspacePreviewFixture({
    workspaceRev: "W0",
    baselineDigest: "sha256:baseline-0",
    generatedAt: "2026-12-23T05:00:00Z",
    previewDigest: "sha256:preview-a1",
    fileCount: 4,
    truncated: false,
    redactions: 2,
    files: [
      {
        path: "web/index.html",
        status: "MODIFIED",
        additions: 12,
        deletions: 4,
        binary: false,
        protected: false,
        outsideAllow: false,
        diff: "@@ -1,2 +1,3 @@\n-<h1>Old</h1>\n+<h1>New</h1>\n+<p>Preview</p>",
      },
      {
        path: "web/notes.md",
        status: "ADDED",
        additions: 3,
        deletions: 0,
        binary: false,
        protected: true,
        outsideAllow: false,
        diff: "@@ -0,0 +1,2 @@\n+note one\n+note two",
      },
      {
        path: "secrets/.env",
        status: "MODIFIED",
        additions: 1,
        deletions: 1,
        binary: false,
        protected: false,
        outsideAllow: true,
        diff: "@@ -1 +1 @@\n-TOKEN=old\n+TOKEN=[REDACTED]",
      },
      {
        path: "assets/logo.png",
        status: "ADDED",
        additions: 0,
        deletions: 0,
        binary: true,
        protected: false,
        outsideAllow: false,
        diff: "binary-diff-should-not-render",
      },
    ],
  });
  const approval = pendingApproval({
    boundDigest: "sha256:bound-correction",
    boundFacts: { workspaceRev: "W0", preview },
  });
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    approvals: [approval],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": approval },
  };
  const state = revisionState([task]);
  state.decisionResponse = (approvalId, body) => {
    assert.equal(approvalId, "approval-1");
    assert.deepEqual(Object.keys(body).sort(), [
      "boundDigest",
      "choice",
      "expectedApprovalRev",
      "expectedTaskRev",
    ]);
    assert.equal(body.choice, "CORRECT");
    assert.equal(body.expectedTaskRev, "5");
    assert.equal(body.expectedApprovalRev, "1");
    assert.equal(body.boundDigest, "sha256:bound-correction");
    const decided = {
      ...approval,
      state: "DECIDED",
      approvalRev: "2",
      executable: false,
      choice: "CORRECT",
    };
    fixtures.approvals["approval-1"] = decided;
    fixtures.tasks["task-1"] = taskDetail({
      phase: "QUEUED",
      rev: "6",
      goalVersion: "2",
      approvals: [decided],
    });
    state.taskList[0] = fixtures.tasks["task-1"];
    return {
      decisionId: "approval-1:decision:1",
      approvalId: "approval-1",
      taskId: "task-1",
      choice: "CORRECT",
      taskRev: "6",
      taskPhase: "QUEUED",
      approvalRev: "2",
      approvalState: "DECIDED",
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(40);

  assert.equal(env.elements.get("approvalId").value, "approval-1");
  assert.equal(env.elements.get("approvalPreviewCard").hidden, false);
  assert.equal(env.elements.get("approvalPreviewAlert").hidden, true);
  assert.equal(env.elements.get("approvalPreviewWarnings").hidden, false);
  const summary = env.elements.get("approvalPreviewSummary").textContent;
  assert.match(summary, /workspaceRev:\s*W0/);
  assert.match(summary, /previewDigest:\s*sha256:preview-a1/);
  assert.match(summary, /generatedAt:\s*2026-12-23T05:00:00Z/);
  assert.match(summary, /fileCount:\s*4/);
  assert.match(summary, /additions:\s*16/);
  assert.match(summary, /deletions:\s*5/);
  assert.match(summary, /truncated:\s*false/);
  assert.match(summary, /redactions:\s*2/);
  assert.match(summary, /baselineDigest:\s*sha256:baseline-0/);
  const previewBadges = env.elements.get("approvalPreviewBadges").textContent;
  assert.match(previewBadges, /schema v1/);
  assert.match(previewBadges, /redactions: 2/);
  assert.match(previewBadges, /2 warning file\(s\)/);
  assert.doesNotMatch(previewBadges, /truncated/);

  const rows = approvalPreviewFileRows(env);
  assert.equal(rows.length, 4);
  assert.equal(rows[0].dataset.path, "web/index.html");
  assert.equal(rows[0].dataset.status, "MODIFIED");
  assert.equal(rows[0].dataset.additions, "12");
  assert.equal(rows[0].dataset.deletions, "4");
  assert.equal(rows[0].dataset.protected, "false");
  assert.equal(rows[0].dataset.outsideAllow, "false");
  assert.match(rows[0].textContent, /web\/index\.html/);
  assert.match(rows[0].textContent, /MODIFIED/);
  assert.match(rows[0].textContent, /\+12/);
  assert.match(rows[0].textContent, /-4/);
  const firstDiff = descendants(rows[0]).find((node) => node.tagName === "PRE");
  assert.ok(firstDiff);
  assert.match(firstDiff.textContent, /@@ -1,2 \+1,3 @@/);
  assert.match(firstDiff.textContent, /\+<h1>New<\/h1>/);
  assert.match(firstDiff.textContent, /\+<p>Preview<\/p>/);

  assert.equal(rows[1].dataset.protected, "true");
  assert.match(rows[1].textContent, /protected/);
  assert.ok((rows[1].className || "").includes("warning-file"));
  assert.equal(rows[2].dataset.outsideAllow, "true");
  assert.match(rows[2].textContent, /outsideAllow/);
  assert.ok((rows[2].className || "").includes("warning-file"));
  assert.equal(rows[3].dataset.binary, "true");
  assert.match(rows[3].textContent, /binary/);
  assert.match(rows[3].textContent, /Binary file — no diff excerpt displayed\./);
  assert.equal(
    descendants(rows[3]).filter((node) => node.tagName === "PRE").length,
    0
  );
  assert.doesNotMatch(
    approvalPreviewText(env),
    /binary-diff-should-not-render/
  );

  const warnings = env.elements.get("approvalPreviewWarnings").textContent;
  assert.match(
    warnings,
    /Preview flags: 1 protected file\(s\), 1 outsideAllow file\(s\)\. These flags are advisory and do not grant permissions\./
  );
  assert.match(
    warnings,
    /2 credential-like value\(s\) were redacted in diff excerpts by the node\./
  );
  const note = env.elements.get("approvalPreviewNote").textContent;
  assert.match(note, /Advisory only/);
  assert.match(note, /not execution proof or approval/);
  assert.match(note, /A4 revalidates the workspace and approval boundDigest/);
  assert.match(note, /Decision buttons remain gated by approval state and executability/);
  const previewText = approvalPreviewText(env);
  assert.doesNotMatch(previewText, /APPROVED|CANCELLED/);
  assert.equal(buttonsIn(env.elements.get("approvalPreviewCard")).length, 0);

  // Decisions remain gated and do not send preview/boundFacts back.
  const correct = buttonWithText(env.elements.get("approvalCard"), "CORRECT");
  assert.ok(correct);
  assert.equal(correct.disabled, false);
  correct.click();
  await env.flush(40);
  assert.equal(state.decisionRequests.length, 1);
  assert.equal(
    state.decisionRequests[0].headers["Idempotency-Key"],
    "ui-decision:approval-1:CORRECT:1:5"
  );
  assert.equal(state.decisionRequests[0].headers["X-Actor"], "actor:U7");
  assert.match(env.logText(), /Decision CORRECT accepted: task QUEUED 6\./);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
  assert.equal(env.elements.get("approvalPreviewCard").hidden, false);
  const decidedCorrect = buttonWithText(env.elements.get("approvalCard"), "CORRECT");
  assert.ok(decidedCorrect);
  assert.equal(decidedCorrect.disabled, true);
});

test("A2 FINAL approval renders workspace preview and keeps acceptance gating", async () => {
  const preview = workspacePreviewFixture({
    workspaceRev: "W1",
    baselineDigest: "sha256:baseline-1",
    generatedAt: "2026-12-23T06:00:00Z",
    previewDigest: "sha256:preview-a2",
    fileCount: 2,
    truncated: false,
    redactions: 0,
  });
  const approval = pendingApproval({
    approvalId: "approval-2",
    kind: "FINAL",
    taskRev: "8",
    boundDigest: "sha256:bound-final",
    choices: ["ACCEPT", "RETURN"],
    boundFacts: {
      workspaceRev: "W1",
      artifactRef: "artifact:W1",
      bundleId: "B1",
      preview,
    },
  });
  const task = taskDetail({
    phase: "AWAITING_ACCEPTANCE",
    rev: "8",
    approvals: [approval],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-2": approval },
  };
  const state = revisionState([task]);
  state.decisionResponse = (approvalId, body) => {
    assert.equal(approvalId, "approval-2");
    assert.deepEqual(Object.keys(body).sort(), [
      "boundDigest",
      "choice",
      "expectedApprovalRev",
      "expectedTaskRev",
    ]);
    assert.equal(body.choice, "ACCEPT");
    assert.equal(body.expectedTaskRev, "8");
    assert.equal(body.expectedApprovalRev, "1");
    assert.equal(body.boundDigest, "sha256:bound-final");
    const decided = {
      ...approval,
      state: "DECIDED",
      approvalRev: "2",
      executable: false,
      choice: "ACCEPT",
    };
    fixtures.approvals["approval-2"] = decided;
    fixtures.tasks["task-1"] = taskDetail({
      phase: "DONE",
      rev: "9",
      approvals: [decided],
    });
    state.taskList[0] = fixtures.tasks["task-1"];
    return {
      decisionId: "approval-2:decision:1",
      approvalId: "approval-2",
      taskId: "task-1",
      choice: "ACCEPT",
      taskRev: "9",
      taskPhase: "DONE",
      approvalRev: "2",
      approvalState: "DECIDED",
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(40);

  assert.equal(env.elements.get("approvalId").value, "approval-2");
  assert.equal(env.elements.get("approvalPreviewCard").hidden, false);
  assert.match(
    env.elements.get("approvalPreviewSummary").textContent,
    /workspaceRev:\s*W1/
  );
  assert.match(
    env.elements.get("approvalPreviewSummary").textContent,
    /previewDigest:\s*sha256:preview-a2/
  );
  assert.match(
    env.elements.get("approvalPreviewSummary").textContent,
    /fileCount:\s*2/
  );
  assert.equal(approvalPreviewFileRows(env).length, 2);
  const previewText = approvalPreviewText(env);
  assert.match(previewText, /Advisory only/);
  assert.doesNotMatch(previewText, /APPROVED|CANCELLED/);
  assert.equal(buttonsIn(env.elements.get("approvalPreviewCard")).length, 0);
  assert.deepEqual(
    buttonsIn(env.elements.get("approvalCard")).map((button) =>
      button.textContent.trim()
    ),
    ["ACCEPT", "RETURN"]
  );
  const accept = buttonWithText(env.elements.get("approvalCard"), "ACCEPT");
  assert.ok(accept);
  assert.equal(accept.disabled, false);
  const returnButton = buttonWithText(env.elements.get("approvalCard"), "RETURN");
  assert.ok(returnButton);
  assert.equal(returnButton.disabled, false);

  accept.click();
  await env.flush(40);
  assert.equal(state.decisionRequests.length, 1);
  assert.equal(
    state.decisionRequests[0].headers["Idempotency-Key"],
    "ui-decision:approval-2:ACCEPT:1:8"
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase DONE");
  assert.match(env.logText(), /Decision ACCEPT accepted: task DONE 9\./);
  assert.equal(env.elements.get("approvalPreviewCard").hidden, false);
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "ACCEPT").disabled,
    true
  );
});

test("approval preview handles missing, malformed and non-executable previews gracefully", async () => {
  const noPreview = pendingApproval({
    boundFacts: { workspaceRev: "W0" },
  });
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    approvals: [noPreview],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": noPreview },
  };
  const state = revisionState([task]);
  state.decisionResponse = (approvalId, body) => {
    state.lastDecision = { approvalId, body };
    return {
      decisionId: "approval-1:decision:1",
      approvalId: "approval-1",
      taskId: "task-1",
      choice: body.choice,
      taskRev: "6",
      taskPhase: "QUEUED",
      approvalRev: "2",
      approvalState: "DECIDED",
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(40);

  // Missing preview: explicit "No preview available", decisions still enabled.
  assert.equal(env.elements.get("approvalPreviewCard").hidden, false);
  assert.equal(env.elements.get("approvalPreviewAlert").hidden, true);
  assert.match(
    env.elements.get("approvalPreviewSummary").textContent,
    /No preview available\. The approval does not include a workspace preview; decisions and authorization are unchanged\./
  );
  assert.equal(approvalPreviewFileRows(env).length, 0);
  assert.match(
    env.elements.get("approvalPreviewNote").textContent,
    /Advisory only/
  );
  const noPreviewCorrect = buttonWithText(
    env.elements.get("approvalCard"),
    "CORRECT"
  );
  assert.ok(noPreviewCorrect);
  assert.equal(noPreviewCorrect.disabled, false);
  noPreviewCorrect.click();
  await env.flush(40);
  assert.equal(state.decisionRequests.length, 1);
  assert.deepEqual(Object.keys(state.decisionRequests[0].body).sort(), [
    "boundDigest",
    "choice",
    "expectedApprovalRev",
    "expectedTaskRev",
  ]);
  assert.equal(state.decisionRequests[0].body.choice, "CORRECT");

  // Malformed preview object: graceful alert, no rows, decisions still enabled.
  const malformedWhole = pendingApproval({
    boundFacts: { workspaceRev: "W0", preview: "not-an-object" },
  });
  fixtures.approvals["approval-1"] = malformedWhole;
  await env.click("loadApproval");
  await env.flush(30);
  assert.equal(env.elements.get("approvalPreviewCard").hidden, false);
  const malformedAlert = env.elements.get("approvalPreviewAlert");
  assert.equal(malformedAlert.hidden, false);
  assert.match(
    malformedAlert.textContent,
    /Preview unavailable: malformed preview data \(preview is not an object\) — No preview available\. Decision buttons and authorization are unchanged\./
  );
  assert.match(
    env.elements.get("approvalPreviewSummary").textContent,
    /No preview available\./
  );
  assert.equal(approvalPreviewFileRows(env).length, 0);
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );

  // Malformed file entries and fields are omitted/best-effort with warnings.
  const mixedPreview = {
    schemaVersion: "1",
    workspaceRev: "W0",
    generatedAt: "2026-12-23T05:00:00Z",
    previewDigest: "sha256:mixed",
    files: [
      null,
      {
        path: "ok.txt",
        status: "ADDED",
        additions: 1,
        deletions: 0,
        binary: false,
        protected: false,
        outsideAllow: false,
        diff: "+ok",
      },
      { path: "missing-fields.txt", status: "MODIFIED" },
    ],
    fileCount: 4,
    truncated: false,
  };
  fixtures.approvals["approval-1"] = pendingApproval({
    boundFacts: { workspaceRev: "W0", preview: mixedPreview },
  });
  await env.click("loadApproval");
  await env.flush(30);
  assert.equal(env.elements.get("approvalPreviewAlert").hidden, true);
  assert.equal(approvalPreviewFileRows(env).length, 2);
  const mixedWarnings = env.elements.get("approvalPreviewWarnings").textContent;
  assert.match(mixedWarnings, /1 malformed file entry was omitted\./);
  assert.match(mixedWarnings, /2 malformed file field\(s\) were rendered best-effort\./);
  assert.match(mixedWarnings, /Preview fileCount 4 differs from 3 file entries\./);
  assert.match(
    env.elements.get("approvalPreviewSummary").textContent,
    /fileCount:\s*4 \(showing 2\)/
  );
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );

  // A preview/boundFacts workspaceRev mismatch is surfaced as an advisory
  // notice; A4 remains authoritative and decisions stay unchanged.
  fixtures.approvals["approval-1"] = pendingApproval({
    boundFacts: {
      workspaceRev: "W0",
      preview: workspacePreviewFixture({ workspaceRev: "W9" }),
    },
  });
  await env.click("loadApproval");
  await env.flush(30);
  assert.match(
    env.elements.get("approvalPreviewWarnings").textContent,
    /Preview workspaceRev W9 differs from approval boundFacts\.workspaceRev W0; A4 revalidation remains authoritative\./
  );
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );

  // Non-executable approval preview renders read-only; buttons stay disabled.
  const nonExecutable = pendingApproval({
    executable: false,
    boundFacts: {
      workspaceRev: "W0",
      preview: workspacePreviewFixture({ workspaceRev: "W0" }),
    },
  });
  fixtures.approvals["approval-1"] = nonExecutable;
  await env.click("loadApproval");
  await env.flush(30);
  assert.equal(env.elements.get("approvalPreviewCard").hidden, false);
  assert.equal(approvalPreviewFileRows(env).length, 2);
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    true
  );
  assert.equal(buttonsIn(env.elements.get("approvalPreviewCard")).length, 0);

  // No approval loaded hides the preview card entirely.
  env.elements.get("approvalId").value = "missing-approval";
  await env.click("loadApproval");
  await env.flush(30);
  assert.equal(env.elements.get("approvalPreviewCard").hidden, true);
  assert.equal(approvalPreviewFileRows(env).length, 0);
});

test("approval preview bounds huge inputs and escapes XSS content via textContent", async () => {
  const xss = '<img src=x onerror="window.pwned=1">';
  const script = "<script>window.pwned=2</script>";
  const files = [];
  files.push({
    path: `${script}.txt`,
    status: "ADDED",
    additions: 1,
    deletions: 0,
    binary: false,
    protected: true,
    outsideAllow: true,
    truncated: true,
    diff: [
      `+${xss}`,
      ...Array.from({ length: 199 }, (_, index) => `+line-${index + 1}`),
    ].join("\n"),
  });
  files.push({
    path: `binary-${script}.bin`,
    status: "MODIFIED",
    additions: 0,
    deletions: 0,
    binary: true,
    protected: false,
    outsideAllow: false,
    diff: `binary-secret-${xss}`,
  });
  for (let index = 2; index < 30; index += 1) {
    files.push({
      path: `src/file-${index}.js`,
      status: index % 2 === 0 ? "MODIFIED" : "ADDED",
      additions: index,
      deletions: 1,
      binary: false,
      protected: false,
      outsideAllow: false,
      diff: Array.from(
        { length: 120 },
        (_, line) => `+payload-${index}-${line}-${"y".repeat(200)}`
      ).join("\n"),
    });
  }
  const preview = {
    schemaVersion: "1",
    workspaceRev: `${xss}W0`,
    baselineDigest: script,
    generatedAt: xss,
    previewDigest: `${script}sha256:x`,
    files,
    fileCount: 30,
    truncated: true,
    redactions: ["sk-test-123", "ghp_test456", "eyJ_test789"],
  };
  const approval = pendingApproval({
    boundFacts: { workspaceRev: `${xss}W0`, preview },
  });
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    approvals: [approval],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": approval },
  };
  const state = revisionState([task]);
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(40);

  const rows = approvalPreviewFileRows(env);
  assert.equal(rows.length, 24);
  const summary = env.elements.get("approvalPreviewSummary").textContent;
  assert.match(summary, /fileCount:\s*30 \(showing 24\)/);
  assert.match(summary, /truncated:\s*true/);
  assert.match(summary, /redactions:\s*3/);
  const warnings = env.elements.get("approvalPreviewWarnings").textContent;
  assert.match(warnings, /File list bounded to the first 24 of 30 entries\./);
  assert.match(warnings, /Preview is marked truncated/);
  assert.match(warnings, /3 credential-like value\(s\) were redacted in diff excerpts by the node\./);
  assert.match(warnings, /Preview flags: 1 protected file\(s\), 1 outsideAllow file\(s\)\./);
  assert.match(warnings, /Diff excerpt truncated for display in \d+ file\(s\)/);
  assert.match(warnings, /Diff display budget reached \(48000 characters\); \d+ diff excerpt\(s\) omitted\./);
  const badges = env.elements.get("approvalPreviewBadges").textContent;
  assert.match(badges, /truncated/);
  assert.match(badges, /redactions: 3/);
  assert.match(badges, /1 warning file\(s\)/);

  // First file: per-file line cap (60), truncated indicator and literal XSS text.
  assert.equal(rows[0].dataset.protected, "true");
  assert.equal(rows[0].dataset.outsideAllow, "true");
  assert.equal(rows[0].dataset.truncated, "true");
  assert.equal(rows[0].dataset.diffTruncated, "true");
  assert.match(rows[0].textContent, /truncated/);
  const firstDiff = descendants(rows[0]).find((node) => node.tagName === "PRE");
  assert.ok(firstDiff);
  const firstLines = firstDiff.textContent.split("\n");
  assert.equal(firstLines.length, 60);
  assert.match(firstLines[0], /<img src=x onerror=/);
  assert.doesNotMatch(firstDiff.textContent, /\+line-199/);
  assert.match(
    rows[0].textContent,
    /Diff excerpt truncated for display at 60 lines \/ 12000 characters\./
  );

  // Binary file content (even with XSS) is never rendered.
  assert.equal(rows[1].dataset.binary, "true");
  assert.match(rows[1].textContent, /Binary file — no diff excerpt displayed\./);
  const cardText = approvalPreviewText(env);
  assert.equal(cardText.includes("binary-secret-"), false);

  // Summary XSS payloads are displayed as literal text and create no elements.
  assert.match(cardText, /<script>window\.pwned=2<\/script>/);
  assert.match(cardText, /<img src=x onerror="window\.pwned=1">/);
  const embedded = [
    "approvalPreviewCard",
    "approvalPreviewBadges",
    "approvalPreviewAlert",
    "approvalPreviewSummary",
    "approvalPreviewWarnings",
    "approvalPreviewFiles",
    "approvalPreviewNote",
  ].flatMap((id) => descendants(env.elements.get(id)));
  assert.equal(
    embedded.filter((node) =>
      ["SCRIPT", "IMG", "SVG", "IFRAME"].includes(node.tagName)
    ).length,
    0
  );
  assert.equal(buttonsIn(env.elements.get("approvalPreviewCard")).length, 0);
  assert.ok(
    cardText.length < 120000,
    `preview card should stay bounded, got ${cardText.length} chars`
  );
  // Total rendered diff text respects the global display budget.
  const renderedDiffChars = descendants(
    env.elements.get("approvalPreviewFiles")
  )
    .filter((node) => node.tagName === "PRE")
    .reduce((total, node) => total + node.textContent.length, 0);
  assert.ok(
    renderedDiffChars <= 48000,
    `diff display budget exceeded: ${renderedDiffChars}`
  );
  assert.ok(
    descendants(env.elements.get("approvalPreviewFiles")).some((node) =>
      /Diff excerpt omitted: preview display budget reached\./.test(
        node.textContent || ""
      )
    )
  );
  assert.equal(buttonsIn(env.elements.get("approvalCard")).length, 4);
});

test("steer control is gated by active phase/run and validates empty, oversize and NUL instructions", async () => {
  const task = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  assert.equal(env.elements.get("steerCard").hidden, false);
  assert.equal(env.elements.get("steerInputArea").hidden, false);
  assert.equal(env.elements.get("steerInstruction").disabled, false);
  assert.equal(env.elements.get("sendSteerButton").disabled, false);
  assert.equal(env.elements.get("clearSteerButton").disabled, false);
  assert.equal(env.elements.get("steerCharCount").textContent, "0 / 4000");
  assert.match(
    env.elements.get("steerState").textContent,
    /^Active turn \(RUNNING\) — steer is available as soft guidance\. Request stop \/ Cancel run remain available independently\./
  );
  const note = env.elements.get("steerNote").textContent;
  assert.match(note, /Soft guidance for the active turn only/);
  assert.match(note, /cannot expand permissions or override the goal, hard guard, P0 or deny rules/);
  assert.match(note, /F10: steers arriving after the turn ended or changed are rejected/);
  assert.match(note, /queued 202 is not delivery/);
  assert.equal(env.elements.get("requestStopButton").hidden, false);
  assert.equal(env.elements.get("cancelRunButton").hidden, false);
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("cancelRunButton").disabled, false);

  // Empty/whitespace-only instructions are never sent.
  env.elements.get("steerInstruction").value = "   \n\t  ";
  await env.click("sendSteerButton");
  assert.equal(state.controlRequests.length, 0);
  assert.equal(env.elements.get("steerAlert").hidden, false);
  assert.equal(env.elements.get("steerAlert").className, "alert warning");
  assert.match(
    env.elements.get("steerAlert").textContent,
    /Enter a non-empty steer instruction; whitespace-only instructions are not sent\./
  );
  assert.equal(env.elements.get("taskNotice").hidden, true);

  // Over-limit instruction is rejected locally (textarea maxlength is 4000).
  env.elements.get("steerInstruction").value = "x".repeat(4001);
  await env.click("sendSteerButton");
  assert.equal(state.controlRequests.length, 0);
  assert.match(
    env.elements.get("steerAlert").textContent,
    /Steer instruction is too long: 4001 characters after trimming \(max 4000\)\./
  );
  assert.equal(
    env.elements.get("steerCharCount").textContent,
    "4001 / 4000"
  );

  // NUL characters are rejected locally.
  env.elements.get("steerInstruction").value = "ok\u0000bad";
  await env.click("sendSteerButton");
  assert.equal(state.controlRequests.length, 0);
  assert.match(
    env.elements.get("steerAlert").textContent,
    /Steer instruction must not contain NUL characters\./
  );

  // Clear resets the instruction, count and validation notice.
  env.elements.get("steerInstruction").value = "clear me";
  await env.click("clearSteerButton");
  assert.equal(env.elements.get("steerInstruction").value, "");
  assert.equal(env.elements.get("steerCharCount").textContent, "0 / 4000");
  assert.equal(env.elements.get("steerAlert").hidden, true);
  assert.match(env.logText(), /Cleared steer instruction\./);

  await env.enableAutoRefresh();
  fixtures.tasks["task-1"] = taskDetail({
    phase: "PREPARING",
    rev: "2",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("steerCard").hidden, false);
  assert.equal(env.elements.get("steerInstruction").disabled, false);
  assert.match(
    env.elements.get("steerState").textContent,
    /^Active turn \(PREPARING\) — steer is available as soft guidance\./
  );

  fixtures.tasks["task-1"] = taskDetail({
    phase: "CORRECTING",
    rev: "2",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("steerCard").hidden, false);
  assert.equal(env.elements.get("sendSteerButton").disabled, false);
  assert.match(
    env.elements.get("steerState").textContent,
    /^Active turn \(CORRECTING\) — steer is available as soft guidance\./
  );

  // Active phase without a known run epoch shows the card but disables input.
  fixtures.tasks["task-1"] = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: null,
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("steerCard").hidden, false);
  assert.equal(env.elements.get("steerInstruction").disabled, true);
  assert.equal(env.elements.get("sendSteerButton").disabled, true);
  assert.match(
    env.elements.get("steerState").textContent,
    /Steer unavailable: current run or epoch is not known yet/
  );

  // A hard control in flight disables steer even if the task row is stale.
  fixtures.tasks["task-1"] = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: controlCommand({
      commandId: "cmd-hard-1",
      kind: "CANCEL_RUN",
      status: "PENDING",
      expectedPhase: "STOPPING",
    }),
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("steerInstruction").disabled, true);
  assert.equal(env.elements.get("sendSteerButton").disabled, true);
  assert.match(
    env.elements.get("steerState").textContent,
    /Steer is disabled while Cancel run command cmd-hard-1 \(PENDING\) is in flight\./
  );
  assert.equal(env.elements.get("cancelRunButton").disabled, true);

  // A pending STEER_RUN disables only steer; stop/cancel stay available.
  fixtures.tasks["task-1"] = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: steerCommand({
      commandId: "cmd-steer-1",
      status: "PENDING",
    }),
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("steerInstruction").disabled, true);
  assert.equal(env.elements.get("sendSteerButton").disabled, true);
  assert.match(
    env.elements.get("steerState").textContent,
    /Steer command cmd-steer-1 is PENDING — awaiting node confirmation; steer input is disabled until a terminal steer receipt\. Request stop \/ Cancel run remain available\./
  );
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("cancelRunButton").disabled, false);

  for (const phase of ["HOLDING", "QUEUED", "CANCELLED"]) {
    fixtures.tasks["task-1"] = taskDetail({
      phase,
      rev: "9",
      goalVersion: "1",
      currentRunId: phase === "QUEUED" ? null : "run-1",
      currentRunEpoch: phase === "QUEUED" ? null : "1",
      approvals: [],
    });
    await env.tickAutoRefresh();
    assert.equal(
      env.elements.get("steerCard").hidden,
      true,
      `steer card should be hidden in ${phase}`
    );
    assert.equal(env.elements.get("steerInstruction").disabled, true);
    assert.equal(env.elements.get("sendSteerButton").disabled, true);
  }
});

test("steer submit keeps PENDING non-delivered, reuses its key, and leaves stop/cancel available", async () => {
  const task = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const instruction = "Prefer smaller edits and keep tests green.";
  let steerAttempts = 0;
  state.controlHandler = async ({ body }) => {
    if (body.kind === "STEER_RUN") {
      steerAttempts += 1;
      assert.equal(body.expectedTaskRev, "3");
      assert.equal(body.runId, "run-1");
      assert.equal(body.epoch, "1");
      assert.equal(body.kind, "STEER_RUN");
      assert.equal(body.instruction, instruction);
      assert.equal(body.reason, "web client: steer active turn");
      if (steerAttempts === 1) throw new Error("simulated network failure");
      const commandId = steerAttempts === 2 ? "cmd-steer-1" : "cmd-steer-2";
      const updated = taskDetail({
        ...fixtures.tasks["task-1"],
        phase: "RUNNING",
        rev: "3",
        latestControlCommand: steerCommand({
          commandId,
          instruction,
          status: "PENDING",
        }),
      });
      fixtures.tasks["task-1"] = updated;
      state.taskList[0] = updated;
      return {
        status: 202,
        data: {
          taskId: "task-1",
          commandId,
          kind: "STEER_RUN",
          status: "PENDING",
          phase: "RUNNING",
          taskRev: "3",
          commandUrl: `/v1/commands/${commandId}`,
        },
      };
    }
    if (body.kind === "CANCEL_RUN") {
      assert.equal(body.expectedTaskRev, "3");
      assert.equal(body.runId, "run-1");
      assert.equal(body.epoch, "1");
      assert.equal(body.reason, "web client: cancel run");
      const stopping = taskDetail({
        ...fixtures.tasks["task-1"],
        phase: "STOPPING",
        rev: "4",
        latestControlCommand: controlCommand({
          commandId: "cmd-cancel-1",
          kind: "CANCEL_RUN",
          status: "PENDING",
          expectedPhase: "STOPPING",
        }),
      });
      fixtures.tasks["task-1"] = stopping;
      state.taskList[0] = stopping;
      return {
        status: 202,
        data: {
          taskId: "task-1",
          commandId: "cmd-cancel-1",
          kind: "CANCEL_RUN",
          status: "PENDING",
          phase: "STOPPING",
          taskRev: "4",
          commandUrl: "/v1/commands/cmd-cancel-1",
        },
      };
    }
    throw new Error(`unexpected command kind ${body.kind}`);
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  env.elements.get("steerInstruction").value = `  ${instruction}  `;
  await env.click("sendSteerButton");
  assert.equal(state.controlRequests.length, 1);
  const firstKey = state.controlRequests[0].headers["Idempotency-Key"];
  assert.match(
    firstKey,
    /^ui-steer:task-1:3:run-1:1:\d+:[0-9a-f]{8}:1$/
  );
  assert.equal(state.controlRequests[0].headers["X-Actor"], "actor:U7");
  assert.equal(state.controlRequests[0].headers["X-Node-Id"], undefined);
  assert.equal(state.controlRequests[0].headers["X-Node-Token"], undefined);
  assert.match(
    env.elements.get("steerAlert").textContent,
    /Steer failed: simulated network failure/
  );
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Steer failed: simulated network failure/
  );
  assert.equal(env.elements.get("steerAlert").hidden, false);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase RUNNING");
  assert.equal(env.elements.get("steerInstruction").value, `  ${instruction}  `);
  assert.equal(env.elements.get("sendSteerButton").disabled, false);

  // Retrying the same attempt/state reuses the same key and payload.
  await env.click("sendSteerButton");
  assert.equal(state.controlRequests.length, 2);
  assert.equal(
    state.controlRequests[1].headers["Idempotency-Key"],
    firstKey
  );
  assert.deepEqual(
    state.controlRequests[1].body,
    state.controlRequests[0].body
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase RUNNING");
  assert.match(env.elements.get("taskOutput").textContent, /"rev": "3"/);
  assert.doesNotMatch(
    env.elements.get("taskOutput").textContent,
    /"phase": "STOPPING"/
  );
  assert.equal(env.elements.get("steerOutcome").hidden, false);
  assert.equal(env.elements.get("steerOutcome").dataset.commandId, "cmd-steer-1");
  assert.equal(env.elements.get("steerOutcome").dataset.status, "PENDING");
  assert.equal(env.elements.get("steerOutcome").className, "alert pending");
  assert.match(
    env.elements.get("steerOutcome").textContent,
    /^Steer queued — command cmd-steer-1 is PENDING; awaiting node delivery\. It is NOT delivered yet\. Queued at 2026-12-23T06:00:00Z\./
  );
  assert.doesNotMatch(env.elements.get("steerOutcome").textContent, /Steer delivered|APPLIED/);
  assert.equal(
    env.elements.get("steerLatestInstruction").hidden,
    false
  );
  assert.equal(
    env.elements.get("steerLatestInstruction").textContent,
    `Latest steer instruction: ${instruction}`
  );
  assert.equal(env.elements.get("steerInstruction").value, "");
  assert.equal(env.elements.get("steerCharCount").textContent, "0 / 4000");
  assert.equal(env.elements.get("steerInstruction").disabled, true);
  assert.equal(env.elements.get("sendSteerButton").disabled, true);
  assert.match(
    env.elements.get("steerState").textContent,
    /Steer command cmd-steer-1 is PENDING — awaiting node confirmation; steer input is disabled until a terminal steer receipt\. Request stop \/ Cancel run remain available\./
  );
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("cancelRunButton").disabled, false);
  assert.match(
    env.logText(),
    /Steer queued: command cmd-steer-1 \(PENDING\); awaiting node delivery — not delivered yet\./
  );

  // Node APPLIED receipt is required before the UI says delivered.
  await env.enableAutoRefresh();
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    phase: "RUNNING",
    rev: "3",
    latestControlCommand: steerCommand({
      commandId: "cmd-steer-1",
      instruction,
      status: "APPLIED",
      nativeReceipt: {
        receiptSeq: "1",
        status: "APPLIED",
        nativeRef: "turn-9",
        observedAt: "2026-12-23T06:00:01Z",
        reason: "steer delivered to active turn",
      },
    }),
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("steerOutcome").dataset.status, "APPLIED");
  assert.equal(env.elements.get("steerOutcome").className, "alert success");
  assert.match(
    env.elements.get("steerOutcome").textContent,
    /Steer delivered — command cmd-steer-1 APPLIED \(receipt APPLIED; reason: steer delivered to active turn; nativeRef: turn-9\)\. The node delivered the soft instruction to the active turn; this is not goal approval or execution proof\./
  );
  assert.equal(env.elements.get("steerInstruction").disabled, false);
  assert.equal(env.elements.get("sendSteerButton").disabled, false);
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("cancelRunButton").disabled, false);

  // A new attempt after a terminal steer gets a fresh key even for the same text.
  env.elements.get("steerInstruction").value = instruction;
  await env.click("sendSteerButton");
  assert.equal(state.controlRequests.length, 3);
  const thirdKey = state.controlRequests[2].headers["Idempotency-Key"];
  assert.equal(thirdKey, firstKey.replace(/:1$/, ":2"));
  assert.notEqual(thirdKey, firstKey);
  assert.equal(env.elements.get("steerOutcome").dataset.commandId, "cmd-steer-2");
  assert.equal(env.elements.get("steerOutcome").dataset.status, "PENDING");
  assert.equal(env.elements.get("steerInstruction").disabled, true);
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("cancelRunButton").disabled, false);

  // Cancel run remains available while the steer is PENDING and queues normally.
  await env.click("cancelRunButton");
  assert.equal(env.elements.get("controlConfirm").hidden, false);
  assert.match(
    env.elements.get("controlConfirmText").textContent,
    /Cancel run for task task-1\?/
  );
  await env.click("controlConfirmButton");
  assert.equal(state.controlRequests.length, 4);
  const cancelRequest = state.controlRequests[3];
  assert.equal(cancelRequest.body.kind, "CANCEL_RUN");
  assert.equal(cancelRequest.body.expectedTaskRev, "3");
  assert.equal(
    cancelRequest.headers["Idempotency-Key"],
    "ui-control:task-1:CANCEL_RUN:3:run-1:1"
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase STOPPING");
  assert.match(env.elements.get("taskOutput").textContent, /"rev": "4"/);
  assert.equal(env.elements.get("steerCard").hidden, true);
  assert.equal(env.elements.get("steerInstruction").disabled, true);
  assert.equal(env.elements.get("steerOutcome").hidden, true);
  assert.doesNotMatch(
    env.elements.get("taskOutput").textContent,
    /"phase": "CANCELLED"/
  );
  assert.match(
    env.logText(),
    /Cancel run requested: command cmd-cancel-1 queued \(PENDING\); task is STOPPING — awaiting node confirmation, not cancelled yet\./
  );
});

test("steer outcomes show PENDING/REJECTED/UNSUPPORTED/F10 reasons safely and never overstate delivery", async () => {
  const task = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.enableAutoRefresh();

  async function setSteer(overrides) {
    fixtures.tasks["task-1"] = taskDetail({
      ...fixtures.tasks["task-1"],
      latestControlCommand: steerCommand(overrides),
    });
    state.taskList[0] = fixtures.tasks["task-1"];
    await env.tickAutoRefresh();
  }

  // REJECTED (F10 stale): reason shown, no delivery claim, retry input enabled.
  await setSteer({
    commandId: "cmd-steer-stale",
    status: "REJECTED",
    instruction: "Old steer that arrived after the turn changed.",
    nativeReceipt: {
      receiptSeq: "1",
      status: "REJECTED",
      nativeRef: null,
      observedAt: "2026-12-23T06:00:02Z",
      reason: 'stale steer: active turn ended/changed (F10) <img src=x onerror="window.pwned=8">',
    },
  });
  const rejectedOutcome = env.elements.get("steerOutcome");
  assert.equal(rejectedOutcome.dataset.status, "REJECTED");
  assert.equal(rejectedOutcome.className, "alert error");
  assert.match(
    rejectedOutcome.textContent,
    /Steer rejected — command cmd-steer-stale REJECTED \(receipt REJECTED; reason: stale steer: active turn ended\/changed \(F10\) <img src=x onerror="window\.pwned=8">\)\. The instruction was not applied to the active turn \(stale\/ended\/changed turn or F10 guard\)\./
  );
  assert.doesNotMatch(rejectedOutcome.textContent, /Steer delivered|APPLIED/);
  assert.match(
    env.elements.get("steerLatestInstruction").textContent,
    /Old steer that arrived after the turn changed\./
  );
  assert.equal(env.elements.get("steerInstruction").disabled, false);
  assert.equal(env.elements.get("sendSteerButton").disabled, false);

  // UNSUPPORTED: explicit no-delivery message + reason.
  await setSteer({
    commandId: "cmd-steer-unsupported",
    status: "UNSUPPORTED",
    instruction: "Please prefer smaller diffs.",
    nativeReceipt: {
      receiptSeq: "1",
      status: "UNSUPPORTED",
      nativeRef: null,
      observedAt: "2026-12-23T06:00:03Z",
      reason: "native steering is not supported by this harness",
    },
  });
  assert.equal(env.elements.get("steerOutcome").dataset.status, "UNSUPPORTED");
  assert.equal(env.elements.get("steerOutcome").className, "alert warning");
  assert.match(
    env.elements.get("steerOutcome").textContent,
    /Steer unsupported — command cmd-steer-unsupported UNSUPPORTED \(receipt UNSUPPORTED; reason: native steering is not supported by this harness\)\. This node\/harness does not support native active-turn steering; no instruction was delivered\./
  );
  assert.equal(env.elements.get("steerInstruction").disabled, false);

  // DELIVERED/ACCEPTED is not delivery confirmation.
  await setSteer({
    commandId: "cmd-steer-delivered",
    status: "DELIVERED",
    instruction: "Run focused tests first.",
  });
  assert.equal(env.elements.get("steerOutcome").dataset.status, "DELIVERED");
  assert.equal(env.elements.get("steerOutcome").className, "alert pending");
  assert.match(
    env.elements.get("steerOutcome").textContent,
    /Steer command cmd-steer-delivered is DELIVERED — awaiting node receipt; delivery is not confirmed yet\./
  );
  assert.doesNotMatch(env.elements.get("steerOutcome").textContent, /Steer delivered/);

  // APPLIED + long XSS instruction: delivered, instruction rendered literally
  // and bounded; no HTML elements are injected.
  const xssInstruction = `<img src=x onerror="window.pwned=9"> ${"x".repeat(1200)}`;
  await setSteer({
    commandId: "cmd-steer-applied",
    status: "APPLIED",
    instruction: xssInstruction,
    nativeReceipt: {
      receiptSeq: "1",
      status: "APPLIED",
      nativeRef: "turn-9",
      observedAt: "2026-12-23T06:00:04Z",
      reason: "steer delivered to active turn",
    },
  });
  assert.equal(env.elements.get("steerOutcome").dataset.status, "APPLIED");
  assert.equal(env.elements.get("steerOutcome").className, "alert success");
  assert.match(
    env.elements.get("steerOutcome").textContent,
    /Steer delivered — command cmd-steer-applied APPLIED \(receipt APPLIED; reason: steer delivered to active turn; nativeRef: turn-9\)\. The node delivered the soft instruction to the active turn; this is not goal approval or execution proof\./
  );
  const displayedInstruction = env.elements.get("steerLatestInstruction");
  assert.equal(displayedInstruction.hidden, false);
  assert.match(displayedInstruction.textContent, /<img src=x onerror="window\.pwned=9">/);
  assert.ok(
    displayedInstruction.textContent.endsWith(
      `… (${xssInstruction.length} characters total; display bounded)`
    )
  );
  assert.ok(displayedInstruction.textContent.length < 1100);
  assert.equal(
    displayedInstruction.dataset.instructionLength,
    String(xssInstruction.length)
  );
  const embedded = descendants(env.elements.get("steerCard"));
  assert.equal(
    embedded.filter((node) =>
      ["SCRIPT", "IMG", "SVG", "IFRAME"].includes(node.tagName)
    ).length,
    0
  );
  assert.equal(env.elements.get("steerInstruction").disabled, false);

  // Once the task leaves active phases, the status remains visible but steer
  // input is hidden/disabled.
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    phase: "HOLDING",
    rev: "4",
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("steerCard").hidden, false);
  assert.equal(env.elements.get("steerInputArea").hidden, true);
  assert.equal(env.elements.get("steerInstruction").disabled, true);
  assert.equal(env.elements.get("sendSteerButton").disabled, true);
  assert.match(
    env.elements.get("steerState").textContent,
    /^Task is HOLDING; steer is only available during PREPARING, CORRECTING or RUNNING\. Showing the latest steer outcome\./
  );
  assert.equal(env.elements.get("steerOutcome").dataset.status, "APPLIED");
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("replanButton").disabled, false);

  // PENDING after the turn ended is still only queued, never delivered.
  await setSteer({
    commandId: "cmd-steer-late",
    status: "PENDING",
    instruction: "Too late steer.",
  });
  assert.equal(env.elements.get("steerOutcome").dataset.status, "PENDING");
  assert.match(
    env.elements.get("steerOutcome").textContent,
    /^Steer queued — command cmd-steer-late is PENDING; awaiting node delivery\. It is NOT delivered yet\./
  );
  assert.doesNotMatch(env.elements.get("steerOutcome").textContent, /Steer delivered/);
  assert.equal(env.elements.get("steerInputArea").hidden, true);
  assert.equal(env.elements.get("taskNotice").hidden, true);
});

test("steer conflicts refresh the task and keep trusted mode free of browser identity headers", async () => {
  const task = taskDetail({
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const instruction = "Keep trusted headers intact.";
  let attempts = 0;
  state.controlHandler = async ({ body }) => {
    attempts += 1;
    assert.equal(body.kind, "STEER_RUN");
    assert.equal(body.instruction, instruction);
    if (attempts === 1) {
      const pending = taskDetail({
        ...fixtures.tasks["task-1"],
        phase: "RUNNING",
        rev: "3",
        latestControlCommand: steerCommand({
          commandId: "cmd-steer-existing",
          instruction,
          status: "PENDING",
        }),
      });
      fixtures.tasks["task-1"] = pending;
      state.taskList[0] = pending;
      return {
        status: 409,
        data: {
          code: "STEER_IN_PROGRESS",
          message: "steer command cmd-steer-existing is already PENDING",
        },
      };
    }
    if (attempts === 2) {
      const bumped = taskDetail({
        ...fixtures.tasks["task-1"],
        phase: "RUNNING",
        rev: "4",
        latestControlCommand: steerCommand({
          commandId: "cmd-steer-existing",
          instruction,
          status: "REJECTED",
          nativeReceipt: {
            receiptSeq: "1",
            status: "REJECTED",
            nativeRef: null,
            observedAt: "2026-12-23T06:00:05Z",
            reason: "stale steer: turn changed (F10)",
          },
        }),
      });
      fixtures.tasks["task-1"] = bumped;
      state.taskList[0] = bumped;
      return {
        status: 409,
        data: {
          code: "REV_CONFLICT",
          message: "task revision changed",
        },
      };
    }
    if (attempts === 3) {
      return {
        status: 403,
        data: {
          code: "FORBIDDEN",
          message: "task is owned by another subject",
        },
      };
    }
    const holding = taskDetail({
      ...fixtures.tasks["task-1"],
      phase: "HOLDING",
      rev: "5",
      latestControlCommand: null,
    });
    fixtures.tasks["task-1"] = holding;
    state.taskList[0] = holding;
    return {
      status: 409,
      data: {
        code: "INVALID_TASK_STATE",
        message: "steer is only allowed in an active turn phase",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U7",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
      },
    },
  });
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  env.elements.get("steerInstruction").value = instruction;
  await env.click("sendSteerButton");

  // STEER_IN_PROGRESS: clear notice, refresh shows existing steer PENDING,
  // stop/cancel remain available and the instruction is preserved for retry.
  assert.equal(state.controlRequests.length, 1);
  assert.equal(
    state.controlRequests[0].headers["X-Actor"],
    undefined
  );
  assert.equal(
    state.controlRequests[0].headers["X-Authenticated-Projects"],
    undefined
  );
  assert.equal(
    state.controlRequests[0].headers["X-Authenticated-Subject"],
    undefined
  );
  assert.equal(state.controlRequests[0].headers["X-Node-Id"], undefined);
  assert.equal(state.controlRequests[0].headers["X-Node-Token"], undefined);
  assert.match(
    env.elements.get("steerAlert").textContent,
    /Steer not sent \(STEER_IN_PROGRESS\): another steer command is already in flight for this run\. The task has been refreshed; wait for its terminal receipt\./
  );
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Steer not sent \(STEER_IN_PROGRESS\)/
  );
  assert.equal(env.elements.get("steerOutcome").dataset.status, "PENDING");
  assert.equal(env.elements.get("steerInstruction").value, instruction);
  assert.equal(env.elements.get("steerInstruction").disabled, true);
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("cancelRunButton").disabled, false);
  const firstKey = state.controlRequests[0].headers["Idempotency-Key"];
  assert.match(firstKey, /^ui-steer:task-1:3:run-1:1:\d+:[0-9a-f]{8}:1$/);

  // Resolve the existing steer so input becomes available, then hit REV_CONFLICT.
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    latestControlCommand: steerCommand({
      commandId: "cmd-steer-existing",
      instruction,
      status: "REJECTED",
      nativeReceipt: {
        receiptSeq: "1",
        status: "REJECTED",
        nativeRef: null,
        observedAt: "2026-12-23T06:00:05Z",
        reason: "stale steer: turn changed (F10)",
      },
    }),
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.enableAutoRefresh();
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("steerInstruction").disabled, false);
  await env.click("sendSteerButton");
  assert.equal(state.controlRequests.length, 2);
  assert.equal(
    state.controlRequests[1].headers["Idempotency-Key"],
    firstKey.replace(/:1$/, ":2")
  );
  assert.match(
    env.elements.get("steerAlert").textContent,
    /Conflict \(REV_CONFLICT\): the task revision changed\. The task has been refreshed; review the instruction\/state and retry\./
  );
  assert.match(env.elements.get("taskOutput").textContent, /"rev": "4"/);
  assert.equal(env.elements.get("steerInstruction").value, instruction);
  assert.equal(env.elements.get("steerInstruction").disabled, false);

  // FORBIDDEN does not change state; retrying the same attempt keeps its key.
  await env.click("sendSteerButton");
  assert.equal(state.controlRequests.length, 3);
  assert.ok(
    state.controlRequests[2].headers["Idempotency-Key"].endsWith(":3")
  );
  assert.notEqual(
    state.controlRequests[2].headers["Idempotency-Key"],
    state.controlRequests[1].headers["Idempotency-Key"]
  );
  assert.match(
    env.elements.get("steerAlert").textContent,
    /Not authorized to steer this task \(FORBIDDEN\): HTTP 403 \(FORBIDDEN\): task is owned by another subject/
  );
  assert.equal(env.elements.get("steerInstruction").value, instruction);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase RUNNING");

  // INVALID_TASK_STATE refreshes to HOLDING, hides the steer card and keeps
  // stop/cancel/replan available.
  await env.click("sendSteerButton");
  assert.equal(state.controlRequests.length, 4);
  assert.ok(
    state.controlRequests[3].headers["Idempotency-Key"].endsWith(":4")
  );
  assert.match(
    env.elements.get("steerAlert").textContent,
    /Steer is not allowed in the current task state \(INVALID_TASK_STATE\)\. Steer is only available in PREPARING, CORRECTING or RUNNING\. The task has been refreshed\./
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase HOLDING");
  assert.equal(env.elements.get("steerCard").hidden, true);
  assert.equal(env.elements.get("steerInstruction").disabled, true);
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("replanButton").disabled, false);
  assert.match(env.logText(), /Steer failed: Steer is not allowed in the current task state \(INVALID_TASK_STATE\)/);
});

test("run handoff card renders prior-run summary, approvals, manifests and advisory note", async () => {
  const handoff = handoffFixture();
  const task = taskDetail({
    phase: "PREPARING",
    rev: "6",
    goalVersion: "2",
    currentRunId: "run-2",
    currentRunEpoch: "2",
    latestHandoff: handoff,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  assert.equal(env.elements.get("handoffCard").hidden, false);
  assert.equal(env.elements.get("handoffAlert").hidden, true);
  assert.equal(env.elements.get("handoffWarnings").hidden, true);
  assert.equal(env.elements.get("handoffBody").hidden, false);
  const badges = env.elements.get("handoffBadges").textContent;
  assert.match(badges, /run-1 → run-2/);
  assert.match(badges, /approvals: 2/);
  assert.match(badges, /manifests: 2/);
  assert.match(badges, /unresolved: 1/);
  assert.doesNotMatch(badges, /truncated/);

  const summary = env.elements.get("handoffSummary").textContent;
  assert.match(summary, /handoffId:\s*handoff-1/);
  assert.match(summary, /fromRunId:\s*run-1/);
  assert.match(summary, /fromEpoch:\s*1/);
  assert.match(summary, /fromGoalVersion:\s*1/);
  assert.match(summary, /toRunId:\s*run-2/);
  assert.match(summary, /toEpoch:\s*2/);
  assert.match(summary, /toGoalVersion:\s*2/);
  assert.match(summary, /priorWorkspaceRev:\s*W1/);
  assert.match(summary, /priorBundleEligible:\s*true/);
  assert.match(summary, /priorApprovalCount:\s*2/);
  assert.match(summary, /priorManifestCount:\s*2/);
  assert.match(summary, /unresolvedEffects:\s*1/);
  assert.match(summary, /handoffDigest:\s*sha256:handoff-digest/);
  assert.match(summary, /createdAt:\s*2026-12-23T07:00:00Z/);
  assert.match(summary, /truncated:\s*false/);

  const bundle = env.elements.get("handoffBundle").textContent;
  assert.match(bundle, /bundle-1/);
  assert.match(bundle, /B1/);
  assert.match(bundle, /artifact:W1/);
  assert.match(bundle, /sha256:prior-bundle/);
  assert.match(
    env.elements.get("handoffAssertions").textContent,
    /total 9 · PASS 9 · FAIL 0 · UNKNOWN 0 · missing 0/
  );
  const approvalRows = handoffApprovalRows(env);
  assert.equal(approvalRows.length, 2);
  assert.equal(approvalRows[0].dataset.approvalId, "approval-1");
  assert.equal(approvalRows[0].dataset.kind, "FINAL");
  assert.equal(approvalRows[0].dataset.state, "DECIDED");
  assert.equal(approvalRows[0].dataset.choice, "RETURN");
  assert.match(
    approvalRows[0].textContent,
    /FINAL · DECIDED · choice RETURN · approval-1/
  );
  assert.match(approvalRows[0].textContent, /decisionRef D1 · approvalRev 2/);
  assert.equal(approvalRows[1].dataset.approvalId, "approval-2");
  assert.match(
    approvalRows[1].textContent,
    /CORRECTION · DECIDED · choice REPLAN · approval-2/
  );
  const manifests = env.elements.get("handoffManifests").textContent;
  assert.match(manifests, /Prior context manifests \(2\)/);
  assert.match(manifests, /sha256:m1/);
  assert.match(manifests, /sha256:m2/);
  const instructions = env.elements.get("handoffInstructions").textContent;
  assert.match(instructions, /user-message:prior-run/);
  assert.match(instructions, /user-message:new-run/);
  const effects = env.elements.get("handoffEffects").textContent;
  assert.match(effects, /Unresolved effects \(1\)/);
  assert.match(effects, /call:X1/);
  const note = env.elements.get("handoffNote").textContent;
  assert.match(note, /Advisory prior-run context only/);
  assert.match(note, /never grants write permission, expands allow policy or overrides P0, hard guard or deny rules/);
  assert.match(note, /P0 and the current goal remain authoritative/);
  assert.match(note, /approval and A4 still govern execution/);
  assert.equal(buttonsIn(env.elements.get("handoffCard")).length, 0);
  assert.equal(env.elements.get("takeoverCard").hidden, true);
  assert.equal(env.elements.get("steerCard").hidden, false);
});

test("run handoff card caps lists and long refs and escapes XSS without raw payloads", async () => {
  const xss = '<img src=x onerror="window.pwned=1">';
  const script = "<script>window.pwned=2</script>";
  const approvals = [];
  for (let index = 0; index < 20; index += 1) {
    approvals.push({
      approvalId:
        index === 0 ? xss : `approval-${index}`,
      kind: index === 0 ? script : index % 2 === 0 ? "FINAL" : "CORRECTION",
      state: index === 0 ? '<svg onload="window.pwned=3">' : "DECIDED",
      choice: index === 0 ? '<iframe src="javascript:alert(4)">' : "REPLAN",
      decisionRef: `D${index}`,
      approvalRev: String(index + 1),
      createdAt: "2026-12-23T06:00:00Z",
      updatedAt: "2026-12-23T06:01:00Z",
    });
  }
  const digests = Array.from({ length: 40 }, (_, index) =>
    index === 0 ? `sha256:m0-${xss}` : `sha256:m${index}`
  );
  const missingIds = Array.from({ length: 20 }, (_, index) =>
    index === 0 ? script : `AC${String(index).padStart(2, "0")}`
  );
  const effects = Array.from({ length: 40 }, (_, index) =>
    index === 0 ? xss : `call:X${index}`
  );
  const handoff = handoffFixture({
    priorApprovals: approvals,
    priorApprovalCount: 20,
    priorManifests: { count: 40, digests, truncated: true },
    priorManifestCount: 40,
    priorManifestDigests: digests,
    assertions: {
      total: 25,
      PASS: 20,
      FAIL: 3,
      UNKNOWN: 2,
      pass: 20,
      fail: 3,
      unknown: 2,
      missing: 20,
      missingAssertionIds: missingIds,
    },
    unresolvedEffects: effects,
    priorBundleRef: "R".repeat(600),
    instructionRefs: {
      prior: `${script}${"I".repeat(600)}`,
      new: "user-message:new-run",
    },
    handoffDigest: script,
    truncated: true,
  });
  // Unknown/raw payload fields must never be displayed.
  handoff.boundFacts = { secret: "TOP-SECRET-BOUND-FACTS" };
  handoff.secretToken = "TOP-SECRET-TOKEN";
  handoff.rawManifest = { content: "TOP-SECRET-MANIFEST" };
  const task = taskDetail({
    phase: "RUNNING",
    rev: "7",
    goalVersion: "2",
    currentRunId: "run-2",
    currentRunEpoch: "2",
    latestHandoff: handoff,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  assert.equal(env.elements.get("handoffCard").hidden, false);
  assert.equal(env.elements.get("handoffWarnings").hidden, false);
  assert.equal(handoffApprovalRows(env).length, 16);
  assert.equal(
    descendants(env.elements.get("handoffManifests")).filter((node) =>
      (node.className || "").split(/\s+/).includes("handoff-digest")
    ).length,
    32
  );
  assert.equal(
    descendants(env.elements.get("handoffAssertions")).filter(
      (node) => node.tagName === "LI"
    ).length,
    16
  );
  assert.equal(
    descendants(env.elements.get("handoffEffects")).filter(
      (node) => node.tagName === "LI"
    ).length,
    32
  );
  const text = handoffText(env);
  assert.equal(text.includes("approval-16"), false);
  assert.equal(text.includes("sha256:m32"), false);
  assert.equal(text.includes("AC19"), false);
  assert.equal(text.includes("call:X32"), false);
  const warnings = env.elements.get("handoffWarnings").textContent;
  assert.match(warnings, /Showing 16 of 20 prior approvals \(bounded display\)\./);
  assert.match(warnings, /Showing the first 16 of 20 missing assertion ids \(bounded display\)\./);
  assert.match(warnings, /Showing the first 32 of 40 unresolved effects \(bounded display\)\./);
  assert.match(warnings, /Approval list bounded to 16 entries for display\./);
  assert.match(warnings, /Manifest digest list bounded to 32 entries for display\./);
  assert.match(warnings, /Showing 32 of 40 prior manifest digests \(bounded display\)\./);
  assert.match(warnings, /Long handoff text fields were truncated for display\./);
  assert.match(warnings, /The handoff summary is marked truncated/);
  assert.match(warnings, /prior manifest list was marked truncated/);
  assert.match(
    env.elements.get("handoffSummary").textContent,
    /truncated:\s*true/
  );
  assert.match(env.elements.get("handoffBadges").textContent, /truncated/);

  // XSS payloads are literal text only; no HTML elements are injected.
  assert.match(text, /<img src=x onerror="window\.pwned=1">/);
  assert.match(text, /<script>window\.pwned=2<\/script>/);
  assert.match(text, /<svg onload="window\.pwned=3">/);
  assert.match(text, /<iframe src="javascript:alert\(4\)">/);
  const embedded = [
    "handoffCard",
    "handoffBadges",
    "handoffAlert",
    "handoffSummary",
    "handoffWarnings",
    "handoffBundle",
    "handoffAssertions",
    "handoffApprovals",
    "handoffManifests",
    "handoffInstructions",
    "handoffEffects",
    "handoffNote",
  ].flatMap((id) => descendants(env.elements.get(id)));
  assert.equal(
    embedded.filter((node) =>
      ["SCRIPT", "IMG", "SVG", "IFRAME"].includes(node.tagName)
    ).length,
    0
  );
  assert.equal(buttonsIn(env.elements.get("handoffCard")).length, 0);
  // Long text refs are bounded per field and raw secrets absent.
  assert.match(text, /R{120}/);
  assert.doesNotMatch(text, /R{130}/);
  assert.match(text, /I{200}/);
  assert.doesNotMatch(text, /I{250}/);
  for (const secret of [
    "TOP-SECRET-BOUND-FACTS",
    "TOP-SECRET-TOKEN",
    "TOP-SECRET-MANIFEST",
  ]) {
    assert.equal(text.includes(secret), false, `raw payload leaked: ${secret}`);
  }
  assert.ok(text.length < 120000, `handoff card should stay bounded: ${text.length}`);
});

test("run handoff card hides when absent and degrades gracefully on malformed or missing fields", async () => {
  const task = taskDetail({
    phase: "RUNNING",
    rev: "6",
    goalVersion: "1",
    currentRunId: "run-2",
    currentRunEpoch: "2",
    latestHandoff: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  assert.equal(env.elements.get("handoffCard").hidden, true);

  await env.enableAutoRefresh();
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    latestHandoff: handoffFixture(),
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("handoffCard").hidden, false);
  assert.equal(handoffApprovalRows(env).length, 2);

  // A handoff whose toRunId does not match the current run is shown only as
  // advisory prior-run context with an explicit notice.
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    latestHandoff: handoffFixture({ toRunId: "run-1" }),
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("handoffCard").hidden, false);
  assert.equal(env.elements.get("handoffWarnings").hidden, false);
  assert.match(
    env.elements.get("handoffWarnings").textContent,
    /Handoff toRunId run-1 differs from currentRunId run-2; shown as advisory prior-run context only\./
  );
  assert.equal(handoffApprovalRows(env).length, 2);

  // Malformed top-level handoff: warning only, no crash, task controls intact.
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    latestHandoff: "not-an-object",
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("handoffCard").hidden, false);
  assert.equal(env.elements.get("handoffAlert").hidden, false);
  assert.match(
    env.elements.get("handoffAlert").textContent,
    /Run handoff unavailable: malformed handoff data \(handoff summary is not an object\)\. No handoff fields are shown; task controls are unaffected\./
  );
  assert.equal(env.elements.get("handoffBody").hidden, true);
  assert.equal(handoffApprovalRows(env).length, 0);
  assert.match(
    env.elements.get("handoffNote").textContent,
    /Advisory prior-run context only/
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase RUNNING");
  assert.equal(env.elements.get("steerCard").hidden, false);
  assert.equal(env.elements.get("takeoverCard").hidden, true);
  assert.equal(env.elements.get("taskNotice").hidden, true);

  // Malformed sub-fields render best-effort with notices.
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    latestHandoff: {
      priorApprovals: "not-an-array",
      priorManifests: "not-an-object",
      unresolvedEffects: 5,
    },
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("handoffCard").hidden, false);
  assert.equal(env.elements.get("handoffAlert").hidden, true);
  assert.equal(env.elements.get("handoffBody").hidden, false);
  const warnings = env.elements.get("handoffWarnings").textContent;
  assert.match(warnings, /priorApprovals was not an array; no approvals displayed\./);
  assert.match(warnings, /priorManifests was not an object; digest list used best-effort\./);
  assert.match(warnings, /unresolvedEffects was not an array; none displayed\./);
  assert.match(warnings, /handoff field\(s\) were missing or malformed and displayed as —\./);
  assert.match(
    env.elements.get("handoffAssertions").textContent,
    /total 0 · PASS 0 · FAIL 0 · UNKNOWN 0 · missing 0/
  );
  assert.equal(handoffApprovalRows(env).length, 0);
  assert.match(
    env.elements.get("handoffApprovals").textContent,
    /No prior approvals recorded\./
  );
  assert.match(
    env.elements.get("handoffManifests").textContent,
    /No prior manifests recorded\./
  );
  assert.match(
    env.elements.get("handoffEffects").textContent,
    /No unresolved effects recorded\./
  );

  // Returning to null hides the card and clears prior rendered fields.
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    latestHandoff: null,
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("handoffCard").hidden, true);
  assert.equal(handoffApprovalRows(env).length, 0);
});

test("takeover is gated by safe phase/run/epoch/control state and requires checkbox and reason", async () => {
  const holding = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": holding }, approvals: {} };
  const state = revisionState([holding]);
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, false);
  assert.match(
    env.elements.get("takeoverState").textContent,
    /^Active phase HOLDING — same-node takeover is available\. It queues a new run\/thread on the current node; goal v1 stays unchanged; pending approvals will be superseded\./
  );
  const hint = env.elements.get("takeoverHint").textContent;
  assert.match(hint, /Explicit same-node takeover closes the current run/);
  assert.match(hint, /workspace is preserved via the node's fork\/handoff/);
  assert.match(hint, /goal version stays unchanged, pending approvals are superseded and in-flight controls are expired/);
  assert.match(hint, /Only the task creator \(same subject\) may take over; there is no target-node picker/);
  assert.match(hint, /HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE — stop or cancel an active turn first/);
  assert.match(hint, /Cross-node takeover is optional: select another online node in the same project/);
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("cancelRunButton").disabled, false);
  assert.equal(env.elements.get("replanButton").disabled, false);

  await env.click("takeoverButton");
  assert.equal(env.elements.get("takeoverConfirm").hidden, false);
  assert.equal(env.elements.get("takeoverConfirmCheckbox").checked, false);
  assert.equal(env.elements.get("takeoverReason").value, "");
  const confirmText = env.elements.get("takeoverConfirmText").textContent;
  assert.match(confirmText, /Take over run run-1 \(epoch 1\) on the same node\?/);
  assert.match(confirmText, /fork of the current workspace/);
  assert.match(confirmText, /no workspace bundle export; the default same-node path needs no target-node picker/);
  assert.match(confirmText, /cross-node takeover is available by selecting another online target node/);
  assert.match(confirmText, /workspace is preserved via the node's fork\/handoff/);
  assert.match(confirmText, /goal version stays v1 unchanged/);
  assert.match(confirmText, /pending approvals are superseded and in-flight controls are expired/);
  assert.match(confirmText, /Only the task creator \(same subject\) may take over/);
  assert.match(confirmText, /F25/);
  assert.match(confirmText, /not complete until the node claims the new START_RUN/);
  assert.match(confirmText, /QUEUED, not done, cancelled or approved/);

  // Missing checkbox: no request, explicit validation notice.
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 0);
  assert.equal(env.elements.get("takeoverAlert").hidden, false);
  assert.equal(env.elements.get("takeoverAlert").className, "alert warning");
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Confirm the takeover checkbox before sending; no takeover was queued\./
  );
  assert.equal(env.elements.get("taskNotice").hidden, true);
  assert.equal(env.elements.get("takeoverConfirm").hidden, false);

  // Checking the box clears the validation notice; reason is still required.
  env.elements.get("takeoverConfirmCheckbox").checked = true;
  env.elements
    .get("takeoverConfirmCheckbox")
    .dispatchEvent("change", { type: "change" });
  assert.equal(env.elements.get("takeoverAlert").hidden, true);
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 0);
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Enter a non-empty takeover reason; whitespace-only reasons are not sent\./
  );
  env.elements.get("takeoverReason").value = "   ";
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 0);
  env.elements.get("takeoverReason").value = "x".repeat(1001);
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 0);
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Takeover reason is too long: 1001 characters after trimming \(max 1000\)\./
  );
  env.elements.get("takeoverReason").value = "ok\u0000bad";
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 0);
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Takeover reason must not contain NUL characters\./
  );

  await env.click("takeoverCancelButton");
  assert.equal(env.elements.get("takeoverConfirm").hidden, true);
  assert.equal(env.elements.get("takeoverConfirmCheckbox").checked, false);
  assert.equal(env.elements.get("takeoverReason").value, "");
  assert.equal(env.elements.get("takeoverAlert").hidden, true);
  assert.match(env.logText(), /Takeover not sent \(confirmation cancelled\)\./);

  await env.enableAutoRefresh();
  // AWAITING_ACCEPTANCE and WAITING_DECISION are safe takeover phases.
  fixtures.tasks["task-1"] = taskDetail({
    phase: "AWAITING_ACCEPTANCE",
    rev: "8",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, false);
  fixtures.tasks["task-1"] = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, false);

  // Active-turn phases hide takeover entirely.
  for (const phase of ["PREPARING", "CORRECTING", "RUNNING"]) {
    fixtures.tasks["task-1"] = taskDetail({
      phase,
      rev: "3",
      goalVersion: "1",
      currentRunId: "run-1",
      currentRunEpoch: "1",
      approvals: [],
    });
    await env.tickAutoRefresh();
    assert.equal(
      env.elements.get("takeoverCard").hidden,
      true,
      `takeover should be hidden in ${phase}`
    );
    assert.equal(env.elements.get("takeoverButton").disabled, true);
    assert.equal(env.elements.get("steerCard").hidden, false);
  }
  // STOPPING / QUEUED / DONE also do not offer takeover.
  for (const [phase, rev, runId, epoch] of [
    ["STOPPING", "4", "run-1", "1"],
    ["QUEUED", "5", null, null],
    ["DONE", "6", "run-1", "1"],
  ]) {
    fixtures.tasks["task-1"] = taskDetail({
      phase,
      rev,
      goalVersion: "1",
      currentRunId: runId,
      currentRunEpoch: epoch,
      latestControlCommand:
        phase === "STOPPING"
          ? controlCommand({commandId: "cmd-stop-1", kind: "CANCEL_RUN", status: "PENDING"})
          : null,
      approvals: [],
    });
    await env.tickAutoRefresh();
    assert.equal(
      env.elements.get("takeoverCard").hidden,
      true,
      `takeover should be hidden in ${phase}`
    );
    assert.equal(env.elements.get("takeoverButton").disabled, true);
  }

  // In-flight steer/control keeps takeover disabled in a safe phase, while
  // stop/cancel/replan remain usable.
  fixtures.tasks["task-1"] = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: steerCommand({
      commandId: "cmd-steer-1",
      status: "PENDING",
    }),
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, true);
  assert.match(
    env.elements.get("takeoverState").textContent,
    /Takeover is disabled while Steer active turn command cmd-steer-1 \(PENDING\) is in flight; stop\/cancel\/P3\/P4 remain usable\./
  );
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(env.elements.get("cancelRunButton").disabled, false);
  assert.equal(env.elements.get("replanButton").disabled, false);
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    latestControlCommand: steerCommand({
      commandId: "cmd-steer-1",
      status: "REJECTED",
      nativeReceipt: {
        receiptSeq: "1",
        status: "REJECTED",
        nativeRef: null,
        observedAt: "2026-12-23T06:00:00Z",
        reason: "stale steer (F10)",
      },
    }),
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("takeoverButton").disabled, false);

  // Unknown run epoch disables takeover even in a safe phase.
  fixtures.tasks["task-1"] = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: null,
    latestControlCommand: null,
    approvals: [],
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("takeoverButton").disabled, true);
  assert.match(
    env.elements.get("takeoverState").textContent,
    /Takeover unavailable: current run or epoch is not known yet/
  );

  // A pending confirmation is invalidated when the task revision changes.
  fixtures.tasks["task-1"] = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: null,
    approvals: [],
  });
  await env.tickAutoRefresh();
  await env.click("takeoverButton");
  assert.equal(env.elements.get("takeoverConfirm").hidden, false);
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    rev: "5",
  });
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("takeoverConfirm").hidden, true);
  assert.equal(state.takeoverRequests.length, 0);
  assert.equal(env.elements.get("takeoverButton").disabled, false);
});

test("takeover queues QUEUED without optimistic completion, supersedes approvals and then shows the handoff", async () => {
  const pending = pendingApproval();
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvals: [pending],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": pending },
  };
  const state = revisionState([task]);
  const reason = "Node stalled on the old thread; start a fresh one.";
  let attempts = 0;
  state.takeoverHandler = async ({ taskId, body }) => {
    attempts += 1;
    assert.equal(taskId, "task-1");
    assert.deepEqual(Object.keys(body).sort(), [
      "epoch",
      "expectedTaskRev",
      "reason",
      "runId",
    ]);
    assert.equal(body.expectedTaskRev, "5");
    assert.equal(body.runId, "run-1");
    assert.equal(body.epoch, "1");
    assert.equal(body.reason, reason);
    if (attempts === 1) throw new Error("simulated network failure");
    const superseded = pendingApproval({
      state: "SUPERSEDED",
      approvalRev: "2",
      executable: false,
    });
    const queued = taskDetail({
      ...fixtures.tasks["task-1"],
      phase: "QUEUED",
      rev: "6",
      goalVersion: "1",
      currentRunId: null,
      currentRunEpoch: null,
      approvals: [superseded],
      latestControlCommand: null,
      latestHandoff: null,
    });
    fixtures.tasks["task-1"] = queued;
    fixtures.approvals["approval-1"] = superseded;
    state.taskList[0] = queued;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        fromRunId: "run-1",
        targetNodeId: "N3",
        commandId: "cmd-take-1",
        phase: "QUEUED",
        taskRev: "6",
        goalVersion: "1",
        reason,
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(40);

  assert.equal(env.elements.get("approvalAlert").hidden, false);
  assert.equal(env.elements.get("goalRevisionCard").hidden, false);
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, false);
  assert.equal(env.elements.get("requestStopButton").disabled, false);
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );

  await env.click("takeoverButton");
  assert.match(
    env.elements.get("takeoverConfirmText").textContent,
    /pending approvals are superseded and in-flight controls are expired/
  );
  env.elements.get("takeoverConfirmCheckbox").checked = true;
  env.elements.get("takeoverReason").value = `  ${reason}  `;
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 1);
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Takeover failed: simulated network failure/
  );
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Takeover failed: simulated network failure/
  );
  assert.equal(env.elements.get("takeoverConfirm").hidden, false);
  assert.equal(env.elements.get("takeoverConfirmCheckbox").checked, true);
  assert.equal(env.elements.get("takeoverReason").value, `  ${reason}  `);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase WAITING_DECISION");
  assert.equal(env.elements.get("approvalAlert").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, true);

  // Retrying the same attempt/state reuses the key and payload.
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 2);
  const firstRequest = state.takeoverRequests[0];
  assert.equal(
    state.takeoverRequests[1].headers["Idempotency-Key"],
    firstRequest.headers["Idempotency-Key"]
  );
  assert.deepEqual(
    state.takeoverRequests[1].body,
    firstRequest.body
  );
  assert.match(
    firstRequest.headers["Idempotency-Key"],
    /^ui-takeover:task-1:5:run-1:1:\d+:[0-9a-f]{8}:1$/
  );
  assert.equal(firstRequest.headers["X-Actor"], "actor:U7");
  assert.equal(firstRequest.headers["X-Authenticated-Projects"], undefined);
  assert.equal(firstRequest.headers["X-Node-Id"], undefined);
  assert.equal(firstRequest.headers["X-Node-Token"], undefined);

  // 202 -> QUEUED, not done/cancelled/approved; old approval superseded.
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
  const taskOutput = env.elements.get("taskOutput").textContent;
  assert.match(taskOutput, /"phase": "QUEUED"/);
  assert.match(taskOutput, /"rev": "6"/);
  assert.match(taskOutput, /"goalVersion": "1"/);
  assert.match(taskOutput, /"currentRunId": null/);
  assert.doesNotMatch(taskOutput, /"phase": "CANCELLED"|"phase": "DONE"|"phase": "APPROVED"/);
  assert.equal(env.elements.get("approvalAlert").hidden, true);
  assert.equal(env.elements.get("taskPendingBadge").textContent, "no pending approvals");
  assert.match(env.elements.get("taskApprovals").textContent, /SUPERSEDED/);
  assert.match(env.elements.get("approvalCard").textContent, /SUPERSEDED/);
  assert.equal(env.elements.get("goalRevisionCard").hidden, true);
  assert.equal(env.elements.get("takeoverConfirm").hidden, true);
  assert.equal(env.elements.get("takeoverConfirmCheckbox").checked, false);
  assert.equal(env.elements.get("takeoverReason").value, "");
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, true);
  const outcome = env.elements.get("takeoverOutcome");
  assert.equal(outcome.hidden, false);
  assert.equal(outcome.className, "alert pending");
  assert.equal(outcome.dataset.fromRunId, "run-1");
  assert.equal(outcome.dataset.targetNodeId, "N3");
  assert.equal(outcome.dataset.commandId, "cmd-take-1");
  assert.equal(outcome.dataset.status, "QUEUED");
  assert.equal(outcome.dataset.taskPhase, "QUEUED");
  assert.equal(outcome.dataset.taskRev, "6");
  assert.equal(outcome.dataset.goalVersion, "1");
  assert.match(
    outcome.textContent,
    /^Takeover queued — task is QUEUED at rev 6; goal v1 unchanged\. Awaiting new START_RUN on node N3 \(new run\/thread from run-1; command cmd-take-1\)\. This is not complete; the run handoff card appears after the node claims the new run\./
  );
  assert.match(
    env.elements.get("takeoverState").textContent,
    /^Takeover queued — awaiting new START_RUN on node N3\. This is not complete yet; the run handoff card appears after the node claims it\./
  );
  assert.equal(env.elements.get("taskNotice").hidden, false);
  assert.equal(env.elements.get("taskNotice").className, "alert success");
  assert.match(
    env.elements.get("taskNotice").textContent,
    /^Takeover queued: task QUEUED rev 6; goal v1 unchanged; awaiting new START_RUN on node N3 \(from run-1, command cmd-take-1\)\. Not complete yet\./
  );
  assert.match(
    env.logText(),
    /Takeover queued: task QUEUED rev 6; goal v1 unchanged; awaiting new START_RUN on node N3 \(from run-1, command cmd-take-1\)\. Not complete yet\./
  );
  assert.equal(env.elements.get("handoffCard").hidden, true);

  await env.enableAutoRefresh();
  assert.equal(env.elements.get("takeoverOutcome").hidden, false);
  assert.equal(env.elements.get("taskNotice").hidden, false);

  // Node claims the new START_RUN: handoff card appears, takeover clears.
  const handoff = handoffFixture();
  const newRun = taskDetail({
    phase: "PREPARING",
    rev: "7",
    goalVersion: "1",
    currentRunId: "run-2",
    currentRunEpoch: "2",
    approvals: [],
    latestHandoff: handoff,
  });
  fixtures.tasks["task-1"] = newRun;
  state.taskList[0] = newRun;
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase PREPARING");
  assert.match(env.elements.get("taskOutput").textContent, /"rev": "7"/);
  assert.equal(env.elements.get("takeoverCard").hidden, true);
  assert.equal(env.elements.get("takeoverOutcome").hidden, true);
  assert.equal(env.elements.get("takeoverButton").disabled, true);
  assert.equal(env.elements.get("handoffCard").hidden, false);
  assert.match(env.elements.get("handoffBadges").textContent, /run-1 → run-2/);
  assert.equal(handoffApprovalRows(env).length, 2);
  assert.equal(env.elements.get("taskNotice").hidden, true);
  assert.equal(env.elements.get("steerCard").hidden, false);
});

test("takeover errors refresh safely and keep trusted browser headers free of identity/node spoofing", async () => {
  const holding = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": holding }, approvals: {} };
  const state = revisionState([holding]);
  const reason = "rerun on fresh thread";
  let attempts = 0;
  state.takeoverHandler = async ({ body }) => {
    attempts += 1;
    assert.deepEqual(Object.keys(body).sort(), [
      "epoch",
      "expectedTaskRev",
      "reason",
      "runId",
    ]);
    assert.equal(body.reason, reason);
    if (attempts === 1) {
      assert.equal(body.expectedTaskRev, "4");
      const bumped = taskDetail({ ...fixtures.tasks["task-1"], rev: "5" });
      fixtures.tasks["task-1"] = bumped;
      state.taskList[0] = bumped;
      return { status: 409, data: { code: "REV_CONFLICT", message: "task revision changed" } };
    }
    if (attempts === 2) {
      assert.equal(body.expectedTaskRev, "5");
      return {
        status: 403,
        data: { code: "FORBIDDEN", message: "task is owned by another subject" },
      };
    }
    if (attempts === 3) {
      assert.equal(body.expectedTaskRev, "5");
      return {
        status: 401,
        data: {
          code: "UNAUTHENTICATED",
          message: "trusted identity header is missing",
        },
      };
    }
    if (attempts === 4) {
      assert.equal(body.expectedTaskRev, "5");
      const bumped = taskDetail({ ...fixtures.tasks["task-1"], rev: "6" });
      fixtures.tasks["task-1"] = bumped;
      state.taskList[0] = bumped;
      return {
        status: 409,
        data: { code: "KEY_REUSED", message: "idempotency key was reused" },
      };
    }
    assert.equal(attempts, 5);
    assert.equal(body.expectedTaskRev, "6");
    const running = taskDetail({
      ...fixtures.tasks["task-1"],
      phase: "RUNNING",
      rev: "7",
    });
    fixtures.tasks["task-1"] = running;
    state.taskList[0] = running;
    return {
      status: 409,
      data: {
        code: "INVALID_TASK_STATE",
        message: "cancel/stop before takeover",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U7",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
      },
    },
  });
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  // Call 1: REV_CONFLICT refreshes rev 4 -> 5 and invalidates confirmation.
  await env.click("takeoverButton");
  env.elements.get("takeoverConfirmCheckbox").checked = true;
  env.elements.get("takeoverReason").value = `  ${reason}  `;
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 1);
  assert.ok(
    state.takeoverRequests[0].headers["Idempotency-Key"].endsWith(":1")
  );
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Conflict \(REV_CONFLICT\): the task revision changed\. The task has been refreshed; reopen takeover and retry\./
  );
  assert.match(env.elements.get("taskOutput").textContent, /"rev": "5"/);
  assert.equal(env.elements.get("takeoverConfirm").hidden, true);
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, false);

  // Reopen; FORBIDDEN and UNAUTHENTICATED keep the form open without refresh.
  await env.click("takeoverButton");
  env.elements.get("takeoverConfirmCheckbox").checked = true;
  env.elements.get("takeoverReason").value = reason;
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 2);
  assert.ok(
    state.takeoverRequests[1].headers["Idempotency-Key"].endsWith(":2")
  );
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Not authorized for run takeover \(FORBIDDEN\): HTTP 403 \(FORBIDDEN\): task is owned by another subject\. Only the task creator \(same subject\) may take over; no target-node selection is allowed\./
  );
  assert.equal(env.elements.get("takeoverConfirm").hidden, false);
  assert.equal(env.elements.get("takeoverConfirmCheckbox").checked, true);
  assert.equal(env.elements.get("takeoverReason").value, reason);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase HOLDING");

  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 3);
  assert.ok(
    state.takeoverRequests[2].headers["Idempotency-Key"].endsWith(":3")
  );
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Not authenticated for run takeover \(UNAUTHENTICATED\): HTTP 401 \(UNAUTHENTICATED\): trusted identity header is missing/
  );
  assert.equal(env.elements.get("takeoverConfirm").hidden, false);

  // KEY_REUSED refreshes rev 5 -> 6 and invalidates confirmation again.
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 4);
  assert.ok(
    state.takeoverRequests[3].headers["Idempotency-Key"].endsWith(":4")
  );
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Conflict \(KEY_REUSED\): the takeover idempotency key was reused with a different payload\. The task has been refreshed; reopen takeover and retry\./
  );
  assert.match(env.elements.get("taskOutput").textContent, /"rev": "6"/);
  assert.equal(env.elements.get("takeoverConfirm").hidden, true);
  assert.equal(env.elements.get("takeoverButton").disabled, false);

  // Reopen; INVALID_TASK_STATE refreshes to active RUNNING: takeover hidden,
  // task notice explains cancel/stop first, steer becomes available.
  await env.click("takeoverButton");
  env.elements.get("takeoverConfirmCheckbox").checked = true;
  env.elements.get("takeoverReason").value = reason;
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 5);
  assert.ok(
    state.takeoverRequests[4].headers["Idempotency-Key"].endsWith(":5")
  );
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Takeover is not allowed in the current task state \(INVALID_TASK_STATE\)\. Takeover requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE; stop\/cancel an active turn before takeover\. The task has been refreshed\./
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase RUNNING");
  assert.equal(env.elements.get("takeoverCard").hidden, true);
  assert.equal(env.elements.get("takeoverButton").disabled, true);
  assert.equal(env.elements.get("steerCard").hidden, false);
  assert.match(env.logText(), /Takeover failed: Takeover is not allowed/);

  for (const request of state.takeoverRequests) {
    assert.equal(request.taskId, "task-1");
    assert.equal(request.headers["X-Actor"], undefined);
    assert.equal(request.headers["X-Authenticated-Projects"], undefined);
    assert.equal(request.headers["X-Authenticated-Subject"], undefined);
    assert.equal(request.headers["X-Node-Id"], undefined);
    assert.equal(request.headers["X-Node-Token"], undefined);
  }
});

test("takeover target picker lists online project nodes, excludes the current node and adapts confirmation", async () => {
  const holding = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    currentRunNodeId: "N3",
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": holding }, approvals: {} };
  const state = revisionState([holding]);
  state.nodes = [
    nodeFixture("N3", { capabilityRef: "K1" }),
    nodeFixture("N4", { capabilityRef: "K2", harness: "claude" }),
    nodeFixture("N5", {
      online: false,
      lastSeen: "2026-12-24T08:00:00Z",
      capabilityRef: "K2",
      harness: "claude",
    }),
    nodeFixture("N6", { capabilityRef: "K3" }),
  ];
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  assert.equal(state.nodeRequests.length, 1);
  assert.equal(state.nodeRequests[0].projectId, "P9");
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverNodesAlert").hidden, true);
  assert.equal(env.elements.get("takeoverTargetNode").disabled, false);
  assert.equal(env.elements.get("takeoverRefreshNodesButton").disabled, false);
  const options = takeoverNodeOptions(env);
  assert.deepEqual(
    options.map((option) => option.value),
    ["", "N4", "N5", "N6"]
  );
  assert.equal(options[0].textContent, "Same node — fork workspace");
  assert.equal(options[0].disabled, false);
  assert.match(
    options[1].textContent,
    /^Target node N4 — workspace bundle transfer · online · last seen 2026-12-24T09:00:00Z$/
  );
  assert.equal(options[1].disabled, false);
  assert.match(
    options[2].textContent,
    /^Target node N5 — workspace bundle transfer · offline · last seen 2026-12-24T08:00:00Z$/
  );
  assert.equal(options[2].disabled, true);
  assert.equal(options[3].disabled, false);
  // The current node N3 is never offered as a cross-node duplicate.
  assert.equal(
    options.some((option) => option.value === "N3"),
    false
  );
  assert.match(
    env.elements.get("takeoverTargetInfo").textContent,
    /^Same-node takeover selected: node N3 forks the workspace via handoff \(no bundle relay\)\. 3 other project node\(s\) available for cross-node takeover\.$/
  );

  await selectTakeoverTarget(env, "N4");
  assert.equal(env.elements.get("takeoverTargetNode").value, "N4");
  assert.match(
    env.elements.get("takeoverTargetInfo").textContent,
    /^Cross-node takeover selected: source node N3 exports the workspace as a bundle → coordinator relay → target node N4 imports it before starting the new run\/thread\. Target status: online; last seen 2026-12-24T09:00:00Z\.$/
  );

  await env.click("takeoverButton");
  assert.equal(env.elements.get("takeoverConfirm").hidden, false);
  assert.equal(env.elements.get("takeoverTargetNode").disabled, true);
  assert.equal(env.elements.get("takeoverRefreshNodesButton").disabled, true);
  const crossText = env.elements.get("takeoverConfirmText").textContent;
  assert.match(
    crossText,
    /^Take over run run-1 \(epoch 1\) from source node N3 to target node N4 \(online, last seen 2026-12-24T09:00:00Z\)\?/
  );
  assert.match(crossText, /CROSS-NODE takeover \(F25 same-subject binding\)/);
  assert.match(
    crossText,
    /source node N3 exports the workspace as a bundle, uploads it to the coordinator relay, and target node N4 imports it before starting a NEW run\/thread/
  );
  assert.match(crossText, /bundle relay \(not a same-node fork\)/);
  assert.match(crossText, /goal version stays v1 unchanged/);
  assert.match(
    crossText,
    /pending approvals are superseded and in-flight controls are expired/
  );
  assert.match(crossText, /only the task creator \(same subject\) may take over/);
  assert.match(crossText, /Bundle bytes and archives are never shown/);
  assert.match(
    crossText,
    /not complete until target node N4 claims the new START_RUN/
  );
  assert.match(crossText, /EXPORT_PENDING → READY → CLAIMED/);
  assert.match(crossText, /BLOCKED fail-closed/);

  await env.click("takeoverCancelButton");
  assert.equal(env.elements.get("takeoverConfirm").hidden, true);
  assert.equal(env.elements.get("takeoverTargetNode").disabled, false);
  assert.equal(env.elements.get("takeoverTargetNode").value, "N4");

  await selectTakeoverTarget(env, "N6");
  await env.click("takeoverButton");
  assert.match(
    env.elements.get("takeoverConfirmText").textContent,
    /from source node N3 to target node N6/
  );
  await env.click("takeoverCancelButton");

  await selectTakeoverTarget(env, "");
  await env.click("takeoverButton");
  assert.match(
    env.elements.get("takeoverConfirmText").textContent,
    /Take over run run-1 \(epoch 1\) on the same node\?/
  );
  await env.click("takeoverCancelButton");

  // Nodes fetch failure keeps same-node takeover usable and offers retry.
  state.nodesError = new Error("nodes endpoint down");
  await env.click("takeoverRefreshNodesButton");
  assert.equal(env.elements.get("takeoverNodesAlert").hidden, false);
  assert.match(
    env.elements.get("takeoverNodesAlert").textContent,
    /Project nodes could not be loaded \(nodes endpoint down\); same-node takeover is still available\. Use Refresh nodes to retry\./
  );
  assert.deepEqual(
    takeoverNodeOptions(env).map((option) => option.value),
    [""]
  );
  assert.equal(env.elements.get("takeoverButton").disabled, false);
  await env.click("takeoverButton");
  assert.equal(env.elements.get("takeoverConfirm").hidden, false);
  assert.match(
    env.elements.get("takeoverConfirmText").textContent,
    /Take over run run-1 \(epoch 1\) on the same node\?/
  );
  await env.click("takeoverCancelButton");

  // Only the current node available: same-node only, no duplicate target.
  state.nodesError = null;
  state.nodes = [nodeFixture("N3")];
  await env.click("takeoverRefreshNodesButton");
  assert.equal(env.elements.get("takeoverNodesAlert").hidden, true);
  assert.deepEqual(
    takeoverNodeOptions(env).map((option) => option.value),
    [""]
  );
  assert.match(
    env.elements.get("takeoverTargetInfo").textContent,
    /No other project nodes are available for cross-node takeover \(current node: N3\)\./
  );

  state.nodes = [];
  await env.click("takeoverRefreshNodesButton");
  assert.match(
    env.elements.get("takeoverTargetInfo").textContent,
    /No other project nodes are available for cross-node takeover \(current node: N3\)\./
  );
});

test("cross-node takeover sends targetNodeId with target-specific keys and shows EXPORT_PENDING -> READY -> CLAIMED progress", async () => {
  const holding = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    currentRunNodeId: "N3",
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": holding }, approvals: {} };
  const state = revisionState([holding]);
  state.nodes = [nodeFixture("N3"), nodeFixture("N4", { capabilityRef: "K2", harness: "claude" })];
  const reason = "move run to N4 for a clean thread";
  let attempts = 0;
  state.takeoverHandler = async ({ taskId, body }) => {
    attempts += 1;
    assert.equal(taskId, "task-1");
    assert.deepEqual(Object.keys(body).sort(), [
      "epoch",
      "expectedTaskRev",
      "reason",
      "runId",
      "targetNodeId",
    ]);
    assert.equal(body.expectedTaskRev, "4");
    assert.equal(body.runId, "run-1");
    assert.equal(body.epoch, "1");
    assert.equal(body.targetNodeId, "N4");
    assert.equal(body.reason, reason);
    if (attempts === 1) throw new Error("simulated network failure");
    const queued = taskDetail({
      ...fixtures.tasks["task-1"],
      phase: "QUEUED",
      rev: "5",
      goalVersion: "1",
      currentRunId: null,
      currentRunEpoch: null,
      currentRunNodeId: null,
      latestControlCommand: null,
      latestTakeover: takeoverProgressFixture({
        state: "EXPORT_PENDING",
        reason,
      }),
      latestHandoff: null,
      approvals: [],
    });
    fixtures.tasks["task-1"] = queued;
    state.taskList[0] = queued;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        fromRunId: "run-1",
        targetNodeId: "N4",
        commandId: "cmd-exp-1",
        phase: "QUEUED",
        taskRev: "5",
        goalVersion: "1",
        reason,
        takeoverId: "takeover-1",
        state: "EXPORT_PENDING",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  await selectTakeoverTarget(env, "N4");
  await env.click("takeoverButton");
  env.elements.get("takeoverConfirmCheckbox").checked = true;
  env.elements.get("takeoverReason").value = `  ${reason}  `;
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 1);
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Takeover failed: simulated network failure/
  );
  assert.equal(env.elements.get("takeoverConfirm").hidden, false);
  assert.equal(env.elements.get("takeoverTargetNode").disabled, true);

  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 2);
  const first = state.takeoverRequests[0];
  assert.equal(
    state.takeoverRequests[1].headers["Idempotency-Key"],
    first.headers["Idempotency-Key"]
  );
  assert.deepEqual(state.takeoverRequests[1].body, first.body);
  assert.match(
    first.headers["Idempotency-Key"],
    /^ui-takeover:task-1:4:run-1:1:N4:\d+:[0-9a-f]{8}:1$/
  );
  assert.equal(first.headers["X-Node-Id"], undefined);
  assert.equal(first.headers["X-Node-Token"], undefined);

  // 202 is only EXPORT_PENDING; nothing is complete.
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
  assert.match(env.elements.get("taskOutput").textContent, /"phase": "QUEUED"/);
  assert.match(env.elements.get("taskOutput").textContent, /"rev": "5"/);
  assert.match(
    env.elements.get("taskOutput").textContent,
    /"latestTakeover": \{/
  );
  assert.equal(env.elements.get("takeoverConfirm").hidden, true);
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, true);
  assert.equal(env.elements.get("takeoverTargetNode").disabled, true);
  assert.equal(env.elements.get("takeoverRefreshNodesButton").disabled, true);
  const outcome = env.elements.get("takeoverOutcome");
  assert.equal(outcome.hidden, false);
  assert.equal(outcome.className, "alert pending");
  assert.match(
    outcome.textContent,
    /^Takeover takeover-1: EXPORT_PENDING — exporting workspace from source node N3 to target node N4 \(export command cmd-exp-1\)\. Task is QUEUED; this is not complete yet\. Awaiting workspace export\/relay and the target node's new START_RUN\./
  );
  assert.equal(outcome.dataset.takeoverId, "takeover-1");
  assert.equal(outcome.dataset.status, "EXPORT_PENDING");
  assert.equal(outcome.dataset.sourceNodeId, "N3");
  assert.equal(outcome.dataset.targetNodeId, "N4");
  assert.equal(outcome.dataset.commandId, "cmd-exp-1");
  assert.equal(outcome.dataset.taskPhase, "QUEUED");
  assert.equal(outcome.dataset.taskRev, "5");
  assert.equal(env.elements.get("takeoverProgress").hidden, false);
  assert.equal(env.elements.get("takeoverProgress").dataset.state, "EXPORT_PENDING");
  const progressSummary = env.elements.get("takeoverProgressSummary").textContent;
  assert.match(progressSummary, /takeoverId:\s*takeover-1/);
  assert.match(progressSummary, /state:\s*EXPORT_PENDING/);
  assert.match(progressSummary, /sourceNodeId:\s*N3/);
  assert.match(progressSummary, /targetNodeId:\s*N4/);
  assert.match(progressSummary, /exportCommandId:\s*cmd-exp-1/);
  assert.match(progressSummary, /reason:\s*move run to N4 for a clean thread/);
  assert.match(
    env.elements.get("takeoverState").textContent,
    /^Takeover in progress \(EXPORT_PENDING\) — exporting workspace from node N3 to node N4; task is QUEUED\. This is not complete yet/
  );
  assert.match(
    env.elements.get("taskNotice").textContent,
    /^Takeover queued: task QUEUED rev 5; cross-node EXPORT_PENDING from node N3 to target node N4 \(takeover takeover-1, export command cmd-exp-1\)\. Not complete yet; awaiting workspace export\/relay and target node claim\./
  );
  assert.equal(env.elements.get("handoffCard").hidden, true);

  await env.enableAutoRefresh();
  // READY: bundle metadata and target START_RUN are now known.
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    latestTakeover: takeoverProgressFixture({
      state: "READY",
      startCommandId: "cmd-start-2",
      bundleDigest: `sha256:${"a".repeat(64)}`,
      bundleSize: 2048,
      updatedAt: "2026-12-24T09:11:00Z",
    }),
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
  assert.equal(outcome.dataset.status, "READY");
  assert.match(
    outcome.textContent,
    /^Takeover takeover-1: READY — workspace bundle is ready \(digest sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, size 2048 bytes\) and awaiting target node N4 to claim new START_RUN cmd-start-2\. Task is QUEUED; this is not complete yet\./
  );
  assert.match(
    env.elements.get("takeoverProgressSummary").textContent,
    /startCommandId:\s*cmd-start-2/
  );
  assert.match(
    env.elements.get("takeoverProgressSummary").textContent,
    /bundleSize:\s*2048 bytes/
  );
  assert.match(
    env.elements.get("takeoverState").textContent,
    /^Takeover in progress \(READY\) — workspace bundle ready and awaiting target node N4 to claim the new START_RUN\. Task is QUEUED; this is not complete yet/
  );
  assert.equal(env.elements.get("handoffCard").hidden, true);
  assert.equal(env.elements.get("taskNotice").hidden, false);

  // CLAIMED: target claimed run-2, handoff appears; takeover is not task completion.
  fixtures.tasks["task-1"] = taskDetail({
    phase: "PREPARING",
    rev: "6",
    goalVersion: "1",
    currentRunId: "run-2",
    currentRunEpoch: "2",
    currentRunNodeId: "N4",
    latestTakeover: takeoverProgressFixture({
      state: "CLAIMED",
      startCommandId: "cmd-start-2",
      toRunId: "run-2",
      bundleDigest: `sha256:${"a".repeat(64)}`,
      bundleSize: 2048,
      updatedAt: "2026-12-24T09:12:00Z",
    }),
    latestHandoff: handoffFixture(),
    approvals: [],
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  await env.flush(20);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase PREPARING");
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(outcome.hidden, false);
  assert.equal(outcome.className, "alert pending");
  assert.equal(outcome.dataset.status, "CLAIMED");
  assert.equal(outcome.dataset.toRunId, "run-2");
  assert.match(
    outcome.textContent,
    /^Takeover takeover-1: CLAIMED — target node N4 claimed new run run-2 from source node N3 \(start command cmd-start-2\)\. Task is PREPARING; see the run handoff card for prior-run context\. Target claim is not task completion or approval\./
  );
  assert.match(
    env.elements.get("takeoverState").textContent,
    /^Latest takeover CLAIMED by target node N4 — new run run-2 is PREPARING\. This is takeover progress, not task completion or approval; see the handoff card\./
  );
  assert.equal(env.elements.get("handoffCard").hidden, false);
  assert.match(env.elements.get("handoffBadges").textContent, /run-1 → run-2/);
  assert.equal(handoffApprovalRows(env).length, 2);
  assert.equal(env.elements.get("takeoverButton").disabled, true);
  assert.equal(env.elements.get("taskNotice").hidden, true);

  // RUNNING keeps CLAIMED progress alongside the handoff.
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    phase: "RUNNING",
    rev: "7",
    currentRunId: "run-2",
    currentRunEpoch: "2",
    currentRunNodeId: "N4",
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.match(
    outcome.textContent,
    /Task is RUNNING; see the run handoff card/
  );
  assert.equal(env.elements.get("handoffCard").hidden, false);

  // Once the new run is held again, the historical CLAIMED progress stays
  // visible, but a new takeover can target another online node (N3).
  fixtures.tasks["task-1"] = taskDetail({
    phase: "HOLDING",
    rev: "8",
    goalVersion: "1",
    currentRunId: "run-2",
    currentRunEpoch: "2",
    currentRunNodeId: "N4",
    latestTakeover: takeoverProgressFixture({
      state: "CLAIMED",
      startCommandId: "cmd-start-2",
      toRunId: "run-2",
      bundleDigest: `sha256:${"a".repeat(64)}`,
      bundleSize: 2048,
    }),
    latestHandoff: handoffFixture(),
    approvals: [],
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, false);
  assert.equal(env.elements.get("takeoverTargetNode").disabled, false);
  assert.deepEqual(
    takeoverNodeOptions(env).map((option) => option.value),
    ["", "N3"]
  );
  assert.equal(env.elements.get("takeoverTargetNode").value, "");
  assert.match(
    env.elements.get("takeoverState").textContent,
    /^Active phase HOLDING — same-node takeover is available\./
  );
  assert.equal(outcome.dataset.status, "CLAIMED");
  await selectTakeoverTarget(env, "N3");
  await env.click("takeoverButton");
  assert.match(
    env.elements.get("takeoverConfirmText").textContent,
    /from source node N4 to target node N3/
  );
  await env.click("takeoverCancelButton");
});

test("cross-node TARGET_NODE_UNAVAILABLE refreshes nodes/task and keeps same-node takeover available", async () => {
  const holding = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    currentRunNodeId: "N3",
    latestControlCommand: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": holding }, approvals: {} };
  const state = revisionState([holding]);
  state.nodes = [nodeFixture("N3"), nodeFixture("N4", { capabilityRef: "K2" })];
  let attempts = 0;
  state.takeoverHandler = async ({ taskId, body }) => {
    attempts += 1;
    assert.equal(taskId, "task-1");
    if (attempts === 1) {
      assert.equal(body.targetNodeId, "N4");
      state.nodes = [
        nodeFixture("N3"),
        nodeFixture("N4", {
          online: false,
          lastSeen: "2026-12-24T08:00:00Z",
          capabilityRef: "K2",
        }),
      ];
      return {
        status: 409,
        data: { code: "TARGET_NODE_UNAVAILABLE", message: "target node is offline" },
      };
    }
    assert.equal(body.targetNodeId, "N9");
    return {
      status: 409,
      data: { code: "TARGET_NODE_UNAVAILABLE", message: "target node is unknown" },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  assert.equal(state.nodeRequests.length, 1);

  await selectTakeoverTarget(env, "N4");
  await env.click("takeoverButton");
  env.elements.get("takeoverConfirmCheckbox").checked = true;
  env.elements.get("takeoverReason").value = "move to N4";
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 1);
  assert.match(
    state.takeoverRequests[0].headers["Idempotency-Key"],
    /^ui-takeover:task-1:4:run-1:1:N4:\d+:[0-9a-f]{8}:1$/
  );
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Target node unavailable \(TARGET_NODE_UNAVAILABLE\): HTTP 409 \(TARGET_NODE_UNAVAILABLE\): target node is offline\. Choose an online target node in the same project or same-node takeover\. The task and node list have been refreshed; reopen takeover and retry\./
  );
  assert.match(
    env.elements.get("taskNotice").textContent,
    /Target node unavailable \(TARGET_NODE_UNAVAILABLE\): HTTP 409/
  );
  assert.equal(env.elements.get("takeoverConfirm").hidden, true);
  assert.equal(env.elements.get("takeoverConfirmCheckbox").checked, false);
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase HOLDING");
  assert.equal(env.elements.get("takeoverButton").disabled, false);
  assert.ok(state.nodeRequests.length >= 2, "nodes must refresh after target error");
  const offlineOptions = takeoverNodeOptions(env);
  assert.deepEqual(
    offlineOptions.map((option) => option.value),
    ["", "N4"]
  );
  assert.equal(offlineOptions[1].disabled, true);
  assert.match(offlineOptions[1].textContent, /offline · last seen 2026-12-24T08:00:00Z/);
  assert.equal(env.elements.get("takeoverTargetNode").value, "");
  assert.match(
    env.elements.get("takeoverTargetInfo").textContent,
    /^Same-node takeover selected: node N3 forks the workspace via handoff \(no bundle relay\)\./
  );

  // A stale/unknown target that the server rejects also refreshes safely.
  state.nodes = [nodeFixture("N3"), nodeFixture("N9", { capabilityRef: "K2" })];
  await env.click("takeoverRefreshNodesButton");
  await selectTakeoverTarget(env, "N9");
  await env.click("takeoverButton");
  env.elements.get("takeoverConfirmCheckbox").checked = true;
  env.elements.get("takeoverReason").value = "move to N9";
  await env.click("takeoverConfirmButton");
  assert.equal(state.takeoverRequests.length, 2);
  assert.match(
    state.takeoverRequests[1].headers["Idempotency-Key"],
    /^ui-takeover:task-1:4:run-1:1:N9:\d+:[0-9a-f]{8}:2$/
  );
  assert.match(
    env.elements.get("takeoverAlert").textContent,
    /Target node unavailable \(TARGET_NODE_UNAVAILABLE\): HTTP 409 \(TARGET_NODE_UNAVAILABLE\): target node is unknown\./
  );
  assert.equal(env.elements.get("takeoverConfirm").hidden, true);
  assert.equal(env.elements.get("takeoverTargetNode").value, "");
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase HOLDING");

  // Same-node takeover remains available after cross-node target failures.
  await env.click("takeoverButton");
  assert.equal(env.elements.get("takeoverConfirm").hidden, false);
  assert.match(
    env.elements.get("takeoverConfirmText").textContent,
    /Take over run run-1 \(epoch 1\) on the same node\?/
  );
  await env.click("takeoverCancelButton");
  assert.equal(env.elements.get("takeoverButton").disabled, false);
});

test("latestTakeover FAILED/BLOCKED, malformed and unknown progress render safely without archive data", async () => {
  const xssError = '<img src=x onerror="window.pwned=64"> bundle export rejected; BLOCKED fail-closed';
  const failed = takeoverProgressFixture({
    state: "FAILED",
    error: `${xssError} ${"E".repeat(700)}`,
    reason: `<script>window.pwned=65</script>${"Q".repeat(700)}`,
    bundleDigest: `<svg onload="window.pwned=66">`,
    bundleSize: 0,
    startCommandId: "cmd-start-2",
    exportCommandId: "cmd-exp-1",
    updatedAt: "2026-12-24T09:20:00Z",
  });
  failed.archiveBase64 = "TOP-SECRET-ARCHIVE";
  failed.bundleContent = "TOP-SECRET-BUNDLE";
  failed.rawManifest = "TOP-SECRET-MANIFEST";
  const blocked = taskDetail({
    phase: "BLOCKED",
    rev: "6",
    goalVersion: "1",
    currentRunId: null,
    currentRunEpoch: null,
    currentRunNodeId: null,
    latestControlCommand: null,
    latestTakeover: failed,
    latestHandoff: null,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": blocked }, approvals: {} };
  const state = revisionState([blocked]);
  state.nodes = [];
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase BLOCKED");
  assert.equal(env.elements.get("handoffCard").hidden, true);
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverButton").disabled, true);
  assert.equal(env.elements.get("takeoverTargetNode").disabled, true);
  assert.equal(env.elements.get("takeoverRefreshNodesButton").disabled, true);
  const outcome = env.elements.get("takeoverOutcome");
  assert.equal(outcome.hidden, false);
  assert.equal(outcome.className, "alert error");
  assert.equal(outcome.dataset.status, "FAILED");
  assert.equal(outcome.dataset.takeoverId, "takeover-1");
  assert.match(
    outcome.textContent,
    /^Takeover takeover-1: FAILED — <img src=x onerror="window\.pwned=64"> bundle export rejected; BLOCKED fail-closed /
  );
  assert.match(
    outcome.textContent,
    /Task is BLOCKED \(BLOCKED, fail-closed\); no new run was started and the workspace bundle relay did not complete\./
  );
  assert.match(
    env.elements.get("takeoverState").textContent,
    /^Latest takeover FAILED — task is BLOCKED \(BLOCKED, fail-closed\); action is unavailable\. See failure details below\./
  );
  assert.equal(env.elements.get("takeoverProgress").hidden, false);
  assert.equal(env.elements.get("takeoverProgress").dataset.state, "FAILED");
  const summary = env.elements.get("takeoverProgressSummary").textContent;
  assert.match(summary, /state:\s*FAILED/);
  assert.match(summary, /bundleSize:\s*0 bytes/);
  assert.match(summary, /startCommandId:\s*cmd-start-2/);
  assert.match(summary, /bundleDigest:\s*<svg onload="window\.pwned=66">/);
  assert.match(summary, /error:\s*<img src=x onerror="window\.pwned=64">/);

  // Bounded text + escaped XSS + no raw archive/manifest fields.
  const cardText = takeoverCardText(env);
  assert.match(cardText, /<script>window\.pwned=65<\/script>/);
  assert.match(cardText, /Q{400}/);
  assert.doesNotMatch(cardText, /Q{520}/);
  assert.match(cardText, /E{400}/);
  assert.doesNotMatch(cardText, /E{520}/);
  assert.equal(cardText.includes("TOP-SECRET-ARCHIVE"), false);
  assert.equal(cardText.includes("TOP-SECRET-BUNDLE"), false);
  assert.equal(cardText.includes("TOP-SECRET-MANIFEST"), false);
  const embedded = [
    "takeoverCard",
    "takeoverOutcome",
    "takeoverProgress",
    "takeoverProgressSummary",
    "takeoverProgressWarnings",
  ].flatMap((id) => descendants(env.elements.get(id)));
  assert.equal(
    embedded.filter((node) =>
      ["SCRIPT", "IMG", "SVG", "IFRAME"].includes(node.tagName)
    ).length,
    0
  );
  assert.match(
    env.elements.get("takeoverProgressWarnings").textContent,
    /Long takeover text fields were truncated for display\./
  );
  assert.ok(cardText.length < 40000);

  await env.enableAutoRefresh();
  // Malformed top-level latestTakeover: warning only, no crash.
  fixtures.tasks["task-1"] = taskDetail({
    phase: "QUEUED",
    rev: "7",
    goalVersion: "1",
    currentRunId: null,
    currentRunEpoch: null,
    currentRunNodeId: null,
    latestControlCommand: null,
    latestTakeover: "not-an-object",
    latestHandoff: null,
    approvals: [],
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverProgress").hidden, false);
  assert.equal(env.elements.get("takeoverProgressSummary").textContent, "");
  assert.equal(outcome.hidden, true);
  assert.equal(
    env.elements.get("takeoverProgressWarnings").textContent,
    "Takeover progress unavailable: malformed takeover data (takeover progress is not an object). No takeover fields are shown; task and handoff controls are unaffected."
  );
  assert.equal(
    env.elements.get("takeoverState").textContent,
    "Takeover progress unavailable (malformed latestTakeover data); task is QUEUED; no completion is assumed."
  );
  assert.equal(env.elements.get("takeoverButton").disabled, true);

  // Malformed sub-fields and an unknown state degrade best-effort with notices.
  fixtures.tasks["task-1"] = taskDetail({
    ...fixtures.tasks["task-1"],
    latestTakeover: {
      taskId: "task-other",
      takeoverId: "takeover-x",
      state: "WEIRD",
      sourceNodeId: "N3",
      targetNodeId: "N4",
      bundleSize: "lots",
    },
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("takeoverProgress").hidden, false);
  assert.equal(outcome.hidden, false);
  assert.equal(
    outcome.textContent,
    "Takeover takeover-x: state WEIRD — progress is not recognized; task is QUEUED; no completion is assumed."
  );
  const warnings = env.elements.get("takeoverProgressWarnings").textContent;
  assert.match(warnings, /Unknown takeover state "WEIRD"/);
  assert.match(warnings, /bundleSize was not a non-negative number and was omitted\./);
  assert.match(warnings, /takeover field\(s\) were missing or malformed and displayed as —\./);
  assert.match(
    warnings,
    /Takeover taskId task-other differs from current task task-1; shown as advisory takeover progress only\./
  );
  assert.match(
    env.elements.get("takeoverProgressSummary").textContent,
    /bundleSize:\s*—/
  );

  // Returning to a normal safe phase with latestTakeover null restores the
  // ordinary picker; progress is hidden and the current node N4 is excluded.
  state.nodes = [nodeFixture("N4"), nodeFixture("N3")];
  fixtures.tasks["task-1"] = taskDetail({
    phase: "HOLDING",
    rev: "8",
    goalVersion: "1",
    currentRunId: "run-2",
    currentRunEpoch: "2",
    currentRunNodeId: "N4",
    latestControlCommand: null,
    latestTakeover: null,
    latestHandoff: null,
    approvals: [],
  });
  state.taskList[0] = fixtures.tasks["task-1"];
  await env.tickAutoRefresh();
  assert.equal(env.elements.get("takeoverCard").hidden, false);
  assert.equal(env.elements.get("takeoverProgress").hidden, true);
  assert.equal(env.elements.get("takeoverProgressSummary").textContent, "");
  assert.equal(outcome.hidden, true);
  assert.equal(env.elements.get("takeoverButton").disabled, false);
  assert.deepEqual(
    takeoverNodeOptions(env).map((option) => option.value),
    ["", "N3"]
  );
  assert.match(
    env.elements.get("takeoverState").textContent,
    /^Active phase HOLDING — same-node takeover is available\./
  );
});

test("Goal compiler request uses baseGoal/refs, validates requirement and renders candidates/questions", async () => {
  const baseGoal = {
    instructionRef: "user-message:orig:instruction",
    allow: [],
    deny: [],
    acceptanceRefs: ["AC01", "AC02"],
    sourceRefs: [{ ref: "user-message:orig:instruction", locator: "p1" }],
  };
  const task = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    currentRunNodeId: "N3",
    goal: baseGoal,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const rawRequirement =
    "  only modify web/index.html; do not modify web/protected.js; AC01  ";
  const requirement =
    "only modify web/index.html; do not modify web/protected.js; AC01";
  const q1 = "only modify web/index.html";
  const q2 = "do not modify web/protected.js";
  const q3 = "AC01";
  const span = (quote) => ({
    start: requirement.indexOf(quote),
    end: requirement.indexOf(quote) + quote.length,
  });
  const richResponse = {
    schemaVersion: "1",
    compilerVersion: "goal-compiler/1.0",
    inputDigest: "sha256:input-digest",
    generatedAt: "2026-12-24T10:00:00Z",
    policy: "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
    requiresConfirmation: true,
    clauses: [
      compilerClauseFixture({
        candidateId: "cand-1",
        kind: "ALLOW",
        polarity: "ALLOW",
        subject: "DEVELOPMENT",
        statement: "Only modify web/index.html",
        objectRef: "path:web/index.html",
        conditions: ["only inside the isolated workspace"],
        source: {
          kind: "EXPLICIT",
          quote: q1,
          ...span(q1),
          derivedFrom: [],
        },
        confidence: "HIGH",
        rationale: "explicit allow path clause",
      }),
      compilerClauseFixture({
        candidateId: "cand-2",
        kind: "DENY",
        polarity: "DENY",
        subject: "DEVELOPMENT",
        statement: "Do not modify web/protected.js",
        objectRef: "path:web/protected.js",
        conditions: [],
        source: {
          kind: "EXPLICIT",
          quote: q2,
          ...span(q2),
          derivedFrom: [],
        },
        confidence: "HIGH",
        rationale: "explicit deny path clause",
      }),
      compilerClauseFixture({
        candidateId: "cand-3",
        kind: "DENY",
        polarity: "DENY",
        subject: "QUERY",
        statement: "No query writeback",
        objectRef: null,
        conditions: ["no writeback"],
        source: {
          kind: "IMPLIED",
          quote: "read-only query",
          start: 0,
          end: 16,
          derivedFrom: ["cand-1"],
        },
        confidence: "MEDIUM",
        rationale: "implied query read-only invariant",
      }),
      compilerClauseFixture({
        candidateId: "cand-4",
        kind: "ACCEPTANCE_REF",
        polarity: "REQUIRE",
        subject: "UNKNOWN",
        statement: "AC01",
        objectRef: null,
        conditions: [],
        source: {
          kind: "EXPLICIT",
          quote: q3,
          ...span(q3),
          derivedFrom: [],
        },
        confidence: "HIGH",
        rationale: "acceptance ref",
      }),
      compilerClauseFixture({
        candidateId: "cand-5",
        kind: "REQUIREMENT",
        polarity: "REQUIRE",
        subject: "UNKNOWN",
        statement: "protected files must remain unchanged",
        objectRef: null,
        conditions: [],
        source: {
          kind: "IMPLIED",
          quote: "",
          start: 0,
          end: 0,
          derivedFrom: ["cand-1", "cand-2"],
        },
        confidence: "MEDIUM",
        rationale: "implied invariant",
      }),
    ],
    unresolvedQuestions: [
      {
        questionId: "q-1",
        question: "Should '调度模块' map to a file-level path?",
        reason: "unmapped object",
        relatedCandidateIds: ["cand-1"],
      },
    ],
    warnings: ["Implied constraints require review."],
    suggestedGoal: compilerGoalFixture({
      instructionRef: requirement,
      acceptanceRefs: ["AC01", "AC02"],
      sourceRefs: [{ ref: "requirement", locator: "chars:0-60" }],
    }),
  };
  const minimalResponse = {
    schemaVersion: "1",
    compilerVersion: "goal-compiler/1.0",
    inputDigest: "sha256:minimal",
    generatedAt: "2026-12-24T10:01:00Z",
    policy: "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
    requiresConfirmation: true,
    clauses: [],
    unresolvedQuestions: [],
    warnings: [],
  };
  let compileAttempts = 0;
  state.compileHandler = async ({ headers, body }) => {
    compileAttempts += 1;
    assert.equal(headers["X-Actor"], "actor:U7");
    assert.equal(headers["X-Node-Id"], undefined);
    assert.equal(headers["X-Node-Token"], undefined);
    assert.equal(headers["Idempotency-Key"], undefined);
    if (compileAttempts === 1) {
      assert.equal(body.requirement, requirement);
      assert.deepEqual(body.baseGoal, baseGoal);
      assert.deepEqual(body.acceptanceRefs, ["AC01", "AC02"]);
      assert.deepEqual(body.sourceRefs, ["user-message:orig:instruction"]);
      return { data: richResponse };
    }
    assert.deepEqual(Object.keys(body), ["requirement"]);
    assert.equal(body.requirement, "compile without baseGoal");
    return { data: minimalResponse };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");

  assert.equal(env.elements.get("goalRevisionCard").hidden, false);
  assert.equal(
    env.elements.get("goalCompilerRequirement").value,
    "user-message:orig:instruction"
  );
  assert.equal(
    env.elements.get("goalCompilerCharCount").textContent,
    "29 / 8000"
  );
  assert.equal(env.elements.get("goalCompilerResults").hidden, true);
  assert.equal(env.elements.get("applySelectedClausesButton").disabled, true);
  assert.equal(env.elements.get("loadSuggestedGoalButton").disabled, true);
  const detailFetchesBefore = state.taskDetailFetches["task-1"];

  const requirementInput = env.elements.get("goalCompilerRequirement");
  requirementInput.value = rawRequirement;
  requirementInput.dispatchEvent("input", { type: "input", target: requirementInput });
  assert.equal(
    env.elements.get("goalCompilerCharCount").textContent,
    `${rawRequirement.length} / 8000`
  );
  await env.click("compileGoalButton");

  assert.equal(state.compileRequests.length, 1);
  assert.equal(state.compileRequests[0].headers["X-Actor"], "actor:U7");
  assert.equal(state.compileRequests[0].headers["Idempotency-Key"], undefined);
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.equal(
    state.taskDetailFetches["task-1"],
    detailFetchesBefore,
    "compile must not refresh the task"
  );
  assert.equal(env.elements.get("taskNotice").hidden, true);
  assert.equal(env.elements.get("goalCompilerResults").hidden, false);
  assert.equal(env.elements.get("goalCompilerAlert").hidden, true);
  assert.match(
    env.elements.get("goalCompilerPolicyBanner").textContent,
    /^Candidates only — requires confirmation \(policy CANDIDATES_ONLY_REQUIRES_CONFIRMATION\)\. This remains a candidate draft only; nothing is applied or submitted until you confirm and submit P3\./
  );
  const badges = env.elements.get("goalCompilerBadges").textContent;
  assert.match(badges, /compiler goal-compiler\/1\.0/);
  assert.match(badges, /clauses: 5/);
  assert.match(badges, /explicit: 3/);
  assert.match(badges, /implied: 2/);
  assert.match(badges, /unresolved questions: 1/);
  assert.match(badges, /warnings: 1/);
  assert.match(badges, /suggestedGoal available/);
  const summary = env.elements.get("goalCompilerSummary").textContent;
  assert.match(summary, /schemaVersion:\s*1/);
  assert.match(summary, /compilerVersion:\s*goal-compiler\/1\.0/);
  assert.match(summary, /inputDigest:\s*sha256:input-digest/);
  assert.match(summary, /generatedAt:\s*2026-12-24T10:00:00Z/);
  assert.match(summary, /policy:\s*CANDIDATES_ONLY_REQUIRES_CONFIRMATION/);
  assert.match(summary, /requiresConfirmation:\s*true/);
  assert.match(summary, /clauses:\s*5/);
  assert.match(summary, /unresolvedQuestions:\s*1/);
  assert.match(summary, /warnings:\s*1/);
  assert.match(summary, /suggestedGoal:\s*available/);
  assert.match(
    env.elements.get("goalCompilerWarnings").textContent,
    /Implied constraints require review\./
  );
  const questionRows = compilerQuestionRows(env);
  assert.equal(questionRows.length, 1);
  assert.equal(questionRows[0].dataset.questionId, "q-1");
  assert.match(
    env.elements.get("goalCompilerQuestions").textContent,
    /Unresolved questions do not block drafting; review and edit the draft before submitting P3\./
  );
  assert.match(
    questionRows[0].textContent,
    /q-1: Should '调度模块' map to a file-level path\?/
  );
  assert.match(questionRows[0].textContent, /reason: unmapped object/);
  assert.match(questionRows[0].textContent, /related: cand-1/);

  const clauseRows = compilerClauseRows(env);
  assert.equal(clauseRows.length, 5);
  const byId = Object.fromEntries(
    clauseRows.map((row) => [row.dataset.candidateId, row])
  );
  const checkboxes = compilerClauseCheckboxes(env);
  assert.equal(checkboxes.length, 3);
  const checkboxById = Object.fromEntries(
    checkboxes.map((box) => [box.dataset.candidateId, box])
  );
  assert.equal(checkboxById["cand-1"].checked, true);
  assert.equal(checkboxById["cand-1"].disabled, false);
  assert.equal(checkboxById["cand-2"].checked, true);
  assert.equal(checkboxById["cand-3"].checked, false);
  assert.equal(checkboxById["cand-3"].disabled, true);
  const cand1Text = byId["cand-1"].textContent;
  assert.match(cand1Text, /Only modify web\/index\.html/);
  assert.match(cand1Text, /objectRef:\s*path:web\/index\.html/);
  assert.match(cand1Text, /confidence:\s*HIGH/);
  assert.match(cand1Text, /source:\s*Explicit/);
  assert.match(cand1Text, /only inside the isolated workspace/);
  assert.match(cand1Text, /only modify web\/index\.html/);
  assert.match(cand1Text, /rationale:\s*explicit allow path clause/);
  assert.match(byId["cand-2"].textContent, /deny|DENY/);
  assert.match(byId["cand-2"].textContent, /path:web\/protected\.js/);
  assert.match(byId["cand-3"].textContent, /Implied/);
  assert.match(byId["cand-3"].textContent, /needs path binding/);
  assert.match(byId["cand-3"].textContent, /not path-bindable; skipped when applying/);
  assert.match(byId["cand-4"].textContent, /informational only/);
  assert.equal(byId["cand-4"].children.some((node) => node.tagName === "INPUT"), false);
  assert.match(byId["cand-5"].textContent, /Implied/);
  assert.equal(env.elements.get("goalCompilerSuggested").hidden, false);
  assert.match(
    env.elements.get("goalCompilerSuggestedSummary").textContent,
    /instructionRef:.*only modify web\/index\.html/
  );
  assert.match(
    env.elements.get("goalCompilerSuggestedSummary").textContent,
    /confirmedBy:\s*actor:U7/
  );
  assert.equal(env.elements.get("applySelectedClausesButton").disabled, false);
  assert.equal(env.elements.get("loadSuggestedGoalButton").disabled, false);

  // Local validation: no POST for empty, NUL or oversize requirements.
  for (const [badValue, expected] of [
    ["   ", /Enter a non-empty requirement before compiling candidates/],
    ["ok\u0000bad", /Requirement must not contain NUL characters\./],
    ["x".repeat(8001), /Requirement is too long: 8001 characters after trimming \(max 8000\)\./],
  ]) {
    requirementInput.value = badValue;
    await env.click("compileGoalButton");
    assert.equal(state.compileRequests.length, 1);
    assert.match(env.elements.get("goalCompilerAlert").textContent, expected);
  }

  // Invalid Goal JSON: baseGoal/refs are omitted but compilation still works.
  env.elements.get("reviseGoal").value = "{bad";
  requirementInput.value = "compile without baseGoal";
  await env.click("compileGoalButton");
  assert.equal(state.compileRequests.length, 2);
  assert.equal(env.elements.get("goalCompilerAlert").hidden, true);
  assert.equal(env.elements.get("goalCompilerResults").hidden, false);
  assert.equal(compilerClauseRows(env).length, 0);
  assert.match(
    env.elements.get("goalCompilerClauses").textContent,
    /No candidate clauses were produced\. Manual contract required; review the requirement and edit the Goal JSON manually\./
  );
  assert.equal(compilerQuestionRows(env).length, 0);
  assert.match(
    env.elements.get("goalCompilerQuestions").textContent,
    /No unresolved questions\./
  );
  assert.match(
    env.elements.get("goalCompilerBadges").textContent,
    /no suggestedGoal/
  );
  assert.equal(env.elements.get("applySelectedClausesButton").disabled, true);
  assert.equal(env.elements.get("loadSuggestedGoalButton").disabled, true);
  assert.equal(state.goalRevisionRequests.length, 0);
});

test("applying selected compiler clauses drafts into the P3 editor without submitting until P3 is clicked", async () => {
  const baseGoal = {
    instructionRef: "user-message:base:instruction",
    allow: [
      {
        clauseId: "BASE-ALLOW-1",
        sourceRef: "user-message:base:instruction#p1",
        subject: "DEVELOPMENT",
        polarity: "ALLOW",
        objectRef: "path:web/base.html",
        action: "write",
        phase: "IMPLEMENT",
        conditions: ["existing condition"],
        exceptions: [],
        confirmedBy: "actor:U7",
        verification: "AC01",
      },
    ],
    deny: [
      {
        clauseId: "BASE-DENY-1",
        sourceRef: "user-message:base:instruction#p2",
        subject: "DEVELOPMENT",
        polarity: "DENY",
        objectRef: "path:web/secret.js",
        action: "write",
        phase: "IMPLEMENT",
        conditions: [],
        exceptions: [],
        confirmedBy: "actor:U7",
        verification: "AC01",
      },
    ],
    acceptanceRefs: ["AC01"],
    sourceRefs: ["user-message:base:instruction"],
  };
  const task = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    currentRunNodeId: "N3",
    goal: baseGoal,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const requirement =
    "only modify web/index.html and deny web/protected.js; AC01; runtime runtime.js";
  const q1 = "only modify web/index.html";
  const q2 = "deny web/protected.js";
  const q3 = "AC01";
  const span = (quote) => ({
    start: requirement.indexOf(quote),
    end: requirement.indexOf(quote) + quote.length,
  });
  const response = {
    schemaVersion: "1",
    compilerVersion: "goal-compiler/1.0",
    inputDigest: "sha256:apply-digest",
    generatedAt: "2026-12-24T10:05:00Z",
    policy: "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
    requiresConfirmation: true,
    clauses: [
      compilerClauseFixture({
        candidateId: "cand-1",
        kind: "ALLOW",
        polarity: "ALLOW",
        subject: "DEVELOPMENT",
        statement: "Only modify web/index.html",
        objectRef: "path:web/index.html",
        source: { kind: "EXPLICIT", quote: q1, ...span(q1), derivedFrom: [] },
      }),
      compilerClauseFixture({
        candidateId: "cand-2",
        kind: "DENY",
        polarity: "DENY",
        subject: "DEVELOPMENT",
        statement: "Do not modify web/protected.js",
        objectRef: "path:web/protected.js",
        conditions: [],
        source: { kind: "EXPLICIT", quote: q2, ...span(q2), derivedFrom: [] },
      }),
      compilerClauseFixture({
        candidateId: "cand-3",
        kind: "ALLOW",
        polarity: "ALLOW",
        subject: "DEVELOPMENT",
        statement: "Only modify web/index.html (duplicate)",
        objectRef: "path:web/index.html",
        source: { kind: "EXPLICIT", quote: q1, ...span(q1), derivedFrom: [] },
      }),
      compilerClauseFixture({
        candidateId: "cand-4",
        kind: "DENY",
        polarity: "DENY",
        subject: "QUERY",
        statement: "No query writeback",
        objectRef: null,
        conditions: ["no writeback"],
        source: {
          kind: "IMPLIED",
          quote: "read-only query",
          start: 0,
          end: 16,
          derivedFrom: ["cand-1"],
        },
      }),
      compilerClauseFixture({
        candidateId: "cand-5",
        kind: "ALLOW",
        polarity: "ALLOW",
        subject: "RUNTIME",
        statement: "Runtime writes runtime.js",
        objectRef: "path:web/runtime.js",
        source: {
          kind: "EXPLICIT",
          quote: "runtime runtime.js",
          ...span("runtime runtime.js"),
          derivedFrom: [],
        },
      }),
      compilerClauseFixture({
        candidateId: "cand-6",
        kind: "ALLOW",
        polarity: "ALLOW",
        subject: "UNKNOWN",
        statement: "Unknown subject falls back to DEVELOPMENT",
        objectRef: "path:web/unknown.js",
        source: {
          kind: "IMPLIED",
          quote: "runtime runtime.js",
          ...span("runtime runtime.js"),
          derivedFrom: ["cand-5"],
        },
      }),
      compilerClauseFixture({
        candidateId: "cand-7",
        kind: "REQUIREMENT",
        polarity: "REQUIRE",
        subject: "UNKNOWN",
        statement: "AC01 verification",
        objectRef: null,
        conditions: [],
        source: { kind: "EXPLICIT", quote: q3, ...span(q3), derivedFrom: [] },
      }),
    ],
    unresolvedQuestions: [
      {
        questionId: "q-1",
        question: "Does 'web/protected.js' include generated files?",
        reason: "protected file scope",
        relatedCandidateIds: ["cand-2"],
      },
    ],
    warnings: [],
  };
  state.compileHandler = async ({ body }) => {
    assert.equal(body.requirement, requirement);
    assert.deepEqual(body.baseGoal, baseGoal);
    return { data: response };
  };
  state.goalRevisionHandler = async ({ taskId, body }) => {
    assert.equal(taskId, "task-1");
    assert.equal(body.expectedTaskRev, "4");
    assert.equal(body.parentGoalVersion, "1");
    assert.equal(body.reason, "Apply compiler draft");
    const queued = taskDetail({
      ...fixtures.tasks["task-1"],
      phase: "QUEUED",
      rev: "5",
      goalVersion: "2",
      currentRunId: null,
      currentRunEpoch: null,
      currentRunNodeId: null,
      goal: body.goal,
      approvals: [],
    });
    fixtures.tasks["task-1"] = queued;
    state.taskList[0] = queued;
    return {
      status: 202,
      data: {
        taskId: "task-1",
        goalVersion: "2",
        previousGoalVersion: "1",
        phase: "QUEUED",
        taskRev: "5",
        commandId: "cmd-2",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  const originalGoalText = env.elements.get("reviseGoal").value;
  const originalGoal = JSON.parse(originalGoalText);

  const requirementInput = env.elements.get("goalCompilerRequirement");
  requirementInput.value = requirement;
  await env.click("compileGoalButton");
  assert.equal(compilerClauseRows(env).length, 7);
  assert.equal(state.goalRevisionRequests.length, 0);

  // Null-objectRef clauses are disabled; forcing one alone is skipped safely.
  const checkboxes = compilerClauseCheckboxes(env);
  const byId = Object.fromEntries(
    checkboxes.map((box) => [box.dataset.candidateId, box])
  );
  for (const id of ["cand-1", "cand-2", "cand-3", "cand-5", "cand-6"]) {
    byId[id].checked = false;
  }
  byId["cand-4"].checked = true;
  await env.click("applySelectedClausesButton");
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.equal(env.elements.get("reviseGoal").value, originalGoalText);
  assert.equal(env.elements.get("goalCompilerApplyNotice").hidden, false);
  assert.equal(env.elements.get("goalCompilerApplyNotice").className, "alert warning");
  assert.match(
    env.elements.get("goalCompilerApplyNotice").textContent,
    /^No bindable ALLOW\/DENY clauses were selected \(1 selected clause\(s\) need path binding and were skipped\); nothing was changed\./
  );
  for (const id of ["cand-1", "cand-2", "cand-3", "cand-5", "cand-6"]) {
    byId[id].checked = true;
  }
  // cand-4 stays forced checked so the apply reports it as skipped.

  const detailFetchesBefore = state.taskDetailFetches["task-1"];
  await env.click("applySelectedClausesButton");
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.equal(state.taskDetailFetches["task-1"], detailFetchesBefore);
  assert.equal(fixtures.tasks["task-1"].phase, "HOLDING");
  assert.equal(fixtures.tasks["task-1"].rev, "4");
  assert.equal(env.elements.get("taskNotice").hidden, true);
  const notice = env.elements.get("goalCompilerApplyNotice");
  assert.equal(notice.hidden, false);
  assert.equal(notice.className, "alert warning");
  assert.match(
    notice.textContent,
    /^Applied 4 selected clause\(s\) to the Goal JSON draft; 1 clause\(s\) skipped because objectRef is not path-bindable; 1 duplicate clause\(s\) skipped\. Nothing has been submitted; review\/edit the draft and click Revise goal \(P3\) to submit\. Unresolved questions remain \(1\); review and edit before submitting\./
  );
  assert.match(
    env.logText(),
    /Applied 4 Goal compiler clause\(s\) to the P3 draft \(not submitted\)\./
  );
  const draft = JSON.parse(env.elements.get("reviseGoal").value);
  assert.equal(draft.instructionRef, baseGoal.instructionRef);
  assert.deepEqual(draft.acceptanceRefs, ["AC01"]);
  assert.deepEqual(draft.sourceRefs, ["user-message:base:instruction"]);
  assert.equal(draft.allow.length, 4);
  assert.equal(draft.deny.length, 2);
  assert.deepEqual(draft.allow[0], baseGoal.allow[0]);
  assert.deepEqual(draft.deny[0], baseGoal.deny[0]);
  const allowByClause = Object.fromEntries(
    draft.allow.map((entry) => [entry.clauseId, entry])
  );
  const denyByClause = Object.fromEntries(
    draft.deny.map((entry) => [entry.clauseId, entry])
  );
  assert.equal(Boolean(allowByClause["cand-3"]), false);
  assert.equal(Boolean(denyByClause["cand-4"]), false);
  assert.deepEqual(allowByClause["cand-1"], {
    clauseId: "cand-1",
    sourceRef: `requirement#${span(q1).start}-${span(q1).end}`,
    subject: "DEVELOPMENT",
    polarity: "ALLOW",
    objectRef: "path:web/index.html",
    action: "write",
    phase: "IMPLEMENT",
    conditions: [
      "only inside the isolated workspace",
      "protected files must remain unchanged",
    ],
    exceptions: [],
    confirmedBy: "actor:U7",
    verification: "AC01",
  });
  assert.equal(allowByClause["cand-5"].subject, "RUNTIME");
  assert.equal(allowByClause["cand-5"].objectRef, "path:web/runtime.js");
  assert.equal(allowByClause["cand-6"].subject, "DEVELOPMENT");
  assert.equal(allowByClause["cand-6"].objectRef, "path:web/unknown.js");
  assert.deepEqual(denyByClause["cand-2"], {
    clauseId: "cand-2",
    sourceRef: `requirement#${span(q2).start}-${span(q2).end}`,
    subject: "DEVELOPMENT",
    polarity: "DENY",
    objectRef: "path:web/protected.js",
    action: "write",
    phase: "IMPLEMENT",
    conditions: [
      "only inside the isolated workspace",
      "protected files must remain unchanged",
    ],
    exceptions: [],
    confirmedBy: "actor:U7",
    verification: "AC01",
  });

  // Draft survives auto-refresh; invalid base JSON blocks apply without edits.
  await env.enableAutoRefresh();
  assert.equal(
    JSON.stringify(JSON.parse(env.elements.get("reviseGoal").value)),
    JSON.stringify(draft)
  );
  const draftText = env.elements.get("reviseGoal").value;
  env.elements.get("reviseGoal").value = "{bad";
  await env.click("applySelectedClausesButton");
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.match(
    env.elements.get("goalCompilerAlert").textContent,
    /A valid base Goal JSON is required to apply selected clauses \(Goal JSON is invalid:/
  );
  assert.equal(env.elements.get("reviseGoal").value, "{bad");
  env.elements.get("reviseGoal").value = draftText;

  // P3 submit still works after the draft; nothing was submitted before this click.
  env.elements.get("reviseReason").value = "Apply compiler draft";
  await env.click("reviseGoalButton");
  assert.equal(state.goalRevisionRequests.length, 1);
  const p3 = state.goalRevisionRequests[0];
  assert.deepEqual(p3.body.goal, draft);
  assert.equal(p3.body.expectedTaskRev, "4");
  assert.equal(p3.body.parentGoalVersion, "1");
  assert.equal(p3.body.reason, "Apply compiler draft");
  assert.match(p3.headers["Idempotency-Key"], /^ui-goal:task-1:4:1:/);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
  assert.match(env.elements.get("taskOutput").textContent, /"goalVersion": "2"/);
  assert.equal(env.elements.get("goalRevisionCard").hidden, true);
  assert.equal(env.elements.get("goalCompilerResults").hidden, true);
  assert.equal(env.elements.get("goalCompilerRequirement").value, "");
  assert.match(env.elements.get("taskNotice").textContent, /Goal revised to v2/);
});

test("suggestedGoal loads only on explicit click, warns on unresolved questions and rejects invalid drafts", async () => {
  const baseGoal = {
    instructionRef: "user-message:base:suggest",
    allow: [],
    deny: [],
    acceptanceRefs: ["AC01"],
    sourceRefs: ["user-message:base:suggest"],
  };
  const task = taskDetail({
    phase: "WAITING_DECISION",
    rev: "5",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    currentRunNodeId: "N3",
    goal: baseGoal,
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const suggested = {
    ...compilerGoalFixture({
      instructionRef: "suggested draft requirement",
      acceptanceRefs: ["AC01"],
      sourceRefs: [{ ref: "requirement", locator: "chars:0-25" }],
    }),
    digest: "sha256:should-not-be-loaded",
  };
  const { digest: _digest, ...suggestedWithoutDigest } = suggested;
  let compileAttempt = 0;
  state.compileHandler = async () => {
    compileAttempt += 1;
    if (compileAttempt === 1) {
      return {
        data: {
          schemaVersion: "1",
          compilerVersion: "goal-compiler/1.0",
          inputDigest: "sha256:suggest",
          generatedAt: "2026-12-24T10:10:00Z",
          policy: "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
          requiresConfirmation: true,
          clauses: [
            compilerClauseFixture({
              candidateId: "cand-1",
              source: {
                kind: "EXPLICIT",
                quote: "only modify web/index.html",
                start: 0,
                end: 26,
                derivedFrom: [],
              },
            }),
          ],
          unresolvedQuestions: [
            {
              questionId: "q-1",
              question: "Confirm the protected file scope before submitting.",
              reason: "ambiguous scope",
              relatedCandidateIds: ["cand-1"],
            },
          ],
          warnings: ["Suggested goal is advisory."],
          suggestedGoal: suggested,
        },
      };
    }
    return {
      data: {
        schemaVersion: "1",
        compilerVersion: "goal-compiler/1.0",
        inputDigest: "sha256:invalid-suggest",
        generatedAt: "2026-12-24T10:11:00Z",
        policy: "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
        requiresConfirmation: true,
        clauses: [],
        unresolvedQuestions: [],
        warnings: [],
        suggestedGoal: { instructionRef: "incomplete" },
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  const originalGoalText = env.elements.get("reviseGoal").value;
  env.elements.get("goalCompilerRequirement").value = "suggest a draft";
  await env.click("compileGoalButton");
  await env.flush(20);

  assert.equal(state.goalRevisionRequests.length, 0);
  assert.equal(env.elements.get("goalCompilerSuggested").hidden, false);
  assert.match(
    env.elements.get("goalCompilerBadges").textContent,
    /suggestedGoal available/
  );
  assert.match(
    env.elements.get("goalCompilerSuggestedSummary").textContent,
    /instructionRef:.*suggested draft requirement/
  );
  assert.equal(env.elements.get("loadSuggestedGoalButton").disabled, false);
  // Nothing loaded automatically.
  assert.equal(env.elements.get("reviseGoal").value, originalGoalText);

  await env.click("loadSuggestedGoalButton");
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.equal(env.elements.get("taskNotice").hidden, true);
  assert.equal(JSON.parse(env.elements.get("reviseGoal").value).digest, undefined);
  assert.deepEqual(
    JSON.parse(env.elements.get("reviseGoal").value),
    suggestedWithoutDigest
  );
  const notice = env.elements.get("goalCompilerApplyNotice");
  assert.equal(notice.hidden, false);
  assert.equal(notice.className, "alert warning");
  assert.match(
    notice.textContent,
    /^Loaded suggested Goal draft into the Goal JSON editor\. Nothing has been submitted; review\/edit it and click Revise goal \(P3\) to submit\. Unresolved questions remain \(1\); review and edit before submitting\./
  );
  assert.match(
    env.logText(),
    /Loaded suggested Goal draft into the P3 editor \(not submitted\)\./
  );

  await env.enableAutoRefresh();
  assert.deepEqual(
    JSON.parse(env.elements.get("reviseGoal").value),
    suggestedWithoutDigest
  );

  // Invalid/incomplete suggestedGoal: button disabled, click loads nothing.
  env.elements.get("goalCompilerRequirement").value = "produce invalid suggestion";
  await env.click("compileGoalButton");
  await env.flush(20);
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.match(
    env.elements.get("goalCompilerBadges").textContent,
    /suggestedGoal invalid/
  );
  assert.equal(env.elements.get("goalCompilerSuggested").hidden, false);
  assert.match(
    env.elements.get("goalCompilerSuggestedSummary").textContent,
    /Suggested goal draft is unavailable: suggestedGoal does not have the required P3 goal shape/
  );
  assert.equal(env.elements.get("loadSuggestedGoalButton").disabled, true);
  assert.equal(env.elements.get("applySelectedClausesButton").disabled, true);
  const beforeInvalidLoad = env.elements.get("reviseGoal").value;
  await env.click("loadSuggestedGoalButton");
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.equal(env.elements.get("reviseGoal").value, beforeInvalidLoad);
  assert.match(
    env.elements.get("goalCompilerAlert").textContent,
    /Suggested goal draft cannot be loaded \(suggestedGoal does not have the required P3 goal shape/
  );
});

test("Goal compiler bounds, malformed entries, escaping and raw-field omission stay safe", async () => {
  const xss = '<img src=x onerror="window.pwned=101">';
  const script = "<script>window.pwned=102</script>";
  const clauses = Array.from({ length: 70 }, (_, index) =>
    compilerClauseFixture({
      candidateId: `cand-${index + 1}`,
      kind: index % 2 === 0 ? "ALLOW" : "DENY",
      polarity: index % 2 === 0 ? "ALLOW" : "DENY",
      subject: index === 0 ? "DEVELOPMENT" : "UNKNOWN",
      statement: `${xss} clause ${index + 1}`,
      objectRef: `path:web/file-${index + 1}.html`,
      conditions: [`${xss} condition ${index + 1}`, "C".repeat(300)],
      source: {
        kind: index === 0 ? "IMPLIED" : "EXPLICIT",
        quote: `${script}${"Q".repeat(1500)}`,
        start: index,
        end: index + 1,
        derivedFrom: [`${xss} derived ${index + 1}`],
      },
      confidence: "MEDIUM",
      rationale: `<svg onload="window.pwned=103">${"R".repeat(1500)}`,
    })
  );
  const questions = Array.from({ length: 40 }, (_, index) => ({
    questionId: `q-${index + 1}`,
    question: `${xss} question ${index + 1}`,
    reason: `${script} reason ${index + 1}`,
    relatedCandidateIds: [`cand-${index + 1}`],
  }));
  const warnings = Array.from(
    { length: 40 },
    (_, index) => `${xss} warning W${index + 1} ${"W".repeat(600)}`
  );
  const response = {
    schemaVersion: "1",
    compilerVersion: "goal-compiler/1.0",
    inputDigest: "sha256:bounds",
    generatedAt: "2026-12-24T10:20:00Z",
    policy: "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
    requiresConfirmation: true,
    clauses,
    unresolvedQuestions: questions,
    warnings,
    suggestedGoal: compilerGoalFixture({
      instructionRef: `${xss} suggested instruction`,
      allow: [],
      deny: [],
      acceptanceRefs: ["AC01"],
      sourceRefs: [{ ref: "requirement", locator: "chars:0-10" }],
    }),
    prompt: "TOP-SECRET-PROMPT",
    rawRequirement: "TOP-SECRET-RAW-REQUIREMENT",
    model: "external-model-should-not-show",
  };
  response.extra = "TOP-SECRET-EXTRA";
  const task = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    currentRunNodeId: "N3",
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  let compileCall = 0;
  state.compileHandler = async () => {
    compileCall += 1;
    if (compileCall === 1) return { data: response };
    return { data: "not-a-response-object" };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  env.elements.get("goalCompilerRequirement").value = "bounds and escaping";
  await env.click("compileGoalButton");

  assert.equal(compilerClauseRows(env).length, 64);
  assert.equal(compilerQuestionRows(env).length, 32);
  const text = compilerText(env);
  assert.match(text, /Showing the first 64 of 70 candidate clauses \(bounded display\)\./);
  assert.match(text, /Showing the first 32 of 40 unresolved questions \(bounded display\)\./);
  assert.match(text, /Showing the first 32 of 40 compiler warnings \(bounded display\)\./);
  assert.match(text, /Long compiler text fields were truncated for display\./);
  assert.equal(text.includes("cand-65"), false);
  assert.equal(text.includes("q-33"), false);
  assert.equal(text.includes("W33"), false);
  assert.match(text, /<img src=x onerror="window\.pwned=101"> clause 1/);
  assert.match(text, /<script>window\.pwned=102<\/script>/);
  assert.match(text, /<svg onload="window\.pwned=103">/);
  assert.match(text, /<img src=x onerror="window\.pwned=101"> suggested instruction/);
  assert.match(text, /R{900}/);
  assert.doesNotMatch(text, /R{1100}/);
  assert.match(text, /Q{900}/);
  assert.doesNotMatch(text, /Q{1100}/);
  assert.match(text, /W{450}/);
  assert.doesNotMatch(text, /W{540}/);
  for (const secret of [
    "TOP-SECRET-PROMPT",
    "TOP-SECRET-RAW-REQUIREMENT",
    "TOP-SECRET-EXTRA",
    "external-model-should-not-show",
  ]) {
    assert.equal(text.includes(secret), false, `raw compiler field leaked: ${secret}`);
  }
  const embedded = [
    "goalCompilerPanel",
    "goalCompilerAlert",
    "goalCompilerPolicyBanner",
    "goalCompilerBadges",
    "goalCompilerSummary",
    "goalCompilerWarnings",
    "goalCompilerQuestions",
    "goalCompilerClauses",
    "goalCompilerSuggestedSummary",
    "goalCompilerApplyNotice",
  ].flatMap((id) => descendants(env.elements.get(id)));
  assert.equal(
    embedded.filter((node) =>
      ["SCRIPT", "IMG", "SVG", "IFRAME"].includes(node.tagName)
    ).length,
    0
  );
  assert.ok(text.length < 500000);
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.equal(env.elements.get("compileGoalButton").disabled, false);

  // Malformed top-level response is rejected without touching the task.
  env.elements.get("goalCompilerRequirement").value = "malformed response";
  await env.click("compileGoalButton");
  assert.equal(env.elements.get("goalCompilerAlert").hidden, false);
  assert.match(
    env.elements.get("goalCompilerAlert").textContent,
    /Goal compiler returned malformed data \(response is not an object\); no candidates were loaded\. Nothing was changed\./
  );
  assert.equal(env.elements.get("goalCompilerResults").hidden, true);
  assert.equal(state.goalRevisionRequests.length, 0);
});

test("Goal compiler errors map cleanly, stay stateless, and trusted mode sends no browser identity/node headers", async () => {
  const task = taskDetail({
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    currentRunNodeId: "N3",
    approvals: [],
  });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  const failures = [
    {
      status: 400,
      data: { code: "INVALID_REQUEST", message: "baseGoal is invalid" },
      expected:
        /Goal compiler rejected the request \(INVALID_REQUEST\): HTTP 400 \(INVALID_REQUEST\): baseGoal is invalid\. Fix the requirement or base Goal and retry\./,
    },
    {
      status: 401,
      data: { code: "UNAUTHENTICATED", message: "verified external identity is required" },
      expected:
        /Not authenticated for Goal compiler \(UNAUTHENTICATED\): HTTP 401 \(UNAUTHENTICATED\): verified external identity is required\./,
    },
    {
      status: 403,
      data: { code: "FORBIDDEN", message: "edge blocked route" },
      expected:
        /Goal compiler is unavailable or forbidden \(FORBIDDEN\): HTTP 403 \(FORBIDDEN\): edge blocked route\. In trusted deployments the web and edge allowlist must expose POST \/api\/v1\/goals\/compile; the task has not changed\./,
    },
    {
      status: 404,
      data: { code: "NOT_FOUND", message: "route not found" },
      expected:
        /Goal compiler is unavailable on this deployment \(HTTP 404 NOT_FOUND\): HTTP 404 \(NOT_FOUND\): route not found\. The route may be missing or legacy and the coordinator may not yet expose POST \/v1\/goals\/compile; the task has not changed\./,
    },
    {
      status: 413,
      data: { code: "REQUEST_TOO_LARGE", message: "payload exceeds limit" },
      expected:
        /Goal compiler request is too large \(REQUEST_TOO_LARGE\): HTTP 413 \(REQUEST_TOO_LARGE\): payload exceeds limit\. Shorten the requirement or base Goal and retry\./,
    },
  ];
  let attempt = 0;
  state.compileHandler = async () => {
    if (attempt < failures.length) {
      const failure = failures[attempt];
      attempt += 1;
      return { status: failure.status, data: failure.data };
    }
    if (attempt === failures.length) {
      attempt += 1;
      throw new Error("offline network failure");
    }
    return {
      status: 200,
      data: {
        schemaVersion: "1",
        compilerVersion: "goal-compiler/1.0",
        inputDigest: "sha256:ok",
        generatedAt: "2026-12-24T10:30:00Z",
        policy: "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
        requiresConfirmation: true,
        clauses: [],
        unresolvedQuestions: [],
        warnings: [],
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  const detailFetchesBefore = state.taskDetailFetches["task-1"];
  const outputBefore = env.elements.get("taskOutput").textContent;
  env.elements.get("goalCompilerRequirement").value = "error paths";

  for (const failure of failures) {
    const before = state.compileRequests.length;
    await env.click("compileGoalButton");
    assert.equal(state.compileRequests.length, before + 1);
    assert.equal(env.elements.get("goalCompilerAlert").hidden, false);
    assert.match(env.elements.get("goalCompilerAlert").textContent, failure.expected);
    assert.equal(env.elements.get("goalCompilerResults").hidden, true);
    assert.equal(env.elements.get("goalCompilerApplyNotice").hidden, true);
    assert.equal(env.elements.get("compileGoalButton").disabled, false);
    assert.equal(state.goalRevisionRequests.length, 0);
    assert.equal(state.taskDetailFetches["task-1"], detailFetchesBefore);
    assert.equal(env.elements.get("taskOutput").textContent, outputBefore);
    assert.equal(env.elements.get("taskNotice").hidden, true);
  }

  // Network failure.
  await env.click("compileGoalButton");
  assert.match(
    env.elements.get("goalCompilerAlert").textContent,
    /^Goal compiler request failed: offline network failure\. Nothing was changed; retry when connected\./
  );
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.equal(env.elements.get("taskOutput").textContent, outputBefore);

  // A subsequent success clears the alert and shows results; still no P3 submit.
  await env.click("compileGoalButton");
  assert.equal(env.elements.get("goalCompilerAlert").hidden, true);
  assert.equal(env.elements.get("goalCompilerResults").hidden, false);
  assert.match(
    env.elements.get("goalCompilerClauses").textContent,
    /No candidate clauses were produced\. Manual contract required/
  );
  assert.equal(state.goalRevisionRequests.length, 0);
  assert.equal(state.taskDetailFetches["task-1"], detailFetchesBefore);
  assert.equal(env.elements.get("taskOutput").textContent, outputBefore);

  // Trusted mode: browser sends no identity/node spoof headers; compile works.
  const trustedState = revisionState([task]);
  trustedState.compileHandler = async ({ headers, body }) => {
    assert.equal(headers["X-Actor"], undefined);
    assert.equal(headers["X-Authenticated-Subject"], undefined);
    assert.equal(headers["X-Authenticated-Projects"], undefined);
    assert.equal(headers["X-Node-Id"], undefined);
    assert.equal(headers["X-Node-Token"], undefined);
    assert.equal(body.requirement, "trusted compile");
    return {
      status: 200,
      data: {
        schemaVersion: "1",
        compilerVersion: "goal-compiler/1.0",
        inputDigest: "sha256:trusted",
        generatedAt: "2026-12-24T10:31:00Z",
        policy: "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
        requiresConfirmation: true,
        clauses: [],
        unresolvedQuestions: [],
        warnings: [],
      },
    };
  };
  const trustedEnv = createClient(routeFixtures(fixtures, trustedState), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U7",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
      },
    },
  });
  await trustedEnv.start();
  trustedEnv.elements.get("taskId").value = "task-1";
  await trustedEnv.click("loadTask");
  trustedEnv.elements.get("goalCompilerRequirement").value = "trusted compile";
  await trustedEnv.click("compileGoalButton");
  assert.equal(trustedState.compileRequests.length, 1);
  assert.equal(trustedState.goalRevisionRequests.length, 0);
  assert.equal(trustedEnv.elements.get("goalCompilerAlert").hidden, true);
  assert.equal(trustedEnv.elements.get("goalCompilerResults").hidden, false);
});

test("scenario pack selector loads catalog, prefills templates, preserves custom drafts and refreshes safely", async () => {
  const frontend = scenarioPackFixture({
    id: "frontend-change",
    version: "1.0.0",
    name: "Frontend change",
    riskLevel: "MEDIUM",
  });
  const controlledRequirement =
    "Modify only ac/timeline_query.py and its tests for the controlled fix.";
  const controlled = scenarioPackFixture({
    id: "controlled-fix",
    version: "1.2.0",
    name: "Controlled fix",
    description: "Scoped bug fix and tests with protected core modules denied.",
    riskLevel: "HIGH",
    tags: ["fix", "tests"],
    defaultInstruction: controlledRequirement,
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    goalTemplate: {
      instructionRef: controlledRequirement,
      allow: [
        {
          clauseId: "SC-ALLOW-FIX",
          sourceRef: "scenario:controlled-fix@1.2.0:instruction#p1",
          subject: "DEVELOPMENT",
          polarity: "ALLOW",
          objectRef: "path:ac/timeline_query.py",
          action: "write",
          phase: "IMPLEMENT",
          conditions: ["only inside the isolated workspace"],
          exceptions: [],
          confirmedBy: "actor:U7",
          verification: "AC01",
        },
      ],
      deny: [
        {
          clauseId: "SC-DENY-CORE",
          sourceRef: "scenario:controlled-fix@1.2.0:instruction#p1",
          subject: "DEVELOPMENT",
          polarity: "DENY",
          objectRef: "path:ac/store.py",
          action: "write",
          phase: "IMPLEMENT",
          conditions: [],
          exceptions: [],
          confirmedBy: "actor:U7",
          verification: "AC01",
        },
      ],
      acceptanceRefs: ["AC01", "AC02"],
      sourceRefs: ["scenario:controlled-fix@1.2.0:instruction"],
    },
  });
  const readonly = scenarioPackFixture({
    id: "read-only-query",
    version: "0.9.0",
    name: "Read-only query",
    description: "Read-only query analysis without writeback.",
    riskLevel: "LOW",
    tags: ["query", "read-only"],
    goalTemplate: {
      instructionRef: "scenario:read-only-query@0.9.0:instruction",
      allow: [],
      deny: [
        {
          clauseId: "SC-DENY-WRITEBACK",
          sourceRef: "scenario:read-only-query@0.9.0:instruction#p1",
          subject: "RUNTIME",
          polarity: "DENY",
          objectRef: "datastore:business-rows",
          action: "write",
          phase: "RUNTIME",
          conditions: [],
          exceptions: [],
          confirmedBy: "actor:U7",
          verification: "AC01",
        },
      ],
      acceptanceRefs: ["AC01"],
      sourceRefs: ["scenario:read-only-query@0.9.0:instruction"],
    },
  });
  const xssPack = scenarioPackFixture({
    id: "xss-pack",
    version: "0.1.0",
    name: '<img src=x onerror="window.pwned=201"> XSS pack',
    description: '<script>window.pwned=202</script> description',
    riskLevel: "HIGH",
    tags: ['<svg onload="window.pwned=203">'],
    defaultInstruction:
      '<iframe src="javascript:alert(204)"> requirement text',
    acceptanceNote: '<img src=x onerror="window.pwned=205"> acceptance note',
    goalTemplate: {
      instructionRef: "scenario:xss-pack@0.1.0:instruction",
      allow: [],
      deny: [],
      acceptanceRefs: ["AC01"],
      sourceRefs: ["scenario:xss-pack@0.1.0:instruction"],
    },
  });
  const task = taskDetail({ phase: "HOLDING", approvals: [] });
  const fixtures = { tasks: { "task-1": task }, approvals: {} };
  const state = revisionState([task]);
  state.scenarioPacks = [readonly, frontend, xssPack, controlled];
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();

  assert.equal(state.scenarioPackRequests.length, 1);
  assert.equal(state.scenarioPackRequests[0].headers["X-Actor"], "actor:U7");
  assert.equal(state.scenarioPackRequests[0].headers["X-Node-Id"], undefined);
  assert.equal(state.scenarioPackRequests[0].headers["X-Node-Token"], undefined);
  const select = env.elements.get("scenarioPackSelect");
  assert.equal(select.disabled, false);
  assert.equal(select.value, "");
  assert.deepEqual(
    scenarioPackOptions(env).map((option) => option.value),
    ["", "controlled-fix", "frontend-change", "read-only-query", "xss-pack"]
  );
  const frontendOption = scenarioPackOptions(env).find(
    (option) => option.value === "frontend-change"
  );
  assert.equal(
    frontendOption.textContent,
    "Frontend change (frontend-change@1.0.0, risk MEDIUM)"
  );
  assert.match(
    env.elements.get("scenarioPackStatus").textContent,
    /^4 scenario template\(s\) loaded; Custom \/ none is the default\.$/
  );
  assert.equal(env.elements.get("scenarioPackDetail").hidden, true);
  assert.equal(env.elements.get("scenarioPackAlert").hidden, true);
  assert.equal(env.elements.get("createTaskAlert").hidden, true);
  assert.equal(state.createRequests.length, 0);
  const initialGoal = env.elements.get("goal").value;
  assert.match(initialGoal, /"instructionRef":/);
  assert.notEqual(initialGoal, JSON.stringify(frontend.goalTemplate, null, 2));

  // A user-edited custom draft is snapshotted while Custom is selected.
  const customDraft = JSON.stringify(
    {
      instructionRef: "custom user requirement",
      allow: [],
      deny: [],
      acceptanceRefs: ["AC01"],
      sourceRefs: ["user-message:custom"],
    },
    null,
    2
  );
  const goalInput = env.elements.get("goal");
  goalInput.value = customDraft;
  goalInput.dispatchEvent("input", { type: "input", target: goalInput });

  await selectScenarioPack(env, "frontend-change");
  assert.equal(select.value, "frontend-change");
  const frontendDraft = scenarioPrefillDraft(frontend);
  assert.equal(
    goalInput.value,
    JSON.stringify(frontendDraft, null, 2)
  );
  const frontendParsed = JSON.parse(goalInput.value);
  assert.equal(frontendParsed.instructionRef, frontend.defaultInstruction);
  assert.notEqual(
    frontendParsed.instructionRef,
    frontend.goalTemplate.instructionRef
  );
  assert.deepEqual(frontendParsed.allow, frontend.goalTemplate.allow);
  assert.deepEqual(frontendParsed.deny, frontend.goalTemplate.deny);
  assert.deepEqual(
    frontendParsed.acceptanceRefs,
    frontend.goalTemplate.acceptanceRefs
  );
  assert.deepEqual(frontendParsed.sourceRefs, frontend.goalTemplate.sourceRefs);
  assert.equal(env.elements.get("scenarioPackDetail").hidden, false);
  assert.equal(
    env.elements.get("scenarioPackTemplateNote").textContent,
    "Starting point only: the template pre-fills the Goal JSON for review and editing, with instructionRef set from the pack requirement (defaultInstruction) and the remaining goalTemplate fields preserved; it is not permission or approval and nothing is submitted until you click Create task. The task goal remains authoritative and the scenario origin is advisory."
  );
  assert.match(
    env.elements.get("scenarioPackBadges").textContent,
    /risk MEDIUM/
  );
  assert.match(
    env.elements.get("scenarioPackBadges").textContent,
    /frontend-change@1\.0\.0/
  );
  assert.match(env.elements.get("scenarioPackBadges").textContent, /frontend/);
  assert.match(
    env.elements.get("scenarioPackDescription").textContent,
    /Controlled frontend\/page edit template\./
  );
  assert.match(
    env.elements.get("scenarioPackRequirement").textContent,
    /Requirement: Modify only web\/index\.html for the controlled frontend change\./
  );
  assert.match(
    env.elements.get("scenarioPackAcceptance").textContent,
    /Acceptance refs bind to the deployment verifier packs; review before use\./
  );
  assert.match(
    env.elements.get("scenarioPackApproval").textContent,
    /correction required · final required · maker-checker: off · approvals required: 1 \(metadata only\)/
  );
  assert.equal(env.elements.get("createMakerChecker").disabled, true);
  assert.equal(env.elements.get("createMakerChecker").checked, false);
  assert.match(
    env.elements.get("createMakerCheckerHint").textContent,
    /maker-checker off/
  );
  assert.equal(
    env.elements.get("scenarioPackDetail").dataset.packId,
    "frontend-change"
  );
  assert.equal(
    env.elements.get("scenarioPackDetail").dataset.riskLevel,
    "MEDIUM"
  );
  assert.equal(state.createRequests.length, 0);
  assert.match(
    env.logText(),
    /Applied scenario template Frontend change \(frontend-change@1\.0\.0\) to the Goal JSON draft; review\/edit before creating the task\./
  );

  // Selecting another pack overwrites with the newly selected template.
  await selectScenarioPack(env, "controlled-fix");
  assert.equal(
    goalInput.value,
    JSON.stringify(controlled.goalTemplate, null, 2)
  );
  assert.equal(
    JSON.parse(goalInput.value).instructionRef,
    controlledRequirement
  );
  assert.equal(env.elements.get("scenarioPackDetail").dataset.riskLevel, "HIGH");
  assert.match(
    env.elements.get("scenarioPackApproval").textContent,
    /maker-checker: required · approvals required: 1 \(metadata only\)/
  );
  assert.equal(env.elements.get("createMakerChecker").disabled, true);
  assert.equal(env.elements.get("createMakerChecker").checked, true);
  assert.match(
    env.elements.get("createMakerCheckerHint").textContent,
    /maker-checker required/
  );
  const controlledRisk = descendants(env.elements.get("scenarioPackBadges")).find(
    (node) => node.textContent === "risk HIGH"
  );
  assert.ok(controlledRisk);
  assert.match(controlledRisk.className, /badge phase warn/);
  assert.match(
    env.elements.get("scenarioPackBadges").textContent,
    /controlled-fix@1\.2\.0/
  );
  assert.match(
    env.elements.get("scenarioPackRequirement").textContent,
    /Requirement: Modify only ac\/timeline_query\.py and its tests for the controlled fix\./
  );

  // Custom restores the original user draft instead of the template.
  await selectScenarioPack(env, "");
  assert.equal(select.value, "");
  assert.equal(goalInput.value, customDraft);
  assert.equal(env.elements.get("scenarioPackDetail").hidden, true);
  assert.equal(env.elements.get("createMakerChecker").disabled, false);
  assert.equal(env.elements.get("createMakerChecker").checked, false);
  assert.match(
    env.elements.get("createMakerCheckerHint").textContent,
    /Custom task policy: maker-checker off/
  );
  assert.match(
    env.logText(),
    /Scenario template cleared; custom Goal draft restored\/kept\./
  );
  assert.equal(state.createRequests.length, 0);

  // Switching back to a pack still prefills; editing then switching Custom
  // restores the custom snapshot.
  await selectScenarioPack(env, "read-only-query");
  assert.equal(
    goalInput.value,
    JSON.stringify(scenarioPrefillDraft(readonly), null, 2)
  );
  const readonlyParsed = JSON.parse(goalInput.value);
  assert.equal(readonlyParsed.instructionRef, readonly.defaultInstruction);
  assert.notEqual(
    readonlyParsed.instructionRef,
    readonly.goalTemplate.instructionRef
  );
  assert.deepEqual(readonlyParsed.allow, readonly.goalTemplate.allow);
  assert.deepEqual(readonlyParsed.deny, readonly.goalTemplate.deny);
  const lowRisk = descendants(env.elements.get("scenarioPackBadges")).find(
    (node) => node.textContent === "risk LOW"
  );
  assert.ok(lowRisk);
  assert.match(lowRisk.className, /badge muted/);
  await selectScenarioPack(env, "");
  assert.equal(goalInput.value, customDraft);

  // Template HTML is rendered literally; no elements are injected.
  await selectScenarioPack(env, "xss-pack");
  const detailText = scenarioDetailText(env);
  assert.match(detailText, /<img src=x onerror="window\.pwned=201">/);
  assert.match(detailText, /<script>window\.pwned=202<\/script>/);
  assert.match(detailText, /<iframe src="javascript:alert\(204\)">/);
  assert.match(detailText, /<img src=x onerror="window\.pwned=205">/);
  const injected = [
    ...descendants(env.elements.get("scenarioPackSelect")),
    ...descendants(env.elements.get("scenarioPackDetail")),
  ].filter((node) =>
    ["SCRIPT", "IMG", "SVG", "IFRAME"].includes(node.tagName)
  );
  assert.equal(injected.length, 0);
  const xssRisk = descendants(env.elements.get("scenarioPackBadges")).find(
    (node) => node.textContent === "risk HIGH"
  );
  assert.ok(xssRisk);
  assert.match(xssRisk.className, /badge phase warn/);

  // Refreshing templates preserves the selection and the Goal JSON draft while
  // updating the selected pack version/metadata.
  await selectScenarioPack(env, "frontend-change");
  const goalBeforeRefresh = goalInput.value;
  const refreshedFrontend = scenarioPackFixture({
    id: "frontend-change",
    version: "1.1.0",
    name: "Frontend change",
    riskLevel: "MEDIUM",
    defaultInstruction: "Refreshed frontend requirement.",
  });
  state.scenarioPacks = [
    refreshedFrontend,
    controlled,
    readonly,
    xssPack,
  ];
  await env.click("refreshScenarioPacksButton");
  assert.ok(state.scenarioPackRequests.length >= 2);
  assert.equal(select.value, "frontend-change");
  assert.equal(goalInput.value, goalBeforeRefresh);
  assert.match(
    env.elements.get("scenarioPackBadges").textContent,
    /frontend-change@1\.1\.0/
  );
  assert.match(
    env.elements.get("scenarioPackRequirement").textContent,
    /Refreshed frontend requirement\./
  );
  assert.equal(state.createRequests.length, 0);
  assert.equal(env.elements.get("scenarioPackAlert").hidden, true);
  assert.equal(env.elements.get("createTaskAlert").hidden, true);
});

test("creating a task from a selected scenario includes pack origin and target-specific idempotency keys", async () => {
  const frontend = scenarioPackFixture({
    id: "frontend-change",
    version: "1.0.0",
    name: "Frontend change",
    riskLevel: "MEDIUM",
  });
  const fixtures = { tasks: {}, approvals: {} };
  const state = revisionState([]);
  state.scenarioPacks = [frontend];
  let attempts = 0;
  state.createHandler = async ({ headers, body }) => {
    attempts += 1;
    if (attempts === 1) throw new Error("simulated network failure");
    if (attempts === 2) {
      assert.equal(body.scenarioPackId, "frontend-change");
      assert.equal(body.scenarioPackVersion, "1.0.0");
      const created = taskDetail({
        taskId: "task-1",
        clientTaskId: body.clientTaskId,
        phase: "QUEUED",
        rev: "1",
        goalVersion: "1",
        currentRunId: null,
        currentRunEpoch: null,
        goal: body.goal,
        scenarioPack: {
          id: "frontend-change",
          version: "1.0.0",
          name: "Frontend change",
          riskLevel: "MEDIUM",
          templateDigest: frontend.templateDigest,
        },
        scenarioPackId: "frontend-change",
        scenarioPackVersion: "1.0.0",
        approvals: [],
      });
      fixtures.tasks["task-1"] = created;
      state.taskList = [created];
      return {
        status: 201,
        data: {
          taskId: "task-1",
          goalVersion: "1",
          taskRev: "1",
          phase: "QUEUED",
          commandId: "cmd-1",
        },
      };
    }
    // Custom task after selecting Custom / none.
    assert.equal("scenarioPackId" in body, false);
    assert.equal("scenarioPackVersion" in body, false);
    const created = taskDetail({
      taskId: "task-2",
      clientTaskId: body.clientTaskId,
      phase: "QUEUED",
      rev: "1",
      goalVersion: "1",
      currentRunId: null,
      currentRunEpoch: null,
      goal: body.goal,
      scenarioPack: null,
      approvals: [],
    });
    fixtures.tasks["task-2"] = created;
    state.taskList.push(created);
    return {
      status: 201,
      data: {
        taskId: "task-2",
        goalVersion: "1",
        taskRev: "1",
        phase: "QUEUED",
        commandId: "cmd-2",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("clientTaskId").value = "scenario-task-1";
  await selectScenarioPack(env, "frontend-change");
  assert.equal(
    env.elements.get("goal").value,
    JSON.stringify(scenarioPrefillDraft(frontend), null, 2)
  );
  const edited = JSON.parse(env.elements.get("goal").value);
  assert.equal(edited.instructionRef, frontend.defaultInstruction);
  assert.notEqual(edited.instructionRef, frontend.goalTemplate.instructionRef);
  assert.deepEqual(edited.deny, frontend.goalTemplate.deny);
  assert.deepEqual(
    edited.acceptanceRefs,
    frontend.goalTemplate.acceptanceRefs
  );
  assert.deepEqual(edited.sourceRefs, frontend.goalTemplate.sourceRefs);
  edited.allow[0].conditions.push("user reviewed before create");
  env.elements.get("goal").value = JSON.stringify(edited, null, 2);

  await env.click("createTask");
  assert.equal(attempts, 1);
  assert.equal(state.createRequests.length, 1);
  const first = state.createRequests[0];
  assert.equal(
    first.headers["Idempotency-Key"],
    "ui-task:scenario-task-1:frontend-change:1.0.0"
  );
  assert.equal(first.headers["X-Node-Id"], undefined);
  assert.equal(first.headers["X-Node-Token"], undefined);
  assert.equal(first.body.scenarioPackId, "frontend-change");
  assert.equal(first.body.scenarioPackVersion, "1.0.0");
  assert.deepEqual(first.body.goal, edited);
  assert.equal(first.body.goal.instructionRef, frontend.defaultInstruction);
  assert.equal(env.elements.get("clientTaskId").value, "scenario-task-1");
  assert.equal(env.elements.get("createTaskAlert").hidden, false);
  assert.match(
    env.elements.get("createTaskAlert").textContent,
    /^Create task request failed: simulated network failure\. The form was preserved; retry to replay safely\./
  );
  assert.equal(env.elements.get("scenarioPackSelect").value, "frontend-change");
  assert.deepEqual(JSON.parse(env.elements.get("goal").value), edited);
  assert.equal(env.elements.get("taskPhaseBadge").hidden, true);

  // Retry reuses the same key and payload; success shows Q1/list origin.
  await env.click("createTask");
  assert.equal(attempts, 2);
  assert.equal(state.createRequests.length, 2);
  const second = state.createRequests[1];
  assert.equal(
    second.headers["Idempotency-Key"],
    first.headers["Idempotency-Key"]
  );
  assert.deepEqual(second.body, first.body);
  assert.equal(env.elements.get("createTaskAlert").hidden, true);
  assert.notEqual(env.elements.get("clientTaskId").value, "scenario-task-1");
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
  const scenarioBadge = env.elements.get("taskScenarioBadge");
  assert.equal(scenarioBadge.hidden, false);
  assert.equal(scenarioBadge.textContent, "Scenario: Frontend change@1.0.0");
  assert.match(scenarioBadge.className, /badge pending/);
  assert.equal(scenarioBadge.dataset.scenarioPackId, "frontend-change");
  assert.equal(scenarioBadge.dataset.scenarioPackVersion, "1.0.0");
  assert.equal(scenarioBadge.dataset.riskLevel, "MEDIUM");
  assert.equal(scenarioBadge.dataset.templateDigest, frontend.templateDigest);
  assert.match(scenarioBadge.attributes.get("title"), /advisory origin/);
  const rows = taskRows(env);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].dataset.scenarioPackId, "frontend-change");
  const rowScenario = descendants(rows[0]).find(
    (node) => node.textContent === "Scenario: Frontend change@1.0.0"
  );
  assert.ok(rowScenario);
  assert.match(rowScenario.className, /badge pending/);

  // Switching to Custom restores the custom draft and creates without origin.
  await selectScenarioPack(env, "");
  await env.click("createTask");
  assert.equal(attempts, 3);
  const third = state.createRequests[2];
  assert.equal("scenarioPackId" in third.body, false);
  assert.equal("scenarioPackVersion" in third.body, false);
  assert.match(
    third.headers["Idempotency-Key"],
    /^ui-task:[^:]+$/
  );
  assert.equal(env.elements.get("taskScenarioBadge").hidden, true);
  const rowsAfter = taskRows(env);
  assert.equal(rowsAfter.length, 2);
  assert.equal(
    descendants(rowsAfter[1]).some((node) =>
      /^Scenario:/.test(node.textContent || "")
    ),
    false
  );
});

test("scenario catalog failures keep Custom / none usable and recover on Refresh templates", async () => {
  const fixtures = { tasks: {}, approvals: {} };
  const state = revisionState([]);
  let catalogCalls = 0;
  state.scenarioPacksHandler = async ({ pathname }) => {
    catalogCalls += 1;
    assert.equal(pathname, "/api/v1/scenario-packs");
    if (catalogCalls === 1) {
      return {
        status: 404,
        data: { code: "NOT_FOUND", message: "route not found" },
      };
    }
    if (catalogCalls === 2) {
      return {
        status: 403,
        data: { code: "FORBIDDEN", message: "edge blocked route" },
      };
    }
    return {
      data: {
        schemaVersion: "1",
        packs: [scenarioPackFixture({ id: "frontend-change" })],
      },
    };
  };
  state.createHandler = async ({ headers, body }) => {
    assert.equal("scenarioPackId" in body, false);
    const created = taskDetail({
      taskId: "task-1",
      clientTaskId: body.clientTaskId,
      phase: "QUEUED",
      rev: "1",
      goalVersion: "1",
      currentRunId: null,
      currentRunEpoch: null,
      goal: body.goal,
      scenarioPack: null,
      approvals: [],
    });
    fixtures.tasks["task-1"] = created;
    state.taskList = [created];
    return {
      status: 201,
      data: {
        taskId: "task-1",
        goalVersion: "1",
        taskRev: "1",
        phase: "QUEUED",
        commandId: "cmd-1",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  assert.equal(catalogCalls, 1);
  assert.equal(env.elements.get("scenarioPackAlert").hidden, false);
  assert.match(
    env.elements.get("scenarioPackAlert").textContent,
    /^Scenario templates unavailable on this deployment \(HTTP 404 NOT_FOUND\): HTTP 404 \(NOT_FOUND\): route not found\. The route may be missing or legacy and the coordinator may not yet expose GET \/v1\/scenario-packs; Custom \/ none remains available\.$/
  );
  assert.deepEqual(
    scenarioPackOptions(env).map((option) => option.value),
    [""]
  );
  assert.equal(env.elements.get("scenarioPackSelect").disabled, false);
  assert.equal(env.elements.get("refreshScenarioPacksButton").disabled, false);
  assert.equal(env.elements.get("scenarioPackDetail").hidden, true);
  assert.match(
    env.elements.get("scenarioPackStatus").textContent,
    /^Scenario templates unavailable; Custom \/ none is available\.$/
  );
  const goalBefore = env.elements.get("goal").value;

  // Custom / none still creates tasks without scenario fields.
  await env.click("createTask");
  assert.equal(state.createRequests.length, 1);
  assert.equal(state.createRequests[0].body.scenarioPackId, undefined);
  assert.equal(
    state.createRequests[0].headers["Idempotency-Key"],
    "ui-task:ui-task-1"
  );
  assert.equal(env.elements.get("createTaskAlert").hidden, true);
  assert.equal(env.elements.get("taskScenarioBadge").hidden, true);

  // Refresh fails with FORBIDDEN: allowlist hint, Custom remains usable.
  await env.click("refreshScenarioPacksButton");
  assert.equal(catalogCalls, 2);
  assert.match(
    env.elements.get("scenarioPackAlert").textContent,
    /^Scenario templates unavailable \(FORBIDDEN\): HTTP 403 \(FORBIDDEN\): edge blocked route\. In trusted deployments the web and edge allowlist must expose GET \/api\/v1\/scenario-packs; Custom \/ none remains available\.$/
  );
  assert.deepEqual(
    scenarioPackOptions(env).map((option) => option.value),
    [""]
  );
  assert.equal(env.elements.get("scenarioPackSelect").disabled, false);

  // Refresh succeeds: packs appear, draft and status recover, no auto-create.
  await env.click("refreshScenarioPacksButton");
  assert.equal(catalogCalls, 3);
  assert.equal(env.elements.get("scenarioPackAlert").hidden, true);
  assert.deepEqual(
    scenarioPackOptions(env).map((option) => option.value),
    ["", "frontend-change"]
  );
  assert.match(
    env.elements.get("scenarioPackStatus").textContent,
    /^1 scenario template\(s\) loaded; Custom \/ none is the default\.$/
  );
  assert.equal(env.elements.get("scenarioPackSelect").value, "");
  assert.equal(env.elements.get("scenarioPackDetail").hidden, true);
  assert.equal(env.elements.get("goal").value, goalBefore);
  assert.equal(state.createRequests.length, 1);
});

test("scenario-aware create errors preserve the form, refresh mismatch/unknown packs and update keys", async () => {
  const frontendV1 = scenarioPackFixture({
    id: "frontend-change",
    version: "1.0.0",
  });
  const frontendV2 = scenarioPackFixture({
    id: "frontend-change",
    version: "1.1.0",
  });
  const fixtures = { tasks: {}, approvals: {} };
  const state = revisionState([]);
  state.scenarioPacks = [frontendV1];
  let attempts = 0;
  state.createHandler = async ({ headers, body }) => {
    attempts += 1;
    if (attempts === 1) {
      assert.equal(body.scenarioPackVersion, "1.0.0");
      return {
        status: 400,
        data: { code: "INVALID_REQUEST", message: "goal is invalid" },
      };
    }
    if (attempts === 2) {
      assert.equal(body.scenarioPackVersion, "1.0.0");
      state.scenarioPacks = [frontendV2];
      return {
        status: 409,
        data: {
          code: "SCENARIO_PACK_VERSION_MISMATCH",
          message: "scenario pack version mismatch: current 1.1.0",
        },
      };
    }
    assert.equal(body.scenarioPackVersion, "1.1.0");
    const created = taskDetail({
      taskId: "task-1",
      clientTaskId: body.clientTaskId,
      phase: "QUEUED",
      rev: "1",
      goalVersion: "1",
      currentRunId: null,
      currentRunEpoch: null,
      goal: body.goal,
      scenarioPack: {
        id: "frontend-change",
        version: "1.1.0",
        name: "Frontend change",
        riskLevel: "MEDIUM",
        templateDigest: frontendV2.templateDigest,
      },
      scenarioPackId: "frontend-change",
      scenarioPackVersion: "1.1.0",
      approvals: [],
    });
    fixtures.tasks["task-1"] = created;
    state.taskList = [created];
    return {
      status: 201,
      data: {
        taskId: "task-1",
        goalVersion: "1",
        taskRev: "1",
        phase: "QUEUED",
        commandId: "cmd-1",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("clientTaskId").value = "ver-task-1";
  await selectScenarioPack(env, "frontend-change");
  const goalBefore = env.elements.get("goal").value;
  const catalogFetchesBefore = state.scenarioPackRequests.length;

  // 400 INVALID_REQUEST: alert, preserved form, same key on retry.
  await env.click("createTask");
  assert.equal(attempts, 1);
  assert.match(
    env.elements.get("createTaskAlert").textContent,
    /^Create task rejected \(INVALID_REQUEST\): HTTP 400 \(INVALID_REQUEST\): goal is invalid\. The form was preserved; fix it and retry with the same idempotency key\.$/
  );
  assert.equal(env.elements.get("clientTaskId").value, "ver-task-1");
  assert.equal(env.elements.get("scenarioPackSelect").value, "frontend-change");
  assert.equal(env.elements.get("goal").value, goalBefore);
  assert.equal(
    state.createRequests[0].headers["Idempotency-Key"],
    "ui-task:ver-task-1:frontend-change:1.0.0"
  );
  assert.equal(state.scenarioPackRequests.length, catalogFetchesBefore);

  // Version mismatch: alert, form preserved, catalog auto-refreshed and version
  // updated without overwriting the Goal JSON draft.
  await env.click("createTask");
  assert.equal(attempts, 2);
  assert.match(
    env.elements.get("createTaskAlert").textContent,
    /^Scenario template version mismatch \(SCENARIO_PACK_VERSION_MISMATCH\): HTTP 409 \(SCENARIO_PACK_VERSION_MISMATCH\): scenario pack version mismatch: current 1\.1\.0\. Templates have been refreshed; review the selection and Goal JSON, then retry\.$/
  );
  assert.equal(env.elements.get("clientTaskId").value, "ver-task-1");
  assert.equal(env.elements.get("scenarioPackSelect").value, "frontend-change");
  assert.equal(env.elements.get("goal").value, goalBefore);
  assert.ok(state.scenarioPackRequests.length > catalogFetchesBefore);
  assert.match(
    env.elements.get("scenarioPackBadges").textContent,
    /frontend-change@1\.1\.0/
  );
  assert.equal(env.elements.get("scenarioPackAlert").hidden, true);
  assert.equal(
    state.createRequests[1].headers["Idempotency-Key"],
    "ui-task:ver-task-1:frontend-change:1.0.0"
  );

  // Retry now uses the refreshed version and a new key.
  await env.click("createTask");
  assert.equal(attempts, 3);
  assert.equal(
    state.createRequests[2].headers["Idempotency-Key"],
    "ui-task:ver-task-1:frontend-change:1.1.0"
  );
  assert.equal(state.createRequests[2].body.scenarioPackVersion, "1.1.0");
  assert.equal(env.elements.get("createTaskAlert").hidden, true);
  assert.equal(
    env.elements.get("taskScenarioBadge").textContent,
    "Scenario: Frontend change@1.1.0"
  );

  // Unknown pack (404): refresh, reset selection to Custom, keep goal/form,
  // then retry as a Custom task without scenario origin.
  const fixtures2 = { tasks: {}, approvals: {} };
  const state2 = revisionState([]);
  state2.scenarioPacks = [frontendV1];
  let unknownAttempts = 0;
  state2.createHandler = async ({ body }) => {
    unknownAttempts += 1;
    if (unknownAttempts === 1) {
      state2.scenarioPacks = [];
      return {
        status: 404,
        data: {
          code: "NOT_FOUND",
          message: "scenario pack not found: frontend-change",
        },
      };
    }
    assert.equal("scenarioPackId" in body, false);
    const created = taskDetail({
      taskId: "task-2",
      clientTaskId: body.clientTaskId,
      phase: "QUEUED",
      rev: "1",
      goalVersion: "1",
      currentRunId: null,
      currentRunEpoch: null,
      goal: body.goal,
      scenarioPack: null,
      approvals: [],
    });
    fixtures2.tasks["task-2"] = created;
    state2.taskList = [created];
    return {
      status: 201,
      data: {
        taskId: "task-2",
        goalVersion: "1",
        taskRev: "1",
        phase: "QUEUED",
        commandId: "cmd-2",
      },
    };
  };
  const env2 = createClient(routeFixtures(fixtures2, state2));
  await env2.start();
  env2.elements.get("clientTaskId").value = "unk-task-1";
  await selectScenarioPack(env2, "frontend-change");
  const goal2Before = env2.elements.get("goal").value;
  await env2.click("createTask");
  assert.equal(unknownAttempts, 1);
  assert.match(
    env2.elements.get("createTaskAlert").textContent,
    /^Scenario template not found \(NOT_FOUND\): HTTP 404 \(NOT_FOUND\): scenario pack not found: frontend-change\. Templates have been refreshed; review the selection and Goal JSON before retrying \(the form was preserved\)\.$/
  );
  assert.equal(env2.elements.get("clientTaskId").value, "unk-task-1");
  assert.equal(env2.elements.get("scenarioPackSelect").value, "");
  assert.equal(env2.elements.get("scenarioPackDetail").hidden, true);
  assert.equal(env2.elements.get("goal").value, goal2Before);
  assert.equal(env2.elements.get("createTaskAlert").hidden, false);
  assert.equal(env2.elements.get("scenarioPackAlert").hidden, false);
  assert.match(
    env2.elements.get("scenarioPackAlert").textContent,
    /Previously selected scenario template "frontend-change" is no longer available; selection reset to Custom \/ none\. The Goal JSON was kept for review\./
  );
  assert.ok(state2.scenarioPackRequests.length >= 2);

  await env2.click("createTask");
  assert.equal(unknownAttempts, 2);
  assert.equal(
    state2.createRequests[1].headers["Idempotency-Key"],
    "ui-task:unk-task-1"
  );
  assert.equal(env2.elements.get("createTaskAlert").hidden, true);
  assert.equal(env2.elements.get("taskScenarioBadge").hidden, true);
});

test("scenario origin badges render from Q1 and list fields, map catalog names/risk and hide when absent", async () => {
  const frontend = scenarioPackFixture({
    id: "frontend-change",
    version: "1.0.0",
    name: "Frontend change",
    riskLevel: "MEDIUM",
    templateDigest: `sha256:${"d".repeat(64)}`,
  });
  const controlled = scenarioPackFixture({
    id: "controlled-fix",
    version: "1.2.0",
    name: "Controlled fix",
    riskLevel: "HIGH",
  });
  const xssPack = scenarioPackFixture({
    id: "xss-pack",
    version: "2.0.0",
    name: '<img src=x onerror="window.pwned=301"> XSS origin',
    riskLevel: "HIGH",
    templateDigest: `sha256:${"e".repeat(64)}`,
  });
  const task1 = taskDetail({
    taskId: "task-1",
    clientTaskId: "ui-task-1",
    phase: "RUNNING",
    rev: "3",
    goalVersion: "1",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    scenarioPack: {
      id: "frontend-change",
      version: "1.0.0",
      name: "Frontend change",
      riskLevel: "MEDIUM",
      templateDigest: frontend.templateDigest,
    },
    scenarioPackId: "frontend-change",
    scenarioPackVersion: "1.0.0",
    approvals: [],
  });
  const task2 = taskDetail({
    taskId: "task-2",
    clientTaskId: "ui-task-2",
    phase: "HOLDING",
    rev: "4",
    goalVersion: "1",
    currentRunId: "run-2",
    currentRunEpoch: "1",
    scenarioPack: null,
    approvals: [],
  });
  const xssName = '<img src=x onerror="window.pwned=301"> XSS origin';
  const task3 = taskDetail({
    taskId: "task-3",
    clientTaskId: "ui-task-3",
    phase: "RUNNING",
    rev: "5",
    goalVersion: "1",
    currentRunId: "run-3",
    currentRunEpoch: "1",
    scenarioPack: {
      id: "xss-pack",
      version: "2.0.0",
      name: xssName,
      riskLevel: "HIGH",
      templateDigest: `sha256:${"e".repeat(64)}`,
    },
    scenarioPackId: "xss-pack",
    scenarioPackVersion: "2.0.0",
    approvals: [],
  });
  const fixtures = {
    tasks: { "task-1": task1, "task-2": task2, "task-3": task3 },
    approvals: {},
  };
  const state = revisionState([task1, task2, task3]);
  state.scenarioPacks = [controlled];
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  assert.equal(taskRows(env).length, 3);
  const initialRows = taskRows(env);
  const fallbackBadge = descendants(initialRows[0]).find(
    (node) => node.textContent === "Scenario: frontend-change@1.0.0"
  );
  assert.ok(fallbackBadge);
  assert.match(fallbackBadge.className, /badge muted/);
  assert.equal(
    descendants(initialRows[1]).some((node) =>
      /^Scenario:/.test(node.textContent || "")
    ),
    false
  );
  const xssRowFallback = descendants(initialRows[2]).find(
    (node) => node.textContent === "Scenario: xss-pack@2.0.0"
  );
  assert.ok(xssRowFallback);
  assert.match(xssRowFallback.className, /badge muted/);
  assert.equal(
    descendants(initialRows[2]).some((node) => node.tagName === "IMG"),
    false
  );

  // Refresh catalog: list re-renders with catalog name/risk for known packs.
  state.scenarioPacks = [frontend, controlled, xssPack];
  await env.click("refreshScenarioPacksButton");
  const refreshedRows = taskRows(env);
  const mappedBadge = descendants(refreshedRows[0]).find(
    (node) => node.textContent === "Scenario: Frontend change@1.0.0"
  );
  assert.ok(mappedBadge);
  assert.match(mappedBadge.className, /badge pending/);
  const xssMappedBadge = descendants(refreshedRows[2]).find((node) =>
    (node.textContent || "").startsWith("Scenario: <img")
  );
  assert.ok(xssMappedBadge);
  assert.match(xssMappedBadge.className, /badge phase warn/);
  assert.equal(
    descendants(refreshedRows[2]).some((node) => node.tagName === "IMG"),
    false
  );

  // Task detail origin badge (Q1 scenarioPack) and datasets.
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  const badge = env.elements.get("taskScenarioBadge");
  assert.equal(badge.hidden, false);
  assert.equal(badge.textContent, "Scenario: Frontend change@1.0.0");
  assert.match(badge.className, /badge pending/);
  assert.equal(badge.dataset.scenarioPackId, "frontend-change");
  assert.equal(badge.dataset.scenarioPackVersion, "1.0.0");
  assert.equal(badge.dataset.riskLevel, "MEDIUM");
  assert.equal(badge.dataset.templateDigest, frontend.templateDigest);
  assert.match(badge.attributes.get("title"), /advisory origin/);
  assert.match(badge.attributes.get("aria-label"), /advisory origin/);

  // Null/missing scenarioPack hides the detail badge and list badge.
  env.elements.get("taskId").value = "task-2";
  await env.click("loadTask");
  assert.equal(env.elements.get("taskScenarioBadge").hidden, true);
  assert.equal(env.elements.get("taskScenarioBadge").textContent, "");

  // XSS origin name renders literally (textContent only) with HIGH risk class.
  env.elements.get("taskId").value = "task-3";
  await env.click("loadTask");
  assert.equal(env.elements.get("taskScenarioBadge").hidden, false);
  assert.match(
    env.elements.get("taskScenarioBadge").textContent,
    /^Scenario: <img src=x onerror="window\.pwned=301"> XSS origin@2\.0\.0$/
  );
  assert.match(env.elements.get("taskScenarioBadge").className, /badge phase warn/);
  const statusInjected = descendants(
    env.elements.get("taskScenarioBadge")
  ).filter((node) =>
    ["IMG", "SCRIPT", "SVG", "IFRAME"].includes(node.tagName)
  );
  assert.equal(statusInjected.length, 0);
});

test("scenario prefill uses defaultInstruction as instructionRef while preserving template fields and pack origin", async () => {
  const legacyRequirement =
    "Use the real requirement text. " + "R".repeat(2400);
  const legacy = scenarioPackFixture({
    id: "legacy-pack",
    version: "0.1.0",
    name: "Legacy pack",
    description: "Legacy template whose goalTemplate carries a scenario ref.",
    riskLevel: "MEDIUM",
    tags: ["legacy"],
    defaultInstruction: legacyRequirement,
    templateDigest: `sha256:${"f".repeat(64)}`,
    goalTemplate: {
      instructionRef: "scenario:legacy-pack@0.1.0:instruction",
      allow: [
        {
          clauseId: "LEG-ALLOW",
          sourceRef: "scenario:legacy-pack@0.1.0:instruction#p1",
          subject: "DEVELOPMENT",
          polarity: "ALLOW",
          objectRef: "path:web/legacy.html",
          action: "write",
          phase: "IMPLEMENT",
          conditions: ["only inside the isolated workspace"],
          exceptions: [],
          confirmedBy: "actor:U7",
          verification: "AC01",
        },
      ],
      deny: [
        {
          clauseId: "LEG-DENY",
          sourceRef: "scenario:legacy-pack@0.1.0:instruction#p1",
          subject: "DEVELOPMENT",
          polarity: "DENY",
          objectRef: "path:ac/store.py",
          action: "write",
          phase: "IMPLEMENT",
          conditions: [],
          exceptions: [],
          confirmedBy: "actor:U7",
          verification: "AC01",
        },
      ],
      acceptanceRefs: ["AC01", "AC02"],
      sourceRefs: ["scenario:legacy-pack@0.1.0:instruction"],
    },
  });
  const alignedRequirement = "Aligned requirement text.";
  const aligned = scenarioPackFixture({
    id: "aligned-pack",
    version: "1.0.0",
    name: "Aligned pack",
    description: "Coordinator-aligned template whose instructionRef is the requirement.",
    riskLevel: "LOW",
    tags: ["aligned"],
    defaultInstruction: alignedRequirement,
    templateDigest: `sha256:${"a".repeat(64)}`,
    goalTemplate: {
      instructionRef: alignedRequirement,
      allow: [],
      deny: [
        {
          clauseId: "ALIGN-DENY",
          sourceRef: "scenario:aligned-pack@1.0.0:instruction#p1",
          subject: "RUNTIME",
          polarity: "DENY",
          objectRef: "datastore:business-rows",
          action: "write",
          phase: "RUNTIME",
          conditions: [],
          exceptions: [],
          confirmedBy: "actor:U7",
          verification: "AC01",
        },
      ],
      acceptanceRefs: ["AC01"],
      sourceRefs: ["user-message:aligned"],
    },
  });
  const fixtures = { tasks: {}, approvals: {} };
  const state = revisionState([]);
  state.scenarioPacks = [legacy, aligned];
  let createAttempts = 0;
  state.createHandler = async ({ headers, body }) => {
    createAttempts += 1;
    assert.equal(body.scenarioPackId, "legacy-pack");
    assert.equal(body.scenarioPackVersion, "0.1.0");
    assert.equal(body.goal.instructionRef, legacyRequirement);
    assert.deepEqual(body.goal.allow, legacy.goalTemplate.allow);
    assert.deepEqual(body.goal.deny, legacy.goalTemplate.deny);
    assert.deepEqual(
      body.goal.acceptanceRefs,
      legacy.goalTemplate.acceptanceRefs
    );
    assert.deepEqual(body.goal.sourceRefs, legacy.goalTemplate.sourceRefs);
    const created = taskDetail({
      taskId: "task-1",
      clientTaskId: body.clientTaskId,
      phase: "QUEUED",
      rev: "1",
      goalVersion: "1",
      currentRunId: null,
      currentRunEpoch: null,
      goal: body.goal,
      scenarioPack: {
        id: "legacy-pack",
        version: "0.1.0",
        name: "Legacy pack",
        riskLevel: "MEDIUM",
        templateDigest: legacy.templateDigest,
      },
      scenarioPackId: "legacy-pack",
      scenarioPackVersion: "0.1.0",
      approvals: [],
    });
    fixtures.tasks["task-1"] = created;
    state.taskList = [created];
    return {
      status: 201,
      data: {
        taskId: "task-1",
        goalVersion: "1",
        taskRev: "1",
        phase: "QUEUED",
        commandId: "cmd-1",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  const initialGoal = env.elements.get("goal").value;

  await selectScenarioPack(env, "legacy-pack");
  const legacyDraft = JSON.parse(env.elements.get("goal").value);
  assert.equal(legacyDraft.instructionRef, legacyRequirement);
  assert.equal(legacyDraft.instructionRef.length, legacyRequirement.length);
  assert.equal(legacyDraft.instructionRef.endsWith("…"), false);
  assert.notEqual(
    legacyDraft.instructionRef,
    legacy.goalTemplate.instructionRef
  );
  assert.deepEqual(legacyDraft.allow, legacy.goalTemplate.allow);
  assert.deepEqual(legacyDraft.deny, legacy.goalTemplate.deny);
  assert.deepEqual(
    legacyDraft.acceptanceRefs,
    legacy.goalTemplate.acceptanceRefs
  );
  assert.deepEqual(legacyDraft.sourceRefs, legacy.goalTemplate.sourceRefs);
  assert.equal(state.createRequests.length, 0);
  const requirementText = env.elements.get("scenarioPackRequirement").textContent;
  assert.match(requirementText, /^Requirement: Use the real requirement text\./);
  assert.match(requirementText, /…/);
  assert.ok(requirementText.length <= "Requirement: ".length + 2000);
  assert.equal(requirementText.includes("R".repeat(2000)), false);

  // Creating from the override records the pack's origin/templateDigest while
  // sending the requirement text as the goal instructionRef.
  env.elements.get("clientTaskId").value = "legacy-task-1";
  await env.click("createTask");
  assert.equal(createAttempts, 1);
  assert.equal(state.createRequests.length, 1);
  const request = state.createRequests[0];
  assert.equal(
    request.headers["Idempotency-Key"],
    "ui-task:legacy-task-1:legacy-pack:0.1.0"
  );
  assert.equal(request.body.goal.instructionRef, legacyRequirement);
  assert.equal(env.elements.get("taskScenarioBadge").textContent, "Scenario: Legacy pack@0.1.0");
  assert.equal(
    env.elements.get("taskScenarioBadge").dataset.templateDigest,
    legacy.templateDigest
  );
  assert.equal(
    JSON.parse(env.elements.get("taskOutput").textContent).goal.instructionRef,
    legacyRequirement
  );

  // Already-aligned packs keep instructionRef identical to defaultInstruction
  // and preserve every other template field.
  await selectScenarioPack(env, "aligned-pack");
  const alignedDraft = JSON.parse(env.elements.get("goal").value);
  assert.equal(alignedDraft.instructionRef, alignedRequirement);
  assert.equal(alignedDraft.instructionRef, aligned.goalTemplate.instructionRef);
  assert.deepEqual(alignedDraft.allow, aligned.goalTemplate.allow);
  assert.deepEqual(alignedDraft.deny, aligned.goalTemplate.deny);
  assert.deepEqual(
    alignedDraft.acceptanceRefs,
    aligned.goalTemplate.acceptanceRefs
  );
  assert.deepEqual(alignedDraft.sourceRefs, aligned.goalTemplate.sourceRefs);
  assert.equal(
    env.elements.get("scenarioPackRequirement").textContent,
    "Requirement: Aligned requirement text."
  );

  await selectScenarioPack(env, "");
  assert.equal(env.elements.get("goal").value, initialGoal);
  assert.equal(env.elements.get("scenarioPackDetail").hidden, true);
});

test("custom maker-checker checkbox changes create body and idempotency key while scenario policy is automatic", async () => {
  const controlled = scenarioPackFixture({
    id: "controlled-fix",
    version: "1.2.0",
    name: "Controlled fix",
    riskLevel: "HIGH",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
  });
  const frontend = scenarioPackFixture({
    id: "frontend-change",
    version: "1.0.0",
    name: "Frontend change",
    riskLevel: "MEDIUM",
  });
  const legacyPack = scenarioPackFixture({
    id: "legacy-policy",
    version: "0.1.0",
    name: "Legacy policy",
    riskLevel: "LOW",
    approvalPolicy: { correction: "required", final: "required" },
  });
  const fixtures = { tasks: {}, approvals: {} };
  const state = revisionState([]);
  state.scenarioPacks = [controlled, frontend, legacyPack];
  let attempts = 0;
  let createdCount = 0;
  state.createHandler = async ({ headers, body }) => {
    attempts += 1;
    if (attempts === 2) {
      throw new Error("network down");
    }
    createdCount += 1;
    const taskId = `task-${createdCount}`;
    const scenario = body.scenarioPackId
      ? {
          id: body.scenarioPackId,
          version: body.scenarioPackVersion,
          name:
            body.scenarioPackId === "controlled-fix"
              ? "Controlled fix"
              : body.scenarioPackId === "legacy-policy"
                ? "Legacy policy"
                : "Frontend change",
          riskLevel:
            body.scenarioPackId === "controlled-fix"
              ? "HIGH"
              : body.scenarioPackId === "legacy-policy"
                ? "LOW"
                : "MEDIUM",
          templateDigest: `sha256:${"1".repeat(64)}`,
        }
      : null;
    const policy = body.approvalPolicy
      ? {
          correction: "required",
          final: "required",
          makerChecker: body.approvalPolicy.makerChecker === true,
        }
      : scenario
        ? {
            correction: "required",
            final: "required",
            makerChecker: body.scenarioPackId === "controlled-fix",
          }
        : {
            correction: "required",
            final: "required",
            makerChecker: false,
          };
    const created = taskDetail({
      taskId,
      clientTaskId: body.clientTaskId,
      phase: "QUEUED",
      rev: "1",
      goalVersion: "1",
      currentRunId: null,
      currentRunEpoch: null,
      goal: body.goal,
      approvalPolicy: policy,
      scenarioPack: scenario,
      scenarioPackId: scenario?.id,
      scenarioPackVersion: scenario?.version,
      approvals: [],
    });
    fixtures.tasks[taskId] = created;
    state.taskList.push(created);
    return {
      status: 201,
      data: {
        taskId,
        goalVersion: "1",
        taskRev: "1",
        phase: "QUEUED",
        commandId: `cmd-${createdCount}`,
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();

  const checkbox = env.elements.get("createMakerChecker");
  assert.equal(checkbox.disabled, false);
  assert.equal(checkbox.checked, false);
  assert.match(
    env.elements.get("createMakerCheckerHint").textContent,
    /Custom task policy: maker-checker off/
  );

  // Default custom task: no approvalPolicy field, existing key, no badge.
  env.elements.get("clientTaskId").value = "mc-custom-1";
  await env.click("createTask");
  assert.equal(attempts, 1);
  assert.equal("approvalPolicy" in state.createRequests[0].body, false);
  assert.equal(
    state.createRequests[0].headers["Idempotency-Key"],
    "ui-task:mc-custom-1"
  );
  assert.equal(env.elements.get("taskMakerCheckerBadge").hidden, true);

  // Toggle on: body includes approvalPolicy + new key; network failure keeps
  // the checkbox and form; retry replays the same key/body.
  env.elements.get("clientTaskId").value = "mc-custom-2";
  await setMakerChecker(env, true);
  assert.match(
    env.elements.get("createMakerCheckerHint").textContent,
    /Custom task policy: maker-checker required/
  );
  assert.match(env.logText(), /Custom maker-checker policy set to required/);
  await env.click("createTask");
  assert.equal(attempts, 2);
  assert.equal(state.createRequests.length, 2);
  assert.deepEqual(state.createRequests[1].body.approvalPolicy, {
    makerChecker: true,
  });
  assert.equal(
    state.createRequests[1].headers["Idempotency-Key"],
    "ui-task:mc-custom-2:maker-checker:required"
  );
  assert.equal(env.elements.get("createTaskAlert").hidden, false);
  assert.equal(env.elements.get("clientTaskId").value, "mc-custom-2");
  assert.equal(env.elements.get("createMakerChecker").checked, true);
  assert.equal(env.elements.get("scenarioPackSelect").value, "");

  await env.click("createTask");
  assert.equal(attempts, 3);
  assert.equal(
    state.createRequests[2].headers["Idempotency-Key"],
    state.createRequests[1].headers["Idempotency-Key"]
  );
  assert.deepEqual(
    state.createRequests[2].body,
    state.createRequests[1].body
  );
  assert.equal(env.elements.get("createTaskAlert").hidden, true);
  assert.equal(env.elements.get("taskMakerCheckerBadge").hidden, false);
  assert.equal(
    env.elements.get("taskMakerCheckerBadge").textContent,
    "maker-checker required"
  );
  assert.match(env.elements.get("taskMakerCheckerBadge").className, /badge policy/);
  assert.equal(
    env.elements.get("taskMakerCheckerBadge").dataset.makerCheckerRequired,
    "true"
  );
  assert.match(
    env.elements.get("taskMakerCheckerBadge").attributes.get("title"),
    /different authorized approver/
  );
  const makerRow = taskRows(env).find(
    (row) => row.dataset.makerCheckerRequired === "true"
  );
  assert.ok(makerRow);
  const rowBadge = descendants(makerRow).find(
    (node) => node.textContent === "maker-checker"
  );
  assert.ok(rowBadge);
  assert.match(rowBadge.className, /badge policy/);
  assert.match(
    env.elements.get("taskListSummary").textContent,
    /1 maker-checker/
  );

  // Toggle off: key returns to the plain custom key and no approvalPolicy.
  env.elements.get("clientTaskId").value = "mc-custom-3";
  await setMakerChecker(env, false);
  await env.click("createTask");
  assert.equal(attempts, 4);
  const offRequest = state.createRequests[3];
  assert.equal("approvalPolicy" in offRequest.body, false);
  assert.equal(
    offRequest.headers["Idempotency-Key"],
    "ui-task:mc-custom-3"
  );
  assert.equal(env.elements.get("taskMakerCheckerBadge").hidden, true);

  // A custom checkbox state is kept separately from scenario policy.
  await setMakerChecker(env, true);
  env.elements.get("clientTaskId").value = "mc-scenario-1";
  await selectScenarioPack(env, "controlled-fix");
  assert.equal(env.elements.get("createMakerChecker").disabled, true);
  assert.equal(env.elements.get("createMakerChecker").checked, true);
  assert.match(
    env.elements.get("scenarioPackApproval").textContent,
    /maker-checker: required/
  );
  await env.click("createTask");
  assert.equal(attempts, 5);
  const scenarioRequest = state.createRequests[4];
  assert.equal(scenarioRequest.body.scenarioPackId, "controlled-fix");
  assert.equal("approvalPolicy" in scenarioRequest.body, false);
  assert.equal(
    scenarioRequest.headers["Idempotency-Key"],
    "ui-task:mc-scenario-1:controlled-fix:1.2.0"
  );
  assert.equal(env.elements.get("taskMakerCheckerBadge").hidden, false);

  // Scenario policy off: checkbox reflects pack, not the custom state.
  await selectScenarioPack(env, "frontend-change");
  assert.equal(env.elements.get("createMakerChecker").disabled, true);
  assert.equal(env.elements.get("createMakerChecker").checked, false);
  assert.match(
    env.elements.get("scenarioPackApproval").textContent,
    /maker-checker: off/
  );

  // Legacy/custom pack missing makerChecker defaults to off.
  await selectScenarioPack(env, "legacy-policy");
  assert.equal(env.elements.get("createMakerChecker").disabled, true);
  assert.equal(env.elements.get("createMakerChecker").checked, false);
  assert.match(
    env.elements.get("scenarioPackApproval").textContent,
    /maker-checker: off/
  );

  // Returning to Custom restores the custom checkbox state.
  await selectScenarioPack(env, "");
  assert.equal(env.elements.get("createMakerChecker").disabled, false);
  assert.equal(env.elements.get("createMakerChecker").checked, true);
  assert.match(
    env.elements.get("createMakerCheckerHint").textContent,
    /Custom task policy: maker-checker required/
  );
});

test("maker-checker approval card blocks creator self-approval and allows a second dev actor", async () => {
  const approval = pendingApproval();
  const makerTask = taskDetail({
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [approval],
  });
  const fixtures = {
    tasks: { "task-1": makerTask },
    approvals: { "approval-1": approval },
  };
  const state = revisionState([makerTask]);
  state.decisionResponse = (approvalId, body) => {
    assert.equal(approvalId, "approval-1");
    assert.equal(body.choice, "CORRECT");
    assert.deepEqual(Object.keys(body).sort(), [
      "boundDigest",
      "choice",
      "expectedApprovalRev",
      "expectedTaskRev",
    ]);
    const decided = {
      ...approval,
      state: "DECIDED",
      approvalRev: "2",
      executable: false,
      choice: "CORRECT",
    };
    fixtures.approvals["approval-1"] = decided;
    const updated = taskDetail({
      ...makerTask,
      phase: "QUEUED",
      rev: "6",
      approvals: [decided],
    });
    fixtures.tasks["task-1"] = updated;
    state.taskList[0] = updated;
    return {
      decisionId: "approval-1:decision:1",
      approvalId: "approval-1",
      taskId: "task-1",
      choice: "CORRECT",
      taskRev: "6",
      taskPhase: "QUEUED",
      approvalRev: "2",
      approvalState: "DECIDED",
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(40);

  assert.equal(env.elements.get("approvalId").value, "approval-1");
  assert.equal(env.elements.get("taskMakerCheckerBadge").hidden, false);
  assert.equal(
    env.elements.get("taskMakerCheckerBadge").textContent,
    "maker-checker required"
  );
  const note = makerCheckerNote(env);
  assert.ok(note);
  assert.equal(
    note.textContent,
    "Maker-checker required: another approver must decide; creator cannot self-approve."
  );
  assert.equal(note.dataset.selfApprovalBlocked, "true");
  assert.equal(note.dataset.creator, "actor:U7");
  assert.equal(note.dataset.currentActor, "actor:U7");
  assert.match(
    makerCheckerNoteText(env),
    /Task creator: actor:U7; current actor: actor:U7\. Only a different authorized approver may decide/
  );
  for (const choice of ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    const button = buttonWithText(env.elements.get("approvalCard"), choice);
    assert.ok(button, choice);
    assert.equal(button.disabled, true, choice);
    assert.equal(button.dataset.selfApprovalBlocked, "true");
    assert.match(button.attributes.get("title"), /creator cannot self-approve/);
  }
  assert.equal(env.elements.get("approvalDecisionAlert").hidden, true);
  // Refresh and audit remain available while decisions are blocked.
  for (const id of [
    "loadTask",
    "loadTaskEvents",
    "loadApproval",
    "autoRefresh",
    "refreshContextAuditButton",
  ]) {
    assert.equal(env.elements.get(id).disabled, false, id);
  }

  // Even a programmatic click on a disabled button makes no decision request.
  buttonWithText(env.elements.get("approvalCard"), "CORRECT").click();
  await env.flush(40);
  assert.equal(state.decisionRequests.length, 0);
  assert.equal(env.elements.get("approvalDecisionAlert").hidden, false);
  assert.equal(
    env.elements.get("approvalDecisionAlert").textContent,
    "Maker-checker required: another approver must decide; creator cannot self-approve."
  );
  assert.equal(
    env.elements.get("approvalDecisionAlert").dataset.code,
    "SELF_APPROVAL_FORBIDDEN"
  );
  assert.match(
    env.logText(),
    /Decision blocked \(SELF_APPROVAL_FORBIDDEN\): maker-checker requires a different approver; task creator cannot decide\./
  );
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    true
  );

  // Switching the dev actor to a second actor re-gates the card without a
  // reload: decisions are enabled and the note names who may decide.
  env.elements.get("actor").value = "actor:U8";
  env.elements.get("actor").dispatchEvent("input", { type: "input" });
  env.elements.get("actor").dispatchEvent("change", { type: "change" });
  await env.flush();
  assert.equal(env.elements.get("approvalDecisionAlert").hidden, true);
  const approverNote = makerCheckerNote(env);
  assert.ok(approverNote);
  assert.equal(approverNote.dataset.selfApprovalBlocked, "false");
  assert.equal(approverNote.dataset.currentActor, "actor:U8");
  assert.match(
    makerCheckerNoteText(env),
    /Current actor: actor:U8; task creator: actor:U7\. You are not the creator, so decisions are enabled; approver authorization is enforced by the coordinator/
  );
  const correct = buttonWithText(env.elements.get("approvalCard"), "CORRECT");
  assert.equal(correct.disabled, false);
  correct.click();
  await env.flush(40);
  assert.equal(state.decisionRequests.length, 1);
  assert.equal(state.decisionRequests[0].headers["X-Actor"], "actor:U8");
  assert.equal(
    state.decisionRequests[0].headers["Idempotency-Key"],
    "ui-decision:approval-1:CORRECT:1:5"
  );
  assert.deepEqual(Object.keys(state.decisionRequests[0].body).sort(), [
    "boundDigest",
    "choice",
    "expectedApprovalRev",
    "expectedTaskRev",
  ]);
  assert.match(env.logText(), /Decision CORRECT accepted: task QUEUED 6\./);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
  assert.equal(env.elements.get("approvalDecisionAlert").hidden, true);

  // Non-maker tasks keep creator-only behavior ungated in the UI (the
  // coordinator still enforces creator-only decisions).
  const plainApproval = pendingApproval({ approvalId: "approval-9" });
  const plainTask = taskDetail({
    taskId: "task-9",
    clientTaskId: "ui-task-9",
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: false,
    },
    approvals: [plainApproval],
  });
  const fixtures2 = {
    tasks: { "task-9": plainTask },
    approvals: { "approval-9": plainApproval },
  };
  const state2 = revisionState([plainTask]);
  state2.decisionResponse = (approvalId, body) => {
    assert.equal(approvalId, "approval-9");
    const decided = {
      ...plainApproval,
      state: "DECIDED",
      approvalRev: "2",
      executable: false,
      choice: body.choice,
    };
    fixtures2.approvals["approval-9"] = decided;
    const updated = taskDetail({
      ...plainTask,
      phase: "QUEUED",
      rev: "6",
      approvals: [decided],
    });
    fixtures2.tasks["task-9"] = updated;
    state2.taskList[0] = updated;
    return {
      decisionId: "approval-9:decision:1",
      approvalId: "approval-9",
      taskId: "task-9",
      choice: body.choice,
      taskRev: "6",
      taskPhase: "QUEUED",
      approvalRev: "2",
      approvalState: "DECIDED",
    };
  };
  const env2 = createClient(routeFixtures(fixtures2, state2));
  await env2.start();
  env2.elements.get("taskId").value = "task-9";
  await env2.click("loadTask");
  await env2.flush(40);
  assert.equal(env2.elements.get("taskMakerCheckerBadge").hidden, true);
  assert.equal(makerCheckerNote(env2), undefined);
  assert.equal(
    buttonWithText(env2.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );
  buttonWithText(env2.elements.get("approvalCard"), "CORRECT").click();
  await env2.flush(40);
  assert.equal(state2.decisionRequests.length, 1);
  assert.equal(state2.decisionRequests[0].headers["X-Actor"], "actor:U7");
  assert.equal(
    state2.decisionRequests[0].headers["Idempotency-Key"],
    "ui-decision:approval-9:CORRECT:1:5"
  );
  assert.deepEqual(Object.keys(state2.decisionRequests[0].body).sort(), [
    "boundDigest",
    "choice",
    "expectedApprovalRev",
    "expectedTaskRev",
  ]);
});

test("A3 governance errors map to clear alerts, refresh task/list and preserve payloads", async () => {
  const approval = pendingApproval();
  const makerTask = taskDetail({
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [approval],
  });
  const fixtures = {
    tasks: { "task-1": makerTask },
    approvals: { "approval-1": approval },
  };
  const state = revisionState([makerTask]);
  let attempts = 0;
  state.decisionHandler = async ({ approvalId, headers, body }) => {
    attempts += 1;
    assert.equal(approvalId, "approval-1");
    assert.equal(body.choice, "CORRECT");
    if (attempts === 1) {
      return {
        status: 403,
        data: {
          code: "SELF_APPROVAL_FORBIDDEN",
          message:
            "maker-checker requires a different approver; task creator cannot decide",
        },
      };
    }
    if (attempts === 2) {
      return {
        status: 403,
        data: {
          code: "APPROVER_NOT_AUTHORIZED",
          message: "actor is not an authorized approver for this project",
        },
      };
    }
    if (attempts === 3) {
      return {
        status: 403,
        data: {
          code: "FORBIDDEN",
          message: "the managed Harness session belongs to another subject",
        },
      };
    }
    if (attempts === 4) {
      return {
        status: 409,
        data: { code: "REV_CONFLICT", message: "task revision changed" },
      };
    }
    const decided = {
      ...approval,
      state: "DECIDED",
      approvalRev: "2",
      executable: false,
      choice: "CORRECT",
    };
    fixtures.approvals["approval-1"] = decided;
    const updated = taskDetail({
      ...makerTask,
      phase: "QUEUED",
      rev: "6",
      approvals: [decided],
    });
    fixtures.tasks["task-1"] = updated;
    state.taskList[0] = updated;
    return {
      status: 200,
      data: {
        decisionId: "approval-1:decision:1",
        approvalId: "approval-1",
        taskId: "task-1",
        choice: "CORRECT",
        taskRev: "6",
        taskPhase: "QUEUED",
        approvalRev: "2",
        approvalState: "DECIDED",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  env.elements.get("actor").value = "actor:U8";
  env.elements.get("actor").dispatchEvent("input", { type: "input" });
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(40);
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  const correct = buttonWithText(env.elements.get("approvalCard"), "CORRECT");
  assert.equal(correct.disabled, false);

  const expectRefresh = async (expectedText, expectedCode) => {
    const detailBefore = state.taskDetailFetches["task-1"] || 0;
    const approvalBefore = state.approvalFetches["approval-1"] || 0;
    const listBefore = state.listFetches;
    const button = buttonWithText(env.elements.get("approvalCard"), "CORRECT");
    button.click();
    await env.flush(60);
    assert.equal(env.elements.get("approvalDecisionAlert").hidden, false);
    assert.equal(
      env.elements.get("approvalDecisionAlert").textContent,
      expectedText
    );
    assert.equal(
      env.elements.get("approvalDecisionAlert").dataset.code,
      expectedCode
    );
    assert.ok((state.taskDetailFetches["task-1"] || 0) > detailBefore);
    assert.ok((state.approvalFetches["approval-1"] || 0) > approvalBefore);
    assert.ok(state.listFetches > listBefore);
  };

  // 1) Server-side self-approval race: exact suggested text + code.
  await expectRefresh(
    "Maker-checker required: another approver must decide; creator cannot self-approve.",
    "SELF_APPROVAL_FORBIDDEN"
  );
  assert.match(
    env.logText(),
    /Decision failed: HTTP 403 \(SELF_APPROVAL_FORBIDDEN\): maker-checker requires a different approver; task creator cannot decide/
  );

  // 2) Unauthorized approver: exact message + code.
  await expectRefresh(
    "You are not an authorized approver for this task's project.",
    "APPROVER_NOT_AUTHORIZED"
  );
  assert.match(
    env.logText(),
    /Decision failed: HTTP 403 \(APPROVER_NOT_AUTHORIZED\): actor is not an authorized approver for this project/
  );

  // 3) Generic FORBIDDEN keeps the coordinator message visible.
  await expectRefresh(
    "Decision forbidden (FORBIDDEN): HTTP 403 (FORBIDDEN): the managed Harness session belongs to another subject",
    "FORBIDDEN"
  );

  // 4) Conflicts refresh and explain retry without changing payload/key.
  await expectRefresh(
    "Decision conflict (REV_CONFLICT): HTTP 409 (REV_CONFLICT): task revision changed. The task and approvals were refreshed; review and retry.",
    "REV_CONFLICT"
  );
  for (const request of state.decisionRequests) {
    assert.equal(request.headers["X-Actor"], "actor:U8");
    assert.equal(request.headers["X-Node-Id"], undefined);
    assert.equal(request.headers["X-Node-Token"], undefined);
    assert.equal(
      request.headers["Idempotency-Key"],
      "ui-decision:approval-1:CORRECT:1:5"
    );
    assert.deepEqual(Object.keys(request.body).sort(), [
      "boundDigest",
      "choice",
      "expectedApprovalRev",
      "expectedTaskRev",
    ]);
  }

  // 5) Success clears the alert; existing A3 flow unchanged.
  const button = buttonWithText(env.elements.get("approvalCard"), "CORRECT");
  button.click();
  await env.flush(60);
  assert.equal(env.elements.get("approvalDecisionAlert").hidden, true);
  assert.match(env.logText(), /Decision CORRECT accepted: task QUEUED 6\./);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");
});

test("trusted approver roles drive the approver queue, pending discovery and decision gating", async () => {
  const ownTask = taskDetail({
    taskId: "task-1",
    clientTaskId: "ui-task-8",
    creator: "actor:U8",
    phase: "RUNNING",
    rev: "3",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: false,
    },
    approvals: [],
  });
  const makerApproval = pendingApproval({
    approvalId: "approval-2",
    taskId: "task-2",
    taskRev: "5",
  });
  const makerTask = taskDetail({
    taskId: "task-2",
    clientTaskId: "ui-task-7",
    creator: "actor:U7",
    phase: "WAITING_DECISION",
    rev: "5",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [makerApproval],
  });
  const fixtures = {
    tasks: { "task-1": ownTask, "task-2": makerTask },
    approvals: { "approval-2": makerApproval },
  };
  const state = revisionState([ownTask, makerTask]);
  state.decisionHandler = async ({ approvalId, body }) => {
    assert.equal(approvalId, "approval-2");
    assert.equal(body.choice, "CORRECT");
    const decided = {
      ...makerApproval,
      state: "DECIDED",
      approvalRev: "2",
      executable: false,
      choice: "CORRECT",
      actor: "actor:U8",
      decidedBy: "actor:U8",
    };
    fixtures.approvals["approval-2"] = decided;
    const updated = taskDetail({
      ...makerTask,
      phase: "QUEUED",
      rev: "6",
      approvals: [decided],
    });
    fixtures.tasks["task-2"] = updated;
    state.taskList[1] = updated;
    return {
      status: 200,
      data: {
        decisionId: "approval-2:decision:1",
        approvalId: "approval-2",
        taskId: "task-2",
        choice: "CORRECT",
        taskRev: "6",
        taskPhase: "QUEUED",
        approvalRev: "2",
        approvalState: "DECIDED",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U8",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
        rolesHeader: "X-Authenticated-Roles",
        roles: ["approver"],
      },
    },
  });
  await env.start();
  await env.flush(40);

  assert.match(
    env.elements.get("identityDisplay").textContent,
    /Signed in as actor:U8 \(trusted header X-Authenticated-Subject\)/
  );
  assert.equal(env.elements.get("identityRoles").hidden, false);
  assert.equal(
    env.elements.get("identityRoles").textContent,
    "Roles: approver · Approver: yes (approver role)"
  );
  assert.equal(env.elements.get("identityRoles").dataset.approver, "true");
  assert.equal(env.elements.get("actor").disabled, true);

  // Startup list call is the approver queue: no creator, no project filter.
  const listCalls = () =>
    env.calls.filter(
      (call) => call.method === "GET" && call.url.startsWith("/api/v1/tasks?")
    );
  assert.equal(listCalls().length, 1);
  assert.equal(listCalls()[0].url, "/api/v1/tasks?limit=50");
  assert.doesNotMatch(listCalls()[0].url, /creator=|projectId=/);
  assert.equal(state.taskDetailFetches["task-2"] || 0, 1);
  const rows = taskRows(env);
  assert.equal(rows.length, 2);
  const makerRow = rows.find((row) => row.dataset.taskId === "task-2");
  assert.ok(makerRow);
  assert.equal(makerRow.dataset.makerCheckerRequired, "true");
  assert.equal(makerRow.dataset.creator, "actor:U7");
  assert.match(makerRow.textContent, /maker-checker/);
  assert.match(makerRow.textContent, /by actor:U7/);
  assert.match(makerRow.textContent, /1 pending CORRECTION/);
  const review = buttonWithText(makerRow, "Review approval");
  assert.ok(review);
  assert.equal(
    env.elements.get("taskListSummary").textContent,
    "Approver queue: 2 task(s) · 1 awaiting approval · 1 pending · 1 maker-checker"
  );

  // Pending approval discovery works for the approver on the selected task.
  review.click();
  await env.flush(60);
  assert.equal(env.elements.get("taskId").value, "task-2");
  assert.equal(env.elements.get("approvalId").value, "approval-2");
  const note = makerCheckerNote(env);
  assert.ok(note);
  assert.equal(note.dataset.currentActor, "actor:U8");
  assert.equal(note.dataset.creator, "actor:U7");
  assert.equal(note.dataset.selfApprovalBlocked, "false");
  assert.match(
    makerCheckerNoteText(env),
    /Current actor: actor:U8; task creator: actor:U7\. You are not the creator, so decisions are enabled; approver authorization is enforced by the coordinator/
  );
  const correct = buttonWithText(env.elements.get("approvalCard"), "CORRECT");
  assert.equal(correct.disabled, false);
  correct.click();
  await env.flush(60);
  assert.equal(state.decisionRequests.length, 1);
  assert.equal(state.decisionRequests[0].headers["X-Actor"], undefined);
  assert.equal(state.decisionRequests[0].headers["X-Authenticated-Subject"], undefined);
  assert.equal(state.decisionRequests[0].headers["X-Authenticated-Roles"], undefined);
  assert.equal(
    state.decisionRequests[0].headers["Idempotency-Key"],
    "ui-decision:approval-2:CORRECT:1:5"
  );
  assert.deepEqual(Object.keys(state.decisionRequests[0].body).sort(), [
    "boundDigest",
    "choice",
    "expectedApprovalRev",
    "expectedTaskRev",
  ]);
  assert.match(env.logText(), /Decision CORRECT accepted: task QUEUED 6\./);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase QUEUED");

  // Explicit Load tasks switches to own-only query; Load approver queue
  // switches back to the no-filter approver queue.
  await env.click("loadTasks");
  assert.equal(
    listCalls().at(-1).url,
    "/api/v1/tasks?projectId=P9&creator=actor%3AU8&limit=50"
  );
  assert.doesNotMatch(
    env.elements.get("taskListSummary").textContent,
    /^Approver queue:/
  );
  await env.click("loadApproverQueue");
  assert.equal(listCalls().at(-1).url, "/api/v1/tasks?limit=50");
  assert.match(
    env.elements.get("taskListSummary").textContent,
    /^Approver queue:/
  );
  assert.match(env.logText(), /Loaded 2 task\(s\) from approver queue\./);

  // Auto refresh keeps the approver-queue query (no creator/project filter).
  const queueFetchesBefore = listCalls().length;
  await env.enableAutoRefresh();
  await env.tickAutoRefresh();
  assert.ok(listCalls().length > queueFetchesBefore);
  assert.equal(listCalls().at(-1).url, "/api/v1/tasks?limit=50");
});

test("role display variants, trusted creator gating, legacy policy and create policy conflicts are safe", async () => {
  const trustedIdentity = (overrides = {}) => ({
    status: 200,
    data: {
      mode: "trusted-header",
      identityHeader: "X-Authenticated-Subject",
      actor: "actor:U8",
      authenticated: true,
      actorEditable: false,
      projectClaimsHeader: "X-Authenticated-Projects",
      projects: ["P9"],
      rolesHeader: "X-Authenticated-Roles",
      roles: [],
      ...overrides,
    },
  });
  const emptyFixtures = () => ({ tasks: {}, approvals: {} });
  const startTrusted = async (identityOverrides, fixtures = emptyFixtures(), state = revisionState([])) => {
    const env = createClient(routeFixtures(fixtures, state), {
      identity: trustedIdentity(identityOverrides),
    });
    await env.start();
    await env.flush(30);
    return env;
  };

  // A creator with the approver role still cannot self-approve.
  const approval = pendingApproval();
  const makerTask = taskDetail({
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [approval],
  });
  const fixtures = {
    tasks: { "task-1": makerTask },
    approvals: { "approval-1": approval },
  };
  const state = revisionState([makerTask]);
  state.decisionResponse = () => {
    throw new Error("self-approval must not reach the decision endpoint");
  };
  const selfEnv = await startTrusted(
    { actor: "actor:U7", roles: ["approver"] },
    fixtures,
    state
  );
  assert.equal(
    selfEnv.elements.get("identityRoles").textContent,
    "Roles: approver · Approver: yes (approver role)"
  );
  selfEnv.elements.get("taskId").value = "task-1";
  await selfEnv.click("loadTask");
  await selfEnv.flush(40);
  const note = makerCheckerNote(selfEnv);
  assert.ok(note);
  assert.equal(
    note.textContent,
    "Maker-checker required: another approver must decide; creator cannot self-approve."
  );
  assert.equal(note.dataset.selfApprovalBlocked, "true");
  for (const choice of ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    assert.equal(
      buttonWithText(selfEnv.elements.get("approvalCard"), choice).disabled,
      true,
      choice
    );
  }
  buttonWithText(selfEnv.elements.get("approvalCard"), "CORRECT").click();
  await selfEnv.flush(40);
  assert.equal(state.decisionRequests.length, 0);
  assert.equal(
    selfEnv.elements.get("approvalDecisionAlert").textContent,
    "Maker-checker required: another approver must decide; creator cannot self-approve."
  );
  assert.equal(
    selfEnv.elements.get("approvalDecisionAlert").dataset.code,
    "SELF_APPROVAL_FORBIDDEN"
  );

  // Role display variants (project role match/mismatch, no roles, XSS text).
  const projectRoleEnv = await startTrusted({
    roles: ["P9:approver"],
    projects: ["P9"],
  });
  assert.equal(
    projectRoleEnv.elements.get("identityRoles").textContent,
    "Roles: P9:approver · Approver: yes (project approver role)"
  );
  const mismatchEnv = await startTrusted({
    roles: ["P10:approver"],
    projects: ["P9"],
  });
  assert.equal(
    mismatchEnv.elements.get("identityRoles").textContent,
    "Roles: P10:approver · Approver: no matching project role"
  );
  assert.equal(mismatchEnv.elements.get("identityRoles").dataset.approver, "false");
  const noRoleEnv = await startTrusted({ roles: [], projects: ["P9"] });
  assert.equal(
    noRoleEnv.elements.get("identityRoles").textContent,
    "Roles: none · Approver: no role grant (coordinator allowlist may authorize)"
  );
  const xssRole = '<img src=x onerror="window.pwned=401">';
  const xssEnv = await startTrusted({
    roles: [xssRole, "approver"],
  });
  assert.match(xssEnv.elements.get("identityRoles").textContent, /<img src=x/);
  assert.equal(
    descendants(xssEnv.elements.get("identityRoles")).filter(
      (node) => node.tagName === "IMG"
    ).length,
    0
  );

  // Trusted approver allowlisted without roles: startup is own-only, but the
  // explicit approver queue button queries without creator/project filters.
  const ownTask = taskDetail({
    taskId: "task-1",
    clientTaskId: "ui-task-8",
    creator: "actor:U8",
    phase: "RUNNING",
    rev: "3",
    currentRunId: "run-1",
    currentRunEpoch: "1",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: false,
    },
    approvals: [],
  });
  const queueApproval = pendingApproval({
    approvalId: "approval-2",
    taskId: "task-2",
    taskRev: "5",
  });
  const queueTask = taskDetail({
    taskId: "task-2",
    clientTaskId: "ui-task-7",
    creator: "actor:U7",
    phase: "WAITING_DECISION",
    rev: "5",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [queueApproval],
  });
  const queueFixtures = {
    tasks: { "task-1": ownTask, "task-2": queueTask },
    approvals: { "approval-2": queueApproval },
  };
  const queueState = revisionState([ownTask, queueTask]);
  queueState.decisionHandler = async ({ body }) => {
    const decided = {
      ...queueApproval,
      state: "DECIDED",
      approvalRev: "2",
      executable: false,
      choice: body.choice,
    };
    queueFixtures.approvals["approval-2"] = decided;
    const updated = taskDetail({
      ...queueTask,
      phase: "QUEUED",
      rev: "6",
      approvals: [decided],
    });
    queueFixtures.tasks["task-2"] = updated;
    queueState.taskList[1] = updated;
    return {
      status: 200,
      data: {
        decisionId: "approval-2:decision:1",
        approvalId: "approval-2",
        taskId: "task-2",
        choice: body.choice,
        taskRev: "6",
        taskPhase: "QUEUED",
        approvalRev: "2",
        approvalState: "DECIDED",
      },
    };
  };
  const allowlistEnv = await startTrusted(
    { actor: "actor:U8", roles: [], projects: ["P9"] },
    queueFixtures,
    queueState
  );
  const queueListCalls = () =>
    allowlistEnv.calls.filter(
      (call) =>
        call.method === "GET" && call.url.startsWith("/api/v1/tasks?")
    );
  assert.equal(
    queueListCalls()[0].url,
    "/api/v1/tasks?projectId=P9&creator=actor%3AU8&limit=50"
  );
  assert.equal(
    allowlistEnv.elements.get("identityRoles").textContent,
    "Roles: none · Approver: no role grant (coordinator allowlist may authorize)"
  );
  await allowlistEnv.click("loadApproverQueue");
  assert.equal(queueListCalls().at(-1).url, "/api/v1/tasks?limit=50");
  assert.equal(
    allowlistEnv.elements.get("taskListSummary").textContent,
    "Approver queue: 2 task(s) · 1 awaiting approval · 1 pending · 1 maker-checker"
  );
  const queueRow = taskRows(allowlistEnv).find(
    (row) => row.dataset.taskId === "task-2"
  );
  assert.ok(queueRow);
  assert.match(queueRow.textContent, /by actor:U7/);
  buttonWithText(queueRow, "Review approval").click();
  await allowlistEnv.flush(60);
  const allowlistNote = makerCheckerNote(allowlistEnv);
  assert.ok(allowlistNote);
  assert.equal(allowlistNote.dataset.selfApprovalBlocked, "false");
  assert.equal(allowlistNote.dataset.currentActor, "actor:U8");
  const allowlistCorrect = buttonWithText(
    allowlistEnv.elements.get("approvalCard"),
    "CORRECT"
  );
  assert.equal(allowlistCorrect.disabled, false);
  allowlistCorrect.click();
  await allowlistEnv.flush(60);
  assert.equal(queueState.decisionRequests.length, 1);
  assert.equal(queueState.decisionRequests[0].headers["X-Actor"], undefined);
  assert.equal(
    queueState.decisionRequests[0].headers["Idempotency-Key"],
    "ui-decision:approval-2:CORRECT:1:5"
  );

  // Legacy Q1 without approvalPolicy/makerChecker: badges hidden, no gating.
  const legacyApproval = pendingApproval({ approvalId: "approval-3" });
  const legacyTask = taskDetail({
    taskId: "task-3",
    clientTaskId: "ui-task-3",
    creator: "actor:U8",
    approvalPolicy: undefined,
    makerCheckerRequired: undefined,
    approvals: [legacyApproval],
  });
  const legacyFixtures = {
    tasks: { "task-3": legacyTask },
    approvals: { "approval-3": legacyApproval },
  };
  const legacyState = revisionState([legacyTask]);
  legacyState.decisionResponse = (approvalId, body) => {
    const decided = {
      ...legacyApproval,
      state: "DECIDED",
      approvalRev: "2",
      executable: false,
      choice: body.choice,
    };
    legacyFixtures.approvals["approval-3"] = decided;
    const updated = taskDetail({
      ...legacyTask,
      phase: "QUEUED",
      rev: "6",
      approvals: [decided],
    });
    legacyFixtures.tasks["task-3"] = updated;
    legacyState.taskList[0] = updated;
    return {
      decisionId: "approval-3:decision:1",
      approvalId: "approval-3",
      taskId: "task-3",
      choice: body.choice,
      taskRev: "6",
      taskPhase: "QUEUED",
      approvalRev: "2",
      approvalState: "DECIDED",
    };
  };
  const legacyEnv = createClient(routeFixtures(legacyFixtures, legacyState));
  await legacyEnv.start();
  legacyEnv.elements.get("taskId").value = "task-3";
  await legacyEnv.click("loadTask");
  await legacyEnv.flush(40);
  assert.equal(legacyEnv.elements.get("taskMakerCheckerBadge").hidden, true);
  assert.equal(makerCheckerNote(legacyEnv), undefined);
  assert.equal(
    buttonWithText(legacyEnv.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );

  // APPROVAL_POLICY_CONFLICT on create is mapped and preserves the form.
  const conflictFixtures = { tasks: {}, approvals: {} };
  const conflictState = revisionState([]);
  conflictState.scenarioPacks = [
    scenarioPackFixture({ id: "frontend-change", version: "1.0.0" }),
  ];
  conflictState.createHandler = async ({ headers, body }) => {
    assert.equal(body.approvalPolicy.makerChecker, true);
    return {
      status: 409,
      data: {
        code: "APPROVAL_POLICY_CONFLICT",
        message: "approvalPolicy conflicts with the selected scenario pack",
      },
    };
  };
  const conflictEnv = createClient(
    routeFixtures(conflictFixtures, conflictState)
  );
  await conflictEnv.start();
  conflictEnv.elements.get("clientTaskId").value = "mc-conflict-1";
  await setMakerChecker(conflictEnv, true);
  await conflictEnv.click("createTask");
  assert.equal(conflictState.createRequests.length, 1);
  assert.equal(
    conflictState.createRequests[0].headers["Idempotency-Key"],
    "ui-task:mc-conflict-1:maker-checker:required"
  );
  assert.match(
    conflictEnv.elements.get("createTaskAlert").textContent,
    /^Approval policy conflict \(APPROVAL_POLICY_CONFLICT\): HTTP 409 \(APPROVAL_POLICY_CONFLICT\): approvalPolicy conflicts with the selected scenario pack\. The form was preserved; review the selected scenario template's maker-checker policy or the custom checkbox, then retry\.$/
  );
  assert.equal(conflictEnv.elements.get("createMakerChecker").checked, true);
  assert.equal(conflictEnv.elements.get("clientTaskId").value, "mc-conflict-1");
});

test("approval opened directly by id uses the loaded queue row context for maker-checker gating", async () => {
  const approval = pendingApproval({
    approvalId: "approval-2",
    taskId: "task-2",
  });
  const makerTask = taskDetail({
    taskId: "task-2",
    clientTaskId: "ui-task-7",
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [approval],
  });
  const fixtures = {
    tasks: { "task-2": makerTask },
    approvals: { "approval-2": approval },
  };
  const state = revisionState([makerTask]);
  state.decisionResponse = () => {
    throw new Error("creator self-approval must not reach the decision route");
  };
  const env = createClient(routeFixtures(fixtures, state), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U7",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
        rolesHeader: "X-Authenticated-Roles",
        roles: ["approver"],
      },
    },
  });
  await env.start();
  await env.flush(40);
  // Queue row is loaded, but no task detail has been opened yet.
  assert.equal(taskRows(env).length, 1);
  assert.equal(env.elements.get("approvalId").value, "");
  env.elements.get("approvalId").value = "approval-2";
  await env.click("loadApproval");
  await env.flush(60);
  assert.equal(env.elements.get("taskId").value, "task-2");

  const note = makerCheckerNote(env);
  assert.ok(note);
  assert.equal(
    note.textContent,
    "Maker-checker required: another approver must decide; creator cannot self-approve."
  );
  assert.equal(note.dataset.selfApprovalBlocked, "true");
  assert.equal(note.dataset.creator, "actor:U7");
  assert.equal(note.dataset.currentActor, "actor:U7");
  for (const choice of ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    assert.equal(
      buttonWithText(env.elements.get("approvalCard"), choice).disabled,
      true,
      choice
    );
  }
  buttonWithText(env.elements.get("approvalCard"), "CORRECT").click();
  await env.flush(40);
  assert.equal(state.decisionRequests.length, 0);
  assert.equal(
    env.elements.get("approvalDecisionAlert").textContent,
    "Maker-checker required: another approver must decide; creator cannot self-approve."
  );
  assert.equal(
    env.elements.get("approvalDecisionAlert").dataset.code,
    "SELF_APPROVAL_FORBIDDEN"
  );
});

test("deep link prefills task, approval and project, keeps the linked approval pinned, and never auto-decides", async () => {
  const linked = pendingApproval({
    approvalId: "approval-1",
    taskId: "task-1",
    taskRev: "5",
  });
  const other = pendingApproval({
    approvalId: "approval-2",
    taskId: "task-1",
    taskRev: "5",
  });
  const makerTask = taskDetail({
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [other, linked],
  });
  const fixtures = {
    tasks: { "task-1": makerTask },
    approvals: { "approval-1": linked, "approval-2": other },
  };
  const state = revisionState([makerTask]);
  const location = {
    origin: "https://web.example",
    pathname: "/",
    search: "?task=task-1&approval=approval-1&project=P10",
    href: "https://web.example/?task=task-1&approval=approval-1&project=P10",
  };
  const env = createClient(routeFixtures(fixtures, state), { location });
  await env.start();
  await env.flush(60);

  assert.equal(env.elements.get("deepLinkNotice").hidden, true);
  assert.equal(env.elements.get("projectId").value, "P10");
  assert.equal(env.elements.get("taskId").value, "task-1");
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  // The URL is not rewritten; parsing/loading is read-only.
  assert.equal(location.pathname, "/");
  assert.equal(
    location.search,
    "?task=task-1&approval=approval-1&project=P10"
  );
  const listCall = env.calls.find(
    (call) => call.method === "GET" && call.url.startsWith("/api/v1/tasks?")
  );
  assert.ok(listCall);
  assert.match(listCall.url, /projectId=P10/);
  assert.equal(state.approvalFetches["approval-1"] || 0, 1);
  assert.equal(state.approvalFetches["approval-2"] || 0, 0);
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  assert.match(env.elements.get("approvalCard").textContent, /approval-1/);
  assert.doesNotMatch(env.elements.get("approvalCard").textContent, /approval-2/);
  assert.match(env.logText(), /Loaded task task-1: WAITING_DECISION rev 5\./);
  assert.match(env.logText(), /Loaded approval approval-1: PENDING\./);
  // Maker-checker gating remains intact for the creator on the deep link.
  const note = makerCheckerNote(env);
  assert.ok(note);
  assert.equal(
    note.textContent,
    "Maker-checker required: another approver must decide; creator cannot self-approve."
  );
  assert.equal(note.dataset.selfApprovalBlocked, "true");
  for (const choice of ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    assert.equal(
      buttonWithText(env.elements.get("approvalCard"), choice).disabled,
      true,
      choice
    );
  }
  // Only GETs happened; no auto-create, auto-decision, or approval writes.
  assert.equal(state.decisionRequests.length, 0);
  assert.equal(state.createRequests.length, 0);
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );

  // Auto refresh preserves the pinned deep-linked approval and does not fetch
  // or switch to the other pending approval.
  await env.enableAutoRefresh();
  await env.tickAutoRefresh();
  await env.flush(40);
  assert.ok((state.approvalFetches["approval-1"] || 0) > 1);
  assert.equal(state.approvalFetches["approval-2"] || 0, 0);
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  assert.match(env.elements.get("approvalCard").textContent, /approval-1/);
  assert.equal(state.decisionRequests.length, 0);
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    true
  );

  // An explicit Load task clears the deep-link pin and restores normal
  // pending-approval discovery.
  await env.click("loadTask");
  await env.flush(60);
  assert.ok((state.approvalFetches["approval-2"] || 0) > 0);
  assert.equal(env.elements.get("approvalId").value, "approval-2");
  assert.match(env.elements.get("approvalCard").textContent, /approval-2/);
  assert.equal(state.decisionRequests.length, 0);
});

test("deep link to a maker-checker approval allows a trusted approver and loads the approver queue", async () => {
  const approval = pendingApproval({
    approvalId: "approval-1",
    taskId: "task-1",
    taskRev: "5",
  });
  const makerTask = taskDetail({
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [approval],
  });
  const fixtures = {
    tasks: { "task-1": makerTask },
    approvals: { "approval-1": approval },
  };
  const state = revisionState([makerTask]);
  const env = createClient(routeFixtures(fixtures, state), {
    location:
      "https://web.example/?task=task-1&approval=approval-1&token=SECRET",
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U8",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
        rolesHeader: "X-Authenticated-Roles",
        roles: ["approver"],
      },
    },
  });
  await env.start();
  await env.flush(60);

  // Unknown query params (token) are ignored and never enter links/requests.
  assert.equal(env.elements.get("deepLinkNotice").hidden, true);
  assert.equal(env.elements.get("taskId").value, "task-1");
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  const listCall = env.calls.find(
    (call) => call.method === "GET" && call.url.startsWith("/api/v1/tasks?")
  );
  assert.equal(listCall.url, "/api/v1/tasks?limit=50");
  assert.equal(state.approvalFetches["approval-1"] || 0, 1);
  const note = makerCheckerNote(env);
  assert.ok(note);
  assert.equal(note.dataset.selfApprovalBlocked, "false");
  assert.equal(note.dataset.currentActor, "actor:U8");
  assert.equal(note.dataset.creator, "actor:U7");
  assert.match(
    makerCheckerNoteText(env),
    /Current actor: actor:U8; task creator: actor:U7\. You are not the creator, so decisions are enabled/
  );
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );
  assert.equal(state.decisionRequests.length, 0);
  assert.equal(state.createRequests.length, 0);
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );
});

test("task-only and approval-only deep links reuse normal discovery/gating without auto-decisions", async () => {
  // Task-only: loads the task and keeps the normal pending-approval discovery.
  const discovered = pendingApproval({
    approvalId: "approval-9",
    taskId: "task-2",
    taskRev: "5",
  });
  const taskOnly = taskDetail({
    taskId: "task-2",
    clientTaskId: "ui-task-2",
    creator: "actor:U7",
    approvals: [discovered],
  });
  const fixtures1 = {
    tasks: { "task-2": taskOnly },
    approvals: { "approval-9": discovered },
  };
  const state1 = revisionState([taskOnly]);
  const env1 = createClient(routeFixtures(fixtures1, state1), {
    location: "https://web.example/?task=task-2",
  });
  await env1.start();
  await env1.flush(60);
  assert.equal(env1.elements.get("taskId").value, "task-2");
  assert.equal(env1.elements.get("approvalId").value, "approval-9");
  assert.equal(state1.approvalFetches["approval-9"] || 0, 1);
  assert.match(env1.logText(), /Pending CORRECTION approval approval-9 discovered/);
  assert.equal(state1.decisionRequests.length, 0);
  assert.equal(env1.calls.some((call) => call.method !== "GET"), false);

  // Approval-only: sets the task id from the loaded approval and gates the
  // maker-checker creator using the loaded task-list row context.
  const approvalOnly = pendingApproval({
    approvalId: "approval-3",
    taskId: "task-3",
    taskRev: "5",
  });
  const task3 = taskDetail({
    taskId: "task-3",
    clientTaskId: "ui-task-3",
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [approvalOnly],
  });
  const fixtures2 = {
    tasks: { "task-3": task3 },
    approvals: { "approval-3": approvalOnly },
  };
  const state2 = revisionState([task3]);
  const env2 = createClient(routeFixtures(fixtures2, state2), {
    location: "https://web.example/?approval=approval-3",
  });
  await env2.start();
  await env2.flush(60);
  assert.equal(env2.elements.get("approvalId").value, "approval-3");
  assert.equal(env2.elements.get("taskId").value, "task-3");
  assert.equal(state2.approvalFetches["approval-3"] || 0, 1);
  // One list-enrichment fetch plus the approval-only task load.
  assert.equal(state2.taskDetailFetches["task-3"] || 0, 2);
  assert.match(env2.logText(), /Loaded task task-3: WAITING_DECISION rev 5\./);
  assert.equal(state2.decisionRequests.length, 0);
  const note = makerCheckerNote(env2);
  assert.ok(note);
  assert.equal(note.dataset.selfApprovalBlocked, "true");
  assert.equal(
    buttonWithText(env2.elements.get("approvalCard"), "CORRECT").disabled,
    true
  );
  assert.match(env2.elements.get("approvalCard").textContent, /approval-3/);
});

test("malformed, duplicate, encoded and unknown deep-link IDs are handled safely without auto-decisions", async () => {
  // Encoded XSS/path-traversal/whitespace values are rejected and never prefilled.
  const badFixtures = { tasks: {}, approvals: {} };
  const badState = revisionState([]);
  const badEnv = createClient(routeFixtures(badFixtures, badState), {
    location:
      "https://web.example/?task=%3Cscript%3Ewindow.pwned%3D1%3C%2Fscript%3E&approval=approval-1%2F..%2Ftask-1&project=bad%20id&token=SECRET",
  });
  await badEnv.start();
  await badEnv.flush(40);
  const badNotice = badEnv.elements.get("deepLinkNotice");
  assert.equal(badNotice.hidden, false);
  assert.match(badNotice.textContent, /invalid task parameter ignored/);
  assert.match(badNotice.textContent, /invalid approval parameter ignored/);
  assert.match(badNotice.textContent, /invalid project parameter ignored/);
  assert.doesNotMatch(badNotice.textContent, /SECRET|script|pwned/i);
  assert.equal(
    descendants(badNotice).filter((node) =>
      ["SCRIPT", "IMG", "IFRAME"].includes(node.tagName)
    ).length,
    0
  );
  assert.equal(badEnv.elements.get("taskId").value, "");
  assert.equal(badEnv.elements.get("approvalId").value, "");
  assert.equal(badEnv.elements.get("projectId").value, "P9");
  assert.equal(badState.approvalFetches["approval-1"] || 0, 0);
  assert.equal(badState.taskDetailFetches["task-1"] || 0, 0);
  const badListCall = badEnv.calls.find(
    (call) => call.method === "GET" && call.url.startsWith("/api/v1/tasks?")
  );
  assert.match(badListCall.url, /projectId=P9/);
  assert.match(badEnv.logText(), /Deep link: invalid task parameter ignored\./);
  assert.equal(
    badEnv.calls.some((call) => call.method !== "GET"),
    false
  );

  // Duplicate task params and empty approval/project params are ignored.
  const dupFixtures = {
    tasks: { "task-1": taskDetail({ approvals: [] }) },
    approvals: {},
  };
  const dupState = revisionState([]);
  const dupEnv = createClient(routeFixtures(dupFixtures, dupState), {
    location:
      "https://web.example/?task=task-1&task=task-2&approval=&project=",
  });
  await dupEnv.start();
  await dupEnv.flush(40);
  const dupNotice = dupEnv.elements.get("deepLinkNotice");
  assert.equal(dupNotice.hidden, false);
  assert.match(dupNotice.textContent, /multiple task parameters ignored/);
  assert.match(dupNotice.textContent, /empty approval parameter ignored/);
  assert.match(dupNotice.textContent, /empty project parameter ignored/);
  assert.equal(dupEnv.elements.get("taskId").value, "");
  assert.equal(dupEnv.elements.get("approvalId").value, "");
  assert.equal(dupState.taskDetailFetches["task-1"] || 0, 0);

  // Syntactically valid but unknown IDs prefill and use the existing safe
  // error handling; nothing crashes or writes.
  const unknownFixtures = { tasks: {}, approvals: {} };
  const unknownState = revisionState([]);
  const unknownEnv = createClient(routeFixtures(unknownFixtures, unknownState), {
    location:
      "https://web.example/?task=task-missing&approval=approval-missing",
  });
  await unknownEnv.start();
  await unknownEnv.flush(60);
  assert.equal(unknownEnv.elements.get("taskId").value, "task-missing");
  assert.equal(unknownEnv.elements.get("approvalId").value, "approval-missing");
  assert.match(unknownEnv.logText(), /Load task failed: HTTP 404 \(NOT_FOUND\): task not found/);
  assert.match(
    unknownEnv.logText(),
    /Load approval failed: HTTP 404 \(NOT_FOUND\): approval not found/
  );
  assert.match(unknownEnv.elements.get("taskOutput").textContent, /Load failed:/);
  assert.equal(unknownEnv.elements.get("approvalCard").textContent, "No approval loaded.");
  assert.equal(unknownEnv.elements.get("deepLinkNotice").hidden, true);
  assert.equal(unknownState.decisionRequests.length, 0);
  assert.equal(
    unknownEnv.calls.some((call) => call.method !== "GET"),
    false
  );

  // A valid task with an invalid project still loads the task on the default
  // project and reports only the project parameter warning.
  const task1 = taskDetail({ approvals: [] });
  const projectFixtures = { tasks: { "task-1": task1 }, approvals: {} };
  const projectState = revisionState([task1]);
  const projectEnv = createClient(routeFixtures(projectFixtures, projectState), {
    location: "https://web.example/?task=task-1&project=..%2Fsecret",
  });
  await projectEnv.start();
  await projectEnv.flush(60);
  assert.equal(projectEnv.elements.get("taskId").value, "task-1");
  assert.equal(projectEnv.elements.get("projectId").value, "P9");
  assert.equal(projectEnv.elements.get("deepLinkNotice").hidden, false);
  assert.match(
    projectEnv.elements.get("deepLinkNotice").textContent,
    /invalid project parameter ignored/
  );
  // One list-enrichment fetch plus the deep-link task load.
  assert.equal(projectState.taskDetailFetches["task-1"] || 0, 2);
  assert.match(projectEnv.logText(), /Loaded task task-1/);
});

test("copy approval/task links produces safe exact URLs, encodes IDs and never includes secrets", async () => {
  const approval = pendingApproval({
    approvalId: "approval-1",
    taskId: "task-1",
    taskRev: "5",
  });
  const task = taskDetail({ approvals: [approval] });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": approval },
  };
  const state = revisionState([task]);
  const writes = [];
  const env = createClient(routeFixtures(fixtures, state), {
    location:
      "https://web.example/?task=task-1&approval=approval-1&token=SECRET",
    clipboard: {
      writeText: async (text) => {
        writes.push(text);
      },
    },
  });
  await env.start();
  await env.flush(60);

  await env.click("copyApprovalLink");
  assert.equal(writes.length, 1);
  assert.equal(
    writes[0],
    "https://web.example/?task=task-1&approval=approval-1"
  );
  assert.doesNotMatch(writes[0], /SECRET|token/);
  assert.equal(env.elements.get("approvalCopyStatus").hidden, false);
  assert.match(env.elements.get("approvalCopyStatus").className, /success/);
  assert.equal(
    env.elements.get("approvalCopyStatus").textContent,
    "Copied approval link: https://web.example/?task=task-1&approval=approval-1"
  );
  assert.equal(env.elements.get("approvalCopyFallbackField").hidden, true);
  assert.match(
    env.logText(),
    /Copied approval link: https:\/\/web\.example\/\?task=task-1&approval=approval-1/
  );

  await env.click("copyTaskLink");
  assert.equal(writes.length, 2);
  assert.equal(writes[1], "https://web.example/?task=task-1");
  assert.equal(env.elements.get("taskCopyStatus").hidden, false);
  assert.match(env.elements.get("taskCopyStatus").className, /success/);
  assert.equal(
    env.elements.get("taskCopyStatus").textContent,
    "Copied task link: https://web.example/?task=task-1"
  );
  assert.equal(env.elements.get("taskCopyFallbackField").hidden, true);
  assert.match(env.logText(), /Copied task link: https:\/\/web\.example\/\?task=task-1/);
  // Copying is read-only: no decision/create requests and approval gating intact.
  assert.equal(state.decisionRequests.length, 0);
  assert.equal(state.createRequests.length, 0);
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );

  // Under a path prefix, origin+pathname is preserved; IDs are URL-encoded
  // round-trip safely through the deep link parser.
  const colonTaskId = "task:1";
  const colonApprovalId = "approval:2";
  const colonApproval = pendingApproval({
    approvalId: colonApprovalId,
    taskId: colonTaskId,
    taskRev: "5",
  });
  const colonTask = taskDetail({
    taskId: colonTaskId,
    clientTaskId: "ui-task-colon",
    approvals: [colonApproval],
  });
  const colonFixtures = {
    tasks: { [colonTaskId]: colonTask },
    approvals: { [colonApprovalId]: colonApproval },
  };
  const colonState = revisionState([colonTask]);
  const colonWrites = [];
  const colonEnv = createClient(routeFixtures(colonFixtures, colonState), {
    location:
      "https://web.example/app/?task=task%3A1&approval=approval%3A2",
    clipboard: {
      writeText: async (text) => {
        colonWrites.push(text);
      },
    },
  });
  await colonEnv.start();
  await colonEnv.flush(60);
  assert.equal(colonEnv.elements.get("taskId").value, colonTaskId);
  assert.equal(colonEnv.elements.get("approvalId").value, colonApprovalId);
  await colonEnv.click("copyApprovalLink");
  assert.equal(
    colonWrites[0],
    "https://web.example/app/?task=task%3A1&approval=approval%3A2"
  );
  await colonEnv.click("copyTaskLink");
  assert.equal(
    colonWrites[1],
    "https://web.example/app/?task=task%3A1"
  );

  // Errors when nothing is loaded: no clipboard write, clear inline message.
  const emptyWrites = [];
  const emptyEnv = createClient(
    routeFixtures({ tasks: {}, approvals: {} }, revisionState([])),
    {
      location: "https://web.example/",
      clipboard: {
        writeText: async (text) => {
          emptyWrites.push(text);
        },
      },
    }
  );
  await emptyEnv.start();
  await emptyEnv.flush(40);
  await emptyEnv.click("copyApprovalLink");
  assert.equal(emptyWrites.length, 0);
  assert.equal(emptyEnv.elements.get("approvalCopyStatus").hidden, false);
  assert.match(emptyEnv.elements.get("approvalCopyStatus").className, /error/);
  assert.equal(
    emptyEnv.elements.get("approvalCopyStatus").textContent,
    "Load an approval before copying an approval link."
  );
  await emptyEnv.click("copyTaskLink");
  assert.equal(emptyWrites.length, 0);
  assert.equal(emptyEnv.elements.get("taskCopyStatus").hidden, false);
  assert.match(emptyEnv.elements.get("taskCopyStatus").className, /error/);
  assert.equal(
    emptyEnv.elements.get("taskCopyStatus").textContent,
    "Load or enter a task id before copying a task link."
  );
});

test("copy-link clipboard failures fall back safely to manual copy and legacy copy", async () => {
  // Clipboard API rejects: manual fallback field + warning status with URL.
  const approval = pendingApproval();
  const task = taskDetail({ approvals: [approval] });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": approval },
  };
  let attempts = 0;
  const rejectedEnv = createClient(routeFixtures(fixtures, revisionState([task])), {
    location: "https://web.example/?task=task-1&approval=approval-1",
    clipboard: {
      writeText: async () => {
        attempts += 1;
        throw new Error("denied by policy");
      },
    },
  });
  await rejectedEnv.start();
  await rejectedEnv.flush(60);
  await rejectedEnv.click("copyApprovalLink");
  await rejectedEnv.flush();
  assert.equal(attempts, 1);
  assert.equal(rejectedEnv.elements.get("approvalCopyStatus").hidden, false);
  assert.match(rejectedEnv.elements.get("approvalCopyStatus").className, /warning/);
  assert.match(
    rejectedEnv.elements.get("approvalCopyStatus").textContent,
    /Clipboard unavailable \(denied by policy\)\. Copy the approval link manually: https:\/\/web\.example\/\?task=task-1&approval=approval-1/
  );
  assert.equal(rejectedEnv.elements.get("approvalCopyFallbackField").hidden, false);
  assert.equal(
    rejectedEnv.elements.get("approvalCopyFallback").value,
    "https://web.example/?task=task-1&approval=approval-1"
  );
  assert.match(
    rejectedEnv.logText(),
    /Copy approval link failed; manual copy fallback shown \(denied by policy\)\./
  );
  assert.equal(
    rejectedEnv.calls.some((call) => call.method !== "GET"),
    false
  );

  // No clipboard API at all: task-link manual fallback.
  const noClipboardEnv = createClient(
    routeFixtures(fixtures, revisionState([task])),
    { location: "https://web.example/?task=task-1&approval=approval-1" }
  );
  await noClipboardEnv.start();
  await noClipboardEnv.flush(60);
  await noClipboardEnv.click("copyTaskLink");
  await noClipboardEnv.flush();
  assert.match(
    noClipboardEnv.elements.get("taskCopyStatus").textContent,
    /Clipboard unavailable \(Clipboard API unavailable\)\. Copy the task link manually: https:\/\/web\.example\/\?task=task-1/
  );
  assert.equal(noClipboardEnv.elements.get("taskCopyFallbackField").hidden, false);
  assert.equal(
    noClipboardEnv.elements.get("taskCopyFallback").value,
    "https://web.example/?task=task-1"
  );

  // Legacy execCommand copy succeeds when the async clipboard is unavailable.
  const legacyCopied = [];
  const legacyEnv = createClient(routeFixtures(fixtures, revisionState([task])), {
    location: "https://web.example/?task=task-1&approval=approval-1",
    clipboard: {
      writeText: async () => {
        throw new Error("clipboard blocked");
      },
    },
    legacyCopy: (body) => {
      const area = descendants(body).find((node) => node.tagName === "TEXTAREA");
      legacyCopied.push(area ? area.value : "");
      return true;
    },
  });
  await legacyEnv.start();
  await legacyEnv.flush(60);
  await legacyEnv.click("copyApprovalLink");
  await legacyEnv.flush();
  assert.deepEqual(legacyCopied, [
    "https://web.example/?task=task-1&approval=approval-1",
  ]);
  assert.equal(legacyEnv.elements.get("approvalCopyStatus").hidden, false);
  assert.match(legacyEnv.elements.get("approvalCopyStatus").className, /success/);
  assert.equal(
    legacyEnv.elements.get("approvalCopyStatus").textContent,
    "Copied approval link: https://web.example/?task=task-1&approval=approval-1"
  );
  assert.equal(legacyEnv.elements.get("approvalCopyFallbackField").hidden, true);
  assert.match(
    legacyEnv.logText(),
    /Copied approval link: https:\/\/web\.example\/\?task=task-1&approval=approval-1/
  );
});

test("management overview renders metrics, queue and opens a queue item read-only without auto-deciding", async () => {
  const approval = pendingApproval({
    approvalId: "approval-1",
    taskId: "task-1",
    taskRev: "5",
  });
  const task = taskDetail({
    taskId: "task-1",
    approvals: [approval],
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: false,
    },
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": approval },
  };
  const state = revisionState([]);
  state.scenarioPacks = [
    scenarioPackFixture({
      id: "frontend-change",
      version: "1.0.0",
      name: "Frontend change",
      riskLevel: "MEDIUM",
    }),
    scenarioPackFixture({
      id: "controlled-fix",
      version: "1.2.0",
      name: "Controlled fix",
      riskLevel: "HIGH",
    }),
  ];
  state.overview = {
    generatedAt: "2026-12-24T13:30:00Z",
    access: { canApproveMakerChecker: false, projectScopedRole: null },
    tasks: {
      total: 7,
      byPhase: {
        QUEUED: 0,
        PREPARING: 0,
        RUNNING: 1,
        HOLDING: 0,
        WAITING_DECISION: 2,
        CORRECTING: 1,
        VERIFYING: 0,
        AWAITING_ACCEPTANCE: 0,
        DONE: 3,
        BLOCKED: 0,
        STOPPING: 0,
        CANCELLED: 0,
        FAILED: 0,
      },
      makerCheckerRequired: 2,
      last24h: 3,
      last7d: 5,
      scenarioUsage: [
        { scenarioPackId: "frontend-change", scenarioPackVersion: "1.0.0", count: 2 },
        { scenarioPackId: null, scenarioPackVersion: null, count: 1 },
        { scenarioPackId: "controlled-fix", scenarioPackVersion: "1.2.0", count: 1 },
      ],
    },
    approvals: {
      total: 6,
      byState: { PENDING: 3, DECIDED: 2, EXPIRED: 1, SUPERSEDED: 0 },
      byKind: { CORRECTION: 4, FINAL: 2 },
      pending: 3,
      pendingMakerChecker: 2,
      oldestPendingAgeSeconds: 125,
      avgPendingAgeSeconds: 62.5,
      decisions: {
        total: 2,
        byKindChoice: { "CORRECTION:CORRECT": 1, "FINAL:ACCEPT": 1 },
        makerCheckerDecided: 1,
      },
      waitSeconds: {
        avg: 14.25,
        median: 12.5,
        sampleCount: 2,
        byKind: {
          CORRECTION: { avg: 16.5, median: 16.5, sampleCount: 1 },
          FINAL: { avg: 12, median: 12, sampleCount: 1 },
        },
      },
    },
    queue: [
      {
        approvalId: "approval-1",
        taskId: "task-1",
        kind: "CORRECTION",
        state: "PENDING",
        taskRev: "5",
        approvalRev: "1",
        creator: "actor:U7",
        phase: "WAITING_DECISION",
        goalVersion: "1",
        scenarioPackId: "frontend-change",
        scenarioPackVersion: "1.0.0",
        makerCheckerRequired: false,
        expiresAt: "2026-12-22T09:15:00Z",
        remainingSeconds: 120,
        ageSeconds: 30,
        createdAt: "2026-12-24T13:00:00Z",
      },
      {
        approvalId: "approval-2",
        taskId: "task-2",
        kind: "FINAL",
        state: "PENDING",
        taskRev: "8",
        approvalRev: "1",
        creator: "actor:U7",
        phase: "AWAITING_ACCEPTANCE",
        goalVersion: "2",
        scenarioPackId: null,
        scenarioPackVersion: null,
        makerCheckerRequired: false,
        expiresAt: "2026-12-22T09:30:00Z",
        remainingSeconds: 60,
        ageSeconds: 600,
        createdAt: "2026-12-24T11:00:00Z",
      },
    ],
    queueLimit: 20,
    queueTruncated: false,
    projectPendingApprovals: 3,
    nodes: {
      total: 3,
      online: 2,
      offline: 1,
      items: [
        { nodeId: "N3", online: true, lastSeen: "2026-12-24T13:29:00Z", harness: "codex" },
        { nodeId: "N4", online: false, lastSeen: "2026-12-24T12:00:00Z", harness: "claude" },
      ],
      truncated: false,
    },
    controls: {
      commands: {
        byKind: { START_RUN: 3, STEER_RUN: 1, EXPORT_WORKSPACE: 2 },
        byStatus: { APPLIED: 4, UNSUPPORTED: 1 },
      },
      steer: { total: 3, APPLIED: 1, REJECTED: 1, UNSUPPORTED: 1, UNKNOWN: 0 },
      takeovers: {
        total: 2,
        byState: { CLAIMED: 1, FAILED: 1 },
        failed: 1,
        claimed: 1,
      },
      exports: 2,
      handoffs: 1,
    },
    notifications: {
      total: 4,
      deliveriesByStatus: { PENDING: 1, RETRY: 1, SENT: 1, FAILED: 1 },
    },
    evidence: { contextManifests: 5, evidenceBundles: 2, handoffs: 1 },
    audit: { outboxEvents: 9 },
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  await env.flush(40);

  assert.equal(state.overviewRequests.length, 1);
  assert.equal(state.overviewRequests[0].projectId, "P9");
  assert.equal(state.overviewRequests[0].url, "/api/v1/projects/P9/overview");
  assert.equal(state.overviewRequests[0].headers["X-Actor"], "actor:U7");
  assert.equal(state.overviewRequests[0].headers["X-Node-Id"], undefined);
  assert.equal(state.overviewRequests[0].headers["X-Node-Token"], undefined);
  assert.equal(env.elements.get("overviewContent").hidden, false);
  assert.equal(env.elements.get("overviewNotice").hidden, true);
  assert.equal(env.elements.get("overviewProjectLabel").textContent, "Project: P9");
  assert.match(env.elements.get("overviewStatus").textContent, /Overview loaded for P9 \(read-only\)\./);
  assert.match(env.elements.get("overviewGeneratedAt").textContent, /Generated at: 2026-12-24T13:30:00Z/);
  assert.match(env.elements.get("overviewGeneratedAt").textContent, /read-only/);
  assert.match(env.elements.get("overviewAccessHint").textContent, /Read-only management overview/);
  assert.match(env.elements.get("overviewAccessHint").textContent, /Approver: no/);
  assert.match(env.elements.get("overviewAccessHint").textContent, /only your own pending approvals/);
  assert.match(env.elements.get("overviewAccessHint").textContent, /Project pending approvals: 3; actionable rows returned: 2/);
  assert.equal(env.elements.get("overviewEmptyNote").hidden, true);

  const tasksText = env.elements.get("overviewTasks").textContent;
  for (const pattern of [
    /Tasks total 7/,
    /Maker-checker tasks 2/,
    /Tasks last 24h 3/,
    /Tasks last 7d 5/,
    /phase WAITING_DECISION 2/,
    /phase DONE 3/,
    /phase FAILED 0/,
    /Scenario Frontend change \(frontend-change@1\.0\.0\) 2/,
    /Scenario unknown 1/,
    /Scenario Controlled fix \(controlled-fix@1\.2\.0\) 1/,
  ]) {
    assert.match(tasksText, pattern);
  }
  const approvalsText = env.elements.get("overviewApprovals").textContent;
  for (const pattern of [
    /Approvals total 6/,
    /Pending approvals 3/,
    /Pending maker-checker 2/,
    /Oldest pending age 125s/,
    /Average pending age 62\.5s/,
    /state PENDING 3/,
    /state EXPIRED 1/,
    /kind CORRECTION 4/,
    /Decisions total 2/,
    /Maker-checker decided 1/,
    /choice CORRECTION:CORRECT 1/,
    /choice FINAL:ACCEPT 1/,
    /Wait avg 14\.25s/,
    /Wait median 12\.5s/,
    /Wait samples 2/,
    /Wait CORRECTION avg 16\.5s/,
    /Wait FINAL median 12s/,
  ]) {
    assert.match(approvalsText, pattern);
  }
  assert.match(env.elements.get("overviewNodes").textContent, /Nodes total 3/);
  assert.match(env.elements.get("overviewNodes").textContent, /Nodes online 2/);
  assert.match(env.elements.get("overviewNodes").textContent, /Nodes offline 1/);
  assert.match(env.elements.get("overviewNodes").textContent, /node N3 online/);
  assert.match(env.elements.get("overviewNodes").textContent, /harness codex/);
  const controlsText = env.elements.get("overviewControls").textContent;
  for (const pattern of [
    /command START_RUN 3/,
    /command status APPLIED 4/,
    /Steer total 3/,
    /Steer UNSUPPORTED 1/,
    /Takeovers total 2/,
    /Takeovers failed 1/,
    /takeover CLAIMED 1/,
    /Exports \(EXPORT_WORKSPACE\) 2/,
    /Handoffs 1/,
  ]) {
    assert.match(controlsText, pattern);
  }
  assert.match(env.elements.get("overviewNotifications").textContent, /Notifications total 4/);
  assert.match(env.elements.get("overviewNotifications").textContent, /delivery PENDING 1/);
  assert.match(env.elements.get("overviewNotifications").textContent, /delivery FAILED 1/);
  const evidenceText = env.elements.get("overviewEvidence").textContent;
  assert.match(evidenceText, /Context manifests 5/);
  assert.match(evidenceText, /Evidence bundles 2/);
  assert.match(evidenceText, /Handoffs 1/);
  assert.match(evidenceText, /Outbox events 9/);

  // Actionable queue: oldest-first rows, badges, IDs and read-only actions.
  assert.match(env.elements.get("overviewQueueSummary").textContent, /Project pending approvals: 3/);
  assert.match(env.elements.get("overviewQueueSummary").textContent, /actionable rows: 2/);
  assert.match(env.elements.get("overviewQueueSummary").textContent, /rendered: 2/);
  assert.match(env.elements.get("overviewQueueSummary").textContent, /truncated: no/);
  assert.match(env.elements.get("overviewQueueSummary").textContent, /oldest first/);
  assert.equal(env.elements.get("overviewQueueEmpty").hidden, true);
  const rows = overviewQueueRows(env);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].dataset.approvalId, "approval-1");
  assert.equal(rows[0].dataset.taskId, "task-1");
  assert.equal(rows[0].dataset.makerCheckerRequired, "false");
  assert.match(rows[0].textContent, /approval-1 · CORRECTION/);
  assert.match(rows[0].textContent, /kind CORRECTION/);
  assert.match(rows[0].textContent, /phase WAITING_DECISION/);
  assert.match(rows[0].textContent, /Scenario: Frontend change \(frontend-change@1\.0\.0\)/);
  assert.match(rows[0].textContent, /remaining 120s/);
  assert.match(rows[0].textContent, /age 30s/);
  assert.match(rows[0].textContent, /task task-1 · creator actor:U7 · goal v1 · task rev 5 · approval rev 1/);
  assert.match(rows[0].textContent, /expires 2026-12-22T09:15:00Z/);
  assert.match(rows[0].textContent, /created 2026-12-24T13:00:00Z/);
  assert.ok(buttonWithText(rows[0], "Review"));
  assert.ok(buttonWithText(rows[0], "Open"));
  assert.equal(rows[0].dataset.approvalId, "approval-1");
  assert.equal(rows[1].dataset.approvalId, "approval-2");
  assert.match(rows[1].textContent, /approval-2 · FINAL/);
  assert.match(rows[1].textContent, /remaining 60s/);
  assert.match(rows[1].textContent, /age 600s/);
  // Initial overview/render path made only GETs.
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );

  // Review only loads task + approval through the existing pinned flow; it
  // never decides or creates anything.
  buttonWithText(rows[0], "Review").click();
  await env.flush(60);
  assert.equal(env.elements.get("taskId").value, "task-1");
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  assert.equal(state.taskDetailFetches["task-1"] || 0, 1);
  assert.equal(state.approvalFetches["approval-1"] || 0, 1);
  assert.match(env.elements.get("approvalCard").textContent, /approval-1/);
  assert.match(env.logText(), /Loaded task task-1: WAITING_DECISION rev 5\./);
  assert.match(env.logText(), /Overview queue: loaded task task-1 and approval approval-1 for review; no decision was made\./);
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );
  assert.equal(state.decisionRequests.length, 0);
  assert.equal(state.createRequests.length, 0);
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );
});

test("overview approver/creator hints and maker-checker gating stay correct when opening queue rows", async () => {
  // Authorized approver: maker-checker row from another creator is actionable.
  const makerApproval = pendingApproval({
    approvalId: "approval-2",
    taskId: "task-2",
    taskRev: "5",
  });
  const makerTask = taskDetail({
    taskId: "task-2",
    clientTaskId: "ui-task-7",
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [makerApproval],
  });
  const makerFixtures = {
    tasks: { "task-2": makerTask },
    approvals: { "approval-2": makerApproval },
  };
  const approverState = revisionState([]);
  approverState.overview = {
    access: { canApproveMakerChecker: true, projectScopedRole: "P9:approver" },
    queue: [
      {
        approvalId: "approval-2",
        taskId: "task-2",
        kind: "CORRECTION",
        state: "PENDING",
        taskRev: "5",
        approvalRev: "1",
        creator: "actor:U7",
        phase: "WAITING_DECISION",
        goalVersion: "1",
        scenarioPackId: null,
        scenarioPackVersion: null,
        makerCheckerRequired: true,
        expiresAt: "2026-12-22T09:15:00Z",
        remainingSeconds: 90,
        ageSeconds: 45,
        createdAt: "2026-12-24T13:00:00Z",
      },
    ],
    queueLimit: 20,
    queueTruncated: false,
    projectPendingApprovals: 1,
  };
  const approverEnv = createClient(routeFixtures(makerFixtures, approverState), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U8",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
        rolesHeader: "X-Authenticated-Roles",
        roles: ["approver"],
      },
    },
  });
  await approverEnv.start();
  await approverEnv.flush(40);
  assert.match(
    approverEnv.elements.get("overviewAccessHint").textContent,
    /Approver: yes \(project-scoped role P9:approver\)/
  );
  assert.match(
    approverEnv.elements.get("overviewAccessHint").textContent,
    /maker-checker approvals from other creators you are authorized to decide/
  );
  const approverRows = overviewQueueRows(approverEnv);
  assert.equal(approverRows.length, 1);
  assert.equal(approverRows[0].dataset.makerCheckerRequired, "true");
  const policyBadge = descendants(approverRows[0]).find(
    (node) => node.textContent === "maker-checker"
  );
  assert.ok(policyBadge);
  assert.match(policyBadge.className, /badge policy/);
  buttonWithText(approverRows[0], "Review").click();
  await approverEnv.flush(60);
  assert.equal(approverEnv.elements.get("taskId").value, "task-2");
  assert.equal(approverEnv.elements.get("approvalId").value, "approval-2");
  assert.equal(approverState.approvalFetches["approval-2"] || 0, 1);
  const approverNote = makerCheckerNote(approverEnv);
  assert.ok(approverNote);
  assert.equal(approverNote.dataset.selfApprovalBlocked, "false");
  assert.equal(approverNote.dataset.currentActor, "actor:U8");
  assert.equal(approverNote.dataset.creator, "actor:U7");
  assert.equal(
    buttonWithText(approverEnv.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );
  assert.equal(approverState.decisionRequests.length, 0);
  assert.equal(
    approverEnv.calls.some((call) => call.method !== "GET"),
    false
  );

  // Creator with an approver role: opening a maker-checker overview row still
  // hits creator self-approval gating (buttons disabled, no A3 request).
  const creatorApproval = pendingApproval({
    approvalId: "approval-3",
    taskId: "task-3",
    taskRev: "5",
  });
  const creatorTask = taskDetail({
    taskId: "task-3",
    clientTaskId: "ui-task-3",
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
    },
    approvals: [creatorApproval],
  });
  const creatorFixtures = {
    tasks: { "task-3": creatorTask },
    approvals: { "approval-3": creatorApproval },
  };
  const creatorState = revisionState([]);
  creatorState.overview = {
    access: { canApproveMakerChecker: true, projectScopedRole: null },
    queue: [
      {
        approvalId: "approval-3",
        taskId: "task-3",
        kind: "CORRECTION",
        state: "PENDING",
        taskRev: "5",
        approvalRev: "1",
        creator: "actor:U7",
        phase: "WAITING_DECISION",
        goalVersion: "1",
        scenarioPackId: null,
        scenarioPackVersion: null,
        makerCheckerRequired: true,
        expiresAt: "2026-12-22T09:15:00Z",
        remainingSeconds: 80,
        ageSeconds: 40,
        createdAt: "2026-12-24T13:00:00Z",
      },
    ],
    queueLimit: 20,
    queueTruncated: false,
    projectPendingApprovals: 1,
  };
  const creatorEnv = createClient(routeFixtures(creatorFixtures, creatorState), {
    identity: {
      status: 200,
      data: {
        mode: "trusted-header",
        identityHeader: "X-Authenticated-Subject",
        actor: "actor:U7",
        authenticated: true,
        actorEditable: false,
        projectClaimsHeader: "X-Authenticated-Projects",
        projects: ["P9"],
        rolesHeader: "X-Authenticated-Roles",
        roles: ["approver"],
      },
    },
  });
  await creatorEnv.start();
  await creatorEnv.flush(40);
  const creatorRows = overviewQueueRows(creatorEnv);
  assert.equal(creatorRows.length, 1);
  buttonWithText(creatorRows[0], "Open").click();
  await creatorEnv.flush(60);
  assert.equal(creatorEnv.elements.get("taskId").value, "task-3");
  assert.equal(creatorEnv.elements.get("approvalId").value, "approval-3");
  const creatorNote = makerCheckerNote(creatorEnv);
  assert.ok(creatorNote);
  assert.equal(creatorNote.dataset.selfApprovalBlocked, "true");
  assert.equal(
    creatorNote.textContent,
    "Maker-checker required: another approver must decide; creator cannot self-approve."
  );
  for (const choice of ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    assert.equal(
      buttonWithText(creatorEnv.elements.get("approvalCard"), choice).disabled,
      true,
      choice
    );
  }
  buttonWithText(creatorEnv.elements.get("approvalCard"), "CORRECT").click();
  await creatorEnv.flush(40);
  assert.equal(creatorState.decisionRequests.length, 0);
  assert.equal(
    creatorEnv.elements.get("approvalDecisionAlert").textContent,
    "Maker-checker required: another approver must decide; creator cannot self-approve."
  );
  assert.equal(
    creatorEnv.calls.some((call) => call.method !== "GET"),
    false
  );
});

test("overview empty project renders zeros, empty notes and an empty queue without errors", async () => {
  const state = revisionState([]);
  const env = createClient(routeFixtures({ tasks: {}, approvals: {} }, state));
  await env.start();
  await env.flush(40);
  assert.equal(state.overviewRequests.length, 1);
  assert.equal(env.elements.get("overviewContent").hidden, false);
  assert.equal(env.elements.get("overviewNotice").hidden, true);
  assert.equal(env.elements.get("overviewEmptyNote").hidden, false);
  assert.match(
    env.elements.get("overviewEmptyNote").textContent,
    /No tasks or approvals recorded for project P9 yet; metrics show zeros and the queue is empty\./
  );
  assert.match(env.elements.get("overviewTasks").textContent, /Tasks total 0/);
  assert.match(env.elements.get("overviewTasks").textContent, /phase QUEUED 0/);
  assert.match(env.elements.get("overviewTasks").textContent, /Scenario usage none/);
  assert.match(env.elements.get("overviewApprovals").textContent, /Approvals total 0/);
  assert.match(env.elements.get("overviewApprovals").textContent, /Oldest pending age n\/a/);
  assert.match(env.elements.get("overviewApprovals").textContent, /Wait avg n\/a/);
  assert.match(env.elements.get("overviewApprovals").textContent, /Decisions by choice none/);
  assert.match(env.elements.get("overviewNodes").textContent, /Nodes total 0/);
  assert.match(env.elements.get("overviewNodes").textContent, /Node directory none/);
  assert.match(env.elements.get("overviewNotifications").textContent, /Notifications total 0/);
  assert.match(env.elements.get("overviewNotifications").textContent, /delivery PENDING 0/);
  assert.match(env.elements.get("overviewEvidence").textContent, /Context manifests 0/);
  assert.match(env.elements.get("overviewEvidence").textContent, /Outbox events 0/);
  assert.match(
    env.elements.get("overviewQueueSummary").textContent,
    /Project pending approvals: 0 · actionable rows: 0 · rendered: 0 · queue limit: 20 · truncated: no/
  );
  assert.equal(overviewQueueRows(env).length, 0);
  assert.equal(env.elements.get("overviewQueueEmpty").hidden, false);
  assert.match(
    env.elements.get("overviewQueueEmpty").textContent,
    /No actionable pending approvals for your actor in this project\./
  );
  assert.match(env.elements.get("overviewStatus").textContent, /Overview loaded for P9 \(read-only\)\./);
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );
});

test("overview error states map safely (403/404/401/400/network/malformed/stale) and manual refresh recovers", async () => {
  let mode = "403";
  const state = revisionState([]);
  state.overviewHandler = async () => {
    if (mode === "403") {
      return {
        status: 403,
        data: {
          code: "FORBIDDEN",
          message: "project access is required for the project overview",
        },
      };
    }
    if (mode === "404") {
      return {
        status: 404,
        data: { code: "NOT_FOUND", message: "route not found" },
      };
    }
    if (mode === "401") {
      return {
        status: 401,
        data: { code: "UNAUTHENTICATED", message: "trusted identity is missing" },
      };
    }
    if (mode === "400") {
      return {
        status: 400,
        data: { code: "INVALID_REQUEST", message: "invalid project id" },
      };
    }
    if (mode === "malformed") {
      return {
        status: 200,
        data: { schemaVersion: "2", projectId: "P9", tasks: { total: 1 } },
      };
    }
    if (mode === "html") {
      return { status: 200, text: "<html><body>not json</body></html>" };
    }
    if (mode === "500") {
      return {
        status: 500,
        data: { code: "INTERNAL", message: "overview query failed" },
      };
    }
    return {
      status: 200,
      data: overviewPayload("P9", {
        generatedAt: "2026-12-24T13:35:00Z",
        tasks: { total: 2 },
        approvals: { total: 1, pending: 1 },
      }),
    };
  };
  const env = createClient(routeFixtures({ tasks: {}, approvals: {} }, state));
  await env.start();
  await env.flush(40);

  // 403: explicit authorization guidance, no metrics rendered.
  assert.equal(env.elements.get("overviewContent").hidden, true);
  assert.equal(env.elements.get("overviewNotice").hidden, false);
  assert.match(env.elements.get("overviewNotice").className, /error/);
  const forbiddenText = env.elements.get("overviewNotice").textContent;
  for (const pattern of [
    /HTTP 403 FORBIDDEN/,
    /project access is required for the project overview/,
    /not authorized for this project/,
    /project claim\/device binding/,
    /<project>:approver/,
    /read-only/,
  ]) {
    assert.match(forbiddenText, pattern);
  }
  assert.equal(env.elements.get("overviewStatus").textContent, "Overview unavailable.");
  assert.match(env.logText(), /Load overview failed: HTTP 403 \(FORBIDDEN\): project access is required/);
  assert.equal(env.elements.get("refreshOverviewButton").disabled, false);

  // 404: legacy/allowlist hint.
  mode = "404";
  await env.click("refreshOverviewButton");
  await env.flush(40);
  assert.match(env.elements.get("overviewNotice").textContent, /HTTP 404 NOT_FOUND/);
  assert.match(env.elements.get("overviewNotice").textContent, /legacy/);
  assert.match(env.elements.get("overviewNotice").textContent, /web\/Caddy allowlist/);
  assert.match(env.elements.get("overviewNotice").textContent, /GET \/api\/v1\/projects\/P9\/overview/);
  assert.equal(env.elements.get("overviewContent").hidden, true);
  assert.match(env.logText(), /Load overview failed: HTTP 404 \(NOT_FOUND\): route not found/);

  // 401: sign-in guidance.
  mode = "401";
  await env.click("refreshOverviewButton");
  await env.flush(40);
  assert.match(env.elements.get("overviewNotice").textContent, /UNAUTHENTICATED/);
  assert.match(env.elements.get("overviewNotice").textContent, /Sign in through the configured identity proxy/);
  assert.match(env.elements.get("overviewNotice").textContent, /HTTP 401/);

  // 400: project input guidance.
  mode = "400";
  await env.click("refreshOverviewButton");
  await env.flush(40);
  assert.match(env.elements.get("overviewNotice").textContent, /INVALID_REQUEST/);
  assert.match(env.elements.get("overviewNotice").textContent, /Check the Project input/);

  // Network/transport failure.
  state.overviewHandler = null;
  state.overviewError = new Error("network offline");
  await env.click("refreshOverviewButton");
  await env.flush(40);
  assert.match(env.elements.get("overviewNotice").textContent, /Overview could not be loaded: network offline/);
  assert.match(env.elements.get("overviewNotice").textContent, /Refresh overview to retry/);
  assert.equal(env.elements.get("overviewContent").hidden, true);
  state.overviewError = null;

  // Malformed responses (unsupported schema / non-JSON) never crash or render.
  state.overviewHandler = async () => {
    if (mode === "html") {
      return { status: 200, text: "<html><body>not json</body></html>" };
    }
    return {
      status: 200,
      data: { schemaVersion: "2", projectId: "P9", tasks: { total: 1 } },
    };
  };
  mode = "malformed";
  await env.click("refreshOverviewButton");
  await env.flush(40);
  assert.match(env.elements.get("overviewNotice").textContent, /Overview response was malformed/);
  assert.match(env.elements.get("overviewNotice").textContent, /unsupported overview schemaVersion 2/);
  assert.equal(env.elements.get("overviewContent").hidden, true);
  assert.equal(env.elements.get("overviewStatus").textContent, "Overview unavailable (malformed response).");
  mode = "html";
  await env.click("refreshOverviewButton");
  await env.flush(40);
  assert.match(env.elements.get("overviewNotice").textContent, /Overview response was malformed/);
  assert.equal(env.elements.get("overviewContent").hidden, true);

  // Manual retry recovers and renders metrics.
  state.overviewHandler = async () => ({
    status: 200,
    data: overviewPayload("P9", {
      generatedAt: "2026-12-24T13:35:00Z",
      tasks: { total: 2 },
      approvals: { total: 1, pending: 1 },
    }),
  });
  await env.click("refreshOverviewButton");
  await env.flush(40);
  assert.equal(env.elements.get("overviewNotice").hidden, true);
  assert.equal(env.elements.get("overviewContent").hidden, false);
  assert.match(env.elements.get("overviewTasks").textContent, /Tasks total 2/);
  assert.match(env.elements.get("overviewGeneratedAt").textContent, /2026-12-24T13:35:00Z/);
  assert.match(env.elements.get("overviewStatus").textContent, /Overview loaded for P9 \(read-only\)\./);
  assert.match(env.logText(), /Loaded overview for P9 \(read-only\)\./);

  // A failed manual refresh of the same project retains the last good metrics
  // as explicitly stale (safe: no wrong-project data), with the error shown.
  state.overviewHandler = async () => ({
    status: 500,
    data: { code: "INTERNAL", message: "overview query failed" },
  });
  await env.click("refreshOverviewButton");
  await env.flush(40);
  assert.equal(env.elements.get("overviewContent").hidden, false);
  assert.match(env.elements.get("overviewTasks").textContent, /Tasks total 2/);
  assert.equal(env.elements.get("overviewNotice").hidden, false);
  assert.match(env.elements.get("overviewNotice").textContent, /Overview failed \(INTERNAL\):.*overview query failed/);
  assert.match(env.elements.get("overviewGeneratedAt").textContent, /showing last loaded data \(refresh failed\)/);
  assert.match(env.elements.get("overviewStatus").textContent, /Showing last loaded overview for P9 \(read-only\); refresh failed\./);
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );
});

test("overview bounds and XSS: rows/nodes/scenarios/keys are capped and rendered literally", async () => {
  const state = revisionState([]);
  const maliciousId = '<img src=x onerror="window.pwned=1">';
  const longCreator = '<svg onload="window.pwned=2">' + "C".repeat(400);
  const phase = {};
  for (const key of [
    "QUEUED",
    "PREPARING",
    "RUNNING",
    "HOLDING",
    "WAITING_DECISION",
    "CORRECTING",
    "VERIFYING",
    "AWAITING_ACCEPTANCE",
    "DONE",
    "BLOCKED",
    "STOPPING",
    "CANCELLED",
    "FAILED",
  ]) {
    phase[key] = 0;
  }
  for (let index = 0; index < 40; index += 1) {
    phase[`EXTRA_${String(index).padStart(2, "0")}`] = index;
  }
  const scenarioUsage = [
    {
      scenarioPackId: '<script>window.pwned=3</script>',
      scenarioPackVersion: "<b>v</b>",
      count: 1,
    },
  ];
  for (let index = 0; index < 39; index += 1) {
    scenarioUsage.push({
      scenarioPackId: `scenario-${String(index).padStart(2, "0")}`,
      scenarioPackVersion: "1.0.0",
      count: index,
    });
  }
  const queue = [
    {
      approvalId: "<script>alert(1)</script>",
      taskId: maliciousId,
      kind: "<b>CORRECTION</b>",
      state: "PENDING",
      taskRev: "<i>5</i>",
      approvalRev: "<u>1</u>",
      creator: longCreator,
      phase: "<img src=x onerror=window.pwned=4>",
      goalVersion: "<b>1</b>",
      scenarioPackId: "<iframe src=javascript:alert(5)>",
      scenarioPackVersion: "<script>v</script>",
      makerCheckerRequired: true,
      expiresAt: "<img src=x onerror=window.pwned=6>",
      remainingSeconds: 5,
      ageSeconds: 7,
      createdAt: "<script>created</script>",
    },
  ];
  for (let index = 1; index < 25; index += 1) {
    queue.push({
      approvalId: `approval-q${index}`,
      taskId: `task-q${index}`,
      kind: "CORRECTION",
      state: "PENDING",
      taskRev: "5",
      approvalRev: "1",
      creator: "actor:U7",
      phase: "WAITING_DECISION",
      goalVersion: "1",
      scenarioPackId: null,
      scenarioPackVersion: null,
      makerCheckerRequired: false,
      expiresAt: "2026-12-22T09:15:00Z",
      remainingSeconds: 5,
      ageSeconds: 7,
      createdAt: "2026-12-24T13:00:00Z",
    });
  }
  const nodes = [];
  for (let index = 0; index < 70; index += 1) {
    nodes.push({
      nodeId:
        index === 0
          ? '<img src=x onerror="window.pwned=7">'
          : `node-${String(index).padStart(2, "0")}`,
      online: index % 2 === 0,
      lastSeen: `<script>seen-${index}</script>`,
      harness: "<b>harness</b>",
    });
  }
  state.overview = {
    generatedAt: '<img src=x onerror="window.pwned=8">',
    access: {
      canApproveMakerChecker: true,
      projectScopedRole: '<script>window.pwned=9</script>',
    },
    tasks: {
      total: 25,
      byPhase: phase,
      makerCheckerRequired: 1,
      last24h: 2,
      last7d: 3,
      scenarioUsage,
    },
    queue,
    queueLimit: 20,
    queueTruncated: true,
    projectPendingApprovals: 27,
    nodes: { total: 70, online: 35, offline: 35, items: nodes, truncated: true },
  };
  const env = createClient(routeFixtures({ tasks: {}, approvals: {} }, state));
  await env.start();
  await env.flush(40);

  // No HTML is parsed/executed: the card contains text nodes only.
  const injected = descendants(env.elements.get("overviewCard")).filter((node) =>
    ["SCRIPT", "IMG", "SVG", "IFRAME", "B", "I", "U"].includes(node.tagName)
  );
  assert.equal(injected.length, 0);
  assert.match(env.elements.get("overviewGeneratedAt").textContent, /<img src=x onerror="window\.pwned=8">/);
  assert.match(env.elements.get("overviewAccessHint").textContent, /<script>window\.pwned=9<\/script>/);
  const tasksText = env.elements.get("overviewTasks").textContent;
  assert.match(tasksText, /<script>window\.pwned=3<\/script>/);
  // 13 known phases + 19 extra keys = 32 capped phase rows; EXTRA_18 is last.
  assert.match(tasksText, /phase EXTRA_18 18/);
  assert.doesNotMatch(tasksText, /phase EXTRA_19/);
  // Scenario usage cap 32 (malicious + scenario-00..scenario-30).
  assert.match(tasksText, /scenario-30@1\.0\.0 30/);
  assert.doesNotMatch(tasksText, /scenario-31@/);

  // Queue capped at 20 rows, truncated flag surfaced, long text bounded.
  const rows = overviewQueueRows(env);
  assert.equal(rows.length, 20);
  assert.match(
    env.elements.get("overviewQueueSummary").textContent,
    /actionable rows: 25 · rendered: 20 · queue limit: 20 · truncated: yes/
  );
  assert.equal(rows[0].dataset.approvalId, "<script>alert(1)</script>");
  assert.match(rows[0].textContent, /<script>alert\(1\)<\/script>/);
  assert.match(rows[0].textContent, /<img src=x onerror="window\.pwned=1">/);
  assert.match(rows[0].textContent, /<svg onload="window\.pwned=2">/);
  assert.equal(rows[0].dataset.creator.length <= 128, true);
  assert.equal(rows[0].textContent.includes("C".repeat(400)), false);
  assert.match(rows[0].textContent, /…/);
  assert.equal(rows[19].dataset.approvalId, "approval-q19");
  assert.equal(rows.some((row) => row.dataset.approvalId === "approval-q20"), false);

  // Opening an XSS/malformed queue task id is refused by safe deep-link
  // validation without requests or input changes.
  buttonWithText(rows[0], "Open").click();
  await env.flush(40);
  assert.equal(env.elements.get("taskId").value, "");
  assert.equal(env.elements.get("approvalId").value, "");
  assert.match(
    env.logText(),
    /Overview queue: item has no safe task id; not opened\./
  );
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );

  // Node list is capped at 64 (node-63 rendered, node-64 absent) and escaped.
  const nodesText = env.elements.get("overviewNodes").textContent;
  assert.match(nodesText, /Nodes truncated yes/);
  assert.match(nodesText, /node node-63 offline/);
  assert.doesNotMatch(nodesText, /node node-64/);
  assert.match(nodesText, /<img src=x onerror="window\.pwned=7">/);
  assert.equal(
    descendants(env.elements.get("overviewCard")).filter((node) => node.tagName === "IMG")
      .length,
    0
  );
});

test("overview auto-refresh skips hidden tabs, avoids log spam, preserves queue mode and reloads on project change", async () => {
  const state = revisionState([]);
  state.overview = {
    generatedAt: "2026-12-24T13:30:00Z",
    tasks: { total: 7 },
    approvals: { total: 2, pending: 1 },
  };
  const env = createClient(routeFixtures({ tasks: {}, approvals: {} }, state));
  await env.start();
  await env.flush(40);
  assert.equal(state.overviewRequests.length, 1);
  assert.equal(state.overviewRequests[0].projectId, "P9");
  assert.equal(env.elements.get("overviewProjectLabel").textContent, "Project: P9");
  assert.match(env.elements.get("overviewTasks").textContent, /Tasks total 7/);
  const loadedLogCount = () =>
    (env.logText().match(/Loaded overview for /g) || []).length;
  assert.equal(loadedLogCount(), 1);

  // Auto refresh refreshes overview silently (no extra activity-log lines).
  await env.enableAutoRefresh();
  // Enabling auto refresh triggers an immediate silent refresh as well.
  assert.equal(state.overviewRequests.length, 2);
  assert.equal(loadedLogCount(), 1);
  await env.tickAutoRefresh();
  await env.flush(30);
  assert.equal(state.overviewRequests.length, 3);
  assert.equal(state.overviewRequests.at(-1).projectId, "P9");
  assert.equal(loadedLogCount(), 1);
  state.overview = {
    generatedAt: "2026-12-24T13:31:00Z",
    tasks: { total: 9 },
  };
  await env.tickAutoRefresh();
  await env.flush(30);
  assert.equal(state.overviewRequests.length, 4);
  assert.match(env.elements.get("overviewTasks").textContent, /Tasks total 9/);
  assert.match(env.elements.get("overviewGeneratedAt").textContent, /2026-12-24T13:31:00Z/);
  assert.equal(loadedLogCount(), 1);

  // Project change reloads the overview for the new project.
  env.elements.get("projectId").value = "P10";
  env.elements.get("projectId").dispatchEvent("change", { type: "change" });
  await env.flush(60);
  assert.equal(state.overviewRequests.length, 5);
  assert.equal(state.overviewRequests.at(-1).projectId, "P10");
  assert.equal(
    state.overviewRequests.at(-1).url,
    "/api/v1/projects/P10/overview"
  );
  assert.equal(env.elements.get("overviewProjectLabel").textContent, "Project: P10");
  assert.match(env.elements.get("overviewStatus").textContent, /Overview loaded for P10 \(read-only\)\./);
  assert.match(env.elements.get("overviewTasks").textContent, /Tasks total 9/);
  assert.match(env.logText(), /Loaded overview for P10 \(read-only\)\./);
  assert.equal(loadedLogCount(), 2);
  // Auto refresh follows the new project.
  const beforeTick = state.overviewRequests.length;
  await env.tickAutoRefresh();
  await env.flush(30);
  assert.equal(state.overviewRequests.length, beforeTick + 1);
  assert.equal(state.overviewRequests.at(-1).projectId, "P10");

  // Silent failures retain the last good metrics and log only once (no spam);
  // an explicit Refresh always works and recovers.
  state.overviewHandler = async () => ({
    status: 500,
    data: { code: "INTERNAL", message: "boom" },
  });
  await env.tickAutoRefresh();
  await env.tickAutoRefresh();
  await env.flush(40);
  const refreshFailedCount = () =>
    (env.logText().match(/Overview refresh failed:/g) || []).length;
  assert.equal(refreshFailedCount(), 1);
  assert.equal(env.elements.get("overviewContent").hidden, false);
  assert.match(env.elements.get("overviewTasks").textContent, /Tasks total 9/);
  assert.match(env.elements.get("overviewNotice").textContent, /HTTP 500 \(INTERNAL\): boom/);
  assert.match(env.elements.get("overviewGeneratedAt").textContent, /showing last loaded data/);
  delete state.overviewHandler;
  await env.click("refreshOverviewButton");
  await env.flush(40);
  assert.equal(env.elements.get("overviewNotice").hidden, true);
  assert.equal(env.elements.get("overviewContent").hidden, false);
  assert.match(env.elements.get("overviewTasks").textContent, /Tasks total 9/);
  assert.equal(loadedLogCount(), 3);

  // Hidden tab: startup still loads once, periodic refresh is skipped, and
  // manual Refresh still works ("while visible/retained").
  const hiddenState = revisionState([]);
  hiddenState.overview = {
    generatedAt: "2026-12-24T13:40:00Z",
    tasks: { total: 3 },
  };
  const hiddenEnv = createClient(
    routeFixtures({ tasks: {}, approvals: {} }, hiddenState),
    { documentHidden: true }
  );
  await hiddenEnv.start();
  await hiddenEnv.flush(40);
  assert.equal(hiddenState.overviewRequests.length, 1);
  assert.match(hiddenEnv.elements.get("overviewTasks").textContent, /Tasks total 3/);
  await hiddenEnv.enableAutoRefresh();
  // Enabling auto refresh also honours the hidden-tab skip.
  assert.equal(hiddenState.overviewRequests.length, 1);
  await hiddenEnv.tickAutoRefresh();
  await hiddenEnv.flush(30);
  assert.equal(hiddenState.overviewRequests.length, 1);
  await hiddenEnv.click("refreshOverviewButton");
  await hiddenEnv.flush(40);
  assert.equal(hiddenState.overviewRequests.length, 2);
  assert.match(hiddenEnv.logText(), /Loaded overview for P9 \(read-only\)\./);
  assert.equal(
    hiddenEnv.calls.some((call) => call.method !== "GET"),
    false
  );
});

const ALREADY_DECIDED_TEXT_LITERAL =
  "You already recorded a decision for this approval; waiting for additional approvers.";

test("dual-approval scenario and custom quorum selector control create bodies, keys and task badges", async () => {
  const dualDefault =
    "只修改前端页面 web/index.html；禁止修改受保护存储 ac/store.py。保持改动在隔离工作区内，完成后通过 AC01 验证；本次变更需要两位不同的授权审批人批准。";
  const dual = scenarioPackFixture({
    id: "dual-approval",
    version: "1.0.0",
    name: "Dual approval change",
    description:
      "Two-approver quorum for a controlled page/frontend edit: allow web/index.html, deny protected ac/store.py, AC01; two distinct authorized approvers must approve.",
    riskLevel: "HIGH",
    tags: ["frontend", "dual-approval", "quorum"],
    defaultInstruction: dualDefault,
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
      requiredApprovals: 2,
    },
  });
  const controlled = scenarioPackFixture({
    id: "controlled-fix",
    version: "1.2.0",
    name: "Controlled fix",
    riskLevel: "HIGH",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
      requiredApprovals: 1,
    },
  });
  const frontend = scenarioPackFixture({
    id: "frontend-change",
    version: "1.0.0",
    name: "Frontend change",
    riskLevel: "MEDIUM",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: false,
      requiredApprovals: 1,
    },
  });
  const fixtures = { tasks: {}, approvals: {} };
  const state = revisionState([]);
  state.scenarioPacks = [dual, controlled, frontend];
  let attempts = 0;
  let createdCount = 0;
  state.createHandler = async ({ headers, body }) => {
    attempts += 1;
    if (attempts === 4) throw new Error("quorum network down");
    createdCount += 1;
    const taskId = `task-${createdCount}`;
    const scenario = body.scenarioPackId
      ? {
          id: body.scenarioPackId,
          version: body.scenarioPackVersion,
          name:
            body.scenarioPackId === "dual-approval"
              ? "Dual approval change"
              : body.scenarioPackId === "controlled-fix"
                ? "Controlled fix"
                : "Frontend change",
          riskLevel:
            body.scenarioPackId === "dual-approval" ||
            body.scenarioPackId === "controlled-fix"
              ? "HIGH"
              : "MEDIUM",
          templateDigest: `sha256:${"2".repeat(64)}`,
        }
      : null;
    let policy;
    if (body.approvalPolicy) {
      policy = {
        correction: "required",
        final: "required",
        makerChecker: body.approvalPolicy.makerChecker === true,
        requiredApprovals:
          body.approvalPolicy.requiredApprovals !== undefined
            ? body.approvalPolicy.requiredApprovals
            : 1,
      };
    } else if (scenario) {
      policy = {
        correction: "required",
        final: "required",
        makerChecker: body.scenarioPackId !== "frontend-change",
        requiredApprovals:
          body.scenarioPackId === "dual-approval" ? 2 : 1,
      };
    } else {
      policy = {
        correction: "required",
        final: "required",
        makerChecker: false,
        requiredApprovals: 1,
      };
    }
    const created = taskDetail({
      taskId,
      clientTaskId: body.clientTaskId,
      phase: "QUEUED",
      rev: "1",
      goalVersion: "1",
      currentRunId: null,
      currentRunEpoch: null,
      goal: body.goal,
      approvalPolicy: policy,
      scenarioPack: scenario,
      scenarioPackId: scenario?.id,
      scenarioPackVersion: scenario?.version,
      approvals: [],
    });
    fixtures.tasks[taskId] = created;
    state.taskList.push(created);
    return {
      status: 201,
      data: {
        taskId,
        goalVersion: "1",
        taskRev: "1",
        phase: "QUEUED",
        commandId: `cmd-${createdCount}`,
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  await env.flush(40);

  const optionText = scenarioPackOptions(env)
    .map((option) => option.textContent)
    .join(" | ");
  assert.match(optionText, /Dual approval change \(dual-approval@1\.0\.0, risk HIGH\)/);
  assert.equal(
    env.elements.get("createRequiredApprovalsRow").hidden,
    true
  );

  // Dual-approval scenario: quorum displayed/disabled, body has no override,
  // pack key unchanged, task badges show x2.
  env.elements.get("clientTaskId").value = "q-scenario-dual";
  await selectScenarioPack(env, "dual-approval");
  assert.match(
    env.elements.get("scenarioPackApproval").textContent,
    /maker-checker: required · approvals required: 2 \(metadata only\)/
  );
  assert.equal(env.elements.get("scenarioPackDetail").dataset.requiredApprovals, "2");
  assert.equal(env.elements.get("createRequiredApprovalsRow").hidden, false);
  assert.equal(env.elements.get("createRequiredApprovals").disabled, true);
  assert.equal(env.elements.get("createRequiredApprovals").value, "2");
  assert.match(
    env.elements.get("createRequiredApprovalsHint").textContent,
    /Quorum comes from the selected scenario template \(dual-approval@1\.0\.0\): approvals required 2/
  );
  assert.match(
    env.elements.get("createMakerCheckerHint").textContent,
    /maker-checker required · approvals required: 2/
  );
  await env.click("createTask");
  assert.equal(attempts, 1);
  const dualRequest = state.createRequests[0];
  assert.equal(dualRequest.body.scenarioPackId, "dual-approval");
  assert.equal("approvalPolicy" in dualRequest.body, false);
  assert.equal(
    dualRequest.headers["Idempotency-Key"],
    "ui-task:q-scenario-dual:dual-approval:1.0.0"
  );
  assert.equal(env.elements.get("taskMakerCheckerBadge").hidden, false);
  assert.equal(
    env.elements.get("taskMakerCheckerBadge").textContent,
    "maker-checker ×2"
  );
  assert.equal(
    env.elements.get("taskMakerCheckerBadge").dataset.requiredApprovals,
    "2"
  );
  assert.match(
    env.elements.get("taskMakerCheckerBadge").attributes.get("title"),
    /2 distinct authorized approvers must approve/
  );
  const dualRow = taskRows(env).find((row) => row.dataset.taskId === "task-1");
  assert.ok(dualRow);
  assert.equal(dualRow.dataset.requiredApprovals, "2");
  const dualRowBadge = descendants(dualRow).find(
    (node) => node.textContent === "maker-checker ×2"
  );
  assert.ok(dualRowBadge);
  assert.equal(dualRowBadge.dataset.requiredApprovals, "2");

  // Controlled-fix (maker-checker x1) keeps the single-approver badge/key.
  await selectScenarioPack(env, "controlled-fix");
  assert.equal(env.elements.get("createRequiredApprovals").disabled, true);
  assert.equal(env.elements.get("createRequiredApprovals").value, "1");
  assert.match(
    env.elements.get("scenarioPackApproval").textContent,
    /maker-checker: required · approvals required: 1 \(metadata only\)/
  );
  env.elements.get("clientTaskId").value = "q-scenario-single";
  await env.click("createTask");
  assert.equal(attempts, 2);
  assert.equal(
    state.createRequests[1].headers["Idempotency-Key"],
    "ui-task:q-scenario-single:controlled-fix:1.2.0"
  );
  assert.equal("approvalPolicy" in state.createRequests[1].body, false);
  assert.equal(
    env.elements.get("taskMakerCheckerBadge").textContent,
    "maker-checker required"
  );
  const singleRow = taskRows(env).find((row) => row.dataset.taskId === "task-2");
  const singleRowBadge = descendants(singleRow).find(
    (node) => node.textContent === "maker-checker"
  );
  assert.ok(singleRowBadge);

  // frontend-change (maker-checker off) hides the quorum row.
  await selectScenarioPack(env, "frontend-change");
  assert.equal(env.elements.get("createRequiredApprovalsRow").hidden, true);
  assert.match(
    env.elements.get("scenarioPackApproval").textContent,
    /maker-checker: off · approvals required: 1/
  );

  // Custom maker-checker + quorum selector (1–5, default 1, preserved).
  await selectScenarioPack(env, "");
  assert.equal(env.elements.get("createMakerChecker").disabled, false);
  assert.equal(env.elements.get("createRequiredApprovalsRow").hidden, true);
  await setMakerChecker(env, true);
  assert.equal(env.elements.get("createRequiredApprovalsRow").hidden, false);
  assert.equal(env.elements.get("createRequiredApprovals").disabled, false);
  assert.equal(env.elements.get("createRequiredApprovals").value, "1");
  assert.match(
    env.elements.get("createMakerCheckerHint").textContent,
    /Custom task policy: maker-checker required/
  );
  assert.match(
    env.elements.get("createRequiredApprovalsHint").textContent,
    /Approvals required: 1/
  );
  // Existing N=1 custom key/body semantics are preserved.
  env.elements.get("clientTaskId").value = "q-custom-one";
  await env.click("createTask");
  assert.equal(attempts, 3);
  assert.deepEqual(state.createRequests[2].body.approvalPolicy, {
    makerChecker: true,
  });
  assert.equal(
    state.createRequests[2].headers["Idempotency-Key"],
    "ui-task:q-custom-one:maker-checker:required"
  );
  assert.equal(
    env.elements.get("taskMakerCheckerBadge").textContent,
    "maker-checker required"
  );

  // Select 2 approvals: body/key include quorum, network failure preserves the
  // selector and form, retry replays the same key/body.
  const select = env.elements.get("createRequiredApprovals");
  select.value = "2";
  select.dispatchEvent("change", { type: "change", target: select });
  await env.flush();
  assert.match(
    env.elements.get("createRequiredApprovalsHint").textContent,
    /Approvals required: 2/
  );
  assert.match(
    env.elements.get("createMakerCheckerHint").textContent,
    /approvalPolicy: \{makerChecker: true, requiredApprovals: 2\}/
  );
  assert.match(
    env.elements.get("createMakerCheckerHint").textContent,
    /:maker-checker:required:approvals:2/
  );
  assert.match(env.logText(), /Custom approvals required set to 2/);
  env.elements.get("clientTaskId").value = "q-custom-two";
  await env.click("createTask");
  assert.equal(attempts, 4);
  assert.equal(state.createRequests.length, 4);
  assert.deepEqual(state.createRequests[3].body.approvalPolicy, {
    makerChecker: true,
    requiredApprovals: 2,
  });
  assert.equal(
    state.createRequests[3].headers["Idempotency-Key"],
    "ui-task:q-custom-two:maker-checker:required:approvals:2"
  );
  assert.equal(env.elements.get("createTaskAlert").hidden, false);
  assert.equal(env.elements.get("clientTaskId").value, "q-custom-two");
  assert.equal(env.elements.get("createRequiredApprovals").value, "2");
  assert.equal(env.elements.get("createMakerChecker").checked, true);
  await env.click("createTask");
  assert.equal(attempts, 5);
  assert.equal(state.createRequests.length, 5);
  assert.equal(
    state.createRequests[4].headers["Idempotency-Key"],
    state.createRequests[3].headers["Idempotency-Key"]
  );
  assert.deepEqual(
    state.createRequests[4].body,
    state.createRequests[3].body
  );
  assert.equal(env.elements.get("createTaskAlert").hidden, true);
  assert.equal(
    env.elements.get("taskMakerCheckerBadge").textContent,
    "maker-checker ×2"
  );

  // Select 3 approvals: new key/body, badge x3.
  select.value = "3";
  select.dispatchEvent("change", { type: "change", target: select });
  await env.flush();
  env.elements.get("clientTaskId").value = "q-custom-three";
  await env.click("createTask");
  assert.equal(attempts, 6);
  assert.deepEqual(state.createRequests[5].body.approvalPolicy, {
    makerChecker: true,
    requiredApprovals: 3,
  });
  assert.equal(
    state.createRequests[5].headers["Idempotency-Key"],
    "ui-task:q-custom-three:maker-checker:required:approvals:3"
  );
  assert.equal(
    env.elements.get("taskMakerCheckerBadge").textContent,
    "maker-checker ×3"
  );

  // Back to 1: body omits requiredApprovals, existing maker-checker key returns.
  select.value = "1";
  select.dispatchEvent("change", { type: "change", target: select });
  await env.flush();
  env.elements.get("clientTaskId").value = "q-custom-one-again";
  await env.click("createTask");
  assert.equal(attempts, 7);
  assert.deepEqual(state.createRequests[6].body.approvalPolicy, {
    makerChecker: true,
  });
  assert.equal(
    state.createRequests[6].headers["Idempotency-Key"],
    "ui-task:q-custom-one-again:maker-checker:required"
  );

  // Turning maker-checker off hides quorum and keeps the plain custom body/key.
  await setMakerChecker(env, false);
  assert.equal(env.elements.get("createRequiredApprovalsRow").hidden, true);
  assert.equal(env.elements.get("createRequiredApprovals").disabled, true);
  env.elements.get("clientTaskId").value = "q-custom-off";
  await env.click("createTask");
  assert.equal(attempts, 8);
  assert.equal("approvalPolicy" in state.createRequests[7].body, false);
  assert.equal(
    state.createRequests[7].headers["Idempotency-Key"],
    "ui-task:q-custom-off"
  );

  // A custom quorum selection is kept separately from scenario quorum and is
  // restored when returning to Custom / none.
  await setMakerChecker(env, true);
  select.value = "2";
  select.dispatchEvent("change", { type: "change", target: select });
  await env.flush();
  await selectScenarioPack(env, "dual-approval");
  assert.equal(env.elements.get("createRequiredApprovals").disabled, true);
  assert.equal(env.elements.get("createRequiredApprovals").value, "2");
  await selectScenarioPack(env, "");
  assert.equal(env.elements.get("createMakerChecker").checked, true);
  assert.equal(env.elements.get("createRequiredApprovalsRow").hidden, false);
  assert.equal(env.elements.get("createRequiredApprovals").disabled, false);
  assert.equal(env.elements.get("createRequiredApprovals").value, "2");
});

test("quorum approval card shows progress and decisions, blocks creators, handles partial PENDING and final decisions", async () => {
  const approval = pendingApproval({
    approvalId: "approval-1",
    taskId: "task-1",
    taskRev: "5",
    requiredApprovals: 2,
    decisionCount: 0,
    approvalsRemaining: 2,
    decisions: [],
  });
  const makerTask = taskDetail({
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
      requiredApprovals: 2,
    },
    approvals: [approval],
  });
  const fixtures = {
    tasks: { "task-1": makerTask },
    approvals: { "approval-1": approval },
  };
  const state = revisionState([makerTask]);
  let attempts = 0;
  state.decisionHandler = async ({ approvalId, headers, body }) => {
    attempts += 1;
    assert.equal(approvalId, "approval-1");
    if (attempts === 1) {
      assert.equal(headers["X-Actor"], "actor:U8");
      assert.equal(body.expectedApprovalRev, "1");
      assert.equal(body.expectedTaskRev, "5");
      assert.equal(
        headers["Idempotency-Key"],
        "ui-decision:approval-1:CORRECT:1:5"
      );
      const decided = {
        decisionId: "decision-1",
        actor: "actor:U8",
        choice: "CORRECT",
        decidedAt: "2026-12-24T13:30:00Z",
      };
      const partialApproval = {
        ...approval,
        approvalRev: "2",
        decisionCount: 1,
        approvalsRemaining: 1,
        decisions: [decided],
      };
      fixtures.approvals["approval-1"] = partialApproval;
      fixtures.tasks["task-1"] = { ...makerTask, approvals: [partialApproval] };
      return {
        status: 200,
        data: {
          decisionId: "decision-1",
          approvalId: "approval-1",
          taskId: "task-1",
          choice: "CORRECT",
          taskRev: "5",
          taskPhase: "WAITING_DECISION",
          approvalRev: "2",
          approvalState: "PENDING",
          requiredApprovals: 2,
          decisionCount: 1,
          approvalsRemaining: 1,
        },
      };
    }
    assert.equal(headers["X-Actor"], "actor:U9");
    assert.equal(body.expectedApprovalRev, "2");
    assert.equal(body.expectedTaskRev, "5");
    assert.equal(
      headers["Idempotency-Key"],
      "ui-decision:approval-1:CORRECT:2:5"
    );
    const decided = {
      decisionId: "decision-2",
      actor: "actor:U9",
      choice: "CORRECT",
      decidedAt: "2026-12-24T13:31:00Z",
    };
    const finalApproval = {
      ...fixtures.approvals["approval-1"],
      state: "DECIDED",
      approvalRev: "3",
      taskRev: "6",
      actor: "actor:U9",
      decidedBy: "actor:U9",
      choice: "CORRECT",
      decisionCount: 2,
      approvalsRemaining: 0,
      decisions: [...fixtures.approvals["approval-1"].decisions, decided],
      executable: false,
    };
    fixtures.approvals["approval-1"] = finalApproval;
    const updatedTask = taskDetail({
      ...makerTask,
      phase: "CORRECTING",
      rev: "6",
      approvals: [finalApproval],
    });
    fixtures.tasks["task-1"] = updatedTask;
    state.taskList[0] = updatedTask;
    return {
      status: 200,
      data: {
        decisionId: "decision-2",
        approvalId: "approval-1",
        taskId: "task-1",
        choice: "CORRECT",
        taskRev: "6",
        taskPhase: "CORRECTING",
        approvalRev: "3",
        approvalState: "DECIDED",
        requiredApprovals: 2,
        decisionCount: 2,
        approvalsRemaining: 0,
        commandId: "cmd-final-1",
      },
    };
  };
  const env = createClient(routeFixtures(fixtures, state), {
    location: "https://web.example/?task=task-1&approval=approval-1",
  });
  await env.start();
  await env.flush(60);

  // Deep link loads the task + pinned approval; creator is blocked exactly.
  assert.equal(env.elements.get("taskId").value, "task-1");
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  assert.equal(env.elements.get("taskMakerCheckerBadge").textContent, "maker-checker ×2");
  const creatorNote = makerCheckerNote(env);
  assert.ok(creatorNote);
  assert.equal(
    creatorNote.textContent,
    "Maker-checker required: another approver must decide; creator cannot self-approve."
  );
  assert.equal(creatorNote.dataset.selfApprovalBlocked, "true");
  const creatorCard = env.elements.get("approvalCard").textContent;
  assert.match(creatorCard, /2 approvals required · 0 recorded · 2 remaining · waiting for additional approvers/);
  assert.match(creatorCard, /Decisions recorded \(0 of 2 required\)/);
  assert.match(creatorCard, /No decisions recorded yet\./);
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    true
  );
  buttonWithText(env.elements.get("approvalCard"), "CORRECT").click();
  await env.flush(40);
  assert.equal(attempts, 0);
  assert.equal(state.decisionRequests.length, 0);

  // Switch to a non-creator approver (dev actor switch re-gates immediately).
  env.elements.get("actor").value = "actor:U8";
  env.elements.get("actor").dispatchEvent("input", { type: "input" });
  env.elements.get("actor").dispatchEvent("change", { type: "change" });
  await env.flush();
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );
  assert.match(
    makerCheckerNote(env).textContent,
    /Maker-checker required: another approver must decide/
  );
  assert.equal(
    false,
    false
  );

  // Partial CORRECT: success status, no error, approval stays PENDING, task
  // rev/phase unchanged, pinned approval refreshed with the new decision.
  buttonWithText(env.elements.get("approvalCard"), "CORRECT").click();
  await env.flush(60);
  assert.equal(attempts, 1);
  assert.equal(env.elements.get("approvalDecisionAlert").hidden, true);
  assert.equal(env.elements.get("approvalDecisionNotice").hidden, false);
  assert.equal(
    env.elements.get("approvalDecisionNotice").textContent,
    "Decision CORRECT recorded (1 of 2 approvals required; 1 remaining). The approval remains PENDING; waiting for additional approvers."
  );
  assert.match(
    env.logText(),
    /Decision CORRECT recorded \(1 of 2 approvals required; 1 remaining\)\. The approval remains PENDING; waiting for additional approvers\./
  );
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase WAITING_DECISION");
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  assert.ok((state.approvalFetches["approval-1"] || 0) >= 2);
  assert.equal(env.elements.get("taskId").value, "task-1");
  const partialCard = env.elements.get("approvalCard").textContent;
  assert.match(partialCard, /2 approvals required · 1 recorded · 1 remaining · waiting for additional approvers/);
  assert.match(partialCard, /Decisions recorded \(1 of 2 required\)/);
  assert.match(partialCard, /actor:U8 · CORRECT · 2026-12-24T13:30:00Z/);
  assert.match(partialCard, /approvalRev:\s+2/);
  assert.match(partialCard, /requiredApprovals:\s+2/);
  assert.match(partialCard, /approvalsRemaining:\s+1/);
  const alreadyNote = descendants(env.elements.get("approvalCard")).find(
    (node) => node.textContent === ALREADY_DECIDED_TEXT_LITERAL
  );
  assert.ok(alreadyNote);
  for (const choice of ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    const button = buttonWithText(env.elements.get("approvalCard"), choice);
    assert.equal(button.disabled, true, choice);
    assert.equal(button.dataset.alreadyDecided, "true");
    assert.equal(
      button.attributes.get("title"),
      "You already recorded a decision for this approval; waiting for additional approvers."
    );
  }
  // Programmatic click after own decision makes no A3 request and shows the
  // mapping message; the success notice is cleared.
  buttonWithText(env.elements.get("approvalCard"), "CORRECT").click();
  await env.flush(40);
  assert.equal(attempts, 1);
  assert.equal(state.decisionRequests.length, 1);
  assert.equal(env.elements.get("approvalDecisionAlert").hidden, false);
  assert.equal(
    env.elements.get("approvalDecisionAlert").textContent,
    "You already recorded a decision for this approval; waiting for additional approvers."
  );
  assert.equal(
    env.elements.get("approvalDecisionAlert").dataset.code,
    "APPROVAL_ALREADY_DECIDED"
  );
  assert.match(
    env.logText(),
    /Decision blocked \(APPROVAL_ALREADY_DECIDED\): actor has already recorded a decision for this approval; waiting for additional approvers\./
  );

  // Pinned deep-link approval stays pinned across auto refresh and keeps
  // showing the partial progress + own-decision gating.
  await env.enableAutoRefresh();
  await env.tickAutoRefresh();
  await env.flush(40);
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  assert.ok((state.approvalFetches["approval-1"] || 0) >= 3);
  assert.match(
    env.elements.get("approvalCard").textContent,
    /2 approvals required · 1 recorded · 1 remaining/
  );
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    true
  );

  // Second distinct approver: enabled, uses the refreshed approvalRev 2 and a
  // new key; final DECIDED response clears the notice and applies existing
  // transition/refresh behavior.
  env.elements.get("actor").value = "actor:U9";
  env.elements.get("actor").dispatchEvent("input", { type: "input" });
  env.elements.get("actor").dispatchEvent("change", { type: "change" });
  await env.flush();
  assert.equal(env.elements.get("approvalDecisionAlert").hidden, true);
  assert.equal(
    descendants(env.elements.get("approvalCard")).some(
      (node) => node.textContent === ALREADY_DECIDED_TEXT_LITERAL
    ),
    false
  );
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );
  assert.match(
    env.elements.get("approvalCard").textContent,
    /2 approvals required · 1 recorded · 1 remaining/
  );
  buttonWithText(env.elements.get("approvalCard"), "CORRECT").click();
  await env.flush(60);
  assert.equal(attempts, 2);
  assert.equal(env.elements.get("approvalDecisionNotice").hidden, true);
  assert.equal(env.elements.get("approvalDecisionAlert").hidden, true);
  assert.match(env.logText(), /Decision CORRECT accepted: task CORRECTING 6\./);
  assert.equal(env.elements.get("taskPhaseBadge").textContent, "phase CORRECTING");
  assert.equal(env.elements.get("taskGoalVersionBadge").textContent, "goal v1");
  const finalCard = env.elements.get("approvalCard").textContent;
  assert.match(finalCard, /2 approvals required · 2 recorded · 0 remaining · quorum finalized/);
  assert.match(finalCard, /actor:U8 · CORRECT · 2026-12-24T13:30:00Z/);
  assert.match(finalCard, /actor:U9 · CORRECT · 2026-12-24T13:31:00Z/);
  assert.match(finalCard, /state:\s+DECIDED/);
  assert.equal(
    descendants(env.elements.get("approvalCard")).some(
      (node) => node.textContent === ALREADY_DECIDED_TEXT_LITERAL
    ),
    false
  );
  for (const choice of ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    assert.equal(
      buttonWithText(env.elements.get("approvalCard"), choice).disabled,
      true,
      choice
    );
  }
  assert.equal(state.decisionRequests.length, 2);
  assert.equal(
    state.decisionRequests.every((request) => request.headers["X-Node-Id"] === undefined),
    true
  );
});

test("quorum veto finalizes immediately and APPROVAL_ALREADY_DECIDED refreshes with clear gating", async () => {
  // Veto: any non-positive choice (CANCEL here) finalizes immediately even when
  // two approvals are required; all choices stay enabled before deciding.
  const vetoApproval = pendingApproval({
    approvalId: "approval-1",
    taskId: "task-1",
    requiredApprovals: 2,
    decisionCount: 0,
    approvalsRemaining: 2,
    decisions: [],
  });
  const vetoTask = taskDetail({
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
      requiredApprovals: 2,
    },
    approvals: [vetoApproval],
  });
  const vetoFixtures = {
    tasks: { "task-1": vetoTask },
    approvals: { "approval-1": vetoApproval },
  };
  const vetoState = revisionState([vetoTask]);
  vetoState.decisionHandler = async ({ body }) => {
    assert.equal(body.choice, "CANCEL");
    const decided = {
      decisionId: "decision-veto-1",
      actor: "actor:U8",
      choice: "CANCEL",
      decidedAt: "2026-12-24T13:40:00Z",
    };
    const finalApproval = {
      ...vetoApproval,
      state: "DECIDED",
      approvalRev: "2",
      taskRev: "6",
      actor: "actor:U8",
      decidedBy: "actor:U8",
      choice: "CANCEL",
      decisionCount: 1,
      approvalsRemaining: 0,
      decisions: [decided],
      executable: false,
    };
    vetoFixtures.approvals["approval-1"] = finalApproval;
    const updatedTask = taskDetail({
      ...vetoTask,
      phase: "CANCELLED",
      rev: "6",
      approvals: [finalApproval],
    });
    vetoFixtures.tasks["task-1"] = updatedTask;
    vetoState.taskList[0] = updatedTask;
    return {
      status: 200,
      data: {
        decisionId: "decision-veto-1",
        approvalId: "approval-1",
        taskId: "task-1",
        choice: "CANCEL",
        taskRev: "6",
        taskPhase: "CANCELLED",
        approvalRev: "2",
        approvalState: "DECIDED",
        requiredApprovals: 2,
        decisionCount: 1,
        approvalsRemaining: 0,
      },
    };
  };
  const vetoEnv = createClient(routeFixtures(vetoFixtures, vetoState));
  vetoEnv.elements.get("actor").value = "actor:U8";
  await vetoEnv.start();
  await vetoEnv.flush(40);
  vetoEnv.elements.get("taskId").value = "task-1";
  await vetoEnv.click("loadTask");
  await vetoEnv.flush(60);
  assert.match(
    vetoEnv.elements.get("approvalCard").textContent,
    /2 approvals required · 0 recorded · 2 remaining/
  );
  for (const choice of ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    assert.equal(
      buttonWithText(vetoEnv.elements.get("approvalCard"), choice).disabled,
      false,
      choice
    );
  }
  buttonWithText(vetoEnv.elements.get("approvalCard"), "CANCEL").click();
  await vetoEnv.flush(60);
  assert.equal(vetoState.decisionRequests.length, 1);
  assert.equal(
    vetoState.decisionRequests[0].headers["Idempotency-Key"],
    "ui-decision:approval-1:CANCEL:1:5"
  );
  assert.equal(vetoEnv.elements.get("approvalDecisionNotice").hidden, true);
  assert.equal(vetoEnv.elements.get("approvalDecisionAlert").hidden, true);
  assert.match(vetoEnv.logText(), /Decision CANCEL accepted: task CANCELLED 6\./);
  assert.equal(vetoEnv.elements.get("taskPhaseBadge").textContent, "phase CANCELLED");
  const vetoCard = vetoEnv.elements.get("approvalCard").textContent;
  assert.match(vetoCard, /2 approvals required · 1 recorded · 0 remaining · quorum finalized/);
  assert.match(vetoCard, /actor:U8 · CANCEL · 2026-12-24T13:40:00Z/);
  assert.match(vetoCard, /state:\s+CANCELLED|state:\s+DECIDED/);
  for (const choice of ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    assert.equal(
      buttonWithText(vetoEnv.elements.get("approvalCard"), choice).disabled,
      true,
      choice
    );
  }
  assert.equal(
    vetoEnv.calls.some((call) => call.method !== "GET" && call.method !== "POST"),
    false
  );

  // Race: the actor's decision was recorded between load and submit. The 409
  // APPROVAL_ALREADY_DECIDED is mapped, task/approval/list refresh, and the
  // refreshed card gates the actor as already decided.
  const raceApproval = pendingApproval({
    approvalId: "approval-2",
    taskId: "task-2",
    requiredApprovals: 2,
    decisionCount: 0,
    approvalsRemaining: 2,
    decisions: [],
  });
  const raceTask = taskDetail({
    taskId: "task-2",
    clientTaskId: "ui-task-2",
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
      requiredApprovals: 2,
    },
    approvals: [raceApproval],
  });
  const raceFixtures = {
    tasks: { "task-2": raceTask },
    approvals: { "approval-2": raceApproval },
  };
  const raceState = revisionState([raceTask]);
  raceState.decisionHandler = async () => {
    const recorded = {
      decisionId: "decision-race-1",
      actor: "actor:U8",
      choice: "CORRECT",
      decidedAt: "2026-12-24T13:45:00Z",
    };
    const updatedApproval = {
      ...raceApproval,
      approvalRev: "2",
      decisionCount: 1,
      approvalsRemaining: 1,
      decisions: [recorded],
    };
    raceFixtures.approvals["approval-2"] = updatedApproval;
    const updatedTask = { ...raceTask, approvals: [updatedApproval] };
    raceFixtures.tasks["task-2"] = updatedTask;
    raceState.taskList[0] = updatedTask;
    return {
      status: 409,
      data: {
        code: "APPROVAL_ALREADY_DECIDED",
        message: "actor has already recorded a decision for this approval",
      },
    };
  };
  const raceEnv = createClient(routeFixtures(raceFixtures, raceState));
  raceEnv.elements.get("actor").value = "actor:U8";
  await raceEnv.start();
  await raceEnv.flush(40);
  raceEnv.elements.get("taskId").value = "task-2";
  await raceEnv.click("loadTask");
  await raceEnv.flush(60);
  const detailBefore = raceState.taskDetailFetches["task-2"] || 0;
  const approvalBefore = raceState.approvalFetches["approval-2"] || 0;
  const listBefore = raceState.listFetches;
  buttonWithText(raceEnv.elements.get("approvalCard"), "CORRECT").click();
  await raceEnv.flush(60);
  assert.equal(raceState.decisionRequests.length, 1);
  assert.equal(raceEnv.elements.get("approvalDecisionAlert").hidden, false);
  assert.equal(
    raceEnv.elements.get("approvalDecisionAlert").textContent,
    "You already recorded a decision for this approval; waiting for additional approvers."
  );
  assert.equal(
    raceEnv.elements.get("approvalDecisionAlert").dataset.code,
    "APPROVAL_ALREADY_DECIDED"
  );
  assert.match(
    raceEnv.logText(),
    /Decision failed: HTTP 409 \(APPROVAL_ALREADY_DECIDED\): actor has already recorded a decision for this approval/
  );
  assert.ok((raceState.taskDetailFetches["task-2"] || 0) > detailBefore);
  assert.ok((raceState.approvalFetches["approval-2"] || 0) > approvalBefore);
  assert.ok(raceState.listFetches > listBefore);
  const raceCard = raceEnv.elements.get("approvalCard").textContent;
  assert.match(raceCard, /2 approvals required · 1 recorded · 1 remaining/);
  assert.match(raceCard, /actor:U8 · CORRECT · 2026-12-24T13:45:00Z/);
  const raceAlready = descendants(raceEnv.elements.get("approvalCard")).find(
    (node) => node.textContent === ALREADY_DECIDED_TEXT_LITERAL
  );
  assert.ok(raceAlready);
  assert.equal(
    buttonWithText(raceEnv.elements.get("approvalCard"), "CORRECT").disabled,
    true
  );
  // A retry from the same actor is blocked locally (no second A3 request).
  buttonWithText(raceEnv.elements.get("approvalCard"), "CORRECT").click();
  await raceEnv.flush(40);
  assert.equal(raceState.decisionRequests.length, 1);
  assert.equal(
    raceEnv.elements.get("approvalDecisionAlert").textContent,
    "You already recorded a decision for this approval; waiting for additional approvers."
  );
});

test("overview renders quorum metrics and queue rows, and Review loads partial quorum progress read-only", async () => {
  const approval = pendingApproval({
    approvalId: "approval-1",
    taskId: "task-1",
    approvalRev: "2",
    requiredApprovals: 2,
    decisionCount: 1,
    approvalsRemaining: 1,
    decisions: [
      {
        decisionId: "decision-1",
        actor: "actor:U8",
        choice: "CORRECT",
        decidedAt: "2026-12-24T13:30:00Z",
      },
    ],
  });
  const task = taskDetail({
    taskId: "task-1",
    creator: "actor:U7",
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
      requiredApprovals: 2,
    },
    approvals: [approval],
  });
  const fixtures = {
    tasks: { "task-1": task },
    approvals: { "approval-1": approval },
  };
  const state = revisionState([task]);
  state.overview = {
    access: { canApproveMakerChecker: true, projectScopedRole: null },
    approvals: {
      total: 2,
      pending: 2,
      pendingMakerChecker: 2,
      partiallyApproved: 1,
      decisions: {
        total: 0,
        byKindChoice: {},
        makerCheckerDecided: 0,
        recorded: 1,
      },
    },
    queue: [
      {
        approvalId: "approval-1",
        taskId: "task-1",
        kind: "CORRECTION",
        state: "PENDING",
        taskRev: "5",
        approvalRev: "2",
        creator: "actor:U7",
        phase: "WAITING_DECISION",
        goalVersion: "1",
        scenarioPackId: "dual-approval",
        scenarioPackVersion: "1.0.0",
        makerCheckerRequired: true,
        requiredApprovals: 2,
        decisionCount: 1,
        approvalsRemaining: 1,
        expiresAt: "2026-12-22T09:15:00Z",
        remainingSeconds: 100,
        ageSeconds: 50,
        createdAt: "2026-12-24T13:00:00Z",
      },
      {
        approvalId: "approval-2",
        taskId: "task-2",
        kind: "CORRECTION",
        state: "PENDING",
        taskRev: "5",
        approvalRev: "1",
        creator: "actor:U7",
        phase: "WAITING_DECISION",
        goalVersion: "1",
        scenarioPackId: "dual-approval",
        scenarioPackVersion: "1.0.0",
        makerCheckerRequired: true,
        requiredApprovals: 2,
        decisionCount: 0,
        approvalsRemaining: 2,
        expiresAt: "2026-12-22T09:15:00Z",
        remainingSeconds: 120,
        ageSeconds: 20,
        createdAt: "2026-12-24T13:05:00Z",
      },
    ],
    queueLimit: 20,
    queueTruncated: false,
    projectPendingApprovals: 2,
  };
  const env = createClient(routeFixtures(fixtures, state));
  env.elements.get("actor").value = "actor:U9";
  await env.start();
  await env.flush(40);

  const approvalsText = env.elements.get("overviewApprovals").textContent;
  assert.match(approvalsText, /Approvals total 2/);
  assert.match(approvalsText, /Pending approvals 2/);
  assert.match(approvalsText, /Pending maker-checker 2/);
  assert.match(approvalsText, /Partially approved 1/);
  assert.match(approvalsText, /Decision records 1/);
  assert.match(approvalsText, /Decisions total 0/);

  const rows = overviewQueueRows(env);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].dataset.requiredApprovals, "2");
  assert.equal(rows[0].dataset.decisionCount, "1");
  assert.equal(rows[0].dataset.approvalsRemaining, "1");
  assert.equal(rows[0].dataset.partiallyApproved, "true");
  assert.match(rows[0].textContent, /approvals 1\/2/);
  assert.match(rows[0].textContent, /partially approved/);
  assert.match(
    rows[0].textContent,
    /approvals required 2 · recorded 1 · remaining 1/
  );
  assert.match(rows[0].textContent, /approval-1 · CORRECTION/);
  assert.match(rows[0].textContent, /Scenario: dual-approval@1\.0\.0/);
  assert.equal(rows[1].dataset.requiredApprovals, "2");
  assert.equal(rows[1].dataset.decisionCount, "0");
  assert.equal(rows[1].dataset.approvalsRemaining, "2");
  assert.equal(rows[1].dataset.partiallyApproved, "false");
  assert.match(rows[1].textContent, /approvals 0\/2/);
  assert.doesNotMatch(rows[1].textContent, /partially approved/);
  assert.match(
    rows[1].textContent,
    /approvals required 2 · recorded 0 · remaining 2/
  );
  // Read-only: no writes just from rendering the overview.
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );

  // Review loads task + pinned approval and shows partial quorum progress,
  // decision list and enabled buttons for an approver without a decision.
  buttonWithText(rows[0], "Review").click();
  await env.flush(60);
  assert.equal(env.elements.get("taskId").value, "task-1");
  assert.equal(env.elements.get("approvalId").value, "approval-1");
  const card = env.elements.get("approvalCard").textContent;
  assert.match(card, /2 approvals required · 1 recorded · 1 remaining/);
  assert.match(card, /actor:U8 · CORRECT · 2026-12-24T13:30:00Z/);
  assert.match(card, /approvalRev:\s+2/);
  assert.equal(
    buttonWithText(env.elements.get("approvalCard"), "CORRECT").disabled,
    false
  );
  for (const choice of ["REPLAN", "REQUEST_REVISION", "CANCEL"]) {
    assert.equal(
      buttonWithText(env.elements.get("approvalCard"), choice).disabled,
      false,
      choice
    );
  }
  assert.equal(state.decisionRequests.length, 0);
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );
});

test("GitHub issue origin renders safely on task list/detail, approval source and overview", async () => {
  const issueTitle = "Fix the <script>login</script> page";
  const issueOrigin = {
    provider: "github",
    repo: "octo/demo",
    issueNumber: 7,
    issueUrl: "https://github.com/octo/demo/issues/7",
    title: issueTitle,
    author: "alice",
  };
  const approval = pendingApproval({
    approvalId: "approval-1",
    taskId: "task-1",
    approvalRev: "2",
    requiredApprovals: 2,
    decisionCount: 1,
    approvalsRemaining: 1,
    decisions: [
      {
        decisionId: "decision-1",
        actor: "actor:U8",
        choice: "CORRECT",
        decidedAt: "2026-12-24T13:30:00Z",
      },
    ],
  });
  const issueTask = taskDetail({
    taskId: "task-1",
    creator: "github:octo/demo#7",
    clientTaskId: "github:octo/demo#7",
    issueOrigin,
    approvalPolicy: {
      correction: "required",
      final: "required",
      makerChecker: true,
      requiredApprovals: 2,
    },
    approvals: [approval],
  });
  const legacyApproval = pendingApproval({
    approvalId: "approval-2",
    taskId: "task-2",
    approvalRev: "1",
    requiredApprovals: 1,
    decisionCount: 0,
    approvalsRemaining: 1,
    decisions: [],
  });
  const legacyTask = taskDetail({
    taskId: "task-2",
    creator: "actor:U7",
    clientTaskId: "ui-task-2",
    issueOrigin: null,
    phase: "AWAITING_ACCEPTANCE",
    rev: "6",
    approvals: [legacyApproval],
  });
  const fixtures = {
    tasks: { "task-1": issueTask, "task-2": legacyTask },
    approvals: { "approval-1": approval, "approval-2": legacyApproval },
  };
  const state = revisionState([issueTask, legacyTask]);
  state.taskList = [
    taskSummary(issueTask),
    taskSummary(legacyTask),
  ];
  state.overview = {
    tasks: { total: 2, makerCheckerRequired: 1, issueLinked: 1 },
    approvals: {
      total: 2,
      pending: 2,
      pendingMakerChecker: 1,
      decisions: {
        total: 0,
        byKindChoice: {},
        makerCheckerDecided: 0,
        recorded: 1,
      },
    },
    queue: [
      {
        approvalId: "approval-1",
        taskId: "task-1",
        kind: "CORRECTION",
        state: "PENDING",
        taskRev: "5",
        approvalRev: "2",
        creator: "github:octo/demo#7",
        phase: "WAITING_DECISION",
        goalVersion: "1",
        scenarioPackId: "dual-approval",
        scenarioPackVersion: "1.0.0",
        makerCheckerRequired: true,
        requiredApprovals: 2,
        decisionCount: 1,
        approvalsRemaining: 1,
        issueOrigin,
        expiresAt: "2026-12-22T09:15:00Z",
        remainingSeconds: 100,
        ageSeconds: 50,
        createdAt: "2026-12-24T13:00:00Z",
      },
      {
        approvalId: "approval-2",
        taskId: "task-2",
        kind: "FINAL",
        state: "PENDING",
        taskRev: "6",
        approvalRev: "1",
        creator: "actor:U7",
        phase: "AWAITING_ACCEPTANCE",
        goalVersion: "1",
        scenarioPackId: null,
        scenarioPackVersion: null,
        makerCheckerRequired: false,
        requiredApprovals: 1,
        decisionCount: 0,
        approvalsRemaining: 1,
        issueOrigin: null,
        expiresAt: "2026-12-22T09:15:00Z",
        remainingSeconds: 120,
        ageSeconds: 20,
        createdAt: "2026-12-24T13:05:00Z",
      },
    ],
    queueLimit: 20,
    queueTruncated: false,
    projectPendingApprovals: 2,
  };
  const env = createClient(routeFixtures(fixtures, state));
  env.elements.get("actor").value = "actor:U9";
  await env.start();
  await env.flush(60);

  // Overview metric + queue row link (safe constructed URL, title tooltip).
  assert.match(
    env.elements.get("overviewTasks").textContent,
    /Tasks total 2/
  );
  assert.match(
    env.elements.get("overviewTasks").textContent,
    /Issues linked 1/
  );
  assert.match(
    env.elements.get("overviewTasks").textContent,
    /Maker-checker tasks 1/
  );
  const queueRows = overviewQueueRows(env);
  assert.equal(queueRows.length, 2);
  const queueIssue = descendants(queueRows[0]).find(
    (node) => node.textContent === "GitHub issue octo/demo#7"
  );
  assert.ok(queueIssue);
  assert.equal(queueIssue.tagName, "A");
  assert.equal(queueIssue.href, "https://github.com/octo/demo/issues/7");
  assert.equal(queueIssue.attributes.get("href"), "https://github.com/octo/demo/issues/7");
  assert.equal(queueIssue.attributes.get("target"), "_blank");
  assert.equal(queueIssue.attributes.get("rel"), "noopener noreferrer");
  assert.equal(queueIssue.attributes.get("aria-label"), "Open GitHub issue octo/demo#7");
  assert.equal(
    queueIssue.attributes.get("title"),
    `GitHub issue octo/demo#7 · ${issueTitle}`
  );
  assert.equal(queueIssue.dataset.issueLinked, "true");
  assert.equal(
    descendants(queueRows[1]).some((node) =>
      /GitHub|issue/i.test(node.textContent || "") &&
      node.tagName === "A"
    ),
    false
  );
  assert.equal(queueRows[1].dataset.issueLinked, "");
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );

  // Task list: compact GitHub #7 link with full-title tooltip; legacy row has
  // no issue badge.
  let rows = taskRows(env);
  const issueRow = rows.find((row) => row.dataset.taskId === "task-1");
  const legacyRow = rows.find((row) => row.dataset.taskId === "task-2");
  assert.equal(issueRow.dataset.issueLinked, "true");
  assert.equal(issueRow.dataset.issueRepo, "octo/demo");
  assert.equal(issueRow.dataset.issueNumber, "7");
  assert.equal(legacyRow.dataset.issueLinked, "");
  const listIssue = descendants(issueRow).find(
    (node) => node.textContent === "GitHub #7"
  );
  assert.ok(listIssue);
  assert.equal(listIssue.tagName, "A");
  assert.equal(listIssue.href, "https://github.com/octo/demo/issues/7");
  assert.equal(listIssue.attributes.get("target"), "_blank");
  assert.equal(listIssue.attributes.get("rel"), "noopener noreferrer");
  assert.equal(
    listIssue.attributes.get("aria-label"),
    "GitHub #7 — open GitHub issue octo/demo#7"
  );
  assert.equal(
    listIssue.attributes.get("title"),
    `GitHub issue octo/demo#7 · ${issueTitle}`
  );
  assert.equal(
    descendants(legacyRow).some((node) => /GitHub|issue/i.test(node.textContent || "")),
    false
  );

  // Approval-only load (no Q1 task loaded) uses the loaded list row as task
  // context, so the Source row still appears; the task detail row stays hidden.
  env.elements.get("approvalId").value = "approval-1";
  await env.click("loadApproval");
  await env.flush(60);
  const listContextSource = descendants(env.elements.get("approvalCard")).find(
    (node) => node.className === "callout neutral issue-source"
  );
  assert.ok(listContextSource);
  assert.equal(
    listContextSource.textContent.replace(/\s+/g, " "),
    "Source: GitHub issue octo/demo#7 · Fix the <script>login</script> page"
  );
  assert.equal(env.elements.get("taskIssueOrigin").hidden, true);

  // Task detail: `GitHub issue octo/demo#7 · title` link + plain literal title
  // (HTML-looking title is escaped by textContent).
  env.elements.get("taskId").value = "task-1";
  await env.click("loadTask");
  await env.flush(60);
  const detail = env.elements.get("taskIssueOrigin");
  assert.equal(detail.hidden, false);
  assert.equal(detail.dataset.issueLinked, "true");
  assert.equal(detail.dataset.issueProvider, "github");
  assert.equal(detail.dataset.issueRepo, "octo/demo");
  assert.equal(detail.dataset.issueNumber, "7");
  const detailLink = descendants(detail).find(
    (node) => node.textContent === "GitHub issue octo/demo#7"
  );
  assert.ok(detailLink);
  assert.equal(detailLink.tagName, "A");
  assert.equal(detailLink.href, "https://github.com/octo/demo/issues/7");
  assert.equal(detailLink.attributes.get("target"), "_blank");
  assert.equal(detailLink.attributes.get("rel"), "noopener noreferrer");
  assert.equal(detailLink.attributes.get("aria-label"), "Open GitHub issue octo/demo#7");
  assert.equal(
    detail.textContent.replace(/\s+/g, " "),
    `GitHub issue octo/demo#7 · ${issueTitle}`
  );
  assert.equal(
    descendants(detail).some((node) => node.tagName === "SCRIPT"),
    false
  );

  // Approval card: `Source: GitHub issue octo/demo#7` with safe link; quorum
  // governance unchanged; `github:...` creator renders as bounded text only.
  env.elements.get("approvalId").value = "approval-1";
  await env.click("loadApproval");
  await env.flush(60);
  const card = env.elements.get("approvalCard");
  const source = descendants(card).find(
    (node) => node.className === "callout neutral issue-source"
  );
  assert.ok(source);
  assert.equal(source.dataset.issueLinked, "true");
  assert.equal(
    source.textContent.replace(/\s+/g, " "),
    "Source: GitHub issue octo/demo#7 · Fix the <script>login</script> page"
  );
  const sourceLink = descendants(source).find(
    (node) => node.textContent === "GitHub issue octo/demo#7"
  );
  assert.ok(sourceLink);
  assert.equal(sourceLink.tagName, "A");
  assert.equal(sourceLink.href, "https://github.com/octo/demo/issues/7");
  assert.equal(sourceLink.attributes.get("target"), "_blank");
  assert.equal(sourceLink.attributes.get("rel"), "noopener noreferrer");
  assert.equal(sourceLink.attributes.get("aria-label"), "Open GitHub issue octo/demo#7");
  assert.match(
    card.textContent,
    /Maker-checker required: another approver must decide/
  );
  assert.match(card.textContent, /task creator: github:octo\/demo#7/);
  assert.match(card.textContent, /2 approvals required · 1 recorded · 1 remaining/);
  assert.equal(
    buttonWithText(card, "CORRECT").disabled,
    false
  );
  assert.equal(
    descendants(card).filter((node) => node.tagName === "A").length,
    1
  );
  assert.equal(
    descendants(card).some((node) => node.tagName === "SCRIPT"),
    false
  );

  // Legacy task and approval: no issue badge/source, otherwise unchanged.
  env.elements.get("taskId").value = "task-2";
  await env.click("loadTask");
  await env.flush(60);
  assert.equal(env.elements.get("taskIssueOrigin").hidden, true);
  assert.equal(env.elements.get("taskIssueOrigin").textContent, "");
  env.elements.get("approvalId").value = "approval-2";
  await env.click("loadApproval");
  await env.flush(60);
  assert.equal(
    descendants(env.elements.get("approvalCard")).some(
      (node) => node.className === "callout neutral issue-source"
    ),
    false
  );
  assert.equal(
    env.elements.get("approvalCard").textContent.includes("Source: GitHub"),
    false
  );
  assert.equal(
    env.calls.some((call) => call.method !== "GET"),
    false
  );
});

test("issue origin URL safety, malicious fields, bounds and escaping are enforced", async () => {
  const longTitle = `${"A".repeat(310)}<img src=x onerror=alert(1)>`;
  const variants = [
    {
      taskId: "task-js",
      issueNumber: 7,
      issueUrl: "javascript:alert(1)",
      title: "javascript url",
      expectLink: false,
    },
    {
      taskId: "task-evil",
      issueNumber: 7,
      issueUrl: "https://evil.example/octo/demo/issues/7",
      title: "evil host",
      expectLink: false,
    },
    {
      taskId: "task-http",
      issueNumber: 7,
      issueUrl: "http://github.com/octo/demo/issues/7",
      title: "insecure http",
      expectLink: false,
    },
    {
      taskId: "task-query",
      issueNumber: 7,
      issueUrl: "https://github.com/octo/demo/issues/7?tab=1",
      title: "query url",
      expectLink: false,
    },
    {
      taskId: "task-mismatch",
      issueNumber: 8,
      issueUrl: "https://github.com/octo/demo/issues/7",
      title: "number mismatch",
      expectLink: false,
    },
    {
      taskId: "task-repo-bad",
      issueNumber: 7,
      issueUrl: "https://github.com/evil/../x/issues/7",
      repo: "../evil/x",
      title: "bad repo",
      expectLink: false,
    },
    {
      taskId: "task-string-num",
      issueNumber: "7",
      issueUrl: "https://github.com/octo/demo/issues/7",
      title: "string number",
      expectLink: false,
    },
    {
      taskId: "task-zero",
      issueNumber: 0,
      issueUrl: "https://github.com/octo/demo/issues/0",
      title: "zero number",
      expectLink: false,
    },
    {
      taskId: "task-gitlab",
      provider: "gitlab",
      issueNumber: 7,
      issueUrl: "https://github.com/octo/demo/issues/7",
      title: "wrong provider",
      expectLink: false,
      expectBadge: false,
    },
    {
      taskId: "task-long",
      issueNumber: 9,
      issueUrl: "https://github.com/octo/demo/issues/9",
      title: longTitle,
      expectLink: true,
    },
  ];
  const fixtures = { tasks: {}, approvals: {} };
  const tasks = variants.map((variant) => {
    const origin = {
      provider: variant.provider || "github",
      repo: variant.repo || "octo/demo",
      issueNumber: variant.issueNumber,
      issueUrl: variant.issueUrl,
      title: variant.title,
      author: "alice",
    };
    const task = taskDetail({
      taskId: variant.taskId,
      creator: `github:octo/demo#${variant.issueNumber}`,
      clientTaskId: `gh-${variant.taskId}`,
      issueOrigin: origin,
      approvals: [],
      phase: "QUEUED",
      rev: "1",
    });
    fixtures.tasks[variant.taskId] = task;
    return task;
  });
  const state = revisionState(tasks);
  state.taskList = tasks.map((task) => taskSummary(task));
  state.overview = {
    tasks: { total: variants.length, issueLinked: 2 },
    queue: [
      {
        approvalId: "approval-js",
        taskId: "task-js",
        kind: "CORRECTION",
        state: "PENDING",
        taskRev: "1",
        approvalRev: "1",
        creator: "github:octo/demo#7",
        phase: "WAITING_DECISION",
        goalVersion: "1",
        scenarioPackId: null,
        scenarioPackVersion: null,
        makerCheckerRequired: false,
        requiredApprovals: 1,
        decisionCount: 0,
        approvalsRemaining: 1,
        issueOrigin: {
          provider: "github",
          repo: "octo/demo",
          issueNumber: 7,
          issueUrl: "javascript:alert(1)",
          title: "queue javascript",
          author: "alice",
        },
        expiresAt: "2026-12-22T09:15:00Z",
        remainingSeconds: 100,
        ageSeconds: 50,
        createdAt: "2026-12-24T13:00:00Z",
      },
      {
        approvalId: "approval-long",
        taskId: "task-long",
        kind: "CORRECTION",
        state: "PENDING",
        taskRev: "1",
        approvalRev: "1",
        creator: "github:octo/demo#9",
        phase: "WAITING_DECISION",
        goalVersion: "1",
        scenarioPackId: null,
        scenarioPackVersion: null,
        makerCheckerRequired: false,
        requiredApprovals: 1,
        decisionCount: 0,
        approvalsRemaining: 1,
        issueOrigin: {
          provider: "github",
          repo: "octo/demo",
          issueNumber: 9,
          issueUrl: "https://github.com/octo/demo/issues/9",
          title: longTitle,
          author: "alice",
        },
        expiresAt: "2026-12-22T09:15:00Z",
        remainingSeconds: 100,
        ageSeconds: 50,
        createdAt: "2026-12-24T13:00:00Z",
      },
    ],
    queueLimit: 20,
    queueTruncated: false,
    projectPendingApprovals: 2,
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  await env.flush(60);

  const rows = taskRows(env);
  assert.equal(rows.length, variants.length);
  const anchors = [];
  for (const row of rows) {
    const rowAnchors = descendants(row).filter((node) => node.tagName === "A");
    anchors.push(...rowAnchors);
    for (const anchor of rowAnchors) {
      assert.match(anchor.href, /^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/issues\/[0-9]+$/);
      assert.equal(anchor.attributes.get("target"), "_blank");
      assert.equal(anchor.attributes.get("rel"), "noopener noreferrer");
      assert.equal(anchor.attributes.get("href"), anchor.href);
    }
    assert.equal(
      descendants(row).some(
        (node) => node.tagName === "SCRIPT" || node.tagName === "IMG"
      ),
      false
    );
    assert.doesNotMatch(
      JSON.stringify(row.attributes ? [...row.attributes] : []),
      /javascript:|evil\.example|http:\/\//
    );
  }
  assert.equal(anchors.length, 1);
  assert.equal(anchors[0].href, "https://github.com/octo/demo/issues/9");
  for (const variant of variants) {
    const row = rows.find((item) => item.dataset.taskId === variant.taskId);
    assert.ok(row, variant.taskId);
    const badge = descendants(row).find(
      (node) =>
        node.className.includes("issue-badge") &&
        node.dataset.issueProvider === "github"
    );
    if (variant.expectBadge === false) {
      assert.equal(badge, undefined, variant.taskId);
      continue;
    }
    assert.ok(badge, variant.taskId);
    if (variant.expectLink) {
      assert.equal(badge.tagName, "A", variant.taskId);
      assert.equal(badge.dataset.issueLinked, "true", variant.taskId);
    } else {
      assert.equal(badge.tagName, "SPAN", variant.taskId);
      assert.equal(badge.dataset.issueLinked, "false", variant.taskId);
      assert.equal(badge.getAttribute("href"), null, variant.taskId);
      assert.equal(badge.href, undefined, variant.taskId);
    }
  }
  const longRow = rows.find((row) => row.dataset.taskId === "task-long");
  const longBadge = descendants(longRow).find((node) =>
    node.className.includes("issue-badge")
  );
  assert.ok(longBadge.attributes.get("title").length <= 340);
  assert.match(longBadge.attributes.get("title"), /A{10,}…/);
  assert.doesNotMatch(longBadge.attributes.get("title"), /<img/);
  assert.equal(
    descendants(longRow).some((node) => node.tagName === "IMG"),
    false
  );

  // Malicious queue row: plain span, no href, no javascript in attributes.
  const queueRows = overviewQueueRows(env);
  assert.equal(queueRows.length, 2);
  const jsQueueBadge = descendants(queueRows[0]).find(
    (node) => node.className.includes("issue-badge")
  );
  assert.ok(jsQueueBadge);
  assert.equal(jsQueueBadge.tagName, "SPAN");
  assert.equal(jsQueueBadge.getAttribute("href"), null);
  assert.equal(jsQueueBadge.dataset.issueLinked, "false");
  assert.equal(queueRows[0].dataset.issueLinked, "false");
  assert.doesNotMatch(
    descendants(queueRows[0]).map((node) => node.textContent).join(" "),
    /javascript:/
  );
  const longQueueBadge = descendants(queueRows[1]).find(
    (node) => node.className.includes("issue-badge")
  );
  assert.equal(longQueueBadge.tagName, "A");
  assert.equal(longQueueBadge.href, "https://github.com/octo/demo/issues/9");
  assert.match(longQueueBadge.attributes.get("title"), /A{10,}…/);
  assert.doesNotMatch(longQueueBadge.attributes.get("title"), /<img/);

  // Malicious detail: plain text fallback, no link/javascript anywhere.
  env.elements.get("taskId").value = "task-js";
  await env.click("loadTask");
  await env.flush(60);
  const detail = env.elements.get("taskIssueOrigin");
  assert.equal(detail.hidden, false);
  assert.equal(detail.dataset.issueLinked, "false");
  assert.equal(
    detail.textContent.replace(/\s+/g, " "),
    "GitHub issue octo/demo#7 · javascript url"
  );
  assert.equal(
    descendants(detail).some((node) => node.tagName === "A"),
    false
  );
  assert.doesNotMatch(detail.textContent, /javascript:/);
  assert.doesNotMatch(JSON.stringify(detail.dataset), /javascript:/);

  // Long title detail is bounded, literal, and contains no injected elements.
  env.elements.get("taskId").value = "task-long";
  await env.click("loadTask");
  await env.flush(60);
  const longDetail = env.elements.get("taskIssueOrigin");
  assert.equal(longDetail.dataset.issueLinked, "true");
  assert.equal(
    descendants(longDetail).filter((node) => node.tagName === "A").length,
    1
  );
  assert.equal(
    descendants(longDetail).some(
      (node) => node.tagName === "IMG" || node.tagName === "SCRIPT"
    ),
    false
  );
  assert.match(longDetail.textContent, /A{10,}…/);
  assert.equal(longDetail.textContent.includes("<img"), false);
});

test("bridge openTask/openApproval validate context, report failures and clear stale approvals", async () => {
  const fixtures = { tasks: {}, approvals: {} };
  const state = revisionState([]);
  const approval1 = pendingApproval({
    approvalId: "approval-1",
    taskId: "task-1",
  });
  const approval9 = pendingApproval({
    approvalId: "approval-9",
    taskId: "task-2",
    kind: "FINAL",
    choices: ["ACCEPT", "RETURN"],
    taskRev: "3",
    boundDigest: "sha256:bound-9",
  });
  fixtures.approvals["approval-1"] = approval1;
  fixtures.approvals["approval-9"] = approval9;
  fixtures.tasks["task-1"] = taskDetail({
    taskId: "task-1",
    phase: "WAITING_DECISION",
    approvals: [approval1],
  });
  fixtures.tasks["task-2"] = taskDetail({
    taskId: "task-2",
    phase: "RUNNING",
    rev: "3",
    approvals: [],
  });
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  const bridge = env.bridge();
  assert.ok(bridge && typeof bridge.openTask === "function");

  // Missing task/approval report failure instead of ok:true.
  const missingTask = await bridge.openTask("task-missing");
  assert.equal(missingTask.ok, false);
  assert.match(missingTask.error, /404|task not found/i);
  assert.ok(!bridge.getCurrentTask());
  assert.equal(env.elements.get("approvalId").value, "");
  const missingApproval = await bridge.openApproval("approval-missing");
  assert.equal(missingApproval.ok, false);
  assert.match(missingApproval.error, /404|approval not found/i);
  assert.equal(bridge.getCurrentApproval(), null);
  assert.equal(env.elements.get("approvalId").value, "");

  // Task-1 + approval-1 opens with actionable choices.
  const opened = await bridge.openTask("task-1", "approval-1");
  assert.equal(opened.ok, true);
  assert.equal(bridge.getCurrentTask().taskId, "task-1");
  assert.equal(bridge.getCurrentApproval().approvalId, "approval-1");
  assert.ok(buttonWithText(env.elements.get("approvalCard"), "CORRECT"));

  // A stale approval-1 for task-2 is rejected as a mismatch and cleared; no
  // ACCEPT/RETURN/CORRECT buttons or approval card may remain for task-2.
  const mismatch = await bridge.openTask("task-2", "approval-1");
  assert.equal(mismatch.ok, false);
  assert.equal(mismatch.code, "APPROVAL_TASK_MISMATCH");
  assert.ok(!bridge.getCurrentApproval());
  assert.equal(env.elements.get("approvalId").value, "");
  assert.equal(env.elements.get("approvalCard").textContent, "No approval loaded.");
  for (const choice of ["CORRECT", "ACCEPT", "RETURN", "REPLAN"]) {
    assert.ok(!buttonWithText(env.elements.get("approvalCard"), choice), choice);
  }

  // Switching from task-1/approval-1 to task-2 with no requested approval drops
  // the old approval input, card and choices.
  const reopened = await bridge.openTask("task-1", "approval-1");
  assert.equal(reopened.ok, true);
  assert.ok(buttonWithText(env.elements.get("approvalCard"), "CORRECT"));
  const task2 = await bridge.openTask("task-2");
  assert.equal(task2.ok, true);
  assert.equal(bridge.getCurrentTask().taskId, "task-2");
  assert.ok(!bridge.getCurrentApproval());
  assert.equal(env.elements.get("approvalId").value, "");
  assert.equal(env.elements.get("approvalCard").textContent, "No approval loaded.");
  assert.ok(!buttonWithText(env.elements.get("approvalCard"), "ACCEPT"));
  assert.ok(!buttonWithText(env.elements.get("approvalCard"), "RETURN"));

  // Approval-only open loads the owning task.
  const byApproval = await bridge.openApproval("approval-9");
  assert.equal(byApproval.ok, true);
  assert.equal(bridge.getCurrentTask().taskId, "task-2");
  assert.equal(bridge.getCurrentApproval().approvalId, "approval-9");
  assert.ok(buttonWithText(env.elements.get("approvalCard"), "ACCEPT"));

  // clearSelection (New task / leaving workspace) clears task, approval, inputs
  // and the actionable approval card.
  bridge.clearSelection();
  assert.ok(!bridge.getCurrentTask());
  assert.ok(!bridge.getCurrentApproval());
  assert.equal(env.elements.get("taskId").value, "");
  assert.equal(env.elements.get("approvalId").value, "");
  assert.equal(env.elements.get("approvalCard").textContent, "No approval loaded.");
  for (const choice of ["CORRECT", "ACCEPT", "RETURN"]) {
    assert.ok(!buttonWithText(env.elements.get("approvalCard"), choice), choice);
  }
  // Existing auto-refresh and project-change paths still pass through setProject.
  const project = await bridge.setProject("P10");
  assert.equal(project.ok, true);
  assert.equal(bridge.getProject(), "P10");
  // Dev actor switch (default test identity) reloads actor-scoped overview too.
  const actorResult = await bridge.setActor("actor:U8");
  assert.equal(actorResult.ok, true);
  assert.equal(bridge.getActor(), "actor:U8");
  assert.equal(state.overviewRequests.at(-1).headers["X-Actor"], "actor:U8");
});

test("legacy explicit harness: empty harness blocks create/POST and node filter defaults unfiltered", async () => {
  const fixtures = { tasks: {}, approvals: {} };
  const state = {
    taskList: [],
    taskDetailFetches: {},
    approvalFetches: {},
    listFetches: 0,
    createRequests: [],
    nodeRequests: [],
    nodes: [
      { nodeId: "N3", online: true, lastSeen: "2026-12-24T13:29:00Z", harness: "codex" },
      { nodeId: "N4", online: true, lastSeen: "2026-12-24T13:30:00Z", harness: "claude" },
    ],
    idempotency: new Map(),
  };
  const env = createClient(routeFixtures(fixtures, state));
  await env.start();
  // The legacy defaults never supply codex; with an empty input they are empty.
  env.elements.get("harness").value = "";
  const defaults = env.bridge().getCreateDefaults();
  assert.equal(defaults.harness, "");
  // Node filter defaults unfiltered; only an explicit filter is sent.
  await env.click("loadNodes");
  assert.equal(state.nodeRequests.length, 1);
  assert.equal(state.nodeRequests[0].url, "/api/v1/projects/P9/nodes");
  env.elements.get("nodeHarness").value = "codex";
  await env.click("loadNodes");
  assert.equal(state.nodeRequests.length, 2);
  assert.equal(state.nodeRequests[1].url, "/api/v1/projects/P9/nodes?harness=codex&requiredMode=MANAGED_WRITE");
  env.elements.get("nodeHarness").value = "";
  await env.click("loadNodes");
  assert.equal(state.nodeRequests[2].url, "/api/v1/projects/P9/nodes");
  // Empty explicit harness: input event disables create and shows the hint;
  // clicking create still validates with a clear message and never POSTs.
  env.elements.get("harness").value = "";
  env.elements.get("harness").dispatchEvent("input", { target: env.elements.get("harness") });
  assert.equal(env.elements.get("createTask").disabled, true);
  assert.equal(env.elements.get("harnessRequiredHint").hidden, false);
  assert.equal(env.elements.get("harnessRequiredHint").getAttribute("data-harness-required"), "true");
  await env.click("createTask");
  assert.equal(state.createRequests.length, 0);
  assert.equal(env.elements.get("createTaskAlert").hidden, false);
  assert.match(env.elements.get("createTaskAlert").textContent, /^Harness is required: enter the harness explicitly/);
  assert.match(env.elements.get("createTaskAlert").textContent, /Nothing was submitted/);
  assert.match(env.logText(), /Create task failed: Select a harness first/);
  // Explicitly entering a harness enables create and carries it into the body.
  env.elements.get("harness").value = "claude";
  env.elements.get("harness").dispatchEvent("input", { target: env.elements.get("harness") });
  assert.equal(env.elements.get("createTask").disabled, false);
  assert.equal(env.elements.get("harnessRequiredHint").hidden, true);
  await env.click("createTask");
  assert.equal(state.createRequests.length, 1);
  assert.equal(state.createRequests[0].body.harness, "claude");
  assert.equal(env.elements.get("createTaskAlert").hidden, true);
});

test("bridge ignores late task and approval responses after navigation", async () => {
  const live = pendingApproval({ approvalId: "live", taskId: "new" });
  const fixtures = {
    tasks: {
      old: taskDetail({ taskId: "old", phase: "RUNNING" }),
      new: taskDetail({ taskId: "new", approvals: [live] }),
    },
    approvals: {
      live,
      stale: pendingApproval({ approvalId: "stale", taskId: "old" }),
    },
  };
  const route = routeFixtures(fixtures, revisionState([]));
  const release = new Map();
  const env = createClient(async (request) => {
    if (["/api/v1/tasks/old", "/api/v1/approvals/stale"].includes(request.url)) {
      await new Promise((resolve) => release.set(request.url, resolve));
    }
    return route(request);
  });
  const bridge = env.bridge();
  assert.equal(bridge.version, "1.0");
  let ready = false;
  bridge.ready().then(() => { ready = true; });
  await env.start();
  assert.equal(ready, true);
  const changes = [];
  const unsubscribe = bridge.on("state", (state) => changes.push(state.currentTask?.taskId));

  const first = bridge.openTask("old");
  assert.equal((await bridge.openTask("new", "live")).ok, true);
  release.get("/api/v1/tasks/old")();
  assert.equal((await first).error, "stale task load");
  assert.equal(bridge.snapshot().currentTask.taskId, "new");
  assert.equal(bridge.snapshot().currentApproval.approvalId, "live");
  assert.equal(env.elements.get("approvalId").value, "live");
  assert.deepEqual(changes, ["new"]);

  const stale = bridge.openApproval("stale");
  unsubscribe();
  bridge.clearSelection();
  release.get("/api/v1/approvals/stale")();
  assert.equal((await stale).error, "stale approval load");
  assert.equal(bridge.getCurrentTask(), null);
  assert.equal(bridge.getCurrentApproval(), null);
  assert.equal(env.elements.get("approvalId").value, "");
  assert.equal(env.elements.get("approvalCard").textContent, "No approval loaded.");
  assert.deepEqual(changes, ["new"]);
  assert.equal(env.calls.filter((request) => request.method === "POST").length, 0);
});

async function main() {
  let failures = 0;
  for (const { name, fn } of tests) {
    try {
      await fn();
      process.stdout.write(`ok - ${name}\n`);
    } catch (error) {
      failures += 1;
      process.stderr.write(`not ok - ${name}\n${error.stack || error}\n`);
    }
  }
  if (failures) {
    process.stderr.write(`${failures} test(s) failed\n`);
    process.exitCode = 1;
    return;
  }
  process.stdout.write(`${tests.length} client behaviour checks passed\n`);
}

main().catch((error) => {
  process.stderr.write(`${error.stack || error}\n`);
  process.exitCode = 1;
});
