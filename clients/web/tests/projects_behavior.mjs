/*
 * Generic project switcher normalizers: untrusted Host/coordinator payloads
 * are bounded, malformed items are dropped, and no host path field leaks
 * through the coordinator-facing model. Also exercise the local Host modal.
 */
import assert from "node:assert/strict";
import { createProjectManager } from "../console/shell/projects.js";
import { createProjectModal } from "../console/shell/projects/modal.js";
import { useLocale } from "../console/shell/language.js";

import {
  canIncludeModule,
  confirmedRefresh,
  normalizeDirectoryListing,
  normalizeHostCapabilities,
  normalizeProjectList,
  normalizeProjectPreview,
  normalizeProjectRefresh,
  projectKindLabelKey,
  projectNodeStatus,
  withRefreshAccess,
} from "../console/core/projects.js";

const projects = normalizeProjectList({
  projects: [
    {
      projectId: "P9",
      displayName: "Demo page",
      kind: "folder",
      registered: true,
      sourceLabel: "repo",
      hostLabel: "local",
      workerOnline: true,
      nodeCount: 1,
      onlineNodeCount: 1,
      path: "/should/not/survive",
      sourcePath: "/also/not",
    },
    { projectId: "../bad", displayName: "bad" },
    { projectId: "P9", displayName: "duplicate" },
    { projectId: "P10", displayName: "", kind: "weird", nodeCount: -2 },
  ],
});
assert.equal(projects.length, 2);
assert.deepEqual(projects.map((item) => item.projectId), ["P9", "P10"]);
assert.equal(projects[0].displayName, "Demo page");
assert.equal(projects[0].onlineNodeCount, 1);
assert.equal("path" in projects[0], false);
assert.equal("sourcePath" in projects[0], false);
assert.equal(projects[1].displayName, "P10");
assert.equal(projects[1].kind, "unknown");
assert.equal(projects[1].nodeCount, 0);

const caps = normalizeHostCapabilities({
  available: true,
  canListProjects: true,
  canAddProject: true,
  canBrowseDirectories: true,
  hostId: "host-a",
  hostLabel: "Workstation",
  token: "never",
});
assert.deepEqual(
  {
    available: caps.available,
    canAdd: caps.canAddProject,
    canBrowse: caps.canBrowseDirectories,
    hostLabel: caps.hostLabel,
  },
  {
    available: true,
    canAdd: true,
    canBrowse: true,
    hostLabel: "Workstation",
  }
);
assert.equal("token" in caps, false);
const disabled = normalizeHostCapabilities({ available: false, reason: "trusted_identity_mode" });
assert.equal(disabled.available, false);
assert.equal(disabled.canAddProject, false);
assert.equal(disabled.reason, "trusted_identity_mode");

const listing = normalizeDirectoryListing({
  path: "/home/user",
  parent: "/home",
  home: "/home/user",
  entries: [
    { name: "repo", path: "/home/user/repo", isGitRoot: true, hidden: true },
    { name: "", path: "/bad" },
    { name: "notes", path: "/home/user/notes" },
  ],
});
assert.equal(listing.path, "/home/user");
assert.equal(listing.parent, "/home");
assert.deepEqual(listing.entries.map((entry) => entry.name), ["repo", "notes"]);
assert.equal(listing.entries[0].isGitRoot, true);
assert.equal(listing.entries[1].isGitRoot, false);

const preview = normalizeProjectPreview({
  path: "/home/user/repo",
  displayName: "repo",
  sourceLabel: "repo",
  kind: "folder",
  requiresFolderMode: true,
  git: { root: "/home/user", remoteIdentity: "git@example.com:team/repo.git", dirty: true },
  blockingErrors: [
    { code: "PROJECT_PATH_ALREADY_REGISTERED", message: "already registered", details: { projectId: "P8" } },
    { code: "", message: "drop" },
  ],
  warnings: [
    { code: "FOLDER_CONTAINS_GIT_REPOS", message: "nested", repositories: ["a", "b", 7] },
    { code: "GIT_DIRTY", message: "dirty" },
  ],
  profileCandidates: [
    {
      path: "/home/user/repo/project-profile.json",
      relativePath: "project-profile.json",
      valid: true,
      projectId: "P9",
      assertionPackCount: 1,
      assertionCount: 2,
      acceptanceCatalog: [{ acceptanceId: "AC01", assertionCount: 2 }, { acceptanceId: "" }],
      allowedModes: ["isolated_copy", "bogus"],
      defaultMode: "auto",
    },
    {
      path: "/home/user/repo/broken.json",
      relativePath: "broken.json",
      valid: false,
      error: { code: "PROFILE_INVALID", message: "no packs" },
    },
  ],
  canAdd: true,
  unrelatedPathField: "/secret",
});
assert.equal(preview.requiresFolderMode, true);
assert.equal(preview.git.remoteIdentity, "git@example.com:team/repo.git");
assert.equal(preview.blockingErrors.length, 1);
assert.equal(preview.blockingErrors[0].projectId, "P8");
assert.equal(preview.canAdd, false, "blocking errors always disable add");
assert.deepEqual(preview.warnings[0].repositories, ["a", "b"]);
assert.equal(preview.profileCandidates[0].acceptanceCatalog.length, 1);
assert.deepEqual(preview.profileCandidates[0].allowedModes, ["isolated_copy"]);
assert.equal(preview.profileCandidates[1].valid, false);
assert.equal(preview.profileCandidates[1].error.code, "PROFILE_INVALID");
assert.equal("unrelatedPathField" in preview, false);
assert.equal(JSON.stringify(preview).includes("/secret"), false);

assert.equal(projectKindLabelKey("git"), "projectKindGit");
assert.equal(projectKindLabelKey("folder"), "projectKindFolder");
assert.equal(projectKindLabelKey("unknown"), "projectKindUnknown");
assert.equal(projectNodeStatus({ workerOnline: true }).tone, "online");
assert.equal(projectNodeStatus({ onlineNodeCount: 0, workerOnline: false }).tone, "offline");

const outputProjects = withRefreshAccess(
  [{
    projectId: "P9", registered: true, hostId: "host-a", workerNodeId: "worker",
    kind: "folder", displayName: "Demo", sourceLabel: "repo", workerOnline: true,
    nodeCount: 1, onlineNodeCount: 1,
  }],
  { canListProjects: true, hostId: "host-a" },
  { projects: [{
    projectId: "P9", worker: { nodeId: "worker" },
    outputSettings: {
      applyToSource: true, directory: null,
      effectiveDirectory: "/data/output", defaultDirectory: "/data/output",
    },
  }] },
);
assert.equal(outputProjects[0].canConfigureOutput, true);
assert.deepEqual(outputProjects[0].outputSettings, {
  applyToSource: true, directory: null,
  effectiveDirectory: "/data/output", defaultDirectory: "/data/output",
});
const foreignOutput = withRefreshAccess(outputProjects, { canListProjects: true, hostId: "host-b" }, { projects: [] });
assert.equal(foreignOutput[0].canConfigureOutput, false);
assert.equal(foreignOutput[0].outputSettings, null);

