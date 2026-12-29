/*
 * Stage 4 control/utility pure logic: command-palette matching/scoring/grouping/
 * limits over loaded data only, g-shortcut sequence parser, workbench section
 * navigation targets, and deterministic approval-decision preflight. No DOM,
 * no network, no storage; server remains authoritative.
 */

export const PALETTE_MAX_RESULTS = 31;
export const PALETTE_MAX_TASKS = 12;
export const PALETTE_MAX_NEEDS = 8;
export const PALETTE_MAX_ACTIONS = 6;
export const PALETTE_MAX_NAV = 8;
export const PALETTE_MAX_SECTIONS = 13;
export const PALETTE_EXPANDED_MAX_RESULTS = 100;
export const PALETTE_QUICK_MAX = 6;
export const SHORTCUT_SEQUENCE_TIMEOUT_MS = 1200;

/** Stage 16 Jump Palette filter tabs (All + the four 7C sections). */
export const PALETTE_TABS = Object.freeze([
  { id: "all", labelKey: "paletteTabAll" },
  { id: "actions", labelKey: "paletteTabActions" },
  { id: "tasks", labelKey: "paletteTabTasks" },
  { id: "needs", labelKey: "paletteTabNeeds" },
  { id: "tabs", labelKey: "paletteTabTabs" },
]);
export const REVIEW_NOTE_MAX_CHARS = 500;
export const REVIEW_NOTE_MAX_REFS = 12;
export const REVIEW_NOTE_MAX_FILES = 24;
export const REVIEW_NOTE_REF_MAX = 512;
export const REVIEW_NOTE_LINE_MAX = 999999;
export const REVIEW_GOAL_REASON_MAX = 512;
export const REVIEW_STEER_MAX = 4000;

export const PALETTE_ACTIONS = Object.freeze([
  { id: "new-task", action: "new-task", labelKey: "paletteActionNewTask", keywords: ["new", "create", "task", "新建", "创建"] },
  { id: "refresh", action: "refresh", labelKey: "paletteActionRefresh", keywords: ["reload", "sync", "刷新"] },
  { id: "toggle-theme", action: "toggle-theme", labelKey: "paletteActionToggleTheme", keywords: ["dark", "light", "theme", "主题", "深色", "浅色"] },
  { id: "toggle-language", action: "toggle-language", labelKey: "paletteActionToggleLanguage", keywords: ["language", "locale", "zh", "en", "语言"] },
  { id: "open-legacy", action: "open-legacy", labelKey: "paletteActionOpenLegacy", keywords: ["legacy", "classic", "旧版"] },
  { id: "help", action: "help", labelKey: "paletteActionHelp", keywords: ["shortcuts", "keyboard", "?", "帮助", "快捷键"] },
]);

export const PALETTE_NAV = Object.freeze([
  { id: "needs-you", view: "needs-you", labelKey: "navNeedsYou", keywords: ["needs", "approvals", "queue", "待你处理", "审批"] },
  { id: "in-progress", view: "in-progress", labelKey: "navInProgress", keywords: ["running", "progress", "active", "进行中"] },
  { id: "done", view: "done", labelKey: "navDone", keywords: ["finished", "completed", "已完成"] },
  { id: "tasks", view: "tasks", labelKey: "paletteNavAllTasks", keywords: ["all", "list", "任务", "全部"] },
  { id: "overview", view: "overview", labelKey: "navOverview", keywords: ["dashboard", "概览"] },
  { id: "nodes", view: "nodes", labelKey: "navNodes", keywords: ["agents", "节点"] },
  { id: "settings", view: "settings", labelKey: "navSettings", keywords: ["preferences", "设置"] },
  { id: "advanced", view: "advanced", labelKey: "navAdvanced", keywords: ["developer", "高级"] },
]);

export const WORKBENCH_SECTIONS = Object.freeze([
  { target: "consoleWorkbenchOverview", labelKey: "wbNavOverview", headingId: "consoleWorkbenchOverviewTitle", keywords: ["overview", "status", "概览"] },
  { target: "consoleApprovals", labelKey: "wbNavApprovals", headingId: "consoleApprovalsTitle", keywords: ["approvals", "decisions", "审批"] },
  { target: "consoleSopPanel", labelKey: "wbNavSop", headingId: "", keywords: ["sop", "stage", "gates", "SOP"] },
  { target: "consoleEvidencePanel", labelKey: "wbNavEvidence", headingId: "", keywords: ["evidence", "bundle", "证据"] },
  { target: "consoleActivity", labelKey: "wbNavActivity", headingId: "consoleActivityTitle", keywords: ["activity", "events", "outbox", "活动"] },
  { target: "consoleContextAudit", labelKey: "wbNavContext", headingId: "consoleContextAuditTitle", keywords: ["context", "q6", "manifest", "上下文"] },
  { target: "consoleHandoff", labelKey: "wbNavHandoff", headingId: "consoleHandoffTitle", keywords: ["handoff", "交接"] },
  { target: "consoleGoalRevision", labelKey: "wbNavGoal", headingId: "consoleGoalRevisionTitle", keywords: ["goal", "p3", "revision", "目标"] },
  { target: "consoleControls", labelKey: "wbNavControls", headingId: "consoleControlsTitle", keywords: ["controls", "stop", "cancel", "replan", "p4", "控制"] },
  { target: "consoleSteer", labelKey: "wbNavSteer", headingId: "consoleSteerTitle", keywords: ["steer", "guidance", "引导"] },
  { target: "consoleTakeover", labelKey: "wbNavTakeover", headingId: "consoleTakeoverTitle", keywords: ["takeover", "p6", "fork", "接管"] },
]);

