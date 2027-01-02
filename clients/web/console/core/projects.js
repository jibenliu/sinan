/*
 * Pure normalizers for the generic project switcher and Host project chooser.
 * No DOM, network or storage access: shell code passes validated server data
 * through these functions before rendering textContent.
 */

export const PROJECT_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const MAX_TEXT = 240;

function isObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function boundedText(value, limit = MAX_TEXT) {
  if (typeof value !== "string") return "";
  const text = value.replace(/[\u0000-\u001f\u007f]/g, " ").trim();
  return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
}

function boundedInt(value, fallback = 0) {
  return Number.isInteger(value) && value >= 0 ? value : fallback;
}

function receipt(value) {
  return typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
}

function single(items, value) {
  return Array.isArray(items) && items.length === 1 && items[0] === value;
}

export function normalizeProject(raw) {
  if (!isObject(raw)) return null;
  const projectId = boundedText(raw.projectId, 128);
  if (!PROJECT_ID_PATTERN.test(projectId)) return null;
  const kind = ["git", "folder", "unknown"].includes(raw.kind) ? raw.kind : "unknown";
  return {
    projectId,
    displayName: boundedText(raw.displayName, 80) || projectId,
    kind,
    registered: raw.registered === true,
    sourceLabel: boundedText(raw.sourceLabel, 80),
    hostId: boundedText(raw.hostId, 64),
    hostLabel: boundedText(raw.hostLabel, 64),
    workerNodeId: boundedText(raw.workerNodeId, 128) || null,
    workerOnline: raw.workerOnline === true,
    nodeCount: boundedInt(raw.nodeCount, 0),
    onlineNodeCount: boundedInt(raw.onlineNodeCount, 0),
    updatedAt: boundedText(raw.updatedAt, 64),
  };
}

export function normalizeProjectList(raw) {
  const items = isObject(raw) && Array.isArray(raw.projects) ? raw.projects : [];
  const seen = new Set();
  const projects = [];
  for (const item of items) {
    const normalized = normalizeProject(item);
    if (!normalized || seen.has(normalized.projectId)) continue;
    seen.add(normalized.projectId);
    projects.push(normalized);
  }
  return projects;
}

function normalizeOutputSettings(raw) {
  if (!isObject(raw)) return null;
  const applyToSource = raw.applyToSource === true;
  const directory = typeof raw.directory === "string" ? boundedText(raw.directory, 1024) : "";
  const effectiveDirectory = boundedText(raw.effectiveDirectory, 1024);
  const defaultDirectory = boundedText(raw.defaultDirectory, 1024);
  if (!effectiveDirectory || !defaultDirectory) return null;
  return {
    applyToSource,
    directory: directory || null,
    effectiveDirectory,
    defaultDirectory,
  };
}

function normalizeTestSetup(raw) {
  if (!isObject(raw) || !Array.isArray(raw.command)) return null;
  const command = raw.command.filter((item) => typeof item === "string" && item.trim()).slice(0, 64);
  const commandText = boundedText(raw.commandText, 1024);
  const timeoutSeconds = Number.isInteger(raw.timeoutSeconds) ? raw.timeoutSeconds : 300;
  if (!command.length || !commandText || timeoutSeconds < 1 || timeoutSeconds > 600) return null;
  return { command, commandText, timeoutSeconds };
}

// Only attach local capabilities to the matching visible registration.
// Coordinator-facing fields never carry Host paths; the output settings are
// included only when the local Host bridge explicitly authorizes the match.
export function withRefreshAccess(projects, host, raw) {
  if (!host.canListProjects || !host.hostId || !Array.isArray(raw?.projects)) return projects;
  const local = new Map(raw.projects.filter(isObject).map((item) => [item.projectId, item]));
  return projects.map((project) => {
    const item = local.get(project.projectId);
    const localMatch = project.registered && project.hostId === host.hostId &&
      Boolean(project.workerNodeId) && item?.worker?.nodeId === project.workerNodeId;
    const canRefreshCode = project.registered && project.hostId === host.hostId && Boolean(project.workerNodeId) &&
      item?.canRefreshCode === true && item.worker?.nodeId === project.workerNodeId;
    const outputSettings = localMatch ? normalizeOutputSettings(item?.outputSettings) : null;
    const testSetup = localMatch ? normalizeTestSetup(item?.testSetup) : null;
    const resetKind = localMatch && ["remove-tests", "use-workspace"].includes(item?.profileResetKind)
      ? item.profileResetKind
      : null;
    return {
      ...project,
      canRefreshCode,
      hasBuiltInChecks: localMatch && item?.profileSummary?.hasTestRunnerConfig === true,
      canConfigureOutput: Boolean(outputSettings),
      outputSettings,
      canConfigureTestSetup: localMatch && item?.canConfigureTestSetup === true,
      testSetup,
      profileResetKind: resetKind,
      canResetProfile: localMatch && item?.canResetProfile === true && resetKind !== null,
    };
  });
}

