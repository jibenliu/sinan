/*
 * Create-request construction and client identifier helpers: preflight-based
 * error aggregation, dual-approval/scenario idempotency key matrix, optional
 * execution metadata and UI client task id generation.
 */

import {
  CLIENT_TASK_ID_PATTERN,
  CONTROL_CHARS,
  MAX_REQUIREMENTS,
  MAX_TEXT,
  PROJECT_PATTERN,
} from "./constants.js";
import {
  clampRequiredApprovals,
  cloneJson,
  isPlainObject,
} from "./normalize.js";
import { scenarioPolicy } from "./scenarios.js";
import {
  addError,
  preflight,
  validateStringField,
} from "./validation.js";

export function buildCreateRequest(
  draft,
  {
    scenarioPack = null,
    defaults = {},
    clientTaskId = "",
    executionMeta = {},
  } = {}
) {
  const result = preflight(draft, { scenarioPack });
  const errors = result.errors.slice();
  const execution = isPlainObject(draft.execution) ? draft.execution : {};
  const id =
    typeof clientTaskId === "string" && clientTaskId.trim()
      ? clientTaskId.trim()
      : typeof draft.clientTaskId === "string"
        ? draft.clientTaskId.trim()
        : "";
  if (!id) {
    addError(errors, "CLIENT_TASK_ID_REQUIRED", { step: 4, target: "client-task-id" });
  } else if (!CLIENT_TASK_ID_PATTERN.test(id) || CONTROL_CHARS.test(id)) {
    addError(errors, "CLIENT_TASK_ID_INVALID", { step: 4, target: "client-task-id" });
  }
  const projectId =
    typeof draft.projectId === "string" && draft.projectId
      ? draft.projectId.trim()
      : typeof defaults.projectId === "string"
        ? defaults.projectId.trim()
        : "";
  if (!projectId || !PROJECT_PATTERN.test(projectId)) {
    addError(errors, "PROJECT_INVALID", { step: 4, target: "project" });
  }
  const nodeId =
    typeof draft.selectedNodeId === "string" && draft.selectedNodeId.trim()
      ? draft.selectedNodeId.trim()
      : typeof execution.nodeId === "string"
        ? execution.nodeId.trim()
        : "";
  const harnessValue =
    typeof execution.harness === "string" ? execution.harness.trim() : "";
  if (!harnessValue) {
    addError(errors, "HARNESS_REQUIRED", { step: 3, target: "harness" });
  } else if (harnessValue.length > MAX_TEXT || CONTROL_CHARS.test(harnessValue)) {
    addError(errors, "EXECUTION_FIELD_INVALID", { step: 3, target: "harness" }, {
      field: "harness",
    });
  }
  if (!nodeId) {
    addError(errors, "NODE_REQUIRED", { step: 3, target: "nodes" });
  }
  for (const [field, value] of [
    ["mode", execution.mode],
    ["capabilityRef", execution.capabilityRef],
    ["sopRef", execution.sopRef],
  ]) {
    const stateField = validateStringField(value, { max: MAX_TEXT, required: true });
    if (stateField !== "ok") {
      addError(errors, "EXECUTION_FIELD_INVALID", { step: 3, target: "advanced-execution" }, {
        field,
      });
    }
  }
  let scenario = null;
  if (draft.scenarioPackId) {
    if (!isPlainObject(scenarioPack) || scenarioPack.id !== draft.scenarioPackId) {
      addError(errors, "SCENARIO_UNAVAILABLE", { step: 1, target: "scenarios" }, {
        scenarioPackId: draft.scenarioPackId,
      });
    } else {
      scenario = scenarioPack;
    }
  }
  if (errors.length) {
    return { ok: false, errors, warnings: result.warnings };
  }
  const goalSource = draft.goal;
  const goal = {
    instructionRef: goalSource.instructionRef,
    allow: cloneJson(goalSource.allow),
    deny: cloneJson(goalSource.deny),
    acceptanceRefs: cloneJson(goalSource.acceptanceRefs),
    sourceRefs: cloneJson(goalSource.sourceRefs),
  };
  if (typeof goalSource.sopRef === "string" && goalSource.sopRef) {
    goal.sopRef = goalSource.sopRef;
  }
  const body = {
    clientTaskId: id,
    projectId,
    nodeId,
    harness: harnessValue,
    mode: execution.mode,
    capabilityRef: execution.capabilityRef,
    sopRef: execution.sopRef,
    goal,
  };
  if (isPlainObject(executionMeta)) {
    if (executionMeta.deliveryType === "code" || executionMeta.deliveryType === "analysis") {
      body.deliveryType = executionMeta.deliveryType;
    }
    if (
      typeof executionMeta.workspaceMode === "string" &&
      ["auto", "isolated_copy", "git_worktree"].includes(executionMeta.workspaceMode)
    ) {
      body.workspaceMode = executionMeta.workspaceMode;
    }
    if (
      typeof executionMeta.developmentSession === "string" &&
      /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(executionMeta.developmentSession)
    ) {
      body.developmentSession = executionMeta.developmentSession;
      if (isPlainObject(executionMeta.expectedSessionVersion)) {
        body.expectedSessionVersion = cloneJson(executionMeta.expectedSessionVersion);
      }
    }
  }
  let idempotencyKey = `ui-task:${id}`;
  let policySource = "custom";
  let effectivePolicy = null;
  if (scenario) {
    body.scenarioPackId = scenario.id;
    body.scenarioPackVersion =
      typeof scenario.version === "string" ? scenario.version : "";
    idempotencyKey = `ui-task:${id}:${scenario.id}:${scenario.version}`;
    policySource = "scenario";
    effectivePolicy = scenarioPolicy(scenario);
  } else {
    const maker = draft.customMakerChecker === true;
    const required = clampRequiredApprovals(draft.requiredApprovals);
    if (maker) {
      body.approvalPolicy =
        required > 1
          ? { makerChecker: true, requiredApprovals: required }
          : { makerChecker: true };
      idempotencyKey =
        required > 1
          ? `ui-task:${id}:maker-checker:required:approvals:${required}`
          : `ui-task:${id}:maker-checker:required`;
      effectivePolicy = {
        correction: "required",
        final: "required",
        makerChecker: true,
        requiredApprovals: required,
      };
      policySource = "custom-maker-checker";
    } else {
      effectivePolicy = {
        correction: "required",
        final: "required",
        makerChecker: false,
        requiredApprovals: 1,
      };
    }
  }
  return {
    ok: true,
    body,
    idempotencyKey,
    clientTaskId: id,
    scenarioPackId: scenario ? scenario.id : "",
    policySource,
    effectivePolicy,
    warnings: result.warnings,
  };
}