/** Stage 6A workbench tabs (replace the 11-section inline nav). */
export const WORKBENCH_TABS = Object.freeze([
  { id: "overview", labelKey: "wbTabOverview", headingId: "consoleTabHeading-overview", panelId: "consoleTabPanel-overview", target: "overview" },
  { id: "approvals", labelKey: "wbTabApprovals", headingId: "consoleTabHeading-approvals", panelId: "consoleTabPanel-approvals", target: "approvals" },
  { id: "evidence", labelKey: "wbTabEvidence", headingId: "consoleTabHeading-evidence", panelId: "consoleTabPanel-evidence", target: "evidence" },
  { id: "goal", labelKey: "wbTabGoal", headingId: "consoleTabHeading-goal", panelId: "consoleTabPanel-goal", target: "goal" },
]);

/** Section target → containing tab + optional disclosure to open. */
export const SECTION_TAB_MAP = Object.freeze({
  consoleWorkbenchOverview: { tab: "overview", disclosure: "" },
  consoleApprovals: { tab: "approvals", disclosure: "" },
  consoleSopPanel: { tab: "evidence", disclosure: "" },
  consoleEvidencePanel: { tab: "evidence", disclosure: "" },
  consoleActivity: { tab: "evidence", disclosure: "" },
  consoleContextAudit: { tab: "evidence", disclosure: "" },
  consoleHandoff: { tab: "overview", disclosure: "handoff" },
  consoleGoalRevision: { tab: "goal", disclosure: "" },
  consoleControls: { tab: "goal", disclosure: "" },
  consoleSteer: { tab: "goal", disclosure: "" },
  consoleTakeover: { tab: "goal", disclosure: "" },
});

/** Palette workbench group: 4 tabs + 9 sub-block targets (handoff opens the Overview disclosure). */
export const WORKBENCH_PALETTE_SECTIONS = Object.freeze([
  { kind: "tab", target: "overview", tab: "overview", labelKey: "wbTabOverview", keywords: ["overview", "summary", "概览", "总览"] },
  { kind: "tab", target: "approvals", tab: "approvals", labelKey: "wbTabApprovals", keywords: ["approvals", "decisions", "审批", "决定"] },
  { kind: "tab", target: "evidence", tab: "evidence", labelKey: "wbTabEvidence", keywords: ["evidence", "sop", "activity", "context", "证据", "活动", "上下文"] },
  { kind: "tab", target: "goal", tab: "goal", labelKey: "wbTabGoal", keywords: ["goal", "controls", "steer", "takeover", "目标", "控制", "引导", "接管"] },
  { kind: "section", target: "consoleSopPanel", tab: "evidence", labelKey: "wbNavSop", keywords: ["sop", "stage", "gates", "SOP", "阶段"] },
  { kind: "section", target: "consoleEvidencePanel", tab: "evidence", labelKey: "wbNavEvidence", keywords: ["evidence", "bundle", "证据"] },
  { kind: "section", target: "consoleActivity", tab: "evidence", labelKey: "wbNavActivity", keywords: ["activity", "events", "outbox", "活动"] },
  { kind: "section", target: "consoleContextAudit", tab: "evidence", labelKey: "wbNavContext", keywords: ["context", "q6", "manifest", "上下文"] },
  { kind: "section", target: "consoleGoalRevision", tab: "goal", labelKey: "wbNavGoal", keywords: ["goal", "p3", "revision", "目标"] },
  { kind: "section", target: "consoleControls", tab: "goal", labelKey: "wbNavControls", keywords: ["controls", "stop", "cancel", "replan", "p4", "控制"] },
  { kind: "section", target: "consoleSteer", tab: "goal", labelKey: "wbNavSteer", keywords: ["steer", "guidance", "引导"] },
  { kind: "section", target: "consoleTakeover", tab: "goal", labelKey: "wbNavTakeover", keywords: ["takeover", "p6", "fork", "接管"] },
  { kind: "section", target: "consoleHandoff", tab: "overview", labelKey: "wbNavHandoff", keywords: ["handoff", "advisory", "交接"], disclosure: "handoff" },
]);

export function tabForSectionTarget(target) {
  if (WORKBENCH_TABS.some((tab) => tab.id === target)) return { tab: target, disclosure: "" };
  return SECTION_TAB_MAP[target] || { tab: "overview", disclosure: "" };
}

/** g-prefix mapping (view names use switchView aliases). */
export const G_SHORTCUT_MAP = Object.freeze({
  n: "needs-you",
  p: "in-progress",
  d: "done",
  t: "tasks",
  o: "overview",
  s: "settings",
  a: "advanced",
  e: "nodes",
});

