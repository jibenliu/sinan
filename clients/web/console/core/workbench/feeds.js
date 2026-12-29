/*
 * Q2 activity and Q6 context-manifest audit feed normalizers.
 *
 * Pure (no DOM/network/storage); moved verbatim from workbench.js.
 */

import {
  ACTIVITY_LIMIT,
  CONTEXT_LIMIT,
  isPlainObject,
  singleLine,
  upperCode,
} from "./model.js";

/* Activity (Q2) ---------------------------------------------------------- */

export function normalizeActivityPage(raw) {
  if (!isPlainObject(raw)) return { ok: false, error: "malformed activity response" };
  const itemsRaw = Array.isArray(raw.items)
    ? raw.items
    : Array.isArray(raw.events)
      ? raw.events
      : Array.isArray(raw.envelopes)
        ? raw.envelopes
        : [];
  const items = [];
  for (const item of itemsRaw.slice(0, ACTIVITY_LIMIT)) {
    if (!isPlainObject(item)) continue;
    const eventId = singleLine(item.eventId, 128);
    const kind = singleLine(item.kind, 96);
    if (!eventId && !kind) continue;
    items.push({
      eventId,
      kind,
      taskId: singleLine(item.taskId, 128),
      runId: singleLine(item.runId, 128),
      goalVersion: singleLine(item.goalVersion, 32),
      seq: singleLine(item.seq, 32),
      payloadRef: singleLine(item.payloadRef, 128),
      time: singleLine(item.observedAt || item.receivedAt || "", 64),
      epoch: singleLine(item.epoch, 32),
    });
  }
  // Q2 returns oldest-first; the workbench shows newest first (bounded to the
  // fetched page). Never invents events or fetches payload contents.
  items.reverse();
  return {
    ok: true,
    data: {
      items,
      hasMore: raw.hasMore === true,
      nextCursor: singleLine(raw.nextCursor, 64),
      gaps: Array.isArray(raw.gaps) ? raw.gaps.length : 0,
    },
  };
}

export function activitySignature(data) {
  if (!isPlainObject(data)) return "";
  return JSON.stringify({
    items: Array.isArray(data.items) ? data.items : [],
    hasMore: data.hasMore === true,
    gaps: data.gaps || 0,
  });
}

/* Context manifest audit (Q6) ------------------------------------------- */

export function contextKindLabelKey(kind) {
  const upper = upperCode(kind, 32);
  const map = {
    GOAL: "wbContextKindGoal",
    CONSTRAINT: "wbContextKindConstraint",
    EVIDENCE: "wbContextKindEvidence",
    HISTORY: "wbContextKindHistory",
    POLICY: "wbContextKindPolicy",
    OTHER: "wbContextKindOther",
  };
  return map[upper] || "";
}

export function summarizeContextManifest(record) {
  if (!isPlainObject(record)) return null;
  const manifest = isPlainObject(record.manifest) ? record.manifest : null;
  const included = manifest && Array.isArray(manifest.includedEvidence) ? manifest.includedEvidence : [];
  const omitted = manifest && Array.isArray(manifest.omittedEntries) ? manifest.omittedEntries : [];
  const summarySources = manifest && Array.isArray(manifest.summarySources) ? manifest.summarySources : [];
  const countsByKind = {};
  for (const entry of included) {
    const kind =
      entry && typeof entry.kind === "string" && entry.kind
        ? singleLine(entry.kind, 32)
        : "OTHER";
    countsByKind[kind] = (countsByKind[kind] || 0) + 1;
  }
  const orderedKinds = ["GOAL", "CONSTRAINT", "EVIDENCE", "HISTORY", "POLICY"];
  const includedByKind = {};
  for (const kind of orderedKinds) if (countsByKind[kind]) includedByKind[kind] = countsByKind[kind];
  for (const kind of Object.keys(countsByKind).sort()) if (!includedByKind[kind]) includedByKind[kind] = countsByKind[kind];
  let tokenEstimate = "not reported";
  let tokenEstimateValue = null;
  let tokenEstimateMethod = "";
  if (manifest && isPlainObject(manifest.tokenEstimate) && manifest.tokenEstimate.value != null) {
    tokenEstimateValue = singleLine(manifest.tokenEstimate.value, 32);
    tokenEstimateMethod = singleLine(manifest.tokenEstimate.method, 64);
    tokenEstimate = `${tokenEstimateValue} tokens${tokenEstimateMethod ? ` (${tokenEstimateMethod})` : ""}`;
  }
  let renderer = "—";
  if (manifest && isPlainObject(manifest.renderer)) {
    const name = singleLine(manifest.renderer.name, 64);
    const version = singleLine(manifest.renderer.version, 64);
    renderer = [name, version].filter(Boolean).join(" ") || "—";
  }
  const rawDigest = (key) => singleLine(record[key] ?? (manifest ? manifest[key] : ""), 256) || "—";
  return {
    manifestId: singleLine(record.manifestId, 128) || "—",
    goalVersion: singleLine(record.goalVersion ?? (manifest ? manifest.goalVersion : ""), 32) || "?",
    runId: singleLine(record.runId, 128) || "—",
    commandId: singleLine(record.commandId, 128) || "—",
    p0Digest: rawDigest("p0Digest"),
    manifestDigest: rawDigest("manifestDigest"),
    planRef: manifest ? singleLine(manifest.planRef, 64) || "—" : "—",
    tokenEstimate,
    tokenEstimateValue,
    tokenEstimateMethod,
    tokenEstimateKnown: tokenEstimateValue !== null,
    renderer,
    includedCount: included.length,
    includedByKind,
    omittedCount: omitted.length,
    summarySourcesCount: summarySources.length,
    createdAt: singleLine(record.createdAt ?? (manifest ? manifest.createdAt : ""), 64) || "—",
  };
}

export function normalizeContextAuditPage(raw) {
  if (!isPlainObject(raw)) return { ok: false, error: "malformed context audit response" };
  const itemsRaw = Array.isArray(raw.items)
    ? raw.items
    : Array.isArray(raw.manifests)
      ? raw.manifests
      : Array.isArray(raw.contextManifests)
        ? raw.contextManifests
        : [];
  const summaries = [];
  for (const item of itemsRaw.slice(0, CONTEXT_LIMIT)) {
    const summary = summarizeContextManifest(item);
    if (summary) summaries.push(summary);
  }
  summaries.reverse();
  return {
    ok: true,
    data: {
      items: summaries,
      hasMore: raw.hasMore === true,
      nextCursor: singleLine(raw.nextCursor, 64),
    },
  };
}

export function contextSignature(data) {
  if (!isPlainObject(data)) return "";
  return JSON.stringify({
    items: Array.isArray(data.items) ? data.items : [],
    hasMore: data.hasMore === true,
  });
}
