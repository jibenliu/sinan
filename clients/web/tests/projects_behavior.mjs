/*
 * Generic project switcher normalizers: untrusted Host/coordinator payloads
 * are bounded, malformed items are dropped, and no host path field leaks
 * through the coordinator-facing model. Pure module checks only.
 */
import assert from "node:assert/strict";

import {
  normalizeDirectoryListing,
  normalizeHostCapabilities,
  normalizeProjectList,
  normalizeProjectPreview,
  projectKindLabelKey,
  projectNodeStatus,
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

console.log("project behaviour checks passed");