export const SHORTCUT_ROWS = Object.freeze([
  { keys: "Ctrl/⌘+K", action: "open-palette", labelKey: "shortcutPalette", group: "global" },
  { keys: "?", action: "open-help", labelKey: "shortcutHelp", group: "global" },
  { keys: "Esc", action: "close-overlay", labelKey: "shortcutEscape", group: "global" },
  { keys: "g n", action: "nav-needs-you", labelKey: "shortcutGotoNeeds", group: "navigation" },
  { keys: "g p", action: "nav-in-progress", labelKey: "shortcutGotoProgress", group: "navigation" },
  { keys: "g d", action: "nav-done", labelKey: "shortcutGotoDone", group: "navigation" },
  { keys: "g t", action: "nav-tasks", labelKey: "shortcutGotoTasks", group: "navigation" },
  { keys: "g o", action: "nav-overview", labelKey: "shortcutGotoOverview", group: "navigation" },
  { keys: "g s", action: "nav-settings", labelKey: "shortcutGotoSettings", group: "navigation" },
  { keys: "g a", action: "nav-advanced", labelKey: "shortcutGotoAdvanced", group: "navigation" },
  { keys: "g e", action: "nav-nodes", labelKey: "shortcutGotoNodes", group: "navigation" },
]);

export const POSITIVE_CHOICES = Object.freeze({ CORRECTION: "CORRECT", FINAL: "ACCEPT" });

export function positiveChoiceForKind(kind) {
  const code = typeof kind === "string" ? kind.trim().toUpperCase() : "";
  return POSITIVE_CHOICES[code] || "";
}

export function positiveChoiceLabelKey(choice) {
  const code = typeof choice === "string" ? choice.trim().toUpperCase() : "";
  if (code === "ACCEPT") return "wbChoiceAccept";
  if (code === "CORRECT") return "wbChoiceCorrect";
  if (code === "RETURN") return "wbChoiceReturn";
  if (code === "CANCEL") return "wbChoiceCancel";
  if (code === "REPLAN") return "wbChoiceReplan";
  if (code === "REQUEST_REVISION") return "wbChoiceRequestRevision";
  return "";
}

export function normalizeSearchText(value) {
  return typeof value === "string"
    ? value.replace(/\s+/g, " ").trim().toLowerCase()
    : value === null || value === undefined
      ? ""
      : String(value).replace(/\s+/g, " ").trim().toLowerCase();
}

export function tokenizeQuery(query) {
  return normalizeSearchText(query).split(" ").filter(Boolean).slice(0, 8);
}

/** Token match score: 0 = no match; higher = better. Empty query = 0 match-all. */
/** Which palette groups a filter tab shows; "actions" includes navigation. */
export function paletteTabAllowsGroup(tab, groupId) {
  const id = String(tab || "all");
  if (id === "all") return true;
  if (id === "actions") return groupId === "actions" || groupId === "navigation";
  if (id === "tasks") return groupId === "tasks";
  if (id === "needs") return groupId === "needs";
  if (id === "tabs") return groupId === "sections";
  return true;
}

export function matchScore(text, tokens) {
  const haystack = normalizeSearchText(text);
  if (!tokens || !tokens.length) return 0;
  if (!haystack) return 0;
  let score = 0;
  for (const token of tokens) {
    const index = haystack.indexOf(token);
    if (index < 0) return 0;
    score += 10;
    if (index === 0) score += 8;
    else if (/[\s\-_/.:#]/.test(haystack[index - 1] || "")) score += 4;
    if (haystack === token) score += 6;
  }
  return score;
}

function clampText(value, max = 200) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/\s+/g, " ").trim().slice(0, max);
}

function clampInt(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) && number >= 0 ? Math.floor(number) : fallback;
}

function safeTask(task) {
  if (!task || typeof task !== "object") return null;
  const taskId = clampText(task.taskId, 128);
  if (!taskId) return null;
  return {
    taskId,
    clientTaskId: clampText(task.clientTaskId, 128),
    title: clampText(task.paletteTitle || task.title || task.instructionPreview || task.previewTitle || taskId, 180) || taskId,
    phase: clampText(task.palettePhase || task.phase || "", 32),
    scenario: clampText(task.paletteScenario || task.scenarioLabel || task.scenarioPackId || "", 80),
    issue: clampText(task.paletteIssue || task.issueLabel || "", 80),
    creator: clampText(task.creator, 128),
    rev: clampText(task.rev, 32),
    updatedAt: clampText(task.updatedAt || task.updated_at || "", 64),
    raw: task,
  };
}

function safeNeed(row) {
  if (!row || typeof row !== "object") return null;
  const taskId = clampText(row.taskId || (row.task && row.task.taskId), 128);
  const approvalId = clampText(row.approvalId || row.id || "", 128);
  if (!taskId) return null;
  return {
    taskId,
    approvalId,
    kind: clampText(row.kind || row.approvalKind || "", 32).toUpperCase(),
    kindLabel: clampText(row.paletteKindLabel || row.kindLabel || row.kind || "", 64),
    title: clampText(row.paletteTitle || row.title || (row.task && row.task.title) || taskId, 180) || taskId,
    remaining: clampText(row.paletteRemaining || row.remainingLabel || "", 64),
    creator: clampText(row.creator || (row.task && row.task.creator) || "", 128),
    rev: clampText(row.taskRev || (row.task && row.task.rev) || "", 32),
  };
}

function entryFields(entry, extra = []) {
  return [entry.label, entry.subtitle || "", ...(entry.keywords || []), ...extra].join(" ");
}