export function normalizeHostCapabilities(raw) {
  const source = isObject(raw) ? raw : {};
  const available = source.available === true;
  return {
    available,
    canListProjects: available && source.canListProjects === true,
    canAddProject: available && source.canAddProject === true,
    canBrowseDirectories: available && source.canBrowseDirectories === true,
    hostId: boundedText(source.hostId, 64),
    hostLabel: boundedText(source.hostLabel, 64),
    reason: boundedText(source.reason, 80),
  };
}

export function normalizeDirectoryListing(raw) {
  const source = isObject(raw) ? raw : {};
  const path = boundedText(source.path, 1024);
  const entries = [];
  if (Array.isArray(source.entries)) {
    for (const item of source.entries.slice(0, 500)) {
      if (!isObject(item)) continue;
      const name = boundedText(item.name, 255);
      const entryPath = boundedText(item.path, 1024);
      if (!name || !entryPath) continue;
      entries.push({
        name,
        path: entryPath,
        isGitRoot: item.isGitRoot === true,
      });
    }
  }
  return {
    path,
    parent: boundedText(source.parent, 1024) || null,
    home: boundedText(source.home, 1024),
    entries,
    truncated: source.truncated === true,
  };
}

function normalizeProfileCandidate(raw) {
  if (!isObject(raw)) return null;
  const path = boundedText(raw.path, 1024);
  if (!path) return null;
  const error = isObject(raw.error)
    ? {
        code: boundedText(raw.error.code, 64),
        message: boundedText(raw.error.message, 240),
      }
    : null;
  const catalog = Array.isArray(raw.acceptanceCatalog)
    ? raw.acceptanceCatalog.slice(0, 32).map((item) => ({
        acceptanceId: boundedText(isObject(item) ? item.acceptanceId : "", 64),
        assertionCount: boundedInt(isObject(item) ? item.assertionCount : 0, 0),
      })).filter((item) => item.acceptanceId)
    : [];
  return {
    path,
    relativePath: boundedText(raw.relativePath, 512) || null,
    explicit: raw.explicit === true,
    valid: raw.valid === true && error === null,
    error,
    projectId: boundedText(raw.projectId, 64) || null,
    assertionPackCount: boundedInt(raw.assertionPackCount, 0),
    assertionCount: boundedInt(raw.assertionCount, 0),
    acceptanceCatalog: catalog,
    defaultMode: boundedText(raw.defaultMode, 32),
    allowedModes: Array.isArray(raw.allowedModes)
      ? raw.allowedModes.filter((mode) => ["auto", "isolated_copy", "git_worktree"].includes(mode))
      : [],
    hasTestRunner: raw.hasTestRunner === true,
  };
}

function normalizeDraft(raw, path, requestedRevision) {
  if (!isObject(raw) || !receipt(raw.revision) || !path || path !== boundedText(path, 1024)) return null;
  if (raw.kind !== undefined && raw.kind !== "analysis") return null;
  const { profile, pack } = raw;
  const workspace = profile?.workspace;
  const output = "docs/analysis.md";
  const checks = pack?.assertions;
  if (profile?.source !== path || profile.schemaVersion !== "1" || profile.testRunnerConfig ||
      !single(profile.assertionPacks, "checks.json") || workspace?.defaultMode !== "isolated_copy" ||
      !single(workspace.allowedModes, "isolated_copy") || pack?.acceptanceId !== "ANALYSISDOC" ||
      !Array.isArray(checks) || checks.length !== 4 ||
      !["file_exists", "material_citations", "markdown_sections"].every(
        (kind) => checks.some((item) => item?.kind === kind && item.path === output)
      ) || !checks.some((item) => item?.kind === "path_scope" && single(item.expected, output))) return null;
  const sections = checks.find((item) => item.kind === "markdown_sections").expected;
  if (!Array.isArray(sections) || !sections.length || sections.length > 64 ||
      !sections.every((s) => s && s === boundedText(s, 120))) return null;
  return {
    kind: "analysis",
    revision: raw.revision,
    output,
    sections,
    appliedToSource: profile.outputPolicy?.applyToSource === true,
    // A preview alone must never enable Add, even with a stray receipt.
    validationId: requestedRevision === raw.revision && receipt(raw.validationId) ? raw.validationId : "",
  };
}