const testSetupProjects = withRefreshAccess(
  [{
    projectId: "P9", registered: true, hostId: "host-a", workerNodeId: "worker",
    kind: "folder", displayName: "Demo", sourceLabel: "repo", workerOnline: true,
    nodeCount: 1, onlineNodeCount: 1,
  }],
  { canListProjects: true, hostId: "host-a" },
  { projects: [{
    projectId: "P9", worker: { nodeId: "worker" },
    canConfigureTestSetup: true,
    canResetProfile: true,
    profileResetKind: "remove-tests",
    testSetup: {
      command: ["python", "-c", "pass"], commandText: "python -c pass",
      timeoutSeconds: 120,
    },
  }] },
);
assert.equal(testSetupProjects[0].canConfigureTestSetup, true);
assert.equal(testSetupProjects[0].canResetProfile, true);
assert.equal(testSetupProjects[0].profileResetKind, "remove-tests");
assert.deepEqual(testSetupProjects[0].testSetup, {
  command: ["python", "-c", "pass"], commandText: "python -c pass",
  timeoutSeconds: 120,
});
const foreignSetup = withRefreshAccess(testSetupProjects, { canListProjects: true, hostId: "host-b" }, { projects: [] });
assert.equal(foreignSetup[0].canConfigureTestSetup, false);
assert.equal(foreignSetup[0].testSetup, null);
assert.equal(foreignSetup[0].canResetProfile, false);
assert.equal(foreignSetup[0].profileResetKind, null);
const unconfiguredSetup = withRefreshAccess(testSetupProjects, { canListProjects: true, hostId: "host-a" }, {
  projects: [{ projectId: "P9", worker: { nodeId: "worker" }, testSetup: null }],
});
assert.equal(unconfiguredSetup[0].canConfigureTestSetup, false);
assert.equal(unconfiguredSetup[0].testSetup, null);
assert.equal(unconfiguredSetup[0].canResetProfile, false);

const path = "/project";
const revision = "a".repeat(64);
const validationId = "b".repeat(64);
const output = "docs/analysis.md";
const draftPreview = {
  path, displayName: "project", profileCandidates: [], blockingErrors: [], canAdd: false,
  suggestedChecks: [{ marker: "pyproject.toml", kind: "Python" }],
  profileDraft: {
    revision, validationId,
    profile: {
      schemaVersion: "1", source: path, assertionPacks: ["checks.json"],
      workspace: { defaultMode: "isolated_copy", allowedModes: ["isolated_copy"] },
    },
    pack: {
      acceptanceId: "ANALYSISDOC",
      assertions: [
        { kind: "file_exists", path: output }, { kind: "path_scope", expected: [output] },
        { kind: "material_citations", path: output },
        { kind: "markdown_sections", path: output, expected: ["结论|Conclusion"] },
      ],
    },
  },
};
assert.equal(normalizeProjectPreview(draftPreview).profileDraft.validationId, "");
assert.equal(normalizeProjectPreview(draftPreview, "c".repeat(64)).profileDraft.validationId, "");
assert.equal(normalizeProjectPreview({ ...draftPreview, path: "/different" }, revision).profileDraft, null);
assert.equal(normalizeProjectPreview({ ...draftPreview, blockingErrors: [{ code: "BLOCK" }] }, revision).profileDraft, null);
const partial = structuredClone(draftPreview);
partial.profileDraft.pack.assertions.pop();
assert.equal(normalizeProjectPreview(partial, revision).profileDraft, null);

const workspacePreviewRaw = {
  path, displayName: "project", profileCandidates: [], blockingErrors: [], codeDrafts: [],
  suggestedChecks: [], canAdd: false,
  workspaceDraft: {
    kind: "workspace", revision,
    profile: {
      schemaVersion: "1", source: path, assertionPacks: ["checks.json"],
      workspace: { defaultMode: "isolated_copy", allowedModes: ["isolated_copy"] },
      outputPolicy: { applyToSource: true },
    },
    pack: {
      acceptanceId: "AGENTWORK",
      assertions: [
        { assertionId: "AGENTWORK", kind: "workspace_rev", expected: "W1" },
        { assertionId: "ANALYSISDOC", kind: "file_exists", path: output },
        { assertionId: "ANALYSISDOC-SCOPE", kind: "path_scope", expected: [output] },
        { assertionId: "ANALYSISDOC-CITATIONS", kind: "material_citations", path: output },
        { assertionId: "ANALYSISDOC-SECTIONS", kind: "markdown_sections", path: output,
          expected: ["Conclusion|结论"] },
      ],
    },
  },
};
const workspacePreview = normalizeProjectPreview(workspacePreviewRaw, revision);
assert.equal(workspacePreview.workspaceDraft.kind, "workspace");
assert.equal(workspacePreview.profileDraft, null);
assert.equal(workspacePreview.workspaceDraft.appliedToSource, true);
assert.equal(workspacePreview.workspaceDraft.validationId, "");
const validatedWorkspace = structuredClone(workspacePreviewRaw);
validatedWorkspace.workspaceDraft.validationId = validationId;
assert.equal(
  normalizeProjectPreview(validatedWorkspace, revision).workspaceDraft.validationId,
  validationId,
);

const python = {
  engine: "unittest", revision: "c".repeat(64), command: "python -m unittest discover -s tests",
  cwd: ".", writePaths: ["src/"], testPaths: ["tests/"], timeoutSeconds: 30, testFileCount: 2,
  status: "ready", reasonCode: null,
};
const javascript = {
  ...python, engine: "node-test", revision: "d".repeat(64), command: "node --test tests/*.test.{js,cjs,mjs}",
};
const pytest = { ...python, engine: "pytest", revision: "e".repeat(64), command: "python -m pytest tests" };
const adapter = {
  ...python, engine: "local-ruby", revision: "f".repeat(64), command: "Host adapter",
  label: "Ruby · Minitest", marker: "app/Gemfile", isolation: "operator", report: "junit",
  writePaths: ["app/lib/"], testPaths: ["app/spec/"],
};
const passed = { status: "passed", reasonCode: "MATCH", passed: 3, failed: 0, skipped: 0 };
const codePreview = {
  path, kind: "git", profileCandidates: [], canAdd: false, displayName: "project", blockingErrors: [],
  codeDrafts: [python],
};
const request = { path, kind: "git", draft: python };
const tested = { ...python, validation: passed, validationId, stdout: "do not display" };
const result = (draft, overrides = {}) => ({ ...codePreview, codeDrafts: [draft], ...overrides });
const reviewed = (raw) => normalizeProjectPreview(raw, "", request).codeDrafts[0];
const upgradeScan = {
  projectId: "internal-project-id", previousCount: 0, activeSources: [], activeEngines: [],
  needsCode: true, codeDrafts: [python],
};
assert.equal(normalizeProjectRefresh(upgradeScan, upgradeScan.projectId).needsCode, true);
assert.deepEqual(normalizeProjectRefresh(upgradeScan, upgradeScan.projectId).activeSources, []);
assert.equal(
  normalizeProjectRefresh({ ...upgradeScan, previousCount: 6 }, upgradeScan.projectId),
  null,
);
assert.equal(normalizeProjectPreview(result(tested)).codeDrafts[0].validationId, "");
assert.equal(normalizeProjectPreview(result(tested), python.revision).codeDrafts[0].validation, null);
assert.equal(reviewed(result(tested)).validationId, validationId);
assert.equal("stdout" in reviewed(result(tested)), false);
for (const bad of [
  { engine: "arbitrary" }, { command: "python install.py" }, { cwd: "./tests" },
  { writePaths: ["src/", "tests/"] }, { testPaths: ["src/"] }, { timeoutSeconds: 60 },
  { testFileCount: 0 }, { testFileCount: 1.1 }, { testFileCount: Number.MAX_SAFE_INTEGER + 1 },
  { status: "blocked" }, { reasonCode: "SOURCE_MISSING" }, { revision: "A".repeat(64) },
]) {
  const raw = result({ ...tested, ...bad });
  assert.equal(normalizeProjectPreview(raw).codeDraftsInvalid, true);
  assert.equal(reviewed(raw), undefined);
}
for (const bad of [
  { blockingErrors: [{}] }, { profileCandidates: [{}] }, { canAdd: true }, { kind: null },
  { codeDrafts: [tested, python] }, { codeDrafts: [tested, { ...javascript, revision: python.revision }] },
  { path: "/changed" }, { kind: "folder" },
]) {
  assert.ok(!reviewed(result(tested, bad))?.validationId);
}
for (const bad of [
  { validationId: "" }, { validationId: "a".repeat(65) }, { validation: null },
  { revision: "e".repeat(64) }, { testFileCount: 3 }, { ...javascript, revision: python.revision },
  ...[{ passed: 0 }, { failed: 1 }, { skipped: 1 }, { reasonCode: "TESTS_FAILED" },
    { status: "unknown" }, { passed: "1" }, { skipped: -1 }].map((v) => ({ validation: { ...passed, ...v } })),
]) {
  assert.equal(reviewed(result({ ...tested, ...bad })).validationId, "");
}