/**
 * Build the bounded palette model from loaded state only.
 * `actionDefs`/`navDefs`/`sectionDefs` carry localized labels; tasks/needs are
 * raw loaded rows (with optional palette* display overrides from main).
 */
export function buildPaletteModel({
  query = "",
  tasks = [],
  needsRows = [],
  hasWorkspace = false,
  tab = "all",
  actionDefs = PALETTE_ACTIONS,
  navDefs = PALETTE_NAV,
  sectionDefs = WORKBENCH_PALETTE_SECTIONS,
  maxResults = PALETTE_MAX_RESULTS,
  maxTasks = PALETTE_MAX_TASKS,
  maxNeeds = PALETTE_MAX_NEEDS,
  maxActions = PALETTE_MAX_ACTIONS,
  maxNav = PALETTE_MAX_NAV,
  maxSections = PALETTE_MAX_SECTIONS,
} = {}) {
  const tokens = tokenizeQuery(query);
  const loadedTasks = (Array.isArray(tasks) ? tasks : []).map(safeTask).filter(Boolean);
  const loadedNeeds = (Array.isArray(needsRows) ? needsRows : []).map(safeNeed).filter(Boolean);
  const groups = [];
  let limited = false;

  const rank = (entries) => {
    const scored = [];
    for (const [index, entry] of entries.entries()) {
      const score = tokens.length ? matchScore(entry.searchText, tokens) : 0;
      if (tokens.length && score <= 0) continue;
      scored.push({ entry, score, index });
    }
    if (tokens.length) scored.sort((a, b) => b.score - a.score || a.index - b.index);
    else scored.sort((a, b) => a.index - b.index);
    return scored;
  };

  // Actions
  {
    const entries = (actionDefs || []).map((def) => {
      const entry = {
        id: `action:${def.id}`,
        kind: "action",
        group: "actions",
        idValue: def.id,
        action: def.action || def.id,
        label: def.label || def.labelKey || def.id,
        subtitle: def.subtitle || "",
        keywords: def.keywords || [],
      };
      entry.searchText = entryFields(entry);
      return entry;
    });
    const scored = rank(entries);
    if (scored.length > maxActions) limited = true;
    const items = scored.slice(0, maxActions).map(({ entry, score }) => ({ ...entry, score }));
    if (items.length) groups.push({ id: "actions", labelKey: "paletteGroupActions", items });
  }

  // Navigation
  {
    const entries = (navDefs || []).map((def) => {
      const entry = {
        id: `nav:${def.id}`,
        kind: "nav",
        group: "navigation",
        idValue: def.id,
        view: def.view || def.id,
        label: def.label || def.labelKey || def.id,
        subtitle: def.subtitle || "",
        keywords: def.keywords || [],
      };
      entry.searchText = entryFields(entry);
      return entry;
    });
    const scored = rank(entries);
    if (scored.length > maxNav) limited = true;
    const items = scored.slice(0, maxNav).map(({ entry, score }) => ({ ...entry, score }));
    if (items.length) groups.push({ id: "navigation", labelKey: "paletteGroupNavigation", items });
  }

  // Workbench tabs + sub-block sections (workspace only)
  if (hasWorkspace) {
    const entries = (sectionDefs || []).map((def) => {
      const isTab = def.kind === "tab";
      const entry = {
        id: `${isTab ? "tab" : "section"}:${def.target}`,
        kind: isTab ? "tab" : "section",
        group: "sections",
        idValue: def.target,
        sectionTarget: def.target,
        tabTarget: def.tab || "",
        headingId: def.headingId || "",
        label: def.label || def.labelKey || def.target,
        subtitle: def.subtitle || "",
        keywords: def.keywords || [],
      };
      entry.searchText = entryFields(entry, [def.target, def.tab || ""]);
      return entry;
    });
    const scored = rank(entries);
    if (scored.length > maxSections) limited = true;
    const items = scored.slice(0, maxSections).map(({ entry, score }) => ({ ...entry, score }));
    if (items.length) groups.push({ id: "sections", labelKey: "paletteGroupSections", items });
  }

  // Loaded tasks (max 12)
  {
    const entries = loadedTasks.map((task) => {
      const entry = {
        id: `task:${task.taskId}`,
        kind: "task",
        group: "tasks",
        idValue: task.taskId,
        taskId: task.taskId,
        clientTaskId: task.clientTaskId,
        label: task.title,
        subtitle: [task.phase, task.scenario, task.issue, task.taskId, task.clientTaskId].filter(Boolean).join(" · "),
        phase: task.phase,
        updatedAt: task.updatedAt || "",
        keywords: [task.taskId, task.clientTaskId, task.phase, task.scenario, task.issue, task.creator],
      };
      entry.searchText = entryFields(entry);
      return entry;
    });
    const scored = rank(entries);
    if (!tokens.length) {
      // Stage 16 empty-query attention order: recent (non-DONE, newest
      // updatedAt first) then done; stable fallback to loaded order.
      scored.sort((a, b) => {
        const ad = String(a.entry.phase || "").toUpperCase() === "DONE";
        const bd = String(b.entry.phase || "").toUpperCase() === "DONE";
        if (ad !== bd) return ad ? 1 : -1;
        const at = Date.parse(a.entry.updatedAt || "");
        const bt = Date.parse(b.entry.updatedAt || "");
        if (Number.isFinite(at) && Number.isFinite(bt) && at !== bt) return bt - at;
        return a.index - b.index;
      });
    }
    if (scored.length > maxTasks) limited = true;
    const items = scored.slice(0, maxTasks).map(({ entry, score }) => ({ ...entry, score }));
    if (items.length) groups.push({ id: "tasks", labelKey: "paletteGroupTasks", items });
  }

  // Loaded Needs-you queue rows (max 8)
  {
    const entries = loadedNeeds.map((row, index) => {
      const entry = {
        id: `needs:${row.taskId}:${row.approvalId || index}`,
        kind: "needs",
        group: "needs",
        idValue: `${row.taskId}:${row.approvalId || index}`,
        taskId: row.taskId,
        approvalId: row.approvalId,
        approvalKind: row.kind,
        label: row.title,
        subtitle: [row.kindLabel, row.remaining, row.creator, row.taskId].filter(Boolean).join(" · "),
        remaining: row.remaining,
        keywords: [row.taskId, row.approvalId, row.kind, row.kindLabel, row.creator],
      };
      entry.searchText = entryFields(entry);
      return entry;
    });
    const scored = rank(entries);
    if (scored.length > maxNeeds) limited = true;
    const items = scored.slice(0, maxNeeds).map(({ entry, score }) => ({ ...entry, score }));
    if (items.length) groups.push({ id: "needs", labelKey: "paletteGroupNeeds", items });
  }

  // Stage 16: empty-query attention order = Needs you → recent tasks → done
  // tasks → Actions → Navigation → Tabs/sections. Search queries keep the
  // established relevance/group order. Then apply the filter tab.
  const tabId = PALETTE_TABS.some((item) => item.id === tab) ? tab : "all";
  const orderIds = tokens.length
    ? ["actions", "navigation", "sections", "tasks", "needs"]
    : ["needs", "tasks", "actions", "navigation", "sections"];
  groups.sort((a, b) => orderIds.indexOf(a.id) - orderIds.indexOf(b.id));
  for (let i = groups.length - 1; i >= 0; i -= 1) {
    if (!paletteTabAllowsGroup(tabId, groups[i].id)) groups.splice(i, 1);
  }

  // Global hard cap (<=31). Every non-empty group gets a fair minimum so an
  // empty-query workspace still shows Needs, Tasks, Actions, Navigation and all
  // 13 Sections (4 tabs + 9 sub-targets); remaining budget tops up in order.
  const matchedTotal = groups.reduce((sum, group) => sum + group.items.length, 0);
  if (matchedTotal > maxResults) limited = true;
  const minimums = { actions: 6, navigation: 8, sections: 13, tasks: 2, needs: 2 };
  const allowed = {};
  for (const group of groups) {
    allowed[group.id] = Math.min(group.items.length, minimums[group.id] || 0);
  }
  let allocated = Object.values(allowed).reduce((sum, value) => sum + value, 0);
  if (allocated > maxResults) {
    // Defensive trim from the end if caps ever change.
    for (const id of ["needs", "tasks", "sections", "navigation", "actions"]) {
      while (allocated > maxResults && allowed[id] > 0) {
        allowed[id] -= 1;
        allocated -= 1;
      }
    }
  }
  let spare = Math.max(0, maxResults - allocated);
  for (const group of groups) {
    if (spare <= 0) break;
    const id = group.id;
    const room = group.items.length - (allowed[id] || 0);
    const add = Math.min(room, spare);
    if (add > 0) {
      allowed[id] = (allowed[id] || 0) + add;
      spare -= add;
    }
  }
  const cappedGroups = [];
  for (const group of groups) {
    const take = allowed[group.id] || 0;
    if (take <= 0) continue;
    const items = group.items.slice(0, take);
    if (items.length < group.items.length) limited = true;
    cappedGroups.push({ ...group, items });
  }
  // Re-index stable result ids after grouping/capping.
  let ordinal = 0;
  for (const group of cappedGroups) {
    for (const item of group.items) {
      ordinal += 1;
      item.resultId = `palette-item-${ordinal}`;
      item.ordinal = ordinal;
    }
  }
  return {
    query: String(query || ""),
    tokens,
    groups: cappedGroups,
    items: cappedGroups.flatMap((group) => group.items),
    total: matchedTotal,
    shown: cappedGroups.reduce((sum, group) => sum + group.items.length, 0),
    limited: limited || matchedTotal > cappedGroups.reduce((sum, group) => sum + group.items.length, 0),
    loadedCount: loadedTasks.length,
    loadedNeeds: loadedNeeds.length,
    hasWorkspace: Boolean(hasWorkspace),
    tab: tabId,
    empty: cappedGroups.length === 0,
  };
}

