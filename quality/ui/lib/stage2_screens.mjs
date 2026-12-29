/*
 * Stage 2 (read-only SOP/Plan/Stage/Gate + evidence) screen matrix, selectors
 * and API helpers. Selector/DOM contract pinned by task-128; wire contract
 * pinned by task-127. Keep in sync with clients/web/console/main.js.
 */

export const STAGE2 = Object.freeze({
  workspace: "#consoleWorkspace",
  panels: "#consoleWorkspacePanels",
  sopPanel: "#consoleSopPanel",
  sopTitle: "#consoleSopTitle",
  sopSourceBadge: "#consoleSopSourceBadge",
  sopContext: "#consoleSopContext",
  sopStateBadge: "#consoleSopStateBadge",
  sopCurrentStage: "#consoleSopCurrentStage",
  sopBlockedReason: "#consoleSopBlockedReason",
  sopDegraded: "#consoleSopDegraded",
  sopStages: "#consoleSopStages",
  sopStage: "[data-stage-id]",
  sopGates: "#consoleSopGates",
  sopGate: "[data-gate-id]",
  sopEvidenceRefs: "#consoleSopEvidenceRefs",
  sopEvidenceRef: "[data-sop-evidence-ref]",
  sopActions: "#consoleSopActions",
  sopAction: "[data-sop-action]",
  sopActionsNote: "#consoleSopActionsNote",
  sopLoading: "#consoleSopLoading",
  sopError: "#consoleSopError",
  sopRetry: "#consoleSopRetry",
  evidencePanel: "#consoleEvidencePanel",
  evidenceTitle: "#consoleEvidenceTitle",
  evidenceLoading: "#consoleEvidenceLoading",
  evidenceEmpty: "#consoleEvidenceEmpty",
  evidenceError: "#consoleEvidenceError",
  evidenceRetry: "#consoleEvidenceRetry",
  evidenceLatest: "#consoleEvidenceLatest",
  evidenceEligibility: "#consoleEvidenceEligibility",
  evidenceAssertions: "#consoleEvidenceAssertions",
  assertionGroup: (status) => `[data-assertion-group="${status}"]`,
  assertionRow: "[data-assertion-id]",
  evidenceUnresolved: "#consoleEvidenceUnresolved",
  evidenceMissing: "#consoleEvidenceMissing",
  evidenceTruncated: '[data-evidence-truncated="true"]',
  taskRow: "[data-task-row]",
});

export const STAGE2_SCREENS = Object.freeze([
  {
    name: "workspace-sop-done",
    state: "known-sop-done-eligible-evidence",
    actor: "carol",
    taskKey: "done",
    project: "P9",
    wait: "sop-ready",
    description: "Known-SOP DONE task: S80/PASSED stage rail, honest UNVERIFIED markers (S20 NOT_OBSERVABLE; S10 W0/B0/write-boundary and S80 audit-record UNVERIFIED; S45/S50 NOT_STARTED), gates, advisory actions and eligible evidence bundle (AC01 PASS).",
  },
  {
    name: "workspace-sop-running",
    state: "known-sop-running",
    actor: "carol",
    taskKey: "running",
    project: "P9",
    wait: "sop-ready",
    description: "Known-SOP RUNNING task: active plan S1, current stage in the execution portion, no evidence bundle yet (empty evidence state).",
  },
  {
    name: "workspace-sop-a1-partial",
    state: "known-sop-a1-partial-correction",
    actor: "carol",
    taskKey: "a1Partial",
    project: "P9",
    wait: "sop-ready",
    description: "Known-SOP dual-approval task held with A1 CORRECTION partially approved (1/2): correction stage + WAITING gate, evidence empty.",
  },
  {
    name: "workspace-sop-final-partial",
    state: "known-sop-final-partial",
    actor: "carol",
    taskKey: "pendingQuorumPartial",
    project: "P9",
    wait: "sop-ready",
    description: "Known-SOP dual-approval task with FINAL approval partially approved (1/2) and eligible evidence bundle: acceptance stage WAITING.",
  },
  {
    name: "workspace-sop-legacy",
    state: "unsupported-sop-degraded",
    actor: "carol",
    taskKey: "legacyUnsupported",
    project: "P9",
    wait: "sop-degraded",
    description: "Legacy/unsupported-SOP task (sopRef unsupported-sop@1, no plan): explicit SOP unavailable degraded state, no fake stage rail, empty evidence.",
  },
  {
    name: "workspace-sop-error",
    state: "sop-evidence-503-error",
    actor: "carol",
    taskKey: "done",
    project: "P9",
    wait: "sop-error",
    prepare: "stage2-error",
    expectedHttpStatuses: [503],
    expectedConsoleErrorPattern:
      "Failed to load resource: the server responded with a status of 503",
    description: "Q9/Q10 503 error state: bounded error panels with Retry for SOP and evidence; expected simulated 503s whitelisted per screen; no writes.",
  },
  {
    name: "workspace-sop-blocked",
    state: "blocked-lease-expired",
    actor: "carol",
    taskKey: "blockedLease",
    project: "P9",
    wait: "sop-ready",
    description: "Lease-expired RUNNING task: Q9 BLOCKED/LEASE_EXPIRED at S10, S10 BLOCKED, later stages UNVERIFIED, gates after S10 UNKNOWN/LEASE_NOT_ACTIVE, refs fail-closed, no actions, evidence empty.",
  },
  {
    name: "workspace-sop-final-expired",
    state: "known-sop-final-expired",
    actor: "alice",
    taskKey: "finalExpired",
    project: "P9",
    wait: "sop-ready",
    description: "E2-eligible task with FINAL approval expired: ACTIVE, current S70 UNVERIFIED, blockedReason APPROVAL_EXPIRED, E-S70-S80/E-S70-S40 FAIL/APPROVAL_EXPIRED, evidence eligible; no fabricated PASS.",
  },
  {
    name: "workspace-sop-a1-expired",
    state: "known-sop-a1-expired",
    actor: "alice",
    taskKey: "a1Expired",
    project: "P9",
    wait: "sop-ready",
    description: "A1 CORRECTION expired: ACTIVE, current S50 UNVERIFIED (S40 PASSED but not current), blockedReason APPROVAL_EXPIRED, E-S50-S40/E-S50-S00 FAIL, E-S45-S50 PASS, no actions, evidence empty.",
  },
  {
    name: "workspace-sop-conflict",
    state: "known-sop-conflict-coherence",
    actor: "alice",
    taskKey: "conflict",
    project: "P9",
    wait: "sop-conflict",
    description: "Ambiguous latest evidence bundle (two E2 bundles at the same fixed timestamp): Q9 CONFLICT, no current stage, PASSED/ACTIVE/WAITING stages suppressed to UNVERIFIED, gates CONFLICT/NOT_APPLICABLE, no PASS refs, no actions, Q10 shows both bundles.",
  },
]);

