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

export function normalizeProjectPreview(raw) {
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
    canAdd: source.canAdd === true && errors.length === 0,
    warnings,
  };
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