/** Freeze relative item/group order at open; new loaded items append only. */
export function applyPaletteFrozenOrder(model, frozenIds) {
  if (!model || !Array.isArray(frozenIds) || !frozenIds.length) return model;
  const rank = new Map(frozenIds.map((id, index) => [id, index]));
  const items = [...model.items].sort((a, b) => {
    const ra = rank.has(a.id) ? rank.get(a.id) : Infinity;
    const rb = rank.has(b.id) ? rank.get(b.id) : Infinity;
    if (ra !== rb) return ra - rb;
    return (a.ordinal || 0) - (b.ordinal || 0);
  });
  const byGroup = new Map();
  for (const item of items) {
    if (!byGroup.has(item.group)) {
      const src = (model.groups || []).find((group) => group.id === item.group) || { id: item.group, labelKey: "" };
      byGroup.set(item.group, { ...src, items: [] });
    }
    byGroup.get(item.group).items.push(item);
  }
  const groups = [...byGroup.values()];
  let ordinal = 0;
  for (const item of items) {
    ordinal += 1;
    item.resultId = `palette-item-${ordinal}`;
    item.ordinal = ordinal;
  }
  const shown = items.length;
  return { ...model, groups, items, shown, limited: Boolean(model.limited || shown < model.total) };
}

/**
 * Stage 16 approval-queue badge state from REAL overview/queue facts only.
 * ok/empty → numeric count; loading → unknown; unavailable (overview error/no
 * data) → no count; offline → no count (or stale last-known when data exists).
 * queueTotal exposes the raw server queue for the actionable-count gap audit.
 */