const adapters = Array.from({ length: 9 }, (_, i) => ({
  ...adapter, engine: "local-x-" + i, revision: String(i).repeat(64), report: "json",
}));
const all = [python, javascript, pytest, ...adapters.slice(0, 8)];
assert.equal(normalizeProjectPreview({ ...codePreview, codeDrafts: all }).codeDrafts.length, 11);
assert.ok(normalizeProjectPreview({ ...codePreview, codeDrafts: adapters }).codeDraftsInvalid);

function inModule(draft, cwd, id = 1) {
  return { ...draft, cwd, revision: id.toString(16).padStart(64, "0"),
    writePaths: [cwd + "/src/"], testPaths: [cwd + "/tests/"] };
}

const modules = Array.from({ length: 8 }, (_, i) => [python, javascript, pytest]
  .map((draft, j) => inModule(draft, "apps/module-" + i, i * 3 + j + 1))).flat();
const [first, , , second] = modules;
const maximum = normalizeProjectPreview({ ...codePreview, codeDrafts: [...all, ...modules] });
assert.equal(maximum.codeDrafts.length, 35);
assert.equal(maximum.codeDraftsInvalid, false);
for (const drafts of [
  [...modules, inModule(python, "extra", 25)], [first, { ...second, revision: first.revision }],
  [first, inModule(python, first.cwd, 25)], [first, { ...javascript, revision: first.revision }],
]) {
  assert.ok(normalizeProjectPreview({ ...codePreview, codeDrafts: drafts }).codeDraftsInvalid);
}
assert.ok(!normalizeProjectPreview(result(inModule(python, "a".repeat(113)))).codeDraftsInvalid);
for (const cwd of [
  "", null, 1, ".", "..", "../outside", "/abs", "a/./b", "a//b", "a/b/", "a\\b", "a/.git", "a/.hidden",
  "a b", "a\nb", "项目", "a".repeat(114), "a/TesTs/lib", "src", "build", "DIST", "target", "out", "vendor",
  "apps/node_modules/pkg", "venv", "__pycache__", "coverage",
]) {
  assert.ok(normalizeProjectPreview(result(inModule(python, cwd))).codeDraftsInvalid, String(cwd));
}
for (const bad of [
  { cwd: second.cwd }, { writePaths: ["src/"] }, { testPaths: ["tests/"] }, { writePaths: second.writePaths },
  { testPaths: [first.cwd + "-other/tests/"] }, { writePaths: [first.cwd + "/src/../"] }, { exampleFunction: "sum" },
]) {
  assert.ok(normalizeProjectPreview(result({ ...first, ...bad })).codeDraftsInvalid, JSON.stringify(bad));
}
const validated = { ...first, validation: passed, validationId };
for (const bad of [
  { cwd: second.cwd }, { command: "other" }, { timeoutSeconds: 31 }, { status: "blocked" }, { reasonCode: "TOO_LARGE" },
  { writePaths: second.writePaths }, { testPaths: second.testPaths }, { exampleFunction: "sum" },
]) {
  const previous = { ...request, draft: { ...first, ...bad } };
  assert.equal(normalizeProjectPreview(result(validated), "", previous).codeDrafts[0].validation, null);
}

for (const bad of [
  { engine: "local-1" }, { engine: "local-" }, { engine: "local-a." },
  { engine: "local-Ruby" }, { engine: "local-" + "a".repeat(33) }, { command: "ruby tests.rb" },
  { isolation: undefined }, { isolation: "sandbox" }, { report: "xml" }, { label: " " },
  { label: "Ruby\nTests" }, { label: "a".repeat(65) }, { marker: "/Gemfile" }, { marker: "Gemfile/" },
  { marker: "app/../Gemfile" }, { marker: "a".repeat(121) }, { marker: "app//Gemfile" },
  { writePaths: ["src"] }, { writePaths: ["a".repeat(120) + "/"] }, { writePaths: ["app/"] },
  { testPaths: ["app/lib/tests/"] }, { testPaths: ["app/lib/"] }, { testPaths: ["app/spec/", "tests/"] },
  { testPaths: ["./spec/"] }, { testPaths: ["app\\tests/"] }, { testPaths: ["app/.tests/"] },
  { cwd: first.cwd }, ...[null, 1, "", "1sum", "sum()", "a.b", "a".repeat(49)].map((exampleFunction) => ({ exampleFunction })),
]) {
  const raw = { ...codePreview, codeDrafts: [python, { ...adapter, ...bad }] };
  assert.ok(normalizeProjectPreview(raw).codeDraftsInvalid, JSON.stringify(bad));
  assert.deepEqual(normalizeProjectPreview(raw).codeDrafts, []);
}
for (const bad of [{ command: "pytest" }, { isolation: "operator" }, { label: adapter.label }]) {
  assert.ok(normalizeProjectPreview(result({ ...pytest, ...bad })).codeDraftsInvalid);
}
const adapterPassed = { ...adapter, validation: passed, validationId };
const exampleAdapter = { ...adapter, exampleFunction: "_sum2" };
for (const changed of [
  { label: "Another test" }, { marker: "Gemfile" }, { report: "json" },
  { writePaths: ["other/"] }, { testPaths: ["tests/"] }, { exampleFunction: "sum" },
]) {
  const raw = result({ ...adapterPassed, ...changed });
  const reviewed = normalizeProjectPreview(raw, "", { ...request, draft: adapter });
  assert.equal(reviewed.codeDrafts[0].validationId, "");
}
for (const exampleFunction of [undefined, "other"]) {
  const raw = result({ ...adapterPassed, exampleFunction });
  assert.equal(normalizeProjectPreview(raw, "", { ...request, draft: exampleAdapter }).codeDrafts[0].validation, null);
}

// Only the fields used by el() and the add dialog are needed here.
class Element {
  children = [];
  attrs = {};
  events = {};
  dataset = {};
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  remove() { document.body.replaceChildren(); }
  setAttribute(name, value) { this.attrs[name] = value; }
  addEventListener(name, callback) { this.events[name] = callback; }
  focus() { document.activeElement = this; }
  find(id) { return (this.id || this.attrs.id) === id ? this : this.children.map((n) => n.find(id)).find(Boolean); }
  withAttr(key) { return [...(key in this.attrs ? [this] : []), ...this.children.flatMap((n) => n.withAttr(key))]; }
  copy() { return [this.textContent, ...this.children.map((n) => n.copy())].join(" "); }
}

const byId = (id) => document.body.find(id);
async function click(id) {
  assert.ok(byId(id), id);
  assert.equal(byId(id).attrs.disabled, undefined, id);
  byId(id).events.click();
  await new Promise((resolve) => setImmediate(resolve));
}

