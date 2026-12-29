/*
 * Console preferences — the ONLY web module allowed browser storage.
 *
 * Keys are versioned `ac.ui.v1.*` and scoped by actor + project. Only locale,
 * theme, UI toggles and structured wizard/draft state may be stored; tokens,
 * claims, server task/approval/evidence data, boundFacts, previews and raw
 * manifests are rejected. Every storage access is defensive (private mode,
 * quota, corrupted JSON) and can be cleared by the user.
 */

export const PREFIX = "ac.ui.v1";
export const ALLOWED_KEYS = Object.freeze([
  "locale",
  "theme",
  "autoRefresh",
  "approverQueue",
  "defaultProject",
  "draft",
]);
export const FORBIDDEN_KEY_PATTERN =
  /(token|secret|password|cookie|authorization|boundfacts|serverResponse|rawResponse)/i;
export const FORBIDDEN_KEY_PREFIX_PATTERN =
  /^(claims?|tasks?|approvals?|approvalId|taskId|evidence|preview|manifest)/i;
export const MAX_DRAFT_BYTES = 32 * 1024;
export const MAX_VALUE_BYTES = 64 * 1024;
// Structured draft shape: only these top-level keys are persisted. Unknown
// Goal/clause/sourceRef/requirement extension fields are allowed (bounded by
// MAX_DRAFT_BYTES) so lossless Goal extensions such as `evidenceRefs` survive
// a draft round-trip; secrets and server task/approval/evidence/preview/
// manifest payloads remain forbidden at every depth.
export const DRAFT_TOP_LEVEL_KEYS = Object.freeze([
  "version",
  "step",
  "requirement",
  "scenarioPackId",
  "scenarioPackVersion",
  "deliveryPreferences",
  "scenarioName",
  "goal",
  "requirements",
  "execution",
  "selectedNodeId",
  "customMakerChecker",
  "requiredApprovals",
  "clientTaskId",
  "confirmCreate",
  "fallback",
]);
const DRAFT_HARD_FORBIDDEN_PATTERN =
  /(token|secret|password|cookie|authorization|boundfacts|serverresponse|rawresponse)/i;
const DRAFT_HARD_FORBIDDEN_PREFIX =
  /^(claims?|preview|manifest|taskdata|approvaldata)/i;
const DRAFT_SERVER_DATA_KEYS = new Set([
  "tasks",
  "task",
  "approvals",
  "approval",
  "evidence",
  "evidencebundles",
  "taskid",
  "approvalid",
]);
function draftKeyForbidden(key) {
  const text = String(key || "");
  return (
    DRAFT_HARD_FORBIDDEN_PATTERN.test(text) ||
    DRAFT_HARD_FORBIDDEN_PREFIX.test(text) ||
    DRAFT_SERVER_DATA_KEYS.has(text.toLowerCase())
  );
}
function containsForbiddenDraftKey(value, depth = 0) {
  if (depth > 12) return true;
  if (Array.isArray(value)) {
    return value.some((item) => containsForbiddenDraftKey(item, depth + 1));
  }
  if (value && typeof value === "object") {
    for (const [key, child] of Object.entries(value)) {
      if (draftKeyForbidden(key)) return true;
      if (containsForbiddenDraftKey(child, depth + 1)) return true;
    }
  }
  return false;
}

function storage() {
  try {
    const candidate = globalThis.localStorage;
    if (!candidate || typeof candidate.getItem !== "function") return null;
    return candidate;
  } catch {
    return null;
  }
}

export function sanitizeScopePart(value, fallback = "anon") {
  const raw = typeof value === "string" ? value.trim() : "";
  if (!raw) return fallback;
  const safe = raw.replace(/[^A-Za-z0-9_.:@|+/=-]/g, "_").slice(0, 80);
  if (!safe) return fallback;
  // Avoid ambiguous dot-separated collisions from encoded separators.
  return safe.replace(/\./g, "_");
}

export function scopeKey(actor, project) {
  return `${sanitizeScopePart(actor, "actor")}.${sanitizeScopePart(
    project,
    "project"
  )}`;
}

export function actorKey(actor) {
  return `${PREFIX}.${sanitizeScopePart(actor, "actor")}`;
}