export function approvalQueueBadgeState({ overview = null, needsRows = [], loadingOverview = false, connection = "" } = {}) {
  const rows = Array.isArray(needsRows) ? needsRows.length : 0;
  const data = overview && overview.data ? overview.data : null;
  const queueTotal = data && Array.isArray(data.queue) ? data.queue.length : rows;
  const offline = String(connection || "") === "offline";
  const queueState = overviewQueueState({ overview, needsRows, loadingOverview });
  if (!data && offline) return { state: "offline", count: 0, queueTotal: 0, hasData: false };
  if (queueState === "loading") return { state: "loading", count: 0, queueTotal: 0, hasData: false };
  if (queueState === "unavailable") return { state: "unavailable", count: 0, queueTotal: 0, hasData: false };
  if (offline) return { state: "stale", count: rows, queueTotal, hasData: true };
  if (overview && overview.error) return { state: "stale", count: rows, queueTotal, hasData: true };
  return { state: rows ? "ok" : "empty", count: rows, queueTotal, hasData: true };
}

/**
 * Resolve the next key in the `g` prefix sequence.
 * Returns { prefix, view, handled, hint } where prefix is the pending "g"
 * state. Callers ignore keys in editable fields/IME/modals.
 */
export function shortcutSequenceStep(prefix, key, now, lastAt, timeoutMs = SHORTCUT_SEQUENCE_TIMEOUT_MS) {
  const current = now === undefined ? Date.now() : Number(now);
  const age = lastAt === undefined || lastAt === null ? Infinity : current - Number(lastAt);
  const pending = prefix === "g" && age <= timeoutMs;
  const rawKey = typeof key === "string" ? key : "";
  if (rawKey === "g" || rawKey === "G") {
    return { prefix: "g", lastAt: current, view: "", handled: true, hint: true };
  }
  if (pending) {
    const lower = rawKey.length === 1 ? rawKey.toLowerCase() : "";
    const view = G_SHORTCUT_MAP[lower] || "";
    if (view) {
      return { prefix: "", lastAt: current, view, handled: true, hint: false };
    }
    return { prefix: "", lastAt: current, view: "", handled: false, hint: false };
  }
  return { prefix: "", lastAt: current, view: "", handled: false, hint: false };
}

export function sectionNavItems(sectionDefs = WORKBENCH_SECTIONS) {
  return (Array.isArray(sectionDefs) ? sectionDefs : []).map((def) => ({
    target: def.target,
    labelKey: def.labelKey,
    headingId: def.headingId || "",
  }));
}

export function sectionByTarget(target, sectionDefs = WORKBENCH_SECTIONS) {
  return (sectionDefs || []).find((def) => def.target === target) || null;
}

/**
 * Determine the Needs-you view state from loaded overview facts only.
 * Normal empty is only valid after a successful overview load; an error with
 * no data (or no loaded overview at all) is the queue-unavailable state.
 */
export function overviewQueueState({ overview = null, needsRows = [], loadingOverview = false } = {}) {
  const rows = Array.isArray(needsRows) ? needsRows.length : 0;
  if (rows > 0) return "rows";
  const data = overview && overview.data ? overview.data : null;
  if (loadingOverview && !data) return "loading";
  if (overview && overview.error && !data) return "unavailable";
  if (data) return "empty";
  return "unavailable";
}

/* ------------------------------------------------------- Stage 5A review notes */

function cleanReviewBlock(value) {
  let text = value === null || value === undefined ? "" : String(value);
  text = text.replace(/\r\n?/g, "\n");
  // Strip C0 controls (except newline/tab) and DEL; text-first, textContent-only.
  text = text.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, "");
  text = text.replace(/[ \t]+$/gm, "").replace(/\n{3,}/g, "\n\n").replace(/^\s+|\s+$/g, "");
  return text;
}

/** Normalize note body: CRLF→LF, control chars stripped, bounded ≤500. */
export function normalizeReviewNoteText(raw) {
  const cleaned = cleanReviewBlock(raw);
  const tooLong = cleaned.length > REVIEW_NOTE_MAX_CHARS;
  const text = tooLong ? cleaned.slice(0, REVIEW_NOTE_MAX_CHARS) : cleaned;
  return { text, error: tooLong ? "TOO_LONG" : "", length: text.length, inputLength: cleaned.length };
}