function normalizeWorkspaceDraft(raw, path, requestedRevision) {
  if (!isObject(raw) || raw.kind !== "workspace" || !receipt(raw.revision) ||
      !path || path !== boundedText(path, 1024)) return null;
  const { profile, pack } = raw;
  const workspace = profile?.workspace;
  const checks = pack?.assertions;
  const output = "docs/analysis.md";
  if (profile?.source !== path || profile.schemaVersion !== "1" || profile.testRunnerConfig ||
      !single(profile.assertionPacks, "checks.json") || workspace?.defaultMode !== "isolated_copy" ||
      !single(workspace.allowedModes, "isolated_copy") ||
      profile.outputPolicy?.applyToSource !== true || pack?.acceptanceId !== "AGENTWORK" ||
      !Array.isArray(checks) || checks.length !== 5) return null;
  const agent = checks.filter((item) => item?.assertionId === "AGENTWORK");
  const analysis = checks.filter((item) => item?.assertionId === "ANALYSISDOC" ||
    (typeof item?.assertionId === "string" && item.assertionId.startsWith("ANALYSISDOC-")));
  if (agent.length !== 1 || analysis.length !== 4 ||
      agent[0].kind !== "workspace_rev" || agent[0].expected !== "W1" ||
      !["file_exists", "material_citations", "markdown_sections"].every(
        (kind) => analysis.some((item) => item.kind === kind && item.path === output)
      ) || !analysis.some((item) => item.kind === "path_scope" && single(item.expected, output))) return null;
  const sections = analysis.find((item) => item.kind === "markdown_sections").expected;
  if (!Array.isArray(sections) || !sections.length || sections.length > 64 ||
      !sections.every((s) => s && s === boundedText(s, 120))) return null;
  return {
    kind: "workspace",
    revision: raw.revision,
    output,
    sections,
    appliedToSource: true,
    validationId: requestedRevision === raw.revision && receipt(raw.validationId) ? raw.validationId : "",
  };
}

const CODE_COMMANDS = new Map([
  ["unittest", "python -m unittest discover -s tests"],
  ["pytest", "python -m pytest tests"],
  ["node-test", "node --test tests/*.test.{js,cjs,mjs}"],
]);
const MAX_ADAPTERS = 8;
const MAX_MODULES = 8;
const MAX_SELECTION = 4;
const MODULE_EXCLUSIONS = new Set([
  "src", "tests", "build", "dist", "target", "out", "vendor", "node_modules", "venv", "__pycache__", "coverage",
]);
const ADAPTER_FIELDS = ["isolation", "label", "marker", "report", "exampleFunction", "exampleIntegerRange"];
const PROPOSAL_FIELDS = [
  "engine", "revision", "command", "cwd", "timeoutSeconds", "testFileCount", "status", "reasonCode", ...ADAPTER_FIELDS,
];
const CODE_BLOCKS = new Set([
  "SOURCE_MISSING", "TESTS_MISSING", "RUNTIME_UNAVAILABLE", "UNSAFE_TREE", "TOO_LARGE",
  "READ_ONLY", "TEST_SETUP_REQUIRED",
]);

function count(value) {
  return Number.isSafeInteger(value) && value >= 0;
}

function counts(result) {
  if (!isObject(result)) return null;
  const { status, passed, failed, skipped, reasonCode } = result;
  if (!["passed", "failed", "unknown"].includes(status) || ![passed, failed, skipped].every(count) ||
      typeof reasonCode !== "string" || !/^[A-Z][A-Z0-9_]{0,63}$/.test(reasonCode)) return null;
  if (status === "passed") {
    if (reasonCode !== "MATCH" || !passed || failed || skipped) return null;
  } else if (reasonCode === "MATCH") return null;
  return { status, passed, failed, skipped, reasonCode };
}

function overlaps(left, right) {
  const a = left.toLowerCase();
  const b = right.toLowerCase();
  return a.startsWith(b) || b.startsWith(a);
}