export function defaultRandomToken() {
  try {
    if (globalThis.crypto && typeof globalThis.crypto.getRandomValues === "function") {
      const bytes = new Uint8Array(8);
      globalThis.crypto.getRandomValues(bytes);
      return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    }
  } catch {
    // Fall through to a non-cryptographic local identifier.
  }
  return `${Math.random().toString(36).slice(2)}${Date.now().toString(36)}`;
}

export function nextClientTaskId(previous = "", random = defaultRandomToken) {
  const prior = typeof previous === "string" ? previous : "";
  for (let attempt = 0; attempt < 6; attempt += 1) {
    const token = String(random() || "").replace(/[^A-Za-z0-9]/g, "");
    const next = `ui-task-${token.slice(0, 8).padEnd(8, "0")}-${token
      .slice(-8)
      .padStart(8, "0")}`;
    if (next !== prior) return next;
  }
  return `ui-task-${Date.now().toString(36)}`;
}

export function mergeManualRequirements(compiled, previous) {
  const current = Array.isArray(compiled) ? compiled.filter(isPlainObject) : [];
  const prior = Array.isArray(previous) ? previous.filter(isPlainObject) : [];
  const seen = new Set(current.map((item) => item.candidateId || ""));
  const merged = current.slice();
  for (const item of prior) {
    // Only manual must-satisfy guidance is preserved across recompile; compiler
    // candidates are refreshed. Duplicate candidate ids are not added twice.
    const id = typeof item.candidateId === "string" ? item.candidateId : "";
    if (!id.startsWith("req-manual-") || seen.has(id)) continue;
    if (merged.length >= MAX_REQUIREMENTS) break;
    seen.add(id);
    merged.push(cloneJson(item));
  }
  return merged;
}