for (const locale of ["en", "zh"]) {
  useLocale(locale);
  globalThis.document = { body: new Element(), getElementById: byId, createElement: () => new Element() };
  const calls = [];
  let selected = "";
  let complete;
  let folder = "/empty";
  const modal = createProjectModal({
    bridge: {
      async api(url, { body } = {}) {
        if (url.includes("/directories")) return { path: folder };
        if (body.path === "/empty") return { path: folder, canAdd: false, displayName: "empty" };
        calls.push(body);
        if (url.endsWith("/preview")) {
          if (body.validateDraft && !complete) return new Promise((resolve) => { complete = resolve; });
          return draftPreview;
        }
        return { project: { projectId: "New" } };
      },
    },
    refresh: async () => {}, notice: () => {}, closePanel: () => {},
    onSelectProject: async (id) => { selected = id; },
    ensureCapabilities: async () => ({ available: true, canAddProject: true }),
  });
  await modal.openAddModal();
  await click("projectBrowseContinue");
  assert.equal(byId("projectValidateDraft"), undefined);
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  for (const id of ["projectAddName", "projectAddId", "projectAddNodeId"]) {
    byId(id).events.input({ target: { value: "previous" } });
  }
  await click("projectAddBack");
  folder = path;
  await click("projectBrowseGo");
  await click("projectBrowseContinue");
  assert.equal(byId("projectAddName").value, "project");
  assert.equal(byId("projectAddId"), undefined);
  assert.equal(byId("projectAddNodeId"), undefined);
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  assert.match(byId("projectValidateDraft").textContent, locale === "zh" ? /验证草稿/ : /Validate draft/);
  await click("projectValidateDraft");
  await click("projectAddBack");
  await click("projectBrowseContinue");
  complete(draftPreview);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled", "ignore late validation");
  await click("projectValidateDraft");
  assert.deepEqual(calls, [{ path }, { path, validateDraft: revision }, { path }, { path, validateDraft: revision }]);
  assert.match(byId("projectDraftValidated").textContent, locale === "zh" ? /尚未测试/ : /untested/);
  assert.match(byId("projectAddSubmit").textContent, locale === "zh" ? /文档分析/ : /analysis/);
  await click("projectAddSubmit");
  assert.equal(calls.length, 5);
  assert.deepEqual(calls.at(-1), { path, confirmDraft: true, validationId, displayName: "project" });
  assert.equal(selected, "New");
  assert.equal(modal.isOpen(), false);
}

for (const locale of ["en", "zh"]) {
  useLocale(locale);
  globalThis.document = { body: new Element(), getElementById: byId, createElement: () => new Element() };
  const calls = [];
  let selected = "";
  let folder = path;
  const modal = createProjectModal({
    bridge: {
      async api(url, { body } = {}) {
        if (url.includes("/directories")) return { path: folder };
        calls.push(body);
        if (url.endsWith("/preview")) {
          if (body.validateDraft) return validatedWorkspace;
          return workspacePreviewRaw;
        }
        return { project: { projectId: "New" } };
      },
    },
    refresh: async () => {}, notice: () => {}, closePanel: () => {},
    onSelectProject: async (id) => { selected = id; },
    ensureCapabilities: async () => ({ available: true, canAddProject: true }),
  });
  await modal.openAddModal();
  await click("projectBrowseContinue");
  assert.equal(byId("projectDraftChoice-workspace"), undefined, "one draft is selected automatically");
  assert.equal(byId("projectAddName").value, "project");
  assert.match(byId("projectValidateDraft").textContent,
    locale === "zh" ? /工作区草稿/ : /workspace draft/);
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  await click("projectValidateDraft");
  assert.deepEqual(calls, [{ path }, { path, validateDraft: revision }]);
  assert.match(byId("projectDraftValidated").textContent,
    locale === "zh" ? /正反例/ : /good and bad/);
  assert.match(byId("projectAddSubmit").textContent,
    locale === "zh" ? /通用工作区/ : /AI workspace/);
  await click("projectAddSubmit");
  assert.deepEqual(calls.at(-1), {
    path, confirmDraft: true, validationId, displayName: "project", draftKind: "workspace",
  });
  assert.equal(selected, "New");
  assert.equal(modal.isOpen(), false);
}

async function inspect(initial, validate, add = () => ({ project: { projectId: "New" } })) {
  globalThis.document = { body: new Element(), getElementById: byId, createElement: () => new Element() };
  const calls = [];
  const selected = [];
  const modal = createProjectModal({
    bridge: {
      async api(url, { method, body } = {}) {
        if (url.includes("/directories")) return { path };
        assert.equal(method, "POST");
        calls.push(body);
        if (url === "/v1/host/projects") return add();
        assert.equal(url, "/v1/host/projects/preview");
        return body.validateCodeDraft || body.validateDraft ? validate(body) : initial;
      },
    },
    refresh: async () => {}, notice: () => {}, closePanel: () => {},
    onSelectProject: async (id) => { selected.push(id); },
    ensureCapabilities: async () => ({ available: true, canAddProject: true }),
  });
  await modal.openAddModal();
  await click("projectBrowseContinue");
  assert.deepEqual(calls, [{ path }]);
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  return { calls, selected, modal };
}