export function canIncludeModule(selected, draft) {
  if (selected.length >= MAX_SELECTION || draft?.status !== "ready" || !CODE_COMMANDS.has(draft.engine)) return false;
  const paths = (item) => [item.writePaths[0], item.testPaths[0]];
  return !selected.some((item) => paths(item).some((a) => paths(draft).some((b) => overlaps(a, b))));
}

function sameProposal(draft, requested) {
  return draft?.status === "ready" && PROPOSAL_FIELDS.every((key) => key === "exampleIntegerRange"
    ? JSON.stringify(requested?.[key]) === JSON.stringify(draft[key])
    : requested?.[key] === draft[key]) &&
    single(requested.writePaths, draft.writePaths[0]) && single(requested.testPaths, draft.testPaths[0]);
}

// A receipt is valid only for the precise, ordered selection that was run.
// Never use results from a scan, another module, or a changed test plan.
function bindResult(drafts, request, result, previousCount = 0) {
  const related = request.related ?? [];
  if (!Array.isArray(related) || related.length >= MAX_SELECTION) return;
  const selected = [];
  for (const requested of [request.draft, ...related]) {
    const draft = drafts.find((item) => sameProposal(item, requested));
    if (!draft || (selected.length && !canIncludeModule(selected, draft))) return;
    selected.push(draft);
  }
  const summary = counts(result?.validation);
  if (!summary) return;
  const success = summary.status === "passed";
  if (success ? !receipt(result.validationId) || summary.passed < previousCount : result.validationId != null) return;
  const { modules, changes } = result.validation;
  if (modules !== undefined || (success && selected.length > 1)) {
    if (!Array.isArray(modules) || modules.length > selected.length || (success && modules.length !== selected.length)) return;
    summary.modules = [];
    for (const [i, item] of modules.entries()) {
      const module = counts(item);
      if (!module || item.source !== selected[i].writePaths[0] || (success && module.status !== "passed")) return;
      summary.modules.push({ ...module, source: item.source });
    }
    if (success && summary.modules.reduce((sum, item) => sum + item.passed, 0) !== summary.passed) return;
  }
  if (previousCount && changes !== undefined) {
    if (!isObject(changes)) return;
    const { added, removed, changedModules } = changes;
    if (![added, removed, changedModules].every(count) ||
        (success && (removed || summary.passed !== previousCount + added))) return;
    summary.changes = { added, removed, changedModules };
  }
  selected[0].validation = summary;
  if (success) selected[0].validationId = result.validationId;
}

function setupPath(path, directory = false) {
  if (typeof path !== "string" || path.length > 120 || path.endsWith("/") !== directory) return false;
  return (directory ? path.slice(0, -1) : path).split("/").every((part) => /^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$/.test(part));
}

function moduleDirectory(cwd) {
  // The longer of the two derived paths must fit the Host's directory limit.
  return typeof cwd === "string" && setupPath(cwd + "/tests/", true) &&
    !cwd.toLowerCase().split("/").some((part) => MODULE_EXCLUSIONS.has(part));
}

function adapterDetails(item) {
  const { engine, command, label, marker, isolation, report, exampleFunction, writePaths, testPaths } = item;
  const range = item.exampleIntegerRange;
  if (range !== undefined && (!exampleFunction || !Array.isArray(range) || range.length !== 2 ||
      !range.every(Number.isSafeInteger) || range[0] > range[1])) return null;
  if (typeof engine !== "string" || !/^local-[a-z][a-z0-9-]{0,31}$/.test(engine) ||
      command !== "Host adapter" || isolation !== "operator" || !["json", "junit"].includes(report) ||
      typeof label !== "string" || !/^[^\p{Cc}\p{Cf}\u2028\u2029]{1,64}$/u.test(label) || !label.trim() ||
      (exampleFunction !== undefined &&
        (typeof exampleFunction !== "string" || !/^[A-Za-z_][A-Za-z0-9_]{0,47}$/.test(exampleFunction))) ||
      !setupPath(marker) || ![writePaths, testPaths].every((paths) =>
        Array.isArray(paths) && paths.length === 1 && setupPath(paths[0], true))) return null;
  const write = writePaths[0].toLowerCase();
  const tests = testPaths[0].toLowerCase();
  if (write.startsWith(tests) || tests.startsWith(write)) return null;
  return { label, marker, isolation, report, ...(exampleFunction ? { exampleFunction } : {}),
    ...(range ? { exampleIntegerRange: [...range] } : {}) };
}