export const STAGE2_LIST_SCREENS = Object.freeze([
  {
    name: "list-needs",
    state: "needs-you",
    actor: "carol",
    view: "needs",
    project: "P9",
    wait: "list-needs",
    description: "Needs you approval-queue list (carol): pending FINAL/A1 approvals incl. expired/revoked/superseded excluded, request-state rows, no detail fan-out.",
  },
  {
    name: "list-tasks",
    state: "all-tasks",
    actor: "carol",
    view: "tasks",
    project: "P9",
    wait: "list-tasks",
    description: "All-tasks grouped list (carol, 16 tasks): instructionPreview/issue titles, data-title-source, pending counts/executable, pending-row Review; no per-row detail GET fan-out.",
  },
]);

export const STAGE2_ALL_SCREENS = Object.freeze([...STAGE2_SCREENS, ...STAGE2_LIST_SCREENS]);

export function stage2ScreenQuery(screen, state) {
  const query = { project: screen.project || "P9" };
  if (screen.view) {
    query.view = screen.view;
    return query;
  }
  const task = state.tasks[screen.taskKey];
  if (!task) throw new Error(`fixture task missing for Stage 2 screen ${screen.name}: ${screen.taskKey}`);
  query.task = task.taskId;
  return query;
}

export function stage2Viewports() {
  return [
    { name: "1440x900", width: 1440, height: 900, kind: "full" },
    { name: "390x844", width: 390, height: 844, kind: "full" },
  ];
}

export function stage2SpotViewport() {
  return { name: "1024x768", width: 1024, height: 768, kind: "spot" };
}