/** Normalize one file/ref path: single line, no control chars, bounded 512. */
export function normalizeReviewRefPath(raw) {
  let path = raw === null || raw === undefined ? "" : String(raw);
  path = path.replace(/[\r\n\t]+/g, " ").replace(/[\u0000-\u001F\u007F]/g, " ").replace(/\s+/g, " ").trim();
  const truncated = path.length > REVIEW_NOTE_REF_MAX;
  if (truncated) path = path.slice(0, REVIEW_NOTE_REF_MAX);
  return { path, truncated };
}

/** Format a file ref `path` or `path:Lx` (line integer 1..999999). */
export function formatReviewFileRef(path, line) {
  const normalized = normalizeReviewRefPath(path);
  if (!normalized.path) return { ref: "", error: "REF_EMPTY", path: "", line: 0, truncated: false };
  const rawLine = line === null || line === undefined ? "" : String(line).trim();
  // Line refs always require an explicit line 1..999999; plain `path` refs are
  // added from the preview-file buttons.
  if (!rawLine || !/^\d{1,6}$/.test(rawLine)) {
    return { ref: "", error: "LINE_INVALID", path: normalized.path, line: 0, truncated: normalized.truncated };
  }
  const number = Number(rawLine);
  if (!Number.isInteger(number) || number < 1 || number > REVIEW_NOTE_LINE_MAX) {
    return { ref: "", error: "LINE_INVALID", path: normalized.path, line: 0, truncated: normalized.truncated };
  }
  const lineRef = `${normalized.path}:L${number}`;
  return { ref: lineRef, error: "", path: normalized.path, line: number, truncated: normalized.truncated };
}

/** Append one ref (dedupe, bounded to 12); returns {refs, added, error}. */
export function addReviewRef(refs, ref) {
  const list = (Array.isArray(refs) ? refs : []).map((entry) => normalizeReviewRefPath(entry).path).filter(Boolean);
  const clean = normalizeReviewRefPath(ref).path;
  if (!clean) return { refs: list, added: false, error: "REF_EMPTY" };
  if (list.includes(clean)) return { refs: list, added: false, error: "" };
  if (list.length >= REVIEW_NOTE_MAX_REFS) return { refs: list, added: false, error: "TOO_MANY_REFS" };
  return { refs: [...list, clean], added: true, error: "" };
}

export function removeReviewRef(refs, ref) {
  const target = normalizeReviewRefPath(ref).path;
  return (Array.isArray(refs) ? refs : []).filter((entry) => normalizeReviewRefPath(entry).path !== target);
}

/** Extract bounded, deduped file refs from preview files[].path. */
export function reviewFileRefs(files, maxFiles = REVIEW_NOTE_MAX_FILES) {
  const out = [];
  for (const file of Array.isArray(files) ? files : []) {
    const path = normalizeReviewRefPath(file && file.path).path;
    if (!path || out.includes(path)) continue;
    out.push(path);
    if (out.length >= maxFiles) break;
  }
  return out;
}

/** Compose the copyable/applyable note: body + references block. */
export function composeReviewNote({ text = "", refs = [], refsHeading = "References" } = {}) {
  const body = normalizeReviewNoteText(text).text;
  const list = (Array.isArray(refs) ? refs : [])
    .map((entry) => normalizeReviewRefPath(entry).path)
    .filter((entry, index, all) => entry && all.indexOf(entry) === index)
    .slice(0, REVIEW_NOTE_MAX_REFS);
  if (!body && !list.length) return "";
  const parts = [];
  if (body) parts.push(body);
  if (list.length) {
    const heading = normalizeReviewRefPath(refsHeading).path || "References";
    parts.push(`${heading}:\n${list.map((entry) => `- ${entry}`).join("\n")}`);
  }
  return parts.join("\n\n");
}

/** Flatten a multi-line note for single-line targets (e.g. the goal reason input). */
export function flattenReviewNote(note) {
  let text = cleanReviewBlock(note);
  if (!text) return "";
  text = text
    .replace(/:\s*\n-\s*/g, ": ")
    .replace(/\n-\s*/g, "; ")
    .replace(/\n+/g, " · ")
    .replace(/[ \t]{2,}/g, " ")
    .trim();
  return text;
}

/**
 * Append a note to an existing draft string (goal reason max 512, steer max
 * 4000). Keeps the base and clips the note deterministically with `…`; the
 * result never exceeds `max`. `singleLine` flattens newlines/bullets so the
 * P3 reason input (a single-line field) stays readable.
 */
export function appendReviewNote(base, note, { max = REVIEW_GOAL_REASON_MAX, singleLine = false } = {}) {
  const limit = Number.isFinite(Number(max)) && Number(max) > 0 ? Math.floor(Number(max)) : REVIEW_GOAL_REASON_MAX;
  let baseText = cleanReviewBlock(base).slice(0, limit);
  let noteText = cleanReviewBlock(note);
  if (singleLine) {
    baseText = flattenReviewNote(baseText).slice(0, limit);
    noteText = flattenReviewNote(noteText);
  }
  if (!noteText) return baseText;
  if (!baseText) {
    return noteText.length > limit ? `${noteText.slice(0, Math.max(0, limit - 1))}…` : noteText;
  }
  if (baseText.length >= limit) return baseText;
  const separator = singleLine ? " · " : baseText.endsWith("\n") ? "\n" : "\n\n";
  const room = limit - baseText.length - separator.length;
  if (room <= 0) return baseText.slice(0, limit);
  const clipped = noteText.length > room ? `${noteText.slice(0, Math.max(0, room - 1))}…` : noteText;
  return `${baseText}${separator}${clipped}`.slice(0, limit);
}