function normalizeCodeDrafts(items) {
  if (!Array.isArray(items) || items.length > CODE_COMMANDS.size * (MAX_MODULES + 1) + MAX_ADAPTERS) return [];
  const drafts = [];
  const modules = new Set();
  let adapterCount = 0;
  for (const item of items) {
    if (!isObject(item)) return [];
    const { engine, revision, command, cwd, writePaths, testPaths, timeoutSeconds,
      testFileCount, status, reasonCode } = item;
    let adapter = null;
    if (CODE_COMMANDS.has(engine)) {
      if (cwd !== ".") {
        if (!moduleDirectory(cwd)) return [];
        modules.add(cwd);
        if (modules.size > MAX_MODULES) return [];
      }
      const prefix = cwd === "." ? "" : cwd + "/";
      if (command !== CODE_COMMANDS.get(engine) || !single(writePaths, prefix + "src/") ||
          !single(testPaths, prefix + "tests/") || ADAPTER_FIELDS.some((key) => item[key] !== undefined)) return [];
    } else {
      adapter = adapterDetails(item);
      if (cwd !== "." || !adapter || ++adapterCount > MAX_ADAPTERS) return [];
    }
    if (timeoutSeconds !== 30 || !count(testFileCount) ||
        drafts.some((d) => (d.engine === engine && d.cwd === cwd) || (revision && d.revision === revision))) return [];
    if (status === "ready") {
      if (reasonCode !== null || !receipt(revision) || !testFileCount) return [];
    } else if (status !== "blocked" || !CODE_BLOCKS.has(reasonCode) ||
               (revision !== null && !receipt(revision))) return [];

    drafts.push({
      engine, revision, command, cwd, writePaths: [...writePaths], testPaths: [...testPaths],
      timeoutSeconds, testFileCount, status, reasonCode, validation: null, validationId: "", ...adapter,
    });
  }
  return drafts;
}

export function normalizeProjectPreview(raw, requestedRevision = "", codeRequest = null) {
  const source = isObject(raw) ? raw : {};
  const git = isObject(source.git) ? source.git : {};
  const errors = [];
  if (Array.isArray(source.blockingErrors)) {
    for (const item of source.blockingErrors) {
      if (!isObject(item)) continue;
      const code = boundedText(item.code, 64);
      if (!code) continue;
      const details = isObject(item.details) ? item.details : {};
      errors.push({
        code,
        message: boundedText(item.message, 240),
        projectId: boundedText(details.projectId, 128) || null,
      });
    }
  }
  const warnings = [];
  if (Array.isArray(source.warnings)) {
    for (const item of source.warnings) {
      if (!isObject(item) || typeof item.message !== "string") continue;
      warnings.push({
        code: boundedText(item.code, 64),
        message: boundedText(item.message, 240),
        repositories: Array.isArray(item.repositories)
          ? item.repositories.filter((repo) => typeof repo === "string").slice(0, 16)
          : [],
      });
    }
  }
  const candidates = Array.isArray(source.profileCandidates)
    ? source.profileCandidates.map(normalizeProfileCandidate).filter(Boolean)
    : [];
  const kind = ["git", "folder"].includes(source.kind) ? source.kind : "folder";
  const canDraft = source.canAdd === false && Array.isArray(source.blockingErrors) &&
    !source.blockingErrors.length && Array.isArray(source.profileCandidates) && !source.profileCandidates.length;
  const codeDrafts = canDraft && ["folder", "git"].includes(source.kind) && source.path &&
    source.path === boundedText(source.path, 1024) ? normalizeCodeDrafts(source.codeDrafts) : [];
  if (codeDrafts.length && codeRequest?.path === source.path && codeRequest.kind === source.kind) {
    const result = source.codeDrafts.find((item) => item.revision === codeRequest.draft?.revision);
    bindResult(codeDrafts, codeRequest, result);
  }
  const draftRevision = codeRequest ? "" : requestedRevision;
  return {
    path: boundedText(source.path, 1024),
    displayName: boundedText(source.displayName, 80),
    sourceLabel: boundedText(source.sourceLabel, 80),
    kind,
    requiresFolderMode: source.requiresFolderMode === true,
    git: {
      root: boundedText(git.root, 1024) || null,
      remoteIdentity: boundedText(git.remoteIdentity, 240) || null,
      dirty: git.dirty === true,
      atRoot: git.atRoot === true,
      insideRepository: git.insideRepository === true,
    },
    nestedGitRepos: Array.isArray(source.nestedGitRepos)
      ? source.nestedGitRepos.filter((name) => typeof name === "string").slice(0, 16)
      : [],
    blockingErrors: errors,
    profileCandidates: candidates,
    profileDraft: canDraft
      ? normalizeDraft(source.profileDraft, source.path, draftRevision)
      : null,
    workspaceDraft: canDraft
      ? normalizeWorkspaceDraft(source.workspaceDraft, source.path, draftRevision)
      : null,
    codeDrafts,
    codeDraftsInvalid: canDraft && source.codeDrafts !== undefined &&
      (!Array.isArray(source.codeDrafts) || source.codeDrafts.length !== codeDrafts.length),
    suggestedChecks: Array.isArray(source.suggestedChecks)
      ? source.suggestedChecks.filter(isObject).slice(0, 11).map((item) => ({
          marker: boundedText(item.marker, 120), kind: boundedText(item.kind, 32),
        })).filter((item) => item.marker && item.kind)
      : [],
    canAdd: source.canAdd === true && errors.length === 0,
    warnings,
  };
}