export async function waitForStage2Screen(page, screen, { timeout = 25000 } = {}) {
  const deadline = Date.now() + timeout;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = await page.evaluate((wait) => {
        if (wait === "list-needs" || wait === "list-tasks") {
          const view = document.querySelector("#consoleView")?.getAttribute("data-view") || "";
          const rows = document.querySelectorAll(
            wait === "list-needs" ? "[data-needs-row]" : "[data-task-row]"
          ).length;
          const loadingRows = document.querySelectorAll("#consoleView [data-state='loading']").length;
          const empty = document.querySelectorAll("#consoleView [data-empty]").length;
          const minRows = wait === "list-needs" ? 1 : 10;
          return {
            ready:
              view === (wait === "list-needs" ? "needs" : "tasks") &&
              rows >= minRows &&
              loadingRows === 0 &&
              empty === 0,
            view,
            rows,
          };
        }
        const sop = document.querySelector("#consoleSopPanel");
        const ev = document.querySelector("#consoleEvidencePanel");
        if (!sop || !ev) return { missing: ["panel"] };
        const loading = sop.getAttribute("data-sop-loading") === "true";
        const error = sop.getAttribute("data-sop-error") === "true";
        const state = sop.getAttribute("data-sop-state") || "";
        const degraded = sop.getAttribute("data-sop-degraded") === "true";
        const source = document.querySelector("#consoleSopSourceBadge")?.getAttribute("data-source") || "";
        const evState = ev.getAttribute("data-evidence-state") || "";
        if (wait === "sop-error") {
          return {
            ready:
              error &&
              !loading &&
              Boolean(document.querySelector("#consoleSopError[role='alert']")) &&
              Boolean(document.querySelector("#consoleSopRetry")) &&
              evState === "error" &&
              Boolean(document.querySelector("#consoleEvidenceError[role='alert']")) &&
              Boolean(document.querySelector("#consoleEvidenceRetry")),
            error,
            loading,
            evState,
          };
        }
        if (wait === "sop-degraded") {
          const stageCount = document.querySelectorAll("#consoleSopStages [data-stage-id]").length;
          return {
            ready:
              !loading &&
              !error &&
              degraded &&
              ["UNSUPPORTED_SOP_REF", "LEGACY_UNAVAILABLE"].includes(state) &&
              source === "sop-unavailable" &&
              Boolean(document.querySelector("#consoleSopDegraded")) &&
              ["empty", "ok"].includes(evState) &&
              (evState === "ok"
                ? Boolean(document.querySelector("#consoleEvidenceLatest"))
                : Boolean(document.querySelector("#consoleEvidenceEmpty"))) &&
              stageCount === 0,
            state,
            source,
            evState,
            stageCount,
          };
        }
        if (wait === "sop-conflict") {
          const stageCount = document.querySelectorAll("#consoleSopStages [data-stage-id]").length;
          const current = document.querySelector("#consoleSopCurrentStage");
          const blocked = document.querySelector("#consoleSopBlockedReason");
          const actionCount = document.querySelectorAll("#consoleSopActions [data-sop-action]").length;
          return {
            ready:
              !loading &&
              !error &&
              state === "CONFLICT" &&
              source === "sop-projection" &&
              stageCount >= 10 &&
              !current &&
              Boolean(blocked && blocked.getAttribute("data-blocked-code") === "SOP_CONFLICT") &&
              actionCount === 0 &&
              ["ok", "empty"].includes(evState),
            state,
            source,
            evState,
            stageCount,
          };
        }
        // sop-ready: Q9 loaded with stages/current stage + Q10 settled in ok/empty.
        const stageCount = document.querySelectorAll("#consoleSopStages [data-stage-id]").length;
        const current = document.querySelector("#consoleSopCurrentStage");
        return {
          ready:
            !loading &&
            !error &&
            Boolean(state) &&
            source === "sop-projection" &&
            stageCount >= 10 &&
            Boolean(current && (current.getAttribute("data-stage-id") || "").length > 0) &&
            ["ok", "empty"].includes(evState),
          state,
          source,
          evState,
          stageCount,
        };
      }, screen.wait);
      if (last && last.ready) return last;
    } catch (error) {
      last = { error: String(error) };
    }
    await new Promise((resolve) => setTimeout(resolve, 120));
  }
  throw new Error(`stage2 screen wait failed (${screen.wait}): ${JSON.stringify(last)}`);
}

export async function stage2Api(page, path) {
  return page.evaluate(
    async (target) => {
      const response = await fetch(target, { headers: { Accept: "application/json" }, cache: "no-store" });
      let body = null;
      try {
        body = await response.json();
      } catch {
        body = null;
      }
      return { status: response.status, body };
    },
    path
  );
}

export async function sopFromApi(page, taskId, runId = "") {
  const query = runId ? `?runId=${encodeURIComponent(runId)}` : "";
  return stage2Api(page, `/api/v1/tasks/${encodeURIComponent(taskId)}/sop${query}`);
}

export async function evidenceFromApi(page, taskId, { runId = "", limit = "" } = {}) {
  const params = [];
  if (runId) params.push(`runId=${encodeURIComponent(runId)}`);
  if (limit !== "") params.push(`limit=${encodeURIComponent(String(limit))}`);
  const query = params.length ? `?${params.join("&")}` : "";
  return stage2Api(page, `/api/v1/tasks/${encodeURIComponent(taskId)}/evidence-bundles${query}`);
}

export async function sopsFromApi(page) {
  return stage2Api(page, "/api/v1/sops");
}

export async function sopDetailFromApi(page, sopId, version) {
  return stage2Api(
    page,
    `/api/v1/sops/${encodeURIComponent(sopId)}/versions/${encodeURIComponent(version)}`
  );
}

export async function tasksFromApi(page, projectId = "P9") {
  return stage2Api(page, `/api/v1/tasks?projectId=${encodeURIComponent(projectId)}`);
}