/** Deterministic decision preflight over server/governance facts only. */
export function buildDecisionPreflight(gov, raw = null, { now = Date.now() } = {}) {
  if (!gov || typeof gov !== "object") return null;
  const kind = typeof gov.kind === "string" ? gov.kind.toUpperCase() : "";
  const positiveChoice = positiveChoiceForKind(kind);
  const positiveLabelKey = positiveChoiceLabelKey(positiveChoice);
  const rawChoices = Array.isArray(raw && raw.choices) ? raw.choices.map((c) => String(c || "").toUpperCase()).filter(Boolean) : gov.choices || [];
  const positiveOffered = positiveChoice ? rawChoices.includes(positiveChoice) : false;
  const required = clampInt(gov.required, 1);
  const recorded = clampInt(gov.count, 0);
  const remaining = clampInt(gov.remaining, Math.max(0, required - recorded));
  const effectiveState = typeof gov.effectiveState === "string" && gov.effectiveState ? gov.effectiveState : "UNKNOWN";
  const rawState = typeof gov.state === "string" && gov.state ? gov.state : effectiveState;
  const selfApproval = gov.selfApproval === true;
  const alreadyDecided = gov.actorAlreadyDecided === true;
  const executable = gov.executable === true;
  const expired = effectiveState === "EXPIRED";
  const decided = effectiveState === "DECIDED";
  const noChoices = rawChoices.length === 0;
  let eligibility = "eligible";
  if (decided) eligibility = "decided";
  else if (expired) eligibility = "expired";
  else if (!executable) eligibility = "not_executable";
  else if (selfApproval) eligibility = "self_blocked";
  else if (alreadyDecided) eligibility = "already_decided";
  else if (noChoices) eligibility = "no_choices";
  else if (!gov.canDecide) eligibility = "not_eligible";
  const eligibilityKeys = {
    eligible: "preflightEligibilityEligible",
    self_blocked: "preflightEligibilitySelfBlocked",
    already_decided: "preflightEligibilityAlreadyDecided",
    expired: "preflightEligibilityExpired",
    not_executable: "preflightEligibilityNotExecutable",
    decided: "preflightEligibilityDecided",
    no_choices: "preflightEligibilityNoChoices",
    not_eligible: "preflightEligibilityNotEligible",
  };
  const eligibilityKey = eligibilityKeys[eligibility] || "preflightEligibilityNotEligible";
  const decidable = Boolean(
    gov.canDecide === true &&
      !selfApproval &&
      !alreadyDecided &&
      !expired &&
      !decided &&
      executable &&
      !noChoices &&
      effectiveState === "PENDING"
  );
  const items = [
    { id: "state", key: "preflightState", params: { state: effectiveState, raw: rawState } },
    { id: "quorum", key: "preflightQuorum", params: { required: String(required), recorded: String(recorded), remaining: String(remaining) } },
  ];
  if (decidable) {
    if (positiveChoice) {
      items.push({
        id: "positive",
        key: positiveOffered ? "preflightPositive" : "preflightPositiveNotOffered",
        params: { choice: positiveChoice, kind: kind || "UNKNOWN" },
      });
    } else {
      items.push({ id: "positive", key: "preflightUnknownKind", params: { kind: kind || "UNKNOWN" } });
    }
    items.push({ id: "veto", key: "preflightVeto", params: { required: String(required), recorded: String(recorded) } });
  } else {
    // Not decidable: no positive-choice/veto lines; explain why instead.
    items.push({ id: "no-decision", key: "preflightNoDecision", params: { reason: "" } });
  }
  items.push({ id: "eligibility", key: "preflightEligibility", params: { eligibility } });
  if (selfApproval) items.push({ id: "self", key: "preflightSelf", params: {} });
  if (alreadyDecided) items.push({ id: "already", key: "preflightAlready", params: {} });
  if (expired) items.push({ id: "expired", key: "preflightExpired", params: {} });
  if (!executable && !expired && !decided) items.push({ id: "non-executable", key: "preflightNonExecutable", params: { state: effectiveState } });
  if (decided) items.push({ id: "decided", key: "preflightDecided", params: {} });
  if (noChoices) items.push({ id: "no-choices", key: "preflightNoChoices", params: {} });
  const boundDigest = typeof gov.boundDigest === "string" ? gov.boundDigest : "";
  items.push({ id: "bound-digest", key: "preflightBoundDigest", params: { digest: boundDigest || "—" } });
  items.push({ id: "revalidate", key: "preflightRevalidate", params: {} });
  return {
    kind,
    decidable,
    effectiveState,
    rawState,
    positiveChoice,
    positiveLabelKey,
    positiveOffered,
    required,
    recorded,
    remaining,
    veto: true,
    eligibility,
    eligibilityKey,
    selfApproval,
    alreadyDecided,
    executable,
    expired,
    decided,
    noChoices,
    boundDigest,
    items,
    advisoryKey: "preflightAdvisory",
    now: Number(now) || 0,
  };
}