export function prefKey(actor, project, name) {
  if (!ALLOWED_KEYS.includes(name)) {
    throw new Error(`preference key is not allowed: ${name}`);
  }
  return `${PREFIX}.${scopeKey(actor, project)}.${name}`;
}

export function actorPrefKey(actor, name) {
  if (!ALLOWED_KEYS.includes(name)) {
    throw new Error(`preference key is not allowed: ${name}`);
  }
  return `${actorKey(actor)}.${name}`;
}

function containsForbiddenKey(value, depth = 0) {
  if (depth > 12) return true;
  if (Array.isArray(value)) {
    return value.some((item) => containsForbiddenKey(item, depth + 1));
  }
  if (value && typeof value === "object") {
    for (const [key, child] of Object.entries(value)) {
      if (
        FORBIDDEN_KEY_PATTERN.test(key) ||
        FORBIDDEN_KEY_PREFIX_PATTERN.test(key)
      ) {
        return true;
      }
      if (containsForbiddenKey(child, depth + 1)) return true;
    }
  }
  return false;
}

function byteLength(text) {
  try {
    return new TextEncoder().encode(text).length;
  } catch {
    return text.length * 2;
  }
}

export function validateEntry(name, value) {
  if (!ALLOWED_KEYS.includes(name)) {
    return { ok: false, reason: "key-not-allowed" };
  }
  if (name === "locale") {
    return value === "zh" || value === "en"
      ? { ok: true }
      : { ok: false, reason: "invalid-locale" };
  }
  if (name === "theme") {
    return ["light", "dark", "system"].includes(value)
      ? { ok: true }
      : { ok: false, reason: "invalid-theme" };
  }
  if (name === "autoRefresh" || name === "approverQueue") {
    return typeof value === "boolean"
      ? { ok: true }
      : { ok: false, reason: "invalid-boolean" };
  }
  if (name === "defaultProject") {
    return typeof value === "string" &&
      /^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/.test(value)
      ? { ok: true }
      : { ok: false, reason: "invalid-project" };
  }
  if (name === "draft") {
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      return { ok: false, reason: "invalid-draft" };
    }
    for (const key of Object.keys(value)) {
      if (!DRAFT_TOP_LEVEL_KEYS.includes(key)) {
        return { ok: false, reason: "forbidden-draft-field" };
      }
    }
    if (containsForbiddenDraftKey(value)) {
      return { ok: false, reason: "forbidden-draft-field" };
    }
    let encoded;
    try {
      encoded = JSON.stringify(value);
    } catch {
      return { ok: false, reason: "unserializable-draft" };
    }
    if (typeof encoded !== "string" || byteLength(encoded) > MAX_DRAFT_BYTES) {
      return { ok: false, reason: "draft-too-large" };
    }
    return { ok: true, encoded };
  }
  return { ok: false, reason: "key-not-allowed" };
}