export function normalizeProjectRefresh(raw, projectId, request = null) {
  if (!isObject(raw) || typeof projectId !== "string" || raw.projectId !== projectId || !PROJECT_ID_PATTERN.test(projectId) ||
      raw.applied === true || !count(raw.previousCount)) return null;
  const { activeSources, activeEngines, previousCount } = raw;
  const needsCode = raw.needsCode === true;
  if (needsCode ? (previousCount !== 0 || !Array.isArray(activeSources) || activeSources.length) : !previousCount) return null;
  if (!Array.isArray(activeSources) || activeSources.length > MAX_SELECTION ||
      (!needsCode && !activeSources.length) ||
      !activeSources.every((path) => setupPath(path, true)) ||
      (activeEngines !== undefined && (!Array.isArray(activeEngines) || activeEngines.length !== activeSources.length))) {
    return null;
  }
  const codeDrafts = normalizeCodeDrafts(raw.codeDrafts);
  if (!Array.isArray(raw.codeDrafts) || raw.codeDrafts.length !== codeDrafts.length) return null;
  // Keep the primary and every previously enabled module. Older responses
  // without engine names are usable only when each source is unambiguous.
  const active = [];
  for (const [index, source] of activeSources.entries()) {
    const matches = codeDrafts.filter((item) => item.writePaths[0] === source &&
      (!activeEngines || item.engine === activeEngines[index]));
    if (matches.length !== 1 || matches[0].status !== "ready" ||
        (index && !canIncludeModule(active, matches[0]))) break;
    active.push(matches[0]);
  }
  const available = active.length === activeSources.length;
  if (request) {
    if (!Array.isArray(request.related ?? [])) return null;
    const selected = [request.draft, ...(request.related ?? [])];
    if (!available || request.previousCount !== previousCount || request.activeCount !== active.length ||
        !active.every((item, i) => sameProposal(item, selected[i]))) return null;
    bindResult(codeDrafts, request, raw, previousCount);
  }
  return {
    activeSources: [...activeSources], previousCount, active: available ? active : [],
    needsCode,
    changedSources: activeSources.filter((p) => Array.isArray(raw.changedSources) && raw.changedSources.includes(p)),
    codeDrafts, suggestedChecks: [],
  };
}

export function confirmedRefresh(raw, projectId, previousCount, selection) {
  return raw?.applied === true && raw.projectId === projectId && raw.previousCount === previousCount &&
    Array.isArray(raw.activeSources) && raw.activeSources.length === selection.length &&
    selection.every((draft, i) => raw.activeSources[i] === draft.writePaths[0]) &&
    (raw.activeEngines === undefined || (Array.isArray(raw.activeEngines) && raw.activeEngines.length === selection.length &&
      selection.every((draft, i) => raw.activeEngines[i] === draft.engine)));
}

export function projectKindLabelKey(kind) {
  if (kind === "git") return "projectKindGit";
  if (kind === "folder") return "projectKindFolder";
  return "projectKindUnknown";
}

export function projectNodeStatus(project) {
  if (!project) return { key: "projectStatusOffline", tone: "offline" };
  if (project.workerOnline || project.onlineNodeCount > 0) {
    return { key: "projectStatusOnline", tone: "online" };
  }
  return { key: "projectStatusOffline", tone: "offline" };
}