const choose = (engine) => byId("projectDraftChoice-" + engine).events.change();
const render = () => new Promise((resolve) => setImmediate(resolve));
const run = { path, kind: "git", validateCodeDraft: python.revision, confirmTestRun: true };
for (const locale of ["en", "zh"]) {
  useLocale(locale);
  const zh = locale === "zh";
  const mixed = {
    ...draftPreview, kind: "git", codeDrafts: [tested, javascript],
    suggestedChecks: [{ marker: "pyproject.toml", kind: "Python" }, { marker: "package.json", kind: "JavaScript" }],
  };
  const multi = await inspect({ ...mixed, codeDrafts: [tested, second, first] },
    () => ({ ...mixed, codeDrafts: [second, validated, tested] }));
  assert.equal(byId("projectValidateCode"), undefined);
  assert.match(document.body.copy(), zh ? /只选一个模块/ : /choose one module/);
  assert.match(document.body.copy(), zh ? /项目根目录/ : /Project root/);
  for (const draft of [first, second]) {
    for (const text of [draft.writePaths[0], draft.testPaths[0]]) assert.ok(document.body.copy().includes(text));
    assert.ok(!JSON.stringify(document.body).includes(draft.revision));
  }
  choose("module-1");
  const lastModuleRun = byId("projectValidateCode").events.click;
  choose("module-2");
  lastModuleRun();
  assert.equal(multi.calls.length, 1);
  const moduleScope = byId("projectCodeScope").copy();
  const location = zh ? "临时副本的 " + first.cwd : "Runs from " + first.cwd;
  for (const text of [first.command, first.writePaths[0], first.testPaths[0], location]) {
    assert.ok(moduleScope.includes(text));
  }
  assert.ok(!moduleScope.includes(second.cwd));
  await click("projectValidateCode");
  assert.equal(byId("projectDraftChoice-module-1").attrs.checked, "checked", "retain the tested module after reordering");
  assert.equal(byId("projectDraftChoice-unittest").attrs.checked, undefined);
  assert.equal(byId("projectCodeValidation").attrs["data-code-status"], "passed");
  assert.ok(byId("projectCodeValidation").textContent.includes(first.cwd));
  const lastModuleAdd = byId("projectAddSubmit").events.click;
  choose("module-0");
  lastModuleAdd();
  choose("module-1");
  assert.equal(byId("projectCodeValidation"), undefined);
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  await click("projectValidateCode");
  await click("projectAddSubmit");
  const moduleRun = { ...run, validateCodeDraft: first.revision };
  assert.deepEqual(multi.calls, [{ path }, moduleRun, moduleRun, {
    path, kind: "git", displayName: "project", confirmCodeDraft: true, codeRevision: first.revision, validationId,
  }]);

  await inspect(result(first), () => result({ ...validated, cwd: second.cwd,
    writePaths: second.writePaths, testPaths: second.testPaths }));
  assert.equal(byId("projectValidateCode"), undefined);
  choose("module-0");
  await click("projectValidateCode");
  assert.equal(byId("projectCodeValidation"), undefined);
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  assert.ok(byId("projectInspectAgain"));
  await inspect(result({ ...first, status: "blocked", reasonCode: "TOO_LARGE", revision: null }));
  assert.match(document.body.copy(), zh ? /模块过多/ : /too many modules/);
  assert.ok(document.body.copy().includes(first.cwd));

  await inspect(result(exampleAdapter), () => result({ ...exampleAdapter, validation: passed, validationId }));
  assert.match(document.body.copy(), zh ? /_sum2.*输入输出示例/ : /input and output examples.*_sum2/);
  await click("projectValidateCode");
  assert.equal(byId("projectAddSubmit").attrs.disabled, undefined);

  const { calls, selected } = await inspect(mixed, () => mixed);
  assert.equal(byId("projectValidateCode"), undefined);
  assert.equal(byId("projectValidateDraft"), undefined);
  for (const id of ["projectAddId", "projectAddNodeId"]) assert.equal(byId(id), undefined);
  byId("projectAddName").events.input({ target: { value: "Personal" } });
  choose("node-test");
  assert.ok(document.body.copy().includes(javascript.command));
  assert.ok(byId("projectCodeScope").copy().includes("node_modules"));
  const oldClick = byId("projectValidateCode").events.click;
  choose("unittest");
  oldClick();
  assert.ok(document.body.copy().includes(python.command));
  assert.ok(!document.body.copy().includes(javascript.command));
  assert.match(byId("projectCodeTrust").textContent, zh ? /信任/ : /trust/);
  const scope = byId("projectCodeScope").copy();
  for (const word of ["src/", "tests/", "30", "test*.py", "unittest", ...(zh ? ["临时副本", "禁止联网", "不安装"] :
    ["temporary copy", "Network access is blocked", "no dependencies"])]) assert.ok(scope.includes(word));
  byId("projectAddSubmit").events.click();
  assert.equal(calls.length, 1, "no authorization from inspection, switching, or disabled submit");
  const authorize = byId("projectValidateCode").events.click;
  authorize();
  authorize();
  await render();
  assert.deepEqual(calls, [{ path }, run]);
  assert.equal(byId("projectCodeValidation").attrs["data-code-status"], "passed");
  assert.match(byId("projectCodeValidation").textContent, zh ? /通过 3/ : /3 passed/);
  assert.equal(byId("projectAddName").value, "Personal");
  assert.equal(byId("projectAddSubmit").attrs.disabled, undefined);
  for (const hidden of [python.revision, validationId, "do not display", "ANALYSISDOC"]) {
    assert.ok(!JSON.stringify(document.body).includes(hidden));
  }
  choose("document");
  assert.equal(byId("projectValidateCode"), undefined);
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  await click("projectValidateDraft");
  assert.ok(byId("projectDraftValidated"));
  choose("unittest");
  assert.equal(byId("projectCodeValidation"), undefined, "switching discards old validation");
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  await click("projectValidateCode");
  const enable = byId("projectAddSubmit").events.click;
  enable();
  enable();
  await render();
  assert.deepEqual(calls, [{ path }, run, { path, validateDraft: revision }, run, {
    path, kind: "git", displayName: "Personal", confirmCodeDraft: true, codeRevision: python.revision, validationId,
  }]);
  assert.deepEqual(selected, ["New"]);

  const folder = { kind: "folder" };
  const node = await inspect(result(javascript, folder),
    () => result({ ...javascript, validation: passed, validationId }, folder));
  assert.ok(document.body.copy().includes("src/ + tests/"), "a manifest is optional");
  await click("projectValidateCode");
  assert.deepEqual(node.calls.at(-1), { ...run, ...folder, validateCodeDraft: javascript.revision });
  await click("projectAddSubmit");
  assert.equal(node.calls.at(-1).kind, "folder");
  assert.equal(node.calls.at(-1).codeRevision, javascript.revision);

  const combined = {
    ...mixed, codeDrafts: [pytest, adapterPassed],
    suggestedChecks: [
      { marker: "Gemfile.lock", kind: "Ruby" }, { marker: adapter.marker, kind: "Ruby" },
      { marker: "setup.py", kind: "Python" },
    ],
  };
  const adaptive = await inspect(combined, () => ({
    ...combined, codeDrafts: [{ ...pytest, validation: passed, validationId }, adapterPassed],
  }));
  assert.equal(byId("projectValidateCode"), undefined);
  assert.ok(document.body.copy().includes(adapter.label));
  assert.doesNotMatch(document.body.copy(), /setup\.py|Gemfile\.lock/);
  choose("adapter-1");
  const replaced = byId("projectValidateCode").events.click;
  choose("pytest");
  replaced();
  const pytestScope = byId("projectCodeScope").copy();
  for (const text of [pytest.command, "test_*.py", "*_test.py", ...(zh ? ["禁止联网", "插件", "项目配置"] :
    ["Network access is blocked", "plugins", "project configuration"])]) assert.ok(pytestScope.includes(text));
  await click("projectValidateCode");
  assert.deepEqual(adaptive.calls, [{ path }, { ...run, validateCodeDraft: pytest.revision }]);
  assert.equal(byId("projectAddSubmit").attrs.disabled, undefined);
  choose("adapter-1");
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  assert.equal(byId("projectCodeValidation"), undefined);
  const access = zh ? /本机用户权限/ : /local user permissions/i;
  assert.match(byId("projectValidateCode").textContent, access);
  assert.match(byId("projectCodeTrust").copy(), zh ? /联网.*其他文件/ : /network.*other files/);
  assert.doesNotMatch(document.body.copy(), zh ? /禁止联网|不安装依赖/ : /blocked|no dependencies/);
  for (const text of [adapter.marker, "JUnit", "30", "app/lib/", "app/spec/"]) assert.ok(document.body.copy().includes(text));
  for (const hidden of [adapter.engine, adapter.command, adapter.revision, validationId]) {
    assert.ok(!JSON.stringify(document.body).includes(hidden));
  }
  await click("projectValidateCode");
  assert.match(byId("projectAddSubmit").textContent, access);
  assert.match(byId("projectCodeTrust").copy(), zh ? /联网.*其他文件/ : /network.*other files/);
  await click("projectAddSubmit");
  assert.deepEqual(adaptive.calls.slice(2), [
    { ...run, validateCodeDraft: adapter.revision, confirmOperatorRun: true },
    { path, kind: "git", displayName: "project", confirmCodeDraft: true, codeRevision: adapter.revision, validationId },
  ]);

  const blocked = { ...python, revision: null, status: "blocked", testFileCount: 0, reasonCode: "TESTS_MISSING" };
  await inspect(result(blocked, {
    suggestedChecks: ["go.mod", "Cargo.toml", "pom.xml", "build.gradle", "build.gradle.kts"]
      .map((marker) => ({ marker, kind: "manual" })),
  }));
  assert.equal(byId("projectValidateCode"), undefined);
  assert.match(document.body.copy(), zh ? /未在 tests/ : /No supported test files/);
  for (const text of ["go test ./...", "cargo test", "mvn test", "gradle test", ".sinan/project.json"]) {
    assert.ok(document.body.copy().includes(text));
  }
  assert.equal(document.body.copy().split("gradle test").length, 2);
  await inspect(result({ ...adapter, status: "blocked", revision: null, reasonCode: "TESTS_MISSING", testFileCount: 0 }));
  assert.equal(byId("projectValidateCode"), undefined);
  assert.match(document.body.copy(), /Ruby · Minitest.*app\/spec\//);
  await inspect(result({ ...adapter, status: "blocked", revision: null, reasonCode: "RUNTIME_UNAVAILABLE" }));
  assert.doesNotMatch(document.body.copy(), /macOS|local-ruby/);
  for (const [status, reasonCode, failed, skipped] of [
    ["failed", "TESTS_FAILED", 1, 0], ["unknown", "TESTS_SKIPPED", 0, 1],
    ["unknown", "TEST_TIMEOUT", 0, 0], ["unknown", "NEW_REASON", 0, 0],
  ]) {
    const flow = await inspect(codePreview, () => result({
      ...python, validation: { status, reasonCode, passed: 0, failed, skipped },
    }));
    await click("projectValidateCode");
    assert.equal(byId("projectCodeValidation").attrs["data-code-status"], status);
    assert.match(byId("projectCodeValidation").textContent, zh ? /失败/ : /failed/);
    assert.ok(!document.body.copy().includes(reasonCode));
    assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
    assert.equal(byId("projectValidateCode"), undefined);
    await click("projectInspectAgain");
    assert.deepEqual(flow.calls, [{ path }, run, { path }]);
  }
}

const changed = await inspect(result(adapter), () => result({ ...adapterPassed, report: "json" }));
await click("projectValidateCode");
assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
assert.equal(byId("projectValidateCode"), undefined);
await click("projectInspectAgain");
assert.deepEqual(changed.calls, [{ path }, { ...run, validateCodeDraft: adapter.revision, confirmOperatorRun: true }, { path }]);

let finish;
const stale = await inspect(codePreview, () => new Promise((resolve) => { finish = resolve; }));
await click("projectValidateCode");
await click("projectAddBack");
await click("projectBrowseContinue");
finish(result(tested));
await render();
assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled", "ignore stale test results");
assert.deepEqual(stale.calls, [{ path }, run, { path }]);
for (const bad of [{ kind: "folder" }, { path: "/elsewhere" }, { codeDrafts: [javascript] }]) {
  await inspect(codePreview, () => result(tested, bad));
  await click("projectValidateCode");
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
}
const missing = await inspect(codePreview, () => { throw new Error("raw failure"); });
await click("projectValidateCode");
assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
assert.ok(!document.body.copy().includes("raw failure"));
await click("projectInspectAgain");
assert.deepEqual(missing.calls, [{ path }, run, { path }]);
for (const add of [
  () => ({}), () => ({ project: { projectId: "New", sourcePath: "/elsewhere" } }),
  () => ({ project: { projectId: "New", kind: "folder" } }), () => { throw new Error("raw failure"); },
]) {
  const lost = await inspect(codePreview, () => result(tested), add);
  await click("projectValidateCode");
  await click("projectAddSubmit");
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  assert.deepEqual(lost.selected, []);
  assert.ok(!document.body.copy().includes("raw failure"));
  await click("projectInspectAgain");
  assert.equal(lost.calls.length, 4);
  assert.deepEqual(lost.calls.at(-1), { path });
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
}

const manual = await inspect({
  ...codePreview, canAdd: true,
  profileCandidates: ["a", "b"].map((id) => ({ path: "/" + id, projectId: id, valid: true })),
});
assert.equal(byId("projectValidateCode"), undefined);
byId("projectProfileChoice-1").events.change();
await click("projectAddSubmit");
assert.deepEqual(manual.calls.at(-1), { path, displayName: "project", profilePath: "/b", projectId: "b" });

// Joint runs bind every proposal, its order, and the per-module results.
const [alternate, third, fourth] = [modules[1], modules[6], modules[9]];
const group = [python, second, first, third];
const revisions = (items) => items.map((item) => item.revision);
const sources = (items) => items.map((item) => item.writePaths[0]);
const joint = (items) => ({
  ...passed, passed: passed.passed * items.length,
  modules: items.map((item) => ({ ...passed, source: item.writePaths[0], stdout: "private output" })),
});
const combinedRun = joint(group);
const jointPreview = {
  ...codePreview, codeDrafts: [python, first, alternate, second, third, fourth, javascript, adapter],
};
const jointResult = {
  ...codePreview, codeDrafts: [second, third, { ...tested, validation: combinedRun }, first],
};
const jointRequest = { ...request, related: group.slice(1) };
const accepted = (raw, req = jointRequest) => normalizeProjectPreview(raw, "", req).codeDrafts.some((item) => item.validationId);
assert.ok(accepted(jointResult));
for (const validation of [
  passed, { ...combinedRun, modules: [] }, { ...combinedRun, passed: 1 },
  { ...combinedRun, modules: [...combinedRun.modules].reverse() },
  ...[{ source: "wrong/" }, { passed: 0 }, { failed: 1 }, { skipped: -1 }, { status: "unknown" }].map(
    (bad) => ({ ...combinedRun, modules: [{ ...combinedRun.modules[0], ...bad }, ...combinedRun.modules.slice(1)] })),
]) {
  assert.ok(!accepted({ ...jointResult, codeDrafts: [{ ...tested, validation }, first, second, third] }));
}
for (const related of [
  [first, second, third], [first, first, third], [second, alternate, third], [second, first, third, fourth],
  [second, { ...first, testFileCount: 3 }, third],
]) assert.ok(!accepted(jointResult, { ...request, related }));
assert.equal(canIncludeModule([python], adapter), false);
assert.ok(canIncludeModule([adapter], python));
for (const changed of [
  { writePaths: ["SRC/"] }, { testPaths: ["src/deep/"] },
  { writePaths: ["Tests/inner/"] }, { testPaths: ["tests/"] },
]) assert.equal(canIncludeModule([{ ...adapter, ...changed }], python), false);

const project = { projectId: "internal-project-id", displayName: "Example project" };
const identifier = { projectId: project.projectId };
const enabled = (items) => ({ activeSources: sources(items), activeEngines: items.map((item) => item.engine) });
const active = [python, first];
const updated = [...active, second];
const changes = { added: 3, removed: 0, changedModules: 1 };
const scan = {
  ...identifier, previousCount: 6, ...enabled(active),
  codeDrafts: [second, javascript, first, alternate, tested, adapter], validationId, validation: passed,
};
const checked = { ...scan, validation: { ...joint(updated), changes } };
const applied = { ...checked, ...enabled(updated), applied: true, validationId: undefined };
const refreshRequest = { draft: python, related: updated.slice(1), previousCount: 6, activeCount: 2 };
const refreshResult = (raw) => normalizeProjectRefresh(raw, project.projectId, refreshRequest)?.active[0]?.validationId;
assert.equal(refreshResult(checked), validationId);
assert.equal(normalizeProjectRefresh(scan, project.projectId).active[0].validationId, "");
for (const bad of [
  { projectId: "Another" }, { activeSources: [] }, { activeSources: ["src/../"] }, { activeEngines: [] },
  { previousCount: 8 }, { applied: true }, enabled([python]), enabled([javascript, first]), enabled([python, alternate]),
  { codeDrafts: [python, first] }, { codeDrafts: [python, first, { ...second, command: "changed" }] },
  ...[{ added: 4 }, { removed: 1 }, { changedModules: -1 }].map((badChanges) =>
    ({ validation: { ...checked.validation, changes: { ...changes, ...badChanges } } })),
]) assert.ok(!refreshResult({ ...checked, ...bad }));
for (const bad of [
  { applied: false }, { projectId: "Another" }, { previousCount: 4 }, enabled(active), enabled([python, alternate, second]),
]) assert.ok(!confirmedRefresh({ ...applied, ...bad }, project.projectId, 6, updated));

const relatedFields = (items) => ({ relatedRevisions: revisions(items.slice(1)) });
const relatedControls = () => byId("projectRelatedChoices").withAttr("data-related-source");
const relatedFor = (draft, index = 0) =>
  relatedControls().filter((input) => input.attrs["data-related-source"] === draft.writePaths[0])[index];
const toggle = (draft) => {
  const input = relatedFor(draft);
  assert.equal(input.attrs.disabled, undefined);
  input.events.change();
};
const refreshRun = { ...identifier, validateCodeDraft: python.revision, confirmTestRun: true, ...relatedFields(updated) };
const refreshApply = { ...identifier, codeRevision: python.revision, confirmCodeDraft: true, validationId, ...relatedFields(updated) };

for (const language of ["zh", "en"]) {
  useLocale(language);
  const zh = language === "zh";
  const add = await inspect(jointPreview, () => jointResult);
  choose("unittest");
  assert.equal(relatedControls().length, 5, "exclude adapters and the primary directory");
  assert.match(byId("projectRelatedChoices").copy(), zh ? /只改 src\/.*只跑测试/ : /Only src\/.*testing only/);
  for (const item of group.slice(1)) toggle(item);
  assert.equal(relatedFor(first, 1).attrs.disabled, "disabled");
  assert.equal(relatedFor(fourth).attrs.disabled, "disabled");
  relatedFor(fourth).events.change();
  relatedFor(first, 1).events.change();
  await click("projectValidateCode");
  assert.deepEqual(add.calls, [{ path }, { ...run, ...relatedFields(group) }]);
  assert.deepEqual(document.body.withAttr("data-validation-source").map((item) => item.attrs["data-validation-source"]), sources(group));
  assert.ok(!JSON.stringify(document.body).includes("private output"));
  const staleAdd = byId("projectAddSubmit").events.click;
  toggle(third);
  staleAdd();
  assert.equal(byId("projectCodeValidation"), undefined);
  assert.equal(byId("projectAddSubmit").attrs.disabled, "disabled");
  toggle(third);
  await click("projectValidateCode");
  await click("projectAddSubmit");
  assert.equal(add.calls.length, 4);
  assert.deepEqual(add.calls.at(-1), {
    path, kind: "git", displayName: "project", codeRevision: python.revision, confirmCodeDraft: true,
    validationId, ...relatedFields(group),
  });

  const calls = [], notices = [], selected = [];
  const registration = {
    ...project, registered: true, hostId: "machine", workerNodeId: "worker", canRefreshCode: true,
    sourceLabel: "source", onlineNodeCount: 1, nodeCount: 1, kind: "git",
  };
  const local = { ...identifier, canRefreshCode: true, worker: { nodeId: "worker" }, sourcePath: "/private-path" };
  const manager = createProjectManager({
    readState: () => ({ project: project.projectId }),
    bridge: { async api(url, { method, body } = {}) {
      if (url === "/v1/projects") return { projects: [
        registration, { ...registration, projectId: "remote", hostId: "elsewhere" },
        { ...registration, projectId: "missing" }, { ...registration, projectId: "outdated", workerNodeId: "different" },
      ] };
      if (url === "/v1/host/capabilities") return { available: true, canListProjects: true, hostId: "machine" };
      if (url === "/v1/host/projects") return { projects: [
        local, { ...local, projectId: "remote" }, { ...local, projectId: "outdated" },
      ] };
      assert.equal(url, "/v1/host/projects/refresh");
      assert.equal(method, "POST");
      calls.push(body);
      if (body.codeRevision) return applied;
      return body.validateCodeDraft ? checked : scan;
    } },
    setNotice: (message) => notices.push(message), onSelectProject: (id) => selected.push(id),
  });
  document.addEventListener = () => {};
  document.body.append(manager.buildSwitcher());
  await click("consoleProjectSwitcherButton");
  assert.ok(!document.body.copy().includes(project.projectId));
  assert.ok(!JSON.stringify(manager.getProjects()).includes("/private-path"));
  const refreshButtons = document.body.withAttr("data-project-refresh");
  assert.equal(refreshButtons.length, 1);
  refreshButtons[0].events.click();
  await render();
  assert.deepEqual(calls, [identifier]);
  assert.ok(byId("projectRefreshCurrent").copy().includes("6"));
  assert.equal(byId("projectRefreshApply").attrs.disabled, "disabled");
  assert.equal(byId("projectAddName"), undefined);
  assert.equal(relatedFor(first).attrs.checked, "checked");
  assert.equal(relatedFor(first).attrs.disabled, "disabled");
  relatedFor(first).events.change();
  toggle(second);
  await click("projectValidateCode");
  assert.deepEqual(calls, [identifier, refreshRun]);
  assert.match(byId("projectRefreshChanges").copy(), zh ? /新增 3/ : /Added 3/);
  assert.equal(byId("projectRefreshApply").attrs.disabled, undefined);
  const confirm = byId("projectRefreshApply").events.click;
  confirm();
  confirm();
  await render();
  assert.deepEqual(calls, [identifier, refreshRun, refreshApply]);
  assert.deepEqual(selected, [], "updating checks must not switch projects");
  assert.equal(manager.isModalOpen(), false);
  assert.match(notices[0], /Example project.*9/);
}

async function recheck(initial, validate, apply) {
  globalThis.document = { body: new Element(), getElementById: byId, createElement: () => new Element() };
  const calls = [];
  const modal = createProjectModal({
    bridge: { async api(url, { body }) {
      assert.equal(url, "/v1/host/projects/refresh");
      calls.push(body);
      return body.validateCodeDraft ? validate() : body.codeRevision ? apply() : initial;
    } },
    refresh: async () => {}, notice: () => {}, closePanel: () => {},
  });
  await modal.openRefreshModal(project);
  assert.deepEqual(calls, [identifier]);
  assert.equal(byId("projectRefreshApply").attrs.disabled, "disabled");
  return { calls, modal };
}
for (const bad of [
  { codeDrafts: [python] }, { activeEngines: undefined }, { activeSources: ["elsewhere/"] },
  { codeDrafts: [python, { ...first, status: "blocked", reasonCode: "UNSAFE_TREE" }] },
]) {
  await recheck({ ...scan, ...bad });
  assert.equal(byId("projectValidateCode"), undefined);
  assert.ok(byId("projectInspectAgain"));
}
const removed = await recheck(scan, () => ({
  ...scan, validationId: undefined, validation: {
    ...joint(active), status: "failed", reasonCode: "REFRESH_CASES_REMOVED",
    changes: { ...changes, added: 1, removed: 1 },
  },
}));
await click("projectValidateCode");
assert.match(byId("projectCodeValidation").copy(), /missing/);
assert.equal(byId("projectRefreshApply").attrs.disabled, "disabled");
await click("projectInspectAgain");
assert.deepEqual(removed.calls, [identifier, { ...refreshRun, ...relatedFields(active) }, identifier]);

const upgradeChecked = { ...upgradeScan, validationId, validation: passed };
const upgrade = await recheck(upgradeScan, () => upgradeChecked, () => ({
  projectId: project.projectId, previousCount: 0, activeSources: ["src/"], activeEngines: ["unittest"],
  codeDrafts: [python], applied: true,
}));
assert.ok(byId("projectAddChecksHint"));
assert.equal(byId("projectRefreshApply").attrs.disabled, "disabled");
await click("projectValidateCode");
await click("projectRefreshApply");
assert.deepEqual(upgrade.calls, [
  identifier,
  { ...identifier, validateCodeDraft: python.revision, confirmTestRun: true },
  { ...identifier, codeRevision: python.revision, confirmCodeDraft: true, validationId },
]);

const previous = { ...identifier, previousCount: 3, ...enabled([adapter]), codeDrafts: [adapter, python] };
const adapterRun = { ...identifier, validateCodeDraft: adapter.revision, confirmTestRun: true, confirmOperatorRun: true };
const adapterResult = { ...previous, validationId, validation: passed };
const operator = await recheck(previous, () => ({ ...adapterResult, validation: joint([adapter, python]) }),
  () => ({ ...adapterResult, ...enabled([adapter, python]), applied: true }));
toggle(python);
assert.match(byId("projectCodeTrust").copy(), /network.*other files/);
await click("projectValidateCode");
assert.match(byId("projectRefreshApply").copy(), /local user permissions/);
await click("projectRefreshApply");
assert.deepEqual(operator.calls, [
  identifier, { ...adapterRun, relatedRevisions: [python.revision] },
  { ...identifier, codeRevision: adapter.revision, confirmCodeDraft: true, validationId, relatedRevisions: [python.revision] },
]);

for (const invalid of [
  () => ({}), () => ({ ...previous, applied: true, projectId: "Different" }),
  () => { throw Object.assign(new Error("private error"), { code: "PROJECT_HAS_ACTIVE_TASKS" }); },
]) {
  const flow = await recheck(previous, () => adapterResult, invalid);
  await click("projectValidateCode");
  await click("projectRefreshApply");
  assert.equal(byId("projectRefreshApply").attrs.disabled, "disabled");
  assert.ok(!document.body.copy().includes("private error"));
  await click("projectInspectAgain");
  assert.deepEqual(flow.calls, [
    identifier, adapterRun, { ...identifier, codeRevision: adapter.revision, confirmCodeDraft: true, validationId }, identifier,
  ]);
}
let resolveLate;
const late = await recheck(previous, () => new Promise((resolve) => { resolveLate = resolve; }));
await click("projectValidateCode");
await click("projectAddClose");
await late.modal.openRefreshModal(project);
resolveLate(adapterResult);
await render();
assert.deepEqual(late.calls, [identifier, adapterRun, identifier]);
assert.equal(byId("projectRefreshApply").attrs.disabled, "disabled");

for (const locale of ["en", "zh"]) {
  useLocale(locale);
  globalThis.document = { body: new Element(), getElementById: byId, createElement: () => new Element() };
  let saved = null;
  let refreshed = 0;
  const notices = [];
  const modal = createProjectModal({
    bridge: { async api(url, options) {
      assert.equal(url, "/v1/host/projects/P9/output");
      assert.equal(options.method, "POST");
      saved = options.body;
      return {
        project: {
          projectId: "P9",
          outputSettings: {
            applyToSource: saved.applyToSource,
            directory: saved.directory,
            effectiveDirectory: saved.directory || "/data/output",
            defaultDirectory: "/data/output",
          },
        },
      };
    } },
    refresh: async () => { refreshed += 1; },
    notice: (message) => notices.push(message),
    closePanel: () => {},
    ensureCapabilities: async () => ({ available: true, canAddProject: true }),
  });
  await modal.openOutputModal({
    projectId: "P9", displayName: "Demo",
    outputSettings: {
      applyToSource: true, directory: null,
      effectiveDirectory: "/data/output", defaultDirectory: "/data/output",
    },
  });
  assert.equal(byId("projectOutputApply").attrs.checked, "checked");
  assert.equal(byId("projectOutputDirectory").attrs.placeholder, "/data/output");
  byId("projectOutputApply").events.change({ target: { checked: false } });
  byId("projectOutputDirectory").events.input({ target: { value: "/published/out" } });
  await click("projectOutputSave");
  assert.deepEqual(saved, { applyToSource: false, directory: "/published/out" });
  assert.equal(modal.isOpen(), false);
  assert.equal(refreshed, 1);
  assert.equal(notices.length, 1);
}

for (const locale of ["en", "zh"]) {
  useLocale(locale);
  globalThis.document = { body: new Element(), getElementById: byId, createElement: () => new Element() };
  let saved = null;
  let refreshed = 0;
  const notices = [];
  const modal = createProjectModal({
    bridge: { async api(url, options) {
      assert.equal(url, "/v1/host/projects/P9/test-setup");
      assert.equal(options.method, "POST");
      saved = options.body;
      return {
        project: {
          projectId: "P9",
          testSetup: saved.enabled
            ? {
                command: ["python", "-c", "pass"],
                commandText: "python -c pass",
                timeoutSeconds: 120,
              }
            : null,
        },
      };
    } },
    refresh: async () => { refreshed += 1; },
    notice: (message) => notices.push(message),
    closePanel: () => {},
    ensureCapabilities: async () => ({ available: true, canAddProject: true }),
  });
  await modal.openTestSetupModal({
    projectId: "P9", displayName: "Demo", canConfigureTestSetup: true, testSetup: null,
  });
  assert.equal(byId("projectTestSetupEnabled").attrs.checked, undefined);
  assert.equal(byId("projectTestSetupCommand"), undefined);
  assert.equal(byId("projectTestSetupSave").attrs.disabled, undefined);
  byId("projectTestSetupEnabled").events.change({ target: { checked: true } });
  assert.ok(byId("projectTestSetupCommand"));
  assert.equal(byId("projectTestSetupSave").attrs.disabled, "disabled");
  byId("projectTestSetupCommand").events.input({ target: { value: "python -c 'pass'" } });
  byId("projectTestSetupTimeout").events.input({ target: { value: "120" } });
  assert.equal(byId("projectTestSetupSave").attrs.disabled, "disabled");
  byId("projectTestSetupConfirm").events.change({ target: { checked: true } });
  await click("projectTestSetupSave");
  assert.deepEqual(saved, {
    enabled: true, command: "python -c 'pass'", timeoutSeconds: 120, confirmSetup: true,
  });
  assert.equal(modal.isOpen(), false);
  assert.equal(refreshed, 1);
  assert.equal(notices.length, 1);

  // Disabling a saved setup needs no trust confirmation.
  saved = null;
  await modal.openTestSetupModal({
    projectId: "P9", displayName: "Demo", canConfigureTestSetup: true,
    testSetup: {
      command: ["python", "-c", "pass"], commandText: "python -c pass",
      timeoutSeconds: 120,
    },
  });
  assert.equal(byId("projectTestSetupEnabled").attrs.checked, "checked");
  byId("projectTestSetupEnabled").events.change({ target: { checked: false } });
  assert.equal(byId("projectTestSetupCommand"), undefined);
  await click("projectTestSetupSave");
  assert.deepEqual(saved, {
    enabled: false, command: null, timeoutSeconds: 120, confirmSetup: false,
  });
  assert.equal(refreshed, 2);
}

for (const locale of ["en", "zh"]) {
  useLocale(locale);
  globalThis.document = { body: new Element(), getElementById: byId, createElement: () => new Element() };
  let saved = null;
  let refreshed = 0;
  const notices = [];
  const modal = createProjectModal({
    bridge: { async api(url, options) {
      assert.equal(url, "/v1/host/projects/P9/reset-profile");
      assert.equal(options.method, "POST");
      saved = options.body;
      return { project: { projectId: "P9", canResetProfile: false, testSetup: null } };
    } },
    refresh: async () => { refreshed += 1; },
    notice: (message) => notices.push(message),
    closePanel: () => {},
    ensureCapabilities: async () => ({ available: true, canAddProject: true }),
  });
  await modal.openResetModal({
    projectId: "P9", displayName: "Demo", canResetProfile: true,
    profileResetKind: "remove-tests",
  });
  assert.ok(byId("projectResetConfirm"));
  assert.equal(byId("projectResetSave").attrs.disabled, "disabled");
  byId("projectResetConfirm").events.change({ target: { checked: true } });
  await click("projectResetSave");
  assert.deepEqual(saved, { confirmReset: true });
  assert.equal(modal.isOpen(), false);
  assert.equal(refreshed, 1);
  assert.equal(notices.length, 1);
}
delete globalThis.document;
console.log("project behaviour checks passed");