export function readRaw(key) {
  const store = storage();
  if (!store) return null;
  try {
    const raw = store.getItem(key);
    if (typeof raw !== "string") return null;
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export function getPref(actor, project, name) {
  try {
    const entry = readRaw(prefKey(actor, project, name));
    if (!entry || typeof entry !== "object") return null;
    if (entry.v !== 1 || entry.k !== name) return null;
    const check = validateEntry(name, entry.value);
    if (!check.ok) return null;
    return entry.value;
  } catch {
    return null;
  }
}

export function setPref(actor, project, name, value) {
  const check = validateEntry(name, value);
  if (!check.ok) return { ok: false, reason: check.reason };
  const store = storage();
  if (!store) return { ok: false, reason: "storage-unavailable" };
  try {
    const payload = {
      v: 1,
      k: name,
      value: name === "draft" ? JSON.parse(check.encoded) : value,
      updatedAt: new Date().toISOString(),
    };
    const encoded = JSON.stringify(payload);
    if (byteLength(encoded) > MAX_VALUE_BYTES) {
      return { ok: false, reason: "value-too-large" };
    }
    store.setItem(prefKey(actor, project, name), encoded);
    return { ok: true };
  } catch {
    return { ok: false, reason: "storage-write-failed" };
  }
}

export function getActorPref(actor, name) {
  try {
    const entry = readRaw(actorPrefKey(actor, name));
    if (!entry || typeof entry !== "object") return null;
    if (entry.v !== 1 || entry.k !== name) return null;
    const check = validateEntry(name, entry.value);
    return check.ok ? entry.value : null;
  } catch {
    return null;
  }
}

export function setActorPref(actor, name, value) {
  const check = validateEntry(name, value);
  if (!check.ok) return { ok: false, reason: check.reason };
  const store = storage();
  if (!store) return { ok: false, reason: "storage-unavailable" };
  try {
    store.setItem(
      actorPrefKey(actor, name),
      JSON.stringify({
        v: 1,
        k: name,
        value,
        updatedAt: new Date().toISOString(),
      })
    );
    return { ok: true };
  } catch {
    return { ok: false, reason: "storage-write-failed" };
  }
}

export function getDraft(actor, project) {
  const value = getPref(actor, project, "draft");
  return value && typeof value === "object" ? value : null;
}

export function setDraft(actor, project, draft) {
  return setPref(actor, project, "draft", draft);
}

export function removePref(actor, project, name) {
  const store = storage();
  if (!store) return { ok: false, reason: "storage-unavailable" };
  try {
    store.removeItem(prefKey(actor, project, name));
    return { ok: true };
  } catch {
    return { ok: false, reason: "storage-remove-failed" };
  }
}

export function scopeKeys(actor, project) {
  return ALLOWED_KEYS.map((name) => prefKey(actor, project, name));
}

export function clearScope(actor, project) {
  const store = storage();
  if (!store) return { ok: false, reason: "storage-unavailable" };
  let removed = 0;
  try {
    for (const key of scopeKeys(actor, project)) {
      if (typeof store.getItem(key) === "string") {
        store.removeItem(key);
        removed += 1;
      }
    }
    return { ok: true, removed };
  } catch {
    return { ok: false, reason: "storage-clear-failed" };
  }
}

export function clearActor(actor) {
  const store = storage();
  if (!store) return { ok: false, reason: "storage-unavailable" };
  let removed = 0;
  try {
    const prefix = `${actorKey(actor)}.`;
    for (const key of ALLOWED_KEYS) {
      const full = `${prefix}${key}`;
      if (typeof store.getItem(full) === "string") {
        store.removeItem(full);
        removed += 1;
      }
    }
    const scopePrefix = `${PREFIX}.${sanitizeScopePart(actor, "actor")}.`;
    const keys = [];
    if (typeof store.length === "number" && typeof store.key === "function") {
      for (let index = 0; index < store.length; index += 1) {
        const key = store.key(index);
        if (typeof key === "string" && key.startsWith(scopePrefix)) {
          keys.push(key);
        }
      }
    }
    for (const key of keys) {
      store.removeItem(key);
      removed += 1;
    }
    return { ok: true, removed };
  } catch {
    return { ok: false, reason: "storage-clear-failed" };
  }
}

export function clearAll() {
  const store = storage();
  if (!store) return { ok: false, reason: "storage-unavailable" };
  let removed = 0;
  try {
    const keys = [];
    if (typeof store.length === "number" && typeof store.key === "function") {
      for (let index = 0; index < store.length; index += 1) {
        const key = store.key(index);
        if (typeof key === "string" && key.startsWith(`${PREFIX}.`)) {
          keys.push(key);
        }
      }
    }
    for (const key of keys) {
      store.removeItem(key);
      removed += 1;
    }
    return { ok: true, removed };
  } catch {
    return { ok: false, reason: "storage-clear-failed" };
  }
}

export function hasStoredPrefs() {
  const store = storage();
  if (!store) return false;
  try {
    if (typeof store.length !== "number" || typeof store.key !== "function") {
      return false;
    }
    for (let index = 0; index < store.length; index += 1) {
      const key = store.key(index);
      if (typeof key === "string" && key.startsWith(`${PREFIX}.`)) {
        return true;
      }
    }
    return false;
  } catch {
    return false;
  }
}

export function storageAvailable() {
  return Boolean(storage());
}
